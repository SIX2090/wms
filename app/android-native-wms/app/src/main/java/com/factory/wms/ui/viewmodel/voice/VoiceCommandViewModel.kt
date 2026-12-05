package com.factory.wms.ui.viewmodel.voice

import android.app.Application
import android.content.Context
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.factory.wms.data.model.AssistantCard
import com.factory.wms.data.repository.WmsRepository
import com.factory.wms.ui.navigation.Screen
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import androidx.compose.runtime.Immutable

/**
 * BUG-2026-09-07-002：仓库领域词强制纠正表（同音/近音误识别 → 领域词）。
 * 与服务端 app/tencent_asr.py 的 VOICE_ASR_DOMAIN_CORRECTIONS 逐项保持一致——
 * 云引擎路径服务端已纠正一次，本表兜住系统识别 / sherpa 本地路径，
 * 杜绝「领料→饮料」「入库→欲哭」类低级错误进入指令解析。
 * 改动必须双端同步（tests/verify_bug_2026_09_07_002_voice_domain_correction.py 有一致性门禁）。
 */
private val VOICE_ASR_DOMAIN_CORRECTIONS = listOf(
    "饮料" to "领料",
    "欲哭" to "入库",
    "玉库" to "入库",
    "入裤" to "入库",
    "如库" to "入库",
    "乳库" to "入库",
    "出裤" to "出库",
    "初库" to "出库",
    "楚库" to "出库",
    "裤存" to "库存",
    "酷存" to "库存",
    "盘店" to "盘点",
    "潘点" to "盘点",
    "判点" to "盘点",
    "食物" to "识物",
    "起初" to "期初",
    "调播" to "调拨",
    "扫马" to "扫码",
    // 注意：不收「推出→退出」——退出登录是破坏性操作，
    // 「推出新品」等口误若被强纠正会误触发登出，风险不对等。
)

/** 把识别文本中的同音/近音误识别强制纠正为仓库领域词（识别内容只允许与仓库有关）。 */
fun correctVoiceAsrText(text: String): String {
    var t = text
    for ((wrong, right) in VOICE_ASR_DOMAIN_CORRECTIONS) t = t.replace(wrong, right)
    return t
}

/**
 * 语音指令：将识别文本解析为 WMS 操作指令。
 * 关键词解析并做优先级排序，避免包含关系误命中
 * （如"识物盘点"先于"盘点"、"识别单据"先于"识物"）。
 *
 * AI-VOICE-OUT-F01 新增：**建单意图**优先于导航意图——「领8*25螺丝 1000个」
 * 必须解析成 [VoiceCommand.CreateOutboundDraft]（建草稿），而不是只跳转出库页。
 * 判定规则：含建单动词 **且**（含数字 **或** 剥离动词后残余物料词长度 ≥2）。
 * 「领料」「出库」这类纯导航语仍走原 [VoiceCommand.Navigate]，无回归。
 */
/**
 * AI-VOICE-INTENT-001：后端 voice_intent 返回的 screen 键 → [Screen] 映射。
 * 键集合与后端 native_api._NAV 表一致（改动必须双边同步）。
 */
fun screenByRouteKey(key: String?): Screen? = when (key) {
    "home" -> Screen.Home
    "inbound" -> Screen.Inbound
    "outbound" -> Screen.Outbound
    "stock_query" -> Screen.StockQuery
    "stocktake" -> Screen.Stocktake
    "overview_orders" -> Screen.OverviewOrders
    "overview_alerts" -> Screen.OverviewAlerts
    "document_ocr" -> Screen.DocumentOcr
    "in_out_detail_report" -> Screen.InOutDetailReport
    else -> null
}

fun parseCommand(heardText: String): VoiceCommand {
    val t = heardText.trim()
    if (t.isEmpty()) return VoiceCommand.Unrecognized
    val lt = t.lowercase()

    // ── 建单意图优先判定（AI-VOICE-OUT-F01）──
    // 必须排在「领料/出库」导航分支之前，否则永远被导航抢走
    detectOutboundDraft(t)?.let { return it }

    return when {
        lt.contains("识物盘点") || (lt.contains("识物") && lt.contains("盘点")) ->
            VoiceCommand.Navigate(Screen.StocktakeRecognize)
        lt.contains("识别单据") || lt.contains("单据识别") || lt.contains("识别送货单") ->
            VoiceCommand.Navigate(Screen.DocumentOcr)
        lt.contains("识物") -> VoiceCommand.Navigate(Screen.ObjectRecognize)
        // "识别"单独出现（热词表含"识别"）→ 识物页，与热词表对齐
        lt.contains("识别") -> VoiceCommand.Navigate(Screen.ObjectRecognize)
        lt.contains("入库") || lt.contains("采购入库") -> VoiceCommand.Navigate(Screen.Inbound)
        // BUG-2026-09-07-002：领料出库是高频语音指令——此前"领料"无任何分支，
        // 即使识别正确也只会报"未识别到可执行指令"；领料即领料出库，进出库页
        lt.contains("领料") -> VoiceCommand.Navigate(Screen.Outbound)
        lt.contains("出库") -> VoiceCommand.Navigate(Screen.Outbound)
        // "期初库存"须先于"库存"匹配，避免误判为查库存
        lt.contains("期初") -> VoiceCommand.Navigate(Screen.OpeningStock)
        // BUG-2026-08-30-006：盘点须先于库存匹配——此前"库存盘点/盘点库存"
        // 会先命中"库存"跳查库存页，盘点永远无法触发
        lt.contains("盘点") -> VoiceCommand.Navigate(Screen.Stocktake)
        lt.contains("库存") || lt.contains("查库存") -> VoiceCommand.Navigate(Screen.StockQuery)
        // "返回首页/回到首页"倾向于回首页，故先判首页再判返回
        lt.contains("首页") || lt.contains("主页") || lt.contains("回到主页面") -> VoiceCommand.GoHome
        lt.contains("返回") || lt.contains("后退") || lt.contains("上一页") -> VoiceCommand.GoBack
        lt.contains("退出") || lt.contains("登出") || lt.contains("注销") || lt.contains("退出登录") ->
            VoiceCommand.Logout
        else -> VoiceCommand.Unrecognized
    }
}

/** 建单动词：出现这些词才可能是"要领料"而不是"打开出库页"。 */
private val VOICE_DRAFT_VERBS = listOf(
    "领料单", "出库单", "领用单",
    "领料", "领用", "领取", "出库", "领", "出", "拿", "发", "要",
)

/** 规格分隔符（与后端 _VOICE_SPEC_SEPARATORS 对齐）。 */
private const val VOICE_SPEC_SEPARATOR_CHARS = "乘叉杠×xX*·-"

/**
 * 判断是否为「语音建单」意图，是则返回带物料信息的指令。
 *
 * 与导航的区分（关键）：
 * - 「领料」         → 无物料信息 → null（走导航，跳转出库页）
 * - 「领8*25螺丝 1000个」→ 有物料信息 → CreateOutboundDraft(keyword="螺丝", quantity=1000)
 *
 * 这里只做**轻量判定 + 关键词粗切**，精确解析（中文数字、规格归一）由后端负责
 * （单一真相源，避免双端解析逻辑漂移）。客户端只需要判断"这是不是建单意图"。
 */
private fun detectOutboundDraft(text: String): VoiceCommand.CreateOutboundDraft? {
    val hasVerb = VOICE_DRAFT_VERBS.any { text.contains(it) }
    if (!hasVerb) return null

    // 剥离动词，看剩余内容里有没有"物料信息"
    var stem = text
    for (verb in VOICE_DRAFT_VERBS.sortedByDescending { it.length }) {
        stem = stem.replace(verb, " ")
    }
    // 剥离数量（数字 + 可选量词）与规格分隔符，剩余即为物料词
    val hasNumber = stem.any { it.isDigit() }
    val stemNoNumber = stem.filterNot { it.isDigit() || it in VOICE_SPEC_SEPARATOR_CHARS }
        .replace(" ", "")
    val residual = stemNoNumber.trim()

    // 有数字 → 说明报了数量或规格；或残余物料词 ≥2 字 → 说明报了物料
    if (!hasNumber && residual.length < 2) return null

    return VoiceCommand.CreateOutboundDraft(
        rawText = text,
        keywordHint = residual
    )
}

/** 语音识别命中的操作指令。 */
sealed class VoiceCommand(val label: String) {
    data class Navigate(val screen: Screen) : VoiceCommand("打开${screen.title}")
    data object GoBack : VoiceCommand("返回上一页")
    data object GoHome : VoiceCommand("回到首页")
    data object Logout : VoiceCommand("退出登录")
    data object Unrecognized : VoiceCommand("未识别到可执行指令")

    /**
     * AI-VOICE-INTENT-001：LLM 意图返回的文本回复（无页面映射的分析/问答类），
     * 由 VoiceAssistantOverlay 展示（可朗读）。
     */
    data class LlmReply(
        val text: String,
        val cards: List<AssistantCard> = emptyList()
    ) : VoiceCommand("语音回复")

    /**
     * AI-VOICE-OUT-F01：语音建领料单草稿（如「领8*25螺丝 1000个」）。
     *
     * [rawText] 为语音原文，交给后端解析（单一真相源，避免双端解析漂移）。
     * [keywordHint] 为客户端粗切的物料词，仅用于即时 UI 反馈（后端结果为准）。
     */
    data class CreateOutboundDraft(
        val rawText: String,
        val keywordHint: String = ""
    ) : VoiceCommand("生成领料单草稿")
}

@Immutable
data class VoiceUiState(
    val isListening: Boolean = false,
    val partialText: String = "",
    val heardText: String = "",
    val message: String = "",
    val error: String? = null
)

/**
 * 语音指令 ViewModel。
 *
 * 依赖 [VoiceSttEngine] 抽象，不再直接操作 Android 系统识别 API；
 * 构造时传入引擎（如 [AndroidVoiceSttEngine] 或 [SherpaVoiceSttEngine]），
 * ViewModel 只负责 UI 状态、8 秒兜底超时与命令解析。
 *
 * AI-VOICE-INTENT-001：识别文本先交后端 LLM 意图理解（/api/mobile/voice_intent），
 * 本地 [parseCommand] contains 对暗号降级为兜底（后端不可用/超时/无映射）。
 * 建单意图（[detectOutboundDraft]）保持本地判定——它有独立的
 * voice_out_draft 两阶段链路，不重复进 LLM 意图路由。
 */
class VoiceCommandViewModel(
    application: Application,
    private val engineFactory: VoiceSttEngineFactory
) : AndroidViewModel(application) {

    /**
     * viewModel() 无参委托走的构造：反射调用 (Application) 单参构造，
     * 引擎工厂取默认 [DefaultEngineFactory]（系统识别优先 + sherpa/云引擎回退）。
     */
    constructor(application: Application) : this(application, DefaultEngineFactory)

    private val repository = WmsRepository(application)

    private val _uiState = MutableStateFlow(VoiceUiState())
    val uiState: StateFlow<VoiceUiState> = _uiState.asStateFlow()

    private val _commands = MutableSharedFlow<VoiceCommand>(extraBufferCapacity = 8)
    val commands: SharedFlow<VoiceCommand> = _commands.asSharedFlow()

    private var engine: VoiceSttEngine? = null

    /**
     * 语音识别超时保护：
     * 国内设备 / 无 Google 服务场景下，系统识别 API 可能既不回调 onPartial
     * 也不回调 onError，UI 会永远卡在"正在聆听"。在 startListening 时启动 8 秒 Job，
     * stopListening / 引擎 onResult / onError / onCleared 四个出口负责取消该 Job。
     */
    private var listenTimeoutJob: Job? = null

    fun startListening(context: Context) {
        // 每次进入都重建引擎，避免上次会话的底层实例残留抢麦克风
        engine?.destroy()
        val e = engineFactory.create(context.applicationContext)
        e.setListener(engineListener)
        engine = e

        if (!e.isAvailable()) {
            _uiState.value = VoiceUiState(error = SttError.EngineUnavailable.toUserMessage())
            return
        }

        _uiState.value = VoiceUiState(isListening = true, message = "正在聆听，请说出指令…")
        e.start(SttConfig())

        // 8 秒兜底超时：未收到任何识别/错误回调时主动停掉引擎并提示。
        // 注意：云引擎（CloudAsrVoiceSttEngine）没有 partial 回调，此超时即
        // "最长录音时长"——用户点按麦克风后应在 8 秒内说完指令，否则被强制结束。
        // 每秒更新一次剩余秒数，让用户明确知道录音窗口，避免"没说多久就被断"的困惑。
        listenTimeoutJob?.cancel()
        listenTimeoutJob = viewModelScope.launch {
            val totalSeconds = VOICE_LISTEN_TIMEOUT_MS / 1000L
            for (remaining in totalSeconds downTo 1) {
                _uiState.value = _uiState.value.copy(
                    message = "正在聆听（剩余 $remaining 秒），说出指令后停顿即自动识别"
                )
                delay(1000)
            }
            val alive = engine
            if (alive != null) {
                runCatching { alive.stop() }
                runCatching { alive.destroy() }
                engine = null
                _uiState.value = _uiState.value.copy(
                    isListening = false,
                    error = "识别超时：请在点按麦克风后 8 秒内说出指令（如：入库、出库、查库存）"
                )
            }
        }
    }

    fun stopListening() {
        listenTimeoutJob?.cancel()
        listenTimeoutJob = null
        engine?.let { runCatching { it.stop() } }
        engine?.destroy()
        engine = null
        _uiState.value = _uiState.value.copy(isListening = false)
    }

    fun clearResult() {
        _uiState.value = _uiState.value.copy(heardText = "", message = "", error = null)
    }

    private val engineListener = object : VoiceSttListener {
        override fun onPartial(text: String) {
            // 收到 partial 表示识别已经起来，取消兜底超时
            listenTimeoutJob?.cancel()
            listenTimeoutJob = null
            _uiState.value = _uiState.value.copy(partialText = text)
        }

        override fun onResult(texts: List<String>) {
            listenTimeoutJob?.cancel()
            listenTimeoutJob = null
            // BUG-2026-09-07-002：先按仓库领域词表强制纠正（系统识别/sherpa 路径
            // 未经过服务端纠正），纠正后的文本同时用于展示与指令解析
            val text = correctVoiceAsrText(texts.firstOrNull()?.trim().orEmpty())
            engine?.destroy()
            engine = null
            _uiState.value = VoiceUiState(
                isListening = false,
                heardText = text,
                message = if (text.isEmpty()) "未识别到内容" else "识别结果：$text"
            )
            if (text.isEmpty()) {
                viewModelScope.launch { _commands.emit(VoiceCommand.Unrecognized) }
                return
            }
            // 建单意图本地秒判（有独立 voice_out_draft 链路，不进 LLM 意图路由）
            detectOutboundDraft(text)?.let { draft ->
                viewModelScope.launch { _commands.emit(draft) }
                return
            }
            // AI-VOICE-INTENT-001：导航/查询类先问后端 LLM 意图
            resolveCommand(text)
        }

        override fun onError(error: SttError, detail: String?) {
            listenTimeoutJob?.cancel()
            listenTimeoutJob = null
            engine?.destroy()
            engine = null
            // 优先展示引擎/后端给出的具体原因（如"未配置腾讯云 ASR 密钥"），
            // 其次才用 SttError 的笼统默认文案；detail 截断防止超长堆栈撑爆 Snackbar
            val shown = detail?.trim()?.takeIf { it.isNotEmpty() }?.take(MAX_ERROR_DETAIL_LEN)
                ?: error.toUserMessage()
            _uiState.value = _uiState.value.copy(
                isListening = false,
                error = shown
            )
        }
    }

    /**
     * AI-VOICE-INTENT-001：语音指令解析——后端 LLM 意图优先，本地 contains 兜底。
     *
     * - 后端 action=navigate → [VoiceCommand.Navigate]（按 screen route 键映射）
     * - 后端 action=reply → [VoiceCommand.LlmReply]（文本由 UI 展示/朗读）
     * - fallback_local / 请求失败 / 超时 → 本地 [parseCommand]
     * - 后端意图判定为建单（screen=outbound 且含物料语境）时，本地
     *   [detectOutboundDraft] 已在上游拦截，此处不会重复建单。
     */
    private fun resolveCommand(text: String) {
        viewModelScope.launch {
            val llmCommand = try {
                repository.understandVoiceIntent(text)
                    .fold(onSuccess = { result ->
                        val resolved = when (result.action) {
                            "navigate" -> screenByRouteKey(result.screen)?.let {
                                VoiceCommand.Navigate(it)
                            }
                            "voice_out_draft" -> VoiceCommand.CreateOutboundDraft(
                                rawText = result.text?.takeIf { it.isNotBlank() } ?: text
                            )
                            "reply" -> result.speak?.takeIf { it.isNotBlank() }
                                ?.let { VoiceCommand.LlmReply(it, result.cards.orEmpty()) }
                            else -> null // fallback_local / 未知 action → 本地兜底，不猜页面
                        }
                        repository.acknowledgeNativeWrite("voice_intent")
                        resolved
                    }, onFailure = { null })
            } catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled
            } catch (_: Exception) { null }

            val command = llmCommand ?: parseCommand(text)
            _commands.emit(command)
        }
    }

    override fun onCleared() {
        super.onCleared()
        listenTimeoutJob?.cancel()
        listenTimeoutJob = null
        engine?.destroy()
        engine = null
    }

    companion object {
        /**
         * 语音识别兜底超时（毫秒）。覆盖国内设备无 Google 服务、recognizer 静默挂起的场景。
         * BUG-2026-09-07-001：按用户要求由 15 秒改为 8 秒（取代 AI-MOB-APK-003 的 15s 决策）——
         * 云引擎已有 VAD-lite（说完停顿 1.2 秒即自动上传），8 秒窗口足够说完整句指令，
         * 且缩短用户忘记停顿时的最长等待。
         */
        private const val VOICE_LISTEN_TIMEOUT_MS = 8_000L

        /** 引擎/后端透传的错误 detail 最大展示长度，防止异常长文本撑爆 Snackbar。 */
        private const val MAX_ERROR_DETAIL_LEN = 80
    }
}

/** 引擎工厂；调用方可在测试或特殊机型注入自定义实现。 */
fun interface VoiceSttEngineFactory {
    fun create(context: Context): VoiceSttEngine
}

/** 默认工厂：先尝试 sherpa-onnx（如已配置），否则回落到 Android 系统识别。 */
object DefaultEngineFactory : VoiceSttEngineFactory {
    override fun create(context: Context): VoiceSttEngine =
        VoiceSttEngineRegistry.create(context)
}

/**
 * 引擎选择中心。根据设备/模型/配置挑选当前使用的 [VoiceSttEngine]。
 *
 * 选择策略：
 * 1. 若调用方通过 [setSelector] 注入了自定义选择器（如设置页切换 / 单测 mock），
 *    优先使用注入的选择器。
 * 2. 否则走 [defaultSelector]：先尝试 [SherpaVoiceSttEngine]（模型齐全 + 运行时
 *    类加载成功才用），否则回落到 [AndroidVoiceSttEngine]。
 *
 * 这样做的好处：
 * - 国内无 Google 服务的设备：sherpa 不可用时自动 fallback，UI 不退化；
 * - 海外或装了 Google 服务的设备：默认走系统识别（低资源占用 / 延迟低）；
 * - 用户可在设置中强制开启"本地识别"（注入 selector）。
 */
object VoiceSttEngineRegistry {
    @Volatile
    private var selector: (Context) -> VoiceSttEngine = ::defaultSelector

    /** 切换全局引擎选择器（单测 / 用户偏好切换时使用）。 */
    fun setSelector(selector: (Context) -> VoiceSttEngine) {
        this.selector = selector
    }

    fun create(context: Context): VoiceSttEngine = selector(context)

    /**
     * 默认选择器：云引擎（走后端中转腾讯云）优先，sherpa 本地离线兜底，Android 系统识别最后。
     * - 云引擎解决国内设备无 Google 服务时系统识别"卡在正在聆听"的痛点；
     * - [SherpaVoiceSttEngine.isAvailable] 内部会做模型存在性 + 反射探测，
     *   不会因为缺模型就崩，最多返回 false → 这里 fallback；
     * - [CloudAsrVoiceSttEngine.isAvailable] 恒为 true，故默认始终走云引擎，
     *   网络 / 密钥异常在 stop 时异步回调错误，UI 不卡死。
     */
    private fun defaultSelector(context: Context): VoiceSttEngine {
        val cloud = CloudAsrVoiceSttEngine(context)
        if (cloud.isAvailable()) return cloud
        val sherpa = SherpaVoiceSttEngine(context)
        return if (sherpa.isAvailable()) sherpa else AndroidVoiceSttEngine(context)
    }
}
