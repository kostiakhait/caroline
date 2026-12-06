package com.partnerssolutions.caroline.companion.ui.theme

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp

/** The desktop's .header: dark panel, the title in capitals, a 3px amber line under it. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun CarolineHeader(title: String, actions: @Composable RowScope.() -> Unit = {}) {
    Column {
        TopAppBar(
            title = { Text(title.uppercase()) },
            actions = actions,
            colors = TopAppBarDefaults.topAppBarColors(containerColor = CarolinePanel, titleContentColor = CarolineText, actionIconContentColor = CarolineText),
        )
        HorizontalDivider(modifier = Modifier.fillMaxWidth().height(3.dp).background(CarolineBrand), thickness = 3.dp, color = CarolineBrand)
    }
}
