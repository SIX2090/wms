package com.factory.wms

import android.app.Activity
import android.app.Application
import android.content.Context
import android.content.ContextWrapper
import android.content.Intent
import android.content.pm.ApplicationInfo
import android.content.pm.PackageInstaller
import androidx.test.core.app.ApplicationProvider
import com.factory.wms.update.*
import com.google.gson.Gson
import kotlinx.coroutines.*
import kotlinx.coroutines.test.*
import okhttp3.Protocol
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.io.File
import java.net.SocketTimeoutException
import java.security.MessageDigest

@OptIn(ExperimentalCoroutinesApi::class)
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class)
class AppUpdateManagerTest {
    private val context = ApplicationProvider.getApplicationContext<Context>()
    private val prefs get() = context.getSharedPreferences("app_update", Context.MODE_PRIVATE)
    private val bytes = "test payload".toByteArray()
    private val release = UpdateRelease("com.factory.wms.mobile", 41, "test41", 26,
        "https://github.com/SIX2090/wms/releases/download/android-apk-900/wms-mobile-scan.apk",
        bytes.size.toLong(), MessageDigest.getInstance("SHA-256").digest(bytes)
            .joinToString("") { "%02x".format(it) }, "c".repeat(64), "a".repeat(40), "test")
    private val activity get() = Robolectric.buildActivity(Activity::class.java).setup().get()

    @Before fun reset() {
        prefs.edit().clear().commit()
        // Only this test Application's private update directory, no business storage.
        File(context.filesDir, "app_updates").listFiles()?.forEach { it.delete() }
    }

    private class Installer : UpdateInstaller {
        var permission = false
        var created = 0
        var committed = 0
        var live = false
        var failCommit = false
        var failQuery = false
        override fun permitted() = permission
        override fun create(release: UpdateRelease): Int { created++; live = true; return 7 }
        override fun commit(sessionId: Int, apk: File, nonce: String) {
            committed++
            check(!failCommit) { "synthetic space failure" }
        }
        override fun exists(sessionId: Int): Boolean {
            check(!failQuery) { "synthetic installer unavailable" }
            return live && sessionId == 7
        }
        override fun abandon(sessionId: Int) { live = false }
    }

    private inner class Harness(private val test: TestScope) {
        val installedApk = File(context.filesDir, "installed-test.apk").apply { writeBytes(bytes) }
        private val installedContext = object : ContextWrapper(context) {
            override fun getApplicationInfo() = ApplicationInfo(context.applicationInfo).apply {
                sourceDir = installedApk.absolutePath
            }
        }
        val installer = Installer()
        val gate = UpdateBusinessGate()
        val dispatcher = StandardTestDispatcher(test.testScheduler)
        var checks = 0
        var downloads = 0
        var verified = 0
        var badSignature = false
        var failChecks = false
        var timeoutChecks = false
        var closeConnections = false
        var currentRelease = release
        val client = UpdateDownloadClient(UpdateDownloadClient.client().newBuilder().addInterceptor { chain ->
            val request = chain.request()
            if (closeConnections) throw java.io.IOException("connection closed")
            if (request.url.host == "gd2026.top" && timeoutChecks) throw SocketTimeoutException("Read timed out")
            if (request.url.encodedPath == "/mobile/updates/channel.json" ||
                request.url.toString() == "https://github.com/SIX2090/wms/releases/download/android-mobile-stable-channel/update.json") return@addInterceptor Response.Builder()
                .request(request).protocol(Protocol.HTTP_1_1).code(404).message("synthetic missing channel")
                .body(byteArrayOf().toResponseBody()).build()
            val content = when {
                request.url.encodedPath.contains("matching-refs") -> {
                    checks++
                    if (timeoutChecks) throw SocketTimeoutException("Read timed out")
                    Gson().toJson(listOf(mapOf("ref" to "refs/tags/${currentRelease.tag}"))).toByteArray()
                }
                request.url.host == "api.github.com" -> Gson().toJson(mapOf("draft" to false,
                    "prerelease" to false, "target_commitish" to currentRelease.commitSha,
                    "body" to Gson().toJson(currentRelease))).toByteArray()
                else -> { downloads++; bytes }
            }
            Response.Builder().request(request).protocol(Protocol.HTTP_1_1).code(if (failChecks) 503 else 200)
                .message("synthetic").body(content.toResponseBody()).build()
        }.build())
        fun manager(version: Long = 40, ownGate: UpdateBusinessGate = gate) = AppUpdateManager(
            installedContext, client, installer, { file, _ ->
                verified++; assertArrayEquals(bytes, file.readBytes())
                require(!badSignature) { "synthetic invalid signature" }
            }, ownGate, test.backgroundScope, { 1_000_000L + test.testScheduler.currentTime }, version, dispatcher)
    }

    @Test fun equalCodeAndMatchingInstalledApkReportsVerifiedCurrentVersion() = runTest {
        val h = Harness(this)
        val manager = h.manager(version = release.versionCode)
        manager.check(); runCurrent()
        assertTrue(manager.state.value.message.contains("已安装包与稳定版一致"))
        assertEquals(0, h.downloads)
        assertEquals(0, h.installer.created)
    }

    @Test fun equalCodeButDifferentInstalledApkExplainsThatHigherVersionIsRequired() = runTest {
        val h = Harness(this)
        h.installedApk.writeText("different installed APK")
        val manager = h.manager(version = release.versionCode)
        manager.check(); runCurrent()
        assertTrue(manager.state.value.message.contains("已安装包与稳定版不一致"))
        assertTrue(manager.state.value.message.contains("更高版本"))
        assertFalse(manager.state.value.ready)
        assertEquals(0, h.downloads)
        assertEquals(0, h.installer.created)
    }

    @Test fun higherCodeWithDifferentApkDownloadsAndVerifiesNewVersion() = runTest {
        val h = Harness(this)
        h.installedApk.writeText("previous installed APK")
        val manager = h.manager(version = release.versionCode - 1)
        manager.check(); runCurrent()
        assertTrue(manager.state.value.ready)
        assertEquals(1, h.downloads)
        assertEquals(1, h.verified)
    }

    @Test fun noBackgroundUpdateWhenReturningFromScanningOrRestoringCachedPackage() = runTest {
        val h = Harness(this); h.installer.permission = true
        val manager = h.manager(); manager.recover()
        manager.foreground(activity); runCurrent()
        assertEquals(0, h.checks); assertEquals(0, h.downloads); assertEquals(0, h.installer.created)
        manager.check(); runCurrent()
        assertTrue(manager.state.value.ready); assertEquals(1, h.downloads)
        assertEquals(0, h.installer.created)
        val restored = h.manager(); restored.recover()
        advanceTimeBy(7 * 60 * 60 * 1000L)
        restored.foreground(activity); runCurrent()
        assertEquals(1, h.checks); assertEquals(0, h.installer.created)
        assertTrue(h.gate.enterBusiness()); h.gate.leaveBusiness()
    }

    @Test fun scanConfirmationBlocksEvenManualInstallationAndNeverQueuesIt() = runTest {
        val h = Harness(this); h.installer.permission = true
        val manager = h.manager(); manager.recover()
        h.gate.beginInteractiveGuard()
        manager.foreground(activity); manager.check(); runCurrent()
        manager.install(); runCurrent()
        assertEquals(0, h.installer.created)
        h.gate.endInteractiveGuard(); advanceTimeBy(5000); runCurrent()
        assertEquals(0, h.installer.created)
        manager.install(); runCurrent()
        assertEquals(1, h.installer.committed)
    }

    @Test fun foregroundNeverChecksAndManualChecksReuseVerifiedDownload() = runTest {
        val h = Harness(this); val manager = h.manager(); manager.recover()
        manager.foreground(activity); runCurrent()
        assertEquals(0, h.checks)
        manager.check(); runCurrent()
        assertTrue(manager.state.value.ready); assertEquals(1, h.downloads)
        repeat(5) { manager.foreground(null); manager.foreground(activity) }
        runCurrent()
        assertEquals(1, h.checks); assertEquals(1, h.downloads)
        manager.check(); manager.check(); runCurrent()
        assertEquals(2, h.checks); assertEquals(1, h.downloads)
        assertEquals(0, h.installer.created)
        manager.install(); runCurrent()
        assertTrue(manager.state.value.message.contains("允许"))
    }

    @Test fun noUpdateCheckRequiresTapEvenAfterSixHours() = runTest {
        val h = Harness(this); h.currentRelease = release.copy(versionCode = 40)
        val manager = h.manager(); manager.recover()
        manager.foreground(activity); runCurrent()
        repeat(3) { manager.foreground(activity) }; runCurrent()
        assertEquals(0, h.checks)
        manager.check(); runCurrent()
        assertEquals(1, h.checks); assertEquals(0, h.downloads)
        manager.check(); runCurrent(); assertEquals(2, h.checks)
        assertTrue(manager.state.value.message.contains("没有更高"))
        advanceTimeBy(6 * 60 * 60 * 1000L + 1)
        manager.foreground(activity); runCurrent(); assertEquals(2, h.checks)
        manager.check(); runCurrent(); assertEquals(3, h.checks)
    }

    @Test fun failedManualCheckIsNotRetriedOnResume() = runTest {
        val h = Harness(this); h.failChecks = true
        val manager = h.manager(); manager.recover(); manager.foreground(activity); runCurrent()
        manager.check(); runCurrent()
        assertTrue(manager.state.value.message.startsWith("更新未完成"))
        repeat(3) { manager.foreground(activity) }; runCurrent()
        assertEquals(1, h.checks)
        h.failChecks = false
        manager.check(); runCurrent()
        assertEquals(2, h.checks); assertTrue(manager.state.value.ready)
    }

    @Test fun readTimeoutIsExplainedInChineseAndManualRetryCanRecover() = runTest {
        val h = Harness(this); h.timeoutChecks = true
        val manager = h.manager(); manager.recover(); manager.foreground(activity); runCurrent()
        manager.check(); runCurrent()
        assertTrue(manager.state.value.message.contains("连接更新服务超时"))
        assertFalse(manager.state.value.message.contains("Read timed out"))
        assertFalse(manager.state.value.busy); assertFalse(manager.state.value.ready)
        assertEquals(0, h.installer.created)
        h.timeoutChecks = false
        manager.check(); runCurrent()
        assertTrue(manager.state.value.ready)
    }

    @Test fun closedPublicationConnectionsGiveOperatorAChineseRecoveryAction() = runTest {
        val h = Harness(this); h.closeConnections = true
        val manager = h.manager()
        manager.check(); runCurrent()
        assertEquals("更新未完成：未能连接更新服务，请重试或使用手动下载", manager.state.value.message)
        assertFalse(manager.state.value.ready)
        assertEquals(0, h.installer.created)
    }

    @Test fun permissionReturnRequiresNewTapThenInstallsOnceAndBlocksNewBusiness() = runTest {
        val h = Harness(this); val manager = h.manager(); manager.recover()
        manager.foreground(activity); manager.check(); runCurrent()
        manager.install(); runCurrent()
        assertEquals(0, h.installer.created) // Still denied, no assumption after opening Settings.
        h.installer.permission = true
        manager.foreground(null); manager.foreground(activity); runCurrent()
        assertEquals(0, h.installer.created)
        manager.install(); manager.install(); runCurrent()
        assertEquals(1, h.installer.created); assertEquals(1, h.installer.committed)
        assertFalse(h.gate.enterBusiness())
        assertTrue(manager.state.value.installing)
    }

    @Test fun inFlightBusinessRejectsInstallWithoutQueuingOrClearingPendingData() = runTest {
        val h = Harness(this); h.installer.permission = true
        assertTrue(h.gate.enterBusiness())
        val businessFile = File(context.filesDir, "synthetic-unsynced-draft")
        businessFile.writeText("original request ID and payload")
        val manager = h.manager(); manager.recover(); manager.foreground(activity); runCurrent()
        manager.check(); runCurrent()
        manager.install(); runCurrent()
        assertEquals(0, h.installer.created)
        assertTrue(manager.state.value.message.contains("等待"))
        h.gate.leaveBusiness(); advanceTimeBy(5000); runCurrent()
        assertEquals(0, h.installer.committed)
        manager.install(); runCurrent()
        assertEquals(1, h.installer.committed)
        assertEquals("original request ID and payload", businessFile.readText())
    }

    private fun callback(status: Int, correct: Boolean = true) = Intent().apply {
        val nonce = prefs.getString("nonce", "")!!
        action = "${context.packageName}.UPDATE_RESULT.$nonce"
        putExtra("wms_nonce", if (correct) nonce else "forged")
        putExtra(PackageInstaller.EXTRA_SESSION_ID, 7)
        putExtra(PackageInstaller.EXTRA_STATUS, status)
    }

    @Test fun forgedCallbackCannotReleaseInstallAndCancelRestoresBusiness() = runTest {
        val h = Harness(this); h.installer.permission = true
        val manager = h.manager(); manager.recover(); manager.foreground(activity); runCurrent()
        manager.check(); runCurrent()
        manager.install(); runCurrent()
        manager.receive(callback(PackageInstaller.STATUS_SUCCESS, correct = false))
        assertTrue(manager.state.value.installing); assertFalse(h.gate.enterBusiness())
        manager.receive(callback(PackageInstaller.STATUS_FAILURE_ABORTED))
        assertFalse(manager.state.value.installing)
        assertTrue(h.gate.enterBusiness()); h.gate.leaveBusiness()
        assertTrue(manager.state.value.ready)
        manager.foreground(activity); runCurrent()
        assertEquals(1, h.installer.created) // Cancellation does not create a confirmation loop.
    }

    @Test fun pendingUserActionIsRetainedInBackgroundAndShownOnReturn() = runTest {
        val h = Harness(this); h.installer.permission = true
        val manager = h.manager(); manager.recover(); manager.foreground(activity); runCurrent()
        manager.check(); runCurrent()
        manager.install(); runCurrent()
        manager.foreground(null)
        manager.receive(callback(PackageInstaller.STATUS_PENDING_USER_ACTION).putExtra(Intent.EXTRA_INTENT,
            Intent("synthetic.install.confirmation")))
        assertTrue(manager.state.value.message.contains("确认"))
        val host = activity
        manager.foreground(host)
        val launched = org.robolectric.Shadows.shadowOf(host).nextStartedActivity
        assertEquals("synthetic.install.confirmation", launched.action)
        assertEquals(1, h.installer.created)
    }

    @Test fun installTimeoutAbandonsSessionAndReleasesBusiness() = runTest {
        val h = Harness(this); h.installer.permission = true
        val manager = h.manager(); manager.recover(); manager.foreground(activity); runCurrent()
        manager.check(); runCurrent()
        manager.install(); runCurrent()
        advanceTimeBy(120_001); runCurrent()
        assertFalse(h.installer.live); assertFalse(manager.state.value.installing)
        assertTrue(manager.state.value.message.contains("超时"))
        assertTrue(h.gate.enterBusiness()); h.gate.leaveBusiness()
    }

    @Test fun failedVerificationOrCommitNeverLeavesBusinessFrozen() = runTest {
        val h = Harness(this); h.installer.permission = true; h.badSignature = true
        val manager = h.manager(); manager.recover(); manager.foreground(activity); runCurrent()
        manager.check(); runCurrent()
        assertEquals(0, h.installer.created); assertFalse(manager.state.value.ready)
        assertTrue(h.gate.enterBusiness()); h.gate.leaveBusiness()
        h.badSignature = false; h.installer.failCommit = true
        manager.check(); runCurrent()
        manager.install(); runCurrent()
        assertEquals(1, h.installer.created); assertFalse(manager.state.value.installing)
        assertTrue(h.gate.enterBusiness()); h.gate.leaveBusiness()
    }

    @Test fun processRecreationRestoresSessionAndSuccessfulVersionRetainsDrafts() = runTest {
        val h = Harness(this); h.installer.permission = true
        val manager = h.manager(); manager.recover(); manager.foreground(activity); runCurrent()
        manager.check(); runCurrent()
        manager.install(); runCurrent()
        val otherFile = File(context.filesDir, "synthetic-preserved-queue")
        otherFile.writeText("same owner and request ID")
        val newGate = UpdateBusinessGate()
        val recreated = h.manager(ownGate = newGate); recreated.recover()
        assertFalse(newGate.enterBusiness()); assertEquals(1, h.installer.created)
        h.installer.live = false
        recreated.receive(callback(PackageInstaller.STATUS_SUCCESS))
        assertTrue(newGate.enterBusiness()); newGate.leaveBusiness()
        val upgraded = h.manager(version = 41, ownGate = UpdateBusinessGate()); upgraded.recover()
        assertTrue(upgraded.state.value.message.contains("更新完成"))
        assertEquals("same owner and request ID", otherFile.readText())
        assertFalse(File(context.filesDir, "app_updates/update.apk").exists())
    }

    @Test fun unavailableInstallerDuringRecoveryCannotRaceBusinessOrCrashMonitor() = runTest {
        val h = Harness(this); h.installer.permission = true
        val manager = h.manager(); manager.recover(); manager.foreground(activity); runCurrent()
        manager.check(); runCurrent()
        manager.install(); runCurrent()
        h.installer.failQuery = true
        val gate = UpdateBusinessGate()
        val restored = h.manager(ownGate = gate); restored.recover()
        assertFalse(gate.enterBusiness()); assertTrue(restored.state.value.installing)
        advanceTimeBy(120_001); runCurrent()
        assertFalse(gate.enterBusiness()) // Unknown is not proof that a late install is impossible.
        h.installer.failQuery = false
        advanceTimeBy(1001); runCurrent()
        assertFalse(restored.state.value.installing)
        assertTrue(gate.enterBusiness()); gate.leaveBusiness()
    }
}
