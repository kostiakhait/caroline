package com.partnerssolutions.caroline.companion

import android.Manifest
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.partnerssolutions.caroline.companion.data.companion.CompanionPrefs
import com.partnerssolutions.caroline.companion.data.companion.SimCards
import com.partnerssolutions.caroline.companion.data.sms.SmsRepository
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith

/** On an EMULATOR only (it sends a text): the SIMs of the phone, the SIM on every message, a send from a named SIM.
 * Before it: adb emu sms send 15550102030 "hello sim" */
@RunWith(AndroidJUnit4::class)
class SimCardsDeviceTest {
    private val context = InstrumentationRegistry.getInstrumentation().targetContext

    @Before
    fun setUp() {
        for (p in listOf(Manifest.permission.READ_PHONE_STATE, Manifest.permission.READ_PHONE_NUMBERS,
            Manifest.permission.READ_SMS, Manifest.permission.SEND_SMS)) {
            InstrumentationRegistry.getInstrumentation().uiAutomation.grantRuntimePermission(context.packageName, p)
        }
        CompanionPrefs.init(context)
    }

    @Test
    fun simsMessagesAndSend() = runBlocking {
        val sim = SimCards.list(context).first()
        CompanionPrefs.setSimNumber(sim.subId, "+1 919 555 0104")
        assertEquals("+1 919 555 0104", SimCards.list(context).first().number)

        val sms = SmsRepository(context)
        val row = sms.dumpMessages(null).first { it["body"] == "hello sim" }
        assertEquals(sim.subId, row["subId"])
        assertEquals("+1 919 555 0104", row["simNumber"])
        sms.dumpMmsMessages(null)
        sms.searchMms(null, null, 5)
        assertTrue(sms.search("hello", null, 5).isNotEmpty())

        val sent = sms.send("5550102031", "from sim", sim.subId)
        assertTrue(sent.toString(), sent.isSuccess)
        assertTrue(sms.send("5550102031", "no such sim", 987).isFailure)
        CompanionPrefs.setSimNumber(sim.subId, null)
    }
}
