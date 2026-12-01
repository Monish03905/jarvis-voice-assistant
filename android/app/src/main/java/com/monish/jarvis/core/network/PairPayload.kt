package com.monish.jarvis.core.network

import java.net.URI
import java.net.URLDecoder

/**
 * Content of the QR code shown by the laptop (`jarvis://pair?...`).
 * Kept free of Android classes so it can be unit-tested on the JVM.
 */
data class PairPayload(val baseUrl: String, val code: String, val name: String) {

    companion object {
        fun parse(raw: String): PairPayload? {
            val uri = runCatching { URI(raw.trim()) }.getOrNull() ?: return null
            if (!"jarvis".equals(uri.scheme, ignoreCase = true)) return null
            if (!"pair".equals(uri.host, ignoreCase = true)) return null
            val query = queryMap(uri.rawQuery)
            val code = query["code"]?.trim().orEmpty()
            val host = query["host"]?.trim().orEmpty()
            if (code.isEmpty() || host.isEmpty()) return null
            val port = query["port"]?.toIntOrNull()?.takeIf { it in 1..65535 } ?: DEFAULT_PORT
            val hostname = if (host.startsWith("[")) {
                host.substringBefore(']') + "]"
            } else {
                host.substringBefore(':')
            }
            val name = query["name"]?.trim()?.takeIf { it.isNotEmpty() } ?: "Phone"
            return PairPayload("http://$hostname:$port", code, name)
        }

        fun normalizeBaseUrl(raw: String): String {
            var value = raw.trim()
            if (value.isEmpty()) return ""
            if (!value.startsWith("http://", ignoreCase = true) &&
                !value.startsWith("https://", ignoreCase = true)
            ) {
                value = "http://$value"
            }
            return value.trimEnd('/')
        }

        private fun queryMap(raw: String?): Map<String, String> {
            if (raw.isNullOrBlank()) return emptyMap()
            return raw.split('&').mapNotNull { pair ->
                val index = pair.indexOf('=')
                if (index <= 0) null
                else decode(pair.substring(0, index)) to decode(pair.substring(index + 1))
            }.toMap()
        }

        private fun decode(value: String): String =
            runCatching { URLDecoder.decode(value, "UTF-8") }.getOrDefault(value)

        private const val DEFAULT_PORT = 7500
    }
}
