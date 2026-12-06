package com.factory.wms

import android.app.Application
import androidx.test.core.app.ApplicationProvider
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.model.*
import com.factory.wms.data.repository.WmsRepository
import com.factory.wms.ui.viewmodel.scan.ScanUiState
import com.factory.wms.ui.viewmodel.scan.ScanViewModel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.runBlocking
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.cancel
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import android.os.Looper
import org.robolectric.annotation.Config
import com.google.gson.JsonParser
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import java.util.concurrent.TimeUnit

/** BUG-2026-10-30-009：真实 ViewModel / DataStore 行为；不连接生产服务。 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class)
class ScanQuantityEditTest {
    @get:org.junit.Rule(order = Int.MIN_VALUE) val wmsSettings = WmsSettingsDataStoreRule()

    private lateinit var vm: ScanViewModel
    private lateinit var repository: WmsRepository

    @Before
    fun setUp() {
        val app = ApplicationProvider.getApplicationContext<Application>()
        repository = WmsRepository(app)
        RetrofitClient.setSession("http://127.0.0.1:9/", "synthetic-quantity-owner", 91)
        vm = ScanViewModel(app)
    }

    @After
    fun tearDown() {
        closeWmsTestViewModels(listOf(vm))
        RetrofitClient.setToken(null)
        RetrofitClient.setBaseUrl("")
    }

    private fun line(qty: Double = 1.0, location: String? = "A") = ScanLine(
        material_code = "M001", quantity = qty, location_code = location,
        material_name = "轴承", material_spec = "608", material_brand = "SKF"
    )

    // 仅种加载中/重复行等公开输入不应生成的防御场景，不替换业务函数。
    @Suppress("UNCHECKED_CAST")
    private fun seedState(state: ScanUiState) {
        val field = ScanViewModel::class.java.getDeclaredField("_uiState")
        field.isAccessible = true
        (field.get(vm) as MutableStateFlow<ScanUiState>).value = state
    }

    @Test
    fun `edit replaces exact quantity and preserves other locations and metadata`() {
        vm.addScanLine(line())
        vm.addScanLine(line(4.0, "B"))
        vm.addScanLine(line(2.0).copy(material_code = "M002"))
        val expected = vm.uiState.value.scanLines[0]
        assertTrue(vm.updateScanLineQuantity(expected, 2.75))
        val state = vm.uiState.value
        assertEquals(expected.copy(quantity = 2.75), state.scanLines[0])
        assertEquals(4.0, state.scanLines[1].quantity, 0.0)
        assertEquals(2.0, state.scanLines[2].quantity, 0.0)
        assertEquals(8.75, state.totalQuantity, 0.0)
        assertEquals("M001 数量已修改为 2.75", state.scanFeedback)
        // 修改后继续扫码仍按本次数量累加。
        vm.addScanLine(line())
        assertEquals(3.75, vm.uiState.value.scanLines[0].quantity, 0.0)
        assertEquals(9.75, vm.uiState.value.totalQuantity, 0.0)
    }

    @Test
    fun `invalid quantities never change lines or total`() {
        vm.addScanLine(line())
        for (bad in listOf(-1.0, 0.0, Double.NaN, Double.POSITIVE_INFINITY, Double.NEGATIVE_INFINITY)) {
            assertFalse(vm.updateScanLineQuantity(line(), bad))
            assertEquals(listOf(line()), vm.uiState.value.scanLines)
            assertEquals(1.0, vm.uiState.value.totalQuantity, 0.0)
        }
    }

    @Test
    fun `zero is permitted only for stocktake and negatives remain rejected`() {
        vm.addScanLine(line())
        assertTrue(vm.updateScanLineQuantity(line(), 0.0, allowZero = true))
        assertEquals(0.0, vm.uiState.value.totalQuantity, 0.0)
        assertEquals(1, vm.uiState.value.scanLines.size)
        assertFalse(vm.updateScanLineQuantity(line(0.0), -0.5, allowZero = true))
    }

    @Test
    fun `changed or removed lines are never overwritten or resurrected`() {
        vm.addScanLine(line())
        vm.addScanLine(line())
        assertFalse(vm.updateScanLineQuantity(line(), 5.0))
        assertEquals(2.0, vm.uiState.value.totalQuantity, 0.0)
        vm.clearScanLines()
        assertFalse(vm.updateScanLineQuantity(line(), 5.0))
        assertTrue(vm.uiState.value.scanLines.isEmpty())
    }

    @Test
    fun `ambiguous duplicate keys are rejected rather than editing arbitrary row`() {
        seedState(ScanUiState(scanLines = listOf(line(), line(2.0)), totalQuantity = 3.0))
        assertFalse(vm.updateScanLineQuantity(line(), 8.0))
        assertEquals(3.0, vm.uiState.value.totalQuantity, 0.0)
    }

    @Test
    fun `loading and pending submissions block editing`() {
        for (state in listOf(
            ScanUiState(scanLines = listOf(line()), totalQuantity = 1.0, isLoading = true),
            ScanUiState(scanLines = listOf(line()), totalQuantity = 1.0, pendingSubmissionId = "req-1")
        )) {
            seedState(state)
            assertFalse(vm.updateScanLineQuantity(line(), 8.0))
            assertEquals(1.0, vm.uiState.value.totalQuantity, 0.0)
        }
    }

    @Test
    fun `null and empty locations represent the same legacy line`() {
        vm.addScanLine(line(location = null))
        assertTrue(vm.updateScanLineQuantity(line(location = ""), 8.0))
        assertNull(vm.uiState.value.scanLines.single().location_code)
        assertEquals(8.0, vm.uiState.value.totalQuantity, 0.0)
    }

    @Test
    fun `overflowing total is rejected without changing either row`() {
        val lines = listOf(line(Double.MAX_VALUE), line(1.0, "B"))
        seedState(ScanUiState(scanLines = lines, totalQuantity = Double.MAX_VALUE))
        assertFalse(vm.updateScanLineQuantity(lines[1], Double.MAX_VALUE))
        assertEquals(lines, vm.uiState.value.scanLines)
        assertTrue(vm.uiState.value.totalQuantity.isFinite())
    }

    private suspend fun restoreDraft(operation: String, url: String = "https://quantity.example.com") {
        repository.saveLoginInfo("token", url, "qty-user", "admin")
        val key = repository.editDraftKey(operation)
        repository.saveEditDraft(key, ScanEditDraft(
            lines = listOf(DraftScanLine(line(), "轴承", "608", "SKF")),
            warehouse = WarehouseDto(id = 1, code = "WH01", name = "主仓"),
            department = null, employee = null, contractNo = "HD-1",
            selectedLocation = "A", locationEnabled = true
        ))
        vm.restoreEditDraft(operation)
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    @Test
    fun `warehouse is locked by restored receipt and release requires clearing lines`() = runBlocking {
        Dispatchers.setMain(Dispatchers.Unconfined)
        try {
            vm.viewModelScope.cancel()
            vm = ScanViewModel(ApplicationProvider.getApplicationContext<Application>())
            restoreDraft("inbound", "http://127.0.0.1:9/")
            val alternate = WarehouseDto(id = 2, code = "WH02", name = "二仓")
            val original = vm.uiState.value
            assertTrue(original.success.orEmpty().contains("主仓"))
            vm.selectWarehouse(alternate)
            assertEquals("WH01", vm.uiState.value.selectedWarehouse?.code)
            assertEquals(original.scanLines, vm.uiState.value.scanLines)
            vm.clearScanLines()
            vm.selectWarehouse(alternate)
            assertEquals("WH02", vm.uiState.value.selectedWarehouse?.code)
        } finally {
            closeWmsTestViewModels(listOf(vm))
            Dispatchers.resetMain()
        }
    }

    @Test
    fun `empty sheet inherits home and archive rejection marks existing line and prevents submission`() = runBlocking {
        val a = WarehouseDto(1, "WH01", "甲仓", isDefault = true)
        val b = WarehouseDto(2, "WH02", "乙仓")
        seedState(ScanUiState(warehouses = listOf(a, b), selectedWarehouse = a))
        vm.useHomeWarehouse("2")
        assertEquals(b, vm.uiState.value.selectedWarehouse)
        val row = line(3.0)
        assertTrue(vm.addScanLine(row))
        var requestedWarehouse: String? = null
        val warning = vm.checkScanInput(row.material_code) { code, warehouse, check ->
            requestedWarehouse = warehouse
            assertEquals("M001", code)
            assertNull(check)
            Result.failure(IllegalArgumentException("物料已停用"))
        }
        assertEquals("WH02", requestedWarehouse)
        assertEquals("物料已停用", warning)
        assertEquals(warning, vm.uiState.value.materialWarnings["M001"])
        vm.submitInbound()
        shadowOf(Looper.getMainLooper()).idle()
        assertTrue(vm.uiState.value.error.orEmpty().contains("问题行"))
        assertEquals(3.0, vm.uiState.value.totalQuantity, 0.0)
        assertNull(vm.uiState.value.success)
    }

    @Test fun `archive review fills missing identity on restored stocktake line without altering quantity`() = runBlocking {
        val oldLine = ScanLine("M001", 0.0)
        seedState(ScanUiState(scanLines = listOf(oldLine),
            selectedWarehouse = WarehouseDto(2, "B", "乙仓"), selectedCheckOrder = CheckOrderDto(4, "PD-4")))
        val archived = com.google.gson.Gson().fromJson(
            """{"code":"M001","name":"轴承","spec":"6205","unit":"套","status":"inactive","existing_check_line":true}""",
            MaterialDto::class.java)
        assertNull(vm.checkScanInput("M001", 4) { _, wh, id ->
            assertEquals("B", wh)
            assertEquals(4L, id)
            Result.success(archived)
        })
        val reviewed = vm.uiState.value.scanLines.single()
        assertEquals("6205", reviewed.material_spec)
        assertEquals("套", reviewed.material_unit)
        assertEquals("轴承", reviewed.material_name)
        assertEquals(0.0, reviewed.quantity, 0.0)
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    private fun assertEditDraftRoundTrip(operation: String) = runBlocking {
        // DataStore 的 edit transform 使用调用方上下文。测试主线程不能被
        // runBlocking 阻住：Main 使用可立即恢复的替身，逐项隔离作业。
        // 文件 I/O 使用真实时间，避免虚拟时钟把正常落盘误判成5秒超时。
        Dispatchers.setMain(Dispatchers.Unconfined)
        val models = mutableListOf<ScanViewModel>()
        try {
            vm.viewModelScope.cancel()
            vm = ScanViewModel(ApplicationProvider.getApplicationContext<Application>()).also { models.add(it) }
            restoreDraft(operation)
            assertTrue(vm.updateScanLineQuantity(vm.uiState.value.scanLines.single(), 12.5))
            assertTrue(vm.persistEditDraft())
            val restored = ScanViewModel(ApplicationProvider.getApplicationContext<Application>()).also { models.add(it) }
            restored.restoreEditDraft(operation)
            assertEquals(12.5, restored.uiState.value.scanLines.single().quantity, 0.0)
            assertEquals(12.5, restored.uiState.value.totalQuantity, 0.0)
            assertEquals("WH01", restored.uiState.value.selectedWarehouse?.code)
            assertEquals("HD-1", restored.uiState.value.contractNo)
        } finally {
            closeWmsTestViewModels(models)
            Dispatchers.resetMain()
        }
    }

    @Test
    fun `inbound edits persist and restore with warehouse unchanged`() = assertEditDraftRoundTrip("inbound")

    @Test
    fun `outbound edits persist and restore with warehouse unchanged`() = assertEditDraftRoundTrip("outbound")

    @OptIn(ExperimentalCoroutinesApi::class)
    private fun assertPendingQuantityRoundTrip(operation: String) = runBlocking {
        Dispatchers.setMain(Dispatchers.Unconfined)
        val models = mutableListOf<ScanViewModel>()
        try {
            vm.viewModelScope.cancel()
            vm = ScanViewModel(ApplicationProvider.getApplicationContext<Application>()).also { models.add(it) }
            restoreDraft(operation)
            vm.setQuantityDraft("4:M0011:A", QuantityDraft("12.5", 1.0, ""))
            assertTrue(vm.persistEditDraft())
            val recovered = ScanViewModel(ApplicationProvider.getApplicationContext<Application>()).also { models.add(it) }
            recovered.restoreEditDraft(operation)
            assertEquals("12.5", recovered.uiState.value.quantityDrafts["4:M0011:A"]?.raw)
            assertEquals(1.0, recovered.uiState.value.scanLines.single().quantity, 0.0)
            assertNull(recovered.prepareDraftSubmission())
            repository.saveLoginInfo("token", "https://quantity.example.com", "other-user", "admin")
            val other = ScanViewModel(ApplicationProvider.getApplicationContext<Application>()).also { models.add(it) }
            other.restoreEditDraft(operation)
            assertTrue(other.uiState.value.quantityDrafts.isEmpty())
            assertTrue(other.uiState.value.scanLines.isEmpty())
        } finally {
            closeWmsTestViewModels(models)
            Dispatchers.resetMain()
        }
    }

    @Test fun `pending inbound input remains account scoped and blocks submit`() = assertPendingQuantityRoundTrip("inbound")
    @Test fun `pending outbound input remains account scoped and blocks submit`() = assertPendingQuantityRoundTrip("outbound")

    @OptIn(ExperimentalCoroutinesApi::class)
    @Test fun `immediate viewmodel destruction retains pending input`() = runBlocking {
        Dispatchers.setMain(Dispatchers.Unconfined)
        val models = mutableListOf<ScanViewModel>()
        try {
            vm.viewModelScope.cancel()
            vm = ScanViewModel(ApplicationProvider.getApplicationContext<Application>()).also { models.add(it) }
            restoreDraft("inbound")
            vm.setQuantityDraft("4:M0011:A", QuantityDraft("12.5", 1.0, ""))
            vm.viewModelScope.cancel()
            val recovered = ScanViewModel(ApplicationProvider.getApplicationContext<Application>()).also { models.add(it) }
            recovered.restoreEditDraft("inbound")
            assertEquals("12.5", recovered.uiState.value.quantityDrafts["4:M0011:A"]?.raw)
        } finally {
            closeWmsTestViewModels(models)
            Dispatchers.resetMain()
        }
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    @Test fun `switching accounts on the same viewmodel keeps each pending input owned`() = runBlocking {
        Dispatchers.setMain(Dispatchers.Unconfined)
        try {
            vm.viewModelScope.cancel()
            vm = ScanViewModel(ApplicationProvider.getApplicationContext<Application>())
            restoreDraft("inbound")
            vm.setQuantityDraft("4:M0011:A", QuantityDraft("12.5", 1.0, ""))
            repository.saveLoginInfo("token", "https://quantity.example.com", "other-user", "admin")
            vm.restoreEditDraft("inbound")
            assertTrue(vm.uiState.value.scanLines.isEmpty())
            assertTrue(vm.uiState.value.quantityDrafts.isEmpty())
            repository.saveLoginInfo("token", "https://quantity.example.com", "qty-user", "admin")
            vm.restoreEditDraft("inbound")
            assertEquals("12.5", vm.uiState.value.quantityDrafts["4:M0011:A"]?.raw)
        } finally { closeWmsTestViewModels(listOf(vm)); Dispatchers.resetMain() }
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    @Test fun `failed local save keeps unconfirmed input for original account`() = runBlocking {
        Dispatchers.setMain(Dispatchers.Unconfined)
        val models = mutableListOf<ScanViewModel>()
        try {
            vm.viewModelScope.cancel()
            vm = ScanViewModel(ApplicationProvider.getApplicationContext<Application>()).also { models.add(it) }
            restoreDraft("inbound")
            assertTrue(vm.persistEditDraft())
            val repoField = ScanViewModel::class.java.getDeclaredField("repository").also { it.isAccessible = true }
            val failingRepository = repoField.get(vm) as WmsRepository
            val timeout = WmsRepository::class.java.getDeclaredField("dataStoreTimeoutMs").also { it.isAccessible = true }
            timeout.setLong(failingRepository, 0L)
            vm.setQuantityDraft("4:M0011:A", QuantityDraft("12.5", 1.0, ""))
            kotlinx.coroutines.withTimeout(5_000) {
                while (vm.uiState.value.draftSaveError == null) kotlinx.coroutines.delay(10)
            }
            vm.viewModelScope.cancel()
            val recovered = ScanViewModel(ApplicationProvider.getApplicationContext<Application>()).also { models.add(it) }
            recovered.restoreEditDraft("inbound")
            assertEquals("12.5", recovered.uiState.value.quantityDrafts["4:M0011:A"]?.raw)
            assertEquals(1.0, recovered.uiState.value.scanLines.single().quantity, 0.0)
            assertNull(recovered.prepareDraftSubmission())
            assertTrue(recovered.persistEditDraft())
            repository.saveLoginInfo("token", "https://quantity.example.com", "different-user", "admin")
            val other = ScanViewModel(ApplicationProvider.getApplicationContext<Application>()).also { models.add(it) }
            other.restoreEditDraft("inbound")
            assertTrue(other.uiState.value.scanLines.isEmpty())
            assertTrue(other.uiState.value.quantityDrafts.isEmpty())
        } finally { closeWmsTestViewModels(models); Dispatchers.resetMain() }
    }

    @Test fun `pending edit prevents changing its warehouse location or check order`() {
        seedState(ScanUiState(scanLines = listOf(line()), totalQuantity = 1.0,
            quantityDrafts = mapOf("4:M0011:A" to QuantityDraft("12.5", 1.0, "")),
            selectedWarehouse = WarehouseDto(1, "WH1", "一号仓"), selectedLocation = "A",
            selectedCheckOrder = CheckOrderDto(1, "PD-1")))
        vm.selectLocation("B")
        assertEquals("A", vm.uiState.value.scanLines.single().location_code)
        vm.selectWarehouse(WarehouseDto(2, "WH2", "二号仓"))
        assertEquals("WH1", vm.uiState.value.selectedWarehouse?.code)
        vm.selectCheckOrder(CheckOrderDto(2, "PD-2"))
        assertEquals(1L, vm.uiState.value.selectedCheckOrder?.id)
        vm.updateStocktakeArea("B 区")
        assertEquals("A", vm.uiState.value.selectedLocation)
        assertEquals("12.5", vm.uiState.value.quantityDrafts["4:M0011:A"]?.raw)
        assertEquals("请先确定或取消数量修改", vm.uiState.value.error)
        seedState(ScanUiState(scanLines = listOf(line(location = "B")), totalQuantity = 1.0,
            quantityDrafts = mapOf("4:M0011:B" to QuantityDraft("12.5", 1.0, "")), selectedLocation = "A"))
        vm.selectLocation("A")
        assertEquals("B", vm.uiState.value.scanLines.single().location_code)
        assertEquals("12.5", vm.uiState.value.quantityDrafts["4:M0011:B"]?.raw)
    }

    @Test fun `display unit is excluded from submit payload and preserved in edit draft`() = runBlocking {
        val withUnit = line().copy(material_unit = "件")
        val payload = JsonParser.parseString(com.google.gson.Gson().toJson(withUnit)).asJsonObject
        assertFalse(payload.has("material_unit"))
        repository.saveLoginInfo("token", "https://quantity.example.com", "qty-user", "admin")
        val key = repository.editDraftKey("inbound")
        repository.saveEditDraft(key, ScanEditDraft(
            listOf(DraftScanLine(withUnit, "轴承", "608", "SKF", "件")),
            WarehouseDto(id = 1, code = "WH01", name = "主仓"), null, null, ""))
        vm.restoreEditDraft("inbound")
        assertEquals("件", vm.uiState.value.scanLines.single().material_unit)
    }

    @Test fun `stocktake draft keeps display units without adding fields to request lines`() = runBlocking {
        val withUnit = line().copy(material_unit = "包")
        val key = repository.stocktakeDraftKey()
        repository.saveStocktakeDraft(StocktakeDraft(lines = listOf(withUnit), materialUnits = mapOf("4:M0011:A" to "包"),
            materialSpecs = mapOf("M001" to "608"), materialNames = mapOf("M001" to "轴承")), key)
        val draft = repository.loadStocktakeDraft(key)!!
        assertEquals("包", draft.materialUnits?.get("4:M0011:A"))
        assertEquals("608", draft.materialSpecs?.get("M001"))
        assertEquals("轴承", draft.materialNames?.get("M001"))
        assertNull(draft.lines.single().material_unit)
        assertFalse(JsonParser.parseString(com.google.gson.Gson().toJson(draft.lines.single())).asJsonObject.has("material_unit"))
    }

    @Test
    fun `stocktake zero persists in draft without losing the material row`() = runBlocking {
        repository.clearStocktakeDraft()
        vm.addScanLine(line())
        assertTrue(vm.updateScanLineQuantity(line(), 0.0, allowZero = true))
        vm.persistStocktakeDraft()
        shadowOf(Looper.getMainLooper()).idle()
        // 同一主线程协程会在 DataStore I/O 挂起后恢复，显式等待有限时间。
        val deadline = System.nanoTime() + 5_000_000_000L
        while (repository.loadStocktakeDraft() == null && System.nanoTime() < deadline) {
            shadowOf(Looper.getMainLooper()).idle()
            Thread.sleep(10)
        }
        val draft = repository.loadStocktakeDraft()
        assertNotNull(draft)
        assertEquals(0.0, draft!!.lines.single().quantity, 0.0)
    }

    private fun waitForSubmission() {
        val deadline = System.nanoTime() + 5_000_000_000L
        while (vm.uiState.value.success == null && vm.uiState.value.error == null &&
            System.nanoTime() < deadline) {
            shadowOf(Looper.getMainLooper()).idle()
            Thread.sleep(10)
        }
        assertNull(vm.uiState.value.error)
        assertNotNull("提交应在本地 mock 服务完成", vm.uiState.value.success)
    }

    private fun response() = MockResponse().setHeader("Content-Type", "application/json")
        .setBody("""{"status":"success","data":{"id":7,"order_no":"TEST-7","check_no":"CS-7"}}""")

    private fun assertOutboundOrInboundPayload(operation: String) = runBlocking {
        val server = MockWebServer()
        server.start()
        try {
            restoreDraft(operation, server.url("/").toString())
            if (operation == "outbound") vm.onOutboundRemarkChange("夜班领用")
            assertTrue(vm.updateScanLineQuantity(vm.uiState.value.scanLines.single(), 12.5))
            if (operation == "outbound") server.enqueue(response()) // 预检
            server.enqueue(response())
            vm.clearSuccess() // 恢复草稿的提示不计入提交成功。
            if (operation == "inbound") vm.submitInbound() else vm.submitOutbound()
            waitForSubmission()
            val count = if (operation == "outbound") 2 else 1
            repeat(count) { index ->
                val request = server.takeRequest(1, TimeUnit.SECONDS)
                assertNotNull(request)
                val expectedPath = if (operation == "outbound" && index == 0)
                    "/api/outbound/preflight" else "/api/$operation"
                assertEquals(expectedPath, request!!.path)
                val body = JsonParser.parseString(request.body.readUtf8()).asJsonObject
                assertEquals(12.5, body["lines"].asJsonArray[0].asJsonObject["quantity"].asDouble, 0.0)
                assertEquals("WH01", body["warehouse_code"].asString)
                if (operation == "outbound") assertEquals("夜班领用", body["remark"].asString)
            }
        } finally {
            server.shutdown()
        }
    }

    @Test
    fun `inbound submits edited quantity`() = assertOutboundOrInboundPayload("inbound")

    @Test
    fun `outbound preflight and submit both use edited quantity`() = assertOutboundOrInboundPayload("outbound")

    @OptIn(ExperimentalCoroutinesApi::class)
    @Test
    fun `outbound note survives draft restoration and blank is cleared independently`() = runBlocking {
        Dispatchers.setMain(Dispatchers.Unconfined)
        vm.viewModelScope.cancel()
        vm = ScanViewModel(ApplicationProvider.getApplicationContext<Application>())
        val models = mutableListOf(vm)
        try {
            restoreDraft("outbound", "http://127.0.0.1:9/")
            vm.onOutboundRemarkChange("夜班领用")
            assertTrue(vm.persistEditDraft())
            val key = repository.editDraftKey("outbound")
            assertEquals("夜班领用", repository.loadEditDraft(key)?.outboundRemark)
            closeWmsTestViewModels(listOf(vm))
            val restored = ScanViewModel(ApplicationProvider.getApplicationContext<Application>()).also { models.add(it) }
            restored.restoreEditDraft("outbound")
            assertEquals("夜班领用", restored.uiState.value.outboundRemark)
            restored.onOutboundRemarkChange("")
            assertTrue(restored.persistEditDraft())
            assertEquals("", repository.loadEditDraft(key)?.outboundRemark)
        } finally {
            closeWmsTestViewModels(models)
            Dispatchers.resetMain()
        }
    }

    @Test
    fun `stocktake submits explicit zero actual stock and retains check selection`() {
        val server = MockWebServer()
        server.start()
        try {
            RetrofitClient.setSession(server.url("/").toString(), "test-token", 91)
            seedState(ScanUiState(
                scanLines = listOf(line()), totalQuantity = 1.0,
                selectedWarehouse = WarehouseDto(id = 1, code = "WH02", name = "第二仓"),
                selectedCheckOrder = CheckOrderDto(id = 9, checkNo = "CHECK-9")
            ))
            assertTrue(vm.updateScanLineQuantity(line(), 0.0, allowZero = true))
            server.enqueue(response())
            vm.submitStocktake()
            waitForSubmission()
            val request = server.takeRequest(1, TimeUnit.SECONDS)
            assertNotNull(request)
            assertEquals("/api/stocktake", request!!.path)
            val body = JsonParser.parseString(request.body.readUtf8()).asJsonObject
            assertEquals(0.0, body["lines"].asJsonArray[0].asJsonObject["actual_stock"].asDouble, 0.0)
            assertEquals("WH02", body["warehouse_code"].asString)
            assertEquals(9, body["check_id"].asInt)
        } finally {
            server.shutdown()
        }
    }
}
