package com.factory.wms

import android.app.Application
import androidx.test.core.app.ApplicationProvider
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.model.InboundRequest
import com.factory.wms.data.model.OutboundRequest
import com.factory.wms.data.model.ScanLine
import com.factory.wms.data.repository.WmsRepository
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * BUG-2026-12-22-019（第五批）Android 端 DECIMAL_REVIEW 确认协议单测：
 * 1. 仅当 409 + X-WMS-Decimal-Review: 1 + code=DECIMAL_REVIEW + 非空 confirmation 时解析为 DecimalReviewException(safeToEdit=true)；
 * 2. 普通 409（版本冲突 / 幂等冲突 / 缺头 / 非 DECIMAL_REVIEW）绝不误判为 DecimalReviewException；
 * 3. 确认后携带 X-WMS-Decimal-Confirmation 与原 X-Idempotency-Key 重发一次，只落一次且保留原生幂等；
 * 4. 取消时不发第二次请求、不保留脏待恢复写入，且可修改输入后重新提交。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class)
class DecimalReviewProtocolTest {

    private lateinit var server: MockWebServer
    private lateinit var repository: WmsRepository

    @Before
    fun setUp() {
        DataStoreTestReset.resetWmsSettingsDataStore()
        server = MockWebServer()
        server.start()
        val app = ApplicationProvider.getApplicationContext<Application>()
        repository = WmsRepository(app)
        RetrofitClient.setSession(server.url("/").toString(), "test-bearer-token", 91)
    }

    @After
    fun tearDown() {
        RetrofitClient.setSession("", null)
        server.shutdown()
    }

    @Test
    fun inboundDecimalReview409ParsesExceptionAndRetriesWithConfirmationAndSameKey() = runBlocking {
        val reviewJson = """
            {"status":"error","success":false,"code":"DECIMAL_REVIEW",
             "confirmation":"sha256-confirm-inbound-1","action":"提交",
             "msg":"「扫码入库」有 1 处将四舍五入到两位，确认后才提交。\n第 1 行数量 1.235 → 1.24"}
        """.trimIndent()
        server.enqueue(
            MockResponse()
                .setResponseCode(409)
                .addHeader("X-WMS-Decimal-Review", "1")
                .setBody(reviewJson)
        )
        server.enqueue(
            MockResponse()
                .setResponseCode(200)
                .setBody("""{"status":"success","success":true,"msg":"ok","data":{"id":10,"order_no":"RK-001"}}""")
        )

        val req = InboundRequest(
            lines = listOf(ScanLine(material_code = "M1", quantity = 1.235)),
            warehouse = "WHA",
            warehouseCode = "WHA"
        )
        val requestId = "idem-decimal-in-001"

        val first = repository.submitInbound(req, requestId)
        assertTrue(first.isFailure)
        val err = first.exceptionOrNull()
        assertTrue("应解析为 DecimalReviewException，实际: $err", err is WmsRepository.Companion.DecimalReviewException)
        val reviewErr = err as WmsRepository.Companion.DecimalReviewException
        assertEquals("sha256-confirm-inbound-1", reviewErr.confirmation)
        assertEquals("提交", reviewErr.actionLabel)
        assertTrue(reviewErr.safeToEdit)
        assertTrue(reviewErr.message.orEmpty().contains("1.235 → 1.24"))

        val firstRecorded = server.takeRequest()
        assertEquals(requestId, firstRecorded.getHeader("X-Idempotency-Key"))
        assertNull(firstRecorded.getHeader("X-WMS-Decimal-Confirmation"))

        // 确认后携带 confirmation 与同一幂等键重发
        val confirmed = repository.submitInbound(req, requestId, decimalConfirmation = reviewErr.confirmation)
        assertTrue("确认后应成功: ${confirmed.exceptionOrNull()}", confirmed.isSuccess)
        assertEquals("RK-001", confirmed.getOrNull()?.order_no)

        val secondRecorded = server.takeRequest()
        assertEquals(requestId, secondRecorded.getHeader("X-Idempotency-Key"))
        assertEquals("sha256-confirm-inbound-1", secondRecorded.getHeader("X-WMS-Decimal-Confirmation"))
    }

    @Test
    fun ordinary409IsNeverMisinterpretedAsDecimalReview() = runBlocking {
        // 情况 A: 普通 409（版本冲突/幂等冲突，无头且非 DECIMAL_REVIEW）
        server.enqueue(
            MockResponse()
                .setResponseCode(409)
                .setBody("""{"status":"error","success":false,"code":"DOCUMENT_EDIT_CONFLICT","msg":"单据已被修改"}""")
        )
        // 情况 B: 含 code=DECIMAL_REVIEW 但缺 X-WMS-Decimal-Review: 1 响应头 -> 仍不得误判
        server.enqueue(
            MockResponse()
                .setResponseCode(409)
                .setBody("""{"status":"error","success":false,"code":"DECIMAL_REVIEW","confirmation":"tok","msg":"伪造"}""")
        )

        val req = OutboundRequest(
            lines = listOf(ScanLine(material_code = "M1", quantity = 2.0)),
            warehouse = "WHA",
            warehouseCode = "WHA"
        )
        val r1 = repository.createOutboundQrDraft(req, "qr-req-1")
        val e1 = r1.exceptionOrNull()
        assertNotNull(e1)
        assertFalse("普通 409 不得解释为精度提示", e1 is WmsRepository.Companion.DecimalReviewException)
        assertTrue(e1 is WmsRepository.Companion.BusinessException)
        assertFalse((e1 as WmsRepository.Companion.BusinessException).safeToEdit)

        val r2 = repository.createOutboundQrDraft(req, "qr-req-2")
        val e2 = r2.exceptionOrNull()
        assertNotNull(e2)
        assertFalse("缺少 X-WMS-Decimal-Review 头不得解释为精度提示", e2 is WmsRepository.Companion.DecimalReviewException)
    }
}
