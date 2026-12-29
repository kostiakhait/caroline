package com.partnerssolutions.caroline.companion.ui.tabs

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.partnerssolutions.caroline.companion.data.model.MachineInfo
import com.partnerssolutions.caroline.companion.data.model.TabInfo
import com.partnerssolutions.caroline.companion.data.remote.CamerlengoRepository
import com.partnerssolutions.caroline.companion.util.Logger
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.util.UUID

// Matches the backend's own INBOX_LOOP_INTERVAL_S (companion_api.py) --
// no point polling the tab directory faster than the backend could ever
// update it. Lowered 10s -> 3s per explicit instruction (2026-09-15),
// matching the backend's own interval drop.
private const val AUTO_REFRESH_INTERVAL_MS = 3_000L

/**
 * Reads the LIVE directory of the account's machines and their tabs (each machine's machines/<id>/info, published by
 * its backend's companion_api.py) -- never a hardcoded tab set. Each machine's Caroline has its own, arbitrary tabs
 * (created/renamed/closed freely), so this is the only correct source. Polls automatically while this ViewModel is
 * alive so a tab created on a computer after the app opened still shows up without a manual restart.
 *
 * Mode, rename, clear and close of a tab are commands into that tab's inbox (machines/<id>/tabs/<tab>/inbox): its
 * machine does them, exactly as its own tab menu would, and the next refresh shows the result.
 */
class TabsViewModel(private val repository: CamerlengoRepository = CamerlengoRepository()) : ViewModel() {
    var machines by mutableStateOf<List<MachineInfo>>(emptyList())
        private set
    /** Every tab of every machine, machine by machine. */
    val tabs: List<TabInfo> get() = machines.flatMap { it.tabs }
    var commandError by mutableStateOf<String?>(null)
        private set
    fun clearCommandError() { commandError = null }
    var isLoading by mutableStateOf(true)
        private set
    var error by mutableStateOf<String?>(null)
        private set

    // Per explicit instruction (2026-09-26), after a real glitch: the very
    // FIRST poll on cold start can lose a one-off race against the process's
    // own network/DNS warmup (UnknownHostException, message like "Unable to
    // resolve host ...") and fail on its own -- before the 2026-09-16 fix
    // below even applies, since tabs is still empty at that point. That
    // surfaced a scary full-screen error for ~3s, immediately followed by
    // normal content once the next poll succeeded. One early failure while
    // tabs is still empty is now tolerated silently (falls through to the
    // plain "No tabs yet" branch instead) -- only two in a row surfaces the
    // real error screen, same "don't tear down the UI over one flaky tick"
    // reasoning as below, just extended to the empty-list case too.
    private var consecutiveEmptyLoadFailures = 0

    init {
        viewModelScope.launch {
            while (isActive) {
                refreshOnce()
                delay(AUTO_REFRESH_INTERVAL_MS)
            }
        }
    }

    fun refresh() {
        viewModelScope.launch { refreshOnce() }
    }

    private suspend fun refreshOnce() {
        try {
            val now = System.currentTimeMillis()
            machines = repository.listMine("machines").mapNotNull { id ->
                (repository.getMine("machines/$id/info") as? Map<*, *>)?.let { MachineInfo.parse(id, it, now) }
            }.filter { it.tabs.isNotEmpty() }.sortedBy { it.host.lowercase() }
            Logger.i("TabsViewModel.refreshOnce: ${machines.size} machine(s), ${tabs.size} tab(s)")
            error = null
            consecutiveEmptyLoadFailures = 0
        } catch (exc: Exception) {
            Logger.e("TabsViewModel refresh failed", exc)
            // Bug fix (2026-09-16), confirmed live: this used to
            // unconditionally set `error` on ANY failed poll -- and
            // CompanionTabsScreen renders a non-null error as a full-screen
            // replacement for the tabs+ChatScreen branch, tearing ChatScreen
            // completely out of composition on a single transient hiccup
            // (one flaky network tick out of many). That silently destroyed
            // every bit of ChatScreen's own local state, including an
            // in-flight attachment-picker registration -- confirmed live:
            // picking a file, then a routine 3s poll failing while the
            // system picker was still open, orphaned the pick entirely with
            // no error shown to the user, because the NEW ChatScreen
            // instance that replaced the old one never called
            // attachmentPicker.launch() itself. Once we have a real tabs
            // list, a refresh failure is background noise -- log it, keep
            // showing the last known list (same "best-effort, keep last
            // value" pattern ChatViewModel.refreshStatus() already uses).
            // Only surface the error screen when there's nothing to fall
            // back to yet (the very first load).
            if (tabs.isEmpty()) {
                consecutiveEmptyLoadFailures++
                if (consecutiveEmptyLoadFailures >= 2) {
                    error = exc.message ?: "Couldn't load tabs."
                }
            }
        } finally {
            isLoading = false
        }
    }

    /** Why a command cannot go to the tab, null when it can (the same checks as backend remote_tabs.command_error). */
    fun commandProblem(tab: TabInfo, op: String, mode: String? = null, name: String? = null): String? = when (op) {
        "mode" -> if (tab.available[mode] == true) null else "$mode is not available on that computer."
        "rename" -> if (name.isNullOrBlank()) "A name is needed." else null
        "close" -> if (tab.closable) null else "The last tab of a computer is not closed."
        "clear" -> null
        else -> "unknown command: $op"
    }

    /** Mode, rename, clear or close of a tab: written into its inbox, done by its machine. */
    fun command(tab: TabInfo, op: String, mode: String? = null, name: String? = null) {
        commandProblem(tab, op, mode, name)?.let { commandError = it; return }
        viewModelScope.launch {
            try {
                val id = UUID.randomUUID().toString().replace("-", "")
                val payload = buildMap<String, Any> {
                    put("op", op)
                    if (op == "mode" && mode != null) put("mode", mode)
                    if (op == "rename" && name != null) put("name", name.trim().take(80))
                    put("ts", System.currentTimeMillis())
                    put("from", "phone")
                }
                repository.setMine("machines/${tab.machine}/tabs/${tab.id}/inbox/$id", payload)
                Logger.i("sent $op to tab ${tab.machine}/${tab.id} ($id)")
                refreshOnce()
            } catch (exc: Exception) {
                Logger.e("command $op failed for tab ${tab.machine}/${tab.id}", exc)
                commandError = exc.message ?: "The command was not sent."
            }
        }
    }
}
