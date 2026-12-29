package com.partnerssolutions.caroline.companion

import com.partnerssolutions.caroline.companion.data.companion.PollLoop
import com.partnerssolutions.caroline.companion.data.companion.pendingRequests
import com.partnerssolutions.caroline.companion.data.companion.stuckLoops
import org.junit.Assert.assertEquals
import org.junit.Test

class RequestQueueTest {
    @Test
    fun newestFirstWithoutAnsweredAndExpired() {
        val entries = linkedMapOf(
            "old" to mapOf("op" to "list"),
            "answered" to mapOf("op" to "list"),
            "expired" to mapOf("op" to "list", "expiresAt" to 999.0),
            "new" to mapOf("op" to "search", "expiresAt" to 2000.0),
        )
        assertEquals(listOf("new", "old"), pendingRequests(entries, setOf("answered"), 1000L).map { it.first })
    }

    @Test
    fun aLoopThatStoppedIsNamed() {
        val now = 1_000_000L
        val ticks = mapOf(PollLoop.PRESENCE to now - 1000, PollLoop.SMS to now - 200_000, PollLoop.REQUESTS to now)
        assertEquals(listOf(PollLoop.SMS), stuckLoops(ticks, now))
    }
}
