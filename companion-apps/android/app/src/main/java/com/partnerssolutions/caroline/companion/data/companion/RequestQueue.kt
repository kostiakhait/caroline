package com.partnerssolutions.caroline.companion.data.companion

/** CompanionOpsService's loops; [staleAfterMs] is how long one may make no progress before the
 * service counts as stuck (each network call is itself capped at 60 s, CamerlengoModule). */
enum class PollLoop(val staleAfterMs: Long) {
    PRESENCE(120_000L),
    SMS(180_000L),
    REQUESTS(180_000L),
}

/** The loops that have never run or have stopped making progress. */
fun stuckLoops(lastTicks: Map<PollLoop, Long>, now: Long): List<PollLoop> =
    PollLoop.entries.filter { loop ->
        val last = lastTicks[loop] ?: 0L
        last == 0L || now - last >= loop.staleAfterMs
    }

/** The requests still worth looking at, the newest first: not ones already seen answered, and not
 * ones whose sender has stopped waiting (`expiresAt`, epoch ms; a request without it never expires). */
fun pendingRequests(entries: Map<*, *>, answered: Set<String>, now: Long): List<Pair<String, Map<*, *>>> =
    entries.entries.mapNotNull { (id, value) ->
        val opId = id as? String ?: return@mapNotNull null
        val payload = value as? Map<*, *> ?: return@mapNotNull null
        val expiresAt = (payload["expiresAt"] as? Number)?.toLong()
        if (opId in answered || (expiresAt != null && expiresAt < now)) null else opId to payload
    }.asReversed()
