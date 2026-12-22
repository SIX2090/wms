package com.factory.wms.ui.viewmodel.scan

import androidx.compose.runtime.Immutable
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

/** Keep a small owner-scoped write alive across navigation destroying a screen ViewModel. */
internal object QuantityDraftWriteFence {
    private val scope = CoroutineScope(SupervisorJob())
    private val jobs = mutableMapOf<String, Job>()
    private var nextVersion = 0L
    private val recoveries = mutableMapOf<String, Pair<Long, Any>>()

    fun record(key: String, snapshot: Any) = synchronized(jobs) {
        nextVersion += 1
        recoveries[key] = nextVersion to snapshot
    }
    fun recovery(key: String): Any? = synchronized(jobs) { recoveries[key]?.second }
    fun version(key: String): Long? = synchronized(jobs) { recoveries[key]?.first }
    fun saved(key: String, version: Long?) = synchronized(jobs) {
        if (version != null && recoveries[key]?.first == version) recoveries.remove(key)
    }
    fun discard(key: String) = synchronized(jobs) { recoveries.remove(key) }

    fun enqueue(key: String, write: suspend () -> Unit) {
        synchronized(jobs) {
            val previous = jobs[key]
            val job = scope.launch(context = Dispatchers.Main.immediate, start = CoroutineStart.LAZY) { previous?.join(); write() }
            jobs[key] = job
            job.invokeOnCompletion { synchronized(jobs) { if (jobs[key] === job) jobs.remove(key) } }
            job.start()
        }
    }

    fun hasPendingWrites(): Boolean = synchronized(jobs) { jobs.isNotEmpty() }

    suspend fun await(key: String) {
        while (true) {
            val job = synchronized(jobs) { jobs[key] } ?: return
            job.join()
        }
    }
}

/** Test fixture must finish app-scoped writes before closing its isolated DataStore. */
internal fun hasPendingQuantityDraftWrites(): Boolean = QuantityDraftWriteFence.hasPendingWrites()

@Immutable
data class OutboundQrSessionState(
    val orderId: Long,
    val orderNo: String,
    val businessType: String,
    val purpose: String = "",
    val warehouseLabel: String = "",
    val presetPickerName: String = "",
    val lineCount: Int = 0,
    val totalQuantity: Double = 0.0,
    val qrPngBase64: String,
    val confirmUrl: String = "",
    val expiresAt: String = "",
    val remainingSeconds: Int = 300,
    val ttlSeconds: Int = 300,
    val status: String = "pending", // pending / confirmed / expired / cancelled
    val confirmedBy: String = "",
    val isPolling: Boolean = false,
    val isRefreshing: Boolean = false,
    val isCancelling: Boolean = false,
    val error: String? = null
)

/** 提交成功后可再次触发打印的单据信息。 */
@Immutable
data class SubmittedPrintInfo(
    /** out_order / in_order */
    val jobType: String,
    /** 单据主键 ID */
    val targetId: Int,
    val orderNo: String?
)
