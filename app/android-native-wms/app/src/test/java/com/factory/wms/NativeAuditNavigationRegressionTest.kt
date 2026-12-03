package com.factory.wms

import android.app.Application
import android.content.Context
import android.os.Bundle
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import kotlinx.coroutines.flow.first
import android.os.Looper
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.ui.test.*
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.junit4.ComposeTestRule
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.navigation.NavHostController
import androidx.navigation.compose.rememberNavController
import androidx.test.core.app.ApplicationProvider
import com.factory.wms.data.api.*
import com.factory.wms.data.model.*
import com.factory.wms.data.repository.WmsRepository
import com.factory.wms.ui.navigation.*
import com.factory.wms.ui.theme.WmsTheme
import com.factory.wms.ui.viewmodel.ai.*
import com.factory.wms.ui.viewmodel.archive.MaterialArchiveViewModel
import com.factory.wms.ui.viewmodel.auth.*
import com.factory.wms.ui.viewmodel.scan.*
import com.google.gson.Gson
import kotlinx.coroutines.*
import kotlinx.coroutines.test.*
import kotlinx.coroutines.flow.MutableStateFlow
import okhttp3.mockwebserver.*
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.junit.rules.TestRule
import org.robolectric.*
import org.robolectric.android.controller.ActivityController
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.concurrent.CopyOnWriteArrayList

@Target(AnnotationTarget.FUNCTION)
@Retention(AnnotationRetention.RUNTIME)
private annotation class UseMainTestScheduler

/** Actual application graph, actual recognition CTA and parent list across Navigation Compose owners. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk=[31],application=Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@OptIn(ExperimentalCoroutinesApi::class, ExperimentalTestApi::class)
class NativeAuditNavigationRegressionTest {
    private val main=StandardTestDispatcher()
    private lateinit var stores:NativeAuditLocalStores
    private lateinit var compose: ComposeTestRule
    @get:Rule val composeRule = TestRule { base, description ->
        // Only the asynchronous recognition callback needs to drive navigation on the main test scheduler.
        compose = if (description.getAnnotation(UseMainTestScheduler::class.java) != null)
            createEmptyComposeRule(effectContext = main) else createEmptyComposeRule()
        compose.apply(base, description)
    }
    private val graphInstance = mutableIntStateOf(0)
    private var savedNavigation: Bundle? = null
    private lateinit var activity:ActivityController<ComponentActivity>
    private lateinit var server:MockWebServer
    private lateinit var nav:NavHostController
    private lateinit var parent:ScanViewModel
    private val archiveDeletePaths = CopyOnWriteArrayList<String>()
    private val materialQueries = CopyOnWriteArrayList<okhttp3.HttpUrl>()
    private val warehouseCapabilities = mapOf(
        "stocktake" to true, "object_recognize" to true,
        "material_image_write" to true, "material_label_print" to true
    )
    @Before fun before() {
        Dispatchers.setMain(main)
        DataStoreTestReset.resetWmsSettingsDataStore()
        server=MockWebServer()
        server.dispatcher=object:Dispatcher(){override fun dispatch(request:RecordedRequest):MockResponse {
            val path = request.requestUrl?.encodedPath
            if (request.method == "DELETE" && path != null && path.startsWith("/mobile/api/material_archive/images/")) {
                archiveDeletePaths.add(path)
                if (path.endsWith("/102") && archiveDeletePaths.size == 1) {
                    return MockResponse().setHeader("Content-Type", "application/json")
                        .setBody("""{"status":"error","msg":"图片删除暂时失败"}""")
                }
                return MockResponse().setHeader("Content-Type", "application/json")
                    .setBody("""{"status":"success"}""")
            }
            if (request.requestUrl?.encodedPath == "/mobile/api/material_archive/404/images") {
                return MockResponse().setResponseCode(404).setHeader("Content-Type", "application/json")
                    .setBody("""{"status":"error","msg":"物料不存在"}""")
            }
            val data=when {
                path == "/api/mobile/profile" -> Gson().toJson(mapOf(
                    "id" to 91, "username" to "nav-auditor", "role" to "warehouse",
                    "capabilities" to warehouseCapabilities
                ))
                request.path!!.startsWith("/api/warehouses") -> """{"items":[{"id":1,"code":"A","name":"Warehouse A","is_default":true}]}"""
                request.path!!.startsWith("/api/stocktake/check_orders") -> """{"orders":[{"id":11,"check_no":"CHECK-A","warehouse":"Warehouse A"}]}"""
                request.path!!.startsWith("/api/mobile/location/options") -> """{"enabled":false,"items":[],"page":1,"total_pages":1}"""
                path == "/api/material/info" -> {
                    materialQueries.add(checkNotNull(request.requestUrl))
                    """{"id":1,"code":"M001","name":"Recognized M001","spec":"S","status":"active"}"""
                }
                request.requestUrl?.encodedPath == "/mobile/api/material_archive/search" ->
                    """[{"id":17,"code":"ARCH-17","name":"档案查询记录"}]"""
                request.requestUrl?.encodedPath == "/mobile/api/material_archive/17/images" ->
                    """{"material":{"id":17,"code":"ARCH-17","name":"档案详情记录"},"images":[]}"""
                path == "/mobile/api/material_archive/18/images" -> {
                    val first = """{"id":101}"""
                    val images = if (archiveDeletePaths.count { it.endsWith("/102") } < 2) "$first,{\"id\":102}" else first
                    """{"material":{"id":18,"code":"ARCH-18","name":"带图片的合成档案"},"images":[$images]}"""
                }
                path == "/mobile/api/material_archive/19/images" -> {
                    val first = """{"id":201}"""
                    val images = if (archiveDeletePaths.none { it.endsWith("/202") }) "$first,{\"id\":202}" else first
                    """{"material":{"id":19,"code":"ARCH-19","name":"可删除图片的合成档案"},"images":[$images]}"""
                }
                else -> "{}"
            }
            return MockResponse().setHeader("Content-Type","application/json").setBody("""{"status":"success","data":$data}""")
        }}
        server.start()
        val app=ApplicationProvider.getApplicationContext<Application>()
        stores=NativeAuditLocalStores(app)
        runBlocking { WmsRepository(app).saveLoginInfo("synthetic-nav-token",server.url("/").toString(),"nav-auditor","warehouse",91,warehouseCapabilities) }
        val signedIn = RetrofitClient.sessionSnapshot()
        activity=Robolectric.buildActivity(ComponentActivity::class.java).setup().visible()
        val auth=ViewModelProvider(activity.get())[AuthViewModel::class.java]
        repeat(50){main.scheduler.runCurrent();Shadows.shadowOf(Looper.getMainLooper()).idle();Thread.sleep(10)}
        state<AuthUiState>(auth).value=AuthUiState(isLoggedIn=true,username="nav-auditor",role="warehouse",baseUrl=signedIn.server,capabilities=warehouseCapabilities)
        RetrofitClient.setSession(signedIn.server,signedIn.token,signedIn.userId,signedIn.accountScope)
        activity.get().setContent {
            key(graphInstance.intValue) {
                val controller = rememberNavController()
                val restoredController = remember(controller) {
                    controller.apply { restoreState(savedNavigation) }
                }
                SideEffect { nav = restoredController }
                WmsTheme(darkTheme = false) { AppNavGraph(restoredController) }
            }
        }
        compose.waitForIdle()
    }
    @After fun after(){
        disposeComposeActivity(activity)
        drainPendingQuantityDraftWrites { main.scheduler.runCurrent(); Shadows.shadowOf(Looper.getMainLooper()).idle() }
        main.scheduler.runCurrent();stores.close()
        RetrofitClient.setSession("",null);server.shutdown();Dispatchers.resetMain()
    }
    @Suppress("UNCHECKED_CAST")
    private fun <T> state(model:Any):MutableStateFlow<T> = model.javaClass.getDeclaredField("_uiState").apply{isAccessible=true}.get(model) as MutableStateFlow<T>

    private fun waitForText(text: String) {
        compose.waitUntil(10000) {
            main.scheduler.runCurrent()
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.onAllNodesWithText(text, useUnmergedTree = true).fetchSemanticsNodes().isNotEmpty()
        }
    }

    @Test fun archiveDetailRestoresSelectedIdAndReportsDeletedMaterial() {
        compose.runOnIdle { nav.navigate(Screen.MaterialArchive.route) }
        waitForText("档案查询记录")
        compose.onNode(hasClickAction() and hasText("档案查询记录")).performClick()
        waitForText("档案详情记录")
        compose.runOnIdle { assertEquals(17, nav.currentBackStackEntry?.arguments?.getInt("materialId")) }

        val auth = ViewModelProvider(activity.get())[AuthViewModel::class.java]
        val signedIn = auth.uiState.value
        compose.runOnIdle {
            savedNavigation = checkNotNull(nav.saveState())
            state<AuthUiState>(auth).value = AuthUiState()
            graphInstance.intValue++
        }
        compose.runOnIdle { state<AuthUiState>(auth).value = signedIn }
        waitForText("档案详情记录")
        compose.runOnIdle { assertEquals(17, nav.currentBackStackEntry?.arguments?.getInt("materialId")) }

        compose.runOnIdle { nav.navigate("${Screen.MaterialArchiveDetail.route}/404") }
        waitForText("物料不存在")
        compose.onNodeWithText("物料档案加载失败").assertIsDisplayed()
        compose.onNodeWithText("重试").assertHasClickAction()
        compose.runOnIdle { assertTrue(nav.popBackStack()) }
        waitForText("档案详情记录")
    }

    @Test fun archivePictureDeletionRequiresConfirmationAndRetainsPictureOnFailure() {
        compose.runOnIdle { nav.navigate("${Screen.MaterialArchiveDetail.route}/18") }
        waitForText("物料图片 2/5")
        val deleteTargets = compose.onAllNodes(
            hasClickAction() and hasAnyDescendant(hasContentDescription("删除")),
            useUnmergedTree = true
        )
        // 合成档案没有图片 URL，每张图片仍会显示独立的缩略图占位和序号。
        val thumbnails = compose.onAllNodesWithContentDescription("图片加载失败", useUnmergedTree = true)
        thumbnails.assertCountEquals(2)
        deleteTargets.assertCountEquals(2)

        deleteTargets[1].performScrollTo().performClick()
        compose.onNodeWithText("确定删除「带图片的合成档案」的第 2 张图片吗？").assertIsDisplayed()
        assertTrue(archiveDeletePaths.isEmpty())
        compose.onNodeWithText("取消").performClick()
        compose.onNodeWithText("确认删除").assertDoesNotExist()
        assertTrue(archiveDeletePaths.isEmpty())

        deleteTargets[1].performClick()
        compose.onNodeWithText("确认删除").performClick()
        waitForText("图片删除暂时失败")
        assertEquals(listOf("/mobile/api/material_archive/images/102"), archiveDeletePaths.toList())
        compose.onNodeWithText("物料图片 2/5").assertExists()
        thumbnails.assertCountEquals(2)
        compose.onNodeWithText("1", useUnmergedTree = true).assertExists()
        compose.onNodeWithText("2", useUnmergedTree = true).assertExists()

        // 独立验证失败后删除锁释放及原图片可重试，避免受错误提示覆盖的点击区域影响。
        compose.runOnIdle {
            val owner = checkNotNull(nav.currentBackStackEntry)
            val model = ViewModelProvider(owner)[MaterialArchiveViewModel::class.java]
            assertNull(model.uiState.value.deletingId)
            model.deleteImage(18, 102)
        }
        waitForText("物料图片 1/5")
        assertEquals(List(2) { "/mobile/api/material_archive/images/102" }, archiveDeletePaths.toList())
        thumbnails.assertCountEquals(1)
        compose.onNodeWithText("2", useUnmergedTree = true).assertDoesNotExist()
    }

    @Test fun archivePictureConfirmationDeletesOnlyTheSelectedPicture() {
        compose.runOnIdle { nav.navigate("${Screen.MaterialArchiveDetail.route}/19") }
        waitForText("物料图片 2/5")
        val deleteTargets = compose.onAllNodes(
            hasClickAction() and hasAnyDescendant(hasContentDescription("删除")),
            useUnmergedTree = true
        )
        val thumbnails = compose.onAllNodesWithContentDescription("图片加载失败", useUnmergedTree = true)
        thumbnails.assertCountEquals(2)
        deleteTargets.assertCountEquals(2)

        deleteTargets[1].performScrollTo().performClick()
        compose.onNodeWithText("确定删除「可删除图片的合成档案」的第 2 张图片吗？").assertIsDisplayed()
        assertTrue(archiveDeletePaths.isEmpty())
        compose.onNodeWithText("确认删除").performClick()
        waitForText("物料图片 1/5")
        assertEquals(listOf("/mobile/api/material_archive/images/202"), archiveDeletePaths.toList())
        thumbnails.assertCountEquals(1)
        compose.onNodeWithText("1", useUnmergedTree = true).assertExists()
        compose.onNodeWithText("2", useUnmergedTree = true).assertDoesNotExist()
    }

    @Test @UseMainTestScheduler fun recognitionReturnsLineToOriginalStocktakeWithWarehouseCheckAndArea() {
        compose.runOnIdle{nav.navigate(Screen.Stocktake.route)}
        compose.waitUntil(10000){
            main.scheduler.runCurrent();Shadows.shadowOf(Looper.getMainLooper()).idle()
            val owner=nav.getBackStackEntry(Screen.Stocktake.route)
            parent=ViewModelProvider(owner,ScanViewModel.Factory)["stocktake",ScanViewModel::class.java]
            parent.uiState.value.warehouses.isNotEmpty()&&!parent.uiState.value.isLoading
        }
        compose.runOnIdle {
            val current=parent.uiState.value
            // Input fixture only: preserve the exact context whose navigation ownership is under test.
            state<ScanUiState>(parent).value=current.copy(selectedWarehouse=WarehouseDto(1,"A","Warehouse A"),
                selectedCheckOrder=CheckOrderDto(11,"CHECK-A"),selectedLocation="AREA-7",locationEnabled=false)
            nav.navigate(Screen.StocktakeRecognize.route)
            val child = nav.getBackStackEntry(Screen.StocktakeRecognize.route)
            val ai = ViewModelProvider(child, ViewModelProvider.AndroidViewModelFactory.getInstance(activity.get().application))[AiViewModel::class.java]
            state<AiUiState>(ai).value=AiUiState(recognizedMaterial=Gson().fromJson(
                """{"extracted":{"code":"M001","name":"Recognized M001","quantity":3},"matches":[{"id":1,"code":"M001","name":"Recognized M001","spec":"S"}],"match_count":1}""",
                RecognizeMaterialResult::class.java))
        }
        compose.mainClock.advanceTimeByFrame()
        main.scheduler.runCurrent()
        compose.mainClock.advanceTimeByFrame()
        compose.onNodeWithText("加入盘点清单").assertIsEnabled().performSemanticsAction(SemanticsActions.OnClick)
        // The button validates the selected material's archive before returning to its stocktake.
        compose.waitUntil(10000) {
            main.scheduler.runCurrent()
            Shadows.shadowOf(Looper.getMainLooper()).idle()
            compose.mainClock.advanceTimeByFrame()
            nav.currentDestination?.route == Screen.Stocktake.route
        }
        compose.runOnIdle {
            assertEquals(Screen.Stocktake.route,nav.currentDestination?.route)
            assertTrue(materialQueries.any { it.queryParameter("code") == "M001" &&
                it.queryParameter("warehouse") == "A" && it.queryParameter("check_id") == "11" })
            assertNull(parent.uiState.value.materialWarnings["M001"])
            assertEquals("A",parent.uiState.value.selectedWarehouse?.code)
            assertEquals(11L,parent.uiState.value.selectedCheckOrder?.id)
            assertEquals("AREA-7",parent.uiState.value.selectedLocation)
            assertEquals("M001",parent.uiState.value.scanLines.single().material_code)
            assertEquals("AREA-7",parent.uiState.value.scanLines.single().location_code)
            assertEquals(3.0,parent.uiState.value.scanLines.single().quantity,0.0)
        }
        // The context above the list can occupy the first viewport; verify the actual
        // line remains visible after scrolling instead of assuming it starts onscreen.
        val content = compose.onNode(hasScrollAction() and hasAnyDescendant(hasText("1 行物料")), useUnmergedTree = true)
        val vertical = content.fetchSemanticsNode().config[SemanticsProperties.VerticalScrollAxisRange]
        content.performSemanticsAction(SemanticsActions.ScrollBy) { scroll -> scroll(0f, vertical.maxValue()) }
        compose.mainClock.advanceTimeUntil { vertical.value() >= vertical.maxValue() - 1f }
        compose.onNodeWithText("编码 M001").assertIsDisplayed()
    }
    @Test fun unreadableDraftRequiresExplicitConfirmationAndCancelRetainsOriginal() {
        val application=ApplicationProvider.getApplicationContext<Application>()
        val repository=WmsRepository(application)
        runBlocking { repository.saveStocktakeDraft(StocktakeDraft("A","Warehouse A",null,listOf(ScanLine("M001",3.0)))) }
        val getter=Class.forName("com.factory.wms.data.repository.WmsRepositoryKt")
            .getDeclaredMethod("getDataStore",Context::class.java).apply{isAccessible=true}
        @Suppress("UNCHECKED_CAST")
        val preferences=getter.invoke(null,application) as DataStore<Preferences>
        val key=runBlocking { preferences.data.first().asMap().keys.single{it.name.startsWith("stocktake_edit_")} }
        val stringKey=stringPreferencesKey(key.name)
        val original="{broken-json"
        runBlocking { preferences.edit{it[stringKey]=original} }
        compose.runOnIdle { nav.navigate(Screen.Stocktake.route) }
        compose.waitUntil(10000) {
            main.scheduler.runCurrent();Shadows.shadowOf(Looper.getMainLooper()).idle()
            parent=ViewModelProvider(nav.getBackStackEntry(Screen.Stocktake.route),ScanViewModel.Factory)["stocktake",ScanViewModel::class.java]
            !parent.uiState.value.isLoading && parent.uiState.value.error!=null
        }
        // Execute the real screen's delayed autosave before offering explicit deletion.
        main.scheduler.advanceTimeBy(1000);main.scheduler.runCurrent();compose.waitForIdle()
        assertEquals(original,runBlocking{preferences.data.first()[stringKey]})
        compose.onNodeWithText("清空无法读取的盘点草稿").performClick()
        compose.onNodeWithText("清空无法读取的盘点草稿？").assertExists()
        compose.onNodeWithText("取消").performClick()
        assertEquals(original,runBlocking{preferences.data.first()[stringKey]})
        compose.onNodeWithText("清空无法读取的盘点草稿").performClick()
        val existing=parent.viewModelScope.coroutineContext[Job]!!.children.toSet()
        compose.onNodeWithText("确认清空并重新盘点").performClick()
        val clearJobs=parent.viewModelScope.coroutineContext[Job]!!.children.filterNot { it in existing }.toList()
        assertTrue("Explicit confirmation must schedule the draft deletion", clearJobs.isNotEmpty())
        compose.waitUntil(10000) {
            main.scheduler.runCurrent();Shadows.shadowOf(Looper.getMainLooper()).idle()
            clearJobs.none { it.isActive }
        }
        assertNull(parent.uiState.value.draftSaveError)
        assertNull(runBlocking{preferences.data.first()[stringKey]})
        compose.onNodeWithText("清空无法读取的盘点草稿").assertDoesNotExist()
        compose.runOnIdle { parent.addScanLine(ScanLine("M002",2.0,material_name="Next material",material_spec="S")) }
        assertEquals("M002",parent.uiState.value.scanLines.single().material_code)
    }

}
