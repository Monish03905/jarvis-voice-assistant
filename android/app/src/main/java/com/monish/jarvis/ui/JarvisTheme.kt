package com.monish.jarvis.ui

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

private val JarvisColors = darkColorScheme(
    primary = Color(0xFF5FD3FF),
    onPrimary = Color(0xFF00212E),
    secondary = Color(0xFF7EE2B8),
    onSecondary = Color(0xFF00281B),
    tertiary = Color(0xFFFFC46B),
    background = Color(0xFF080C11),
    onBackground = Color(0xFFE6EEF7),
    surface = Color(0xFF101720),
    onSurface = Color(0xFFDCE6F2),
    surfaceVariant = Color(0xFF18222D),
    onSurfaceVariant = Color(0xFF9FB0C2),
    error = Color(0xFFFF8A80),
)

@Composable
fun JarvisTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = JarvisColors, typography = Typography(), content = content)
}
