package com.partnerssolutions.caroline.companion.ui.theme

import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Shapes
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.unit.dp

/** The desktop Caroline's design (chat.css): its palette, 4px corners, its two typefaces. Dark only, as the desktop is. */
private val CarolineColors = darkColorScheme(
    primary = CarolineBrand,
    onPrimary = CarolineOnBrand,
    primaryContainer = CarolineRaised,
    onPrimaryContainer = CarolineText,
    secondary = CarolineBrand,
    onSecondary = CarolineOnBrand,
    secondaryContainer = CarolineRaised,
    onSecondaryContainer = CarolineText,
    error = CarolineDanger,
    onError = CarolineOnBrand,
    background = CarolineBg,
    onBackground = CarolineText,
    surface = CarolineBg,
    onSurface = CarolineText,
    surfaceVariant = CarolineRaised,
    onSurfaceVariant = CarolineMuted,
    surfaceContainerLowest = CarolinePanel,
    surfaceContainerLow = CarolinePanel,
    surfaceContainer = CarolinePanel,
    surfaceContainerHigh = CarolineBg,
    surfaceContainerHighest = CarolineRaised,
    surfaceTint = CarolineBg,
    outline = CarolineLineStrong,
    outlineVariant = CarolineLine,
)

val CarolineCorner = RoundedCornerShape(4.dp)
private val CarolineShapes = Shapes(
    extraSmall = CarolineCorner, small = CarolineCorner, medium = CarolineCorner, large = CarolineCorner, extraLarge = CarolineCorner,
)

@Composable
fun CarolineCompanionTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = CarolineColors, typography = Typography, shapes = CarolineShapes, content = content)
}
