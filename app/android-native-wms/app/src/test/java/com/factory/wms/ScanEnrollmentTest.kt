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

    @Test fun duplicateReferenceCannotBeCreated() {
        val server = MockWebServer()
        val previous = RetrofitClient.sessionSnapshot()
        fun reply(data: String) = server.enqueue(MockResponse().setHeader("Content-Type", "application/json")
            .setBody("""{"status":"success","success":true,"data":$data}"""))
        reply("""{"can_write":true,"warehouses":[{"code":"DEMO","name":"测试仓"}]}""")
        reply("""{"state":"duplicate","message":"同一订货号已有多条物料档案，请勿重复建档","reference":"XA2AA51",
             "items":[{"id":1,"code":"DEMO01","name":"按钮","brand":"施耐德","spec":"XA2AA51","active":true,"stock":2,"unit":"个"},
             {"id":2,"code":"DEMO02","name":"按钮开关","brand":"施耐德","spec":"XA2AA51","active":true,"stock":7,"unit":"个"}]}""")
        server.start()
        val activity = Robolectric.buildActivity(ComponentActivity::class.java).setup().visible()
        fun capture(name: String) {
            compose.runOnIdle {
                val view = activity.get().window.decorView
                val bitmap = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
                view.draw(Canvas(bitmap))
                val output = File("build/reports/enrollment/$name.png")
                output.parentFile.mkdirs()
                output.outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
                bitmap.recycle()
            }
        }
        try {
            RetrofitClient.setSession(server.url("/").toString(), "fixture", 42)
            activity.get().setContent { WmsTheme { ScanEnrollmentScreen({}, {}) } }
            compose.waitUntil(15000) { compose.onAllNodesWithText("测试仓", substring = true).fetchSemanticsNodes().isNotEmpty() }
            capture("start")
            compose.onNode(hasSetTextAction()).performTextInput("3606487513339")
            compose.onNodeWithText("条码查询").performClick()
            compose.waitUntil(15000) { compose.onAllNodesWithText("DEMO02", substring = true).fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText("DEMO01", substring = true).assertExists()
            compose.onNodeWithText("确认保存").assertDoesNotExist()
            capture("duplicate")
            assertEquals(2, server.requestCount)
            assertEquals("/mobile/api/enroll/options", server.takeRequest().path)
            assertTrue(server.takeRequest().path.orEmpty().contains("code=3606487513339"))
        } finally {
            disposeComposeActivity(activity)
            RetrofitClient.setSession(previous.server, previous.token, previous.userId)
            server.shutdown()
        }
    }
}
