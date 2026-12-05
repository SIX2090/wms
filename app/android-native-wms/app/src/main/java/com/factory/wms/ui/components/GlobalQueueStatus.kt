package com.factory.wms.ui.components

import androidx.compose.foundation.layout.padding
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.ui.viewmodel.sync.SyncStatusViewModel

/** Share the existing queue's read-only status outside the scan screens. */
@Composable
internal fun GlobalQueueStatus(
    session: RetrofitClient.SessionSnapshot,
    syncViewModel: SyncStatusViewModel = viewModel(),
    receiptsOnly: Boolean = false,
    /**
     * 2026-12-05：「我的」页只在确有待同步/失败记录时占位。
     *
     * 该页没有作业上下文，空横幅与「最近补传结果」入口属于无上下文占位；
     * 但 needsReview（需人工核实的旧记录）与读取失败仍照常显示——
     * 那是真需要人处理的状态，收敛掉会漏告警。
     */
    onlyWhenPending: Boolean = false
) {
    if (receiptsOnly) {
        LaunchedEffect(session.generation) { syncViewModel.bindSession(session) }
    } else {
        PendingNativeWriteStatus(session, syncViewModel)
    }
    val queueState by syncViewModel.queueUiState.collectAsStateWithLifecycle()
    if (queueState.readError) {
        if (!receiptsOnly) PendingSyncBanner(0, 0, {}, readError = true, canRetry = false,
            modifier = Modifier.padding(horizontal = 12.dp, vertical = 4.dp))
        return
    }
    val snapshot = queueState.snapshot ?: return
    val display = snapshot.forSession(session)
    if (onlyWhenPending && display.pendingCount == 0 && display.failedCount == 0 &&
        !display.needsReview && !display.readError) return
    if (!receiptsOnly) PendingSyncBanner(display.pendingCount, display.failedCount, { syncViewModel.retryFailed() },
        message = display.bannerMessage, canRetry = display.canRetry,
        needsReview = display.needsReview, readError = display.readError,
        modifier = Modifier.padding(horizontal = 12.dp, vertical = 4.dp))
    key(session.generation) {
        SyncReceiptHistory(display.receipts) { receipt -> syncViewModel.loadReceiptDetail(session, receipt) }
    }
}
