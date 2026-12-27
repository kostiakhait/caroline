package com.partnerssolutions.caroline.companion

import com.partnerssolutions.caroline.companion.data.model.MachineInfo
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** The account's machines as each publishes itself in machines/<id>/info (backend companion_api.machine_info). */
class MachineInfoTest {
    private val raw = mapOf(
        "host" to "MacBook",
        "seen" to 1_000_000.0,
        "tabs" to listOf(
            mapOf("id" to "1", "name" to "Ферма", "mode" to "claude", "available" to mapOf("claude" to true, "sw" to false), "state" to "working", "reason" to ""),
            mapOf("id" to "2", "name" to "", "mode" to "openai", "available" to mapOf("openai" to true), "state" to "error", "reason" to "limit"),
            mapOf("id" to "ratatosk", "name" to "not a chat tab"),
        ),
    )

    @Test
    fun tabsWithTheirLampsModesAndNames() {
        val m = MachineInfo.parse("m1", raw, now = 1_000_000L + 1000)
        assertTrue(m.online)
        assertEquals("MacBook", m.host)
        assertEquals(listOf("1", "2"), m.tabs.map { it.id })
        assertEquals(listOf("Ферма", "Tab 2"), m.tabs.map { it.name })
        assertEquals(listOf("green-blink", "red"), m.tabs.map { it.lamp(m.online) })
        assertEquals(true, m.tabs[0].available["claude"])
        assertEquals(false, m.tabs[0].available["sw"])
        assertTrue(m.tabs.all { it.closable })
    }

    @Test
    fun aMachineNotHeardFromForTwoRefreshesIsNotOnlineAndItsLampsAreYellow() {
        val m = MachineInfo.parse("m1", raw, now = 1_000_000L + MachineInfo.ONLINE_FOR_MS + 1)
        assertFalse(m.online)
        assertEquals(listOf("yellow", "yellow"), m.tabs.map { it.lamp(m.online) })
    }

    @Test
    fun theLastTabOfAMachineIsNotClosable() {
        val one = raw + ("tabs" to listOf(mapOf("id" to "1", "name" to "Работа")))
        assertFalse(MachineInfo.parse("m1", one).tabs.single().closable)
    }
}
