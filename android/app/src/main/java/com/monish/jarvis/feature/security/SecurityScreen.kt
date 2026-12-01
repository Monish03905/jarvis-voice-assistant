package com.monish.jarvis.feature.security

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.monish.jarvis.core.network.ApiException
import com.monish.jarvis.core.repo.JarvisRepository
import com.monish.jarvis.ui.ScreenScaffold
import com.monish.jarvis.ui.displayMessage
import kotlinx.coroutines.launch
import org.json.JSONObject

@Composable
fun SecurityScreen(
    repo: JarvisRepository,
    onBack: () -> Unit,
    onSessionLost: (String) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var status by remember { mutableStateOf<JSONObject?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    var confirmStop by remember { mutableStateOf(false) }
    var reload by remember { mutableStateOf(0) }

    LaunchedEffect(reload) {
        error = null
        try {
            status = repo.security()
        } catch (exc: ApiException) {
            if (exc.status == 401) onSessionLost("Your phone session expired.") else error = exc.displayMessage()
        } catch (exc: Exception) {
            error = exc.displayMessage()
        }
    }

    fun act(block: suspend () -> Unit) {
        scope.launch {
            busy = true
            error = null
            try {
                block()
                reload += 1
            } catch (exc: ApiException) {
                if (exc.status == 401) onSessionLost("Your phone session expired.")
                else error = exc.displayMessage()
            } catch (exc: Exception) {
                error = exc.displayMessage()
            } finally {
                busy = false
            }
        }
    }

    if (confirmStop) {
        AlertDialog(
            onDismissRequest = { confirmStop = false },
            title = { Text("Emergency stop?") },
            text = {
                Text(
                    "JARVIS will halt every action immediately. You can resume from this " +
                        "screen or from the laptop.",
                )
            },
            confirmButton = {
                TextButton(onClick = {
                    confirmStop = false
                    act { repo.emergencyStop() }
                }) { Text("Stop JARVIS") }
            },
            dismissButton = {
                TextButton(onClick = { confirmStop = false }) { Text("Cancel") }
            },
        )
    }

    ScreenScaffold(title = "Security", onBack = onBack) { padding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .padding(16.dp)
                .verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
            val data = status
            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("Laptop safety state", style = MaterialTheme.typography.titleMedium)
                    if (data == null) {
                        Text("Loading...", style = MaterialTheme.typography.bodyMedium)
                    } else {
                        Text(
                            if (data.optBoolean("halted")) "Halted — all actions stopped"
                            else "Running normally",
                            style = MaterialTheme.typography.bodyMedium,
                            color = if (data.optBoolean("halted"))
                                MaterialTheme.colorScheme.error
                            else MaterialTheme.colorScheme.onSurface,
                        )
                        Text("Privacy mode: ${if (data.optBoolean("privacy")) "on" else "off"}",
                            style = MaterialTheme.typography.bodySmall)
                        Text("Audit log: ${if (data.optBoolean("audit")) "enabled" else "disabled"}",
                            style = MaterialTheme.typography.bodySmall)
                        Text(
                            "Second factor: ${if (data.optBoolean("second_factor")) "required" else "off"}",
                            style = MaterialTheme.typography.bodySmall,
                        )
                        Text(
                            "Remote access: ${if (data.optBoolean("remote_access")) "enabled" else "disabled"}",
                            style = MaterialTheme.typography.bodySmall,
                        )
                    }
                }
            }
            Button(
                onClick = { confirmStop = true },
                enabled = !busy,
                modifier = Modifier.fillMaxWidth(),
            ) { Text("Emergency stop") }
            OutlinedButton(
                onClick = { act { repo.resumeAssistant() } },
                enabled = !busy,
                modifier = Modifier.fillMaxWidth(),
            ) { Text("Resume JARVIS") }
            Text(
                "Locking and unlocking JARVIS, trusting new devices and changing the PIN " +
                    "must be done on the laptop. This phone can stop JARVIS but cannot widen " +
                    "its own permissions.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}
