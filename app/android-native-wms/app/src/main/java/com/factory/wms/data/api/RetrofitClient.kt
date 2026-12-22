package com.factory.wms.data.api

import com.factory.wms.BuildConfig
import okhttp3.Interceptor
import okhttp3.OkHttpClient
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.Request
import okhttp3.logging.HttpLoggingInterceptor
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory
import java.util.concurrent.TimeUnit
import java.io.IOException

object RetrofitClient {

    // 可变状态并发保护：全部 @Volatile，setBaseUrl 在锁内"先构建后发布"，
    // 多线程下 apiService 不会读到 baseUrl/retrofit 半更新的中间态。
    private val lock = Any()

    @Volatile
    private var baseUrl: String = ""

    @Volatile
    private var authToken: String? = null

    private var generation: Long = 0
    private var userId: Int? = null
    private var accountScope: String? = null

    // Never expose token values through a data class's generated toString().
    internal class SessionSnapshot(
        val server: String, internal val token: String?, internal val generation: Long,
        internal val userId: Int? = null, internal val accountScope: String? = null
    ) {
        /** Local storage namespace. HTTP requests always use server without the account suffix. */
        internal val ownerServer: String?
            get() = server.toHttpUrlOrNull()?.takeIf {
                it.username.isEmpty() && it.password.isEmpty() && it.query == null && it.fragment == null
            }?.toString()?.trimEnd('/')?.let { origin ->
                if (accountScope == null) origin else "$origin#account=$accountScope"
            }
    }

    internal fun sessionSnapshot(): SessionSnapshot = synchronized(lock) {
        SessionSnapshot(baseUrl, authToken, generation, userId, accountScope)
    }

    private fun sameOrigin(url: HttpUrl, server: String): Boolean {
        val origin = server.toHttpUrlOrNull() ?: return false
        return url.scheme == origin.scheme && url.host == origin.host && url.port == origin.port
    }

    internal const val PUBLIC_HTTP_REJECTED_MESSAGE =
        "公网地址仅支持 HTTPS，请使用 https:// 开头；仅局域网 IP 允许使用 http://"

    internal fun isPrivateOrLoopbackHost(host: String): Boolean {
        val normalized = host.trim().trimStart('[').trimEnd(']').lowercase()
        if (normalized.isEmpty()) return false
        if (normalized == "localhost" || normalized == "localhost.localdomain" ||
            normalized == "ip6-localhost" || normalized == "ip6-loopback" ||
            normalized == "::1" || normalized == "0:0:0:0:0:0:0:1"
        ) {
            return true
        }
        val parts = normalized.split('.')
        if (parts.size != 4) return false
        val octets = IntArray(4)
        for (i in 0 until 4) {
            val part = parts[i]
            if (part.isEmpty() || part.length > 3 || !part.all { it in '0'..'9' }) {
                return false
            }
            if (part.length > 1 && part[0] == '0') {
                return false
            }
            val value = part.toIntOrNull() ?: return false
            if (value !in 0..255) return false
            octets[i] = value
        }
        val first = octets[0]
        val second = octets[1]
        return first == 127 ||
            first == 10 ||
            (first == 172 && second in 16..31) ||
            (first == 192 && second == 168)
    }

    internal fun ensureAllowedTransport(url: HttpUrl) {
        if (url.scheme.equals("https", ignoreCase = true)) return
        if (url.scheme.equals("http", ignoreCase = true) && isPrivateOrLoopbackHost(url.host)) return
        throw IOException(PUBLIC_HTTP_REJECTED_MESSAGE)
    }

    internal fun normalizeAndValidateServerUrl(rawUrl: String): String {
        val trimmed = rawUrl.trim()
        if (trimmed.isEmpty()) return ""
        val hasScheme = trimmed.contains("://")
        if (hasScheme && !trimmed.startsWith("http://", ignoreCase = true) &&
            !trimmed.startsWith("https://", ignoreCase = true)
        ) {
            throw IllegalArgumentException("仅支持 http://（局域网）或 https:// 服务器地址")
        }
        val parsed = trimmed.toHttpUrlOrNull()
            ?: throw IllegalArgumentException("服务器地址格式不正确，请填写如 https://域名 或 http://局域网IP:8080")
        if (parsed.scheme.equals("http", ignoreCase = true) && !isPrivateOrLoopbackHost(parsed.host)) {
            throw IllegalArgumentException(PUBLIC_HTTP_REJECTED_MESSAGE)
        }
        if ((parsed.encodedPath == "/login" || parsed.encodedPath == "/login/") &&
            parsed.query == null && parsed.fragment == null
        ) {
            return trimmed.replaceFirst(Regex("/login/?$", RegexOption.IGNORE_CASE), "")
        }
        return trimmed
    }

    internal fun guardRequest(request: Request, session: SessionSnapshot, apiRequest: Boolean): Request {
        val trusted = sameOrigin(request.url, session.server)
        val current = synchronized(lock) { generation == session.generation }
        if (apiRequest && (!trusted || !current)) {
            throw IOException("登录状态或服务器已变化，请保留原请求并重新核对")
        }
        // Coil 共用客户端。图片首跳和重定向也必须遵守公网 HTTPS 限制。
        ensureAllowedTransport(request.url)
        return request.newBuilder().removeHeader("Authorization").apply {
            if (trusted && current && !request.url.encodedPath.endsWith("/api/login")) {
                session.token?.let { header("Authorization", "Bearer $it") }
            }
        }.build()
    }

    var onUnauthorized: (() -> Unit)? = null

    private val authInterceptor = Interceptor { chain ->
        val request = chain.request()
        val bound = request.tag(SessionSnapshot::class.java)
        val session = bound ?: sessionSnapshot()
        val newRequest = guardRequest(request, session, bound != null).newBuilder()
            .tag(SessionSnapshot::class.java, session).build()
        val response = chain.proceed(newRequest)
        if (response.code == 403 && session.token != null && sameOrigin(response.request.url, session.server) &&
            !newRequest.url.encodedPath.endsWith("/api/mobile/profile") && sessionSnapshot().generation == session.generation) {
            AuthEventBus.notifyForbidden(session.generation)
        }
        if (response.code == 401) {
            // 登录接口本身返回 401（如密码错误）不应触发"令牌失效"事件：
            // 否则会误清空已保存的 baseUrl/token 并重复跳转登录页，干扰登录流程。
            val isLoginRequest = newRequest.url.encodedPath.endsWith("/api/login")
            if (!isLoginRequest && sameOrigin(response.request.url, session.server)) {
                synchronized(lock) {
                    // An earlier account's response must not clear a newer login.
                    if (generation == session.generation && session.token != null) {
                        authToken = null
                        generation++
                        onUnauthorized?.invoke()
                    }
                }
            }
        }
        response
    }

    // 日志仅在 debug 构建开启，且只记录请求行/响应行，绝不打印 header（避免 Authorization token 泄漏）。
    // release 构建关闭日志，防止 token、业务数据落入日志。
    private val loggingInterceptor = HttpLoggingInterceptor().apply {
        level = if (BuildConfig.DEBUG) HttpLoggingInterceptor.Level.BASIC else HttpLoggingInterceptor.Level.NONE
    }

    // AUDIT-2026-10-07-P1：LLM 长请求独立超时。
    // 默认 readTimeout=30s，但 assistant_chat / voice_intent / voice_out_draft
    // 走 LLM 链路，后端 ai_llm_timeout_seconds 可在系统设置调到 60s+（app.py:12399），
    // 30s 必断——用户只看到「网络错误: timeout」，后端 503 JSON 都收不到。
    // 方案：Interceptor.Chain.withReadTimeout（OkHttp 4.10+）按路径放宽到 120s，
    // 其余请求保持 30s 不变。
    // BUG-2026-10-07-013：识物 recognize_material 与单据 OCR document_ocr 同样走
    // 视觉 LLM（_ai_call_llm_vision，后端超时 max(配置,60)=60s+），视觉识别大图
    // 常超 30s；P1 白名单漏了这两条路径——用户拍照识物 30s 必被 App 掐断，
    // 只见「网络错误: timeout」，误以为识物功能全坏。补进白名单。
    // FEATURE-2026-10-08-EXCEL：Excel 导出接口同样走视觉 LLM，一并放宽。
    private val llmTimeoutInterceptor = Interceptor { chain ->
        val path = chain.request().url.encodedPath
        val isLlmPath = path.endsWith("/api/mobile/assistant_chat") ||
            path.endsWith("/api/mobile/voice_intent") ||
            path.endsWith("/api/mobile/voice_out_draft") ||
            path.endsWith("/api/recognize_material") ||
            path.endsWith("/api/ai/document_ocr") ||
            path.endsWith("/api/ai/document_ocr_excel")
        if (isLlmPath) {
            chain.withReadTimeout(LLM_READ_TIMEOUT_SECONDS, TimeUnit.SECONDS)
                .proceed(chain.request())
        } else {
            chain.proceed(chain.request())
        }
    }

    private val okHttpClient = OkHttpClient.Builder()
        .addInterceptor { chain ->
            // Cover every native write endpoint, including drafts and opening stock.
            // Primary submit/replay also hold a lease through local persistence below.
            val write = chain.request().method !in listOf("GET", "HEAD", "OPTIONS")
            val gate = com.factory.wms.update.businessUpdateGate
            if (write && !gate.enterBusiness()) throw IOException("正在安装更新，请稍后重试；当前内容已保留")
            try { chain.proceed(chain.request()) } finally { if (write) gate.leaveBusiness() }
        }
        .addInterceptor(authInterceptor)
        .addNetworkInterceptor { chain ->
            // Recheck every redirect before its socket writes credentials/body.
            val request = chain.request()
            val session = checkNotNull(request.tag(SessionSnapshot::class.java))
            val apiRequest = request.tag(retrofit2.Invocation::class.java) != null
            chain.proceed(guardRequest(request, session, apiRequest))
        }
        .addNetworkInterceptor { chain ->
            val request = chain.request()
            request.tag(SubmissionDelivery::class.java)?.beforeNetworkWrite()
            chain.proceed(request)
        }
        .addInterceptor(llmTimeoutInterceptor)
        .addInterceptor(loggingInterceptor)
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(30, TimeUnit.SECONDS)
        .writeTimeout(30, TimeUnit.SECONDS)
        .build()

    @Volatile
    private var retrofit: Retrofit = buildRetrofit("")

    private fun buildRetrofit(url: String): Retrofit {
        val normalized = normalizeAndValidateServerUrl(url)
        return Retrofit.Builder()
            // baseUrl 未配置时用不可达占位地址（127.0.0.1:9 discard 端口）：
            // apiService getter 会在 baseUrl 为空时先抛错，该占位永远不会真正收到请求
            // （更不会携带 Authorization token）。绝不静默 fallback 到任何真实域名，
            // 避免 baseUrl 未配置时 token 被发往非预期服务器。
            .baseUrl(if (normalized.isBlank()) "http://127.0.0.1:9/" else if (normalized.endsWith("/")) normalized else "$normalized/")
            .client(okHttpClient)
            .addConverterFactory(GsonConverterFactory.create())
            .build()
    }

    val apiService: WmsApiService
        get() {
            return synchronized(lock) {
                check(baseUrl.isNotBlank()) { "服务器地址未配置，请先登录并填写服务器地址" }
                apiServiceFor(sessionSnapshot())
            }
        }

    private var cachedApiKey: Triple<Long, String, String?>? = null
    private var cachedApiService: WmsApiService? = null

    internal fun apiServiceFor(session: SessionSnapshot): WmsApiService = synchronized(lock) {
        check(generation == session.generation) { "登录状态已变化，请核对后重试" }
        check(baseUrl.isNotBlank()) { "服务器地址未配置，请先登录并填写服务器地址" }
        val key = Triple(session.generation, session.server, session.token)
        val existing = cachedApiService
        if (cachedApiKey == key && existing != null) {
            return@synchronized existing
        }
        val boundClient = okHttpClient.newBuilder().apply {
            interceptors().add(0, Interceptor { chain ->
                chain.proceed(chain.request().newBuilder()
                    .tag(SessionSnapshot::class.java, session).build())
            })
        }.build()
        val service = retrofit.newBuilder().client(boundClient).build().create(WmsApiService::class.java)
        cachedApiKey = key
        cachedApiService = service
        service
    }

    fun setBaseUrl(rawUrl: String) {
        val url = normalizeAndValidateServerUrl(rawUrl)
        synchronized(lock) {
            // 先构建新实例再发布引用，避免读到"新 baseUrl + 旧 retrofit"中间态
            retrofit = buildRetrofit(url)
            if (baseUrl != url) authToken = null
            if (baseUrl != url) userId = null
            if (baseUrl != url) accountScope = null
            baseUrl = url
            generation++
            cachedApiKey = null
            cachedApiService = null
        }
    }

    fun setToken(token: String?) {
        synchronized(lock) {
            if (authToken != token || token == null) userId = null
            if (authToken != token || token == null) accountScope = null
            authToken = token
            generation++
            cachedApiKey = null
            cachedApiService = null
        }
    }

    fun setSession(url: String, token: String?, accountId: Int? = null) = setSession(url, token, accountId, null)

    internal fun setSession(rawUrl: String, token: String?, accountId: Int?, localScope: String?) {
        val url = normalizeAndValidateServerUrl(rawUrl)
        synchronized(lock) {
            val next = buildRetrofit(url)
            retrofit = next
            baseUrl = url
            authToken = token
            userId = accountId?.takeIf { it > 0 && !token.isNullOrBlank() }
            accountScope = localScope?.takeIf { !token.isNullOrBlank() }
            generation++
            cachedApiKey = null
            cachedApiService = null
        }
    }

    internal fun restoreSession(url: String, token: String?, expected: SessionSnapshot, accountId: Int? = null,
        localScope: String? = null): Boolean = synchronized(lock) {
        if (generation != expected.generation) {
            return@synchronized !token.isNullOrBlank() && baseUrl == url && authToken == token &&
                userId == accountId && accountScope == localScope
        }
        setSession(url, token, accountId, localScope)
        true
    }

    fun getToken(): String? = authToken

    fun getBaseUrl(): String = baseUrl

    fun sharedOkHttpClient(): OkHttpClient = okHttpClient

    // AUDIT-2026-10-07-P1：LLM 长请求读超时（秒）。
    // 后端 ai_llm_timeout_seconds 上限 60s（系统设置），再留一倍余量给
    // 意图理解 + 查库 + 兜底重试，120s 足够覆盖最坏链路。
    // BUG-2026-10-07-013：识物/单据 OCR 的后端视觉超时是 max(配置,60)=60s+，
    // 大图识别常超 30s——此白名单已覆盖 recognize_material / document_ocr。
    // 注意：Interceptor.Chain.withReadTimeout 的签名是 (Int, TimeUnit)，
    // 用 Int 而不是 Long（CI 编译错误教训：Long 会 Argument type mismatch）。
    const val LLM_READ_TIMEOUT_SECONDS: Int = 120
}
