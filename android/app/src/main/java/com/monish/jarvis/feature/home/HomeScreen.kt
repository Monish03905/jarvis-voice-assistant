package com.monish.jarvis.feature.home

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Checklist
import androidx.compose.material.icons.filled.Devices
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Shield
import androidx.compose.material3.Card
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.unit.dp
import androidx.compose.runtime.collectAsState
import com.monish.jarvis.core.network.ApiException
import com.monish.jarvis.core.network.LinkState
import com.monish.jarvis.core.repo.JarvisRepository
import com.monish.jarvis.ui.displayMessage

private data class HomeSummary(
    val online: Int = 0,
    val devices: Int = 0,
    val active: Int = 0,
    val pending: Int = 0,
    val locked: Boolean = false,
)

@Composable
fun HomeScreen(
    repo: JarvisRepository,
    onOpen: (String) -> Unit,
    onSessionLost: (String) -> Unit,
) {
    val link by repo.link.collectAsState()
    var summary by remember { mutableStateOf(HomeSummary()) }
    var error by remember { mutableStateOf<String?>(null) }
    var reload by remember { mutableStateOf(0) }

    LaunchedEffect(reload) {
        error = null
        try {
            val status = repo.status()
            val owner = repo.owner()
            val hub = status.optJSONObject("hub")
            val tasks = status.optJSONObject("tasks")
            summary = HomeSummary(
                online = hub?.optInt("online", 0) ?: 0,
                devices = hub?.optJSONArray("devices")?.length() ?: 0,
                active = tasks?.optInt("active", 0) ?: 0,
                pending = hub?.optInt("pending", 0) ?: 0,
                locked = owner.optBoolean("locked", false),
            )
        } catch (exc: ApiException) {
            if (exc.status == 401) {
                onSessionLost("Your phone session expired. Pair again to continue.")
            } else {
                error = exc.displayMessage()
            }
        } catch (exc: Exception) {
            error = exc.displayMessage()
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Text("JARVIS", style = MaterialTheme.typography.headlineLarge)
        Text(
            "Linked as ${repo.deviceName}",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Surface(
            color = when (link) {
                LinkState.Online -> MaterialTheme.colorScheme.secondary
                LinkState.Connecting -> MaterialTheme.colorScheme.tertiary
                LinkState.Offline -> MaterialTheme.colorScheme.surfaceVariant
            },
            shape = MaterialTheme.shapes.small,
        ) {
            Text(
                when (link) {
                    LinkState.Online -> "Secure channel online"
                    LinkState.Connecting -> "Connecting..."
                    LinkState.Offline -> "Offline — commands stay queued on the laptop"
                },
                modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp),
                style = MaterialTheme.typography.labelMedium,
            )
        }
        if (summary.locked) {
            Text(
                "JARVIS is locked on the laptop.",
                color = MaterialTheme.colorScheme.error,
                style = MaterialTheme.typography.bodyMedium,
            )
        }
        Card(modifier = Modifier.fillMaxWidth()) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text("Status", style = MaterialTheme.typography.titleMedium)
                Text(
                    "${summary.online} of ${summary.devices} devices online · " +
                        "${summary.pending} queued commands",
                    style = MaterialTheme.typography.bodyMedium,
                )
                Text(
                    "${summary.active} active task(s)",
                    style = MaterialTheme.typography.bodyMedium,
                )
                error?.let {
                    Text(it, color = MaterialTheme.colorScheme.error,
                        style = MaterialTheme.typography.bodySmall)
                }
                TextButton(onClick = { reload += 1 }) { Text("Refresh") }
            }
        }
        Tile("Talk to JARVIS", "Voice or text command", Icons.Default.Mic) { onOpen("assistant") }
        Tile("Devices", "Hub status and queued work", Icons.Default.Devices) { onOpen("devices") }
        Tile("Tasks", "Shared task engine", Icons.Default.Checklist) { onOpen("tasks") }
        Tile("Security", "Lock and emergency stop", Icons.Default.Shield) { onOpen("security") }
        Tile("Settings", "Session and pairing", Icons.Default.Settings) { onOpen("settings") }
    }
}

@Composable
private fun Tile(title: String, subtitle: String, icon: ImageVector, onClick: () -> Unit) {
    Card(modifier = Modifier.fillMaxWidth().clickable(onClick = onClick)) {
        Row(
            modifier = Modifier.padding(16.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            Icon(icon, contentDescription = null, tint = MaterialTheme.colorScheme.primary)
            Column(Modifier.weight(1f)) {
                Text(title, style = MaterialTheme.typography.titleMedium)
                Text(
                    subtitle,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}
