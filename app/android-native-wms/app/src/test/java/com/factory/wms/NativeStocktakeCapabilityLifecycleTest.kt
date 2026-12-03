package com.factory.wms

import android.app.Application
import android.os.Looper
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.runtime.SideEffect
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.lifecycle.ViewModelProvider
import androidx.navigation.NavHostController
import androidx.navigation.compose.rememberNavController
import androidx.test.core.app.ApplicationProvider
import com.factory.wms.data.api.AuthEventBus
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.ui.navigation.AppNavGraph
import com.factory.wms.ui.navigation.Screen
import com.factory.wms.ui.theme.WmsTheme
import com.factory.wms.ui.viewmodel.auth.AuthViewModel
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import okhttp3.Interceptor
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows
import org.robolectric.android.controller.ActivityController
import org.robolectric.annotation.Config
import java.util.concurrent.CompletableFuture
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class)
@OptIn(ExperimentalCoroutinesApi::class)
class NativeStocktakeCapabilityLifecycleTest {
    @get:Rule val compose = createEmptyComposeRule()
    private lateinit var host: ActivityController<ComponentActivity>
    private lateinit var stores: NativeAuditLocalStores
    private lateinit var nav: NavHostController
    private lateinit var auth: AuthViewModel
    private val allowed = AtomicBoolean(true)
    private val deniedRequest = AtomicBoolean(false)
    private val profiles = AtomicInteger()
    private val secondLogin = AtomicBoolean(false)
    private val secondProfiles = AtomicInteger()
    private val denyProfile = AtomicBoolean(false)
    private val holdProfile = AtomicBoolean(false)
    private val held = CountDownLatch(1)
    private val release = CountDownLatch(1)
    private val main = StandardTestDispatcher()
    private val client = RetrofitClient.sharedOkHttpClient()
    private val interceptors = OkHttpClient::class.java.getDeclaredField("interceptors").apply { isAccessible = true }
    private lateinit var original: List<Interceptor>

    private fun drainMain() {
        main.scheduler.runCurrent()
        Shadows.shadowOf(Looper.getMainLooper()).idle()
    }

    private fun awaitState(check: () -> Boolean) {
        compose.waitUntil(10_000) { drainMain(); check() }
    }

    @Before fun start() {
        Dispatchers.setMain(main)
        DataStoreTestReset.resetWmsSettingsDataStore()
        stores = NativeAuditLocalStores(ApplicationProvider.getApplicationContext())
        original = client.interceptors
        interceptors.set(client, original + Interceptor { chain ->
            val request = chain.request()
            val profile = request.url.encodedPath == "/api/mobile/profile"
            val status = when {
                profile && denyProfile.get() -> 403
                request.url.encodedPath == "/mobile/api/material_archive/97001/images" && deniedRequest.compareAndSet(true, false) -> 403
                else -> 200
            }
            val body = if (request.url.encodedPath == "/api/login") {
                val second = secondLogin.get()
                val id = if (second) 9 else 5
                """{"status":"success","data":{"token":"session-$id","user":{"id":$id,"username":"stock-$id","role":"warehouse"},"capabilities":{"stocktake":true,"object_recognize":true}}}"""
            } else if (profile) {
                profiles.incrementAndGet()
                val id = if (request.header("Authorization") == "Bearer session-9") 9 else 5
                if (id == 9) secondProfiles.incrementAndGet()
                val canRecognize = allowed.get()
                if (holdProfile.compareAndSet(true, false)) {
                    held.countDown()
                    check(release.await(25, TimeUnit.SECONDS))
                }
                """{"status":"success","success":true,"data":{"id":$id,"username":"stock-$id","role":"warehouse","capabilities":{"direct_inbound":true,"stocktake":true,"object_recognize":$canRecognize}}}"""
            } else """{"status":"error","success":false,"msg":"合成环境"}"""
            Response.Builder().request(request).protocol(Protocol.HTTP_1_1).code(status).message("synthetic")
                .body(body.toResponseBody("application/json".toMediaType())).build()
        })
        host = Robolectric.buildActivity(ComponentActivity::class.java).setup().visible()
        auth = ViewModelProvider(host.get())[AuthViewModel::class.java]
        awaitState { !auth.uiState.value.isRestoringSession }
        val address = "https://stocktake.example.invalid/"
        auth.login("stock-5", "synthetic-login", address)
        awaitState { auth.uiState.value.isLoggedIn && auth.uiState.value.capabilities?.get("object_recognize") == true }
        host.get().setContent { WmsTheme {
            val controller = rememberNavController()
            SideEffect { nav = controller }
            AppNavGraph(controller)
        } }
        awaitState { profiles.get() > 0 && auth.uiState.value.capabilities?.get("direct_inbound") == true && ::nav.isInitialized }
        compose.runOnIdle { nav.navigate(Screen.Stocktake.route) }
        compose.onNodeWithText("识物盘点").assertExists()
    }

    @After fun close() {
        release.countDown()
        try {
            if (::host.isInitialized) disposeComposeActivity(host)
            if (::auth.isInitialized) closeWmsTestViewModels(listOf(auth), ::drainMain)
            if (::stores.isInitialized) {
                // DataStore may be finishing an edit on the test Main dispatcher when the screen closes.
                val closed = CompletableFuture.runAsync { stores.close() }
                awaitState { closed.isDone }
                closed.join()
            }
        } finally {
            if (::original.isInitialized) interceptors.set(client, original)
            RetrofitClient.setToken(null)
            RetrofitClient.setBaseUrl("")
            Dispatchers.resetMain()
        }
    }

    @Test fun resumedSessionLosesRecognitionAndDirectRouteReturnsToItsStocktakeParent() {
        compose.runOnIdle { nav.navigate(Screen.StocktakeRecognize.route) }
        awaitState { nav.currentDestination?.route == Screen.StocktakeRecognize.route }
        val previous = profiles.get()
        allowed.set(false)
        host.pause().resume()
        awaitState { profiles.get() > previous && auth.uiState.value.capabilities?.get("object_recognize") == false }
        awaitState { nav.currentDestination?.route == Screen.Stocktake.route }
        compose.onNodeWithText("识物盘点").assertDoesNotExist()
        compose.runOnIdle { nav.navigate(Screen.StocktakeRecognize.route) }
        compose.waitForIdle()
        assertEquals(Screen.Stocktake.route, nav.currentDestination?.route)
    }

    @Test fun forbiddenBusinessRequestRefreshesCapabilitiesDuringTheSameSession() {
        val previous = profiles.get()
        allowed.set(false)
        deniedRequest.set(true)
        val response = runBlocking { RetrofitClient.apiService.getMaterialArchiveImages(97001) }
        assertEquals(403, response.code())
        awaitState { profiles.get() > previous && auth.uiState.value.capabilities?.get("object_recognize") == false }
        compose.onNodeWithText("识物盘点").assertDoesNotExist()
        assertEquals(Screen.Stocktake.route, nav.currentDestination?.route)
    }

    private fun holdCurrentProfile() {
        holdProfile.set(true)
        auth.refreshCapabilities()
        awaitState { held.count == 0L }
    }

    private fun deniedBusinessRequest() {
        deniedRequest.set(true)
        val response = runBlocking { RetrofitClient.apiService.getMaterialArchiveImages(97001) }
        assertEquals(403, response.code())
        main.scheduler.runCurrent()
    }

    @Test fun businessDenialsWhileAnOldProfileIsInFlightTriggerOneFreshProfile() {
        val before = profiles.get()
        holdCurrentProfile()
        allowed.set(false)
        repeat(3) { deniedBusinessRequest() }
        assertEquals(before + 1, profiles.get())
        release.countDown()
        awaitState { auth.uiState.value.capabilities?.get("object_recognize") == false }
        assertEquals(before + 2, profiles.get())
        compose.onNodeWithText("识物盘点").assertDoesNotExist()
    }

    @Test fun newLoginCanRefreshWhileThePreviousAccountsProfileIsStillReturning() {
        holdCurrentProfile()
        val previous = RetrofitClient.sessionSnapshot()
        secondLogin.set(true)
        auth.login("stock-9", "synthetic-login", previous.server)
        awaitState { auth.uiState.value.username == "stock-9" && RetrofitClient.sessionSnapshot().userId == 9 }
        allowed.set(false)
        deniedBusinessRequest()
        awaitState { secondProfiles.get() > 0 && auth.uiState.value.capabilities?.get("object_recognize") == false }
        release.countDown()
        assertEquals("stock-9", auth.uiState.value.username)
        compose.onNodeWithText("识物盘点").assertDoesNotExist()
    }

    @Test fun aBufferedForbiddenEventFromThePreviousGenerationCannotHideTheCurrentOne() {
        val received = mutableListOf<Long>()
        val listener = CoroutineScope(main).launch(start = CoroutineStart.UNDISPATCHED) {
            received.add(AuthEventBus.forbiddenEvents.first())
        }
        val previous = RetrofitClient.sessionSnapshot()
        try {
            AuthEventBus.notifyForbidden(previous.generation)
            RetrofitClient.setSession(previous.server, "session-9", 9)
            val current = RetrofitClient.sessionSnapshot()
            AuthEventBus.notifyForbidden(current.generation)
            AuthEventBus.notifyForbidden(previous.generation)
            main.scheduler.runCurrent()
            assertEquals(listOf(current.generation), received)
        } finally {
            listener.cancel()
        }
    }

    @Test fun refusalOfTheProfileRequestDoesNotScheduleAnotherProfile() {
        val before = profiles.get()
        denyProfile.set(true)
        deniedBusinessRequest()
        awaitState { profiles.get() > before && client.dispatcher.runningCallsCount() == 0 }
        main.scheduler.advanceTimeBy(1000)
        main.scheduler.runCurrent()
        assertEquals(before + 1, profiles.get())
        assertEquals(true, auth.uiState.value.capabilities?.get("object_recognize"))
    }
}
