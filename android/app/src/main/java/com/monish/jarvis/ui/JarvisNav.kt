package com.monish.jarvis.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import com.monish.jarvis.JarvisApp
import com.monish.jarvis.feature.assistant.AssistantScreen
import com.monish.jarvis.feature.devices.DevicesScreen
import com.monish.jarvis.feature.home.HomeScreen
import com.monish.jarvis.feature.onboarding.OnboardingScreen
import com.monish.jarvis.feature.security.SecurityScreen
import com.monish.jarvis.feature.settings.SettingsScreen
import com.monish.jarvis.feature.tasks.TasksScreen
import kotlinx.coroutines.launch

@Composable
fun RootScreen() {
    val context = LocalContext.current
    val repo = (context.applicationContext as JarvisApp).container.repository
    val scope = rememberCoroutineScope()

    var paired by remember { mutableStateOf(repo.paired) }
    var unlocked by rememberSaveable { mutableStateOf(!repo.paired) }
    var sessionMessage by remember { mutableStateOf<String?>(null) }

    fun loseSession(reason: String) {
        sessionMessage = reason
        unlocked = false
    }

    when {
        !paired -> OnboardingScreen(onPaired = {
            paired = true
            unlocked = true
        })

        !unlocked -> GateScreen(
            message = sessionMessage,
            onUnlocked = {
                unlocked = true
                sessionMessage = null
            },
            onSignOut = {
                scope.launch {
                    repo.signOut()
                    paired = false
                    unlocked = false
                }
            },
        )

        else -> {
            val nav = rememberNavController()
            NavHost(navController = nav, startDestination = "home") {
                composable("home") {
                    HomeScreen(
                        repo = repo,
                        onOpen = { route -> nav.navigate(route) },
                        onSessionLost = ::loseSession,
                    )
                }
                composable("assistant") {
                    AssistantScreen(
                        repo = repo,
                        onBack = { nav.popBackStack() },
                        onSessionLost = ::loseSession,
                    )
                }
                composable("devices") {
                    DevicesScreen(
                        repo = repo,
                        onBack = { nav.popBackStack() },
                        onSessionLost = ::loseSession,
                    )
                }
                composable("tasks") {
                    TasksScreen(
                        repo = repo,
                        onBack = { nav.popBackStack() },
                        onSessionLost = ::loseSession,
                    )
                }
                composable("security") {
                    SecurityScreen(
                        repo = repo,
                        onBack = { nav.popBackStack() },
                        onSessionLost = ::loseSession,
                    )
                }
                composable("settings") {
                    SettingsScreen(
                        repo = repo,
                        onBack = { nav.popBackStack() },
                        onUnpaired = {
                            paired = false
                            unlocked = false
                        },
                    )
                }
            }
        }
    }
}
