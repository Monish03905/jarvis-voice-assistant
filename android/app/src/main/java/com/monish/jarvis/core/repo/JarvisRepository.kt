package com.monish.jarvis.core.repo

import com.monish.jarvis.core.db.JarvisDao
import com.monish.jarvis.core.db.TaskSnapshot
import com.monish.jarvis.core.network.JarvisApi
import com.monish.jarvis.core.network.JarvisSocket
import com.monish.jarvis.core.network.LinkState
import com.monish.jarvis.core.notify.JarvisNotifications
import com.monish.jarvis.core.security.SecureStore
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.StateFlow
import org.json.JSONArray
import org.json.JSONObject

class JarvisRepository(
    val store: SecureStore,
    private val api: JarvisApi,
    private val dao: JarvisDao,
    notifications: JarvisNotifications,
    scope: CoroutineScope,
) {
    private val socket = JarvisSocket(store, dao, notifications, scope)

    val link: StateFlow<LinkState> = socket.state
    val paired: Boolean get() = store.paired
    val deviceName: String get() = store.deviceName

    fun start() {
        if (store.paired) socket.connect()
    }

    fun stop() = socket.disconnect()

    fun useBaseUrl(raw: String) = api.setBaseUrl(raw)

    suspend fun pair(code: String, name: String) {
        api.pair(code, name)
        socket.connect()
    }

    suspend fun signOut() {
        socket.disconnect()
        store.clear()
        dao.clearExecuted()
        dao.clearPendingAll()
        dao.clearTasks()
    }

    suspend fun status(): JSONObject = api.status()

    suspend fun security(): JSONObject = api.securityStatus()

    suspend fun owner(): JSONObject = api.ownerStatus()

    suspend fun hub(): JSONObject = api.hubStatus()

    suspend fun tasks(): JSONObject = api.tasks()

    suspend fun task(taskId: String): JSONObject = api.task(taskId)

    suspend fun createTask(title: String): JSONObject = api.createTask(title)

    suspend fun cancelTask(taskId: String) = api.cancelTask(taskId)

    suspend fun resumeTask(taskId: String) = api.resumeTask(taskId)

    suspend fun retryTask(taskId: String) = api.retryTask(taskId)

    suspend fun checkpoint(taskId: String, label: String, progress: Int) =
        api.checkpoint(taskId, label, progress)

    suspend fun command(text: String, source: String = "voice", voiceScore: Double? = null,
                        voiceVerified: Boolean? = null, confirm: Boolean = false,
                        pin: String = ""): JSONObject =
        api.command(text, source, voiceScore, voiceVerified, confirm, pin)

    suspend fun verifyVoice(wav: ByteArray): JSONObject = api.verifyVoice(wav)

    suspend fun emergencyStop(): JSONObject = api.emergencyStop()

    suspend fun resumeAssistant(): JSONObject = api.resumeAssistant()

    suspend fun cacheTasks() {
        val tasks = api.tasks().optJSONArray("tasks") ?: JSONArray()
        val now = System.currentTimeMillis()
        val rows = buildList {
            for (index in 0 until tasks.length()) {
                val item = tasks.optJSONObject(index) ?: continue
                val id = item.optString("task_id")
                if (id.isBlank()) continue
                add(
                    TaskSnapshot(
                        taskId = id,
                        title = item.optString("title", "Task"),
                        status = item.optString("status", "UNKNOWN"),
                        progress = item.optInt("progress", 0),
                        updatedAt = now,
                    ),
                )
            }
        }
        dao.saveTasks(rows)
    }

    suspend fun cachedTasks(): List<TaskSnapshot> = dao.tasks()
}
