package com.partnerssolutions.caroline.companion.ui.theme

import androidx.compose.material3.Typography
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.Font
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import com.partnerssolutions.caroline.companion.R

/** chat.css's --sans and --head. */
val CarolineSans = FontFamily(
    Font(R.font.plex_condensed_regular, FontWeight.Normal),
    Font(R.font.plex_condensed_italic, FontWeight.Normal, FontStyle.Italic),
    Font(R.font.plex_condensed_semibold, FontWeight.Medium),
    Font(R.font.plex_condensed_semibold, FontWeight.SemiBold),
    Font(R.font.plex_condensed_bold, FontWeight.Bold),
)
val CarolineHead = FontFamily(Font(R.font.oswald, FontWeight.Bold))

private val base = Typography()
private fun TextStyle.sans() = copy(fontFamily = CarolineSans)
private fun TextStyle.head() = copy(fontFamily = CarolineHead, fontWeight = FontWeight.Bold)

val Typography = Typography(
    headlineLarge = base.headlineLarge.head(),
    headlineMedium = base.headlineMedium.head(),
    headlineSmall = base.headlineSmall.head(),
    titleLarge = base.titleLarge.head(),
    titleMedium = base.titleMedium.sans(),
    titleSmall = base.titleSmall.sans(),
    bodyLarge = base.bodyLarge.sans().copy(fontSize = base.bodyLarge.fontSize, lineHeight = base.bodyLarge.lineHeight),
    bodyMedium = base.bodyMedium.sans(),
    bodySmall = base.bodySmall.sans(),
    labelLarge = base.labelLarge.sans().copy(fontWeight = FontWeight.Bold),
    labelMedium = base.labelMedium.sans(),
    labelSmall = base.labelSmall.sans(),
)
