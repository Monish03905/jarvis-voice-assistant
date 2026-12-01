package com.monish.jarvis.feature.onboarding

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.monish.jarvis.JarvisApp
import com.monish.jarvis.core.network.ApiException
import com.monish.jarvis.core.security.SecureStore
import kotlinx.coroutines.launch

@Composable
fun OnboardingScreen(onPaired: () -> Unit) {
    val context = LocalContext.current
    val repo = (context.applicationContext as JarvisApp).container.repository
    val scope = rememberCoroutineScope()

    var address by remember { mutableStateOf("") }
    var name by remember { mutableStateOf(SecureStore.DEFAULT_DEVICE) }
    var code by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var scanning by remember { mutableStateOf(false) }

    if (scanning) {
        QrScanner(
            onPayload = { payload ->
                address = payload.baseUrl
                name = payload.name
                code = payload.code
                scanning = false
            },
            onClose = { scanning = false },
        )
        return
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .imePadding()
            .padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Text("Pair this phone", style = MaterialTheme.typography.headlineMedium)
        Text(
            "JARVIS runs on your laptop. Enter its LAN address and the one-time code " +
                "from the laptop HUD, or scan the QR code it shows.",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        OutlinedTextField(
            value = address,
            onValueChange = { address = it },
            label = { Text("Laptop address (e.g. 192.168.1.20:7500)") },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        OutlinedTextField(
            value = name,
            onValueChange = { name = it },
            label = { Text("Device name") },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        OutlinedTextField(
            value = code,
            onValueChange = { code = it.filter { ch -> ch.isDigit() }.take(6) },
            label = { Text("6-digit pairing code") },
            singleLine = true,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.NumberPassword),
            modifier = Modifier.fillMaxWidth(),
        )
        error?.let {
            Text(it, color = MaterialTheme.colorScheme.error)
        }
        Button(
            onClick = {
                scope.launch {
                    busy = true
                    error = null
                    try {
                        repo.useBaseUrl(address)
                        repo.pair(code, name)
                        onPaired()
                    } catch (exc: ApiException) {
                        error = exc.message
                    } catch (exc: Exception) {
                        error = exc.message ?: "Pairing failed."
                    } finally {
                        busy = false
                    }
                }
            },
            enabled = !busy && address.isNotBlank() && code.length == 6,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text(if (busy) "Pairing..." else "Pair with laptop")
        }
        OutlinedButton(
            onClick = { scanning = true },
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text("Scan the laptop QR code")
        }
        Text(
            "Only the laptop can create pairing codes, and only the owner's trust list " +
                "may pair. Codes expire quickly and work once.",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}
