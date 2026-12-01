package com.monish.jarvis.core.network

import android.net.Uri
import com.monish.jarvis.core.db.ExecutedCommand
import com.monish.jarvis.core.db.JarvisDao
import com.monish.jarvis.core.db.PendingResult
import com.monish.jarvis.core.notify.JarvisNotifications
import com.monish.jarvis.core.security.SecureStore
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.TimeUnit
import kotlin.math.min

sealed interface LinkState {
    data object Offline : LinkState
    data object Connecting : LinkState
    data object Online : LinkState
}

/**
 * Persistent phone -> laptop channel.
 *
 * The server keeps queued commands until this client acknowledges them, so
 * delivery is at-least-once. Executed command ids are persisted in Room; the
 * pending result payload is also persisted and replayed after a reconnect so
 * a crash between "ran it" and "reported it" does not lose the outcome.
 */
class JarvisSocket(
    private val store: SecureStore,
    private val dao: JarvisDao,
    private val notifications: JarvisNotifications,
    private val scope: CoroutineScope,
) {

    private val client = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .pingInterval(20, TimeUnit.SECONDS)
        .build()

    private var socket: WebSocket? = null
    private var heartbeat: Job? = null
    private var reconnectJob: Job? = null
    private var wanted = false
    private var attempts = 0

    private val _state = MutableStateFlow<LinkState>(LinkState.Offline)
    val state: StateFlow<LinkState> = _state.asStateFlow()

    fun connect() {
        wanted = true
        open()
    }

    fun disconnect() {
        wanted = false
        heartbeat?.cancel()
        reconnectJob?.cancel()
        socket?.close(1000, "signed out")
        socket = null
        _state.value = LinkState.Offline
    }

    private fun open() {
        if (!wanted) return
        if (!store.paired) {
            _state.value = LinkState.Offline
            return
        }
        if (socket != null) return
        _state.value = LinkState.Connecting
        val base = store.baseUrl
            .replaceFirst("https://", "wss://")
            .replaceFirst("http://", "ws://")
        val url = "$base/ws?token=${Uri.encode(store.sessionToken)}"
        socket = client.newWebSocket(Request.Builder().url(url).build(), listener)
    }

    private val listener = object : WebSocketListener() {
        override fun onOpen(webSocket: WebSocket, response: Response) {
            attempts = 0
            _state.value = LinkState.Online
            hello(webSocket)
            startHeartbeat(webSocket)
            scope.launch { flushPending(webSocket) }
        }

        override fun onMessage(webSocket: WebSocket, text: String) {
            scope.launch { handle(webSocket, text) }
        }

        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            dropped(webSocket)
        }

        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
            dropped(webSocket)
        }
    }

    private fun hello(webSocket: WebSocket) {
        val capabilities = JSONArray().put("notifications").put("tasks").put("voice")
        val payload = JSONObject()
            .put("type", "device.hello")
            .put("device", store.deviceName)
            .put("kind", "phone")
            .put("platform", "android")
            .put("version", "1.0.0")
            .put("capabilities", capabilities)
        sendRaw(webSocket, payload.toString())
    }

    private fun startHeartbeat(webSocket: WebSocket) {
        heartbeat?.cancel()
        heartbeat = scope.launch {
            while (true) {
                delay(HEARTBEAT_MS)
                val beat = JSONObject()
                    .put("type", "device.heartbeat")
                    .put("device", store.deviceName)
                if (!sendRaw(webSocket, beat.toString())) break
            }
        }
    }

    private fun dropped(webSocket: WebSocket) {
        if (webSocket !== socket) return
        socket = null
        heartbeat?.cancel()
        _state.value = LinkState.Offline
        if (!wanted) return
        attempts += 1
        val waitMs = min(30, 1 shl min(attempts, 5)) * 1000L
        reconnectJob?.cancel()
        reconnectJob = scope.launch {
            delay(waitMs)
            open()
        }
    }

    private suspend fun handle(webSocket: WebSocket, text: String) {
        val message = runCatching { JSONObject(text) }.getOrNull() ?: return
        when (message.optString("type")) {
            "hub.ready" -> flushPending(webSocket)
            "hub.command" -> execute(
                webSocket,
                message.optJSONObject("command") ?: JSONObject(),
            )
            "hub.result" -> {
                val command = message.optJSONObject("command") ?: JSONObject()
                val stateName = command.optString("state")
                if (stateName == "done" || stateName == "failed" || stateName == "cancelled") {
                    dao.clearPending(command.optString("command_id"))
                }
            }
            "task.event" -> {
                val title = message.optString("title", "JARVIS task")
                val detail = message.optString("message")
                if (detail.isNotBlank()) notifications.alert(title, detail)
            }
            else -> Unit
        }
    }

    private suspend fun flushPending(webSocket: WebSocket) {
        for (item in dao.allPending()) {
            sendRaw(webSocket, item.payload)
        }
    }

    private suspend fun execute(webSocket: WebSocket, command: JSONObject) {
        val commandId = command.optString("command_id")
        if (commandId.isBlank()) return
        sendRaw(
            webSocket,
            JSONObject()
                .put("type", "hub.ack")
                .put("command_id", commandId)
                .put("device", store.deviceName)
                .toString(),
        )
        if (dao.executed(commandId) > 0) {
            dao.pending(commandId)?.let { sendRaw(webSocket, it.payload) }
            return
        }
        val action = command.optString("action")
        val params = command.optJSONObject("params") ?: JSONObject()
        var ok = true
        var error = ""
        when (action) {
            "notify" -> notifications.alert(
                params.optString("title", "JARVIS"),
                params.optString("text"),
            )
            "task.refresh", "refresh", "ping" -> Unit
            else -> {
                ok = false
                error = "This action is not supported on the phone yet."
            }
        }
        val payload = JSONObject()
            .put("type", "hub.result")
            .put("command_id", commandId)
            .put("ok", ok)
        if (ok) {
            payload.put("result", JSONObject().put("handled_on", "phone"))
        } else {
            payload.put("error", error)
        }
        val now = System.currentTimeMillis()
        dao.markExecuted(ExecutedCommand(commandId, now))
        dao.savePending(PendingResult(commandId, payload.toString(), now))
        sendRaw(webSocket, payload.toString())
    }

    private fun sendRaw(webSocket: WebSocket, text: String): Boolean =
        runCatching { webSocket.send(text) }.getOrDefault(false)

    private companion object {
        const val HEARTBEAT_MS = 20_000L
    }
}
