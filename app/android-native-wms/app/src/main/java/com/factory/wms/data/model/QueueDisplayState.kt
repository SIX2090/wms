package com.factory.wms.data.model

import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.local.PendingOperationEntity
import com.factory.wms.data.repository.WmsRepository.Companion.AWAITING_RECEIPT

internal data class SyncReceipt(
    val requestId: String,
    val type: String,
    val warehouse: String,
    val number: String,
    val documentId: Int?,
    val time: Long
) {
    val statusText: String get() = when (type) {
        PendingOperationEntity.TYPE_INBOUND -> "入库已过账"
        PendingOperationEntity.TYPE_OUTBOUND -> "出库已过账"
        else -> "已挂盘点批次"
    }
}

/** Read-only display projection; it does not select or modify requests for replay. */
internal data class QueueDisplayState(
    val server: String? = null,
    val userId: Int? = null,
    val generation: Long = -1,
    val pendingCount: Int = 0,
    val failedCount: Int = 0,
    val needsReview: Boolean = false,
    val readError: Boolean = false,
    val message: String? = null,
    val canRetry: Boolean = false,
    val receipts: List<SyncReceipt> = emptyList()
) {
    val bannerMessage: String?
        get() = message ?: if (pendingCount > 0) "已暂存手机，等待服务器回执；请勿重新开单" else null

    fun forSession(session: RetrofitClient.SessionSnapshot): QueueDisplayState =
        if (!session.token.isNullOrBlank() && server == session.ownerServer &&
            userId == session.userId && generation == session.generation) this else QueueDisplayState()
}

internal fun queueDisplayState(
    rows: List<PendingOperationEntity>,
    session: RetrofitClient.SessionSnapshot
): QueueDisplayState {
    if (session.token.isNullOrBlank() || session.ownerServer == null || session.userId == null) return QueueDisplayState()
    val owned = rows.filter { !it.needsReview && it.ownerServer == session.ownerServer && it.ownerUserId == session.userId }
    val pending = owned.count { it.status == PendingOperationEntity.STATUS_PENDING || it.status == PendingOperationEntity.STATUS_SYNCING }
    val failed = owned.filter { it.isFailed }
    // Unassigned legacy records get only a generic notice; never expose another account's details.
    val review = rows.any { it.needsReview &&
        ((it.ownerServer == null && it.ownerUserId == null) ||
            (it.ownerServer == session.ownerServer && it.ownerUserId == session.userId)) }
    return QueueDisplayState(session.ownerServer, session.userId, session.generation,
        pending, failed.size, review, message = failed.firstOrNull()?.lastError
            ?: AWAITING_RECEIPT.takeIf { owned.any { it.summary == AWAITING_RECEIPT } },
        canRetry = owned.any { it.isFailed || it.status == PendingOperationEntity.STATUS_PENDING })
}
