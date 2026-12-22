package com.factory.wms

import android.app.Application
import android.content.Context
import android.os.Looper
import androidx.lifecycle.ViewModel
import androidx.test.core.app.ApplicationProvider
import com.factory.wms.data.api.DocumentOcrResult
import com.factory.wms.data.api.OcrItem
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.model.InboundRequest
import com.factory.wms.data.model.PersistedQrSessionDraft
import com.factory.wms.data.model.QuantityDraft
import com.factory.wms.data.model.ScanEditDraft
import com.factory.wms.data.model.ScanLine
import com.factory.wms.data.model.WarehouseDto
import com.factory.wms.data.repository.SyncReceiptStore
import com.factory.wms.data.repository.WmsRepository
import com.factory.wms.data.repository.WmsRepository.Companion.OfflineQueuedException
import com.factory.wms.ui.util.MediaAttachmentHelper
import com.factory.wms.ui.viewmodel.ai.AiViewModel
import com.factory.wms.ui.viewmodel.archive.MaterialArchiveViewModel
import com.factory.wms.ui.viewmodel.scan.OutboundQrSessionState
import com.factory.wms.ui.viewmodel.scan.ScanViewModel
import com.factory.wms.ui.viewmodel.voice.CloudAsrVoiceSttEngine
import com.factory.wms.update.UpdateBusinessGate
import com.factory.wms.update.UpdateDownloadClient
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import java.io.ByteArrayInputStream
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

@OptIn(ExperimentalCoroutinesApi::class)
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class)
class MobileAudit20261206FixTest {

    private val main = StandardTestDispatcher()
    private lateinit var app: Application
    private lateinit var stores: NativeAuditLocalStores
    private lateinit var server: MockWebServer
    private lateinit var repo: WmsRepository
    private val models = mutableListOf<ViewModel>()
    private val latches = mutableListOf<CountDownLatch>()

    @Before
    fun setUp() {
        Dispatchers.setMain(main)
        DataStoreTestReset.resetWmsSettingsDataStore()
        app = ApplicationProvider.getApplicationContext()
        stores = NativeAuditLocalStores(app)
        server = MockWebServer()
        server.start()
        val baseUrl = server.url("/").toString().trimEnd('/')
        repo = WmsRepository(app)
        runBlocking {
            repo.saveLoginInfo("tok-audit-20261206", baseUrl, "auditor", "warehouse", 77, null, null)
        }
    }

    @After
    fun tearDown() {
        latches.forEach { it.countDown() }
        latches.clear()
        closeWmsTestViewModels(models) {
            main.scheduler.runCurrent()
            shadowOf(Looper.getMainLooper()).idle()
        }
        models.clear()
        stores.close()
        main.scheduler.runCurrent()
        RetrofitClient.setSession("", null)
        runCatching { server.shutdown() }
        Dispatchers.resetMain()
        DataStoreTestReset.resetWmsSettingsDataStore()
    }

    private fun <T : ViewModel> keep(model: T): T = model.also { models.add(it) }

    private fun jsonOk(dataJson: String): MockResponse =
        MockResponse().setResponseCode(200)
            .addHeader("Content-Type", "application/json")
            .setBody("""{"status":"success","msg":"ok","data":$dataJson}""")

    private fun pumpUntil(label: String, timeoutSec: Long = 8, predicate: () -> Boolean) {
        val deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(timeoutSec)
        while (System.nanoTime() < deadline) {
            main.scheduler.runCurrent()
            shadowOf(Looper.getMainLooper()).idle()
            if (predicate()) return
            Thread.sleep(10)
        }
        main.scheduler.runCurrent()
        shadowOf(Looper.getMainLooper()).idle()
        assertTrue("等待条件超时: $label", predicate())
    }

    private fun createReadyOutboundVm(): ScanViewModel {
        val vm = keep(ScanViewModel(app))
        runBlocking { vm.restoreEditDraft("outbound") }
        val stateField = ScanViewModel::class.java.getDeclaredField("_uiState").apply { isAccessible = true }
        @Suppress("UNCHECKED_CAST")
        val flow = stateField.get(vm) as kotlinx.coroutines.flow.MutableStateFlow<com.factory.wms.ui.viewmodel.scan.ScanUiState>
        flow.value = flow.value.copy(
            selectedWarehouse = WarehouseDto(1, "WH-A", "甲仓", true),
            locationEnabled = false,
            scanLines = listOf(ScanLine("M001", 2.0, material_name = "测试件")),
            totalQuantity = 2.0,
            outboundRemark = "备注测试",
            contractNo = "HT-001",
            outboundReceiver = "外部领用方",
            outboundPurpose = "样品/外借"
        )
        return vm
    }

    @Test
    fun `MOB-AUD-01 pendingSubmissionId 与未确认数量草稿阻断生成扫码确认`() {
        val vm = createReadyOutboundVm()
        val stateField = ScanViewModel::class.java.getDeclaredField("_uiState").apply { isAccessible = true }
        @Suppress("UNCHECKED_CAST")
        val flow = stateField.get(vm) as kotlinx.coroutines.flow.MutableStateFlow<com.factory.wms.ui.viewmodel.scan.ScanUiState>

        flow.value = flow.value.copy(pendingSubmissionId = "pending-direct-req-1")
        vm.createOutboundQrDraft()
        pumpUntil("待核实拦截") { vm.uiState.value.error?.contains("待核实") == true }
        assertEquals(0, server.requestCount)

        flow.value = flow.value.copy(
            pendingSubmissionId = null,
            error = null,
            quantityDrafts = mapOf("4:M0010:" to QuantityDraft("5", 2.0, ""))
        )
        vm.createOutboundQrDraft()
        pumpUntil("未确认数量拦截") { vm.uiState.value.error?.contains("数量修改") == true }
        assertEquals(0, server.requestCount)
    }

    @Test
    fun `MOB-AUD-01 扫码建单失败重试复用同一幂等键且改单后换新键`() {
        val vm = createReadyOutboundVm()
        val qrDraftKeys = mutableListOf<String?>()
        val qrCalls = AtomicInteger(0)
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val path = request.path.orEmpty()
                return when {
                    path.startsWith("/api/material/info") ->
                        jsonOk("""{"code":"M001","name":"测试件","status":"active"}""")
                    path.startsWith("/api/outbound/qr_draft") -> {
                        qrDraftKeys.add(request.getHeader("X-Idempotency-Key"))
                        when (qrCalls.incrementAndGet()) {
                            1 -> MockResponse().setResponseCode(503).setBody("""{"status":"error","msg":"网络超时"}""")
                            2 -> jsonOk(
                                """{"order_id":301,"order_no":"OU202612060301","business_type":"领料单","confirm_url":"https://gd2026.top/m/pick-confirm/t1","qr_png_base64":"iVBORw0KGgo=","expires_at":"2026-12-06 18:00:00","ttl_seconds":300}"""
                            )
                            else -> MockResponse().setResponseCode(503).setBody("""{"status":"error","msg":"暂不可用"}""")
                        }
                    }
                    path.startsWith("/api/outbound/qr_status") ->
                        jsonOk("""{"order_id":301,"order_no":"OU202612060301","status":"pending","remaining_seconds":299}""")
                    else -> MockResponse().setResponseCode(404)
                }
            }
        }

        vm.createOutboundQrDraft()
        pumpUntil("首次失败保留幂等键") { !vm.uiState.value.isLoading && vm.uiState.value.error != null }
        val firstKey = vm.uiState.value.pendingQrRequestId
        assertNotNull(firstKey)

        vm.createOutboundQrDraft()
        pumpUntil("重试成功复用同键") { vm.uiState.value.outboundQrSession?.orderId == 301L }
        assertNull(vm.uiState.value.pendingQrRequestId)
        assertEquals(2, qrDraftKeys.size)
        assertEquals(firstKey, qrDraftKeys[0])
        assertEquals(firstKey, qrDraftKeys[1])
        vm.dismissOutboundQrSession()

        // 改单后应生成新幂等键
        vm.onOutboundRemarkChange("新备注")
        vm.createOutboundQrDraft()
        pumpUntil("改单后失败生成新键") { !vm.uiState.value.isLoading && vm.uiState.value.pendingQrRequestId != null }
        assertNotEquals(firstKey, vm.uiState.value.pendingQrRequestId)
        assertEquals(3, qrDraftKeys.size)
        assertNotEquals(firstKey, qrDraftKeys[2])
    }

    @Test
    fun `MOB-AUD-02 刷新遇到409已完成自动核实闭环清屏且全字段复位`() {
        val vm = createReadyOutboundVm()
        val stateField = ScanViewModel::class.java.getDeclaredField("_uiState").apply { isAccessible = true }
        @Suppress("UNCHECKED_CAST")
        val flow = stateField.get(vm) as kotlinx.coroutines.flow.MutableStateFlow<com.factory.wms.ui.viewmodel.scan.ScanUiState>
        flow.value = flow.value.copy(
            outboundFallbackReason = "未带手机",
            outboundFallbackDetail = "旧原因",
            outboundQrSession = OutboundQrSessionState(
                orderId = 405L,
                orderNo = "OU202612060405",
                businessType = "领料单",
                qrPngBase64 = "iVBORw0KGgo=",
                remainingSeconds = 0,
                status = "expired"
            )
        )
        server.enqueue(MockResponse().setResponseCode(409).setBody("""{"status":"error","msg":"该出库单已完成，无需刷新二维码"}"""))
        server.enqueue(jsonOk("""{"order_id":405,"order_no":"OU202612060405","status":"confirmed","confirmed_by":"张三"}"""))

        vm.refreshOutboundQr()
        pumpUntil("409自动核实闭环") { vm.uiState.value.outboundQrSession == null && vm.uiState.value.submittedPrint != null }
        val after = vm.uiState.value
        assertTrue(after.success.orEmpty().contains("张三"))
        assertTrue(after.scanLines.isEmpty())
        assertEquals("", after.outboundRemark)
        assertEquals("", after.contractNo)
        assertEquals("", after.outboundReceiver)
        assertNull(after.outboundFallbackReason)
        assertNull(after.outboundFallbackDetail)
        assertEquals(405, after.submittedPrint?.targetId)
    }

    @Test
    fun `MOB-AUD-05 倒计时推进不改变草稿快照避免每秒重复写盘`() {
        val vm = createReadyOutboundVm()
        val stateField = ScanViewModel::class.java.getDeclaredField("_uiState").apply { isAccessible = true }
        @Suppress("UNCHECKED_CAST")
        val flow = stateField.get(vm) as kotlinx.coroutines.flow.MutableStateFlow<com.factory.wms.ui.viewmodel.scan.ScanUiState>
        val snapshotMethod = ScanViewModel::class.java.getDeclaredMethod("editDraftSnapshot").apply { isAccessible = true }

        val baseSession = OutboundQrSessionState(
            orderId = 501L,
            orderNo = "OU501",
            businessType = "领料单",
            qrPngBase64 = "iVBORw0KGgo=",
            expiresAt = "2026-12-06 18:10:00",
            remainingSeconds = 300,
            ttlSeconds = 300
        )
        flow.value = flow.value.copy(outboundQrSession = baseSession)
        val snap1 = snapshotMethod.invoke(vm) as ScanEditDraft
        flow.value = flow.value.copy(outboundQrSession = baseSession.copy(remainingSeconds = 295))
        val snap2 = snapshotMethod.invoke(vm) as ScanEditDraft
        assertEquals(snap1, snap2)
        assertNull(snap1.pendingQrSession?.remainingSeconds)
        assertEquals(300, snap1.pendingQrSession?.ttlSeconds)
    }

    @Test
    fun scanWarehouseAndMaterialRecoverFromGatewayFailureWithoutChangingRequest() = kotlinx.coroutines.test.runTest {
        server.enqueue(MockResponse().setResponseCode(502).setBody("Bad Gateway"))
        server.enqueue(jsonOk("""{"items":[{"code":"WH-A","name":"一仓"}]}"""))
        assertEquals("WH-A", repo.getWarehouses().getOrThrow().single().code)
        server.enqueue(MockResponse().setResponseCode(502).setBody("Bad Gateway"))
        server.enqueue(jsonOk("""{"code":"M001","name":"测试件","stock":4}"""))
        assertEquals("M001", repo.getMaterialInfo("M001", "WH-A").getOrThrow().code)
        assertEquals(4, server.requestCount)
        repeat(2) {
            val first = server.takeRequest()
            val retry = server.takeRequest()
            assertEquals("GET", retry.method)
            assertEquals(first.path, retry.path)
            assertEquals(first.getHeader("Authorization"), retry.getHeader("Authorization"))
        }
    }

    @Test
    fun gatewayFailureCannotSendTheSameQueryAsAnotherAccount() = kotlinx.coroutines.test.runTest {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                RetrofitClient.setSession(server.url("/").toString(), "other-token", 82)
                return MockResponse().setResponseCode(502)
            }
        }
        val result = repo.getEmployees(33)
        assertTrue(result.exceptionOrNull()?.message.orEmpty().contains("登录状态已变化"))
        assertEquals(1, server.requestCount)
    }

    private fun maintenance() = MockResponse().setResponseCode(503)
        .setHeader("X-WMS-Maintenance", "1").setHeader("Retry-After", "2")
        .setBody("""{"status":"error","msg":"系统维护中"}""")

    @Test
    fun plannedSwitchRecoversAfterFiftySecondsAndNeverRepeatsInbound() = kotlinx.coroutines.test.runTest {
        val start = testScheduler.currentTime
        repeat(5) { server.enqueue(maintenance()) }
        server.enqueue(jsonOk("""{"items":[{"code":"WH-A","name":"一仓"}]}"""))
        assertEquals("WH-A", repo.getWarehouses().getOrThrow().single().code)
        assertTrue(testScheduler.currentTime - start >= 50_000)
        repeat(6) { assertEquals("/api/warehouses", server.takeRequest(1, TimeUnit.SECONDS)!!.path) }
        server.enqueue(maintenance())
        val request = InboundRequest(lines = listOf(ScanLine("M001", 3.0)), warehouse = "WH-A", warehouseCode = "WH-A")
        val result = repo.submitInbound(request, "switch-in-1")
        assertTrue(result.exceptionOrNull() is OfflineQueuedException)
        val sent = server.takeRequest(1, TimeUnit.SECONDS)!!
        assertEquals("POST", sent.method)
        assertEquals("switch-in-1", sent.getHeader("X-Idempotency-Key"))
        assertEquals(7, server.requestCount)
    }

    @Test
    fun maintenanceRetriesAreBoundedAndOrdinary503IsNotRetried() = kotlinx.coroutines.test.runTest {
        server.enqueue(MockResponse().setResponseCode(503).setBody("""{"msg":"普通服务错误"}"""))
        assertTrue(repo.getDepartments().isFailure)
        assertEquals(1, server.requestCount)
        repeat(6) { server.enqueue(maintenance()) }
        assertTrue(repo.getSuppliers().exceptionOrNull()?.message.orEmpty().contains("维护"))
        assertEquals(7, server.requestCount)
    }

    @Test
    fun repeatedGatewayErrorsStopAndDoNotRetryBusinessRejections() = kotlinx.coroutines.test.runTest {
        repeat(5) { server.enqueue(MockResponse().setResponseCode(502)) }
        val failure = repo.getSuppliers().exceptionOrNull()
        assertTrue(failure?.message.orEmpty().contains("稍后重试"))
        assertEquals(5, server.requestCount)
        server.enqueue(MockResponse().setResponseCode(400).setBody("""{"msg":"请选择仓库"}"""))
        assertTrue(repo.getDepartments().isFailure)
        assertEquals(6, server.requestCount)
    }

    @Test
    fun `MOB-AUD-03 入库502与504瞬态故障转入离线队列并保留原幂等键`() = runBlocking {
        for (code in listOf(502, 504)) {
            server.enqueue(MockResponse().setResponseCode(code).setBody("Bad Gateway"))
            val req = InboundRequest(lines = listOf(ScanLine("M001", 3.0)), warehouse = "WH-A", warehouseCode = "WH-A")
            val result = repo.submitInbound(req, "idem-5xx-$code")
            assertTrue("HTTP $code 应转离线队列，实际异常: ${result.exceptionOrNull()}", result.exceptionOrNull() is OfflineQueuedException)
            val sent = server.takeRequest(1, TimeUnit.SECONDS)!!
            assertEquals("POST", sent.method)
            assertEquals("idem-5xx-$code", sent.getHeader("X-Idempotency-Key"))
        }
        assertEquals(2, server.requestCount)
    }

    @Test
    fun `MOB-AUD-04 大图降采样计算与8MB附件上限拦截`() {
        assertEquals(1, MediaAttachmentHelper.calculateInSampleSize(800, 600, 1024))
        assertEquals(4, MediaAttachmentHelper.calculateInSampleSize(4096, 3072, 1024))
        assertEquals(8, MediaAttachmentHelper.calculateInSampleSize(8192, 6144, 1024))

        val okBytes = MediaAttachmentHelper.readBoundedBytes(ByteArrayInputStream(ByteArray(1024)), 2048)
        assertEquals(1024, okBytes?.size)
        val tooBig = MediaAttachmentHelper.readBoundedBytes(ByteArrayInputStream(ByteArray(2049)), 2048)
        assertNull(tooBig)
        assertEquals(8L * 1024L * 1024L, MediaAttachmentHelper.MAX_ATTACHMENT_BYTES)
    }

    @Test
    fun `MOB-AUD-06 入库提交成功清空备注与合同编号防止跨单残留`() {
        val vm = keep(ScanViewModel(app))
        runBlocking { vm.restoreEditDraft("inbound") }
        val stateField = ScanViewModel::class.java.getDeclaredField("_uiState").apply { isAccessible = true }
        @Suppress("UNCHECKED_CAST")
        val flow = stateField.get(vm) as kotlinx.coroutines.flow.MutableStateFlow<com.factory.wms.ui.viewmodel.scan.ScanUiState>
        flow.value = flow.value.copy(
            selectedWarehouse = WarehouseDto(1, "WH-A", "甲仓", true),
            locationEnabled = false,
            scanLines = listOf(ScanLine("M001", 5.0)),
            totalQuantity = 5.0,
            inboundRemark = "送货单DH-999",
            contractNo = "HT-888"
        )
        server.enqueue(jsonOk("""{"id":99,"order_no":"IN202612060099"}"""))
        vm.submitInbound()
        pumpUntil("入库提交完成") { !vm.uiState.value.isLoading && vm.uiState.value.scanLines.isEmpty() }
        assertEquals("", vm.uiState.value.inboundRemark)
        assertEquals("", vm.uiState.value.contractNo)
    }

    @Test
    fun `MOB-AUD-07 与 MOB-AUD-08 前台互动守卫配对释放与元数据超时收紧`() {
        val gate = UpdateBusinessGate()
        assertFalse(gate.isInteractiveBusy())
        gate.beginInteractiveGuard()
        assertTrue(gate.isInteractiveBusy())
        gate.endInteractiveGuard()
        assertFalse(gate.isInteractiveBusy())
        // 多次释放不出现负值
        gate.endInteractiveGuard()
        assertFalse(gate.isInteractiveBusy())

        assertTrue(UpdateDownloadClient.METADATA_CONNECT_TIMEOUT_SECONDS <= 10)
        assertTrue(UpdateDownloadClient.METADATA_READ_TIMEOUT_SECONDS <= 12)
        assertEquals(960_000, CloudAsrVoiceSttEngine.MAX_PCM_BYTES)
    }

    @Test
    fun `MOB-AUD-09 SyncReceiptStore 损坏JSON降级不崩且saveEditDraft保留扫码会话`() = runBlocking {
        val store = SyncReceiptStore(app)
        val session = RetrofitClient.sessionSnapshot()
        val serverStr = session.ownerServer!!
        val ownerHash = java.security.MessageDigest.getInstance("SHA-256").digest(serverStr.toByteArray())
            .joinToString("") { "%02x".format(it) }
        val prefs = app.getSharedPreferences("wms_sync_${ownerHash}_77", Context.MODE_PRIVATE)
        prefs.edit().putString("recent", "{broken_json").commit()
        assertTrue(store.list(serverStr, 77).isEmpty())
        prefs.edit().putString("recent", "null").commit()
        assertTrue(store.list(serverStr, 77).isEmpty())

        val key = repo.editDraftKey("outbound")
        val qrOnlyDraft = ScanEditDraft(
            lines = emptyList(),
            warehouse = WarehouseDto(1, "WH-A", "甲仓"),
            department = null,
            employee = null,
            contractNo = "",
            pendingQrSession = PersistedQrSessionDraft(orderId = 606L, orderNo = "OU606")
        )
        repo.saveEditDraft(key, qrOnlyDraft)
        val restored = repo.loadEditDraft(key)
        assertEquals(606L, restored?.pendingQrSession?.orderId)
    }

    @Test
    fun `MOB-AUD-10 AiViewModel与MaterialArchiveViewModel防重入且切号丢弃过期响应`() {
        val hits = AtomicInteger(0)
        val gate = CountDownLatch(1).also { latches.add(it) }
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                hits.incrementAndGet()
                gate.await(3, TimeUnit.SECONDS)
                return jsonOk("""{"id":1,"url":"/static/img.jpg"}""")
            }
        }
        val archiveVm = keep(MaterialArchiveViewModel(app))
        val part = MultipartBody.Part.createFormData("image", "a.jpg", "jpg".toRequestBody("image/jpeg".toMediaType()))
        archiveVm.uploadImage(10, part)
        pumpUntil("开始上传") { archiveVm.uiState.value.uploading && hits.get() == 1 }
        archiveVm.uploadImage(10, part) // 防重入，不应发出第二次上传
        assertEquals(1, hits.get())
        // 切换登录世代，返回后应忽略旧响应
        RetrofitClient.setToken("tok-other-account")
        gate.countDown()
        Thread.sleep(120)
        main.scheduler.runCurrent()
        shadowOf(Looper.getMainLooper()).idle()
        assertEquals(1, hits.get())
        assertNull(archiveVm.uiState.value.success)

        // AiViewModel.submitInboundDraft 防重入校验
        val aiHits = AtomicInteger(0)
        val aiGate = CountDownLatch(1).also { latches.add(it) }
        val baseUrl = server.url("/").toString().trimEnd('/')
        RetrofitClient.setSession(baseUrl, "tok-audit-20261206", 77, "scope-77")
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                aiHits.incrementAndGet()
                aiGate.await(3, TimeUnit.SECONDS)
                return jsonOk("""{"order_no":"IN-AI-1","id":88}""")
            }
        }
        val aiVm = keep(AiViewModel(app))
        val aiField = AiViewModel::class.java.getDeclaredField("_uiState").apply { isAccessible = true }
        @Suppress("UNCHECKED_CAST")
        val aiFlow = aiField.get(aiVm) as kotlinx.coroutines.flow.MutableStateFlow<com.factory.wms.ui.viewmodel.ai.AiUiState>
        aiFlow.value = aiFlow.value.copy(
            selectedWarehouse = WarehouseDto(1, "WH-A", "甲仓"),
            ocrResult = DocumentOcrResult(
                document_type = "采购入库", supplier = null, order_no = null, date = null,
                items = listOf(OcrItem("M001", "螺栓", null, 2.0, 1.0, true, "个")),
                remarks = null, reply = null, matches = null, match_count = 1, extracted = null
            )
        )
        aiVm.submitInboundDraft("采购入库")
        pumpUntil("AI建草稿进入提交态") { aiVm.uiState.value.draftSubmitting && aiHits.get() == 1 }
        aiVm.submitInboundDraft("采购入库")
        aiGate.countDown()
        pumpUntil("AI建草稿完成") { !aiVm.uiState.value.draftSubmitting }
        assertEquals(1, aiHits.get())
    }
}
