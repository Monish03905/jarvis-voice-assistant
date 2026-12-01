package com.monish.jarvis.feature.devices

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.monish.jarvis.core.network.ApiException
import com.monish.jarvis.core.repo.JarvisRepository
import com.monish.jarvis.ui.ScreenScaffold
import com.monish.jarvis.ui.displayMessage
import org.json.JSONArray
import org.json.JSONObject

@Composable
fun DevicesScreen(
    repo: JarvisRepository,
    onBack: () -> Unit,
    onSessionLost: (String) -> Unit,
) {
    var devices by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var online by remember { mutableStateOf(0) }
    var error by remember { mutableStateOf<String?>(null) }
    var reload by remember { mutableStateOf(0) }

    LaunchedEffect(reload) {
        error = null
        try {
            val hub = repo.hub()
            online = hub.optInt("online", 0)
            devices = hub.optJSONArray("devices").toList()
        } catch (exc: ApiException) {
            if (exc.status == 401) onSessionLost("Your phone session expired.") else error = exc.displayMessage()
        } catch (exc: Exception) {
            error = exc.displayMessage()
        }
    }

    ScreenScaffold(title = "Devices", onBack = onBack) { padding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text(
                "$online device(s) online. Only devices on the laptop's trust list appear here.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
            TextButton(onClick = { reload += 1 }) { Text("Refresh") }
            LazyColumn(
                contentPadding = PaddingValues(vertical = 8.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                items(devices) { device ->
                    Card(modifier = Modifier.fillMaxWidth()) {
                        Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                Text(
                                    device.optString("name", "Device"),
                                    style = MaterialTheme.typography.titleMedium,
                                )
                                Text(
                                    if (device.optBoolean("online")) "online" else "offline",
                                    style = MaterialTheme.typography.labelMedium,
                                    color = if (device.optBoolean("online"))
                                        MaterialTheme.colorScheme.secondary
                                    else MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                            Text(
                                listOf(
                                    device.optString("kind").ifBlank { "device" },
                                    device.optString("platform"),
                                    device.optString("app_version"),
                                ).filter { it.isNotBlank() }.joinToString(" · "),
                                style = MaterialTheme.typography.bodySmall,
                            )
                            Text(
                                "Queued for this device: ${device.optInt("pending", 0)}",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                            device.optString("last_seen").takeIf { it.isNotBlank() }?.let {
                                Text(
                                    "Last seen: $it",
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}

private fun JSONArray?.toList(): List<JSONObject> {
    if (this == null) return emptyList()
    return buildList {
        for (index in 0 until length()) optJSONObject(index)?.let { add(it) }
    }
}
