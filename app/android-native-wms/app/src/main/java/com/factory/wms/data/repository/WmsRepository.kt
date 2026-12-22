package com.factory.wms.data.repository

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey
import com.factory.wms.data.api.DocumentOcrResult
import com.factory.wms.data.api.RecognizeMaterialResult
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.api.SubmissionDelivery
import com.factory.wms.data.api.WmsApiService
import com.factory.wms.data.local.AppDatabase
import com.factory.wms.data.local.MaterialEntity
import com.factory.wms.data.local.OperationLogEntity
import com.factory.wms.data.local.PendingOperationEntity
import com.factory.wms.util.NetworkMonitor
import com.factory.wms.data.model.*
import com.google.gson.Gson
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import retrofit2.Response
import java.util.UUID
import java.io.IOException

private val Context.dataStore: DataStore<Preferences> by preferencesDataStore(name = "wms_settings")

class WmsRepository(
    private val context: Context,
    /** BUG-2026-10-002：DataStore actor 死亡时读/写会永久挂起；测试可注入 0ms。 */
    private val dataStoreTimeoutMs: Long = DATASTORE_TIMEOUT_MS
) {

    private val api: WmsApiService
        get() = RetrofitClient.apiService
    // BUG-2026-09-13-023 / P-01（2026-11-24）：本地数据层（Room）惰性初始化且失败可降级。
    // 1. 若进程尚未打开 Room，构造期不触发磁盘打开（db 保持 null），由 WmsApplication 在 IO 线程预热
    //    或首次访问 DAO 时按需打开；若已有现成单例则纯内存复用（兼容既有测试反射校验 db 字段）。
    // 2. 本地库存物料缓存、操作日志可重建，离线待传队列不可重建；打开失败保留原库并降级为无本地缓存。
    @Volatile
    private var db: AppDatabase? = AppDatabase.existingInstanceOrNull()
    private val dbLock = Any()
    @Volatile
    private var dbInitialized: Boolean = db != null

    private fun database(): AppDatabase? {
        if (dbInitialized) return db
        return synchronized(dbLock) {
            if (dbInitialized) return@synchronized db
            val opened = try {
                AppDatabase.getDatabase(context)
            } catch (e: Exception) {
                android.util.Log.w(
                    "WmsRepo",
                    "本地数据库不可用，已降级为无本地缓存: ${e.javaClass.simpleName}: ${e.message}"
                )
                null
            }
            db = opened
            dbInitialized = true
            opened
        }
    }

    private val materialDao get() = database()?.materialDao()
    private val operationLogDao get() = database()?.operationLogDao()
    private val pendingOperationDao get() = database()?.pendingOperationDao()
    private val syncReceipts by lazy { SyncReceiptStore(context.applicationContext) }

    /**
     * AI-MOB-OFFLINE-01：离线待提交作业队列。
     *
     * 网络不可用时把**人工已确认的提交**暂存本地，联网后自动补传（幂等，不产生重复单据）。
     * lazy 避免构造期就注册网络回调。
     * BUG-2026-09-13-023：db 为空（本地库不可用）时返回 null，
     * 由调用方降级为直连提交，不得因离线能力缺失阻塞启动。
     */
    // BUG-2026-09-14-029（真实冷启动崩溃根因，堆栈见 last_crash.txt）：
    // 此前这里直接传 `api`，而 api 的 getter（RetrofitClient.apiService）在 baseUrl
    // 未配置（未登录 / 全新安装 / 清除数据）时抛 IllegalStateException。ScanViewModel
    // .init 会**同步**访问 offlineQueue（不在 safeCall 内），异常沿组合期传播 → 闪退。
    // 改为传惰性提供者 `{ api }`：构造 OfflineQueueManager 时不解析 api，仅在真正同步
    // （replay）时才取——那时用户已登录、baseUrl 已配置；即便仍为空也由 doSync 兜底。
    val offlineQueue: OfflineQueueManager? by lazy {
        val dao = pendingOperationDao ?: return@lazy null
        OfflineQueueManager.getInstance(
            dao,
            { session -> RetrofitClient.apiServiceFor(session) },
            NetworkMonitor.getInstance(context), syncReceipts
        )
    }

    // EncryptedSharedPreferences for sensitive token storage
    //
    // BUG-2026-09-13-023（启动崩溃）：EncryptedSharedPreferences 依赖 Android Keystore。
    // 在下列场景 MasterKey 会失效并抛 GeneralSecurityException / IOException 等**运行时异常**：
    //   - 用户清除应用数据 / 恢复出厂后残留旧密钥别名；
    //   - 换机由系统备份还原（备份不包含 Keystore 密钥）；
    //   - 部分厂商 ROM 的 Keystore 实现缺陷（个别机型冷启动时密钥暂不可用）；
    //   - 系统时间被大幅调整导致密钥失效。
    // 该异常发生在 AuthViewModel.init 的协程中，未捕获会直接杀进程 → "应用屡次停止运行"。
    // 处理策略：捕获后返回 null（等价于"无已保存凭据"），交由登录页走正常登录流程；
    // 同时删除损坏的 prefs 文件，让下一次写入重建一份干净密钥，避免永久不可用。
    private val encryptedPrefs: android.content.SharedPreferences? by lazy {
        try {
            createEncryptedPrefs()
        } catch (e: Exception) {
            android.util.Log.w(
                "WmsRepo",
                "加密存储不可用，已降级为待登录状态: ${e.javaClass.simpleName}: ${e.message}"
            )
            resetSecurePrefsFile()
            null
        }
    }

    private fun createEncryptedPrefs(): android.content.SharedPreferences {
        val masterKey = MasterKey.Builder(context)
            .setKeyScheme(MasterKey.KeyScheme.AES256_GCM)
            .build()
        return EncryptedSharedPreferences.create(
            context,
            SECURE_PREFS_NAME,
            masterKey,
            EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
            EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM
        )
    }

    /** 删除损坏的加密 prefs 文件（含日记文件），下次写入会以新密钥重建，避免永久卡死。 */
    private fun resetSecurePrefsFile() {
        try {
            val prefsFile = java.io.File(context.filesDir.parentFile, "shared_prefs/$SECURE_PREFS_NAME.xml")
            if (prefsFile.exists() && !prefsFile.delete()) {
                android.util.Log.w("WmsRepo", "损坏的加密 prefs 文件删除失败: ${prefsFile.name}")
            }
        } catch (e: Exception) {
            android.util.Log.w("WmsRepo", "重置加密 prefs 失败: ${e.message}")
        }
    }

    companion object {
        private val authenticationMutex = Mutex()
        private val nativeWriteMutex = Mutex()
        internal val nativeWriteChanges = kotlinx.coroutines.flow.MutableStateFlow(0L)
        /**
         * 服务端已给出明确业务原因的错误（如「请选择进行中的盘点单」）。
         *
         * BUG-2026-09-10-011：此前多处调用点在外层 `catch (e: Exception)` 里
         * 统一包成 `"网络错误: ..."`，把 handleResponse 正确透传的服务端 msg 覆盖掉，
         * 现场看到"网络错误"却反复重试（其实网络正常，是业务前置条件未满足）。
         * 用独立类型标记，外层 catch 原样放行、不再加"网络错误"前缀。
         */
        open class BusinessException(message: String) : Exception(message) {
            var safeToEdit: Boolean = false

            constructor(message: String, safeToEdit: Boolean) : this(message) {
                this.safeToEdit = safeToEdit
            }
        }

        /** 仅由服务端 409 + X-WMS-Decimal-Review: 1 + code=DECIMAL_REVIEW 触发的小数核对异常，绝不与其它 409 混淆。 */
        class DecimalReviewException(
            val confirmation: String,
            val actionLabel: String,
            message: String
        ) : BusinessException(message, safeToEdit = true)

        /**
         * AI-MOB-OFFLINE-01：网络不可用但**已成功暂存到离线队列**。
         *
         * 用独立类型而非普通 Exception，是为了让 UI 能区分两种情况并给出正确措辞：
         * - 普通失败 → "提交失败，请重试"（用户需重扫/重试）
         * - 本异常  → "已暂存，联网后自动提交"（数据没丢，用户可放心离开）
         *
         * 若混用同一类型，UI 会把"已安全暂存"显示成"失败"，用户重复操作反而制造重复数据。
         */
        class OfflineQueuedException(
            val operationLabel: String,
            awaitingReceipt: Boolean = false
        ) : Exception(if (awaitingReceipt) "$AWAITING_RECEIPT（$operationLabel）"
            else "已暂存手机，尚待同步（尚未过账）：$operationLabel，联网后自动补传")

        internal const val AWAITING_RECEIPT = "已提交，服务器结果待核对，请勿重新开单"

        const val DATASTORE_TIMEOUT_MS = 5_000L

        /**
         * BUG-2026-10-002：把仓库层自身触发的 DataStore 超时转换为非取消型异常。
         *
         * `TimeoutCancellationException` 继承自 `CancellationException`，若直接上抛，
         * `ScanViewModel.persistEditDraft` 会把它当作协程取消继续透传，无法进入
         * “清单未保存到本机”分支。这里必须在仓库层完成类型转换；普通取消仍透传。
         */
        class DataStoreTimeoutException(message: String) : Exception(message)

        internal fun formatNetworkFailureMessage(error: Throwable, label: String): String {
            val hasCertError = generateSequence(error) { it.cause }
                .take(10)
                .any {
                    it is javax.net.ssl.SSLHandshakeException ||
                        it is java.security.cert.CertPathValidatorException ||
                        it is java.security.cert.CertificateException
                }
            if (hasCertError) {
                return "HTTPS 证书不受信任：如使用内网自签证书请在手机系统设置中安装 CA 证书，或局域网改用 http://电脑IP:8080（或8081）"
            }
            return when (error) {
                is IllegalArgumentException ->
                    error.message?.takeIf { it.isNotBlank() } ?: "$label: 服务器地址无效"
                is java.net.UnknownHostException -> "无法找到服务器，请检查网络和服务器地址"
                is java.net.ConnectException ->
                    "无法连接服务器，请检查电脑服务端是否已启动、防火墙是否放行端口（8080/8081）"
                is java.net.SocketTimeoutException -> "等待服务器响应超时，请检查网络"
                else -> if (error.message == RetrofitClient.PUBLIC_HTTP_REJECTED_MESSAGE) {
                    RetrofitClient.PUBLIC_HTTP_REJECTED_MESSAGE
                } else {
                    "$label: ${error.message}"
                }
            }
        }
        private const val KEY_TOKEN = "auth_token"
        private const val SECURE_PREFS_NAME = "wms_secure_prefs"
        private val KEY_BASE_URL = stringPreferencesKey("base_url")
        private val KEY_USERNAME = stringPreferencesKey("username")
        private const val KEY_USER_ID = "owner_user_id"
        private const val KEY_ACCOUNT_SCOPE = "owner_account_scope"
        private const val KEY_TOKEN_SERVER = "token_server"
        private val KEY_ROLE = stringPreferencesKey("role")
        private val KEY_CAPABILITIES = stringPreferencesKey("mobile_capabilities_json")
        // BUG-2026-09-03-003 断点续盘：盘点草稿 JSON（DataStore）
        private val KEY_STOCKTAKE_DRAFT = stringPreferencesKey("stocktake_draft")
    }

    /**
     * BUG-2026-10-002：编辑草稿是提交前强一致保障，超时必须抛给
     * ScanViewModel.persistEditDraft，让既有 catch 转 draftSaveError 并阻止提交。
     * 超时被转换为 [DataStoreTimeoutException]；普通协程取消仍原样透传。
     */
    internal suspend fun <T> requireDataStore(block: suspend () -> T): T = try {
        withTimeout(dataStoreTimeoutMs) { block() }
    } catch (e: TimeoutCancellationException) {
        throw DataStoreTimeoutException(
            "DataStore 访问超时（actor 疑似死亡），本次写入未完成: ${e.message}"
        )
    } catch (cancelled: CancellationException) {
        throw cancelled
    }

    /**
     * BUG-2026-10-002：会话/登录/盘点草稿等路径按既有降级语义继续运行。
     * 超时返回 fallback，但普通异常不再向上扩散为未捕获异常。
     */
    internal suspend fun <T> withDataStoreFallback(
        fallback: T,
        block: suspend () -> T
    ): T = try {
        withTimeout(dataStoreTimeoutMs) { block() }
    } catch (e: TimeoutCancellationException) {
        android.util.Log.e(
            "WmsRepo",
            "DataStore 访问超时（actor 疑似死亡），降级处理: ${e.message}"
        )
        fallback
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (e: Exception) {
        android.util.Log.w(
            "WmsRepo",
            "DataStore 访问失败，降级处理: ${e.javaClass.simpleName}: ${e.message}"
        )
        fallback
    }

    // 幂等键：每次写操作生成唯一 request_id，配合后端 mobile_api_idempotent
    // 在请求重试/网络抖动时避免重复入库、重复扣库存。
    private fun newRequestId(): String = UUID.randomUUID().toString()

    /**
     * 读取已保存 token。加密存储不可用时返回 null（等价"未登录"），
     * 绝不向上抛异常——本方法在 App 冷启动链路中被调用，抛异常即闪退。
     */
    suspend fun getSavedToken(): String? {
        return try {
            encryptedPrefs?.getString(KEY_TOKEN, null)
        } catch (e: Exception) {
            // getString 本身也可能因密钥中途失效（如 Keystore 被系统回收）抛异常
            android.util.Log.w("WmsRepo", "读取 token 失败，按未登录处理: ${e.message}")
            null
        }
    }

    suspend fun getSavedBaseUrl(): String? {
        // 与 token 同一次加密偏好写入的来源优先；DataStore 失败不能混用旧服务器。
        val secured = runCatching { encryptedPrefs?.getString(KEY_TOKEN_SERVER, null) }.getOrNull()
        if (!secured.isNullOrBlank()) return secured
        return withDataStoreFallback(null) {
            context.dataStore.data.map { it[KEY_BASE_URL] }.first()
        }
    }

    // BUG-2026-09-03-003 断点续盘：盘点草稿持久化（DataStore JSON，进程被杀可恢复）
    internal fun stocktakeDraftKey(): String {
        val owner = RetrofitClient.sessionSnapshot()
        check(owner.ownerServer != null && owner.userId != null && !owner.token.isNullOrBlank()) { "请先使用原账号登录后恢复盘点" }
        val scope = com.factory.wms.data.api.WmsGson.instance.toJson(listOf(owner.ownerServer, owner.userId, "stocktake"))
        return "stocktake_edit_" + java.security.MessageDigest.getInstance("SHA-256")
            .digest(scope.toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it) }
    }

    suspend fun saveStocktakeDraft(draft: StocktakeDraft, key: String = stocktakeDraftKey()) {
        requireDataStore {
            context.dataStore.edit {
                if (draft.lines.isEmpty()) it.remove(stringPreferencesKey(key))
                else it[stringPreferencesKey(key)] = com.factory.wms.data.api.WmsGson.instance.toJson(draft)
            }
        }
    }

    /** Historical rows contain no account/server identity. Preserve them for human recovery. */
    suspend fun hasUnownedStocktakeDraft(): Boolean = requireDataStore {
        context.dataStore.data.first()[KEY_STOCKTAKE_DRAFT] != null
    }

    suspend fun loadStocktakeDraft(key: String = stocktakeDraftKey()): StocktakeDraft? {
        val json = requireDataStore { context.dataStore.data.first()[stringPreferencesKey(key)] } ?: return null
        val draft = com.factory.wms.data.api.WmsGson.instance.fromJson(json, StocktakeDraft::class.java)
        check(draft != null && quantityDraftsAreValid(draft.quantityDrafts)) { "盘点数量输入无法安全恢复，请保留原草稿核对" }
        return draft
    }

    private fun quantityDraftsAreValid(drafts: Map<String, com.factory.wms.data.model.QuantityDraft>?): Boolean =
        runCatching {
            drafts?.all { (key, value) ->
                key.isNotBlank() && value.raw.length >= 0 && value.error.length >= 0 && value.expected.isFinite()
            } ?: true
        }.getOrDefault(false)

    private fun digestEditDraftScope(parts: List<String>): String {
        val scope = com.factory.wms.data.api.WmsGson.instance.toJson(parts)
        val digest = java.security.MessageDigest.getInstance("SHA-256")
            .digest(scope.toByteArray(Charsets.UTF_8))
            .joinToString("") { "%02x".format(it) }
        return "scan_edit_$digest"
    }

    /** AND-DEF-12：旧版按 (server, username, operation) 计算的草稿键，用于老用户升级一次性迁移恢复。 */
    internal suspend fun legacyUsernameEditDraftKey(operation: String): String {
        require(operation == "inbound" || operation == "outbound")
        val preferences = withDataStoreFallback(null) {
            context.dataStore.data.first()
        } ?: throw IllegalStateException("请先登录再恢复清单")
        val server = preferences[KEY_BASE_URL].orEmpty().trimEnd('/')
        val username = preferences[KEY_USERNAME].orEmpty()
        check(server.isNotBlank() && username.isNotBlank()) { "请先登录再恢复清单" }
        return digestEditDraftScope(listOf(server, username, operation))
    }

    /** The account incarnation separates earlier accounts even when SQLite had recycled their ID. */
    suspend fun editDraftKey(operation: String): String {
        require(operation == "inbound" || operation == "outbound")
        val preferences = withDataStoreFallback(null) {
            context.dataStore.data.first()
        } ?: throw IllegalStateException("请先登录再恢复清单")
        val server = preferences[KEY_BASE_URL].orEmpty().trimEnd('/')
        val username = preferences[KEY_USERNAME].orEmpty()
        check(server.isNotBlank() && username.isNotBlank()) { "请先登录再恢复清单" }
        val session = RetrofitClient.sessionSnapshot()
        val ownerServer = session.ownerServer
        check(!session.token.isNullOrBlank() && ownerServer != null &&
            session.server.trimEnd('/') == server) { "请先使用原账号登录再恢复清单" }
        val owner = session.userId?.let { "uid:$it" } ?: username
        return digestEditDraftScope(listOf(ownerServer, owner, operation))
    }

    /** 仅迁移写入时已绑定当前账户实例的旧格式草稿。用户名和历史数字 ID 无法证明归属。 */
    internal suspend fun migrateLegacyEditDraftIfOwned(targetKey: String, operation: String) {
        val session = RetrofitClient.sessionSnapshot()
        val proof = draftOwnerProof(session) ?: return
        if (editDraftKey(operation) != targetKey) return
        val legacyKey = runCatching { legacyUsernameEditDraftKey(operation) }.getOrNull() ?: return
        if (legacyKey == targetKey) return
        val ownerPrefKey = stringPreferencesKey("${legacyKey}_owner")
        withDataStoreFallback(Unit) {
            context.dataStore.edit { prefs ->
                val targetPref = stringPreferencesKey(targetKey)
                val legacyPref = stringPreferencesKey(legacyKey)
                val legacyJson = prefs[legacyPref]
                val recordedOwner = prefs[ownerPrefKey]
                if (session.generation == RetrofitClient.sessionSnapshot().generation &&
                    prefs[targetPref] == null && legacyJson != null && recordedOwner == proof) {
                    prefs[targetPref] = legacyJson
                    prefs.remove(legacyPref)
                    prefs.remove(ownerPrefKey)
                }
            }
        }
    }

    internal suspend fun hasEditDraft(key: String): Boolean = requireDataStore {
        context.dataStore.data.first()[stringPreferencesKey(key)] != null
    }

    /** Only a confirmed action by the same logged-in owner may discard an unreadable edit draft. */
    internal suspend fun clearOwnedEditDraft(key: String, operation: String) = authenticationMutex.withLock {
        val owner = RetrofitClient.sessionSnapshot()
        check(!owner.token.isNullOrBlank() && owner.userId != null && editDraftKey(operation) == key) {
            "账号或服务器已变化，请使用原账号核对，原草稿保持不变"
        }
        requireDataStore {
            context.dataStore.edit {
                check(owner.generation == RetrofitClient.sessionSnapshot().generation) { "账号已变化，原草稿保持不变" }
                it.remove(stringPreferencesKey(key))
            }
        }
    }

    private fun draftOwnerProof(session: RetrofitClient.SessionSnapshot): String? {
        if (session.userId == null || session.accountScope == null || session.token.isNullOrBlank()) return null
        return "instance:${session.userId}:${session.accountScope}"
    }

    suspend fun saveEditDraft(key: String, draft: ScanEditDraft?) {
        val session = RetrofitClient.sessionSnapshot()
        requireDataStore {
            context.dataStore.edit {
                val draftKey = stringPreferencesKey(key)
                val ownerKey = stringPreferencesKey("${key}_owner")
                if (draft == null || (draft.lines.isEmpty() && draft.pendingQrSession == null)) {
                    it.remove(draftKey)
                    it.remove(ownerKey)
                } else {
                    if (it[draftKey] == null && session.generation == RetrofitClient.sessionSnapshot().generation) {
                        draftOwnerProof(session)?.let { owner -> it[ownerKey] = owner }
                    }
                    it[draftKey] = com.factory.wms.data.api.WmsGson.instance.toJson(draft)
                }
            }
        }
    }

    /**
     * 读取扫码改单草稿（BUG-2026-09-14-026）。
     *
     * 与 [loadStocktakeDraft] 对齐：**反序列化必须 try/catch**。Gson 走的是
     * `Unsafe.allocateInstance`，完全绕过 Kotlin 构造器与 init，因此**不会**执行
     * 默认值、也不会做非空校验——`contractNo: String` 这类非空字段一旦在磁盘 JSON 里
     * 缺失，会被静默置为 null 并装进"非空"属性（平台类型，编译器不插 checkNotNull）。
     * 脏值随后在 UI 层被裸调（`.trim()` / 拼接 / 直接渲染）→ 主线程 NPE → 整 App 崩溃。
     * 这与 BUG-2026-08-24-007 是同一类故障模式（Gson 破坏非空契约），只是入口换成了草稿。
     *
     * 两道防线：
     * ① 最外层 try/catch —— JSON 本身损坏 / 结构不兼容时返回 null（等同"无草稿"），
     *    而不是把异常抛到冷启动链路上去杀进程。
     * ② [sanitizeEditDraft] —— 结构能解出来但含脏字段时，要么剔除坏行，
     *    要么（脏到无法安全修补时）整体退化为 null，确保返回值里绝不带 null 字段进 UI。
     */
    suspend fun loadEditDraft(key: String): ScanEditDraft? {
        val json = withDataStoreFallback<String?>(null) {
            context.dataStore.data.first()[stringPreferencesKey(key)]
        } ?: return null
        return try {
            com.factory.wms.data.api.WmsGson.instance.fromJson(json, ScanEditDraft::class.java)?.let { sanitizeEditDraft(it) }
        } catch (e: Exception) {
            android.util.Log.w("WmsRepo", "读取改单草稿失败，按无草稿处理: ${e.message}")
            null
        }
    }

    /**
     * 净化反序列化后的草稿：剔除无法定位物料的坏行，并保证失败时退化为"无草稿"。
     *
     * draft 及其嵌套对象全部由 Gson 经 Unsafe 构造，Kotlin 的非空标注只是编译期契约，
     * 运行期完全可能为 null。因此整段净化用 runCatching 包裹：任一处因脏数据（null 字段）
     * 抛出，都退化为 null，绝不把异常或脏值抛给调用方。
     *
     * 只做"保证不崩"的最小修复，不改业务语义。
     */
    private fun sanitizeEditDraft(draft: ScanEditDraft): ScanEditDraft? = runCatching {
        check(quantityDraftsAreValid(draft.quantityDrafts)) { "数量输入草稿损坏" }
        // 逐行净化：material_code 为空的脏行无法定位物料，直接丢弃
        val safeLines = draft.lines.mapNotNull { entry ->
            val code = entry.line.material_code
            if (code.isBlank()) null else entry
        }
        val safeQr = runCatching {
            draft.pendingQrSession?.takeIf { it.orderId > 0L }?.let { q ->
                q.copy(
                    orderNo = q.orderNo?.trim(),
                    businessType = q.businessType?.trim(),
                    purpose = q.purpose?.trim(),
                    warehouseLabel = q.warehouseLabel?.trim(),
                    presetPickerName = q.presetPickerName?.trim(),
                    qrPngBase64 = q.qrPngBase64?.trim(),
                    confirmUrl = q.confirmUrl?.trim(),
                    expiresAt = q.expiresAt?.trim()
                )
            }
        }.getOrNull()
        draft.copy(
            lines = safeLines,
            pendingQrSession = safeQr,
            pendingQrRequestId = draft.pendingQrRequestId?.trim()?.ifBlank { null }
        )
    }.getOrNull()

    suspend fun clearStocktakeDraft(key: String = stocktakeDraftKey()) {
        requireDataStore { context.dataStore.edit { it.remove(stringPreferencesKey(key)) } }
    }

    /**
     * 会话兜底恢复（BUG-2026-08-24-006）：App 冷启动时 AuthViewModel 异步还原
     * baseUrl/token 依赖 DataStore + EncryptedSharedPreferences 首轮读取（数百毫秒），
     * 而 AppNavGraph 组合阶段即创建各 ViewModel 并发起请求，存在竞态——请求若先于
     * 会话还原完成，RetrofitClient.apiService 会抛「服务器地址未配置」。
     * 在发起网络请求前调用：若内存 baseUrl 为空，则从持久化存储同步还原 baseUrl
     * 与 token（token 必须先于请求注入，否则首个请求 401 会误触发强制登出）。
     * 已登录/已还原时调用为零开销 no-op，可安全重复调用。
     */
    suspend fun ensureSession() {
        val expected = RetrofitClient.sessionSnapshot()
        if (expected.server.isNotBlank()) return
        restoreSavedSession(expected)
    }

    internal suspend fun restoreSavedSession(expected: RetrofitClient.SessionSnapshot): Boolean =
        authenticationMutex.withLock {
            val savedBaseUrl = getSavedBaseUrl()
            if (savedBaseUrl.isNullOrBlank()) return@withLock false
            val savedToken = getSavedToken()
            val storedScope = runCatching { encryptedPrefs?.getString(KEY_ACCOUNT_SCOPE, null) }.getOrNull()
            val scope = storedScope ?: savedToken?.let(::tokenScope)
            val restored = RetrofitClient.restoreSession(savedBaseUrl, savedToken, expected, getSavedUserId(), scope)
            if (restored) offlineQueue?.syncPending()
            restored
        }

    suspend fun getSavedUserId(): Int? = runCatching {
        encryptedPrefs?.getInt(KEY_USER_ID, 0)?.takeIf { it > 0 }
    }.getOrNull()

    private fun tokenScope(token: String): String = "session-" +
        java.security.MessageDigest.getInstance("SHA-256").digest(token.toByteArray(Charsets.UTF_8))
            .joinToString("") { "%02x".format(it) }

    /** A profile authenticated with the saved token can bind that token's own partition across renewals. */
    private suspend fun accountPartition(server: String, userId: Int?, token: String,
        instance: String?, currentScope: String? = null): String {
        val fallback = tokenScope(token)
        if (userId == null || instance == null || !Regex("[a-f0-9]{64}").matches(instance)) return fallback
        val key = stringPreferencesKey("account_partition_" + digestEditDraftScope(
            listOf(server.trimEnd('/'), userId.toString(), instance)))
        return withDataStoreFallback("account-$instance") {
            context.dataStore.edit { prefs ->
                if (prefs[key] == null) prefs[key] = currentScope?.takeIf { it == fallback } ?: "account-$instance"
            }[key] ?: fallback
        }
    }

    suspend fun saveLoginInfo(
        token: String,
        baseUrl: String,
        username: String,
        role: String,
        userId: Int? = null,
        capabilities: Map<String, Boolean>? = null,
        accountInstance: String? = null
    ) {
        authenticationMutex.withLock {
            val scope = accountPartition(baseUrl, userId, token, accountInstance)
            // Token stored in EncryptedSharedPreferences
            // 写失败不阻断登录：内存态 token 已足够本次会话使用，仅"下次冷启动需重新登录"。
            try {
                encryptedPrefs?.edit()?.putString(KEY_TOKEN, token)
                    ?.putString(KEY_TOKEN_SERVER, baseUrl)?.putInt(KEY_USER_ID, userId ?: 0)
                    ?.putString(KEY_ACCOUNT_SCOPE, scope)?.apply()
            } catch (e: Exception) {
                android.util.Log.w("WmsRepo", "保存 token 失败（本次会话仍可用）: ${e.message}")
            }
            // Non-sensitive data stored in DataStore
            withDataStoreFallback(Unit) {
                context.dataStore.edit {
                    it[KEY_BASE_URL] = baseUrl
                    it[KEY_USERNAME] = username
                    it[KEY_ROLE] = role
                    if (capabilities != null) {
                        it[KEY_CAPABILITIES] = com.factory.wms.data.api.WmsGson.instance.toJson(capabilities)
                    } else {
                        it.remove(KEY_CAPABILITIES)
                    }
                }
            }
            RetrofitClient.setSession(baseUrl, token, userId, scope)
        }
        offlineQueue?.syncPending()
    }

    suspend fun logout(expectedGeneration: Long? = null): Boolean = authenticationMutex.withLock {
        if (expectedGeneration != null &&
            RetrofitClient.sessionSnapshot().generation != expectedGeneration) return@withLock false
        // P2-E: 同步 commit 清空加密 SharedPreferences，确保 token 在闪存上被覆写，
        // 避免物理文件残留加密 token（虽然无法解出明文，但减少攻击面）。
        // logout() 流程必须先清空本地凭据，再清空 DataStore + RetrofitClient 内存。
        // 加密 prefs 的 clear() 是同步操作（commit 而非 apply），保证 logout 返回时数据已落盘。
        //
        // BUG-2026-09-13-023：encryptedPrefs 已改为可空（Keystore 失效时降级为 null）。
        // 此处**不能**写成 `encryptedPrefs?.edit()?.clear()?.commit()`——安全调用链在
        // prefs 为 null 时整体短路，虽然不会崩，但 commit() 是否真的执行变得不可知；
        // 且 commit() 的布尔返回值会被 `?.` 吞掉，无法判断落盘是否成功。
        // 改为显式判空 + 校验 commit 返回值：非 null 时必须真正同步落盘，失败记日志。
        val prefs = encryptedPrefs
        if (prefs != null) {
            try {
                if (!prefs.edit().clear().commit()) {
                    android.util.Log.w("WmsRepo", "清空加密 prefs 未成功落盘（commit 返回 false）")
                }
            } catch (e: Exception) {
                // 加密 prefs 清空失败不阻塞 logout 流程（已下台仍应可继续）
                android.util.Log.w("WmsRepo", "清空加密 prefs 失败: ${e.message}")
            }
        }
        // DataStore 清空失败同样不应阻断登出：内存态 token 一定会被清掉，
        // 最坏情况是下次冷启动仍读到旧 baseUrl（用户改一次即恢复）。
        withDataStoreFallback(Unit) { context.dataStore.edit { it.remove(KEY_BASE_URL); it.remove(KEY_USERNAME); it.remove(KEY_ROLE); it.remove(KEY_CAPABILITIES) } }
        RetrofitClient.setToken(null)
        true
    }

    suspend fun getUsername(): String? {
        return withDataStoreFallback(null) {
            context.dataStore.data.map { it[KEY_USERNAME] }.first()
        }
    }

    suspend fun getRole(): String? {
        return withDataStoreFallback(null) {
            context.dataStore.data.map { it[KEY_ROLE] }.first()
        }
    }

    suspend fun getSavedCapabilities(): Map<String, Boolean>? {
        val json = withDataStoreFallback<String?>(null) {
            context.dataStore.data.map { it[KEY_CAPABILITIES] }.first()
        } ?: return null
        return runCatching {
            val type = object : com.google.gson.reflect.TypeToken<Map<String, Boolean>>() {}.type
            com.factory.wms.data.api.WmsGson.instance.fromJson<Map<String, Boolean>>(json, type)
        }.getOrNull()
    }

    suspend fun refreshProfileCapabilities(): Result<UserProfileData> {
        ensureSession()
        val generation = RetrofitClient.sessionSnapshot().generation
        val result = scanQuery { client -> client.getProfile() }
        result.getOrNull()?.let { profile ->
            withDataStoreFallback(Unit) {
                context.dataStore.edit {
                    if (generation != RetrofitClient.sessionSnapshot().generation) return@edit
                    if (!profile.role.isNullOrBlank()) it[KEY_ROLE] = profile.role
                    if (profile.capabilities != null) {
                        it[KEY_CAPABILITIES] = com.factory.wms.data.api.WmsGson.instance.toJson(profile.capabilities)
                    }
                }
            }
            authenticationMutex.withLock {
                val current = RetrofitClient.sessionSnapshot()
                val token = current.token
                if (current.generation == generation && token != null && current.userId == profile.id &&
                    profile.accountInstance != null) {
                    // Record continuity for the next sign-in without invalidating this profile's generation.
                    accountPartition(current.server, profile.id, token, profile.accountInstance, current.accountScope)
                }
            }
        }
        return result
    }

    suspend fun login(username: String, password: String, baseUrl: String): Result<LoginData> {
        return try {
            val normalizedUrl = RetrofitClient.normalizeAndValidateServerUrl(baseUrl)
            if (normalizedUrl.isBlank()) {
                return Result.failure(IllegalArgumentException("请填写服务器地址"))
            }
            RetrofitClient.setBaseUrl(normalizedUrl)
            val response = api.login(LoginRequest(username, password))
            if (response.isSuccessful) {
                val envelope = response.body()
                if (envelope != null && envelope.isOk() && envelope.data != null) {
                    saveLoginInfo(
                        envelope.data.token,
                        normalizedUrl,
                        envelope.data.user.username,
                        envelope.data.user.role ?: "",
                        envelope.data.user.id,
                        envelope.data.capabilities,
                        envelope.data.user.accountInstance
                    )
                    Result.success(envelope.data)
                } else {
                    Result.failure(Exception(envelope?.displayMessage() ?: "登录失败"))
                }
            } else {
                val errorMsg = try {
                    val errorBody = response.errorBody()?.string()
                    com.factory.wms.data.api.WmsGson.instance.fromJson(errorBody, ApiEnvelope::class.java)?.displayMessage()
                } catch (_: Exception) { null }
                Result.failure(Exception(errorMsg ?: "登录失败 (${response.code()})"))
            }
        } catch (e: Exception) {
            Result.failure(networkFailure(e, "网络连接失败"))
        }
    }

    suspend fun searchMaterial(keyword: String, warehouseCode: String? = null): Result<List<MaterialDto>> {
        return searchMaterialMatches(keyword, warehouseCode).map { it.items }
    }

    internal suspend fun searchMaterialMatches(keyword: String, warehouseCode: String? = null) =
        materialMatches { api.searchMaterial(keyword, warehouseCode) }

    /**
     * AI-MOB-STOCK-F01：库存列表查询（分页，复用既有 `/api/mobile/stock/query`）。
     *
     * - [warehouse] 必填（仓库名或编码）。缺失时服务端 400「请选择仓库」，
     *   调用方（ViewModel）须在选仓后再调用，不得传空串探测全量。
     * - 返回仓库级账面库存分页数据；调用方按 total_pages 翻页（R1）。
     * - 走 safeCall：服务端业务提示（如"请选择仓库"）原样透传，不被
     *   覆盖为"网络错误"（BUG-2026-09-10-011）。
     */
    /** AI-MOB-STOCK-F02：sort / stock_filter 透传，null 时服务端维持原行为。 */
    suspend fun queryStockPage(
        warehouse: String,
        keyword: String? = null,
        page: Int = 1,
        pageSize: Int = 20,
        sort: String? = null,
        stockFilter: String? = null
    ): Result<StockQueryPageData> {
        return safeCall {
            val api = this.api
            retryGatewayRead {
                api.stockQuery(
                    warehouse = warehouse,
                    keyword = keyword?.takeIf { it.isNotBlank() },
                    page = page,
                    pageSize = pageSize,
                    sort = sort?.takeIf { it.isNotBlank() },
                    stockFilter = stockFilter?.takeIf { it.isNotBlank() }
                )
            }
        }
    }

    // ── 首页概览下钻（AI-MOB-DRILLDOWN-01）──
    // 三个接口后端早已提供（native_api.py），手机端此前未接入。

    /**
     * 库存告警清单：仓库级库存 <= 安全库存的物料（含低于最低库存的），按缺口从小到大排序
     * （缺口最小的排前面——最接近达标的先补，性价比最高）。
     * [warehouseId] 必填（AGENTS.md 多仓隔离）；库存预警未启用时后端返回
     * 空列表 + 提示，不是错误。
     */
    suspend fun getAlertList(
        warehouseId: String,
        page: Int = 1,
        pageSize: Int = 20
    ): Result<AlertListData> {
        var notice: String? = null
        return safeCall(onSuccessEnvelope = { envelope ->
            notice = (envelope.message ?: envelope.msg)?.let { ApiEnvelope.sanitizeMessage(it) }
                ?.takeIf { it.isNotBlank() && it != "操作成功" }
        }) {
            api.getAlertList(warehouseId = warehouseId, page = page, pageSize = pageSize)
        }.map { it.copy(notice = notice) }
    }

    /**
     * 入库单列表。[status] 传 "pending"/"completed"，留空为全部。
     * [warehouseId] 必填，服务端按仓库隔离（跨仓不可见）。
     */
    suspend fun getOverviewOrder(inbound: Boolean, id: Int, warehouseId: String): Result<ReceiptOrderDetail> =
        safeCall { api.getOverviewOrder(if (inbound) "in_order" else "out_order", id, warehouseId) }

    suspend fun getInOrderList(
        warehouseId: String,
        status: String? = null,
        keyword: String? = null,
        page: Int = 1,
        pageSize: Int = 20
    ): Result<MobileOrderListData> {
        return safeCall {
            api.getInOrderList(
                warehouseId = warehouseId,
                status = status?.takeIf { it.isNotBlank() },
                keyword = keyword?.takeIf { it.isNotBlank() },
                page = page,
                pageSize = pageSize
            )
        }
    }

    /** 出库单列表。参数语义同 [getInOrderList]。 */
    suspend fun getOutOrderList(
        warehouseId: String,
        status: String? = null,
        keyword: String? = null,
        page: Int = 1,
        pageSize: Int = 20
    ): Result<MobileOrderListData> {
        return safeCall {
            api.getOutOrderList(
                warehouseId = warehouseId,
                status = status?.takeIf { it.isNotBlank() },
                keyword = keyword?.takeIf { it.isNotBlank() },
                page = page,
                pageSize = pageSize
            )
        }
    }

    suspend fun getMaterialInfo(code: String, warehouseCode: String? = null, checkId: Long? = null): Result<MaterialDto> {
        val session = RetrofitClient.sessionSnapshot()
        // Legacy cache rows have no ownership. Leave them untouched and never reuse them.
        val cacheKey = if (session.ownerServer != null && session.userId != null && !session.token.isNullOrBlank()) {
            val identity = com.factory.wms.data.api.WmsGson.instance.toJson(listOf(session.ownerServer, session.userId, warehouseCode?.trim(), code))
            "scoped:" + java.security.MessageDigest.getInstance("SHA-256")
                .digest(identity.toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it) }
        } else null
        return try {
            // 网络优先：查库存要求实时准确，先请求后端（已选仓库时按仓库级口径），成功后再回写本地缓存
            val response = retryGatewayRead {
                RetrofitClient.apiServiceFor(session).materialInfo(code, warehouseCode, checkId)
            }
            val result = handleResponse<MaterialDto>(response)
            result.fold(
                onSuccess = { dto ->
                    // 成功后更新缓存（本地库不可用时跳过，不影响主流程）
                    if (cacheKey != null && session.generation == RetrofitClient.sessionSnapshot().generation)
                        safeCache { materialDao?.insert(dto.toEntity().copy(code = cacheKey)) }
                },
                onFailure = { }
            )
            result
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (e: IOException) {
            // 网络不可用时，回退到 Room 本地缓存
            val cached = try {
                if (cacheKey != null && session.generation == RetrofitClient.sessionSnapshot().generation)
                    materialDao?.getByCode(cacheKey) else null
            } catch (cancelled: CancellationException) { throw cancelled
            } catch (_: Exception) { null }
            if (cached != null) {
                // AI-MOB-OFFLINE-HINT-01：标记为缓存数据并带上写入时间。
                // 不给标记的话，UI 无法区分"实时库存 5"与"三天前的 5"，
                // 用户看到数字就出库 —— 这是业务风险，不是体验问题。
                Result.success(
                    cached.toDto().copy(
                        code = code,
                        fromCache = true,
                        cachedAtMillis = cached.lastSyncTime
                    )
                )
            } else {
                Result.failure(e)
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    /** 本地缓存写入统一入口：失败只记日志，绝不影响网络主流程。 */
    private suspend fun safeCache(block: suspend () -> Unit) {
        try {
            block()
        } catch (cancelled: CancellationException) { throw cancelled
        } catch (e: Exception) {
            android.util.Log.w("WmsRepo", "本地缓存写入失败（已忽略）: ${e.message}")
        }
    }

    private suspend fun logOperation(
        operationType: String,
        orderNo: String?,
        materialCode: String,
        quantity: Double
    ) {
        safeCache {
            operationLogDao?.insert(
                OperationLogEntity(
                    operationType = operationType,
                    orderNo = orderNo,
                    materialCode = materialCode,
                    quantity = quantity
                )
            )
            operationLogDao?.trimToRecent()
        }
    }


    private fun nativeWritePrefix(session: RetrofitClient.SessionSnapshot): String {
        check(session.ownerServer != null && session.userId != null && !session.token.isNullOrBlank()) {
            "无法核实原账号，请重新登录后重试；当前内容已保留"
        }
        val owner = com.factory.wms.data.api.WmsGson.instance.toJson(listOf(session.ownerServer, session.userId))
        val digest = java.security.MessageDigest.getInstance("SHA-256")
            .digest(owner.toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it) }
        return "native_write_${digest}_"
    }

    private fun nativeWriteKey(session: RetrofitClient.SessionSnapshot, operation: String): Preferences.Key<String> =
        stringPreferencesKey(nativeWritePrefix(session) + operation)

    suspend fun pendingNativeWrites(): List<PendingNativeWrite> {
        val session = RetrofitClient.sessionSnapshot()
        val prefix = nativeWritePrefix(session)
        return requireDataStore { context.dataStore.data.first() }.asMap().filterKeys {
            it.name.startsWith(prefix)
        }.values.map { com.factory.wms.data.api.WmsGson.instance.fromJson(it as String, PendingNativeWrite::class.java) }
            .sortedBy { it.createdAt }
    }

    private suspend fun prepareNativeWrite(session: RetrofitClient.SessionSnapshot, operation: String,
        payloadJson: String, preferredId: String?): PendingNativeWrite = nativeWriteMutex.withLock {
        val key = nativeWriteKey(session, operation)
        var intent: PendingNativeWrite? = null
        requireDataStore {
            context.dataStore.edit { preferences ->
                check(session.generation == RetrofitClient.sessionSnapshot().generation) { "账号已变化，请保留内容并重新进入本页" }
                val existing = preferences[key]?.let { com.factory.wms.data.api.WmsGson.instance.fromJson(it, PendingNativeWrite::class.java) }
                if (existing != null) {
                    check(existing.operation == operation && existing.requestId.isNotBlank() && existing.payloadJson.isNotBlank()) {
                        "原提交记录不完整，请保留内容并联系维护人员核对"
                    }
                    if (existing.payloadJson == payloadJson) intent = existing
                    else check(false) {
                        "上次提交结果待核实，原内容和请求号已保留；请在待核实提示中先核实原请求"
                    }
                }
                if (intent == null) {
                    intent = PendingNativeWrite(operation, preferredId ?: newRequestId(), payloadJson)
                    preferences[key] = com.factory.wms.data.api.WmsGson.instance.toJson(intent)
                }
            }
        }
        nativeWriteChanges.value++
        checkNotNull(intent)
    }

    private suspend fun finishNativeWrite(session: RetrofitClient.SessionSnapshot, intent: PendingNativeWrite,
        responseJson: String? = null) = nativeWriteMutex.withLock {
        val key = nativeWriteKey(session, intent.operation)
        requireDataStore {
            context.dataStore.edit { preferences ->
                val current = preferences[key]?.let { com.factory.wms.data.api.WmsGson.instance.fromJson(it, PendingNativeWrite::class.java) }
                if (current?.requestId == intent.requestId) {
                    if (responseJson == null) preferences.remove(key)
                    else preferences[key] = com.factory.wms.data.api.WmsGson.instance.toJson(intent.copy(responseJson = responseJson))
                }
            }
        }
        nativeWriteChanges.value++
    }

    private suspend inline fun <reified T> nativeWrite(operation: String, payload: Any,
        preferredId: String? = null,
        keepSuccessReceipt: Boolean = true,
        crossinline call: suspend (RetrofitClient.SessionSnapshot, String, String) -> Result<T>): Result<T> {
        val gate = com.factory.wms.update.businessUpdateGate
        if (!gate.awaitAndEnterBusiness()) return Result.failure(BusinessException("正在安装更新，请稍后重试；当前内容已保留"))
        try {
            ensureSession()
            val session = RetrofitClient.sessionSnapshot()
            val intent = prepareNativeWrite(session, operation, com.factory.wms.data.api.WmsGson.instance.toJson(payload), preferredId)
            val result = call(session, intent.requestId, intent.payloadJson)
            kotlinx.coroutines.currentCoroutineContext().ensureActive()
            check(session.generation == RetrofitClient.sessionSnapshot().generation) { "账号已变化，原请求已保留，请用原账号核实" }
            if (result.isSuccess) {
                val receipt = if (keepSuccessReceipt) com.factory.wms.data.api.WmsGson.instance.toJson(result.getOrThrow()) else null
                finishNativeWrite(session, intent, receipt)
            } else if (result.exceptionOrNull() is OfflineQueuedException ||
                (result.exceptionOrNull() as? BusinessException)?.safeToEdit == true) finishNativeWrite(session, intent)
            return result
        } catch (cancelled: CancellationException) { throw cancelled
        } catch (error: Exception) { return Result.failure(error)
        } finally { gate.leaveBusiness() }
    }

    suspend fun acknowledgeNativeWrite(operation: String, requestId: String? = null) {
        val session = RetrofitClient.sessionSnapshot()
        val intent = pendingNativeWrites().singleOrNull { it.operation == operation &&
            (requestId == null || it.requestId == requestId) && it.responseJson != null } ?: return
        try {
            finishNativeWrite(session, intent)
        } catch (cancelled: CancellationException) { throw cancelled
        } catch (error: Exception) {
            android.util.Log.w("WmsRepo", "回执已取得，结束标记未保存；原记录保留待核实", error)
        }
    }

    /** Only an explicit user action can send a stored body; login and startup never replay it. */
    suspend fun verifyPendingNativeWrite(requestId: String): Result<String> = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
        val gate = com.factory.wms.update.businessUpdateGate
        if (!gate.enterBusiness()) return@withContext Result.failure(BusinessException("正在安装更新，请稍后核实"))
        try {
            val session = RetrofitClient.sessionSnapshot()
            val intent = pendingNativeWrites().singleOrNull { it.requestId == requestId }
                ?: return@withContext Result.failure(BusinessException("原请求不属于当前账号，或已核实，请刷新"))
            val boundApi = RetrofitClient.apiServiceFor(session)
            val gson = com.factory.wms.data.api.WmsGson.instance
            val result: Result<Any> = when {
                intent.operation == "stocktake" -> safeCall { boundApi.submitStocktake(intent.requestId, gson.fromJson(intent.payloadJson, StocktakeRequest::class.java)) }
                intent.operation == "opening_stock" -> safeCall { boundApi.submitOpeningStock(intent.requestId, gson.fromJson(intent.payloadJson, OpeningStockRequest::class.java)) }
                intent.operation.startsWith("opening_stock_edit:") -> safeCall { boundApi.updateOpeningStock(intent.requestId, intent.operation.substringAfter(':').toInt(), gson.fromJson(intent.payloadJson, OpeningStockUpdateRequest::class.java)) }
                intent.operation == "inbound_draft" -> safeCall { boundApi.createInboundDraft(intent.requestId, gson.fromJson(intent.payloadJson, InboundDraftRequest::class.java)) }
                intent.operation.startsWith("print:") -> safeCall {
                    boundApi.createPrintJob(intent.requestId, gson.fromJson(intent.payloadJson, PrintJobRequest::class.java))
                }
                intent.operation.startsWith("voice_out_draft:") -> safeCall { boundApi.voiceOutDraft(intent.requestId, gson.fromJson(intent.payloadJson, VoiceOutDraftRequest::class.java)) }
                intent.operation == "voice_intent" -> safeCall { boundApi.voiceIntent(intent.requestId, gson.fromJson(intent.payloadJson, VoiceIntentRequest::class.java)) }
                intent.operation.startsWith("assistant_chat") -> safeCall { boundApi.assistantChat(intent.requestId, gson.fromJson(intent.payloadJson, AssistantChatRequest::class.java)) }
                else -> Result.failure(BusinessException("未知原请求类型，记录已保留，请联系维护人员核对"))
            }
            kotlinx.coroutines.currentCoroutineContext().ensureActive()
            check(session.generation == RetrofitClient.sessionSnapshot().generation) { "账号已变化，原请求已保留，请用原账号核实" }
            if (result.isSuccess) {
                val json = gson.toJson(result.getOrThrow())
                finishNativeWrite(session, intent, json)
                if (intent.operation.startsWith("print:")) {
                    return@withContext Result.success("原打印任务已入队，核对后可结束此请求")
                }
                val data = gson.fromJson(json, com.google.gson.JsonObject::class.java)
                val number = listOf("order_no", "check_no").firstNotNullOfOrNull { field ->
                    data[field]?.takeUnless { it.isJsonNull }?.asString
                }
                return@withContext Result.success("原请求已核实${number?.let { "：$it" }.orEmpty()}；返回原页再次点提交将读取原回执，不会重建")
            }
            val failure = result.exceptionOrNull() ?: IllegalStateException("核实失败")
            if ((failure as? BusinessException)?.safeToEdit == true) finishNativeWrite(session, intent)
            Result.failure(failure)
        } catch (cancelled: CancellationException) { throw cancelled
        } catch (error: Exception) { Result.failure(error)
        } finally { gate.leaveBusiness() }
    }

    suspend fun submitInbound(
        request: InboundRequest,
        requestId: String = newRequestId(),
        decimalConfirmation: String? = null
    ): Result<SubmitResult> {
        val delivery = SubmissionDelivery()
        return submitWithOfflineFallback(
            operationType = PendingOperationEntity.TYPE_INBOUND,
            payload = request,
            warehouseCode = request.warehouseCode ?: request.warehouse,
            lineCount = request.lines.size,
            label = "入库",
            requestId = requestId, delivery = delivery
        ) { api, requestId -> api.submitInbound(requestId, request, delivery, decimalConfirmation) }
    }

    suspend fun submitOutbound(
        request: OutboundRequest,
        requestId: String = newRequestId(),
        replay: Boolean = false,
        decimalConfirmation: String? = null
    ): Result<SubmitResult> {
        val delivery = SubmissionDelivery()
        return submitWithOfflineFallback(
            operationType = PendingOperationEntity.TYPE_OUTBOUND,
            payload = request,
            warehouseCode = request.warehouseCode ?: request.warehouse,
            lineCount = request.lines.size,
            label = "出库",
            requestId = requestId, delivery = delivery
        ) { api, requestId ->
            // A previously dispatched key may already have deducted this stock. Its replay
            // must reach the server's idempotency receipt even if today's balance is lower.
            if (!replay && !delivery.mayHaveReachedServer) {
                handleResponse<OutboundPreflightResult>(api.preflightOutbound(request)).getOrThrow()
            }
            if (decimalConfirmation.isNullOrBlank()) {
                api.submitOutbound(requestId, request, delivery)
            } else {
                api.submitOutbound(requestId, request, delivery, decimalConfirmation)
            }
        }
    }

    suspend fun getOutboundQrConfig(): Result<OutboundQrConfigDto> {
        ensureSession()
        return safeCall {
            api.getOutboundQrConfig()
        }
    }

    suspend fun createOutboundQrDraft(
        request: OutboundRequest,
        requestId: String = newRequestId(),
        decimalConfirmation: String? = null
    ): Result<OutboundQrDraftResult> {
        ensureSession()
        return safeCall {
            api.createOutboundQrDraft(requestId, request, decimalConfirmation)
        }
    }

    suspend fun getOutboundQrStatus(orderId: Long): Result<OutboundQrStatusResult> {
        ensureSession()
        return safeCall {
            api.getOutboundQrStatus(orderId)
        }
    }

    suspend fun refreshOutboundQr(orderId: Long): Result<OutboundQrDraftResult> {
        ensureSession()
        return safeCall {
            api.refreshOutboundQr(orderId)
        }
    }

    suspend fun cancelOutboundQr(orderId: Long): Result<OutboundQrCancelResult> {
        ensureSession()
        return safeCall {
            api.cancelOutboundQr(orderId)
        }
    }

    suspend fun submitStocktake(
        request: StocktakeRequest,
        requestId: String? = null,
        decimalConfirmation: String? = null
    ): Result<SubmitResult> =
        nativeWrite("stocktake", request, requestId) { session, id, json ->
            val frozen = com.factory.wms.data.api.WmsGson.instance.fromJson(json, StocktakeRequest::class.java)
            val delivery = SubmissionDelivery()
            submitWithOfflineFallback(PendingOperationEntity.TYPE_STOCKTAKE, frozen,
                frozen.warehouseCode ?: frozen.warehouse, frozen.lines.size, "盘点", id, session, delivery) { api, key ->
                api.submitStocktake(key, frozen, delivery, decimalConfirmation)
            }
        }

    /**
     * AI-MOB-OFFLINE-01：提交统一入口——**网络类失败自动落离线队列**。
     *
     * ## 为什么这样分流（关键业务判断）
     *
     * - **业务类失败**（[BusinessException]，服务端 4xx 且带明确中文原因，如
     *   "请选择仓库""库存不足"）：立即把失败返回给用户。这类错误重试无意义，
     *   若入队会把**确定失败**伪装成"已暂存"，用户以为提交成功、实际永远不会成功——
     *   比丢数据更危险。
     * - **网络类失败**（连接失败/超时/IO）：入队暂存，联网后自动补传。
     *   这是本任务要解决的场景（仓库弱网/地下室）。
     *
     * ## 幂等
     *
     * 无论走在线还是离线，**同一次用户提交复用同一个 requestId**：在线成功即完成；
     * 在线失败转离线后补传时携带同一 requestId，后端 `mobile_api_idempotent` 保证
     * 服务端最多生效一次。用户在弱网下反复点提交也不会产生重复单据。
     *
     * ## 仓库必填（AGENTS.md 第二节）
     *
     * [warehouseCode] 为空时**拒绝入队**并返回明确错误——断网不得回退默认仓，
     * 否则补传会把货记到错误仓库。
     */
    private suspend fun submitWithOfflineFallback(
        operationType: String,
        payload: Any,
        warehouseCode: String?,
        lineCount: Int,
        label: String,
        requestId: String = newRequestId(),
        boundSession: RetrofitClient.SessionSnapshot? = null,
        delivery: SubmissionDelivery,
        call: suspend (WmsApiService, String) -> Response<ApiEnvelope<SubmitResult>>
    ): Result<SubmitResult> {
        // 原始请求、出库预检及失败暂存共用同一身份快照，不能在挂起后借用新账号。
        val updateGate = com.factory.wms.update.businessUpdateGate
        if (!updateGate.awaitAndEnterBusiness()) return Result.failure(BusinessException("正在安装更新，请稍后重试；当前内容已保留"))
        try {
        val session = boundSession ?: RetrofitClient.sessionSnapshot()
        return try {
            syncReceipts.track(session, requestId, delivery)
            val submitApi = RetrofitClient.apiServiceFor(session)
            val response = try {
                call(submitApi, requestId)
            } catch (invalid: com.google.gson.JsonParseException) {
                if (!delivery.mayHaveReachedServer) throw invalid
                throw IOException("服务器回执不完整，请用原请求核对", invalid)
            }
            if (operationType != PendingOperationEntity.TYPE_STOCKTAKE &&
                (response.code() >= 500 || response.code() == 429)) {
                throw IOException("服务端暂时不可用 (${response.code()})")
            }
            val envelope = response.body()
            if (response.isSuccessful && envelope?.isOk() == true) {
                val number = if (operationType == PendingOperationEntity.TYPE_STOCKTAKE)
                    envelope.data?.check_no else envelope.data?.order_no
                if (number.isNullOrBlank()) throw IOException("服务器回执缺少单号，请用原请求核对")
            }
            val result = handleResponse<SubmitResult>(response)
            result.fold(
                onSuccess = { submitResult ->
                    syncReceipts.clearDispatch(session, requestId)
                    recordOperationLog(operationType, submitResult, payload)
                },
                onFailure = { error ->
                    if (error is BusinessException && error.safeToEdit) syncReceipts.clearDispatch(session, requestId)
                }
            )
            result
        } catch (e: CancellationException) {
            throw e
        } catch (e: BusinessException) {
            // 业务拒绝：不回退队列，原样交给 UI 展示服务端原因
            Result.failure(e)
        } catch (e: IOException) {
            // 网络类失败：尝试入队暂存
            // BUG-2026-09-13-023：本地库不可用时 offlineQueue 为 null（降级为无离线能力），
            // 此时按"暂存失败"处理，明确告知用户数据未保住，绝不能谎报已暂存。
            val queue = offlineQueue
            val queued = queue != null && queue.enqueue(
                requestId = requestId,
                operationType = operationType,
                payload = payload,
                warehouseCode = warehouseCode,
                summary = if (delivery.mayHaveReachedServer) AWAITING_RECEIPT else "$label $lineCount 项",
                session = session
            )
            if (queued) {
                Result.failure(if (delivery.mayHaveReachedServer) OfflineQueuedException(label, true)
                    else OfflineQueuedException(label))
            } else {
                // BUG-2026-09-12-009：暂存**确实失败**（写库异常或参数不合法）。
                // 此时必须说清"数据没保住"，让用户决定重扫或换网络重试；
                // 绝不能沿用 OfflineQueuedException 的"已暂存"措辞，那是谎报。
                // 也不再统一叫"网络错误"——原因可能是本地存储异常，写网络会误导排查方向。
                Result.failure(
                    Exception(if (delivery.mayHaveReachedServer)
                        "本地暂存未成功，服务器结果待核对，请勿重新开单；保留本页用原请求重试"
                    else "本次未过账且未保存（本地暂存未成功），请保留本页重试")
                )
            }
        } catch (e: Exception) {
            Result.failure(e)
        }
        } finally { updateGate.leaveBusiness() }
    }

    /** 按作业类型写入本地操作日志（在线成功路径；离线补传成功由队列侧不再重复记）。 */
    private suspend fun recordOperationLog(
        operationType: String,
        submitResult: SubmitResult,
        payload: Any
    ) {
        runCatching {
            when (payload) {
                is InboundRequest -> payload.lines.forEach { line ->
                    operationLogDao?.insert(
                        OperationLogEntity(
                            operationType = operationType,
                            orderNo = submitResult.order_no,
                            materialCode = line.material_code,
                            quantity = line.quantity
                        )
                    )
                }

                is OutboundRequest -> payload.lines.forEach { line ->
                    operationLogDao?.insert(
                        OperationLogEntity(
                            operationType = operationType,
                            orderNo = submitResult.order_no,
                            materialCode = line.material_code,
                            quantity = line.quantity
                        )
                    )
                }

                is StocktakeRequest -> payload.lines.forEach { line ->
                    operationLogDao?.insert(
                        OperationLogEntity(
                            operationType = operationType,
                            orderNo = submitResult.check_no,
                            materialCode = line.material_code,
                            quantity = line.actual_stock
                        )
                    )
                }
            }
            operationLogDao?.trimToRecent()
        }.onFailure {
            // 操作日志写失败不得影响已成功的业务提交
            android.util.Log.w("WmsRepository", "写操作日志失败: ${it.message}")
        }
    }

    suspend fun documentOcr(imagePart: okhttp3.MultipartBody.Part): Result<DocumentOcrResult> {
        return safeCall {
            api.documentOcr(imagePart)
        }
    }

    /**
     * FEATURE-2026-10-08-EXCEL：单据图片 OCR 提取结果导出 Excel。
     * 下载二进制流写入应用外部文件目录，返回 (绝对路径, 文件名)。
     * 失败时服务端可能返回 JSON 错误（Content-Type: application/json），需识别并抛出。
     */
    suspend fun documentOcrExcel(imagePart: okhttp3.MultipartBody.Part): Result<Pair<String, String>> {
        ensureSession()
        return try {
            val response = api.documentOcrExcel(imagePart)
            if (!response.isSuccessful) {
                val errBody = response.errorBody()?.string()
                throw Exception(parseApiErrorMessage(errBody) ?: "导出失败（HTTP ${response.code()}）")
            }
            val contentType = response.headers()["Content-Type"] ?: ""
            if (contentType.contains("json", ignoreCase = true)) {
                // 服务端返回了 JSON 错误而不是 xlsx 流
                val errBody = response.body()?.string()
                throw Exception(parseApiErrorMessage(errBody) ?: "未识别到单据内容")
            }
            val bytes = response.body()?.bytes()
                ?: throw Exception("服务器没有返回文件内容")
            val disp = response.headers()["Content-Disposition"] ?: ""
            val fileName = Regex("filename\\*=UTF-8''([^;]+)").find(disp)?.groupValues?.get(1)
                ?.let { java.net.URLDecoder.decode(it, "UTF-8") }
                ?: Regex("filename=\"?([^\"]+)\"?").find(disp)?.groupValues?.get(1)
                ?: "单据导出_${System.currentTimeMillis()}.xlsx"
            val saved = withContext(Dispatchers.IO) {
                val dir = context.getExternalFilesDir(android.os.Environment.DIRECTORY_DOCUMENTS)
                    ?: context.filesDir
                if (!dir.exists()) dir.mkdirs()
                val safeName = fileName.replace(Regex("[\\/:*?\"<>|]"), "_")
                val outFile = java.io.File(dir, safeName)
                java.io.FileOutputStream(outFile).use { it.write(bytes) }
                // MEDIA_SCANNER：让文件管理器立即可见
                android.media.MediaScannerConnection.scanFile(
                    context, arrayOf(outFile.absolutePath), arrayOf(
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                    ), null
                )
                Pair(outFile.absolutePath, safeName)
            }
            Result.success(saved)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    private fun parseApiErrorMessage(body: String?): String? {
        if (body.isNullOrBlank()) return null
        return try {
            val json = org.json.JSONObject(body)
            json.optString("msg").ifBlank { json.optString("message") }.ifBlank { null }
        } catch (e: Exception) {
            null
        }
    }

    suspend fun recognizeMaterial(imagePart: okhttp3.MultipartBody.Part): Result<RecognizeMaterialResult> {
        return safeCall {
            api.recognizeMaterial(imagePart)
        }
    }

    suspend fun getLocationOptions(warehouseCode: String): Result<LocationOptions> {
        return try {
            val first = scanQuery { client -> client.getLocationOptions(warehouseCode, 1) }.getOrThrow()
            check(first.enabled != null && first.totalPages != null) { "库位配置响应不完整" }
            val expectedTotalPages = first.totalPages
            check(expectedTotalPages >= 0) { "库位分页数异常" }
            if (first.enabled == false || expectedTotalPages == 0) {
                return Result.success(first.copy(items = first.items.orEmpty().distinct()))
            }
            val items = mutableListOf<String>()
            items.addAll(first.items.orEmpty())
            var defaultLocation = first.defaultLocation?.takeIf { it.isNotBlank() }
            var last = first
            for (page in 2..expectedTotalPages) {
                last = scanQuery { client -> client.getLocationOptions(warehouseCode, page) }.getOrThrow()
                check(last.enabled != null && last.totalPages != null) { "库位配置响应不完整" }
                check(last.totalPages <= expectedTotalPages) { "库位分页总数在拉取期间增加，请重试获取完整库位列表" }
                if (defaultLocation == null && !last.defaultLocation.isNullOrBlank()) {
                    defaultLocation = last.defaultLocation
                }
                val pageItems = last.items.orEmpty()
                check(pageItems.isNotEmpty() || page == expectedTotalPages) {
                    "库位列表在拉取期间发生变化（第 $page 页为空），请重试获取完整库位列表"
                }
                items.addAll(pageItems)
            }
            Result.success(
                last.copy(
                    items = items.distinct(),
                    defaultLocation = defaultLocation ?: last.defaultLocation
                )
            )
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (e: Exception) {
            Result.failure(e)
        }
    }

    suspend fun getWarehouses(): Result<List<WarehouseDto>> {
        // BUG-2026-09-14-026：补齐会话兜底，与 getDepartments / getEmployees 对齐。
        // 本方法在冷启动首页（HomeViewModel.init → loadDashboard）即可能被调用，
        // 早于 AuthViewModel 的异步会话还原。缺此调用时首个请求可能不带 baseUrl/token：
        // baseUrl 为空会抛「服务器地址未配置」，token 缺失会让 401 拦截器误触发强制登出。
        // ensureSession 幂等，且 safeCall 全程兜底，重复调用零开销。
        ensureSession()
        return scanQuery { client -> client.getWarehouses() }
            .fold(
                onSuccess = { data -> Result.success(data.items) },
                onFailure = { Result.failure(it) }
            )
    }

    /** 2026-09-12 领料部门下拉：启用部门列表 */
    suspend fun getDepartments(): Result<List<DepartmentDto>> {
        ensureSession()
        return scanQuery { client -> client.getDepartments() }
            .fold(
                onSuccess = { data -> Result.success(data.items) },
                onFailure = { Result.failure(it) }
            )
    }

    /** 2026-09-12 领料人下拉：员工列表，可选按部门过滤（选部门后联动） */
    suspend fun getEmployees(departmentId: Long? = null): Result<List<EmployeeDto>> {
        ensureSession()
        return scanQuery { client -> client.getEmployees(departmentId) }
            .fold(
                onSuccess = { data -> Result.success(data.items) },
                onFailure = { Result.failure(it) }
            )
    }

    /** BUG-2026-09-18-008 入库供应商下拉（写入 InOrder.supplier_id，供日报供应商列归集） */
    suspend fun getSuppliers(): Result<List<SupplierDto>> {
        ensureSession()
        return scanQuery { client -> client.getSuppliers() }
            .fold(
                onSuccess = { data -> Result.success(data.items) },
                onFailure = { Result.failure(it) }
            )
    }

    /** INV-BATCH-001-E：拉取某仓库进行中盘点单（盘点提交前必须先选单）。 */
    suspend fun loadPendingCheckOrders(warehouseCode: String): Result<List<CheckOrderDto>> {
        ensureSession()
        return scanQuery { client -> client.listPendingCheckOrders(warehouseCode) }
            .fold(
                onSuccess = { data -> Result.success(data.orders) },
                onFailure = { Result.failure(it) }
            )
    }

    /**
     * AI-MOB-CHECK-F01：盘点记录回查（本人提交的扫码盘点单，第 1 页）。
     *
     * 回查场景是"翻看最近几次盘点"，首屏 20 条即可满足；不逐页全量拉取，
     * 避免历史记录多时一次性拉爆（与每日报表"汇总需全集"的诉求不同，
     * BUG-2026-08-28-002 的逐页合并策略不适用于此）。
     */
    suspend fun loadStocktakeRecords(
        warehouse: String? = null,
        status: String? = null,
        page: Int = 1,
        pageSize: Int = 20
    ): Result<StocktakeRecordListData> {
        ensureSession()
        return safeCall { api.listStocktakeRecords(warehouse, status, page, pageSize) }
            .fold(
                onSuccess = { data -> Result.success(data) },
                onFailure = { Result.failure(it) }
            )
    }

    /** AI-APP-FIX-505：盘点记录差异明细下钻（仅本人记录，差异行已排前）。 */
    suspend fun loadStocktakeRecordDetail(id: Long): Result<StocktakeRecordDetailData> {
        ensureSession()
        return safeCall { api.getStocktakeRecordDetail(id) }
            .fold(
                onSuccess = { data -> Result.success(data) },
                onFailure = { Result.failure(it) }
            )
    }

    internal suspend fun loadSyncReceiptDetail(
        session: RetrofitClient.SessionSnapshot, receipt: SyncReceipt
    ): Result<ReceiptOrderDetail> = try {
        val client = RetrofitClient.apiServiceFor(session)
        val number = receipt.number
        val detail = if (receipt.type == PendingOperationEntity.TYPE_STOCKTAKE) {
            // Older stocktake responses contain a scan number and a batch ID, not a scan row ID.
            var page = 1
            var id: Long?
            do {
                val rows = handleResponse(client.findReceiptScans(receipt.warehouse, number, page)).getOrThrow()
                id = rows.items.firstOrNull { it.checkNo == number }?.id
                page++
            } while (id == null && page <= rows.totalPages)
            val scan = handleResponse(client.getStocktakeRecordDetail(id ?: throw BusinessException("未找到这张扫码记录"))).getOrThrow()
            ReceiptOrderDetail(scan.checkNo, scan.warehouse, scan.date, null, scan.status,
                scan.items.map { ReceiptOrderLine(it.materialCode, it.materialName, it.spec, it.actualStock, it.unit) })
        } else {
            val kind = when (receipt.type) {
                PendingOperationEntity.TYPE_INBOUND -> "in_order"
                PendingOperationEntity.TYPE_OUTBOUND -> "out_order"
                else -> throw BusinessException("不支持此作业类型")
            }
            var id = receipt.documentId
            var page = 1
            while (id == null) {
                val rows = handleResponse(client.findReceiptOrders(kind, receipt.warehouse, number, page)).getOrThrow()
                id = rows.items.firstOrNull { it.orderNo == number }?.id
                if (++page > rows.totalPages) break
            }
            handleResponse(client.getReceiptOrder(kind, id ?: throw BusinessException("未找到这张单据"), receipt.warehouse)).getOrThrow()
        }
        if (detail.number != number) throw BusinessException("单号与回执不一致，请重新核对")
        Result.success(detail)
    } catch (error: CancellationException) {
        throw error
    } catch (error: Exception) {
        Result.failure(error)
    }

    /** 合同编号模糊搜索（出库选填合同字段快速匹配）。 */
    suspend fun searchContracts(keyword: String): Result<List<ContractDto>> {
        ensureSession()
        return safeCall { api.searchContracts(keyword) }
            .fold(
                onSuccess = { data -> Result.success(data.items) },
                onFailure = { Result.failure(it) }
            )
    }

    /**
     * 每日明细报表：type=purchase_in / requisition，date 为 yyyy-MM-dd，null 表示今天。
     * warehouseId 必传：仓库 id 字符串或 "all"（全部仓库汇总），禁止漏传（AUD-001b）。
     */
    suspend fun getDailyReport(
        type: String,
        date: String? = null,
        warehouseId: String
    ): Result<DailyReportData> {
        if (warehouseId.isBlank()) {
            return Result.failure(IllegalArgumentException("请选择仓库"))
        }
        ensureSession()
        // BUG-2026-08-28-002：明细行按 page_size 条/页分页返回，仅取第 1 页时，
        // 当日明细超过一页则后续明细永远不可见（汇总统计基于全集，表现为
        // "58 明细只能看到 20 条"）。逐页拉取并合并全部明细。
        //
        // BUG-2026-09-10-011：改用 safeCall，服务端业务提示（如日期/仓库参数非法）
        // 原样透传给页面，不再被"网络错误"覆盖。
        val first = safeCall { api.dailyReportDetail(type, date, warehouseId.trim(), page = 1, pageSize = 20) }
            .getOrElse { return Result.failure(it) }
        if (first.totalPages <= 1) {
            return Result.success(first)
        }
        val allItems = first.items.toMutableList()
        for (page in 2..first.totalPages) {
            val data = safeCall {
                api.dailyReportDetail(type, date, warehouseId.trim(), page = page, pageSize = 20)
            }.getOrElse { return Result.failure(it) }
            allItems.addAll(data.items)
        }
        return Result.success(first.copy(items = allItems, page = 1))
    }

    /**
     * 库存日报（AI-MOB-RPT-F02）：按仓库分页拉取当天各物料结存明细（只读）。
     *
     * warehouseId 必传（仓库必填，AGENTS.md §二）。与 getDailyReport 的
     * 「逐页合并全集」不同：库存日报明细可能上千行，页面边滚边出（loadMore
     * 驱动翻页），故此处只拉单页、由 ViewModel 持有分页状态。summary 由服务端
     * 按过滤后全集计算、每页都带（R1 汇总与分页解耦），首页取值即可。
     * 走 safeCall：服务端业务提示（如"请选择仓库"）原样透传，不被"网络错误"覆盖。
     *
     * AI-MOB-RPT-F03：date 传历史日期（yyyy-MM-dd）时服务端回推当天收市结存；
     * null 按今天。明细服务端已过滤为结存 > 0（用户口径：只显示有库存物料）。
     */
    suspend fun getStockDailyReport(
        warehouseId: String,
        keyword: String? = null,
        sort: String = "code_asc",
        page: Int = 1,
        pageSize: Int = 20,
        date: String? = null
    ): Result<StockDailyReportData> {
        ensureSession()
        return safeCall {
            api.stockDailyReport(
                warehouseId = warehouseId,
                keyword = keyword?.takeIf { it.isNotBlank() },
                sort = sort,
                page = page,
                pageSize = pageSize,
                date = date?.takeIf { it.isNotBlank() }
            )
        }
    }

    /**
     * 出入库明细（AI-MOB-RPT-F01 收尾：Android 消费页）：按仓库分页拉取
     * 指定日期范围内的出入库流水明细（只读，零写操作）。
     *
     * warehouseId 必传（仓库必填，AGENTS.md §二）；startDate/endDate 为
     * yyyy-MM-dd，null 时服务端按今天；direction 方向过滤 in/out/all；
     * summary 由服务端按过滤后全集计算、每页都带（R1 汇总与分页解耦）。
     * 与 getStockDailyReport 同模式：只拉单页，分页状态由 ViewModel 持有；
     * 走 safeCall，服务端业务提示（如"end_date 不能晚于今天"）原样透传。
     */
    suspend fun getInOutDetailReport(
        warehouseId: String,
        startDate: String? = null,
        endDate: String? = null,
        direction: String = "all",
        keyword: String? = null,
        sort: String = "time_desc",
        page: Int = 1,
        pageSize: Int = 20
    ): Result<InOutDetailReportData> {
        ensureSession()
        return safeCall {
            api.inOutDetailReport(
                warehouseId = warehouseId,
                startDate = startDate?.takeIf { it.isNotBlank() },
                endDate = endDate?.takeIf { it.isNotBlank() },
                direction = direction,
                keyword = keyword?.takeIf { it.isNotBlank() },
                sort = sort,
                page = page,
                pageSize = pageSize
            )
        }
    }

    /**
     * 库存台账（AI-MOB-LDG-F01）：按单一物料查看库存流水账（只读，零写操作）。
     *
     * - [warehouseId] 必传（仓库必填，AGENTS.md §二）；[materialCode] 必传且为
     *   精确编码（单一物料口径，AI-OS-LD-001；调用方先经 searchMaterial 选定）。
     * - [startDate]/[endDate]（yyyy-MM-dd）null 时服务端按 全部流水/今天
     *   （用户决策默认口径）；空串一律转 null，不发给服务端。
     * - summary（期初/入/出/期末）由服务端按过滤后全集计算、每页都带
     *   （R1 汇总与分页解耦）；只拉单页，分页状态由 ViewModel 持有。
     * - 走 safeCall，服务端业务提示（如"物料不存在"）原样透传。
     */
    suspend fun getStockLedgerReport(
        warehouseId: String,
        materialCode: String,
        startDate: String? = null,
        endDate: String? = null,
        page: Int = 1,
        pageSize: Int = 20
    ): Result<StockLedgerReportData> {
        ensureSession()
        return safeCall {
            api.stockLedgerReport(
                warehouseId = warehouseId,
                materialCode = materialCode,
                startDate = startDate?.takeIf { it.isNotBlank() },
                endDate = endDate?.takeIf { it.isNotBlank() },
                page = page,
                pageSize = pageSize
            )
        }
    }

    /**
     * 已建账明细列表（P1-C），带标准分页。
     *
     * 返回 [OpeningStockListData] 而非裸 List——列表页需要 total/total_pages
     * 才能翻页，需要 built_total/built_quantity 才能显示本仓建账概览。
     * （R1：这两个汇总由后端按仓库全集算，不随分页缩小。）
     */
    suspend fun getOpeningStockPage(
        warehouseId: Int? = null,
        keyword: String? = null,
        page: Int = 1,
        pageSize: Int = 20
    ): Result<OpeningStockListData> {
        return safeCall {
            api.getOpeningStock(
                warehouseId = warehouseId,
                keyword = keyword?.takeIf { it.isNotBlank() },
                page = page,
                pageSize = pageSize
            )
        }
    }

    /**
     * 兼容旧调用方：只要 items 的场景（如建账后回显）继续用这个。
     * 新列表页请用 [getOpeningStockPage]。
     */
    suspend fun getOpeningStock(warehouseId: Int? = null, keyword: String? = null): Result<List<OpeningStockDto>> {
        return getOpeningStockPage(warehouseId = warehouseId, keyword = keyword)
            .fold(
                onSuccess = { data -> Result.success(data.items) },
                onFailure = { Result.failure(it) }
            )
    }

    /**
     * 编辑已建账明细（P1-C）：按差额调整数量/单价。
     *
     * 走 safeCall 统一错误映射 + 幂等键，避免网络重试重复调整。
     */
    suspend fun updateOpeningStock(
        lineId: Int,
        request: OpeningStockUpdateRequest,
        decimalConfirmation: String? = null
    ): Result<OpeningStockUpdateResult> {
        return nativeWrite("opening_stock_edit:$lineId", request) { session, id, json ->
            safeCall { RetrofitClient.apiServiceFor(session).updateOpeningStock(id, lineId,
                com.factory.wms.data.api.WmsGson.instance.fromJson(json, OpeningStockUpdateRequest::class.java),
                decimalConfirmation) }
        }
    }

    suspend fun submitOpeningStock(
        request: OpeningStockRequest,
        decimalConfirmation: String? = null
    ): Result<String> {
        return nativeWrite("opening_stock", request) { session, id, json ->
        try {
            val response = RetrofitClient.apiServiceFor(session).submitOpeningStock(
                id,
                com.factory.wms.data.api.WmsGson.instance.fromJson(json, OpeningStockRequest::class.java),
                decimalConfirmation
            )
            val result = handleResponse<SubmitResult>(response)
            result.fold(
                onSuccess = {
                    request.lines.forEachIndexed { index, line ->
                        logOperation(
                            operationType = "opening_stock",
                            orderNo = "期初-${index + 1}",
                            materialCode = line.materialCode,
                            quantity = line.quantity
                        )
                    }
                    Result.success("期初库存已保存")
                },
                onFailure = { e ->
                    Result.failure(e)
                }
            )
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (e: BusinessException) {
            Result.failure(e)
        } catch (e: Exception) {
            Result.failure(networkFailure(e, "网络错误"))
        }
        }
    }

    suspend fun createInboundDraft(
        request: InboundDraftRequest,
        decimalConfirmation: String? = null
    ): Result<InboundDraftResult> {
        return nativeWrite("inbound_draft", request) { session, id, json ->
            safeCall { RetrofitClient.apiServiceFor(session).createInboundDraft(
                id,
                com.factory.wms.data.api.WmsGson.instance.fromJson(json, InboundDraftRequest::class.java),
                decimalConfirmation
            ) }
        }
    }

    /**
     * 语音建单（领料单草稿）。
     *
     * dry_run=true 只解析匹配（消歧）；dry_run=false 用确认的物料+数量建草稿。
     * 走 safeCall 统一错误映射 + 幂等键，避免网络重试重复建单。
     */
    suspend fun createVoiceOutDraft(
        request: VoiceOutDraftRequest,
        decimalConfirmation: String? = null
    ): Result<VoiceOutDraftResult> {
        return nativeWrite("voice_out_draft:${request.dryRun}", request) { session, id, json ->
            safeCall {
                val payload = com.factory.wms.data.api.WmsGson.instance.fromJson(json, VoiceOutDraftRequest::class.java)
                if (decimalConfirmation.isNullOrBlank()) {
                    RetrofitClient.apiServiceFor(session).voiceOutDraft(id, payload)
                } else {
                    RetrofitClient.apiServiceFor(session).voiceOutDraft(id, payload, decimalConfirmation)
                }
            }
        }
    }

    /**
     * AI-VOICE-INTENT-001：语音意图理解。失败/超时由调用方按
     * fallback（本地 contains）处理，不在此重试。
     */
    suspend fun understandVoiceIntent(text: String): Result<VoiceIntentResult> {
        return nativeWrite("voice_intent", VoiceIntentRequest(text)) { session, id, json ->
            safeCall { RetrofitClient.apiServiceFor(session).voiceIntent(id, com.factory.wms.data.api.WmsGson.instance.fromJson(json, VoiceIntentRequest::class.java)) }
        }
    }

    /** AI-ASSISTANT-MOBILE-001：AI 助手对话（与 PC 同链路）。 */
    suspend fun assistantChat(
        text: String,
        image: String? = null,
        file: Pair<String, String>? = null,
        conversationId: Long? = null,
        intentScope: String = "default"
    ): Result<AssistantChatResult> {
        // AUDIT-2026-10-07-P3：冷启动竞态兜底（同 getDashboard 口径）。
        // App 启动直接进 AI 聊天页发消息时，若 session 还没还原（baseUrl 空），
        // apiService getter 会抛「服务器地址未配置」——先 ensureSession 再发。
        ensureSession()
        val payload = AssistantChatRequest(text = text, image = image, file = file?.first,
            fileName = file?.second, conversationId = conversationId)
        return nativeWrite("assistant_chat:$intentScope", payload) { session, id, json ->
            safeCall { RetrofitClient.apiServiceFor(session).assistantChat(id,
                com.factory.wms.data.api.WmsGson.instance.fromJson(json, AssistantChatRequest::class.java)) }
        }
    }

    /**
     * 首页概览。
     *
     * BUG-2026-09-10-010：新增 [warehouseId] —— null 跟随系统默认仓（旧行为），
     * "all" 为全部仓库汇总，其余为仓库 id。此前首页不带仓库参数，多仓用户
     * 只能看到默认仓的数字。
     */
    suspend fun getDashboard(warehouseId: String? = null): Result<DashboardDto> {
        ensureSession()
        return safeCall {
            val api = this.api
            retryGatewayRead { api.getDashboard(warehouseId) }
        }
    }

    // ── 物料档案（多图） ──

    internal suspend fun searchMaterialArchive(keyword: String) =
        materialMatches { api.searchMaterialArchive(keyword) }

    private suspend inline fun <reified T> materialMatches(
        block: () -> Response<ApiEnvelope<List<T>>>
    ): Result<MaterialMatches<T>> {
        var total: Int? = null
        var truncated = false
        return safeCall(onSuccessEnvelope = { envelope ->
            total = envelope.total
            truncated = envelope.truncated == true
        }, block = block).map { MaterialMatches(it, total, truncated) }
    }

    suspend fun getMaterialArchiveImages(id: Int): Result<MaterialArchiveImagesData> {
        return safeCall {
            api.getMaterialArchiveImages(id)
        }
    }

    suspend fun uploadMaterialArchiveImage(id: Int, imagePart: okhttp3.MultipartBody.Part): Result<MaterialArchiveImageDto> {
        return safeCall {
            api.uploadMaterialArchiveImage(id, imagePart)
        }
    }

    suspend fun deleteMaterialArchiveImage(imageId: Int): Result<Unit> {
        return safeCall {
            api.deleteMaterialArchiveImage(imageId)
        }
    }

    // ── 远程打印队列 ──

    /** 发送打印任务。结果未明时保留原请求，收到成功后允许另一次打印。 */
    suspend fun createPrintJob(request: PrintJobRequest): Result<Unit> {
        val operation = "print:${com.factory.wms.data.api.WmsGson.instance.toJson(request)}"
        return nativeWrite(operation, request, keepSuccessReceipt = false) { session, requestId, json ->
            safeCall {
                RetrofitClient.apiServiceFor(session).createPrintJob(
                    requestId, com.factory.wms.data.api.WmsGson.instance.fromJson(json, PrintJobRequest::class.java)
                )
            }
        }
    }

    // 仅用于扫码资料的只读接口。固定首次调用的客户端，不能用新账号重发旧查询。
    private suspend inline fun <reified T> scanQuery(
        read: (WmsApiService) -> Response<ApiEnvelope<T>>
    ): Result<T> = safeCall {
        val client = api
        retryGatewayRead { read(client) }
    }

    private suspend inline fun <T> retryGatewayRead(read: () -> Response<T>): Response<T> {
        val generation = RetrofitClient.sessionSnapshot().generation
        // 原 502 最多等待 42 秒。只有网关明确标记的计划维护再留 18 秒给服务启动。
        val waits = longArrayOf(2_000, 5_000, 12_000, 23_000, 18_000)
        var attempt = 0
        while (true) {
            val response = read()
            if (response.raw().request.method != "GET") return response
            val maintenance = response.code() == 503 && response.headers()["X-WMS-Maintenance"] == "1"
            if (!maintenance && response.code() != 502) return response
            response.errorBody()?.close()
            if (attempt >= (if (maintenance) waits.size else waits.size - 1)) {
                throw BusinessException(if (maintenance) "系统维护中，请稍后重试查询"
                    else "服务器暂时无法连接（502），请稍后重试查询")
            }
            kotlinx.coroutines.delay(waits[attempt++])
            if (generation != RetrofitClient.sessionSnapshot().generation) {
                throw BusinessException("登录状态已变化，请重新查询")
            }
        }
    }

    /**
     * 统一网络调用包装：HTTP/业务错误（已由 [handleResponse] 解出可读 msg）原样返回，
     * 只有真正的网络层异常（IOException / 超时 / 解析失败等）才标注"网络错误"。
     *
     * BUG-2026-09-10-011：收口 20 处重复的 try/catch，避免服务端 msg 被吞。
     */
    // T 必须 reified：内部要调用同为 `inline fun <reified T>` 的 handleResponse，
    // 非 reified 的 T 会报 "Cannot use 'T' as reified type parameter"（Release 编译失败）。
    private suspend inline fun <reified T> safeCall(
        onSuccessEnvelope: (ApiEnvelope<T>) -> Unit = {},
        block: () -> Response<ApiEnvelope<T>>
    ): Result<T> {
        return try {
            val response = block()
            handleResponse(response).onSuccess { response.body()?.let(onSuccessEnvelope) }
        } catch (e: CancellationException) {
            throw e
        } catch (e: BusinessException) {
            Result.failure(e)
        } catch (e: Exception) {
            Result.failure(networkFailure(e, "网络错误"))
        }
    }

    private fun networkFailure(error: Exception, label: String): Exception {
        return Exception(formatNetworkFailureMessage(error, label), error)
    }

    private inline fun <reified T> handleResponse(response: Response<ApiEnvelope<T>>): Result<T> {
        return if (response.isSuccessful) {
            val envelope = response.body()
            if (envelope != null && envelope.isOk()) {
                val data = envelope.data
                if (data != null) {
                    Result.success(data)
                } else if (T::class == Unit::class) {
                    // 仅显式声明无需 data 的接口（ApiEnvelope<Unit>）允许回填 Unit。
                    // BUG-2026-08-11-006：其他类型绝不能 `Unit as T`——reified 泛型会真实 checkcast，
                    // 抛 "kotlin.Unit cannot be cast to X"，把服务端漏发 data 的问题变成晦涩崩溃。
                    @Suppress("UNCHECKED_CAST")
                    Result.success(Unit as T)
                } else {
                    // success 但 data 缺失（旧版本服务端/代理丢 body 等异常路径）：
                    // 返回干净失败，UI 展示服务端 msg，而不是 ClassCastException 文本
                    Result.failure(BusinessException(envelope.displayMessage()))
                }
            } else {
                Result.failure(BusinessException(envelope?.displayMessage() ?: "请求失败"))
            }
        } else {
            val errorBody = try { response.errorBody()?.string() } catch (_: Exception) { null }
            val parsedEnvelope = try {
                com.factory.wms.data.api.WmsGson.instance.fromJson(errorBody, ApiEnvelope::class.java)
            } catch (_: Exception) { null }
            val reviewHeader = response.headers()["X-WMS-Decimal-Review"]
            val confirmToken = parsedEnvelope?.confirmation?.trim().orEmpty()
            if (response.code() == 409 && reviewHeader == "1" &&
                parsedEnvelope?.code == "DECIMAL_REVIEW" && confirmToken.isNotEmpty()
            ) {
                val actionLabel = parsedEnvelope.action?.trim().takeUnless { it.isNullOrEmpty() } ?: "提交"
                val rawReviewMsg = parsedEnvelope.message ?: parsedEnvelope.msg ?: "有数值将按两位小数四舍五入，请确认"
                return Result.failure(
                    DecimalReviewException(
                        confirmation = confirmToken,
                        actionLabel = actionLabel,
                        message = ApiEnvelope.sanitizeReviewMessage(rawReviewMsg)
                    )
                )
            }
            val errorMsg = parsedEnvelope?.displayMessage()
            Result.failure(BusinessException(errorMsg ?: "请求失败 (${response.code()})",
                safeToEdit = response.code() in listOf(400, 404, 422)))
        }
    }
}

// Extension functions for model-entity conversion
private fun MaterialDto.toEntity(): MaterialEntity = MaterialEntity(
    code = code ?: "",
    name = name,
    spec = spec,
    unit = unit,
    stock = stock,
    price = price,
    category = category,
    supplier = supplier,
    minStock = minStock,
    reorderPoint = reorderPoint
)

private fun MaterialEntity.toDto(): MaterialDto = MaterialDto(
    id = null,
    code = code,
    name = name,
    brand = null,
    spec = spec,
    unit = unit,
    category = category,
    supplier = supplier,
    stock = stock,
    price = price,
    minStock = minStock,
    reorderPoint = reorderPoint
)
