package com.monish.jarvis.core.security

import android.content.Context
import android.content.SharedPreferences
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey

/**
 * All pairing material lives in EncryptedSharedPreferences. The bearer token
 * grants the phone the same trust as the laptop's own loopback session, so it
 * is never written to plain prefs or logs.
 */
class SecureStore(context: Context) {

    private val prefs: SharedPreferences = run {
        val key = MasterKey.Builder(context)
            .setKeyScheme(MasterKey.KeyScheme.AES256_GCM)
            .build()
        EncryptedSharedPreferences.create(
            context,
            "jarvis_secure",
            key,
            EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
            EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM,
        )
    }

    var baseUrl: String
        get() = prefs.getString(KEY_BASE_URL, "").orEmpty()
        set(value) = prefs.edit().putString(KEY_BASE_URL, value).apply()

    var deviceName: String
        get() = prefs.getString(KEY_DEVICE_NAME, DEFAULT_DEVICE).orEmpty()
        set(value) = prefs.edit().putString(KEY_DEVICE_NAME, value).apply()

    var deviceId: Int
        get() = prefs.getInt(KEY_DEVICE_ID, 0)
        set(value) = prefs.edit().putInt(KEY_DEVICE_ID, value).apply()

    var sessionToken: String
        get() = prefs.getString(KEY_SESSION, "").orEmpty()
        set(value) = prefs.edit().putString(KEY_SESSION, value).apply()

    val paired: Boolean
        get() = baseUrl.isNotBlank() && sessionToken.isNotBlank()

    fun savePairing(baseUrl: String, name: String, deviceId: Int, token: String, session: String) {
        prefs.edit()
            .putString(KEY_BASE_URL, baseUrl)
            .putString(KEY_DEVICE_NAME, name)
            .putInt(KEY_DEVICE_ID, deviceId)
            .putString(KEY_TOKEN, token)
            .putString(KEY_SESSION, session)
            .apply()
    }

    fun clear() {
        prefs.edit().clear().apply()
    }

    companion object {
        const val DEFAULT_DEVICE = "Nothing Phone 2a Plus"
        private const val KEY_BASE_URL = "base_url"
        private const val KEY_DEVICE_NAME = "device_name"
        private const val KEY_DEVICE_ID = "device_id"
        private const val KEY_TOKEN = "device_token"
        private const val KEY_SESSION = "session_token"
    }
}
