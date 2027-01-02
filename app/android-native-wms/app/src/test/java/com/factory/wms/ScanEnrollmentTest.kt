package com.factory.wms

import android.app.Application
import android.graphics.Bitmap
import android.graphics.Canvas
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.ui.components.BarcodePresence
import com.factory.wms.ui.screens.ScanEnrollmentScreen
import com.factory.wms.ui.screens.scanLabelRegions
import com.factory.wms.ui.theme.WmsTheme
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.File

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class, qualifiers = "zh-rCN-w412dp-h915dp-xxhdpi")
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class ScanEnrollmentTest {
    @get:Rule val compose = createEmptyComposeRule()

    @Test fun smallPackagingPhotosRetryAtDoubleSizeAndKeepOriginal() = runBlocking {
        for ((width, height) in listOf(669 to 612, 568 to 560, 96 to 96)) {
            val original = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
            val sizes = mutableListOf<Pair<Int, Int>>()
            scanLabelRegions(original) { tile -> sizes.add(tile.width to tile.height) }
            assertEquals((width * 2) to (height * 2), sizes.first())
            assertTrue(!original.isRecycled)
            original.recycle()
        }
        val large = Bitmap.createBitmap(1280, 720, Bitmap.Config.ARGB_8888)
        val sizes = mutableListOf<Pair<Int, Int>>()
        scanLabelRegions(large) { tile -> sizes.add(tile.width to tile.height) }
        assertEquals(List(5) { 1536 to 864 }, sizes)
        large.recycle()
    }

    @Test fun sameCodeRearmsByRemovalOrExplicitRestartWithoutATimeLock() {
        val tracker = BarcodePresence()
        val code = listOf("3V1LX3CF")
        assertEquals(code.single(), tracker.next(code, 0))
        assertEquals(null, tracker.next(code, 100))
        assertEquals(null, tracker.next(code + "B", 110))
        assertEquals("B", tracker.next(listOf("B"), 120))
        assertEquals(code.single(), tracker.next(code, 130))
        for (time in listOf(150L, 300L, 500L)) assertEquals(null, tracker.next(emptyList(), time))
        assertEquals(code.single(), tracker.next(code, 510))
        assertEquals(code.single(), BarcodePresence().next(code, 520))
    }

    private fun capture(activity: ComponentActivity, name: String) {
        compose.runOnIdle {
            val view = activity.window.decorView
            val bitmap = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
            view.draw(Canvas(bitmap))
            val output = File("build/reports/enrollment/$name.png")
            output.parentFile?.mkdirs()
            output.outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
            bitmap.recycle()
        }
    }

    private fun scanWithReader(value: String) {
        if (compose.onAllNodes(hasSetTextAction()).fetchSemanticsNodes().isEmpty()) {
            compose.onNodeWithText("使用扫码枪").performClick()
        }
        val reader = compose.onNode(hasSetTextAction())
        reader.performTextInput(value)
        reader.performImeAction()
    }

    @Test fun readerCanFindExistingMaterialWhileOptionsAreStillLoading() {
        val server = MockWebServer()
        val previous = RetrofitClient.sessionSnapshot()
        val release = java.util.concurrent.CountDownLatch(1)
        server.dispatcher = object : okhttp3.mockwebserver.Dispatcher() {
            override fun dispatch(request: okhttp3.mockwebserver.RecordedRequest): MockResponse {
                val data = if (request.path?.startsWith("/mobile/api/enroll/options") == true) {
                    release.await(30, java.util.concurrent.TimeUnit.SECONDS)
                    """{"can_write":true}"""
                } else {
                    """{"state":"existing","code":"13606480989138","candidate_only":true,
                       "model":"XA2EVM5LC","items":[{"id":7,"code":"102910","name":"琥珀色灯","active":true}]}"""
                }
                return MockResponse().setHeader("Content-Type", "application/json")
                    .setBody("""{"status":"success","success":true,"data":$data}""")
            }
        }
        server.start()
        val activity = Robolectric.buildActivity(ComponentActivity::class.java).setup().visible()
        try {
            RetrofitClient.setSession(server.url("/").toString(), "fixture", 42)
            activity.get().setContent { WmsTheme { ScanEnrollmentScreen({}, {}) } }
            compose.waitUntil(10000) { server.requestCount == 1 }
            compose.onNodeWithText("相机扫码").assertIsEnabled()
            compose.onNodeWithText("相册识码").assertIsEnabled()
            compose.onNodeWithText("拍摄标签").assertDoesNotExist()
            scanWithReader("13606480989138")
            compose.waitUntil(10000) { compose.onAllNodesWithText("查看物料").fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText("102910", substring = true).assertExists()
            compose.onNodeWithText("绑定原厂条码").assertDoesNotExist()
            release.countDown()
            compose.onNodeWithText("更多操作").performScrollTo().performClick()
            compose.waitUntil(10000) { compose.onAllNodesWithText("绑定原厂条码").fetchSemanticsNodes().isNotEmpty() }
            assertEquals(2, server.requestCount)
        } finally {
            release.countDown()
            disposeComposeActivity(activity)
            RetrofitClient.setSession(previous.server, previous.token, previous.userId)
            server.shutdown()
        }
    }

    @Test fun candidateShowsMaterialFirstAndKeepsBindingExplicit() {
        val server = MockWebServer()
        val previous = RetrofitClient.sessionSnapshot()
        fun reply(data: String) = server.enqueue(
            MockResponse().setHeader("Content-Type", "application/json")
                .setBody("""{"status":"success","success":true,"data":$data}""")
        )
        reply("""{"can_write":true}""")
        reply("""{"state":"existing","message":"请先人工核对原档 101016","brand_name":"三菱电机",
            "gc_code":"V1LX3CF","serial_number":"2608657594","production_date":"2026-08-13",
            "model":"NF125-LXV 3P 100A","code":"MITSUBISHI:GC:V1LX3CF","candidate_only":true,
            "barcode_trust_grade":"D","items":[{"id":16,"code":"101016","name":"NF125-LXV 3P 100A","brand":"三菱","spec":"","active":true,"stock":0,"unit":"个"}]}""")
        server.start()
        val activity = Robolectric.buildActivity(ComponentActivity::class.java).setup().visible()
        try {
            RetrofitClient.setSession(server.url("/").toString(), "fixture", 42)
            activity.get().setContent { WmsTheme { ScanEnrollmentScreen({}, {}) } }
            compose.waitUntil(15000) { compose.onAllNodes(hasText("相机扫码") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText("仓库", substring = true).assertDoesNotExist()
            compose.onNodeWithText("相机扫码").assertIsDisplayed()
            compose.onNodeWithText("手工选品牌", substring = true).assertDoesNotExist()
            compose.onNodeWithText("手工输入原厂订货号", substring = true).assertDoesNotExist()
            compose.onNodeWithText("条码查询").assertDoesNotExist()
            compose.onNodeWithText("型号/订货号查重").assertDoesNotExist()
            compose.onAllNodes(hasSetTextAction()).assertCountEquals(0)
            scanWithReader("3V1LX3CF 2608657594 20260813T76CN")
            compose.waitUntil(15000) { compose.onAllNodesWithText("查看物料").fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText("101016", substring = true).assertIsDisplayed()
            compose.onNodeWithText("待核对", substring = true).assertIsDisplayed()
            compose.onNodeWithText("继续扫码").assertIsDisplayed()
            compose.onNodeWithText("库存", substring = true).assertDoesNotExist()
            compose.onNodeWithText("单位　个").assertIsDisplayed()
            compose.onNodeWithText("2608657594", substring = true).assertDoesNotExist()
            compose.onNodeWithText("包装数量", substring = true).assertDoesNotExist()
            compose.onNodeWithText("确认建档").assertDoesNotExist()
            capture(activity.get(), "existing")
            compose.onNodeWithText("更多操作").performScrollTo().performClick()
            compose.onNodeWithText("识别详情").performScrollTo().performClick()
            compose.onNodeWithText("2608657594", substring = true).assertExists()
            compose.onNodeWithText("绑定原厂条码").performScrollTo().performClick()
            compose.onNodeWithText("包装数量", substring = true).assertExists()
            compose.onNodeWithText("确认绑定").assertIsNotEnabled()
            capture(activity.get(), "verify")
            compose.onNode(isToggleable()).performClick()
            compose.onNodeWithText("确认绑定").assertIsEnabled()
            compose.onNodeWithText("取消").performClick()
            compose.onNodeWithText("继续扫码").performScrollTo().performClick()
            compose.onNodeWithText("扫码枪 / PDA").assertExists()
            compose.onNodeWithText("记录 1").performClick()
            compose.onNodeWithText("待确认 1", substring = true).assertExists()
            capture(activity.get(), "history")
            assertEquals(2, server.requestCount)
        } finally {
            disposeComposeActivity(activity)
            RetrofitClient.setSession(previous.server, previous.token, previous.userId)
            server.shutdown()
        }
    }

    @Test fun duplicateReferenceCannotBeCreated() {
        val server = MockWebServer()
        val previous = RetrofitClient.sessionSnapshot()
        fun reply(data: String) = server.enqueue(
            MockResponse().setHeader("Content-Type", "application/json")
                .setBody("""{"status":"success","success":true,"data":$data}""")
        )
        reply("""{"can_write":true,"warehouses":[{"code":"DEMO","name":"测试仓"}],"brands":[{"id":1,"code":"schneider","name":"施耐德"},{"id":2,"code":"mitsubishi","name":"三菱电机"},{"id":3,"code":"chint","name":"正泰"}]}""")
        reply("""{"state":"duplicate","message":"同一施耐德产品标识已有多条物料档案，请勿重复建档","brand_code":"schneider","brand_name":"施耐德","reference":"XA2AA51",
             "items":[{"id":1,"code":"DEMO01","name":"按钮","brand":"施耐德","spec":"XA2AA51","active":true,"stock":2,"unit":"个"},
             {"id":2,"code":"DEMO02","name":"按钮开关","brand":"施耐德","spec":"XA2AA51","active":true,"stock":7,"unit":"个"}]}""")
        server.start()
        val activity = Robolectric.buildActivity(ComponentActivity::class.java).setup().visible()
        try {
            RetrofitClient.setSession(server.url("/").toString(), "fixture", 42)
            activity.get().setContent { WmsTheme { ScanEnrollmentScreen({}, {}) } }
            compose.waitUntil(15000) { compose.onAllNodes(hasText("相机扫码") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText("测试仓", substring = true).assertDoesNotExist()
            capture(activity.get(), "start")
            scanWithReader("3606487513339")
            compose.waitUntil(15000) { compose.onAllNodesWithText("DEMO02", substring = true).fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText("DEMO01", substring = true).assertExists()
            compose.onNodeWithText("确认建档").assertDoesNotExist()
            capture(activity.get(), "duplicate")
            assertEquals(2, server.requestCount)
            assertEquals("/mobile/api/enroll/options?scope=material", server.takeRequest().path)
            val path = server.takeRequest().path.orEmpty()
            assertTrue(path.contains("code=3606487513339"))
            assertTrue(!path.contains("warehouse"))
        } finally {
            disposeComposeActivity(activity)
            RetrofitClient.setSession(previous.server, previous.token, previous.userId)
            server.shutdown()
        }
    }

    @Test fun multiBrandNewAndIncompleteScenarios() {
        val server = MockWebServer()
        val previous = RetrofitClient.sessionSnapshot()
        fun reply(data: String) = server.enqueue(
            MockResponse().setHeader("Content-Type", "application/json")
                .setBody("""{"status":"success","success":true,"data":$data}""")
        )
        reply("""{"can_write":true,"warehouses":[{"code":"DEMO","name":"库存仓"}],"brands":[{"id":2,"code":"mitsubishi","name":"三菱电机"},{"id":3,"code":"chint","name":"正泰"}],"categories":[{"id":23,"code":"101","name":"三菱电器"}],"units":[{"id":18,"name":"台"},{"id":1,"name":"个"}]}""")
        reply("""{"state":"review","message":"候选条码/G/C（D级）未经最终验证，请人工核对型号后再建档","brand_code":"mitsubishi","brand_name":"三菱电机","gc_code":"V1LX3CF","serial_number":"2608657594","production_date":"2026-08-13","reference":"NF125-LXV 3P 100A","model":"NF125-LXV 3P 100A","name":"塑料外壳式断路器","code":"MITSUBISHI:GC:V1LX3CF","package":"单品","bound":false,"candidate_only":true,"barcode_trust_grade":"D","category_id":23,"category_code":"101","category_name":"三菱电器","predicted_code":"101076","unit_id":1}""")
        reply("""{"state":"incomplete","message":"关键参数不完整（缺少：极数、额定电流、脱扣曲线），暂不能建档","brand_code":"chint","brand_name":"正泰","series":"NXB-63","model":"NXB-63","missing_labels":["极数","额定电流","脱扣曲线"]}""")
        server.start()
        val activity = Robolectric.buildActivity(ComponentActivity::class.java).setup().visible()
        try {
            RetrofitClient.setSession(server.url("/").toString(), "fixture", 42)
            activity.get().setContent { WmsTheme { ScanEnrollmentScreen({}, {}) } }
            compose.waitUntil(15000) { compose.onAllNodes(hasText("相机扫码") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText("库存仓", substring = true).assertDoesNotExist()
            scanWithReader("3V1LX3CF           2608657594       20260813T76CN")
            compose.waitUntil(15000) { compose.onAllNodesWithText("101076", substring = true).fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText("三菱电器", substring = true).assertExists()
            compose.onNodeWithText("确认建档").assertIsNotEnabled()
            compose.onNodeWithText("保存并继续扫码").assertDoesNotExist()
            compose.onNodeWithText("供应商", substring = true).assertDoesNotExist()
            capture(activity.get(), "new_mitsubishi")
            compose.onNodeWithText("识别详情").performScrollTo().performClick()
            compose.onNodeWithText("G/C:V1LX3CF", substring = true).assertExists()
            compose.onNodeWithText("已剥离S/N:2608657594", substring = true).assertExists()

            compose.onNodeWithText("取消建档").performScrollTo().performClick()
            scanWithReader("NXB-63")
            compose.waitUntil(15000) { compose.onAllNodesWithText("待识别关键参数", substring = true).fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText("确认建档").assertDoesNotExist()
            capture(activity.get(), "incomplete_chint")
            compose.onNodeWithText("补充产品资料").assertExists()
            reply("""{"state":"unknown","code":"TEST","message":"目录未收录"}""")
            compose.onNodeWithText("重新扫码").performScrollTo().performClick()
            scanWithReader("TEST")
            compose.waitUntil(15000) { compose.onAllNodesWithText("暂未识别产品").fetchSemanticsNodes().isNotEmpty() }
            capture(activity.get(), "unknown")
            compose.onNodeWithText("补充产品资料").performClick()
            compose.onNodeWithText("完整产品型号").assertExists()
            compose.onNodeWithText("核对并查重").assertExists()
            capture(activity.get(), "supplement")
            compose.onNodeWithText("取消").performScrollTo().performClick()
            compose.onNodeWithText("暂未识别产品").assertExists()
        } finally {
            disposeComposeActivity(activity)
            RetrofitClient.setSession(previous.server, previous.token, previous.userId)
            server.shutdown()
        }
    }
}
