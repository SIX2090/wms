package com.factory.wms

import android.app.Application
import android.content.Context
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.platform.UriHandler
import androidx.test.core.app.ApplicationProvider
import com.factory.wms.ui.theme.WmsTheme
import com.factory.wms.update.*
import kotlinx.coroutines.*
import okhttp3.Protocol
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class)
class AppUpdatePanelTest {
    @get:Rule val compose = createEmptyComposeRule()

    @Test fun connectionClosedShowsManualDownloadAndOpensWarehouseAddress() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        val downloads = UpdateDownloadClient(UpdateDownloadClient.client().newBuilder().addInterceptor {
            throw java.io.IOException("connection closed")
        }.build())
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        val manager = AppUpdateManager(context, downloads = downloads, scope = scope, io = Dispatchers.Unconfined)
        var opened = ""
        val handler = object : UriHandler { override fun openUri(uri: String) { opened = uri } }
        val controller = Robolectric.buildActivity(ComponentActivity::class.java).setup().visible()
        try {
            controller.get().setContent {
                CompositionLocalProvider(LocalUriHandler provides handler) { WmsTheme { AppUpdatePanel(manager) } }
            }
            compose.onNodeWithText("手动下载").assertDoesNotExist()
            compose.onNodeWithText("检查更新").performClick()
            compose.onNodeWithText("更新未完成：未能连接更新服务，请重试或使用手动下载").assertIsDisplayed()
            compose.onNodeWithText("手动下载").performClick()
            assertEquals("https://gd2026.top/mobile/app", opened)
        } finally { scope.cancel(); disposeComposeActivity(controller) }
    }

    @Test fun checkButtonExecutesRealManagerAndDisplaysResultWithoutNetworkOrDatabase() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        context.getSharedPreferences("app_update", Context.MODE_PRIVATE).edit().clear().commit()
        var checks = 0
        val downloads = UpdateDownloadClient(UpdateDownloadClient.client().newBuilder().addInterceptor { chain ->
            if (chain.request().url.encodedPath == "/mobile/updates/channel.json" ||
                chain.request().url.toString() == "https://github.com/SIX2090/wms/releases/download/android-mobile-stable-channel/update.json") return@addInterceptor Response.Builder()
                .request(chain.request()).protocol(Protocol.HTTP_1_1).code(404).message("synthetic missing channel")
                .body("".toResponseBody()).build()
            checks++
            Response.Builder().request(chain.request()).protocol(Protocol.HTTP_1_1).code(200)
                .message("synthetic").body("[]".toResponseBody()).build()
        }.build())
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        val manager = AppUpdateManager(context, downloads = downloads, scope = scope, io = Dispatchers.Unconfined)
        val controller = Robolectric.buildActivity(ComponentActivity::class.java).setup().visible()
        try {
            controller.get().setContent { WmsTheme { AppUpdatePanel(manager) } }
            assertEquals("", manager.state.value.message)
            compose.onNodeWithText("自动检查并下载已验收版本").assertDoesNotExist()
            compose.onNodeWithText("检查更新").assertIsEnabled().performClick()
            compose.onNodeWithText("暂无已验收的更新，当前版本仍可使用").assertIsDisplayed()
            assertEquals(1, checks)
            compose.onNodeWithText("检查更新").performClick()
            assertEquals(2, checks)
            compose.onNodeWithText("安装更新").assertDoesNotExist()
        } finally { scope.cancel(); disposeComposeActivity(controller) }
    }
}
