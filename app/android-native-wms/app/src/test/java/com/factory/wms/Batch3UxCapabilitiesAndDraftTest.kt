package com.factory.wms

import android.app.Application
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.room.Room
import androidx.test.core.app.ApplicationProvider
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.api.WmsApiService
import com.factory.wms.data.local.AppDatabase
import com.factory.wms.data.local.PendingOperationEntity
import com.factory.wms.data.model.ApiEnvelope
import com.factory.wms.data.model.DraftScanLine
import com.factory.wms.data.model.InboundRequest
import com.factory.wms.data.model.ScanEditDraft
import com.factory.wms.data.model.ScanLine
import com.factory.wms.data.model.SubmitResult
import com.factory.wms.data.model.WarehouseDto
import com.factory.wms.data.repository.OfflineQueueManager
import com.factory.wms.data.repository.WmsRepository
import com.factory.wms.ui.components.PendingSyncBanner
import com.factory.wms.ui.navigation.MobileCapabilities
import com.factory.wms.ui.navigation.Screen
import com.factory.wms.ui.theme.WmsTheme
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import retrofit2.Response
import java.lang.reflect.Proxy
import java.util.concurrent.Executor

/**
 * Android 审计第三批客户端回归测试：
 * 1. AND-DEF-09：三态提示与断网/联网补传/失败态 UI 文案清晰区分；
 * 2. AND-DEF-08：按角色和服务端真实 AI 灰度过滤首页与写入口（不为消 403 扩权）；
 * 3. AND-DEF-12：同服务器同名重建账号（不同 userId）编辑草稿彻底隔离 + 老版本旧草稿一次性安全恢复。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class)
class Batch3UxCapabilitiesAndDraftTest {
    @get:Rule(order = Int.MIN_VALUE)
    val wmsSettings = WmsSettingsDataStoreRule()

    @get:Rule
    val compose = createEmptyComposeRule()

    private lateinit var app: Application
    private lateinit var repository: WmsRepository
    private lateinit var db: AppDatabase
    private lateinit var scope: CoroutineScope
    private val server = "https://batch3.example.invalid/"

    @Before
    fun before() {
        app = ApplicationProvider.getApplicationContext()
        repository = WmsRepository(app)
        RetrofitClient.onUnauthorized = null
        RetrofitClient.setSession(server, "token-b3", 5)
        db = Room.inMemoryDatabaseBuilder(app, AppDatabase::class.java)
            .allowMainThreadQueries()
            .setQueryExecutor(Executor { it.run() })
            .setTransactionExecutor(Executor { it.run() })
            .build()
        scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
    }

    @After
    fun after() = runBlocking {
        scope.cancel()
        db.close()
        repository.logout()
        RetrofitClient.setSession("", null, null)
    }

    @Test
    fun `AND-DEF-09 pending sync banner states queued records are not yet posted`() {
        val activity = Robolectric.buildActivity(ComponentActivity::class.java).setup().visible()
        try {
            activity.get().setContent {
                WmsTheme {
                    PendingSyncBanner(pendingCount = 1, failedCount = 0, onRetry = {})
                }
            }
            compose.onNodeWithText("1 条待同步", substring = true).assertExists()
            compose.onNodeWithText("已暂存手机，尚待同步（尚未过账）", substring = true).assertExists()
        } finally {
            disposeComposeActivity(activity)
        }
    }

    @Test
    fun `AND-DEF-09 distinguishes offline queued notice from synced posted message`() = runBlocking {
        val queuedEx = WmsRepository.Companion.OfflineQueuedException("入库")
        assertTrue(queuedEx.message.orEmpty().contains("已暂存手机，尚待同步（尚未过账）"))

        var online = false
        val manager = OfflineQueueManager(db.pendingOperationDao(), { session ->
            RetrofitClient.apiServiceFor(session)
            @Suppress("UNCHECKED_CAST")
            (Proxy.newProxyInstance(
                WmsApiService::class.java.classLoader,
                arrayOf(WmsApiService::class.java)
            ) { _, method, _ ->
                check(method.name == "submitInbound")
                Response.success(
                    ApiEnvelope(
                        status = "success",
                        success = true,
                        msg = "入库提交成功",
                        message = "入库提交成功",
                        data = SubmitResult(id = 77, order_no = "IN-SYNC-77", check_no = null)
                    )
                )
            } as WmsApiService)
        }, { online }, emptyFlow(), scope)

        val enqueued = manager.enqueue(
            requestId = "b3-sync-001",
            operationType = PendingOperationEntity.TYPE_INBOUND,
            payload = InboundRequest(
                lines = listOf(ScanLine(material_code = "MAT-B3", quantity = 2.0)),
                warehouse = "WHA",
                warehouseCode = "WHA"
            ),
            warehouseCode = "WHA",
            summary = "入库 1 项",
            session = RetrofitClient.sessionSnapshot()
        )
        assertTrue(enqueued)
        assertEquals(1, manager.pendingCount.value)
        online = true
        manager.doSync()
        assertTrue(manager.lastSyncMessage.value.orEmpty().contains("已同步过账 1 条"))
    }

    @Test
    fun `AND-DEF-08 hides unauthorized and rollout-disabled entries without widening permissions`() {
        val whAdminOnly = MobileCapabilities.resolve(
            role = "warehouse",
            serverCapabilities = mapOf(
                "direct_inbound" to true,
                "direct_outbound" to true,
                "stocktake" to true,
                "opening_stock_edit" to true,
                "document_ocr" to false,
                "object_recognize" to false,
                "voice_out_draft" to false,
                "assistant_chat" to false
            )
        )
        assertTrue(whAdminOnly.isCardVisible(Screen.Inbound))
        assertTrue(whAdminOnly.isCardVisible(Screen.Outbound))
        assertTrue(whAdminOnly.isCardVisible(Screen.Stocktake))
        assertTrue(whAdminOnly.isCardVisible(Screen.StocktakeRecord))
        assertFalse(whAdminOnly.isCardVisible(Screen.DocumentOcr))
        assertFalse(whAdminOnly.isCardVisible(Screen.ObjectRecognize))
        assertFalse(whAdminOnly.isCardVisible(Screen.AssistantChat))

        val financeCaps = MobileCapabilities.resolve(role = "finance", serverCapabilities = null)
        assertFalse(financeCaps.isCardVisible(Screen.Inbound))
        assertFalse(financeCaps.isCardVisible(Screen.Outbound))
        assertFalse(financeCaps.isCardVisible(Screen.Stocktake))
        assertFalse(financeCaps.isCardVisible(Screen.StocktakeRecord))
        assertFalse(financeCaps.isCardVisible(Screen.AssistantChat))
        assertTrue(financeCaps.isCardVisible(Screen.StockQuery))
        assertTrue(financeCaps.isCardVisible(Screen.StockDailyReport))

        val purchaseAll = MobileCapabilities.resolve(
            role = "purchase",
            serverCapabilities = mapOf(
                "direct_inbound" to false,
                "direct_outbound" to false,
                "stocktake" to false,
                "document_ocr" to true,
                "object_recognize" to false,
                "assistant_chat" to false
            )
        )
        assertTrue(purchaseAll.isCardVisible(Screen.DocumentOcr))
        assertFalse(purchaseAll.isCardVisible(Screen.Inbound))
        assertFalse(purchaseAll.isCardVisible(Screen.Outbound))
        assertFalse(purchaseAll.isCardVisible(Screen.Stocktake))
    }

    @Test
    fun `AND-DEF-12 isolates recreated same-username account by stable userId while migrating legacy draft`() = runBlocking {
        repository.saveLoginInfo(token = "t5", baseUrl = server, username = "wh1", role = "warehouse", userId = 5)
        val keyUid5 = repository.editDraftKey("inbound")
        val legacyKey = repository.legacyUsernameEditDraftKey("inbound")
        assertNotEquals(legacyKey, keyUid5)

        val draft = ScanEditDraft(
            lines = listOf(
                DraftScanLine(ScanLine(material_code = "MAT-OLD", quantity = 6.0), "旧草稿料", "S1", null)
            ),
            warehouse = WarehouseDto(id = 1, code = "WHA", name = "A仓"),
            department = null,
            employee = null,
            contractNo = "",
            requestId = "legacy-req-1"
        )
        repository.saveEditDraft(legacyKey, draft)

        repository.migrateLegacyEditDraftIfOwned(keyUid5, "inbound")
        val migrated = repository.loadEditDraft(keyUid5)
        assertNotNull(migrated)
        assertEquals("MAT-OLD", migrated?.lines?.single()?.line?.material_code)
        assertFalse(repository.hasEditDraft(legacyKey))

        repository.saveLoginInfo(token = "t9", baseUrl = server, username = "wh1", role = "warehouse", userId = 9)
        val keyUid9 = repository.editDraftKey("inbound")
        assertNotEquals(keyUid5, keyUid9)

        repository.migrateLegacyEditDraftIfOwned(keyUid9, "inbound")
        assertNull(repository.loadEditDraft(keyUid9))
    }
}
