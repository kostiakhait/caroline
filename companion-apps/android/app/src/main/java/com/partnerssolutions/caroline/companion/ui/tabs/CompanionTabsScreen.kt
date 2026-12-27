package com.partnerssolutions.caroline.companion.ui.tabs

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLifecycleOwner
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.viewmodel.compose.viewModel
import com.partnerssolutions.caroline.companion.BuildConfig
import com.partnerssolutions.caroline.companion.data.companion.COMPANION_REQUIRED_PERMISSIONS
import com.partnerssolutions.caroline.companion.data.companion.CompanionPrefs
import com.partnerssolutions.caroline.companion.data.companion.activateCompanionService
import com.partnerssolutions.caroline.companion.data.companion.companionPermissionsGranted
import com.partnerssolutions.caroline.companion.data.companion.restartCompanionServiceIfNeeded
import com.partnerssolutions.caroline.companion.data.model.TabInfo
import com.partnerssolutions.caroline.companion.data.remote.CamerlengoRepository
import com.partnerssolutions.caroline.companion.ui.chat.ChatScreen
import com.partnerssolutions.caroline.companion.ui.theme.CarolineBrand
import com.partnerssolutions.caroline.companion.ui.theme.CarolineHeader
import com.partnerssolutions.caroline.companion.ui.theme.CarolineOnBrand
import com.partnerssolutions.caroline.companion.ui.theme.CarolinePanel
import com.partnerssolutions.caroline.companion.ui.theme.CarolineText
import com.partnerssolutions.caroline.companion.update.ACTION_UPDATE_READY
import com.partnerssolutions.caroline.companion.update.CheckResult
import com.partnerssolutions.caroline.companion.update.UpdateChecker
import com.partnerssolutions.caroline.companion.util.Logger
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * A persistent top tab bar -- matching the DESKTOP app's own tab strip
 * ("Основной диалог | Дополнительные задачи | ... | +"), NOT Ratatosk's
 * own list-then-push-navigation (explicit correction, 2026-09-10: this is
 * the one place Caroline's companion app deliberately diverges from the
 * Ratatosk UI it's otherwise modeled on). Tab set/names come from
 * TabsViewModel -- never hardcoded here.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun CompanionTabsScreen(onLogout: () -> Unit, onOpenCompanionSetup: () -> Unit, viewModel: TabsViewModel = viewModel()) {
    var selectedMachine by remember { mutableStateOf<String?>(null) }
    var selectedTab by remember { mutableStateOf<String?>(null) }
    var machineMenuOpen by remember { mutableStateOf(false) }
    var tabMenuOpen by remember { mutableStateOf(false) }
    var renaming by remember { mutableStateOf<TabInfo?>(null) }
    var renameText by remember { mutableStateOf("") }
    var clearing by remember { mutableStateOf<TabInfo?>(null) }
    var menuOpen by remember { mutableStateOf(false) }
    var showAboutDialog by remember { mutableStateOf(false) }
    val context = LocalContext.current

    // OTA self-update (2026-10-01), same pattern as ShortNerdCat's own
    // MainActivity: starts true if UpdateChecker (running since
    // CompanionApplication.onCreate) already had a verified APK sitting on
    // disk before this screen was ever composed, then flips true live via
    // ACTION_UPDATE_READY for an update that finishes downloading while
    // the app is open.
    var updateReady by remember { mutableStateOf(UpdateChecker.readyVersion(context) != null) }
    var checkingForUpdate by remember { mutableStateOf(false) }
    // Only set by the manual "Check for updates..." flow below -- the EXISTING silent
    // background-loop path (ACTION_UPDATE_READY, just below) still only flips updateReady,
    // same as before, so a download that finishes while the user is in the middle of
    // something doesn't pop an unprompted dialog over it.
    var updateReadyDialogVersion by remember { mutableStateOf<String?>(null) }
    val coroutineScope = rememberCoroutineScope()
    val installReadyUpdate = {
        val apk = UpdateChecker.readyApkFile(context)
        if (apk == null) {
            Logger.w("CompanionTabsScreen: readyApkFile returned null despite updateReady=true")
        } else {
            val uri = FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", apk)
            val intent = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(uri, "application/vnd.android.package-archive")
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            context.startActivity(intent)
        }
    }
    DisposableEffect(context) {
        val receiver = object : BroadcastReceiver() {
            override fun onReceive(ctx: Context, intent: Intent) {
                if (intent.action == ACTION_UPDATE_READY) {
                    Logger.i("CompanionTabsScreen: received ACTION_UPDATE_READY")
                    updateReady = true
                }
            }
        }
        val filter = IntentFilter(ACTION_UPDATE_READY)
        ContextCompat.registerReceiver(context, receiver, filter, ContextCompat.RECEIVER_NOT_EXPORTED)
        onDispose { context.unregisterReceiver(receiver) }
    }

    // Per explicit instruction (2026-09-27), reversing the 2026-09-24
    // opt-in decision: the SMS/contacts companion now activates itself the
    // first time this screen is reached, instead of waiting for the user
    // to find CompanionSetupScreen in the overflow menu and flip a switch.
    // The permission dialogs below are Android's own -- unavoidable, not
    // an extra app-level menu -- and a decline just leaves the feature off
    // exactly as before (CompanionSetupScreen still lets the user turn it
    // on/off, or correct the number, at any time).
    val permissionLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { results ->
        Logger.i("CompanionTabsScreen: permission results $results")
        if (results.values.all { it }) {
            activateCompanionService(context, CompanionPrefs.bestEffortDetectedNumber(context) ?: CompanionPrefs.phoneNumber ?: "")
        }
    }
    LaunchedEffect(Unit) {
        Logger.i("CompanionTabsScreen: initial LaunchedEffect (cold start)")
        // Re-detect on every launch regardless of whether the feature was
        // already on (see CompanionPrefs.bestEffortDetectedNumber's own
        // doc comment) -- a null result leaves any existing saved/manual
        // number alone.
        CompanionPrefs.bestEffortDetectedNumber(context)?.let { CompanionPrefs.phoneNumber = it }
        if (!CompanionPrefs.enabled) {
            if (companionPermissionsGranted(context)) {
                activateCompanionService(context, CompanionPrefs.phoneNumber ?: "")
            } else {
                permissionLauncher.launch(COMPANION_REQUIRED_PERMISSIONS)
            }
        } else {
            // Per explicit instruction (2026-09-30): CompanionPrefs.enabled
            // staying true doesn't mean the service is actually still
            // alive (see restartCompanionServiceIfNeeded's own doc
            // comment) -- cold start is one of the two times this needs
            // checking, the other being every resume (below).
            restartCompanionServiceIfNeeded(context)
            // An update may need a permission this phone has not been asked for yet.
            if (!companionPermissionsGranted(context)) permissionLauncher.launch(COMPANION_REQUIRED_PERMISSIONS)
        }
    }

    // Per explicit instruction (2026-09-30): "перезапускать... каждый раз
    // при заходе в Кэролайн" -- LaunchedEffect(Unit) above only ever runs
    // once per composition (effectively once per cold start), so bringing
    // the app back to the foreground after backgrounding it (no process
    // death, so no recomposition) never re-ran that check. ON_RESUME fires
    // every single time the user returns to this screen, cold start or not.
    val lifecycleOwner = LocalLifecycleOwner.current
    val currentContext = rememberUpdatedState(context)
    DisposableEffect(lifecycleOwner) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_RESUME) {
                restartCompanionServiceIfNeeded(currentContext.value)
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose { lifecycleOwner.lifecycle.removeObserver(observer) }
    }

    Scaffold(
        topBar = {
            CarolineHeader(
                title = "Caroline",
                actions = {
                    IconButton(onClick = { menuOpen = true }) {
                        Icon(Icons.Filled.MoreVert, contentDescription = "Menu")
                    }
                    DropdownMenu(expanded = menuOpen, onDismissRequest = { menuOpen = false }) {
                        if (updateReady) {
                            val readyVersion = UpdateChecker.readyVersion(context)
                            DropdownMenuItem(
                                text = { Text("Update ready" + (readyVersion?.let { " ($it)" } ?: "")) },
                                onClick = {
                                    menuOpen = false
                                    Logger.i("CompanionTabsScreen: 'Update ready' tapped (version=$readyVersion)")
                                    installReadyUpdate()
                                },
                            )
                        }
                        DropdownMenuItem(
                            text = { Text("Check for updates...") },
                            enabled = !checkingForUpdate,
                            onClick = {
                                menuOpen = false
                                // Per explicit instruction (2026-10-05): the menu itself is
                                // closed the instant a tap registers (same as every other
                                // item here), so swapping THIS item's own text was never
                                // actually visible to anyone -- checkingForUpdate instead
                                // drives the real, always-visible status bar below (same
                                // bottom-bar convention ChatScreen's own status bar already
                                // uses for the desktop-mirrored backend/channel state), and
                                // a ready update surfaces as a modal, not a toast -- same
                                // shape as WildCat's own update flow.
                                checkingForUpdate = true
                                Logger.i("CompanionTabsScreen: 'Check for updates...' tapped")
                                coroutineScope.launch {
                                    val result = withContext(Dispatchers.IO) { UpdateChecker(context).checkNow() }
                                    checkingForUpdate = false
                                    when (result) {
                                        is CheckResult.UpToDate ->
                                            Toast.makeText(context, "You're on the latest version (${result.currentVersion}).", Toast.LENGTH_SHORT).show()
                                        is CheckResult.ReadyToInstall -> {
                                            updateReady = true
                                            updateReadyDialogVersion = result.version
                                        }
                                        is CheckResult.Error ->
                                            Toast.makeText(context, result.message, Toast.LENGTH_LONG).show()
                                    }
                                }
                            },
                        )
                        DropdownMenuItem(
                            text = { Text("Phone companion (SMS/contacts)") },
                            onClick = {
                                menuOpen = false
                                Logger.i("CompanionTabsScreen: opening companion setup")
                                onOpenCompanionSetup()
                            },
                        )
                        DropdownMenuItem(
                            text = { Text("Share logs") },
                            onClick = {
                                menuOpen = false
                                Logger.i("CompanionTabsScreen: sharing logs")
                                Logger.shareLogs(context)
                            },
                        )
                        DropdownMenuItem(
                            text = { Text("About") },
                            onClick = {
                                menuOpen = false
                                Logger.i("CompanionTabsScreen: opening About dialog")
                                showAboutDialog = true
                            },
                        )
                        DropdownMenuItem(
                            text = { Text("Log out") },
                            onClick = {
                                menuOpen = false
                                Logger.i("user logged out")
                                CamerlengoRepository().logout()
                                onLogout()
                            },
                        )
                    }
                },
            )
        },
        bottomBar = {
            // Per explicit instruction (2026-10-05): visible regardless of
            // whether the overflow menu is open -- same bottom-status-bar
            // convention ChatScreen's own (desktop-mirrored) status bar
            // already uses, not text buried inside a menu item that closes
            // the instant it's tapped.
            if (checkingForUpdate) {
                Surface(tonalElevation = 2.dp) {
                    Row(
                        modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 10.dp),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        CircularProgressIndicator(modifier = Modifier.size(16.dp), strokeWidth = 2.dp)
                        Text("Checking for updates...", style = MaterialTheme.typography.bodyMedium)
                    }
                }
            }
        },
    ) { padding ->
        Box(modifier = Modifier.padding(padding).fillMaxSize()) {
            when {
                viewModel.isLoading -> CircularProgressIndicator(modifier = Modifier.align(Alignment.Center))
                viewModel.error != null -> Text(
                    viewModel.error ?: "",
                    color = MaterialTheme.colorScheme.error,
                    modifier = Modifier.align(Alignment.Center).padding(24.dp),
                )
                viewModel.tabs.isEmpty() -> Text(
                    "No tabs yet -- open Caroline on the desktop first.",
                    modifier = Modifier.align(Alignment.Center).padding(24.dp),
                )
                else -> {
                    val machines = viewModel.machines
                    val machine = machines.firstOrNull { it.id == selectedMachine } ?: machines.first()
                    val tab = machine.tabs.firstOrNull { it.id == selectedTab } ?: machine.tabs.first()
                    Column(modifier = Modifier.fillMaxSize()) {
                        // The account's computers: the one shown, the others and all their tabs in its list.
                        Row(
                            modifier = Modifier.fillMaxWidth().background(CarolinePanel).padding(horizontal = 6.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Box {
                                Text(
                                    machine.host + (if (machine.online) "" else "  (last seen ${hhmm(machine.seen)})") + "  \u25BE",
                                    style = MaterialTheme.typography.labelLarge,
                                    color = CarolineText,
                                    modifier = Modifier.clickable { machineMenuOpen = true }.padding(horizontal = 8.dp, vertical = 10.dp),
                                )
                                DropdownMenu(expanded = machineMenuOpen, onDismissRequest = { machineMenuOpen = false }) {
                                    machines.forEach { m ->
                                        DropdownMenuItem(
                                            text = { Text(m.host + "   " + (if (m.online) "online" else "last seen ${hhmm(m.seen)}"), style = MaterialTheme.typography.labelMedium) },
                                            enabled = false,
                                            onClick = {},
                                        )
                                        m.tabs.forEach { t ->
                                            DropdownMenuItem(
                                                leadingIcon = { Lamp(t.lamp(m.online)) },
                                                text = { Text(t.name + "   " + (MODE_NAMES[t.mode] ?: t.mode)) },
                                                onClick = {
                                                    machineMenuOpen = false
                                                    selectedMachine = m.id
                                                    selectedTab = t.id
                                                },
                                            )
                                        }
                                    }
                                }
                            }
                        }
                        // The computer's tab strip: on the dark panel, each tab with its lamp, the active one filled amber.
                        Row(
                            modifier = Modifier.fillMaxWidth().background(CarolinePanel),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Row(modifier = Modifier.weight(1f).horizontalScroll(rememberScrollState())) {
                                machine.tabs.forEach { t ->
                                    val active = t.id == tab.id
                                    Row(
                                        modifier = Modifier
                                            .background(if (active) CarolineBrand else CarolinePanel)
                                            .clickable { selectedMachine = machine.id; selectedTab = t.id }
                                            .padding(horizontal = 12.dp, vertical = 12.dp),
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                                    ) {
                                        Lamp(t.lamp(machine.online))
                                        Text(t.name, style = MaterialTheme.typography.labelLarge, color = if (active) CarolineOnBrand else CarolineText)
                                    }
                                }
                            }
                            // The tab menu, as on the desktop: Mode / Rename / Clear / Close -- done by the tab's computer.
                            Box {
                                IconButton(onClick = { tabMenuOpen = true }) {
                                    Icon(Icons.Filled.MoreVert, contentDescription = "Tab menu", tint = CarolineText)
                                }
                                DropdownMenu(expanded = tabMenuOpen, onDismissRequest = { tabMenuOpen = false }) {
                                    DropdownMenuItem(text = { Text("Mode", style = MaterialTheme.typography.labelMedium) }, enabled = false, onClick = {})
                                    MODE_NAMES.forEach { (mode, title) ->
                                        val on = tab.available[mode] == true
                                        DropdownMenuItem(
                                            leadingIcon = { Text(if (tab.mode == mode) "\u2713" else " ") },
                                            text = { Text(if (on) title else "$title (not set up there)") },
                                            enabled = on,
                                            onClick = {
                                                tabMenuOpen = false
                                                if (tab.mode != mode) viewModel.command(tab, "mode", mode = mode)
                                            },
                                        )
                                    }
                                    DropdownMenuItem(text = { Text("Rename") }, onClick = { tabMenuOpen = false; renameText = tab.name; renaming = tab })
                                    DropdownMenuItem(text = { Text("Clear") }, onClick = { tabMenuOpen = false; clearing = tab })
                                    DropdownMenuItem(
                                        text = { Text(if (tab.closable) "Close" else "Close (a computer keeps one tab)") },
                                        enabled = tab.closable,
                                        onClick = { tabMenuOpen = false; viewModel.command(tab, "close") },
                                    )
                                }
                            }
                        }
                        ChatScreen(machine = machine.id, tabId = tab.id)
                    }
                }
            }
        }
    }

    viewModel.commandError?.let { message ->
        LaunchedEffect(message) {
            Toast.makeText(context, message, Toast.LENGTH_LONG).show()
            viewModel.clearCommandError()
        }
    }

    renaming?.let { tab ->
        AlertDialog(
            onDismissRequest = { renaming = null },
            title = { Text("RENAME TAB") },
            text = { OutlinedTextField(value = renameText, onValueChange = { renameText = it.take(80) }, singleLine = true) },
            confirmButton = {
                TextButton(enabled = renameText.isNotBlank(), onClick = {
                    renaming = null
                    if (renameText.trim() != tab.name) viewModel.command(tab, "rename", name = renameText)
                }) { Text("OK") }
            },
            dismissButton = { TextButton(onClick = { renaming = null }) { Text("Cancel") } },
        )
    }

    // The same question the desktop asks before a Clear (chat.html's confirm modal).
    clearing?.let { tab ->
        AlertDialog(
            onDismissRequest = { clearing = null },
            title = { Text("CLEAR TAB") },
            text = { Text("This permanently deletes the entire chat history for this tab, on its computer and on the server. This cannot be undone.") },
            confirmButton = { TextButton(onClick = { clearing = null; viewModel.command(tab, "clear") }) { Text("Clear") } },
            dismissButton = { TextButton(onClick = { clearing = null }) { Text("Cancel") } },
        )
    }

    if (showAboutDialog) {
        AlertDialog(
            onDismissRequest = { showAboutDialog = false },
            title = { Text("ABOUT") },
            text = { Text("Caroline Companion\nVersion ${BuildConfig.VERSION_NAME} (build ${BuildConfig.VERSION_CODE})") },
            confirmButton = {
                TextButton(onClick = { showAboutDialog = false }) { Text("OK") }
            },
        )
    }

    // Per explicit instruction (2026-10-05, "как в Wildcat"): a manual "Check for
    // updates..." tap that finds and downloads a new version surfaces it as a modal,
    // not a toast easy to miss -- Install acts right away, Later just leaves the
    // existing "Update ready" menu item (updateReady is already true by this point).
    updateReadyDialogVersion?.let { version ->
        AlertDialog(
            onDismissRequest = { updateReadyDialogVersion = null },
            title = { Text("UPDATE READY") },
            text = { Text("Version $version has been downloaded and verified. Install it now?") },
            confirmButton = {
                TextButton(onClick = {
                    updateReadyDialogVersion = null
                    installReadyUpdate()
                }) { Text("Install") }
            },
            dismissButton = {
                TextButton(onClick = { updateReadyDialogVersion = null }) { Text("Later") }
            },
        )
    }
}

private val MODE_NAMES = linkedMapOf("claude" to "Claude", "sw" to "Squirrel Wisdom", "openai" to "OpenAI")

private fun hhmm(ms: Long): String = if (ms <= 0) "?" else SimpleDateFormat("HH:mm", Locale.getDefault()).format(Date(ms))

/** The lamp of the desktop's status bar (chat.css .lamp): red error, yellow no link or recovering, green ready, green
 * blinking once a second in two states while working. */
@Composable
private fun Lamp(color: String) {
    val base = when (color) {
        "red" -> Color(0xFFE0453F)
        "yellow" -> Color(0xFFE0B23F)
        else -> Color(0xFF3FB95A)
    }
    var dim by remember { mutableStateOf(false) }
    if (color == "green-blink") {
        LaunchedEffect(color) { while (true) { delay(500); dim = !dim } }
    }
    Box(Modifier.size(9.dp).clip(CircleShape).background(base.copy(alpha = if (color == "green-blink" && dim) 0.25f else 1f)))
}