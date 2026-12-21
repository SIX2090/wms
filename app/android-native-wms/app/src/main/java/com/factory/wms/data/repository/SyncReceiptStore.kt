package com.factory.wms.data.repository

import android.content.Context
import android.content.SharedPreferences
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.api.SubmissionDelivery
import com.factory.wms.data.model.SyncReceipt
import com.google.gson.Gson
import java.io.IOException
import java.security.MessageDigest

internal class SyncReceiptStore(private val context: Context) {
    private val gson = com.factory.wms.data.api.WmsGson.instance

    private fun preferences(server: String, userId: Int): SharedPreferences {
        val owner = MessageDigest.getInstance("SHA-256").digest(server.toByteArray())
            .joinToString("") { "%02x".format(it) }
        return context.getSharedPreferences("wms_sync_${owner}_$userId", Context.MODE_PRIVATE)
    }

    fun track(session: RetrofitClient.SessionSnapshot, requestId: String, delivery: SubmissionDelivery) {
        val server = session.ownerServer ?: return
        val userId = session.userId ?: return
        val prefs = preferences(server, userId)
        val key = "sent:$requestId"
        delivery.mayHaveReachedServer = prefs.getBoolean(key, false)
        delivery.rememberDispatch = {
            // Persist before sending so an app restart or another connection failure cannot
            // turn an uncertain first attempt into a claim that the server never posted it.
            if (!prefs.edit().putBoolean(key, true).commit()) {
                throw IOException("无法保存本次提交标记，请保留本页重试")
            }
        }
    }

    fun clearDispatch(session: RetrofitClient.SessionSnapshot, requestId: String) {
        val server = session.ownerServer ?: return
        val id = session.userId ?: return
        preferences(server, id).edit().remove("sent:$requestId").apply()
    }

    fun list(server: String?, userId: Int?): List<SyncReceipt> {
        if (server == null || userId == null) return emptyList()
        val json = preferences(server, userId).getString("recent", null) ?: return emptyList()
        return runCatching {
            gson.fromJson(json, Array<SyncReceipt>::class.java)?.toList().orEmpty()
        }.getOrDefault(emptyList())
    }

    // All writers are serialized by OfflineQueueManager.syncMutex. Replace a repeated
    // acknowledgement by key if the app stopped between this durable write and queue deletion.
    fun record(server: String, userId: Int, receipt: SyncReceipt) {
        val recent = (listOf(receipt) + list(server, userId).filter { it.requestId != receipt.requestId }).take(20)
        if (!preferences(server, userId).edit().putString("recent", gson.toJson(recent))
                .remove("sent:${receipt.requestId}").commit()) {
            throw IOException("服务器已接收，本机回执未保存，请用原记录重试")
        }
    }
}
