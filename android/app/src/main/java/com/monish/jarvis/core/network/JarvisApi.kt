package com.monish.jarvis.core.network

import com.monish.jarvis.core.security.SecureStore
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.util.concurrent.TimeUnit

class ApiException(
    val status: Int,
    message: String,
    val body: String = "",
) : Exception(message)

data class PairResult(
    val deviceId: Int,
    val token: String,
    val session: String,
    val expiresInHours: Int,
)

/**
 * Thin JSON client for the laptop API. Every call carries the session token as
 * a bearer credential; the server maps it to the paired, trusted device.
 */
class JarvisApi(
    private val store: SecureStore,
    private val client: OkHttpClient = defaultClient(),
) {

    fun setBaseUrl(raw: String) {
        store.baseUrl = PairPayload.normalizeBaseUrl(raw)
    }

    fun pair(code: String, name: String): PairResult {
        val base = PairPayload.normalizeBaseUrl(store.baseUrl)
        if (base.isEmpty()) throw ApiException(0, "Enter the laptop address first.")
        val body = JSONObject().put("code", code.trim()).put("name", name.trim())
        val json = call(base, "POST", "/api/pair", body, token = null)
        val result = PairResult(
            deviceId = json.getInt("device_id"),
            token = json.getString("token"),
            session = json.getString("session"),
            expiresInHours = json.optInt("expires_in_hours", 0),
        )
        store.savePairing(base, name.trim(), result.deviceId, result.token, result.session)
        return result
    }

    suspend fun status(): JSONObject = get("/api/status")
    suspend fun securityStatus(): JSONObject = get("/api/security")
    suspend fun ownerStatus(): JSONObject = get("/api/owner/status")
    suspend fun hubStatus(): JSONObject = get("/api/hub/status")
    suspend fun tasks(): JSONObject = get("/api/hub/tasks")
    suspend fun devices(): JSONObject = get("/api/hub/devices")
    suspend fun task(taskId: String): JSONObject = get("/api/hub/tasks/$taskId")
    suspend fun events(taskId: String): JSONObject = get("/api/hub/tasks/$taskId/events")

    suspend fun command(
        text: String,
        source: String = "voice",
        voiceScore: Double? = null,
        voiceVerified: Boolean? = null,
        confirm: Boolean = false,
        pin: String = "",
    ): JSONObject {
        // Remote commands above "low" risk must carry a fresh single-use nonce.
        val nonce = try {
            freshNonce()
        } catch (exc: ApiException) {
            ""
        }
        return post(
            "/api/command",
            JSONObject()
                .put("text", text)
                .put("source", source)
                .put("confirm", confirm)
                .put("pin", pin)
                .put("nonce", nonce)
                .put("voice_score", voiceScore)
                .put("voice_verified", voiceVerified),
        )
    }

    suspend fun freshNonce(): String = withContext(Dispatchers.IO) {
        val path = "/api/owner/nonce?device=" +
            android.net.Uri.encode(store.deviceName)
        call(store.baseUrl, "POST", path, null, store.sessionToken).optString("nonce")
    }

    suspend fun verifyVoice(wav: ByteArray): JSONObject = post(
        "/api/voice/verify",
        JSONObject()
            .put("audio", android.util.Base64.encodeToString(wav, android.util.Base64.NO_WRAP))
            .put("device", store.deviceName),
    )

    suspend fun createTask(title: String): JSONObject = post(
        "/api/hub/tasks",
        JSONObject().put("title", title),
    )

    suspend fun checkpoint(taskId: String, label: String, progress: Int): JSONObject = post(
        "/api/hub/tasks/$taskId/checkpoint",
        JSONObject().put("label", label).put("progress", progress),
    )

    suspend fun cancelTask(taskId: String): JSONObject = post("/api/hub/tasks/$taskId/cancel", JSONObject())
    suspend fun resumeTask(taskId: String): JSONObject = post("/api/hub/tasks/$taskId/resume", JSONObject())
    suspend fun retryTask(taskId: String): JSONObject = post("/api/hub/tasks/$taskId/retry", JSONObject())
    suspend fun emergencyStop(): JSONObject = post("/api/stop", JSONObject())
    suspend fun resumeAssistant(): JSONObject = post("/api/resume", JSONObject())

    private suspend fun get(path: String): JSONObject = withContext(Dispatchers.IO) {
        call(store.baseUrl, "GET", path, null, store.sessionToken)
    }

    private suspend fun post(path: String, body: JSONObject): JSONObject = withContext(Dispatchers.IO) {
        call(store.baseUrl, "POST", path, body, store.sessionToken)
    }

    private fun call(
        base: String,
        method: String,
        path: String,
        body: JSONObject?,
        token: String?,
    ): JSONObject {
        if (base.isBlank()) throw ApiException(0, "Not paired with a laptop yet.")
        val builder = Request.Builder().url(base.trimEnd('/') + path)
        if (!token.isNullOrBlank()) builder.header("Authorization", "Bearer $token")
        val payload = body?.toString() ?: ""
        when (method) {
            "GET" -> builder.get()
            else -> builder.post(payload.toRequestBody(JSON))
        }
        val response = try {
            client.newCall(builder.build()).execute()
        } catch (exc: java.io.IOException) {
            throw ApiException(0, "Cannot reach the laptop: ${exc.message}")
        }
        response.use {
            val text = it.body?.string().orEmpty()
            if (!it.isSuccessful) {
                val detail = runCatching {
                    JSONObject(text).optString("detail").ifBlank { text }
                }.getOrDefault(text)
                throw ApiException(it.code, detail.ifBlank { "Request failed (${it.code})" }, text)
            }
            return if (text.isBlank()) JSONObject() else JSONObject(text)
        }
    }

    companion object {
        private val JSON = "application/json; charset=utf-8".toMediaType()

        fun defaultClient(): OkHttpClient = OkHttpClient.Builder()
            .connectTimeout(8, TimeUnit.SECONDS)
            .readTimeout(30, TimeUnit.SECONDS)
            .writeTimeout(30, TimeUnit.SECONDS)
            .build()
    }
}
