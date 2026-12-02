package com.factory.wms

import android.app.Application
import androidx.room.Room
import androidx.test.core.app.ApplicationProvider
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.api.WmsApiService
import com.factory.wms.data.local.AppDatabase
import com.factory.wms.data.local.PendingOperationEntity
import com.factory.wms.data.model.ApiEnvelope
import com.factory.wms.data.model.OutboundRequest
import com.factory.wms.data.model.ScanLine
import com.factory.wms.data.model.SubmitResult
import com.factory.wms.data.repository.OfflineQueueManager
import com.factory.wms.ui.navigation.canDirectOutboundForRole
import com.google.gson.Gson
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.coroutines.runBlocking
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import retrofit2.Response
import java.lang.reflect.Proxy
import java.util.concurrent.Executor

/**
 * AND-DEF-01 客户端回归：
 * 1. production 角色禁止展示 Android 直接出库入口；仓管/管理员保留；
 * 2. 旧队列中残留的出库记录遇到服务端 403 权限拒绝时，转为 STATUS_AUTH_REQUIRED，
 *    明确提示原因且不会显示已过账或无限自动重试。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class)
class ProductionOutboundRoleGuardTest {
    private val server = "https://prod-guard.example.invalid/"
    private lateinit var db: AppDatabase
    private lateinit var manager: OfflineQueueManager
    private lateinit var scope: CoroutineScope
    private var sendCount = 0
    private val dao get() = db.pendingOperationDao()

    @Before
    fun before() {
        sendCount = 0
        RetrofitClient.onUnauthorized = null
        RetrofitClient.setSession(server, "synthetic-prod", 21)
        db = Room.inMemoryDatabaseBuilder(ApplicationProvider.getApplicationContext(), AppDatabase::class.java)
            .allowMainThreadQueries()
            .setQueryExecutor(Executor { it.run() })
            .setTransactionExecutor(Executor { it.run() })
            .build()
        scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
        manager = OfflineQueueManager(dao, { session ->
            RetrofitClient.apiServiceFor(session)
            @Suppress("UNCHECKED_CAST")
            (Proxy.newProxyInstance(
                WmsApiService::class.java.classLoader,
                arrayOf(WmsApiService::class.java)
            ) { _, method, _ ->
                check(method.name == "submitOutbound")
                sendCount++
                val raw = okhttp3.Response.Builder()
                    .request(Request.Builder().url(server + "api/outbound").build())
                    .protocol(Protocol.HTTP_1_1)
                    .code(403)
                    .message("Forbidden")
                    .build()
                Response.error<ApiEnvelope<SubmitResult>>(
                    """{"status":"error","success":false,"msg":"当前账号没有权限执行该操作"}""".toResponseBody(),
                    raw
                )
            } as WmsApiService)
        }, { true }, emptyFlow(), scope)
    }

    @After
    fun after() {
        scope.cancel()
        db.close()
        RetrofitClient.setSession("", null)
    }

    @Test
    fun `production role hides direct outbound while warehouse keeps it`() {
        assertFalse(canDirectOutboundForRole("production"))
        assertFalse(canDirectOutboundForRole(" PRODUCTION "))
        assertTrue(canDirectOutboundForRole("warehouse"))
        assertTrue(canDirectOutboundForRole("admin"))
    }

    @Test
    fun `queued outbound receiving 403 marks auth required and stops auto retry`() = runBlocking {
        val req = OutboundRequest(
            lines = listOf(ScanLine(material_code = "MAT-01", quantity = 2.0)),
            warehouse = "A仓",
            warehouse_code = "WHA"
        )
        val ok = manager.enqueue(
            requestId = "prod-out-403",
            operationType = PendingOperationEntity.TYPE_OUTBOUND,
            payload = req,
            warehouseCode = "WHA",
            summary = "出库 1 项",
            session = RetrofitClient.sessionSnapshot()
        )
        assertTrue(ok)

        manager.syncNow()
        assertEquals(1, sendCount)
        val row = dao.listAll().single { it.requestId == "prod-out-403" }
        assertEquals(PendingOperationEntity.STATUS_AUTH_REQUIRED, row.status)
        assertTrue(row.lastError.orEmpty().contains("权限"))
        assertEquals(0, manager.pendingCount.value)
        assertEquals(1, manager.failedCount.value)

        // 再次触发同步不得无限重放已被 403 拒绝的出库记录
        manager.syncNow()
        assertEquals(1, sendCount)
    }
}
