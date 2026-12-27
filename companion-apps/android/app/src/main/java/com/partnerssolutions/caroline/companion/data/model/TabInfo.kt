package com.partnerssolutions.caroline.companion.data.model

/**
 * One chat tab of one of the account's machines, as that machine publishes it in machines/<machine>/info (backend
 * companion_api.py machine_info, 2026-12-27: each machine its own tabs, so two machines never mix under one number).
 * Neither the set of tabs nor their names are ever hardcoded here -- always read live from the machines.
 */
data class TabInfo(
    val machine: String,
    val id: String,
    val name: String,
    /** "claude" | "sw" | "openai" -- the mode the machine runs the tab in. */
    val mode: String,
    /** The modes the tab can be switched to on its machine. */
    val available: Map<String, Boolean>,
    /** The lamp state of the tab's status bar: "ready" | "working" | "recovering" | "error". */
    val state: String,
    val reason: String,
    /** A machine always keeps one tab: its last one is not closed. */
    val closable: Boolean,
) {
    /** The lamp the desktop's status bar shows (chat.js updateBackendLamp). */
    fun lamp(online: Boolean): String = when {
        !online -> "yellow"
        state == "error" -> "red"
        state == "recovering" -> "yellow"
        state == "working" -> "green-blink"
        else -> "green"
    }
}

/** One machine of the account and its tabs (machines/<id>/info). */
data class MachineInfo(
    val id: String,
    val host: String,
    /** When the machine last published its info (ms). */
    val seen: Long,
    val online: Boolean,
    val tabs: List<TabInfo>,
) {
    companion object {
        /** A machine is online while its info is younger than two of its refreshes (backend remote_tabs.online_for_s:
         * 2 x companion_api.TAB_LIST_REFRESH_S, 300 s). */
        const val ONLINE_FOR_MS = 2 * 300_000L

        fun parse(id: String, raw: Map<*, *>, now: Long = System.currentTimeMillis()): MachineInfo {
            val seen = (raw["seen"] as? Number)?.toLong() ?: 0L
            val entries = (raw["tabs"] as? List<*>).orEmpty().mapNotNull { it as? Map<*, *> }
                .filter { (it["id"] as? String)?.all(Char::isDigit) == true }
            val tabs = entries.map { t ->
                val tabId = t["id"] as String
                TabInfo(
                    machine = id,
                    id = tabId,
                    name = (t["name"] as? String)?.ifBlank { null } ?: "Tab $tabId",
                    mode = t["mode"] as? String ?: "claude",
                    available = (t["available"] as? Map<*, *>).orEmpty().entries
                        .mapNotNull { (k, v) -> (k as? String)?.let { it to (v == true) } }.toMap(),
                    state = t["state"] as? String ?: "ready",
                    reason = t["reason"] as? String ?: "",
                    closable = entries.size > 1,
                )
            }
            return MachineInfo(id, (raw["host"] as? String)?.ifBlank { null } ?: id.take(8), seen, now - seen <= ONLINE_FOR_MS, tabs)
        }
    }
}
