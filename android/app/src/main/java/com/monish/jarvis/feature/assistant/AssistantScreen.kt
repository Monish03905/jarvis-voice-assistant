package com.monish.jarvis.feature.assistant

import android.Manifest
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import com.monish.jarvis.core.network.ApiException
import com.monish.jarvis.core.repo.JarvisRepository
import com.monish.jarvis.service.AssistantMicService
import com.monish.jarvis.service.MicBus
import com.monish.jarvis.ui.ScreenScaffold
import com.monish.jarvis.ui.displayMessage
import com.monish.jarvis.ui.gatewayDecision
import kotlinx.coroutines.launch
import org.json.JSONObject

private data class ChatLine(val role: String, val text: String)

@Composable
fun AssistantScreen(
    repo: JarvisRepository,
    onBack: () -> Unit,
    onSessionLost: (String) -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val speech = remember { SpeechController(context) }
    DisposableEffect(Unit) { onDispose { speech.destroy() } }

    var lines by remember {
        mutableStateOf(
            listOf(
                ChatLine(
                    "JARVIS",
                    "Ask me anything, or hold a short voice check so I know it is you.",
                ),
            ),
        )
    }
    var input by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var notice by remember { mutableStateOf<String?>(null) }
    var voiceScore by remember { mutableStateOf<Double?>(null) }
    var pendingText by remember { mutableStateOf<String?>(null) }
    var needPin by remember { mutableStateOf(false) }
    var pinInput by remember { mutableStateOf("") }
    val mic by MicBus.state.collectAsState()

    fun submit(text: String, confirm: Boolean = false, pin: String = "", score: Double? = null) {
        val clean = text.trim()
        if (clean.isEmpty() || busy) return
        scope.launch {
            busy = true
            notice = null
            lines = lines + ChatLine("You", clean)
            if (confirm || pin.isNotBlank()) {
                pendingText = null
            }
            try {
                val result = repo.command(
                    text = clean,
                    source = if (score != null) "voice" else "ui",
                    voiceScore = score,
                    confirm = confirm || pin.isNotBlank(),
                    pin = pin,
                )
                val reply = result.optString("reply")
                    .ifBlank { result.optString("response") }
                    .ifBlank { "Done." }
                lines = lines + ChatLine("JARVIS", reply)
                pendingText = null
                needPin = false
                pinInput = ""
            } catch (exc: ApiException) {
                if (exc.status == 401) {
                    onSessionLost("Your phone session expired. Pair again to continue.")
                    return@launch
                }
                if (exc.status == 409) {
                    val decision: JSONObject? = exc.gatewayDecision()
                    val verdict = decision?.optString("verdict").orEmpty()
                    pendingText = clean
                    needPin = verdict == "needs_strong_auth"
                    val hint = when (verdict) {
                        "needs_strong_auth" -> "Enter your JARVIS PIN to approve this action."
                        "ask_verification" -> "Record a short voice check so I can be sure it is you."
                        else -> "Approve this action to continue."
                    }
                    lines = lines + ChatLine("JARVIS", hint)
                } else {
                    lines = lines + ChatLine("JARVIS", "That failed: ${exc.displayMessage()}")
                }
            } catch (exc: Exception) {
                lines = lines + ChatLine("JARVIS", "That failed: ${exc.displayMessage()}")
            } finally {
                busy = false
            }
        }
    }

    fun listenNow() {
        notice = "Listening..."
        speech.start(
            onText = { text ->
                input = text
                notice = null
                submit(text, score = voiceScore)
            },
            onError = { message ->
                notice = message
            },
        )
    }

    val micPermission = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        if (granted) {
            listenNow()
        } else {
            notice = "Microphone permission is needed for voice."
        }
    }

    LaunchedEffect(mic) {
        when (val state = mic) {
            is MicBus.State.Ready -> {
                try {
                    val result = repo.verifyVoice(state.wav)
                    val ok = result.optBoolean("ok")
                    val score = result.optDouble("score", 0.0)
                    voiceScore = if (ok) score else null
                    lines = lines + ChatLine(
                        "JARVIS",
                        if (ok) "Voice matched (score $score)."
                        else "That did not sound like the enrolled owner (score $score).",
                    )
                    if (ok && pendingText != null) {
                        submit(pendingText!!, confirm = true, pin = pinInput, score = score)
                    }
                } catch (exc: ApiException) {
                    if (exc.status == 401) {
                        onSessionLost("Your phone session expired. Pair again to continue.")
                    } else {
                        lines = lines + ChatLine("JARVIS", "Voice check failed: ${exc.displayMessage()}")
                    }
                } catch (exc: Exception) {
                    lines = lines + ChatLine("JARVIS", "Voice check failed: ${exc.displayMessage()}")
                }
                MicBus.post(MicBus.State.Idle)
            }
            is MicBus.State.Failed -> {
                notice = state.message
                MicBus.post(MicBus.State.Idle)
            }
            else -> Unit
        }
    }

    ScreenScaffold(title = "Assistant", onBack = onBack) { padding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .padding(16.dp)
                .imePadding(),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            LazyColumn(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                items(lines) { line ->
                    Column {
                        Text(
                            line.role,
                            style = MaterialTheme.typography.labelMedium,
                            color = if (line.role == "You") MaterialTheme.colorScheme.tertiary
                            else MaterialTheme.colorScheme.primary,
                        )
                        Text(line.text, style = MaterialTheme.typography.bodyMedium)
                    }
                }
            }
            notice?.let {
                Text(it, style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            OutlinedTextField(
                value = input,
                onValueChange = { input = it },
                label = { Text("Type a command") },
                modifier = Modifier.fillMaxWidth(),
            )
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                Button(
                    onClick = {
                        val granted = ContextCompat.checkSelfPermission(
                            context, Manifest.permission.RECORD_AUDIO,
                        ) == PackageManager.PERMISSION_GRANTED
                        if (granted) listenNow() else micPermission.launch(Manifest.permission.RECORD_AUDIO)
                    },
                    enabled = !busy,
                ) { Text("Press to talk") }
                Button(onClick = { submit(input) }, enabled = !busy && input.isNotBlank()) {
                    Text(if (busy) "Working..." else "Send")
                }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                OutlinedButton(
                    onClick = {
                        val granted = ContextCompat.checkSelfPermission(
                            context, Manifest.permission.RECORD_AUDIO,
                        ) == PackageManager.PERMISSION_GRANTED
                        if (!granted) {
                            micPermission.launch(Manifest.permission.RECORD_AUDIO)
                        } else {
                            AssistantMicService.start(context)
                        }
                    },
                    enabled = mic !is MicBus.State.Recording,
                ) {
                    Text(
                        when (mic) {
                            is MicBus.State.Recording -> "Recording 3s sample..."
                            else -> "Voice check (3s)"
                        },
                    )
                }
                if (mic is MicBus.State.Recording) {
                    OutlinedButton(onClick = { AssistantMicService.stop(context) }) {
                        Text("Stop")
                    }
                }
            }
            if (pendingText != null) {
                Text("Confirmation needed for:", style = MaterialTheme.typography.labelMedium)
                Text(pendingText!!, style = MaterialTheme.typography.bodySmall)
                if (needPin) {
                    OutlinedTextField(
                        value = pinInput,
                        onValueChange = { pinInput = it.filter { ch -> ch.isDigit() }.take(12) },
                        label = { Text("JARVIS PIN") },
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
                Button(
                    onClick = { submit(pendingText!!, confirm = true, pin = pinInput) },
                    enabled = !busy && (!needPin || pinInput.isNotBlank()),
                ) { Text("Approve") }
            }
            Text(
                "Voice checks use a 3-second foreground recording with a visible notification. " +
                    "The result comes from the laptop's enrolled voiceprint.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}
