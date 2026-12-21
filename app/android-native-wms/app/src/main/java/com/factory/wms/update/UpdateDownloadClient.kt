package com.factory.wms.update

import com.google.gson.JsonParser
import okhttp3.Call
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import java.io.File
import java.io.IOException
import java.net.SocketTimeoutException
import java.net.SocketException
import java.net.UnknownHostException
import java.util.concurrent.TimeUnit

internal const val MANUAL_UPDATE_URL = "https://gd2026.top/mobile/app"
private const val MIRROR = "https://gd2026.top/mobile/updates/"
private val stableTag = Regex("android-mobile-stable-v([1-9][0-9]*)-([0-9a-f]{40})")
private val mirrorPath = Regex("channel\\.json|${stableTag.pattern}/update\\.json|[0-9a-f]{64}\\.apk")

private class TransferFailure(val failure: IOException) : IOException(failure)

private inline fun <T> transfer(action: () -> T): T = try {
    action()
} catch (error: IOException) {
    throw TransferFailure(error)
}

/** Deliberately independent of RetrofitClient, its tokens, cookie jar and interceptors. */
internal class UpdateDownloadClient(private val calls: Call.Factory = client()) {
    private fun response(address: String, mirror: Boolean = false): Response {
        var url = if (mirror) {
            require(address.startsWith(MIRROR) && mirrorPath.matches(address.removePrefix(MIRROR))) { "仓库更新地址无效" }
            address.toHttpUrl()
        } else checkedUpdateUrl(address)
        repeat(6) {
            val response = calls.newCall(Request.Builder().url(url)
                .header("Accept", if (url.host == "api.github.com")
                    "application/vnd.github+json" else "application/octet-stream")
                .header("User-Agent", "WMS-Android-Updater").build()).execute()
            if (response.code in listOf(301, 302, 303, 307, 308)) {
                val next = response.header("Location")
                response.close()
                require(!mirror) { "仓库更新地址发生跳转，请联系管理员" }
                url = checkedUpdateUrl(requireNotNull(next?.let { url.resolve(it)?.toString() }) {
                    "更新下载跳转无效"
                })
            } else {
                if (!response.isSuccessful) {
                    val code = response.code
                    val limited = response.header("X-RateLimit-Remaining") == "0" || code == 429
                    response.close()
                    throw IOException(when {
                        limited -> "更新服务请求已限流（HTTP $code），请稍后重试或手动下载"
                        code == 403 -> "更新服务拒绝访问（HTTP 403），请切换网络或手动下载"
                        else -> "更新服务暂不可用（HTTP $code），可稍后重试"
                    })
                }
                return response
            }
        }
        throw IOException("更新下载跳转次数过多")
    }

    private fun json(address: String, mirror: Boolean = false): String = response(address, mirror).use { response ->
        val stream = requireNotNull(response.body).byteStream()
        val bytes = stream.readBytesLimited(1024 * 1024)
        bytes.toString(Charsets.UTF_8)
    }

    fun latest(): UpdateRelease? {
        try {
            return retryConnection { staticRelease(mirror = true) }
        } catch (_: IOException) {
            // Only transport failures permit fallback. Invalid release identity must stop the update.
        }
        return try {
            retryConnection { staticRelease(mirror = false) }
        } catch (_: IOException) {
            retryConnection { latestFromApi() }
        }
    }

    private fun staticRelease(mirror: Boolean): UpdateRelease {
        val pointer = json(if (mirror) MIRROR + "channel.json" else UPDATE_CHANNEL, mirror)
        val tag = JsonParser.parseString(pointer).asJsonObject["tag"].asString
        val match = requireNotNull(stableTag.matchEntire(tag)) { "更新清单未指向稳定版本" }
        val base = if (mirror) MIRROR else "https://github.com/$UPDATE_REPO/releases/download/"
        val metadata = UpdateRelease.parse(json("${base}${tag}/update.json", mirror))
        require(metadata.tag == tag && metadata.versionCode == match.groupValues[1].toLong() &&
            metadata.commitSha == match.groupValues[2]) { "稳定版本来源不匹配" }
        return metadata
    }

    private fun latestFromApi(): UpdateRelease? {
        // matching-refs is a prefix lookup, not the first page of all repository releases.
        val refs = JsonParser.parseString(json("$UPDATE_API/git/matching-refs/tags/$STABLE_PREFIX"))
            .asJsonArray
        val tags = refs.mapNotNull { entry ->
            val ref = entry.asJsonObject["ref"].asString.removePrefix("refs/tags/")
            stableTag.matchEntire(ref)
                ?.let { Triple(it.groupValues[1].toLong(), ref, it.groupValues[2]) }
        }.sortedByDescending { it.first }
        for ((code, tag, sha) in tags) {
            val release = JsonParser.parseString(json("$UPDATE_API/releases/tags/$tag")).asJsonObject
            if (release["draft"].asBoolean || release["prerelease"].asBoolean) continue
            val metadata = UpdateRelease.parse(release["body"].asString)
            require(metadata.tag == tag && metadata.versionCode == code && metadata.commitSha == sha &&
                release["target_commitish"].asString == sha) { "稳定版本来源不匹配" }
            return metadata
        }
        return null
    }

    fun download(release: UpdateRelease, destination: File, progress: (Int) -> Unit) {
        try {
            retryConnection { downloadOnce(release, destination, progress, mirror = true) }
        } catch (_: TransferFailure) {
            try {
                retryConnection { downloadOnce(release, destination, progress, mirror = false) }
            } catch (error: TransferFailure) {
                throw error.failure
            }
        }
    }

    private fun downloadOnce(release: UpdateRelease, destination: File, progress: (Int) -> Unit, mirror: Boolean) {
        require(release.size in 1..MAX_APK_BYTES)
        val temporary = File(destination.parentFile, destination.name + ".part")
        try {
            val address = if (mirror) "$MIRROR${release.sha256}.apk" else release.url
            transfer { response(address, mirror) }.use { response ->
                val body = requireNotNull(response.body)
                require(body.contentLength() == -1L || body.contentLength() == release.size) {
                    "更新包长度不匹配"
                }
                body.byteStream().use { source -> temporary.outputStream().use { output ->
                    val buffer = ByteArray(64 * 1024)
                    var total = 0L
                    var last = -1
                    while (true) {
                        val count = transfer { source.read(buffer) }
                        if (count < 0) break
                        total += count
                        require(total <= release.size) { "更新包超过预期大小" }
                        output.write(buffer, 0, count)
                        val percent = (total * 100 / release.size).toInt()
                        if (last != percent) { progress(percent); last = percent }
                    }
                    require(total == release.size) { "更新包未下载完整" }
                } }
            }
            require(temporary.sha256() == release.sha256) { "更新包校验失败，请重新下载" }
            try {
                java.nio.file.Files.move(temporary.toPath(), destination.toPath(),
                    java.nio.file.StandardCopyOption.REPLACE_EXISTING,
                    java.nio.file.StandardCopyOption.ATOMIC_MOVE)
            } catch (_: java.nio.file.AtomicMoveNotSupportedException) {
                java.nio.file.Files.move(temporary.toPath(), destination.toPath(),
                    java.nio.file.StandardCopyOption.REPLACE_EXISTING)
            }
        } finally { temporary.delete() }
    }

    private fun <T> retryConnection(action: () -> T): T {
        repeat(2) { attempt ->
            try { return action() } catch (error: IOException) {
                val cause = (error as? TransferFailure)?.failure ?: error
                val transient = cause is SocketTimeoutException || cause is SocketException ||
                    cause is UnknownHostException
                if (!transient || attempt == 1 || Thread.currentThread().isInterrupted) throw error
                Thread.sleep(300)
            }
        }
        error("更新连接重试已结束")
    }

    companion object {
        internal const val METADATA_CONNECT_TIMEOUT_SECONDS = 8
        internal const val METADATA_READ_TIMEOUT_SECONDS = 10

        fun client(): OkHttpClient = OkHttpClient.Builder()
            .followRedirects(false).followSslRedirects(false)
            .addInterceptor { chain ->
                val url = chain.request().url
                val isMetadata = url.host == "api.github.com" || url.encodedPath.endsWith(".json")
                if (isMetadata) {
                    chain.withConnectTimeout(METADATA_CONNECT_TIMEOUT_SECONDS, TimeUnit.SECONDS)
                        .withReadTimeout(METADATA_READ_TIMEOUT_SECONDS, TimeUnit.SECONDS)
                        .proceed(chain.request())
                } else {
                    chain.proceed(chain.request())
                }
            }
            .connectTimeout(15, TimeUnit.SECONDS).readTimeout(30, TimeUnit.SECONDS)
            .callTimeout(5, TimeUnit.MINUTES).build()
    }
}

private fun java.io.InputStream.readBytesLimited(limit: Int): ByteArray {
    val output = java.io.ByteArrayOutputStream()
    val buffer = ByteArray(8192)
    while (true) {
        val count = read(buffer)
        if (count < 0) break
        require(output.size() + count <= limit) { "更新清单过大" }
        output.write(buffer, 0, count)
    }
    return output.toByteArray()
}
