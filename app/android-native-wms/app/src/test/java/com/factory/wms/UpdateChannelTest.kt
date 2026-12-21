package com.factory.wms

import android.app.Application
import android.content.Context
import androidx.test.core.app.ApplicationProvider
import com.factory.wms.update.*
import com.google.gson.Gson
import okhttp3.Protocol
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.io.File
import java.io.IOException
import java.net.SocketTimeoutException
import java.net.InetAddress
import java.security.MessageDigest
import java.util.concurrent.TimeUnit

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [31], application = Application::class)
class UpdateChannelTest {
    private val context = ApplicationProvider.getApplicationContext<Context>()
    private val bytes = "synthetic fixed-signed APK transport".toByteArray()
    private val release = UpdateRelease("com.factory.wms.mobile", 51, "test51", 26,
        "https://github.com/SIX2090/wms/releases/download/android-apk-900-attempt-1/wms-mobile-scan.apk",
        bytes.size.toLong(), MessageDigest.getInstance("SHA-256").digest(bytes)
            .joinToString("") { "%02x".format(it) }, "b".repeat(64), "a".repeat(40), "synthetic")

    private fun reply(request: okhttp3.Request, body: String, code: Int = 200) =
        Response.Builder().request(request).protocol(Protocol.HTTP_1_1).code(code).message("synthetic")
            .body(body.toResponseBody()).build()

    private fun client(terminal: (okhttp3.Request) -> Response) = UpdateDownloadClient(
        UpdateDownloadClient.client().newBuilder().addInterceptor { terminal(it.request()) }.build())

    private fun githubFallbackClient(terminal: (okhttp3.Request) -> Response) = client { req ->
        if (req.url.host == "gd2026.top") reply(req, "", 503) else terminal(req)
    }

    @Test fun unavailableWarehouseUsesExactGithubRecordAndApk() {
        val seen = mutableListOf<String>()
        val base = "https://gd2026.top/mobile/updates/"
        val record = "https://github.com/SIX2090/wms/releases/download/${release.tag}/update.json"
        val c = client { req ->
            seen += req.url.toString()
            assertNull(req.header("Authorization")); assertNull(req.header("Cookie"))
            when (req.url.toString()) {
                base + "channel.json", base + release.sha256 + ".apk" -> reply(req, "", 503)
                UPDATE_CHANNEL -> reply(req, Gson().toJson(mapOf("tag" to release.tag)))
                record -> reply(req, release.toJson())
                release.url -> reply(req, bytes.decodeToString())
                else -> error("unexpected update URL")
            }
        }
        val destination = File(context.cacheDir, "github-fallback.apk")
        try {
            val found = requireNotNull(c.latest())
            assertEquals(release, found)
            c.download(found, destination) {}
            assertArrayEquals(bytes, destination.readBytes())
            assertEquals(listOf(base + "channel.json", UPDATE_CHANNEL, record,
                base + release.sha256 + ".apk", release.url), seen)
        } finally { destination.delete() }
    }

    @Test fun publicStaticChannelWorksWhenRestApiQuotaIsExhaustedWithoutCallingApi() {
        val requested = mutableListOf<String>()
        val c = githubFallbackClient { req ->
            requested += req.url.toString()
            assertNull(req.header("Authorization")); assertNull(req.header("Cookie"))
            assertNotEquals("api.github.com", req.url.host)
            if (req.url.toString() == "https://github.com/SIX2090/wms/releases/download/android-mobile-stable-channel/update.json") reply(req, Gson().toJson(mapOf("tag" to release.tag)))
            else {
                assertEquals("/SIX2090/wms/releases/download/${release.tag}/update.json", req.url.encodedPath)
                reply(req, release.toJson())
            }
        }
        assertEquals(release, c.latest())
        assertEquals(2, requested.size)
    }

    @Test fun candidateOrExternalDiscoveryCannotBecomeStableAndDoesNotFallBack() {
        for (tag in listOf("android-apk-900-attempt-1", "https://evil.invalid/manifest", "../other", "")) {
            var calls = 0
            val c = client { req -> calls++; reply(req, Gson().toJson(mapOf("tag" to tag))) }
            assertThrows(IllegalArgumentException::class.java) { c.latest() }
            assertEquals(1, calls)
        }
    }

    @Test fun staticRecordTagVersionAndCommitMustMatchBeforeDownload() {
        for (bad in listOf(release.copy(versionCode = 52), release.copy(commitSha = "c".repeat(40)))) {
            var apiCalls = 0
            val c = githubFallbackClient { req ->
                if (req.url.host == "api.github.com") apiCalls++
                reply(req, if (req.url.toString() == "https://github.com/SIX2090/wms/releases/download/android-mobile-stable-channel/update.json")
                    Gson().toJson(mapOf("tag" to release.tag)) else bad.toJson())
            }
            assertThrows(IllegalArgumentException::class.java) { c.latest() }
            assertEquals(0, apiCalls)
        }
    }

    @Test fun missingPublicChannelRetainsOriginalImmutableApiProtocol() {
        var channelCalls = 0; var apiCalls = 0
        val c = githubFallbackClient { req ->
            if (req.url.toString() == "https://github.com/SIX2090/wms/releases/download/android-mobile-stable-channel/update.json") { channelCalls++; reply(req, "", 404) }
            else { apiCalls++; reply(req, "[]") }
        }
        assertNull(c.latest())
        assertEquals(1, channelCalls); assertEquals(1, apiCalls)
    }

    @Test fun metadataTimeoutRetriesOnceAndThenUsesStaticRecord() {
        var attempts = 0
        val c = githubFallbackClient { req ->
            if (req.url.toString() == "https://github.com/SIX2090/wms/releases/download/android-mobile-stable-channel/update.json") {
                attempts++
                if (attempts == 1) throw SocketTimeoutException("Read timed out")
                reply(req, Gson().toJson(mapOf("tag" to release.tag)))
            } else reply(req, release.toJson())
        }
        assertEquals(release, c.latest())
        assertEquals(2, attempts)
    }

    @Test fun rateLimitAndPlainForbiddenAreDistinguishedAndNotRetried() {
        for (limited in listOf(false, true)) {
            var apiCalls = 0
            var mirrorCalls = 0
            val c = client { req ->
                if (req.url.toString() == "https://github.com/SIX2090/wms/releases/download/android-mobile-stable-channel/update.json") reply(req, "", 404)
                else {
                    if (req.url.host == "api.github.com") apiCalls++ else {
                        assertEquals("https://gd2026.top/mobile/updates/channel.json", req.url.toString())
                        mirrorCalls++
                    }
                    reply(req, "", 403).newBuilder().apply {
                        if (limited) header("X-RateLimit-Remaining", "0")
                    }.build()
                }
            }
            val error = assertThrows(IOException::class.java) { c.latest() }
            assertTrue(error.message!!.contains(if (limited) "限流" else "拒绝访问"))
            assertEquals(1, apiCalls)
            assertEquals(1, mirrorCalls)
        }
    }

    @Test fun realStalledDownloadRetriesAndPublishesOnlyCompleteHashVerifiedFile() {
        val server = MockWebServer()
        server.start(InetAddress.getByName("127.0.0.1"), 0)
        val output = File(context.cacheDir, "channel-retry.apk")
        output.delete()
        try {
            server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.NO_RESPONSE))
            server.enqueue(MockResponse().setBody(okio.Buffer().write(bytes)))
            val http = UpdateDownloadClient.client().newBuilder()
                .readTimeout(100, TimeUnit.MILLISECONDS).retryOnConnectionFailure(false).build()
            val c = UpdateDownloadClient(okhttp3.Call.Factory { req ->
                assertNull(req.header("Authorization")); assertNull(req.header("Cookie"))
                http.newCall(req.newBuilder().url(server.url("/synthetic.apk")
                    .newBuilder().host("127.0.0.1").build()).build())
            })
            c.download(release, output) {}
            assertEquals(2, server.requestCount)
            assertArrayEquals(bytes, output.readBytes())
            assertFalse(File(output.parentFile, output.name + ".part").exists())
        } finally { server.shutdown(); output.delete() }
    }

    @Test fun exhaustedTimeoutsPreserveExistingApkAndRemovePartialFile() {
        val attempts = mutableListOf<String>()
        val output = File(context.cacheDir, "channel-failed-retry.apk")
        output.writeText("existing verified update")
        val c = client { request -> attempts += request.url.toString(); throw SocketTimeoutException("Read timed out") }
        try {
            assertThrows(SocketTimeoutException::class.java) { c.download(release, output) {} }
            val mirror = "https://gd2026.top/mobile/updates/${release.sha256}.apk"
            assertEquals(listOf(mirror, mirror, release.url, release.url), attempts)
            assertEquals("existing verified update", output.readText())
            assertFalse(File(output.parentFile, output.name + ".part").exists())
        } finally { output.delete() }
    }

    @Test fun warehouseProvidesExactRecordAndContentWithoutContactingGithub() {
        val requests = mutableListOf<String>()
        val mirror = "https://gd2026.top/mobile/updates/"
        val c = client { req ->
            requests += req.url.toString()
            assertNull(req.header("Authorization")); assertNull(req.header("Cookie"))
            when (req.url.toString()) {
                mirror + "channel.json" -> reply(req, Gson().toJson(mapOf("tag" to release.tag)))
                mirror + release.tag + "/update.json" -> reply(req, release.toJson())
                mirror + release.sha256 + ".apk" -> reply(req, bytes.decodeToString())
                else -> throw IOException("connection closed")
            }
        }
        val discovered = c.latest()
        assertEquals(release, discovered)
        val destination = File(context.cacheDir, "warehouse-update.apk")
        try {
            c.download(requireNotNull(discovered), destination) {}
            assertArrayEquals(bytes, destination.readBytes())
            assertEquals(listOf(
                mirror + "channel.json", mirror + release.tag + "/update.json",
                mirror + release.sha256 + ".apk"
            ), requests)
        } finally { destination.delete() }
    }

    @Test fun transientWarehouseConnectionCanRecoverDuringDiscoveryAndDownload() {
        var pointers = 0
        var downloads = 0
        val c = client { req ->
            if (req.url.host != "gd2026.top") throw IOException("connection closed")
            when (req.url.encodedPath) {
                "/mobile/updates/channel.json" -> {
                    if (++pointers == 1) throw SocketTimeoutException("connect timed out")
                    reply(req, Gson().toJson(mapOf("tag" to release.tag)))
                }
                "/mobile/updates/${release.tag}/update.json" -> reply(req, release.toJson())
                "/mobile/updates/${release.sha256}.apk" -> {
                    if (++downloads == 1) throw SocketTimeoutException("connect timed out")
                    reply(req, bytes.decodeToString())
                }
                else -> error("Unexpected mirror path")
            }
        }
        val obtained = requireNotNull(c.latest())
        val destination = File(context.cacheDir, "retried-warehouse-update.apk")
        try {
            c.download(obtained, destination) {}
            assertEquals(release, obtained)
            assertEquals(2, pointers); assertEquals(2, downloads)
            assertArrayEquals(bytes, destination.readBytes())
        } finally { destination.delete() }
    }

    @Test fun mirrorKeepsReleaseIdentityAndStopsBeforeAnyRedirect() {
        for (redirect in listOf(false, true)) {
            val seen = mutableListOf<String>()
            val c = client { req ->
                seen += req.url.host
                when {
                    req.url.host != "gd2026.top" -> throw IOException("connection closed")
                    redirect -> reply(req, "", 302).newBuilder()
                        .header("Location", "https://github.com/unexpected").build()
                    req.url.encodedPath.endsWith("/channel.json") ->
                        reply(req, Gson().toJson(mapOf("tag" to release.tag)))
                    else -> reply(req, release.copy(commitSha = "c".repeat(40)).toJson())
                }
            }
            assertThrows(IllegalArgumentException::class.java) { c.latest() }
            assertEquals(if (redirect) listOf("gd2026.top")
                else listOf("gd2026.top", "gd2026.top"), seen)
        }
    }

    @Test fun damagedMirrorBytesCannotReplacePreviousPackage() {
        val c = client { req ->
            if (req.url.host == "github.com") throw IOException("connection closed")
            assertEquals("https://gd2026.top/mobile/updates/${release.sha256}.apk", req.url.toString())
            reply(req, "x".repeat(bytes.size))
        }
        val destination = File(context.cacheDir, "unchanged.apk")
        destination.writeText("previous")
        try {
            assertThrows(IllegalArgumentException::class.java) { c.download(release, destination) {} }
            assertEquals("previous", destination.readText())
            assertFalse(File(destination.parentFile, destination.name + ".part").exists())
        } finally { destination.delete() }
    }
}
