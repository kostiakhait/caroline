package com.partnerssolutions.caroline.companion.data.companion

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.telephony.SubscriptionManager
import androidx.core.content.ContextCompat
import com.partnerssolutions.caroline.companion.util.Logger

/** One active SIM (or eSIM) of this phone. [subId] is Android's subscription id: what SmsManager
 * and the sub_id column of content://sms use to name it. [number] is the number the user typed for
 * this SIM in the setup screen, else what Android reports (often nothing). */
data class SimCard(
    val subId: Int,
    val slot: Int,
    val number: String?,
    val carrier: String?,
    val name: String?,
    val defaultSms: Boolean,
) {
    fun toWire(): Map<String, Any?> = mapOf(
        "subId" to subId, "slot" to slot, "number" to number,
        "carrier" to carrier, "name" to name, "defaultSms" to defaultSms,
    )
}

/** The phone's SIM cards, so Caroline can send from any of them, not only from the default one. */
object SimCards {

    /** Every active SIM, by slot. Empty without READ_PHONE_STATE or when Android gives nothing. */
    fun list(context: Context): List<SimCard> {
        if (ContextCompat.checkSelfPermission(context, Manifest.permission.READ_PHONE_STATE) != PackageManager.PERMISSION_GRANTED) {
            return emptyList()
        }
        return try {
            val subManager = context.getSystemService(SubscriptionManager::class.java) ?: return emptyList()
            val defaultSms = SubscriptionManager.getDefaultSmsSubscriptionId()
            val infos = subManager.activeSubscriptionInfoList ?: return emptyList()
            infos.sortedBy { it.simSlotIndex }.map { info ->
                SimCard(
                    subId = info.subscriptionId,
                    slot = info.simSlotIndex,
                    number = CompanionPrefs.simNumber(info.subscriptionId) ?: detectedNumber(context, subManager, info),
                    carrier = info.carrierName?.toString()?.takeIf { it.isNotBlank() },
                    name = info.displayName?.toString()?.takeIf { it.isNotBlank() },
                    defaultSms = info.subscriptionId == defaultSms,
                )
            }
        } catch (exc: Exception) {
            Logger.w("SimCards.list: failed", exc)
            emptyList()
        }
    }

    /** subId -> number, for tagging every synced message with the number it came to or went from. */
    fun numbersBySubId(context: Context): Map<Int, String?> = list(context).associate { it.subId to it.number }

    private fun detectedNumber(context: Context, subManager: SubscriptionManager, info: android.telephony.SubscriptionInfo): String? {
        if (ContextCompat.checkSelfPermission(context, Manifest.permission.READ_PHONE_NUMBERS) != PackageManager.PERMISSION_GRANTED) {
            return null
        }
        return try {
            if (Build.VERSION.SDK_INT >= 33) subManager.getPhoneNumber(info.subscriptionId).takeIf { it.isNotBlank() }
            else @Suppress("DEPRECATION") info.number?.takeIf { it.isNotBlank() }
        } catch (exc: Exception) {
            Logger.w("SimCards.detectedNumber(subId=${info.subscriptionId}): failed", exc)
            null
        }
    }
}
