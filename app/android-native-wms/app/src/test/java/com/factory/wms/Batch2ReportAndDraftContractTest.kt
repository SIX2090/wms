package com.factory.wms

import android.app.Application
import androidx.room.Room
import androidx.test.core.app.ApplicationProvider
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.api.WmsApiService
import com.factory.wms.data.local.AppDatabase
import com.factory.wms.data.local.PendingOperationEntity
import com.factory.wms.data.model.ApiEnvelope
import com.factory.wms.data.model.InOutDetailItem
import com.factory.wms.data.model.InboundDraftLine
import com.factory.wms.data.model.InboundDraftRequest
import com.factory.wms.data.model.InboundRequest
import com.factory.wms.data.model.OutboundRequest
import com.factory.wms.data.model.ScanLine
import com.factory.wms.data.model.StockLedgerItem
import com.factory.wms.data.model.SubmitResult
import com.factory.wms.data.repository.OfflineQueueManager
import com.factory.wms.data.repository.WmsRepository
import com.factory.wms.ui.screens.inOutDetailMovementDisplay
import com.factory.wms.ui.screens.stockLedgerMovementDisplay
import com.factory.wms.ui.screens.stockLedgerReferenceLabel
import com.google.gson.Gson
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import retrofit2.Response
import java.lang.reflect.Proxy
import java.util.concurrent.Executor

/**
 * Android 审计第二批客户端回归测试：
 * 1. AND-DEF-04 / 业务决定第 3 条：台账与出入库明细对「入库更正 (-2)」保留有符号数量且不标为实际出库；
 * 2. AND-DEF-06：选 B 仓断网入队后重放时，严格保留 B 仓（WHB）送达后端，不串回默认 A 仓；
 * 3. AND-DEF-10/11：AI 入库草稿请求保留 supplier_name，出库请求保留 remark。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class)
class Batch2ReportAndDraftContractTest {
    private val server = "https://batch2-contract.example.invalid/"
    private lateinit var db: AppDatabase
    private lateinit var scope: CoroutineScope
    private val gson = Gson()

    @Before
    fun before() {
        RetrofitClient.onUnauthorized = null
        RetrofitClient.setSession(server, "synthetic-wh", 31)
        db = Room.inMemoryDatabaseBuilder(ApplicationProvider.getApplicationContext(), AppDatabase::class.java)
            .allowMainThreadQueries()
            .setQueryExecutor(Executor { it.run() })
            .setTransactionExecutor(Executor { it.run() })
            .build()
        scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
    }

    @After
    fun after() {
        scope.cancel()
        db.close()
        RetrofitClient.setSession("", null)
    }

    @Test
    fun `stock ledger renders inbound correction without treating it as actual outbound`() {
        val corr = StockLedgerItem(
            date = "2025-11-15",
            referenceType = "入库单（入库更正）",
            referenceNo = "IN-NOV-CORR",
            inQuantity = -2.0,
            outQuantity = 0.0,
            quantity = -2.0,
            balanceQuantity = 8.0
        )
        val display = stockLedgerMovementDisplay(corr)
        assertEquals("-2", display.text)
        assertEquals("入库更正", display.directionDescription)
        assertFalse(display.isActualOutbound)
        assertTrue(display.isCorrection)
        assertFalse(display.showArrow)
        assertEquals("入库单（入库更正） · IN-NOV-CORR", stockLedgerReferenceLabel(corr, display))
        val legacyCorr = corr.copy(referenceType = "入库单")
        assertEquals("入库单（入库更正） · IN-NOV-CORR", stockLedgerReferenceLabel(legacyCorr, display))

        val actualOut = StockLedgerItem(
            date = "2025-12-02",
            referenceType = "采购退货出库",
            referenceNo = "PR-DEC-RET",
            inQuantity = 0.0,
            outQuantity = 2.0,
            quantity = -2.0,
            balanceQuantity = 8.0
        )
        val outDisplay = stockLedgerMovementDisplay(actualOut)
        assertEquals("-2", outDisplay.text)
        assertEquals("出库方向", outDisplay.directionDescription)
        assertTrue(outDisplay.isActualOutbound)
        assertFalse(outDisplay.isCorrection)
        assertTrue(outDisplay.showArrow)
    }

    @Test
    fun `in out detail distinguishes inbound correction from actual outbound`() {
        val corr = InOutDetailItem(
            id = 1,
            createdAt = "2025-12-02 10:00:00",
            materialCode = "M-RPT-CORR",
            materialName = "跨月更正料",
            unit = "件",
            transactionType = "adjust_in_item",
            transactionTypeLabel = "入库更正",
            quantity = -2.0,
            direction = "in"
        )
        val corrDisplay = inOutDetailMovementDisplay(corr)
        assertEquals("-2 件", corrDisplay.qtyText)
        assertEquals("入库更正", corrDisplay.directionDescription)
        assertFalse(corrDisplay.isActualOutbound)
        assertTrue(corrDisplay.isCorrection)

        val actualOut = InOutDetailItem(
            id = 2,
            createdAt = "2025-12-02 14:00:00",
            materialCode = "M-RPT-RET",
            materialName = "跨月退货料",
            unit = "件",
            transactionType = "out",
            transactionTypeLabel = "采购退货出库",
            quantity = -2.0,
            direction = "out"
        )
        val outDisplay = inOutDetailMovementDisplay(actualOut)
        assertEquals("-2 件", outDisplay.qtyText)
        assertEquals("出库方向", outDisplay.directionDescription)
        assertTrue(outDisplay.isActualOutbound)
        assertFalse(outDisplay.isCorrection)
    }

    @Test
    fun `inbound draft and outbound requests serialize supplier_name and remark`() {
        val draftReq = InboundDraftRequest(
            lines = listOf(InboundDraftLine(materialCode = "M-6204", quantity = 100.0)),
            businessType = "采购入库",
            warehouseCode = "WHB",
            supplierName = "鑫达轴承厂"
        )
        val draftJson = gson.toJson(draftReq)
        assertTrue(draftJson.contains("\"supplier_name\":\"鑫达轴承厂\""))
        assertTrue(draftJson.contains("\"warehouse_code\":\"WHB\""))

        val outReq = OutboundRequest(
            lines = listOf(ScanLine(material_code = "M-RMK-01", quantity = 2.0)),
            warehouse = "WHB",
            warehouseCode = "WHB",
            remark = "车间三号线急领"
        )
        val outJson = gson.toJson(outReq)
        assertTrue(outJson.contains("\"remark\":\"车间三号线急领\""))
        assertTrue(outJson.contains("\"warehouse_code\":\"WHB\""))
    }

    @Test
    fun `offline replay preserves selected warehouse B without falling back to default A`() = runBlocking {
        var replayedRequest: InboundRequest? = null
        val manager = OfflineQueueManager(db.pendingOperationDao(), { session ->
            RetrofitClient.apiServiceFor(session)
            @Suppress("UNCHECKED_CAST")
            (Proxy.newProxyInstance(
                WmsApiService::class.java.classLoader,
                arrayOf(WmsApiService::class.java)
            ) { _, method, args ->
                check(method.name == "submitInbound")
                replayedRequest = args?.get(1) as InboundRequest
                Response.success(
                    ApiEnvelope(
                        status = "success",
                        success = true,
                        msg = "入库提交成功",
                        message = "入库提交成功",
                        data = SubmitResult(id = 101, order_no = "IN-REPLAY-B", check_no = null)
                    )
                )
            } as WmsApiService)
        }, { true }, emptyFlow(), scope)

        val queued = manager.enqueue(
            requestId = "replay-whb-001",
            operationType = PendingOperationEntity.TYPE_INBOUND,
            payload = InboundRequest(
                lines = listOf(ScanLine(material_code = "M-WH-01", quantity = 3.0)),
                warehouse = "WHB",
                warehouseCode = "WHB"
            ),
            warehouseCode = "WHB",
            summary = "入库 1 项",
            session = RetrofitClient.sessionSnapshot()
        )
        assertTrue(queued)

        manager.doSync()
        assertEquals("WHB", replayedRequest?.warehouseCode)
        assertEquals("WHB", replayedRequest?.warehouse)
        assertEquals(0, manager.pendingCount.value)
    }

    @Test
    fun `daily report rejects blank warehouse id on client side`() = runBlocking {
        val repo = WmsRepository(ApplicationProvider.getApplicationContext())
        val result = repo.getDailyReport(type = "purchase_in", date = "2025-11-15", warehouseId = "   ")
        assertTrue(result.isFailure)
        assertEquals("请选择仓库", result.exceptionOrNull()?.message)
    }
}
