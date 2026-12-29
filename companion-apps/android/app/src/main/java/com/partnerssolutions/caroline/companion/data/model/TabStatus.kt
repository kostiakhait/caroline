package com.partnerssolutions.caroline.companion.data.model

/**
 * The tab's lamp/status-bar state as its machine publishes it in machines/<machine>/info (backend companion_api.py
 * _sync_machine_info, sourced from chat_session.py's own _compute_public_status() -- the SAME value that drives the
 * desktop app's status lamp + status-bar text). state is one of "ready" | "working" | "recovering" | "error"; reason is
 * a short human-readable explanation, non-empty only for "recovering"/"error". A machine that is not online shows
 * "recovering" with the time it was last seen.
 */
data class TabStatus(
    val state: String,
    val reason: String,
) {
    companion object {
        val READY = TabStatus("ready", "")
    }
}
