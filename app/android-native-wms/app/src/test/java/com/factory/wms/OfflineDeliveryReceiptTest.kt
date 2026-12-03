package com.factory.wms

import android.app.Application
import androidx.test.core.app.ApplicationProvider
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.model.*
import com.factory.wms.data.repository.OfflineQueueManager
import com.factory.wms.data.repository.SyncReceiptStore
import com.factory.wms.data.repository.WmsRepository
import com.google.gson.Gson
import java.io.EOFException
import java.net.ConnectException
import kotlinx.coroutines.runBlocking
import okhttp3.Interceptor
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class)
class OfflineDeliveryReceiptTest {
    private val application get() = ApplicationProvider.getApplicationContext<Application>()
    private val server = "https://synthetic-a.invalid/"
    private val effects = linkedMapOf<String, String>()
    private val sentBodies = mutableMapOf<String, MutableList<String>>()
    private val detailRequests = mutableListOf<okhttp3.HttpUrl>()
    private val warehouse = "B"
    private var connected = true
    private var dropResponse = true
    private var omitNumber = false
    private var rejectPreflight = false
    private var allowReplay = false
    private lateinit var repo: WmsRepository
    private lateinit var db: com.factory.wms.data.local.AppDatabase
    private lateinit var client: OkHttpClient
    private lateinit var original: List<Interceptor>
    private val interceptors = OkHttpClient::class.java.getDeclaredField("interceptors").apply { isAccessible = true }

    @Before fun setup() {
        RetrofitClient.setSession(server, "synthetic", 7, "original-account")
        repo = WmsRepository(application)
        val direct = java.util.concurrent.Executor { it.run() }
        db = androidx.room.Room.inMemoryDatabaseBuilder(application, com.factory.wms.data.local.AppDatabase::class.java)
            .allowMainThreadQueries().setQueryExecutor(direct).setTransactionExecutor(direct).build()
        db.openHelper.writableDatabase
        WmsRepository::class.java.getDeclaredField("db").apply { isAccessible = true }.set(repo, db)
        WmsRepository::class.java.getDeclaredField("dbInitialized").apply { isAccessible = true }.setBoolean(repo, true)
        OfflineQueueManager::class.java.getDeclaredField("instance").apply { isAccessible = true }.set(null, null)
        client = RetrofitClient::class.java.getDeclaredField("okHttpClient").apply { isAccessible = true }
            .get(RetrofitClient) as OkHttpClient
        original = client.interceptors
        // Replace only the physical transport. Run the actual bound network interceptors before
        // the synthetic server reads the request. No DNS, external socket or production URL.
        interceptors.set(client, original + Interceptor { chain ->
            if (!connected) throw ConnectException("synthetic connection refused")
            fun exchange(index: Int, request: Request): Response {
                if (index < client.networkInterceptors.size) {
                    return client.networkInterceptors[index].intercept(object : Interceptor.Chain by chain {
                        override fun request() = request
                        override fun proceed(request: Request) = exchange(index + 1, request)
                    })
                }
                val path = request.url.encodedPath
                if (path.endsWith("/preflight") && rejectPreflight) {
                    return Response.Builder().request(request).protocol(Protocol.HTTP_1_1).code(400)
                        .message("Insufficient stock").body("""{"status":"error","msg":"库存不足"}"""
                            .toResponseBody("application/json".toMediaType())).build()
                }
                val value = if (request.method == "GET") {
                    detailRequests += request.url
                    when (path) {
                        "/api/mobile/stocktake/list" ->
                            """{"items":[{"id":100,"check_no":"SYN-STOCKTAKE-EXTRA"},{"id":42,"check_no":"SYN-STOCKTAKE"}],"total_pages":1}"""
                        "/api/mobile/stocktake/detail" -> """{"id":42,"check_no":"SYN-STOCKTAKE","warehouse":"B","items":[]}"""
                        "/api/mobile/in_order/17" -> """{"id":17,"order_no":"SYN-INBOUND","warehouse":"B","items":[]}"""
                        "/api/mobile/out_order/17" -> """{"id":17,"order_no":"SYN-OUTBOUND","warehouse":"B","items":[]}"""
                        else -> error("Unexpected receipt detail: $path")
                    }
                } else if (path.endsWith("/preflight")) "{}" else {
                    val key = checkNotNull(request.header("X-Idempotency-Key"))
                    val body = okio.Buffer().also { checkNotNull(request.body).writeTo(it) }.readUtf8()
                    sentBodies.getOrPut(key) { mutableListOf() } += body
                    val op = path.substringAfterLast('/')
                    val number = effects.getOrPut(key) { "SYN-" + op.uppercase() }
                    if (dropResponse) throw EOFException("synthetic committed response lost")
                    val field = if (op == "stocktake") "check_no" else "order_no"
                    if (omitNumber) """{"id":17}""" else """{"id":17,"$field":"$number"}"""
                }
                val json = """{"status":"success","success":true,"data":$value}"""
                return Response.Builder().request(request).protocol(Protocol.HTTP_1_1).code(200)
                    .message("OK").body(json.toResponseBody("application/json".toMediaType())).build()
            }
            exchange(0, chain.request())
        })
        val queue = checkNotNull(repo.offlineQueue)
        OfflineQueueManager::class.java.getDeclaredField("currentlyOnline").apply { isAccessible = true }
            .set(queue, { allowReplay })
    }

    @After fun cleanup() {
        interceptors.set(client, original)
        db.close()
        RetrofitClient.setSession("", null)
    }

    private suspend fun send(op: String, key: String) = when (op) {
        "inbound" -> repo.submitInbound(InboundRequest(listOf(ScanLine("SYN", 2.0)), warehouseCode = warehouse), key)
        "outbound" -> repo.submitOutbound(OutboundRequest(listOf(ScanLine("SYN", 2.0)), warehouseCode = warehouse,
            remark = "夜班领用"), key)
        else -> repo.submitStocktake(StocktakeRequest(listOf(StocktakeLine("SYN", 2.0)), warehouseCode = warehouse, checkId = 8), key)
    }

    @Test fun committedButLostReplyNeverClaimsUnpostedForAllThreeWrites() = runBlocking {
        val outcomes = listOf("inbound", "outbound", "stocktake").associateWith { op ->
            val reason = send(op, "lost-$op").exceptionOrNull()?.message.orEmpty()
            reason
        }
        assertEquals(3, effects.size)
        outcomes.forEach { (type, reason) ->
            assertTrue("$type result was $reason", reason.contains("已提交，服务器结果待核对，请勿重新开单"))
            assertFalse(reason.contains("尚未过账"))
        }
    }

    @Test fun failureBeforeConnectionCanSafelySayNotPosted() = runBlocking {
        connected = false
        for (op in listOf("inbound", "outbound", "stocktake")) {
            assertTrue(send(op, "offline-$op").exceptionOrNull()?.message.orEmpty()
                .contains("已暂存手机，尚待同步（尚未过账）"))
        }
        assertTrue(effects.isEmpty())
    }

    @Test fun successfulEnvelopeWithoutDocumentNumberStillAwaitsReceipt() = runBlocking {
        dropResponse = false
        omitNumber = true
        for (op in listOf("inbound", "outbound", "stocktake")) {
            val result = send(op, "empty-$op")
            assertTrue(result.exceptionOrNull()?.message.orEmpty().contains("服务器结果待核对"))
        }
        assertEquals(3, effects.size)
    }

    @Test fun lostReceiptAndUnavailableQueueRetainUncertainOutcome() = runBlocking {
        val lazyQueue = WmsRepository::class.java.getDeclaredField("offlineQueue\$delegate").apply { isAccessible = true }
        lazyQueue.set(repo, lazyOf(null))
        for (op in listOf("inbound", "outbound", "stocktake")) {
            val key = "unavailable-$op"
            connected = true
            val reason = send(op, key).exceptionOrNull()?.message.orEmpty()
            assertTrue(reason, reason.contains("暂存") && reason.contains("服务器结果待核对"))
            connected = false
            val retry = send(op, key).exceptionOrNull()?.message.orEmpty()
            assertTrue("Prior dispatched $op: $retry", retry.contains("服务器结果待核对"))
        }
        assertEquals(3, effects.size)
    }

    @Test fun failureBeforeConnectionAndUnavailableQueueReportsBothFacts() = runBlocking {
        connected = false
        val lazyQueue = WmsRepository::class.java.getDeclaredField("offlineQueue\$delegate").apply { isAccessible = true }
        lazyQueue.set(repo, lazyOf(null))
        for (op in listOf("inbound", "outbound", "stocktake")) {
            val reason = send(op, "unsent-$op").exceptionOrNull()?.message.orEmpty()
            assertTrue(reason, reason.contains("未过账") && reason.contains("未保存"))
        }
        assertTrue(effects.isEmpty())
    }

    @Test fun uncertainOutboundRetryGetsOriginalReceiptEvenWhenStockHasAlreadyBeenDeducted() = runBlocking {
        val lazyQueue = WmsRepository::class.java.getDeclaredField("offlineQueue\$delegate").apply { isAccessible = true }
        lazyQueue.set(repo, lazyOf(null))
        assertTrue(send("outbound", "depleted").isFailure)
        assertEquals(1, effects.size)
        rejectPreflight = true
        dropResponse = false
        assertEquals("SYN-OUTBOUND", send("outbound", "depleted").getOrThrow().order_no)
        assertEquals(1, effects.size)
        assertEquals(1, sentBodies.getValue("depleted").distinct().size)
    }

    @Test fun mixedReplayLeavesScopedDocumentNumbersInActualQueueUiState() = runBlocking {
        for (op in listOf("inbound", "outbound", "stocktake")) send(op, "mixed-$op")
        assertEquals(3, effects.size)
        dropResponse = false
        allowReplay = true
        val manager = checkNotNull(repo.offlineQueue)
        manager.doSync()
        val snapshot = manager.displayState.value
        assertEquals(0, snapshot.pendingCount)
        val displayed = Gson().toJson(snapshot)
        effects.values.forEach { number -> assertTrue("missing $number in $displayed", displayed.contains(number)) }
        assertEquals(3, effects.size)
        val owner = RetrofitClient.sessionSnapshot()
        val disk = java.io.File(application.applicationInfo.dataDir, "shared_prefs").listFiles().orEmpty()
            .filter { it.name.startsWith("wms_sync_") }.joinToString { it.readText() }
        // Restore the persisted XML into unopened preference files. Their Android
        // SharedPreferences instances have no in-memory rows from this queue.
        val prefsDir = java.io.File(application.applicationInfo.dataDir, "shared_prefs")
        prefsDir.listFiles().orEmpty().filter { it.name.startsWith("wms_sync_") }.forEach {
            it.copyTo(java.io.File(prefsDir, "reopened_${it.name}"), overwrite = true)
        }
        val freshContext = object : android.content.ContextWrapper(application) {
            override fun getSharedPreferences(name: String, mode: Int) =
                application.getSharedPreferences("reopened_$name", mode)
        }
        val reopened = SyncReceiptStore(freshContext)
        assertEquals(snapshot.receipts, reopened.list(owner.ownerServer, owner.userId))
        snapshot.receipts.forEach { row ->
            assertTrue(disk.contains(row.number))
            assertEquals("B", row.warehouse)
            assertEquals(2, sentBodies.getValue(row.requestId).size)
            assertEquals(1, sentBodies.getValue(row.requestId).distinct().size)
            assertTrue(sentBodies.getValue(row.requestId).first().contains("\"warehouse_code\":\"B\""))
            if (row.type == "outbound") assertTrue(sentBodies.getValue(row.requestId).last().contains("夜班领用"))
            assertEquals(row.number, repo.loadSyncReceiptDetail(owner, row).getOrThrow().number)
        }
        assertTrue(detailRequests.filter { "/in_order/" in it.encodedPath || "/out_order/" in it.encodedPath }
            .all { it.queryParameter("warehouse_code") == "B" })
        assertEquals("42", detailRequests.single { it.encodedPath.endsWith("stocktake/detail") }.queryParameter("id"))
        for ((url, account, scope) in listOf(Triple(server, 8, "other"), Triple(server, 7, "recreated"),
                Triple("https://synthetic-b.invalid/", 7, "original-account"))) {
            RetrofitClient.setSession(url, "synthetic-other", account, scope)
            val other = RetrofitClient.sessionSnapshot()
            assertTrue(reopened.list(other.ownerServer, other.userId).isEmpty())
        }
        assertFalse(Gson().toJson(snapshot.forSession(RetrofitClient.sessionSnapshot())).contains("SYN-"))
        RetrofitClient.setSession(server, "renewed", 7, "original-account")
        manager.doSync()
        assertEquals(snapshot.receipts, manager.displayState.value.receipts)
    }
}
