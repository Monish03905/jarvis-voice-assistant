package com.monish.jarvis.feature.settings

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.monish.jarvis.core.network.LinkState
import com.monish.jarvis.core.repo.JarvisRepository
import com.monish.jarvis.ui.ScreenScaffold
import kotlinx.coroutines.launch

@Composable
fun SettingsScreen(
    repo: JarvisRepository,
    onBack: () -> Unit,
    onUnpaired: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    val link by repo.link.collectAsState()
    var confirmLeave by remember { mutableStateOf(false) }

    if (confirmLeave) {
        AlertDialog(
            onDismissRequest = { confirmLeave = false },
            title = { Text("Unpair this phone?") },
            text = {
                Text(
                    "The stored session token and cached state are deleted. To reconnect, " +
                        "create a new pairing code on the laptop.",
                )
            },
            confirmButton = {
                TextButton(onClick = {
                    confirmLeave = false
                    scope.launch {
                        repo.signOut()
                        onUnpaired()
                    }
                }) { Text("Unpair") }
            },
            dismissButton = {
                TextButton(onClick = { confirmLeave = false }) { Text("Cancel") }
            },
        )
    }

    ScreenScaffold(title = "Settings", onBack = onBack) { padding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .padding(16.dp)
                .verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("This device", style = MaterialTheme.typography.titleMedium)
                    Text(repo.deviceName, style = MaterialTheme.typography.bodyMedium)
                    Text(repo.store.baseUrl, style = MaterialTheme.typography.bodySmall)
                    Text(
                        when (link) {
                            LinkState.Online -> "Channel online"
                            LinkState.Connecting -> "Connecting..."
                            LinkState.Offline -> "Offline"
                        },
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
            Text(
                "Recording policy",
                style = MaterialTheme.typography.titleSmall,
            )
            Text(
                "JARVIS opens the microphone only when you press a microphone button. " +
                    "A visible foreground notification is shown for the whole 3-second voice " +
                    "check, and nothing is recorded in the background.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Text(
                "Network",
                style = MaterialTheme.typography.titleSmall,
            )
            Text(
                "The phone talks to the laptop over your private LAN using a bearer token. " +
                    "Do not expose the laptop API to the public internet; use an encrypted " +
                    "tunnel such as Tailscale or WireGuard when away from home.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            OutlinedButton(
                onClick = { confirmLeave = true },
                modifier = Modifier.fillMaxWidth(),
            ) { Text("Unpair this phone") }
        }
    }
}
