package com.factory.wms

import android.app.Application
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.test.core.app.ApplicationProvider
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.model.*
import com.factory.wms.data.repository.WmsRepository
import com.factory.wms.ui.navigation.Screen
import com.factory.wms.ui.screens.*
import com.factory.wms.ui.theme.WmsTheme
import com.factory.wms.ui.viewmodel.report.InOutDetailReportViewModel
import com.factory.wms.ui.viewmodel.report.initialReportWarehouse
import com.factory.wms.ui.viewmodel.list.OrderListViewModel
import com.factory.wms.ui.viewmodel.scan.*
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.async
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.android.controller.ActivityController
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import okhttp3.mockwebserver.*
import java.util.concurrent.CopyOnWriteArrayList

@RunWith(org.robolectric.RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class, qualifiers = "w360dp-h800dp-mdpi")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class WarehouseWorkflowTest {
    @get:Rule(order = Int.MIN_VALUE) val settings = WmsSettingsDataStoreRule()
    @get:Rule val compose = createEmptyComposeRule()
    private lateinit var activity: ActivityController<ComponentActivity>
    private val server = MockWebServer()
    private val requests = CopyOnWriteArrayList<String>()
    private val active = java.util.concurrent.atomic.AtomicInteger()
    private val peak = java.util.concurrent.atomic.AtomicInteger()
    private val posts = CopyOnWriteArrayList<String>()
    private val models = mutableListOf<androidx.lifecycle.ViewModel>()
    private val app get() = ApplicationProvider.getApplicationContext<Application>()
    private val wh = WarehouseDto(2, "WH2", "二号仓")
    private val warehouses = listOf(WarehouseDto(1,"WH1","一号仓",true),wh)
    private fun shot(name: String) {
        val dir = System.getenv("WMS_UI_SCREENSHOTS") ?: return
        compose.waitForIdle()
        val v = activity.get().window.decorView
        val b = android.graphics.Bitmap.createBitmap(v.width,v.height,android.graphics.Bitmap.Config.ARGB_8888)
        compose.runOnUiThread { v.draw(android.graphics.Canvas(b)) }
        java.io.File(dir,"workflow-$name.png").outputStream().use { b.compress(android.graphics.Bitmap.CompressFormat.PNG,100,it) }
    }
    @Before fun before() {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                requests.add(request.path!!)
                val url = request.requestUrl!!
                val data = when(url.encodedPath) {
                    "/api/mobile/dashboard" ->
                        """{"warehouse_id":2,"warehouse":"二号仓","date":"2026-12-12","today_out_orders":1}"""
                    "/api/mobile/in_order/list" -> """{"items":[],"total":0,"page":1,"total_pages":0}"""
                    "/api/mobile/out_order/list" -> if (url.queryParameter("page") == "1")
                        """{"items":[{"id":1,"date":"2026-12-11","status":"completed","order_no":"OLD"}],"page":1,"total":2,"total_pages":2}"""
                    else """{"items":[{"id":2,"date":"2026-12-12","status":"completed","order_no":"OUT-2","item_count":1}],"page":2,"total":2,"total_pages":2}"""
                    "/api/mobile/out_order/2" ->
                        """{"order_no":"OUT-2","date":"2026-12-12","status":"completed","warehouse":"二号仓","items":[{"material_code":"WL-1","material_name":"螺丝","quantity":3,"unit":"件"}]}"""
                    "/api/warehouses" -> com.google.gson.Gson().toJson(mapOf("items" to warehouses))
                    "/api/mobile/report/in_out_detail" -> """{"summary":{"total_count":0,"total_in_quantity":0,"total_out_quantity":0},"items":[],"total":0,"page":1,"page_size":20,"total_pages":1}"""
                    "/api/material/info" -> {
                        peak.accumulateAndGet(active.incrementAndGet(), ::maxOf)
                        try { Thread.sleep(80) } finally { active.decrementAndGet() }
                        """{"code":"${url.queryParameter("code")}","status":"active","name":"合成物料","spec":"M8","unit":"件","stock":8}"""
                    }
                    "/api/employees" -> """{"items":[{"id":42,"code":"EMP42","name":"测试员"}]}"""
                    "/api/inbound", "/api/outbound" -> {
                        posts.add(request.body.readUtf8())
                        """{"id":${posts.size},"order_no":"TEST-${posts.size}"}"""
                    }
                    else -> "{}"
                }
                return MockResponse().setHeader("Content-Type","application/json").setBody("""{"status":"success","data":$data}""")
            }
        }
        server.start()
        RetrofitClient.setSession(server.url("/").toString(), "synthetic-owner", 91)
        activity = Robolectric.buildActivity(ComponentActivity::class.java).setup().visible()
    }
    @After fun after() {
        closeWmsTestViewModels(models); disposeComposeActivity(activity)
        RetrofitClient.setSession("", null); server.shutdown()
    }
    private fun settle(check: () -> Boolean) {
        val until = System.nanoTime() + 20000000000L
        while (!check() && System.nanoTime() < until) {
            org.robolectric.Shadows.shadowOf(android.os.Looper.getMainLooper()).idle()
            compose.mainClock.advanceTimeByFrame()
            Thread.sleep(12)
        }
        if (!check()) {
            val nodes = compose.onAllNodes(hasText("", substring = true), useUnmergedTree = true).printToString()
            Assert.fail("requests=$requests nodes=$nodes")
        }
    }
    @Test fun mixedUnitsAndTodayClicks() {
        val d = com.google.gson.Gson().fromJson("""{"warehouse":"二号仓","today_in_orders":2,"today_in_quantity":13,"today_in_unit_totals_text":"10 件、3 千克","today_out_orders":1,"today_out_quantity":2}""",DashboardDto::class.java)
        val clicks = mutableListOf<Screen>()
        activity.get().setContent { WmsTheme { HomeWorkbench(d,false,warehouses,"2",{},{},{clicks.add(it)},{},role="warehouse") } }
        compose.onNodeWithText("13",useUnmergedTree=true).assertDoesNotExist()
        compose.onNodeWithText("10 件、3 千克",useUnmergedTree=true).assertIsDisplayed()
        shot("home")
        compose.onNodeWithText("今日入库").performClick()
        compose.onNodeWithText("今日出库").performClick()
        Assert.assertEquals(listOf(Screen.TodayInbound,Screen.TodayOutbound),clicks)
    }
    @Test @Config(qualifiers = "w390dp-h844dp-mdpi")
    fun dailyOutboundSkipsEarlierBusinessDatesAndOpensDetail() {
        val vm = OrderListViewModel(app).also { models.add(it) }
        activity.get().setContent {
            WmsTheme {
                OverviewListScreen(OverviewTarget.PENDING_ORDERS, vm, "2", "二号仓",
                    outbound = true, businessDate = "2026-12-12", onBack = {})
            }
        }
        settle { !vm.uiState.value.isFirstLoad && !vm.uiState.value.isLoading }
        Assert.assertNull(vm.uiState.value.loadError)
        Assert.assertEquals("OUT-2", vm.uiState.value.orders.single().orderNo)
        compose.onNodeWithText("OLD").assertDoesNotExist()
        compose.onNodeWithText("OUT-2").performClick()
        settle { vm.uiState.value.detail != null || vm.uiState.value.detailError != null }
        Assert.assertNull(vm.uiState.value.detailError)
        Assert.assertEquals("OUT-2",vm.uiState.value.detail?.number)
        settle {
            compose.onAllNodesWithText("WL-1 · 螺丝 · 3件", useUnmergedTree = true).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("WL-1 · 螺丝 · 3件").assertIsDisplayed()
        compose.onNodeWithText("关闭").performClick()
        compose.runOnIdle { Assert.assertNull(vm.uiState.value.selectedOrder) }
        Assert.assertTrue(requests.any { it.contains("/out_order/2?warehouse_id=2") })
        Assert.assertEquals(2, requests.count { it.contains("out_order/list") && it.contains("status=completed") })
        Assert.assertTrue(requests.all { it.contains("warehouse_id=2") })
    }

    @Test @Config(qualifiers = "w411dp-h891dp-mdpi")
    fun pendingOutShortcutAndAccount() {
        val d = DashboardDto(pendingOutOrders = 3, todayInUnits = "0 件", todayOutUnits = "0 件", warehouse = "二号仓")
        val clicks = mutableListOf<Screen>()
        activity.get().setContent {
            WmsTheme {
                HomeWorkbench(d, false, warehouses, "2", {}, {}, { clicks.add(it) },
                    { clicks.add(Screen.Profile) }, username = "测试仓管", role = "warehouse")
            }
        }
        compose.onNodeWithText("测试仓管").performClick()
        compose.onNodeWithText("待处理单据").performClick()
        compose.onNodeWithText("待出 3").performClick()
        compose.onNodeWithText("待入 0").performClick()
        Assert.assertEquals(listOf(Screen.Profile, Screen.PendingOutbound, Screen.PendingOutbound, Screen.OverviewOrders), clicks)
        shot("pending-out")
    }

    @Test fun closingDetailDuringReadCannotReopenIt() {
        val vm = OrderListViewModel(app).also { models.add(it) }
        vm.start(com.factory.wms.ui.viewmodel.list.ListKind.OUT_ORDER, "2", "二号仓", "2026-12-12")
        settle { !vm.uiState.value.isFirstLoad && !vm.uiState.value.isLoading }
        vm.openDetail(vm.uiState.value.orders.single())
        Assert.assertNotNull(vm.uiState.value.selectedOrder)
        vm.closeDetail()
        vm.start(com.factory.wms.ui.viewmodel.list.ListKind.IN_ORDER, "2", "二号仓")
        settle { !vm.uiState.value.isLoading && !vm.uiState.value.isFirstLoad }
        Assert.assertNull(vm.uiState.value.selectedOrder)
        Assert.assertNull(vm.uiState.value.detail)
        Assert.assertNull(vm.uiState.value.detailError)
    }

    @Test fun unavailableWarehouseAndMixedUnits() {
        Assert.assertEquals("12345678.25 件",listOf(UnitTotal("件",12345678.25)).quantityLabel("1.23457e+07 件"))
        Assert.assertNull(initialReportWarehouse(warehouses,"9"))
        Assert.assertEquals("2",initialReportWarehouse(warehouses,"2"))
        Assert.assertEquals("1",initialReportWarehouse(warehouses,null))
        Assert.assertNull(initialReportWarehouse(listOf(wh),null))
        val items = listOf(line("A").copy(quantity = 10.0), line("B").copy(quantity = 3.0, material_unit = "千克"),
            line("C").copy(material_unit = null))
        Assert.assertEquals("10 件 · 3 千克 · 1 单位未提供",com.factory.wms.util.unitSummary(items))
    }

    @Test fun reportFirstRequest() {
        val vm = InOutDetailReportViewModel(app).also { models.add(it) }
        vm.initialWarehouseId = "2"
        activity.get().setContent { WmsTheme { InOutDetailReportScreen(vm,{}) } }
        settle { requests.any { it.contains("in_out_detail") } && !vm.uiState.value.isLoading }
        Assert.assertEquals("2",vm.uiState.value.selectedWarehouseId)
        Assert.assertTrue(requests.first { it.contains("in_out_detail") }.contains("warehouse_id=2"))
        shot("report")
    }
    @Suppress("UNCHECKED_CAST")
    private fun initScan(operation: String = "inbound"): ScanViewModel {
        val vm=ScanViewModel(app).also { models.add(it) }
        val state=ScanViewModel::class.java.getDeclaredField("_uiState").apply { isAccessible=true }.get(vm) as MutableStateFlow<ScanUiState>
        runBlocking {
            WmsRepository(app).saveLoginInfo("synthetic-owner",server.url("/").toString(),"audit","warehouse",91)
            vm.restoreEditDraft(operation)
        }
        Assert.assertFalse(vm.uiState.value.error,vm.uiState.value.isLoading)
        state.value=ScanUiState(selectedWarehouse=wh,warehouses=warehouses,locationEnabled=false)
        return vm
    }
    private fun line(code:String)=ScanLine(code,1.0,material_name="螺丝",material_spec="M8",material_unit="件")
    @Test fun secondReceiptHeader() {
        val vm=initScan()
        vm.selectSupplier(SupplierDto(7,"S7","模拟供应商甲"))
        for(i in 1..2) {
            Assert.assertTrue(vm.addScanLine(line("WL-$i")))
            vm.submitInbound()
            settle { !vm.uiState.value.isLoading && (vm.uiState.value.pendingSubmissionId==null || vm.uiState.value.error!=null) }
            Assert.assertNull(vm.uiState.value.error)
            Assert.assertEquals(i,posts.size)
        }
        Assert.assertTrue(posts[0].contains("\"supplier_id\":7"))
        Assert.assertFalse(posts[1].contains("\"supplier_id\":7"))
        Assert.assertNull(vm.uiState.value.selectedSupplier)
    }
    @Test fun twoConsecutiveIssuesKeepPeopleAndPurposeOnTheirOwnDocument() {
        val vm = initScan("outbound")
        vm.selectOutboundBusinessType("其他出库")
        vm.onOutboundPurposeChange("样品")
        vm.selectOutboundBusinessType("领料单")
        vm.selectDepartment(DepartmentDto(12, "D12", "装配组"))
        settle { !vm.uiState.value.employeesLoading }
        vm.selectEmployee(EmployeeDto(42, "EMP42", "测试员"))
        repeat(2) { index ->
            Assert.assertTrue(vm.addScanLine(line("OUT-$index")))
            vm.submitOutbound()
            vm.submitOutbound()
            settle { !vm.uiState.value.isLoading && (vm.uiState.value.pendingSubmissionId == null || vm.uiState.value.error != null) }
            Assert.assertNull(vm.uiState.value.error)
            Assert.assertEquals(index + 1,posts.size)
        }
        Assert.assertTrue(posts.first().contains("\"department_id\":12"))
        Assert.assertTrue(posts.first().contains("\"employee_id\":42"))
        Assert.assertFalse(posts.first().contains("样品"))
        Assert.assertFalse(posts.last().contains("\"department_id\":12"))
        Assert.assertFalse(posts.last().contains("\"employee_id\":42"))
        Assert.assertEquals(2,requests.count { it.contains("/outbound/preflight") })
    }

    @Test fun originalDraftBadgeDoesNotLeakToAnotherAccount() {
        val vm = initScan()
        val home = com.factory.wms.ui.viewmodel.home.HomeViewModel(app).also { models.add(it) }
        Assert.assertTrue(vm.addScanLine(line("WL-1")))
        // 自动保存由主线程的协程驱动，等待时继续调度主线程。
        val saved = vm.viewModelScope.async { vm.persistEditDraft() }
        settle { saved.isCompleted }
        runBlocking {
            Assert.assertTrue(saved.await())
            Assert.assertEquals(setOf(Screen.Inbound), home.draftScreens())
            RetrofitClient.setSession(server.url("/").toString(), "synthetic-other", 92)
            Assert.assertTrue(home.draftScreens().isEmpty())
        }
    }

    @Test fun preConfirmCost() {
        val vm=initScan()
        repeat(12) { Assert.assertTrue(vm.addScanLine(line("WL-$it"))) }
        val start=System.nanoTime()
        val ok=runBlocking { vm.reviewScanMaterials() }
        val ms=(System.nanoTime()-start)/1000000
        val count=requests.count { it.contains("material/info") }
        println("核对 12 种，模拟延迟 80 ms，请求 $count 次，最大并发 ${peak.get()}，用时 $ms ms")
        Assert.assertTrue(ok)
        Assert.assertEquals(12,count)
        Assert.assertTrue(peak.get() in 2..4)
        Assert.assertNull(vm.uiState.value.reviewProgress)
    }
    @Test fun twoDeliveredCodesAndFractionalQuantity() {
        val vm=initScan()
        Assert.assertFalse(vm.addScanLine(line("WL-1").copy(quantity = Double.NaN)))
        Assert.assertFalse(vm.addScanLine(line("WL-1").copy(quantity = -1.0)))
        Assert.assertFalse(vm.addScanLine(line("WL-1").copy(quantity = 0.0)))
        repeat(2) { Assert.assertTrue(vm.addCameraScanLine("WL-1",null)) }
        Assert.assertEquals(2.0,vm.uiState.value.scanLines.single().quantity,0.0)
        vm.addScanLine(line("WL-2").copy(quantity=0.1))
        vm.addScanLine(line("WL-2").copy(quantity=0.2))
        Assert.assertEquals(0.3,vm.uiState.value.scanLines.last().quantity,0.0)
        Assert.assertEquals("0.3",com.factory.wms.util.formatQuantity(vm.uiState.value.scanLines.last().quantity))
        vm.undoLastAddition()
        Assert.assertEquals(0.1,vm.uiState.value.scanLines.last().quantity,0.0)
        vm.undoLastAddition()
        Assert.assertEquals(0.1,vm.uiState.value.scanLines.last().quantity,0.0)
    }
    @Test fun countProgressAndStationaryBarcode() {
        val a = CheckOrderDto(1,"PD-A","二号仓",itemCount = 20)
        Assert.assertEquals("共 20 行",a.progressLabel())
        Assert.assertEquals("已盘 0/20 行",a.copy(countedCount = 0).progressLabel())
        Assert.assertEquals("已盘 3/20 行",a.copy(countedCount = 3).progressLabel())
        val scan = com.factory.wms.ui.components.BarcodePresence()
        Assert.assertEquals("A",scan.next(listOf("A"),0))
        Assert.assertNull(scan.next(listOf("A"),3000))
        Assert.assertNull(scan.next(listOf("A","B"),3010))
        Assert.assertEquals("B",scan.next(listOf("B"),3020))
        listOf(3100L,3250L,3400L).forEach { scan.next(emptyList(),it) }
        Assert.assertEquals("B",scan.next(listOf("B"),3410))
        scan.release()
        Assert.assertEquals("B",scan.next(listOf("B"),3420))
    }
    @Test @Suppress("UNCHECKED_CAST") fun freshCheckSwitch() {
        val vm=ScanViewModel(app).also { models.add(it) }
        val state=ScanViewModel::class.java.getDeclaredField("_uiState").apply { isAccessible=true }.get(vm) as MutableStateFlow<ScanUiState>
        val a=CheckOrderDto(1,"PD-A","二号仓")
        val b=CheckOrderDto(2,"PD-B","二号仓")
        state.value=ScanUiState(selectedWarehouse=wh,warehouses=warehouses,locationEnabled=false,checkOrders=listOf(a,b))
        vm.selectCheckOrder(a)
        Assert.assertTrue(vm.addScanLine(line("WL-1").copy(quantity=8.0)))
        vm.selectWarehouse(warehouses.first())
        Assert.assertEquals(wh,state.value.selectedWarehouse)
        vm.clearError()
        vm.selectCheckOrder(b)
        Assert.assertEquals(a,state.value.selectedCheckOrder)
        Assert.assertEquals(8.0,state.value.scanLines.single().quantity,0.0)
        Assert.assertFalse(state.value.error.isNullOrBlank())
        vm.undoLastAddition()
        Assert.assertTrue(state.value.scanLines.isEmpty())
        vm.selectCheckOrder(b)
        Assert.assertEquals(b, state.value.selectedCheckOrder)
        Assert.assertTrue(vm.addScanLine(line("WL-ZERO").copy(quantity = 0.0)))
        Assert.assertEquals(0.0, state.value.scanLines.single().quantity, 0.0)
    }
}
