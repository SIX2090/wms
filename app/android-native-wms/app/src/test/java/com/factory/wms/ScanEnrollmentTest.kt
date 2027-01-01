package com.factory.wms

import android.app.Application
import android.graphics.Bitmap
import android.graphics.Canvas
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.ui.screens.ScanEnrollmentScreen
import com.factory.wms.ui.theme.WmsTheme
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
            compose.waitUntil(15000) { compose.onAllNodesWithText("测试仓", substring = true).fetchSemanticsNodes().isNotEmpty() }
            capture(activity.get(), "start")
            compose.onAllNodes(hasSetTextAction())[0].performTextInput("3606487513339")
            compose.onNodeWithText("条码查询").performClick()
            compose.waitUntil(15000) { compose.onAllNodesWithText("DEMO02", substring = true).fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText("DEMO01", substring = true).assertExists()
            compose.onNodeWithText("确认保存").assertDoesNotExist()
            capture(activity.get(), "duplicate")
            assertEquals(2, server.requestCount)
            assertEquals("/mobile/api/enroll/options", server.takeRequest().path)
            assertTrue(server.takeRequest().path.orEmpty().contains("code=3606487513339"))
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
        reply("""{"can_write":true,"warehouses":[{"code":"DEMO","name":"库存仓"}],"brands":[{"id":2,"code":"mitsubishi","name":"三菱电机"},{"id":3,"code":"chint","name":"正泰"}],"categories":[{"id":10,"name":"PLC"}],"units":[{"id":18,"name":"台"}]}""")
        reply("""{"state":"new","message":"未发现相同物料，请核对后建档","brand_code":"mitsubishi","brand_name":"三菱电机","reference":"FX5U-32MT/ES","model":"FX5U-32MT/ES","name":"可编程控制器","code":"04902901777777","package":"单品","bound":false,"category_id":10,"unit_id":18}""")
        reply("""{"state":"incomplete","message":"关键参数不完整（缺少：极数、额定电流、脱扣曲线），暂不能建档","brand_code":"chint","brand_name":"正泰","series":"NXB-63","model":"NXB-63","missing_labels":["极数","额定电流","脱扣曲线"]}""")
        server.start()
        val activity = Robolectric.buildActivity(ComponentActivity::class.java).setup().visible()
        try {
            RetrofitClient.setSession(server.url("/").toString(), "fixture", 42)
            activity.get().setContent { WmsTheme { ScanEnrollmentScreen({}, {}) } }
            compose.waitUntil(15000) { compose.onAllNodesWithText("库存仓", substring = true).fetchSemanticsNodes().isNotEmpty() }
            compose.onAllNodes(hasSetTextAction())[0].performTextInput("4902901777777")
            compose.onNodeWithText("条码查询").performClick()
            compose.waitUntil(15000) { compose.onAllNodesWithText("FX5U-32MT/ES", substring = true).fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText("确认保存").assertExists()
            capture(activity.get(), "new_mitsubishi")

            compose.onNodeWithText("取消 / 继续扫码").performClick()
            compose.onAllNodes(hasSetTextAction())[0].performTextInput("NXB-63")
            compose.onNodeWithText("条码查询").performClick()
            compose.waitUntil(15000) { compose.onAllNodesWithText("待识别关键参数", substring = true).fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText("确认保存").assertDoesNotExist()
            capture(activity.get(), "incomplete_chint")
        } finally {
            disposeComposeActivity(activity)
            RetrofitClient.setSession(previous.server, previous.token, previous.userId)
            server.shutdown()
        }
    }
}
