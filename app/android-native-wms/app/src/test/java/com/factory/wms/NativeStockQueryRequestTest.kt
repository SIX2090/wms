package com.factory.wms

import android.app.Application
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.test.core.app.ApplicationProvider
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.model.WarehouseDto
import com.factory.wms.ui.screens.StockQueryScreen
import com.factory.wms.ui.theme.WmsTheme
import com.factory.wms.ui.viewmodel.scan.ScanUiState
import com.factory.wms.ui.viewmodel.scan.ScanViewModel
import kotlinx.coroutines.flow.MutableStateFlow
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.android.controller.ActivityController
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(org.robolectric.RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class, qualifiers = "w360dp-h800dp-mdpi")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class NativeStockQueryRequestTest {
    @get:Rule(order = Int.MIN_VALUE) val settings = WmsSettingsDataStoreRule()
    @get:Rule val compose = createEmptyComposeRule()
    private lateinit var activity: ActivityController<ComponentActivity>
    private lateinit var scan: ScanViewModel
    private val server = okhttp3.mockwebserver.MockWebServer()
    private val requestCodes = java.util.concurrent.CopyOnWriteArrayList<String>()
    private val requestedListWarehouses = java.util.concurrent.CopyOnWriteArrayList<String>()
    private val archiveQueries = java.util.concurrent.CopyOnWriteArrayList<String>()
    private val failNextWarehouseBInfo = java.util.concurrent.atomic.AtomicBoolean(false)
    @Before fun before() {
        server.dispatcher = object : okhttp3.mockwebserver.Dispatcher() {
            override fun dispatch(request: okhttp3.mockwebserver.RecordedRequest): okhttp3.mockwebserver.MockResponse {
                val url = request.requestUrl!!
                val warehouse = url.queryParameter("warehouse")
                val stock = if (warehouse == "WH2") 13 else 2
                val material = """{"id":1,"code":"TEST","name":"Synthetic","spec":"M8","unit":"件","stock":$stock}"""
                val data = when (url.encodedPath) {
                    "/api/material/info" -> {
                        if (warehouse == "WH2" && failNextWarehouseBInfo.compareAndSet(true, false)) {
                            return okhttp3.mockwebserver.MockResponse().setResponseCode(503)
                        }
                        val code = url.queryParameter("code").orEmpty()
                        requestCodes.add(code)
                        if (code == "PROJECT-ONLY") {
                            """{"id":2,"code":"PROJECT-ONLY","name":"项目仓专属件","spec":"长规格","unit":"件","stock":0}"""
                        } else material
                    }
                    "/api/material/search" -> {
                        archiveQueries.add("${url.queryParameter("keyword")}@${warehouse.orEmpty()}")
                        """[{"id":2,"code":"PROJECT-ONLY","name":"项目仓专属件","spec":"长规格","unit":"件","stock":57}]"""
                    }
                    "/api/mobile/stock/query" -> {
                        requestedListWarehouses.add(warehouse.orEmpty())
                        val keyword = url.queryParameter("keyword").orEmpty()
                        val otherWarehouse = keyword == "PROJECT-ONLY"
                        val empty = otherWarehouse || keyword == "不存在" || url.queryParameter("stock_filter") == "zero"
                        val count = if (empty) 0 else 1
                        val archiveCount = if (otherWarehouse) 1 else count
                        val items = if (empty) "[]" else "[$material]"
                        """{"items":$items,"page":1,"total_pages":1,"page_size":20,"total":$count,"keyword_material_total":$archiveCount,"server_time":"09:12"}"""
                    }
                    else -> "[]"
                }
                return okhttp3.mockwebserver.MockResponse().setHeader("Content-Type","application/json")
                    .setBody("""{"status":"success","data":$data}""")
            }
        }
        server.start()
        RetrofitClient.setSession(server.url("/").toString(), "synthetic-owner", 91)
        scan = ScanViewModel(ApplicationProvider.getApplicationContext<Application>())
        val warehouse = WarehouseDto(1, "WH1", "一号仓")
        val field = ScanViewModel::class.java.getDeclaredField("_uiState").apply { isAccessible = true }
        @Suppress("UNCHECKED_CAST")
        (field.get(scan) as MutableStateFlow<ScanUiState>).value = ScanUiState(selectedWarehouse = warehouse, warehouses = listOf(warehouse, WarehouseDto(2, "WH2", "二号仓")))
        activity = Robolectric.buildActivity(ComponentActivity::class.java).setup().visible()
    }

    private fun render(homeWarehouseId: String? = null) {
        activity.get().setContent { WmsTheme { StockQueryScreen(scan, {}, homeWarehouseId = homeWarehouseId) } }
        compose.waitForIdle()
    }
    @After fun after() {
        closeWmsTestViewModels(listOf(scan)); disposeComposeActivity(activity)
        RetrofitClient.setSession("", null); server.shutdown()
    }
    private fun settleUntil(condition: () -> Boolean) {
        val until = System.nanoTime() + java.util.concurrent.TimeUnit.SECONDS.toNanos(12)
        while (!condition() && System.nanoTime() < until) {
            org.robolectric.Shadows.shadowOf(android.os.Looper.getMainLooper()).idle()
            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()
            Thread.sleep(15)
        }
        Assert.assertTrue("The expected stock response did not arrive", condition())
        compose.waitForIdle()
    }

    private fun assertIdleList() {
        compose.mainClock.advanceTimeBy(750)
        compose.waitForIdle()
        val state = scan.uiState.value
        Assert.assertFalse(state.stockListLoading)
        Assert.assertFalse(state.stockListLoaded)
        Assert.assertTrue(state.stockListItems.isEmpty())
        compose.onNodeWithText("Synthetic").assertDoesNotExist()
        compose.onNodeWithText("本仓暂无库存记录").assertDoesNotExist()
    }

    private fun requestList() {
        compose.onNodeWithContentDescription("查询").performClick()
        settleUntil { scan.uiState.value.stockListLoaded }
    }

    @Test fun clearingOrDeletingTextDoesNotLoadTheWholeWarehouse() {
        render()
        assertIdleList()
        Assert.assertTrue(requestedListWarehouses.isEmpty())
        val field = compose.onNode(hasSetTextAction())
        field.performTextInput("TEST")
        settleUntil { scan.uiState.value.stockListLoaded }
        compose.onNodeWithText("Synthetic").assertIsDisplayed()
        compose.onNodeWithContentDescription("清空搜索").performClick()
        assertIdleList()
        field.performTextInput("TEST")
        field.performTextClearance()
        assertIdleList()
        Assert.assertEquals(listOf("WH1"), requestedListWarehouses.toList())
    }

    @Test fun homeWarehouseIsAppliedBeforeFirstListRequest() {
        render(homeWarehouseId = "2")
        assertIdleList()
        Assert.assertTrue(requestedListWarehouses.isEmpty())
        requestList()
        settleUntil { scan.uiState.value.stockListItems.firstOrNull()?.stock == 13.0 }
        Assert.assertEquals(listOf("WH2"), requestedListWarehouses.toList())
        compose.onNodeWithText("二号仓 · 共 1 条").assertIsDisplayed()
    }

    @Test fun switchingWarehouseInDetailRefreshesQuantityAndReturnsToTheSameWarehouseList() {
        render()
        requestList()
        settleUntil { scan.uiState.value.stockListItems.firstOrNull()?.stock == 2.0 }
        compose.onNodeWithText("一号仓 · 共 1 条").assertIsDisplayed()
        compose.onNodeWithText("筛选排序 · 本仓全部").assertIsDisplayed()
        compose.onNodeWithText("零库存").assertDoesNotExist()
        compose.onNodeWithText("Synthetic").performClick()
        settleUntil { scan.uiState.value.scannedMaterial?.stock == 2.0 }
        compose.onNodeWithText("一号仓库存").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("WH1 一号仓").performClick()
        compose.onNodeWithText("WH2 二号仓").performClick()
        settleUntil { scan.uiState.value.scannedMaterial?.stock == 13.0 }
        compose.onNodeWithText("二号仓库存").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("13").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("一号仓库存").assertDoesNotExist()
        compose.onNodeWithText("返回库存列表").performClick()
        settleUntil { scan.uiState.value.stockListItems.firstOrNull()?.stock == 13.0 }
        compose.onNodeWithText("二号仓 · 共 1 条").assertIsDisplayed()
        compose.onNodeWithText("13").assertIsDisplayed()
    }

    @Test fun failedWarehouseDetailDoesNotShowOldQuantityAndCanRetry() {
        render()
        requestList()
        settleUntil { scan.uiState.value.stockListItems.firstOrNull()?.stock == 2.0 }
        compose.onNodeWithText("Synthetic").performClick()
        settleUntil { scan.uiState.value.scannedMaterial?.stock == 2.0 }
        failNextWarehouseBInfo.set(true)
        compose.onNodeWithText("WH1 一号仓").performClick()
        compose.onNodeWithText("WH2 二号仓").performClick()
        settleUntil { scan.uiState.value.selectedWarehouse?.code == "WH2" && scan.uiState.value.error != null }
        compose.onNodeWithText("一号仓库存").assertDoesNotExist()
        compose.onNodeWithText("2").assertDoesNotExist()
        compose.onNodeWithText("重新查询").assertIsDisplayed().performClick()
        settleUntil { scan.uiState.value.scannedMaterial?.stock == 13.0 }
        compose.onNodeWithText("二号仓库存").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("13").assertIsDisplayed()
    }

    @Test fun explicitZeroStockFilterRemainsVisibleWhenCollapsed() {
        render()
        requestList()
        compose.onNodeWithText("筛选排序 · 本仓全部").performClick()
        compose.onNodeWithText("零库存").performScrollTo().performClick()
        settleUntil { scan.uiState.value.stockListFilter == "zero" && scan.uiState.value.stockListLoaded }
        compose.onNodeWithText("收起筛选排序").performClick()
        compose.onNodeWithText("筛选排序 · 零库存").assertIsDisplayed()
        compose.onNodeWithText("本仓当前筛选无匹配").assertIsDisplayed()
        compose.onNodeWithText("零库存").assertDoesNotExist()
    }

    @Test fun globalArchiveCandidateNeverAppearsAsAnItemOfTheSelectedWarehouse() {
        render()
        requestList()
        compose.onNode(hasSetTextAction()).performTextInput("PROJECT-ONLY")
        compose.onNodeWithContentDescription("查询").performClick()
        settleUntil { scan.uiState.value.stockListLoaded && scan.uiState.value.stockListKeywordMaterialTotal == 1 &&
            scan.uiState.value.stockListItems.isEmpty() }
        compose.onNodeWithText("本仓没有匹配的库存记录").assertIsDisplayed()
        compose.onNodeWithText("全公司档案匹配 1 项").assertIsDisplayed()
        compose.onNodeWithText("项目仓专属件").assertDoesNotExist()
        compose.onNodeWithText("查全公司物料档案").performScrollTo().performClick()
        settleUntil { scan.uiState.value.materialSuggestions.singleOrNull()?.code == "PROJECT-ONLY" }
        Assert.assertEquals(listOf("PROJECT-ONLY@"), archiveQueries.toList())
        Assert.assertNull(scan.uiState.value.materialSuggestions.single().stock)
        Assert.assertFalse(requestCodes.contains("PROJECT-ONLY"))
        compose.onNodeWithText("全公司物料档案").assertIsDisplayed()
        compose.onNodeWithText("一号仓库存").assertDoesNotExist()
        compose.onNodeWithText("0").assertDoesNotExist()
        compose.onNodeWithText("项目仓专属件").performClick()
        settleUntil { requestCodes.count { it == "PROJECT-ONLY" } == 1 && !scan.uiState.value.isLoading }
        compose.onNodeWithText("一号仓库存").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("0").assertIsDisplayed()
    }

    @Test fun speechToggleIsOnByDefaultAndPersistsWithoutQueryingStock() {
        render()
        val toggle = compose.onNodeWithContentDescription("扫码语音播报")
        toggle.assertIsDisplayed().assertIsOn().performClick()
        toggle.assertIsOff()
        render()
        compose.onNodeWithContentDescription("扫码语音播报").assertIsOff().performClick()
        compose.onNodeWithContentDescription("扫码语音播报").assertIsOn()
        Assert.assertTrue(requestCodes.isEmpty())
        Assert.assertTrue(requestedListWarehouses.isEmpty())
    }

    @Test fun oneScanCallbackTriggersOneInfoRequest() {
        render()
        // Invoke the same ViewModel entry used after the camera has decoded one barcode.
        compose.runOnIdle { scan.searchMaterialByCode("TEST") {} }
        val until = System.nanoTime() + java.util.concurrent.TimeUnit.SECONDS.toNanos(12)
        while (scan.uiState.value.scannedMaterial?.code != "TEST" && System.nanoTime() < until) {
            org.robolectric.Shadows.shadowOf(android.os.Looper.getMainLooper()).idle()
            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()
            Thread.sleep(15)
        }
        Assert.assertEquals("TEST", scan.uiState.value.scannedMaterial?.code)
        // Give any query queued by a recomposition time to reach the mock server.
        repeat(10) {
            org.robolectric.Shadows.shadowOf(android.os.Looper.getMainLooper()).idle()
            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()
            Thread.sleep(15)
        }
        Assert.assertEquals(listOf("TEST"), requestCodes.toList())
        Assert.assertTrue(requestedListWarehouses.isEmpty())
    }
}
