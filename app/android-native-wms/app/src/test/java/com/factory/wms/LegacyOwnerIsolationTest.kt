package com.factory.wms

import android.app.Application
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.room.Room
import androidx.test.core.app.ApplicationProvider
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.local.AppDatabase
import com.factory.wms.data.local.PendingOperationEntity
import com.factory.wms.data.model.PendingNativeWrite
import com.factory.wms.data.model.DraftScanLine
import com.factory.wms.data.model.ScanEditDraft
import com.factory.wms.data.model.ScanLine
import com.factory.wms.data.model.queueDisplayState
import com.factory.wms.data.repository.OfflineQueueManager
import com.factory.wms.data.repository.WmsRepository
import com.google.gson.Gson
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.security.MessageDigest

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class)
class LegacyOwnerIsolationTest {
    private val app = ApplicationProvider.getApplicationContext<Application>()
    private val server = "https://warehouse.example.invalid"
    private lateinit var settings: OwnedWmsSettingsDataStore
    private lateinit var repository: WmsRepository

    @Before fun prepare() = runBlocking {
        DataStoreTestReset.resetWmsSettingsDataStore()
        settings = OwnedWmsSettingsDataStore(app)
        repository = WmsRepository(app)
        repository.saveLoginInfo("new-login", server, "same-name", "warehouse", 5)
    }

    @After fun finish() {
        RetrofitClient.setSession("", null)
        settings.close()
    }

    private fun digest(parts: List<Any>): String = MessageDigest.getInstance("SHA-256")
        .digest(Gson().toJson(parts).toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it) }

    @Test fun nameOnlyAndNumericOwnerDraftsStayAtTheirOriginalKeys() = runBlocking {
        for ((op, marker) in listOf("inbound" to null, "outbound" to "5")) {
            val legacy = repository.legacyUsernameEditDraftKey(op)
            settings.store.edit {
                it[stringPreferencesKey(legacy)] = "old draft"
                if (marker != null) it[stringPreferencesKey("${legacy}_owner")] = marker
            }
            val current = repository.editDraftKey(op)
            repository.migrateLegacyEditDraftIfOwned(current, op)
            assertFalse(repository.hasEditDraft(current))
            assertTrue(repository.hasEditDraft(legacy))
        }
    }

    @Test fun numericOwnerEditDraftIsNotCurrentEvenIfDatabaseReusesId() = runBlocking {
        val previous = "scan_edit_" + digest(listOf(server, "uid:5", "inbound"))
        settings.store.edit { it[stringPreferencesKey(previous)] = "existing numeric draft" }
        assertFalse(repository.hasEditDraft(repository.editDraftKey("inbound")))
        assertTrue(repository.hasEditDraft(previous))
    }

    @Test fun numericOwnerPendingWriteStaysQuarantinedWithItsRequestId() = runBlocking {
        val key = stringPreferencesKey("native_write_${digest(listOf(server, 5))}_purchase")
        val intent = PendingNativeWrite("purchase", "previous-request", "{}")
        settings.store.edit { it[key] = Gson().toJson(intent) }
        assertTrue(repository.pendingNativeWrites().isEmpty())
        assertEquals(intent, Gson().fromJson(settings.store.data.first()[key], PendingNativeWrite::class.java))
    }

    @Test fun numericOwnerRoomRowCannotBeDisplayedOrResetForReplay() = runBlocking {
        val direct = java.util.concurrent.Executor { task -> task.run() }
        val database = Room.inMemoryDatabaseBuilder(app, AppDatabase::class.java)
            .allowMainThreadQueries().setQueryExecutor(direct).setTransactionExecutor(direct).build()
        try {
            val dao = database.pendingOperationDao()
            val row = PendingOperationEntity("original-key", "inbound", "{}", "WHB",
                status = PendingOperationEntity.STATUS_FAILED, ownerServer = server, ownerUserId = 5, needsReview = false)
            dao.upsert(row)
            val current = RetrofitClient.sessionSnapshot()
            assertEquals(0, queueDisplayState(dao.listAll(), current).failedCount)
            dao.resetToPending(row.requestId, current.ownerServer!!, current.userId!!)
            assertEquals(row, dao.listAll().single())
            val pending = row.copy(requestId = "original-pending-key", status = PendingOperationEntity.STATUS_PENDING)
            dao.upsert(pending)
            val scope = CoroutineScope(SupervisorJob() + Dispatchers.Unconfined)
            try {
                var replayCalls = 0
                val manager = OfflineQueueManager(dao, {
                    replayCalls++
                    error("unexpected service call for an unproven owner")
                }, { true }, emptyFlow(), scope)
                manager.doSync()
                assertEquals(0, replayCalls)
                assertEquals(setOf(row, pending), dao.listAll().toSet())
            } finally { scope.cancel() }
        } finally { database.close() }
    }

    @Test fun verifiedOriginalAccountRecoversItsOwnThreeRecordsAfterTokenRenewal() = runBlocking {
        val originalInstance = "a".repeat(64)
        val recreatedInstance = "b".repeat(64)
        suspend fun login(token: String, instance: String) = repository.saveLoginInfo(
            token, server, "same-name", "warehouse", 5, accountInstance = instance)
        login("first-login", originalInstance)
        val edit = repository.editDraftKey("outbound")
        val draft = ScanEditDraft(listOf(DraftScanLine(ScanLine("MAT-1", 2.0))), null, null, null, "")
        repository.saveEditDraft(edit, draft)
        val owner = RetrofitClient.sessionSnapshot()
        val key = stringPreferencesKey("native_write_${digest(listOf(owner.ownerServer!!, 5))}_purchase")
        val intent = PendingNativeWrite("purchase", "same-request", "{}")
        settings.store.edit { it[key] = Gson().toJson(intent) }
        val direct = java.util.concurrent.Executor { task -> task.run() }
        val database = Room.inMemoryDatabaseBuilder(app, AppDatabase::class.java)
            .allowMainThreadQueries().setQueryExecutor(direct).setTransactionExecutor(direct).build()
        try {
            val dao = database.pendingOperationDao()
            dao.upsert(PendingOperationEntity("room-key", "outbound", "{}", "WHB",
                ownerServer = owner.ownerServer, ownerUserId = 5, needsReview = false))
            login("other-login", recreatedInstance)
            assertFalse(repository.hasEditDraft(repository.editDraftKey("outbound")))
            assertTrue(repository.pendingNativeWrites().isEmpty())
            assertEquals(0, queueDisplayState(dao.listAll(), RetrofitClient.sessionSnapshot()).pendingCount)
            login("renewed-token", originalInstance)
            assertEquals(edit, repository.editDraftKey("outbound"))
            assertTrue(repository.hasEditDraft(edit))
            assertEquals(intent, repository.pendingNativeWrites().single())
            assertEquals(1, queueDisplayState(dao.listAll(), RetrofitClient.sessionSnapshot()).pendingCount)
        } finally { database.close() }
    }
}
