package com.monish.jarvis.feature.tasks

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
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
import com.monish.jarvis.core.db.TaskSnapshot
import com.monish.jarvis.core.network.ApiException
import com.monish.jarvis.core.repo.JarvisRepository
import com.monish.jarvis.ui.ScreenScaffold
import com.monish.jarvis.ui.displayMessage
import kotlinx.coroutines.launch
import org.json.JSONObject

@Composable
fun TasksScreen(
    repo: JarvisRepository,
    onBack: () -> Unit,
    onSessionLost: (String) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var tasks by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var cached by remember { mutableStateOf<List<TaskSnapshot>>(emptyList()) }
    var title by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var reload by remember { mutableStateOf(0) }

    LaunchedEffect(reload) {
        error = null
        try {
            val payload = repo.tasks()
            tasks = payload.optJSONArray("tasks").toList()
            repo.cacheTasks()
        } catch (exc: ApiException) {
            if (exc.status == 401) onSessionLost("Your phone session expired.") else {
                error = exc.displayMessage()
            }
            cached = repo.cachedTasks()
        } catch (exc: Exception) {
            error = exc.displayMessage()
            cached = repo.cachedTasks()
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

    ScreenScaffold(title = "Tasks", onBack = onBack) { padding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text(
                "The laptop's task engine is the source of truth; this list mirrors its database.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            OutlinedTextField(
                value = title,
                onValueChange = { title = it },
                label = { Text("New task for the laptop") },
                modifier = Modifier.fillMaxWidth(),
            )
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                Button(
                    onClick = {
                        val text = title.trim()
                        if (text.isNotEmpty()) {
                            act {
                                repo.createTask(text)
                                title = ""
                            }
                        }
                    },
                    enabled = !busy && title.isNotBlank(),
                ) { Text("Create") }
                TextButton(onClick = { reload += 1 }) { Text("Refresh") }
            }
            error?.let { Text(it, color = MaterialTheme.colorScheme.error) }

            if (tasks.isEmpty() && cached.isNotEmpty()) {
                Text("Showing the last cached list while offline.",
                    style = MaterialTheme.typography.labelMedium)
                LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    items(cached) { item ->
                        Card(Modifier.fillMaxWidth()) {
                            Column(Modifier.padding(14.dp)) {
                                Text(item.title, style = MaterialTheme.typography.titleSmall)
                                Text("${item.status} · ${item.progress}%",
                                    style = MaterialTheme.typography.bodySmall)
                            }
                        }
                    }
                }
            } else {
                LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    items(tasks) { task ->
                        val id = task.optString("task_id")
                        val status = task.optString("status", "UNKNOWN")
                        Card(Modifier.fillMaxWidth()) {
                            Column(Modifier.padding(14.dp),
                                verticalArrangement = Arrangement.spacedBy(6.dp)) {
                                Text(
                                    task.optString("title", "Task"),
                                    style = MaterialTheme.typography.titleSmall,
                                )
                                Text(
                                    "$status · ${task.optInt("progress", 0)}% · " +
                                        "target ${task.optString("target").ifBlank { "local" }}",
                                    style = MaterialTheme.typography.bodySmall,
                                )
                                LinearProgressIndicator(
                                    progress = { (task.optInt("progress", 0) / 100f).coerceIn(0f, 1f) },
                                    modifier = Modifier.fillMaxWidth(),
                                )
                                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                    when (status) {
                                        "RUNNING", "PLANNING", "QUEUED", "WAITING_FOR_APPROVAL" -> {
                                            OutlinedButton(
                                                onClick = { act { repo.cancelTask(id) } },
                                                enabled = !busy,
                                            ) { Text("Cancel") }
                                            if (status != "QUEUED") {
                                                OutlinedButton(
                                                    onClick = { act { repo.resumeTask(id) } },
                                                    enabled = !busy,
                                                ) { Text("Resume") }
                                            }
                                        }
                                        "PAUSED" -> OutlinedButton(
                                            onClick = { act { repo.resumeTask(id) } },
                                            enabled = !busy,
                                        ) { Text("Resume") }
                                        "FAILED" -> OutlinedButton(
                                            onClick = { act { repo.retryTask(id) } },
                                            enabled = !busy,
                                        ) { Text("Retry") }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

private fun org.json.JSONArray?.toList(): List<JSONObject> {
    if (this == null) return emptyList()
    return buildList {
        for (index in 0 until length()) optJSONObject(index)?.let { add(it) }
    }
}
