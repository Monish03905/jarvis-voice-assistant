package com.monish.jarvis.ui

import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import com.monish.jarvis.core.network.ApiException
import org.json.JSONObject

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ScreenScaffold(
    title: String,
    onBack: () -> Unit,
    content: @Composable (PaddingValues) -> Unit,
) {
    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text(title) },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
                    }
                },
            )
        },
        content = content,
    )
}

fun Throwable.displayMessage(): String = when (this) {
    is ApiException -> message ?: "Request failed (${status})"
    else -> message ?: "Something went wrong."
}

/** The gateway wraps its decision in `detail` on 409 responses. */
fun ApiException.gatewayDecision(): JSONObject? {
    val body = runCatching { JSONObject(this.body) }.getOrNull() ?: return null
    return body.optJSONObject("detail") ?: body
}
