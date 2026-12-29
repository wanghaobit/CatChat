package com.clawchat.v2.ui.theme

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

/** QQ 清新蓝 */
val QqBlue = Color(0xFF0099FF)
val QqBlueDark = Color(0xFF4DB8FF)
val QqBlueContainer = Color(0xFFD6F0FF)
val QqBackgroundLight = Color(0xFFF4F6F9)
val QqBackgroundDark = Color(0xFF0E1218)
val OnlineGreen = Color(0xFF34C759)

private val LightColors = lightColorScheme(
    primary = QqBlue,
    onPrimary = Color.White,
    primaryContainer = QqBlueContainer,
    onPrimaryContainer = Color(0xFF003A5C),
    secondary = Color(0xFF38A8F5),
    onSecondary = Color.White,
    secondaryContainer = Color(0xFFE3F2FD),
    onSecondaryContainer = Color(0xFF0B3B5C),
    tertiary = Color(0xFF5AC8FA),
    onTertiary = Color.White,
    background = QqBackgroundLight,
    onBackground = Color(0xFF1A1D21),
    surface = Color.White,
    onSurface = Color(0xFF1A1D21),
    surfaceVariant = Color(0xFFEDF1F6),
    onSurfaceVariant = Color(0xFF6B7280),
    outline = Color(0xFFD5DCE4),
    outlineVariant = Color(0xFFE5EAF0),
    error = Color(0xFFFF4D4F),
    onError = Color.White,
    errorContainer = Color(0xFFFFE8E8),
    onErrorContainer = Color(0xFF8A1C1C)
)

private val DarkColors = darkColorScheme(
    primary = QqBlueDark,
    onPrimary = Color(0xFF00344C),
    primaryContainer = Color(0xFF0B4A6F),
    onPrimaryContainer = Color(0xFFCDEBFF),
    secondary = Color(0xFF7CC7FF),
    onSecondary = Color(0xFF00344C),
    secondaryContainer = Color(0xFF1B3A50),
    onSecondaryContainer = Color(0xFFD3ECFF),
    tertiary = Color(0xFF7AD4FF),
    onTertiary = Color(0xFF00344C),
    background = QqBackgroundDark,
    onBackground = Color(0xFFE6EAF0),
    surface = Color(0xFF181F27),
    onSurface = Color(0xFFE6EAF0),
    surfaceVariant = Color(0xFF242E39),
    onSurfaceVariant = Color(0xFFB3BECB),
    outline = Color(0xFF3A4654),
    outlineVariant = Color(0xFF2C3642),
    error = Color(0xFFFF7A7C),
    onError = Color(0xFF4A0B0D),
    errorContainer = Color(0xFF4D1A1C),
    onErrorContainer = Color(0xFFFFDADB)
)

@Composable
fun ClawChatTheme(
    darkTheme: Boolean = isSystemInDarkTheme(),
    content: @Composable () -> Unit
) {
    MaterialTheme(
        colorScheme = if (darkTheme) DarkColors else LightColors,
        content = content
    )
}
