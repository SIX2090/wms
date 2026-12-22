package com.factory.wms.ui.viewmodel.scan

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import com.factory.wms.data.model.*
import com.factory.wms.data.repository.WmsRepository
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.repository.WmsRepository.Companion.OfflineQueuedException
import com.factory.wms.ui.components.DecimalReviewPrompt
import com.factory.wms.util.formatQuantity
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.collect
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.cancelAndJoin
import java.util.UUID
import androidx.compose.runtime.Immutable

/** Keep a small owner-scoped write alive across navigation destroying a screen ViewModel. */
private object QuantityDraftWriteFence {
    private val scope = CoroutineScope(SupervisorJob())
    private val jobs = mutableMapOf<String, Job>()
    private var nextVersion = 0L
    private val recoveries = mutableMapOf<String, Pair<Long, Any>>()

    fun record(key: String, snapshot: Any) = synchronized(jobs) {
        nextVersion += 1
        recoveries[key] = nextVersion to snapshot
    }
    fun recovery(key: String): Any? = synchronized(jobs) { recoveries[key]?.second }
    fun version(key: String): Long? = synchronized(jobs) { recoveries[key]?.first }
    fun saved(key: String, version: Long?) = synchronized(jobs) {
        if (version != null && recoveries[key]?.first == version) recoveries.remove(key)
    }
    fun discard(key: String) = synchronized(jobs) { recoveries.remove(key) }

    fun enqueue(key: String, write: suspend () -> Unit) {
        synchronized(jobs) {
            val previous = jobs[key]
            val job = scope.launch(context = Dispatchers.Main.immediate, start = CoroutineStart.LAZY) { previous?.join(); write() }
            jobs[key] = job
            job.invokeOnCompletion { synchronized(jobs) { if (jobs[key] === job) jobs.remove(key) } }
            job.start()
        }
    }

    fun hasPendingWrites(): Boolean = synchronized(jobs) { jobs.isNotEmpty() }

    suspend fun await(key: String) {
        while (true) {
            val job = synchronized(jobs) { jobs[key] } ?: return
            job.join()
        }
    }
}

/** Test fixture must finish app-scoped writes before closing its isolated DataStore. */
internal fun hasPendingQuantityDraftWrites(): Boolean = QuantityDraftWriteFence.hasPendingWrites()

internal const val MATERIAL_PENDING = "待校验"

internal fun scanMaterialWarning(code: String, response: Result<MaterialDto>, checkId: Long? = null, openingBalance: Boolean = false): String? {
    val material = response.getOrNull() ?: return when (val cause = response.exceptionOrNull()) {
        is java.io.IOException -> MATERIAL_PENDING
        else -> cause?.message ?: "物料档案查询失败"
    }
    if (material.fromCache) return MATERIAL_PENDING
    if (material.code != code) return "物料编码不匹配"
    return when (material.status) {
        "active", "启用" -> null
        "inactive", "disabled", "停用" -> if (openingBalance || checkId != null && material.existingCheckLine) null else "物料已停用"
        else -> MATERIAL_PENDING
    }
}

@Immutable
data class ScanUiState(
    val isLoading: Boolean = false,
    val error: String? = null,
    val success: String? = null,
    /** AND-DEF-09：断网入离线队列专用提示，与在线已过账 success 分离，避免仓管误判已入账。 */
    val offlineQueuedNotice: String? = null,
    // Material scan result
    val scannedMaterial: MaterialDto? = null,
    // Scan list for batch operations
    val materialSuggestions: List<MaterialDto> = emptyList(),
    val materialSuggestionsLoading: Boolean = false,
    val truncatedMaterialTotal: Int? = null,
    val scanLines: List<ScanLine> = emptyList(),
    val quantityDrafts: Map<String, QuantityDraft> = emptyMap(),
    val totalQuantity: Double = 0.0,
    val scanFeedback: String? = null,
    val reviewProgress: String? = null,
    val previousSupplier: SupplierDto? = null,
    val previousDepartment: DepartmentDto? = null,
    val previousEmployee: EmployeeDto? = null,
    val undoLine: ScanLine? = null,
    val undoQuantity: Double? = null,
    val outboundStock: Map<String, Double> = emptyMap(),
    val materialWarnings: Map<String, String> = emptyMap(),
    val pendingSubmissionId: String? = null,
    val inboundBusinessType: String = "采购入库",
    val draftSaveError: String? = null,
    val selectedLocation: String = "",
    val locationEnabled: Boolean? = null,
    val locationOptions: List<String> = emptyList(),
    val locationError: String? = null,
    val evidence: List<String> = emptyList(),
    // 仓库选择（出入库必填，透传给后端）
    val warehouses: List<WarehouseDto> = emptyList(),
    val warehousesLoading: Boolean = false,
    val selectedWarehouse: WarehouseDto? = null,
    // INV-BATCH-001-E：盘点必须先选电脑端建好的进行中盘点单（统一挂一张盘点单）
    val checkOrders: List<CheckOrderDto> = emptyList(),
    val checkOrdersLoading: Boolean = false,
    /** AI-APP-FIX-201：盘点单加载失败的持久错误（选单弹窗内展示 + 重试） */
    val checkOrdersError: String? = null,
    val selectedCheckOrder: CheckOrderDto? = null,
    val stocktakeIdentityError: String? = null,
    val stocktakeDraftUnreadable: Boolean = false,
    val editDraftUnreadable: Boolean = false,
    // 合同编号（出库选填）：输入片段快速匹配完整合同编号（如 0709 → HD260709）
    val contractNo: String = "",
    val contractSuggestions: List<ContractDto> = emptyList(),
    val contractSuggestionsLoading: Boolean = false,
    // 2026-09-12 出库「领料部门/领料人」下拉（选填）：
    // 选部门后员工列表联动只显示该部门员工；两者均可不选（后端兼容）
    val departments: List<DepartmentDto> = emptyList(),
    val departmentsLoading: Boolean = false,
    val selectedDepartment: DepartmentDto? = null,
    val employees: List<EmployeeDto> = emptyList(),
    val employeesLoading: Boolean = false,
    val selectedEmployee: EmployeeDto? = null,
    // BUG-2026-09-18-008 入库「供应商」下拉（选填）：
    // 手机端入库单此前 supplier_id 恒为空，导致每日报表「采购入库」的供应商列
    // 永远为空、采购对账断链。此处提供下拉；同时允许手输备注记录送货单号。
    val suppliers: List<SupplierDto> = emptyList(),
    val suppliersLoading: Boolean = false,
    val selectedSupplier: SupplierDto? = null,
    /** 入库备注（选填，现场常用来记送货单号/采购单号/退料说明） */
    val inboundRemark: String = "",
    /** 2026-12-06 手机端其他入库用途（默认生产退料） */
    val inboundPurpose: String = "生产退料",
    val outboundRemark: String = "",
    /** 2026-12-06 手机端出库业务类型（领料单 / 其他出库）与用途/单位 */
    val outboundBusinessType: String = "领料单",
    val outboundPurpose: String = "",
    val outboundReceiver: String = "",
    /** 2026-12-06 手机端出库微信扫码确认开关配置与实时确认弹窗会话 */
    val outboundQrConfig: OutboundQrConfigDto = OutboundQrConfigDto(),
    val outboundQrConfigLoaded: Boolean = false,
    val outboundQrSession: OutboundQrSessionState? = null,
    val pendingQrRequestId: String? = null,
    val outboundFallbackReason: String? = null,
    val outboundFallbackDetail: String? = null,
    // 提交成功后待打印的单据信息（"打印单据"按钮）
    val submittedPrint: SubmittedPrintInfo? = null,
    val printLoading: Boolean = false,
    // ── AI-MOB-STOCK-F01：查库存列表模式（分页） ──
    /** 列表模式结果（仓库级账面库存，按页加载） */
    val stockListItems: List<MaterialDto> = emptyList(),
    val stockListLoading: Boolean = false,
    val stockListLoadingMore: Boolean = false,
    val stockListError: String? = null,
    val stockListKeyword: String = "",
    /** 已加载页数 / 总页数（R1：按 total_pages 翻页取全，不把默认 page_size 当上限） */
    val stockListPage: Int = 0,
    val stockListTotalPages: Int = 0,
    val stockListTotal: Int = 0,
    /** 是否已完成过一次列表查询（区分"未查询"与"查询结果为空"两种空态） */
    val stockListLoaded: Boolean = false,
    /**
     * AI-MOB-STOCK-F02：列表排序方式。空串表示不传（服务端维持原编码升序）。
     * 取值 code_asc / code_desc / stock_asc / stock_desc。
     */
    val stockListSort: String = "",
    /**
     * 库存筛选。默认显示本仓全部有记录的物料，手选条件在检索和换仓时继续有效。
     * 取值 all / nonzero / zero / low（AI-CI-GREEN-005-F04：low = 两级告警口径，
     * 即「库存 <= 安全库存」）。
     */
    val stockListFilter: String = "",
    /**
     * AI-MOB-STOCK-F03（清单 P1-3）：物料档案里命中当前关键词的条数，不看仓库、
     * 不看库存。仅在 total=0 时用于区分「档案里没这个物料」与「这个仓没货 /
     * 被筛选排除」——两种情形的正确动作完全不同（建档 vs 换仓改筛选）。
     */
    val stockListKeywordMaterialTotal: Int? = null,
    /** AI-MOB-STOCK-F03（清单 P2-3）：服务端数据截止时刻（hh:mm），纯展示。 */
    val stockListServerTime: String? = null,
    // ── AI-MOB-OFFLINE-01：离线待同步队列状态 ──
    /** 待自动补传条数（断网提交已暂存）。>0 时页面提示"已保存，联网后自动提交" */
    val offlinePendingCount: Int = 0,
    /** 重试耗尽的失败条数，需人工介入 */
    val offlineFailedCount: Int = 0,
    val offlineNeedsReview: Boolean = false,
    val offlineReadError: Boolean = false,
    val offlineSyncMessage: String? = null,
    val offlineRetryAvailable: Boolean = false,
    val decimalReview: DecimalReviewPrompt? = null
)

@Immutable
data class OutboundQrSessionState(
    val orderId: Long,
    val orderNo: String,
    val businessType: String,
    val purpose: String = "",
    val warehouseLabel: String = "",
    val presetPickerName: String = "",
    val lineCount: Int = 0,
    val totalQuantity: Double = 0.0,
    val qrPngBase64: String,
    val confirmUrl: String = "",
    val expiresAt: String = "",
    val remainingSeconds: Int = 300,
    val ttlSeconds: Int = 300,
    val status: String = "pending", // pending / confirmed / expired / cancelled
    val confirmedBy: String = "",
    val isPolling: Boolean = false,
    val isRefreshing: Boolean = false,
    val isCancelling: Boolean = false,
    val error: String? = null
)

/** 提交成功后可再次触发打印的单据信息。 */
@Immutable
data class SubmittedPrintInfo(
    /** out_order / in_order */
    val jobType: String,
    /** 单据主键 ID */
    val targetId: Int,
    val orderNo: String?
)

class ScanViewModel(
    application: Application,
    /** BUG-2026-10-002：测试注入 0ms 超时，复现 DataStore actor 死亡。 */
    dataStoreTimeoutMs: Long = WmsRepository.DATASTORE_TIMEOUT_MS
) : AndroidViewModel(application) {

    private val repository = WmsRepository(application, dataStoreTimeoutMs)

    companion object {
        /**
         * BUG-2026-10-04-001：BUG-2026-10-002 给构造函数新增 dataStoreTimeoutMs 第二参数后，
         * Kotlin 默认参数不会生成 (Application) 单参构造方法；NavGraph 无工厂 viewModel()
         * 走 AndroidViewModelFactory 反射查找 <init>(Application) 必然抛
         * NoSuchMethodException —— 入库/出库/库存查询/盘点四个页面一打开即进程闪退。
         * 因此全部创建点必须经本工厂：viewModel(key = ..., factory = ScanViewModel.Factory)。
         */
        val Factory: ViewModelProvider.Factory = viewModelFactory {
            initializer {
                ScanViewModel(
                    this[ViewModelProvider.AndroidViewModelFactory.APPLICATION_KEY]
                        ?: error("APPLICATION_KEY missing in CreationExtras")
                )
            }
        }
    }

    private val _uiState = MutableStateFlow(ScanUiState())
    val uiState: StateFlow<ScanUiState> = _uiState.asStateFlow()
    private var pendingDecimalRetry: ((String) -> Unit)? = null

    fun dismissDecimalReview() {
        pendingDecimalRetry = null
        _uiState.value = _uiState.value.copy(decimalReview = null)
    }

    fun confirmDecimalReview() {
        val prompt = _uiState.value.decimalReview ?: return
        val retry = pendingDecimalRetry ?: return
        pendingDecimalRetry = null
        _uiState.value = _uiState.value.copy(decimalReview = null)
        retry(prompt.confirmation)
    }
    private var materialSearchSequence = 0
    private var materialSearchJob: Job? = null
    private var employeeRequestVersion = 0L
    private var checkOrderRequestVersion = 0L
    private var stockQueryJob: Job? = null
    private var locationOptionsJob: Job? = null
    private var contractSearchSequence = 0
    private var contractSearchJob: Job? = null
    // AI-MOB-STOCK-F03（清单 P2-2）：查库存列表的防抖查询此前没有可取消的 Job。
    // 中文输入法逐字上屏，弱网下一个请求可能要几百毫秒，先发的慢请求会后到并
    // 覆盖后发的结果，列表会闪回旧数据。沿用 materialSearchJob 的同一套模式：
    // 取消 + 序号双保险（取消只管协程，序号兜住已发出、无法撤回的响应）。
    private var stockListSequence = 0
    private var stockListJob: Job? = null
    private val draftMutex = Mutex()
    private val restoreMutex = Mutex()
    private val stocktakeDraftMutex = Mutex()
    private var stocktakeKey: String? = null
    private var stocktakeRestoreStarted = false
    private var stocktakeRestoreComplete = false
    private var stocktakeDraftReadComplete = false
    private var stocktakeSourceWarehouse: String? = null
    private var stocktakeSourceCheckId: Long? = null
    private var editDraftKey: String? = null
    private var editDraftOperation: String? = null
    private var editDraftJob: Job? = null
    private var editDraftRestored = false
    private var editDraftClearJob: Job? = null
    private var outboundQrPollJob: Job? = null
    private var outboundQrCountdownJob: Job? = null
    private var qrUpdateGuardHeld: Boolean = false

    private fun syncQrInteractiveGuard(active: Boolean) {
        if (active && !qrUpdateGuardHeld) {
            qrUpdateGuardHeld = true
            com.factory.wms.update.businessUpdateGate.beginInteractiveGuard()
        } else if (!active && qrUpdateGuardHeld) {
            qrUpdateGuardHeld = false
            com.factory.wms.update.businessUpdateGate.endInteractiveGuard()
        }
    }

    override fun onCleared() {
        stopOutboundQrPolling()
        syncQrInteractiveGuard(false)
        super.onCleared()
    }

    private fun editDraftSnapshot(): ScanEditDraft {
        val state = _uiState.value
        return ScanEditDraft(
            state.scanLines.map { DraftScanLine(it, it.material_name, it.material_spec, it.material_brand, it.material_unit) },
            state.selectedWarehouse, state.selectedDepartment, state.selectedEmployee,
            state.contractNo, state.pendingSubmissionId, state.inboundBusinessType,
            state.selectedLocation, state.locationEnabled
            ,state.evidence
            // BUG-2026-09-18-008：供应商/备注一并快照，断点续传不丢单头信息
            ,state.selectedSupplier
            ,state.inboundRemark
            ,state.quantityDrafts
            ,outboundRemark = state.outboundRemark
            ,outboundBusinessType = state.outboundBusinessType
            ,outboundPurpose = state.outboundPurpose
            ,outboundReceiver = state.outboundReceiver
            ,inboundPurpose = state.inboundPurpose
            ,pendingQrSession = state.outboundQrSession?.let { s ->
                PersistedQrSessionDraft(
                    orderId = s.orderId,
                    orderNo = s.orderNo,
                    businessType = s.businessType,
                    purpose = s.purpose,
                    warehouseLabel = s.warehouseLabel,
                    presetPickerName = s.presetPickerName,
                    lineCount = s.lineCount,
                    totalQuantity = s.totalQuantity,
                    qrPngBase64 = s.qrPngBase64,
                    confirmUrl = s.confirmUrl,
                    expiresAt = s.expiresAt,
                    remainingSeconds = null,
                    ttlSeconds = s.ttlSeconds
                )
            }
            ,pendingQrRequestId = state.pendingQrRequestId
            ,outboundFallbackReason = state.outboundFallbackReason
            ,outboundFallbackDetail = state.outboundFallbackDetail
            ,materialWarnings = state.materialWarnings.filterKeys { code -> state.scanLines.any { it.material_code == code } }
        )
    }

    suspend fun restoreEditDraft(operation: String) = restoreMutex.withLock {
        var restoredQrOrderId: Long? = null
        try {
            val key = repository.editDraftKey(operation)
            editDraftKey?.takeIf { it != key }?.let { QuantityDraftWriteFence.await(it) }
            QuantityDraftWriteFence.await(key)
            if (key == editDraftKey && editDraftRestored) return@withLock
            editDraftJob?.cancelAndJoin()
            editDraftRestored = false
            editDraftKey = key
            editDraftOperation = operation
            _uiState.value = ScanUiState(isLoading = true)
            repository.migrateLegacyEditDraftIfOwned(key, operation)
            val storedDraft = repository.loadEditDraft(key)
            check(storedDraft != null || !repository.hasEditDraft(key)) { "原草稿未能读取，已保留原内容，请先核对或明确清空" }
            val recovery = QuantityDraftWriteFence.recovery(key) as? ScanEditDraft
            val draft = recovery ?: storedDraft
            if (draft != null) {
                val lines = draft.lines.map {
                    it.line.copy(material_name = it.name, material_spec = it.spec, material_brand = it.brand, material_unit = it.unit)
                }
                val persistedQr = if (operation == "outbound") draft.pendingQrSession else null
                val restoredQrSession = persistedQr?.let { q ->
                    restoredQrOrderId = q.orderId
                    OutboundQrSessionState(
                        orderId = q.orderId,
                        orderNo = q.orderNo.orEmpty(),
                        businessType = q.businessType ?: "领料单",
                        purpose = q.purpose.orEmpty(),
                        warehouseLabel = q.warehouseLabel.orEmpty(),
                        presetPickerName = q.presetPickerName.orEmpty(),
                        lineCount = q.lineCount ?: lines.size,
                        totalQuantity = q.totalQuantity ?: lines.sumOf { it.quantity },
                        qrPngBase64 = q.qrPngBase64.orEmpty(),
                        confirmUrl = q.confirmUrl.orEmpty(),
                        expiresAt = q.expiresAt.orEmpty(),
                        remainingSeconds = (q.remainingSeconds ?: q.ttlSeconds ?: 0).coerceAtLeast(0),
                        ttlSeconds = (q.ttlSeconds ?: q.remainingSeconds ?: 300).coerceAtLeast(1),
                        status = "pending",
                        isPolling = true
                    )
                }
                if (restoredQrSession != null) {
                    syncQrInteractiveGuard(true)
                }
                _uiState.value = _uiState.value.copy(
                    scanLines = lines, totalQuantity = lines.sumOf { it.quantity },
                    selectedWarehouse = draft.warehouse, selectedDepartment = draft.department,
                    selectedEmployee = draft.employee, contractNo = draft.contractNo,
                    pendingSubmissionId = draft.requestId, inboundBusinessType = draft.inboundBusinessType,
                    selectedLocation = draft.selectedLocation.orEmpty(), locationEnabled = draft.locationEnabled,
                    evidence = draft.evidence,
                    // BUG-2026-09-18-008：恢复供应商/备注（旧草稿无此字段时 Gson 给 null/空串，等价于未选）
                    selectedSupplier = draft.supplier,
                    inboundRemark = draft.inboundRemark,
                    inboundPurpose = draft.inboundPurpose?.takeIf { it.isNotBlank() } ?: "生产退料",
                    outboundRemark = draft.outboundRemark.orEmpty(),
                    outboundBusinessType = if (draft.outboundBusinessType == "其他出库") "其他出库" else "领料单",
                    // 旧版待核实请求须保留原始用途，否则同一请求号会产生不同载荷。
                    outboundPurpose = if (draft.outboundBusinessType == "其他出库" || draft.requestId != null ||
                        draft.pendingQrRequestId != null || restoredQrSession != null) draft.outboundPurpose.orEmpty() else "",
                    outboundReceiver = draft.outboundReceiver.orEmpty(),
                    outboundQrSession = restoredQrSession,
                    pendingQrRequestId = draft.pendingQrRequestId,
                    outboundFallbackReason = draft.outboundFallbackReason,
                    outboundFallbackDetail = draft.outboundFallbackDetail,
                    quantityDrafts = draft.quantityDrafts.orEmpty(),
                    materialWarnings = draft.materialWarnings.orEmpty(),
                    draftSaveError = if (recovery != null) "数量输入尚未保存到本机，请勿退出" else null,
                    success = if (restoredQrSession != null) "正在核实未完成的微信扫码确认单（${restoredQrSession.orderNo}）..."
                    else if (draft.requestId == null) "已恢复 ${draft.warehouse?.name ?: draft.warehouse?.code ?: "未选仓库"} 未提交清单，请核对数量"
                    else "已恢复待核实提交，请点提交核实原请求；核实前不可修改清单"
                )
            }
            editDraftRestored = true
            _uiState.value = _uiState.value.copy(isLoading = false)
            editDraftJob = viewModelScope.launch {
                _uiState.map { editDraftSnapshot() }.distinctUntilChanged().collect {
                    persistEditDraft()
                }
            }
            restoredQrOrderId?.let { reconcileRestoredOutboundQrSession(it) }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Exception) {
            _uiState.value = _uiState.value.copy(isLoading = true, editDraftUnreadable = editDraftKey != null,
                error = "未能安全恢复清单，原内容保持不变：${error.message}")
        }
    }

    internal suspend fun persistEditDraft(): Boolean = draftMutex.withLock {
        if (_uiState.value.editDraftUnreadable) return@withLock false
        // BUG-2026-10-002：DataStore 超时已由仓库层转换为非取消型 DataStoreTimeoutException。
        // 编辑草稿必须走失败分支，绝不把未落盘清单误报为已保存。
        val key = editDraftKey ?: return@withLock false
        try {
            val version = QuantityDraftWriteFence.version(key)
            val snapshot = editDraftSnapshot()
            repository.saveEditDraft(key, snapshot)
            QuantityDraftWriteFence.saved(key, version)
            _uiState.value = _uiState.value.copy(draftSaveError = null)
            true
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Exception) {
            _uiState.value = _uiState.value.copy(draftSaveError = "清单未保存到本机，请勿退出：${error.message}")
            false
        }
    }

    internal suspend fun prepareDraftSubmission(): String? {
        if (_uiState.value.quantityDrafts.isNotEmpty()) {
            _uiState.value = _uiState.value.copy(error = "请先确定或取消数量修改")
            return null
        }
        val operation = editDraftOperation
        val currentKey = try {
            operation?.let { repository.editDraftKey(it) }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            null
        }
        if (currentKey == null || currentKey != editDraftKey) {
            _uiState.value = _uiState.value.copy(isLoading = false, error = "登录账号或服务器已变更，请重新进入本页")
            return null
        }
        val requestId = _uiState.value.pendingSubmissionId ?: UUID.randomUUID().toString()
        _uiState.value = _uiState.value.copy(pendingSubmissionId = requestId)
        if (!persistEditDraft()) {
            _uiState.value = _uiState.value.copy(isLoading = false, error = "清单未安全保存，暂不提交，请重试")
            return null
        }
        return requestId
    }

    // 只有成功或安全入队后才进入新单。旧请求的完整快照留给原单核实。
    private fun ScanUiState.nextDocument() = copy(
        previousSupplier = selectedSupplier.takeIf { editDraftOperation == "inbound" && inboundBusinessType == "采购入库" },
        previousDepartment = selectedDepartment.takeIf { editDraftOperation == "outbound" && outboundBusinessType == "领料单" },
        previousEmployee = selectedEmployee.takeIf { editDraftOperation == "outbound" && outboundBusinessType == "领料单" },
        selectedSupplier = null, selectedDepartment = null, selectedEmployee = null,
        inboundPurpose = "生产退料", materialWarnings = emptyMap(), scanFeedback = null,
        undoLine = null, undoQuantity = null, outboundStock = emptyMap(), quantityDrafts = emptyMap(),
        pendingQrRequestId = null, outboundFallbackReason = null, outboundFallbackDetail = null
    )

    fun reusePreviousParty() {
        if (draftEditingBlocked()) return
        val state = _uiState.value
        if (editDraftOperation == "inbound" && state.inboundBusinessType == "采购入库") {
            val supplier = state.suppliers.singleOrNull { it.id == state.previousSupplier?.id }
            if (supplier != null) selectSupplier(supplier)
            else _uiState.value = state.copy(error = "请重新选择供应商")
        } else if (editDraftOperation == "outbound" && state.outboundBusinessType == "领料单") {
            val department = state.departments.singleOrNull { it.id == state.previousDepartment?.id }
            val employee = state.employees.singleOrNull { it.id == state.previousEmployee?.id }
            if (department != state.previousDepartment || employee != state.previousEmployee) {
                _uiState.value = state.copy(error = "请重新选择领料部门或领料人")
            } else {
                selectDepartment(department)
                selectEmployee(employee)
            }
        }
    }

    private suspend fun finishDraftSubmission(result: Result<SubmitResult>) {
        val failure = result.exceptionOrNull()
        if (result.isSuccess || failure is OfflineQueuedException ||
            (failure is WmsRepository.Companion.BusinessException && failure.safeToEdit)) {
            _uiState.value = _uiState.value.copy(
                pendingSubmissionId = null,
                outboundFallbackReason = null,
                outboundFallbackDetail = null
            )
        }
        persistEditDraft()
    }

    private fun draftEditingBlocked(allowUnreadableClear: Boolean = false): Boolean {
        if (stocktakeKey != null && runCatching { repository.stocktakeDraftKey() }.getOrNull() != stocktakeKey) {
            _uiState.value = _uiState.value.copy(error = "当前清单属于原账号，请重新进入本页；原草稿已保留")
            return true
        }
        if (_uiState.value.isLoading || reviewingMaterials) return true
        if (_uiState.value.pendingSubmissionId != null) {
            _uiState.value = _uiState.value.copy(error = "上次提交结果待核实，请先点提交核实，不可改动原清单")
            return true
        }
        if (_uiState.value.stocktakeDraftUnreadable && !allowUnreadableClear) {
            _uiState.value = _uiState.value.copy(error = "原盘点草稿未能读取，已保留原内容；请先核对或明确清空后重新盘点")
            return true
        }
        return false
    }

    private fun canChangeQuantityContext(changed: Boolean): Boolean {
        if (changed && _uiState.value.quantityDrafts.isNotEmpty()) {
            _uiState.value = _uiState.value.copy(error = "请先确定或取消数量修改")
            return false
        }
        return true
    }

    fun updateStocktakeArea(value: String) {
        if (draftEditingBlocked() || !canChangeQuantityContext(value != _uiState.value.selectedLocation)) return
        _uiState.value = _uiState.value.copy(selectedLocation = value)
    }

    fun selectLocation(value: String) {
        val location = value.trim()
        val changesAnyLine = _uiState.value.scanLines.any { it.location_code.orEmpty() != location }
        if (draftEditingBlocked() || !canChangeQuantityContext(location != _uiState.value.selectedLocation || changesAnyLine)) return
        if (location.length > 100) {
            _uiState.value = _uiState.value.copy(locationError = "库位编码最长100字")
            return
        }
        val lines = _uiState.value.scanLines.map { it.copy(location_code = location.ifBlank { null }) }
        _uiState.value = _uiState.value.copy(selectedLocation = location, scanLines = lines, locationError = null)
    }

    fun addEvidence(encodedJpeg: String) {
        if (draftEditingBlocked()) return
        _uiState.update { state ->
            if (state.evidence.size >= 3) {
                state.copy(error = "每张单据最多3张取证照片")
            } else {
                state.copy(evidence = state.evidence + encodedJpeg, pendingQrRequestId = null)
            }
        }
    }

    fun loadLocationOptions(force: Boolean = false) {
        if (!force && editDraftOperation == null && !stocktakeRestoreStarted) return
        val code = _uiState.value.selectedWarehouse?.code ?: return
        locationOptionsJob?.cancel()
        val owner = RetrofitClient.sessionSnapshot()
        locationOptionsJob = viewModelScope.launch {
            _uiState.value = _uiState.value.copy(locationError = null)
            val result = repository.getLocationOptions(code)
            kotlinx.coroutines.currentCoroutineContext().ensureActive()
            if (_uiState.value.selectedWarehouse?.code != code ||
                owner.generation != RetrofitClient.sessionSnapshot().generation) return@launch
            result.fold(onSuccess = { options ->
                val state = _uiState.value
                _uiState.value = state.copy(locationEnabled = options.enabled,
                    locationOptions = options.items.orEmpty(), locationError = null)
                if (state.pendingSubmissionId == null && !state.isLoading) {
                    if (editDraftOperation != null) {
                        if (options.enabled == false) selectLocation("")
                        else if (state.selectedLocation.isBlank()) options.defaultLocation?.let(::selectLocation)
                    } else if (options.enabled == true && state.selectedLocation.isBlank()) {
                        // 盘点按卡板或区域分行，默认库位只用于下一行。
                        options.defaultLocation?.let(::updateStocktakeArea)
                    }
                }
            }, onFailure = { error ->
                _uiState.value = _uiState.value.copy(locationError = error.message ?: "库位配置加载失败，请重试")
            })
        }
    }

    private fun locationReadyForSubmission(): Boolean {
        val state = _uiState.value
        if (state.pendingSubmissionId != null) return true
        val error = when {
            state.locationEnabled == null -> "请先联网确认库位配置，再提交"
            state.locationEnabled == true && (state.selectedLocation.isBlank() ||
                state.scanLines.any { it.location_code != state.selectedLocation }) -> "请先选择本单库位，全部明细必须属于同一库位"
            else -> null
        }
        if (error != null) _uiState.value = state.copy(error = error)
        return error == null
    }

    /**
     * AI-MOB-OFFLINE-01：观察离线队列计数，驱动页面"待同步"提示条。
     *
     * 断网提交的数据已安全暂存，必须让作业员**看见**这个事实：
     * 否则他会以为提交失败而重扫一遍，反而制造重复单据。
     */
    init {
        // BUG-2026-09-13-023：本地库不可用时 offlineQueue 为 null（降级为无离线能力），
        // 此时不订阅计数流，页面按"无待同步"呈现，不得因此崩溃。
        // 注意：init 块内不允许 `return`（'return' is prohibited here），只能以 if 包裹。
        val queue = repository.offlineQueue
        if (queue != null) {
            viewModelScope.launch {
                queue.displayState.collect { snapshot ->
                    val display = snapshot.forSession(RetrofitClient.sessionSnapshot())
                    _uiState.value = _uiState.value.copy(
                        offlinePendingCount = display.pendingCount,
                        offlineFailedCount = display.failedCount,
                        offlineNeedsReview = display.needsReview,
                        offlineReadError = display.readError,
                        offlineSyncMessage = display.bannerMessage,
                        offlineRetryAvailable = display.canRetry
                    )
                }
            }
        }
    }

    /** AI-MOB-OFFLINE-01：人工重试全部失败记录并立即尝试补传。 */
    fun retryOfflineSync() {
        repository.offlineQueue?.retryFailed()
    }

    /**
     * AI-VOICE-OUT-F01：出库页换仓回调。
     *
     * 语音建单流程复用同一个出库 ScanViewModel，但建单草稿带着自己的仓库
     * （VoiceOutDraftViewModel.selectedWarehouse）。用户若在出库页把仓库改成别的，
     * 语音流程下次建单必须跟着变——否则"界面显示 A 仓，草稿落在 B 仓"。
     * 这里不做反向同步（语音改仓不必回写出库页），单向广播即可。
     */
    private var _onWarehouseChanged: ((WarehouseDto) -> Unit)? = null

    /** 注册出库/入库换仓监听（仅出库页需要，用于回写语音建单的仓库）。 */
    fun setOnWarehouseChanged(listener: ((WarehouseDto) -> Unit)?) {
        _onWarehouseChanged = listener
    }

    fun clearError() {
        _uiState.value = _uiState.value.copy(error = null)
    }

    fun clearSuccess() {
        _uiState.value = _uiState.value.copy(success = null)
    }

    fun clearOfflineQueuedNotice() {
        _uiState.value = _uiState.value.copy(offlineQueuedNotice = null)
    }

    fun clearScannedMaterial() {
        stockQueryJob?.cancel()
        _uiState.value = _uiState.value.copy(scannedMaterial = null, isLoading = false, error = null)
    }

    fun onStockQueryKeywordChange(keyword: String) {
        clearScannedMaterial()
        searchMaterialSuggestions(keyword, requireWarehouse = true)
    }

    fun searchMaterialSuggestions(keyword: String, requireWarehouse: Boolean = false) {
        val normalizedKeyword = keyword.trim()
        val warehouse = _uiState.value.selectedWarehouse?.code
        clearMaterialSuggestions()
        if (normalizedKeyword.isEmpty() || (requireWarehouse && warehouse.isNullOrBlank())) return

        val searchSequence = materialSearchSequence
        val owner = RetrofitClient.sessionSnapshot()
        materialSearchJob = viewModelScope.launch {
            delay(180)
            _uiState.value = _uiState.value.copy(materialSuggestionsLoading = true)
            val result = repository.searchMaterialMatches(normalizedKeyword, warehouse)
            kotlinx.coroutines.currentCoroutineContext().ensureActive()
            if (searchSequence != materialSearchSequence ||
                owner.generation != RetrofitClient.sessionSnapshot().generation) return@launch
            val matches = result.getOrNull()
            _uiState.value = _uiState.value.copy(
                materialSuggestions = matches?.items.orEmpty(),
                truncatedMaterialTotal = matches?.takeIf { it.truncated }?.total,
                materialSuggestionsLoading = false
            )
        }
    }

    fun clearMaterialSuggestions() {
        materialSearchSequence += 1
        materialSearchJob?.cancel()
        _uiState.value = _uiState.value.copy(
            materialSuggestions = emptyList(),
            truncatedMaterialTotal = null,
            materialSuggestionsLoading = false
        )
    }

    /** Retain unconfirmed text with the same account-scoped draft as the committed lines. */
    fun setQuantityDraft(key: String, draft: QuantityDraft?) {
        if (draftEditingBlocked()) return
        val current = _uiState.value.quantityDrafts
        _uiState.value = _uiState.value.copy(quantityDrafts = if (draft == null) current - key else current + (key to draft))
        scheduleQuantityDraftPersistence()
    }

    fun clearQuantityDrafts() {
        if (draftEditingBlocked()) return
        _uiState.value = _uiState.value.copy(quantityDrafts = emptyMap())
        scheduleQuantityDraftPersistence()
    }

    private fun hasPendingQuantityRecovery(): Boolean {
        val key = editDraftKey ?: stocktakeKey
        return _uiState.value.quantityDrafts.isNotEmpty() ||
            (key != null && QuantityDraftWriteFence.recovery(key) != null)
    }

    private fun scheduleQuantityDraftPersistence() {
        editDraftKey?.let { key ->
            QuantityDraftWriteFence.record(key, editDraftSnapshot())
            QuantityDraftWriteFence.enqueue(key) { persistEditDraft() }
        } ?: stocktakeKey?.let { key ->
            QuantityDraftWriteFence.record(key, stocktakeDraftSnapshot())
            QuantityDraftWriteFence.enqueue(key) { persistStocktakeDraftNow(expectedOwnerKey = key) }
        }
    }

    fun addScanLine(incoming: ScanLine): Boolean {
        if (!incoming.quantity.isFinite() || incoming.quantity < 0.0 || incoming.quantity > 1e12 ||
            (editDraftOperation != null && incoming.quantity == 0.0)) {
            _uiState.value = _uiState.value.copy(error = "数量超出允许范围，请重新输入")
            return false
        }
        if (_uiState.value.isLoading) return false
        if (draftEditingBlocked()) return false
        val archived = checkedMaterial?.takeIf {
            it.code == incoming.material_code && checkedWarehouse == _uiState.value.selectedWarehouse?.code &&
                checkedOwnerGeneration == RetrofitClient.sessionSnapshot().generation
        }
        checkedMaterial = null
        val detail = archived?.let { incoming.copy(material_name = it.name, material_spec = it.spec,
            material_brand = it.brand, material_unit = it.unit) } ?: incoming
        val line = if (editDraftOperation != null) detail.copy(location_code =
            if (_uiState.value.locationEnabled == false) null else _uiState.value.selectedLocation.ifBlank { null }) else detail
        val current = _uiState.value.scanLines.toMutableList()
        val existingIndex = current.indexOfFirst { it.material_code == line.material_code && it.location_code.orEmpty() == line.location_code.orEmpty() }
        if ((line.material_unit ?: current.getOrNull(existingIndex)?.material_unit)?.trim() == "台" && line.quantity % 1.0 != 0.0) {
            _uiState.value = _uiState.value.copy(error = "设备数量必须为整台，请输入整数。")
            return false
        }
        val previousQuantity = current.getOrNull(existingIndex)?.quantity
        if (existingIndex >= 0) {
            val existing = current[existingIndex]
            if (existing.quantity + line.quantity > 1e12) {
                _uiState.value = _uiState.value.copy(error = "累计数量超出允许范围")
                return false
            }
            val combined = existing.quantity.toBigDecimal().add(line.quantity.toBigDecimal()).toDouble()
            current[existingIndex] = existing.copy(quantity = combined)
        } else {
            current.add(line)
        }
        val state = _uiState.value
        if (state.selectedCheckOrder != null) {
            stocktakeSourceCheckId = state.selectedCheckOrder.id
            stocktakeSourceWarehouse = state.selectedWarehouse?.code ?: stocktakeSourceWarehouse
        }
        _uiState.value = state.copy(
            scanLines = current,
            undoLine = if (existingIndex >= 0) current[existingIndex] else line,
            undoQuantity = previousQuantity,
            pendingQrRequestId = null,
            scanFeedback = if (_uiState.value.materialWarnings[line.material_code] == MATERIAL_PENDING) {
                "${line.material_code} 待校验，联网后核对"
            } else if (existingIndex >= 0) {
                "${line.material_code} 已累计 ${formatQuantity(current[existingIndex].quantity)}（本次 +${formatQuantity(line.quantity)}）"
            } else {
                "${line.material_code} 已加入 ${formatQuantity(line.quantity)}"
            },
            totalQuantity = current.sumOf { it.quantity }
        )

        if (archived == null && _uiState.value.materialWarnings[line.material_code] != MATERIAL_PENDING &&
            (line.material_name.isNullOrBlank() || line.material_spec.isNullOrBlank())) {
            enrichScanLineMaterial(line.material_code)
        }
        return true
    }

    fun undoLastAddition() {
        val state = _uiState.value
        val line = state.undoLine ?: return
        if (draftEditingBlocked() || state.quantityDrafts.isNotEmpty() ||
            state.pendingQrRequestId != null || state.outboundQrSession != null || activeMaterialChecks > 0) return
        val actual = state.scanLines.singleOrNull { it.material_code == line.material_code &&
            it.location_code.orEmpty() == line.location_code.orEmpty() && it.quantity == line.quantity } ?: return
        if (state.undoQuantity == null) removeScanLine(actual)
        else if (!updateScanLineQuantity(actual, state.undoQuantity, allowZero = true)) return
        _uiState.value = _uiState.value.copy(scanFeedback = "已撤销上次添加 · " + line.material_code,
            undoLine = null, undoQuantity = null)
    }

    private var scanEntryGeneration = 0L
    private var activeMaterialChecks = 0
    private var checkedMaterial: MaterialDto? = null
    private var checkedWarehouse: String? = null
    private var checkedOwnerGeneration = -1L

    /** 返回 null 表示在线可办，待校验可离线登记，其他信息由操作人核对。 */
    internal suspend fun checkScanInput(code: String, checkId: Long? = null,
        lookup: suspend (String, String?, Long?) -> Result<MaterialDto> = repository::getMaterialInfo
    ): String? {
        val state = _uiState.value
        val wh = state.selectedWarehouse?.code ?: return "请先选择仓库".also { _uiState.value = state.copy(error = it) }
        val generation = scanEntryGeneration
        val owner = RetrofitClient.sessionSnapshot()
        activeMaterialChecks++
        val response = try {
            lookup(code, wh, checkId)
        } finally {
            activeMaterialChecks--
        }
        kotlinx.coroutines.currentCoroutineContext().ensureActive()
        val current = _uiState.value
        if (generation != scanEntryGeneration || owner.generation != RetrofitClient.sessionSnapshot().generation ||
            current.selectedWarehouse?.code != wh || current.selectedLocation != state.selectedLocation ||
            checkId != null && current.selectedCheckOrder?.id != checkId || current.pendingSubmissionId != null ||
            current.isLoading) return "作业状态已变化，请重新录入"
        val warning = scanMaterialWarning(code, response, checkId)
        checkedMaterial = response.getOrNull()?.takeIf { it.code == code }
        checkedWarehouse = wh
        checkedOwnerGeneration = owner.generation
        val previous = current.materialWarnings[code]
        val chosen = if (warning == MATERIAL_PENDING && previous != null &&
            current.scanLines.any { it.material_code == code }) previous else warning
        val warnings = if (chosen == null) current.materialWarnings - code else current.materialWarnings + (code to chosen)
        val details = response.getOrNull()?.takeIf { it.code == code && !it.fromCache }
        val reviewedLines = if (details == null) current.scanLines else current.scanLines.map { line ->
            if (line.material_code != code) line else line.copy(material_name = details.name,
                material_spec = details.spec, material_brand = details.brand, material_unit = details.unit)
        }
        val stock = details?.stock
        _uiState.value = current.copy(materialWarnings = warnings,
            outboundStock = when {
                editDraftOperation != "outbound" -> current.outboundStock
                stock == null -> current.outboundStock - code
                else -> current.outboundStock + (code to stock)
            },
            scanLines = reviewedLines,
            scanFeedback = chosen?.let { "$code $it" },
            error = chosen?.takeUnless { it == MATERIAL_PENDING }?.let { "$code $it" })
        return chosen
    }

    internal suspend fun checkAndAddScanLine(line: ScanLine, checkId: Long? = null): Boolean {
        val warning = checkScanInput(line.material_code, checkId)
        return (warning == null || warning == MATERIAL_PENDING) && addScanLine(line)
    }

    private var reviewingMaterials = false

    internal suspend fun reviewScanMaterials(checkId: Long? = null): Boolean {
        val state = _uiState.value
        if (state.pendingSubmissionId != null) return true
        if (reviewingMaterials) return false
        if (activeMaterialChecks > 0) {
            _uiState.value = state.copy(error = "正在识别物料，请稍后核对")
            return false
        }
        reviewingMaterials = true
        try {
            val owner = RetrofitClient.sessionSnapshot()
            val codes = state.scanLines.map { it.material_code }.distinct()
            // 每组最多四个并发查档，所有响应仍通过原校验，按清单顺序报告首个错误。
            var done = 0
            for (batch in codes.chunked(4)) {
                if (owner.generation != RetrofitClient.sessionSnapshot().generation) return false
                _uiState.value = _uiState.value.copy(reviewProgress = "正在核对 $done/${codes.size}")
                val results = coroutineScope {
                    batch.map { code ->
                        async {
                            val warning = checkScanInput(code, checkId)
                            done++
                            _uiState.value = _uiState.value.copy(reviewProgress = "正在核对 $done/${codes.size}")
                            code to warning
                        }
                    }.awaitAll()
                }
                val failed = results.firstOrNull { it.second != null && it.second != MATERIAL_PENDING }
                if (failed != null) {
                    _uiState.value = _uiState.value.copy(error = failed.first + " " + failed.second)
                    return false
                }
            }
            val current = _uiState.value
            return owner.generation == RetrofitClient.sessionSnapshot().generation &&
                state.selectedWarehouse?.code == current.selectedWarehouse?.code &&
                state.scanLines.map { it.material_code to it.quantity } == current.scanLines.map { it.material_code to it.quantity } &&
                scanMaterialsReady()
        } finally {
            reviewingMaterials = false
            checkedMaterial = null
            _uiState.value = _uiState.value.copy(reviewProgress = null)
        }
    }

    private fun scanMaterialsReady(): Boolean {
        val state = _uiState.value
        if (state.pendingSubmissionId != null) return true
        if (activeMaterialChecks > 0) {
            _uiState.value = state.copy(error = "正在校验物料，请稍后再提交")
            return false
        }
        val invalid = state.scanLines.firstOrNull {
            !it.quantity.isFinite() || it.quantity < 0 || it.quantity > 1e12 ||
                (editDraftOperation != null && it.quantity == 0.0) ||
                (it.material_unit?.trim() == "台" && it.quantity % 1.0 != 0.0)
        }
        if (invalid != null) {
            val reason = if (invalid.material_unit?.trim() == "台" && invalid.quantity % 1.0 != 0.0)
                "设备须按整台登记" else "数量无效，请核对后重试"
            _uiState.value = state.copy(error = invalid.material_code + " " + reason)
            return false
        }
        val bad = state.scanLines.firstOrNull { line ->
            state.materialWarnings[line.material_code]?.let { it != MATERIAL_PENDING } == true
        } ?: return true
        _uiState.value = state.copy(error = "${bad.material_code} ${state.materialWarnings[bad.material_code]}，请移除问题行或重新校验")
        return false
    }

    /** 连续扫码每次只计一件，与手动输入中的数量互不影响。 */
    fun addCameraScanLine(code: String, location: String?): Boolean {
        val trimmed = code.trim()
        if (trimmed.isEmpty()) return false
        return addScanLine(ScanLine(material_code = trimmed, quantity = 1.0, location_code = location))
    }

    private fun quantityDraftKey(line: ScanLine): String {
        val location = line.location_code.orEmpty()
        return "${line.material_code.length}:${line.material_code}${location.length}:$location"
    }

    fun hasPendingQuantityDraft(line: ScanLine): Boolean =
        _uiState.value.quantityDrafts.containsKey(quantityDraftKey(line))

    /** 修改清单行的确切数量；保留扫码累加语义，并拒绝覆盖打开弹窗后变化的行。 */
    fun updateScanLineQuantity(expected: ScanLine, quantity: Double, allowZero: Boolean = false): Boolean {
        if (draftEditingBlocked()) return false
        if (!quantity.isFinite() || quantity < 0.0 || ((!allowZero || editDraftOperation != null) && quantity == 0.0)) {
            _uiState.value = _uiState.value.copy(error = if (allowZero)
                "请输入大于或等于 0 的有效数量" else "请输入大于 0 的有效数量")
            return false
        }
        val current = _uiState.value.scanLines.toMutableList()
        val matches = current.indices.filter {
            current[it].material_code == expected.material_code &&
                current[it].location_code.orEmpty() == expected.location_code.orEmpty()
        }
        val index = matches.singleOrNull()
        if (index == null || current[index].quantity != expected.quantity) {
            _uiState.value = _uiState.value.copy(error = "清单已变化，请取消后重新打开修改数量")
            return false
        }
        if (quantity > 1e12) {
            _uiState.value = _uiState.value.copy(error = "数量超出允许范围")
            return false
        }
        if (current[index].material_unit?.trim() == "台" && quantity % 1.0 != 0.0) {
            _uiState.value = _uiState.value.copy(error = "设备数量必须为整台，请输入整数。")
            return false
        }
        current[index] = current[index].copy(quantity = quantity)
        val total = current.sumOf { it.quantity }
        if (!total.isFinite()) {
            _uiState.value = _uiState.value.copy(error = "数量合计过大，请重新输入")
            return false
        }
        _uiState.value = _uiState.value.copy(
            scanLines = current, undoLine = null, undoQuantity = null,
            pendingQrRequestId = null,
            quantityDrafts = _uiState.value.quantityDrafts - quantityDraftKey(expected),
            totalQuantity = total,
            error = null,
            scanFeedback = "${expected.material_code} 数量已修改为 ${formatQuantity(quantity)}"
        )
        scheduleQuantityDraftPersistence()
        return true
    }

    /** 清单中同物料行的当前数量；不存在返回 null（用于盘点重复扫码确认）。 */
    fun existingLineQuantity(code: String, location: String? = null): Double? {
        val clean = code.trim()
        val normalizedLocation = location.orEmpty()
        return _uiState.value.scanLines.firstOrNull {
            it.material_code == clean && it.location_code.orEmpty() == normalizedLocation
        }?.quantity
    }

    /**
     * 盘点重复扫码确认后"替换"为本次实盘数量：保留原行的物料名称/规格等已补全字段，
     * 仅把数量改为本次扫码数量（防误把已盘物料再次累加导致实盘数翻倍）。
     */
    fun replaceScanLineQuantity(line: ScanLine) {
        if (draftEditingBlocked()) return
        val current = _uiState.value.scanLines.toMutableList()
        val existingIndex = current.indexOfFirst { it.material_code == line.material_code && it.location_code.orEmpty() == line.location_code.orEmpty() }
        if (existingIndex >= 0) {
            current[existingIndex] = current[existingIndex].copy(quantity = line.quantity)
        } else {
            current.add(line)
        }
        _uiState.value = _uiState.value.copy(
            scanLines = current,
            totalQuantity = current.sumOf { it.quantity }
        )
        if (line.material_name.isNullOrBlank() || line.material_spec.isNullOrBlank()) {
            enrichScanLineMaterial(line.material_code)
        }
    }

    /** 异步拉取物料信息补全清单行的名称/规格/品牌（扫码进入时通常只有编码）。 */
    private fun enrichScanLineMaterial(code: String) {
        val whCode = _uiState.value.selectedWarehouse?.code
        val owner = RetrofitClient.sessionSnapshot()
        viewModelScope.launch {
            val material = repository.getMaterialInfo(code, whCode).getOrNull()?.takeIf { it.code == code }
            kotlinx.coroutines.currentCoroutineContext().ensureActive()
            if (owner.generation != RetrofitClient.sessionSnapshot().generation ||
                whCode != _uiState.value.selectedWarehouse?.code) return@launch
            material?.let {
                val enriched = _uiState.value.scanLines.map { existing ->
                    if (existing.material_code == code) {
                        existing.copy(
                            material_code = existing.material_code,
                            material_name = it.name,
                            material_spec = it.spec,
                            material_brand = it.brand,
                            material_unit = it.unit
                        )
                    } else {
                        existing
                    }
                }
                _uiState.value = _uiState.value.copy(scanLines = enriched)
            }
        }
    }

    fun removeScanLine(expected: ScanLine) {
        if (draftEditingBlocked()) return
        if (_uiState.value.isLoading) return
        val current = _uiState.value.scanLines.toMutableList()
        val index = current.indexOfFirst {
            it.material_code == expected.material_code &&
                it.location_code.orEmpty() == expected.location_code.orEmpty()
        }
        if (index < 0 || current[index].quantity != expected.quantity) {
            _uiState.value = _uiState.value.copy(scanFeedback = "明细已变化，请重新核对后移除")
            return
        }
        if (index in current.indices) {
            val needsQuantityPersistence = hasPendingQuantityRecovery()
            current.removeAt(index)
            if (current.isEmpty()) {
                stocktakeSourceCheckId = null
                stocktakeSourceWarehouse = null
            }
            _uiState.value = _uiState.value.copy(
                scanLines = current, undoLine = null, undoQuantity = null,
                stocktakeIdentityError = if (current.isEmpty()) null else _uiState.value.stocktakeIdentityError,
                pendingQrRequestId = null,
                quantityDrafts = _uiState.value.quantityDrafts - quantityDraftKey(expected),
                scanFeedback = "${expected.material_code} 已移除",
                totalQuantity = current.sumOf { it.quantity }
            )
            if (needsQuantityPersistence) scheduleQuantityDraftPersistence()
            if (stocktakeKey != null || stocktakeRestoreStarted) persistStocktakeDraft()
        }
    }

    fun clearScanLines() {
        if (_uiState.value.editDraftUnreadable) {
            clearUnreadableEditDraft()
            return
        }
        if (draftEditingBlocked(allowUnreadableClear = true)) return
        scanEntryGeneration++
        val needsQuantityPersistence = hasPendingQuantityRecovery()
        stocktakeDraftReadComplete = true
        _uiState.value = _uiState.value.copy(scanLines = emptyList(), undoLine = null, undoQuantity = null, outboundStock = emptyMap(), quantityDrafts = emptyMap(), materialWarnings = emptyMap(), totalQuantity = 0.0,
            error = if (_uiState.value.stocktakeDraftUnreadable) null else _uiState.value.error,
            outboundRemark = "", pendingQrRequestId = null, stocktakeIdentityError = null, stocktakeDraftUnreadable = false)
        stocktakeSourceWarehouse = null
        stocktakeSourceCheckId = null
        useHomeWarehouse(homeWarehouseId)
        if (needsQuantityPersistence) scheduleQuantityDraftPersistence()
        if (stocktakeKey != null || stocktakeRestoreStarted) persistStocktakeDraft()
    }

    private fun clearUnreadableEditDraft() {
        if (editDraftClearJob?.isActive == true) return
        editDraftClearJob = viewModelScope.launch {
            try {
                val operation = editDraftOperation ?: error("尚未确认原草稿类型")
                restoreMutex.withLock {
                    val key = editDraftKey ?: error("尚未确认原草稿归属")
                    repository.clearOwnedEditDraft(key, operation)
                    QuantityDraftWriteFence.discard(key)
                    editDraftKey = null
                    editDraftRestored = false
                }
                restoreEditDraft(operation)
            } catch (cancelled: CancellationException) { throw cancelled
            } catch (error: Exception) {
                _uiState.value = _uiState.value.copy(isLoading = true, editDraftUnreadable = true,
                    error = "原草稿未清空，请保留并核对：${error.message}")
            }
        }
    }

    private var homeWarehouseId: String? = null

    fun useHomeWarehouse(id: String?) {
        homeWarehouseId = id
        val state = _uiState.value
        if (id == null || state.scanLines.isNotEmpty() || state.pendingSubmissionId != null ||
            state.editDraftUnreadable || state.stocktakeDraftUnreadable ||
            stocktakeRestoreStarted && !stocktakeRestoreComplete) return
        val target = state.warehouses.firstOrNull { it.id?.toString() == id }
        if (target != null && target.code != state.selectedWarehouse?.code) {
            selectWarehouse(target)
        } else if (target == null && state.selectedWarehouse != null) {
            clearScannedMaterial()
            clearStockList()
            _uiState.value = _uiState.value.copy(selectedWarehouse = null, selectedLocation = "",
                locationEnabled = null, locationOptions = emptyList())
        }
    }

    fun loadWarehouses() {
        viewModelScope.launch {
            _uiState.value = _uiState.value.copy(warehousesLoading = true, error = null)
            val result = repository.getWarehouses()
            result.fold(
                onSuccess = { warehouses ->
                    val selected = _uiState.value.selectedWarehouse
                    val first = if (selected != null) warehouses.firstOrNull { it.code == selected.code }
                        ?: selected else if ((stocktakeRestoreStarted && !stocktakeRestoreComplete) || stocktakeSourceWarehouse != null) null
                        else if (homeWarehouseId != null) warehouses.firstOrNull { it.id?.toString() == homeWarehouseId }
                        else warehouses.singleOrNull { it.isDefault }
                    _uiState.value = _uiState.value.copy(
                        warehousesLoading = false,
                        warehouses = warehouses,
                        selectedWarehouse = first ?: _uiState.value.selectedWarehouse
                    )
                    if (first?.code != selected?.code) clearMaterialSuggestions()
                    // INV-BATCH-001-E：选择配置默认仓库后即拉取该仓进行中盘点单
                    if (first?.code != null) loadPendingCheckOrders()
                    loadLocationOptions()
                },
                onFailure = { e ->
                    _uiState.value = _uiState.value.copy(
                        warehousesLoading = false,
                        error = e.message
                    )
                }
            )
        }
    }

    // ── 2026-09-12：出库「领料部门/领料人」下拉（选填，选部门联动过滤员工） ──

    /** 拉取启用部门列表（出库页进入时调用）。 */
    fun loadDepartments() {
        viewModelScope.launch {
            _uiState.value = _uiState.value.copy(departmentsLoading = true)
            repository.getDepartments().fold(
                onSuccess = { departments ->
                    val keep = _uiState.value.selectedDepartment
                        ?.let { sel -> departments.firstOrNull { it.id == sel.id } }
                    _uiState.value = _uiState.value.copy(
                        departmentsLoading = false,
                        departments = departments,
                        selectedDepartment = if (_uiState.value.pendingSubmissionId != null)
                            _uiState.value.selectedDepartment else keep
                    )
                },
                onFailure = { e ->
                    _uiState.value = _uiState.value.copy(
                        departmentsLoading = false,
                        error = e.message
                    )
                }
            )
        }
    }

    /** 拉取员工列表；selectedDepartment 存在时按部门过滤（联动）。 */
    fun loadEmployees() {
        val department = _uiState.value.selectedDepartment?.id
        val version = ++employeeRequestVersion
        val owner = RetrofitClient.sessionSnapshot()
        viewModelScope.launch {
            _uiState.value = _uiState.value.copy(employeesLoading = true)
            repository.getEmployees(department) .let { response ->
                kotlinx.coroutines.currentCoroutineContext().ensureActive()
                if (version != employeeRequestVersion || department != _uiState.value.selectedDepartment?.id || owner.generation != RetrofitClient.sessionSnapshot().generation) return@launch
                response
            }.fold(
                onSuccess = { employees ->
                    val keep = _uiState.value.selectedEmployee
                        ?.let { sel -> employees.firstOrNull { it.id == sel.id } }
                    _uiState.value = _uiState.value.copy(
                        employeesLoading = false,
                        employees = employees,
                        selectedEmployee = if (_uiState.value.pendingSubmissionId != null)
                            _uiState.value.selectedEmployee else keep
                    )
                },
                onFailure = { e ->
                    _uiState.value = _uiState.value.copy(
                        employeesLoading = false,
                        error = e.message
                    )
                }
            )
        }
    }

    /** 选择领料部门（可传 null 清除）；换部门后联动刷新员工列表。 */
    fun selectDepartment(department: DepartmentDto?) {
        if (draftEditingBlocked()) return
        _uiState.value = _uiState.value.copy(selectedDepartment = department,
            selectedEmployee = if (_uiState.value.selectedDepartment?.id == department?.id) _uiState.value.selectedEmployee else null,
            employees = if (_uiState.value.selectedDepartment?.id == department?.id) _uiState.value.employees else emptyList())
        loadEmployees()
    }

    /** 选择领料人（可传 null 清除）。 */
    fun selectEmployee(employee: EmployeeDto?) {
        if (draftEditingBlocked()) return
        _uiState.value = _uiState.value.copy(selectedEmployee = employee)
    }

    // ── BUG-2026-09-18-008：入库「供应商」下拉 + 备注（选填） ──

    /**
     * 拉取供应商列表（入库页进入时调用）。
     *
     * 与 [loadDepartments] 同一条保守策略：已选中的供应商若在新列表里仍存在则保留，
     * 否则清空——避免主数据被改名/停用后，界面上还挂着一个后端已经不认的选项，
     * 提交时才吃「请选择有效的供应商」。草稿待复核期间（pendingSubmissionId 非空）
     * 一律**保留原选择**，因为此时禁止改单，清空会让用户无法按原内容重放。
     */
    fun loadSuppliers() {
        viewModelScope.launch {
            _uiState.value = _uiState.value.copy(suppliersLoading = true)
            repository.getSuppliers().fold(
                onSuccess = { suppliers ->
                    val keep = _uiState.value.selectedSupplier
                        ?.let { sel -> suppliers.firstOrNull { it.id == sel.id } }
                    _uiState.value = _uiState.value.copy(
                        suppliersLoading = false,
                        suppliers = suppliers,
                        selectedSupplier = if (_uiState.value.pendingSubmissionId != null)
                            _uiState.value.selectedSupplier else keep
                    )
                },
                onFailure = { e ->
                    _uiState.value = _uiState.value.copy(
                        suppliersLoading = false,
                        error = e.message
                    )
                }
            )
        }
    }

    /** 选择供应商（可传 null 清除）。 */
    fun selectSupplier(supplier: SupplierDto?) {
        if (draftEditingBlocked()) return
        _uiState.value = _uiState.value.copy(selectedSupplier = supplier)
    }

    /** 入库备注（送货单号等），与草稿同步落盘。 */
    fun onOutboundRemarkChange(value: String) {
        if (draftEditingBlocked()) return
        _uiState.value = _uiState.value.copy(outboundRemark = value, pendingQrRequestId = null)
    }

    fun selectOutboundBusinessType(businessType: String) {
        if (draftEditingBlocked()) return
        val normalized = if (businessType == "其他出库") "其他出库" else "领料单"
        val current = _uiState.value
        val nextPurpose = if (normalized == "其他出库") current.outboundPurpose.ifBlank { "其他出库" } else ""
        _uiState.value = current.copy(
            outboundBusinessType = normalized,
            outboundPurpose = nextPurpose
        )
    }

    fun onOutboundPurposeChange(value: String) {
        if (draftEditingBlocked()) return
        _uiState.value = _uiState.value.copy(outboundPurpose = value)
    }

    fun onOutboundReceiverChange(value: String) {
        if (draftEditingBlocked()) return
        _uiState.value = _uiState.value.copy(outboundReceiver = value)
    }

    fun loadOutboundQrConfig() {
        viewModelScope.launch {
            repository.getOutboundQrConfig().onSuccess { cfg ->
                _uiState.value = _uiState.value.copy(
                    outboundQrConfig = cfg,
                    outboundQrConfigLoaded = true
                )
            }
        }
    }

    fun stopOutboundQrPolling() {
        outboundQrPollJob?.cancel()
        outboundQrPollJob = null
        outboundQrCountdownJob?.cancel()
        outboundQrCountdownJob = null
    }

    fun dismissOutboundQrSession() {
        stopOutboundQrPolling()
        syncQrInteractiveGuard(false)
        _uiState.value = _uiState.value.copy(outboundQrSession = null, pendingQrRequestId = null)
    }

    private fun applyOutboundQrConfirmed(
        orderId: Long,
        orderNo: String?,
        confirmedBy: String?,
        fallbackPresetName: String = ""
    ) {
        stopOutboundQrPolling()
        syncQrInteractiveGuard(false)
        val latest = _uiState.value
        val pickerLabel = confirmedBy?.takeIf { it.isNotBlank() }
            ?: fallbackPresetName.ifBlank { "领用人" }
        val resolvedNo = orderNo?.takeIf { it.isNotBlank() }
            ?: latest.outboundQrSession?.orderNo.orEmpty()
        _uiState.value = latest.nextDocument().copy(
            outboundQrSession = null,
            pendingQrRequestId = null,
            success = "$pickerLabel 已扫码确认出库（单号：$resolvedNo）",
            offlineQueuedNotice = null,
            scanLines = emptyList(),
            outboundRemark = "",
            outboundPurpose = if (latest.outboundBusinessType == "其他出库") "其他出库" else "",
            outboundReceiver = "",
            outboundFallbackReason = null,
            outboundFallbackDetail = null,
            evidence = emptyList(),
            totalQuantity = 0.0,
            contractNo = "",
            contractSuggestions = emptyList(),
            submittedPrint = SubmittedPrintInfo(
                jobType = "out_order",
                targetId = orderId.toInt(),
                orderNo = resolvedNo
            )
        )
        clearEditDraftAsync()
        if (latest.selectedDepartment != null) loadEmployees()
        if (_uiState.value.scanLines.isEmpty()) useHomeWarehouse(homeWarehouseId)
    }

    private fun startOutboundQrLoops(orderId: Long) {
        stopOutboundQrPolling()
        syncQrInteractiveGuard(true)
        outboundQrCountdownJob = viewModelScope.launch {
            while (true) {
                delay(1000)
                val cur = _uiState.value.outboundQrSession ?: break
                if (cur.orderId != orderId || cur.status != "pending") break
                val nextSec = (cur.remainingSeconds - 1).coerceAtLeast(0)
                if (nextSec > 0) {
                    _uiState.value = _uiState.value.copy(
                        outboundQrSession = cur.copy(remainingSeconds = nextSec)
                    )
                    continue
                }
                // MOB-AUD-02：倒计时归零前主动向服务端做一次终态核实，避免临界确认被误判过期。
                var resolved = false
                repository.getOutboundQrStatus(orderId).fold(
                    onSuccess = { st ->
                        val latest = _uiState.value.outboundQrSession ?: return@fold
                        if (latest.orderId != orderId) return@fold
                        when (st.status) {
                            "confirmed" -> {
                                applyOutboundQrConfirmed(orderId, st.orderNo, st.confirmedBy, latest.presetPickerName)
                                resolved = true
                            }
                            "pending" -> {
                                val serverSec = (st.remainingSeconds ?: 0).coerceAtLeast(0)
                                if (serverSec > 0) {
                                    _uiState.value = _uiState.value.copy(
                                        outboundQrSession = latest.copy(remainingSeconds = serverSec, isPolling = true)
                                    )
                                } else {
                                    _uiState.value = _uiState.value.copy(
                                        outboundQrSession = latest.copy(
                                            remainingSeconds = 0,
                                            status = "expired",
                                            isPolling = false
                                        )
                                    )
                                    stopOutboundQrPolling()
                                    resolved = true
                                }
                            }
                            "cancelled" -> {
                                stopOutboundQrPolling()
                                syncQrInteractiveGuard(false)
                                _uiState.value = _uiState.value.copy(outboundQrSession = null, pendingQrRequestId = null)
                                clearEditDraftAsync()
                                resolved = true
                            }
                            else -> {
                                _uiState.value = _uiState.value.copy(
                                    outboundQrSession = latest.copy(
                                        remainingSeconds = 0,
                                        status = "expired",
                                        isPolling = false
                                    )
                                )
                                stopOutboundQrPolling()
                                resolved = true
                            }
                        }
                    },
                    onFailure = {
                        val latest = _uiState.value.outboundQrSession ?: return@fold
                        if (latest.orderId != orderId) return@fold
                        _uiState.value = _uiState.value.copy(
                            outboundQrSession = latest.copy(
                                remainingSeconds = 0,
                                status = "expired",
                                isPolling = false
                            )
                        )
                        stopOutboundQrPolling()
                        resolved = true
                    }
                )
                if (resolved) break
            }
        }
        outboundQrPollJob = viewModelScope.launch {
            while (true) {
                delay(2000)
                val cur = _uiState.value.outboundQrSession ?: break
                if (cur.orderId != orderId || cur.status != "pending") break
                val res = repository.getOutboundQrStatus(orderId)
                res.fold(
                    onSuccess = { st ->
                        val latest = _uiState.value.outboundQrSession ?: return@fold
                        if (latest.orderId != orderId) return@fold
                        when (st.status) {
                            "confirmed" -> {
                                applyOutboundQrConfirmed(orderId, st.orderNo, st.confirmedBy, latest.presetPickerName)
                            }
                            "expired" -> {
                                _uiState.value = _uiState.value.copy(
                                    outboundQrSession = latest.copy(
                                        status = "expired",
                                        remainingSeconds = 0,
                                        isPolling = false
                                    )
                                )
                                stopOutboundQrPolling()
                            }
                            "cancelled" -> {
                                stopOutboundQrPolling()
                                syncQrInteractiveGuard(false)
                                _uiState.value = _uiState.value.copy(outboundQrSession = null, pendingQrRequestId = null)
                                clearEditDraftAsync()
                            }
                            else -> {
                                val serverSec = st.remainingSeconds ?: latest.remainingSeconds
                                _uiState.value = _uiState.value.copy(
                                    outboundQrSession = latest.copy(
                                        remainingSeconds = serverSec.coerceAtLeast(0),
                                        isPolling = true,
                                        error = null
                                    )
                                )
                            }
                        }
                    },
                    onFailure = { e ->
                        val msg = e.message.orEmpty()
                        if (msg.contains("不存在") || msg.contains("404") || msg.contains("未生成")) {
                            stopOutboundQrPolling()
                            syncQrInteractiveGuard(false)
                            _uiState.value = _uiState.value.copy(
                                outboundQrSession = null,
                                pendingQrRequestId = null,
                                error = "该出库单已被取消或删除，请核对后重新生成"
                            )
                            clearEditDraftAsync()
                        }
                    }
                )
            }
        }
    }

    private fun clearEditDraftAsync() {
        viewModelScope.launch {
            runCatching { persistEditDraft() }
        }
    }

    /** AUD-20261206-04：恢复本地保存的扫码会话时主动核实服务端状态，防止进程被杀后仓管重复出库。 */
    private fun reconcileRestoredOutboundQrSession(orderId: Long) {
        viewModelScope.launch {
            repository.getOutboundQrStatus(orderId).fold(
                onSuccess = { st ->
                    val latest = _uiState.value.outboundQrSession ?: return@fold
                    if (latest.orderId != orderId) return@fold
                    when (st.status) {
                        "confirmed" -> {
                            applyOutboundQrConfirmed(orderId, st.orderNo, st.confirmedBy, latest.presetPickerName)
                        }
                        "pending" -> {
                            val serverSec = (st.remainingSeconds ?: latest.remainingSeconds).coerceAtLeast(0)
                            _uiState.value = _uiState.value.copy(
                                outboundQrSession = latest.copy(
                                    remainingSeconds = serverSec,
                                    status = if (serverSec <= 0) "expired" else "pending",
                                    isPolling = serverSec > 0,
                                    error = null
                                )
                            )
                            if (serverSec > 0) startOutboundQrLoops(orderId)
                        }
                        "expired" -> {
                            stopOutboundQrPolling()
                            _uiState.value = _uiState.value.copy(
                                outboundQrSession = latest.copy(
                                    status = "expired",
                                    remainingSeconds = 0,
                                    isPolling = false
                                )
                            )
                        }
                        else -> {
                            stopOutboundQrPolling()
                            syncQrInteractiveGuard(false)
                            _uiState.value = _uiState.value.copy(outboundQrSession = null, pendingQrRequestId = null)
                            clearEditDraftAsync()
                        }
                    }
                },
                onFailure = { e ->
                    val latest = _uiState.value.outboundQrSession ?: return@fold
                    if (latest.orderId != orderId) return@fold
                    val msg = e.message.orEmpty()
                    if (msg.contains("不存在") || msg.contains("404") || msg.contains("未生成")) {
                        stopOutboundQrPolling()
                        syncQrInteractiveGuard(false)
                        _uiState.value = _uiState.value.copy(outboundQrSession = null, pendingQrRequestId = null)
                        clearEditDraftAsync()
                    } else {
                        // 离线或临时超时：保留弹窗供用户重试或刷新，避免误删已提交草稿
                        _uiState.value = _uiState.value.copy(
                            outboundQrSession = latest.copy(
                                isPolling = false,
                                error = "暂无法核实扫码状态，请检查网络后点「刷新二维码」或「取消并修改」"
                            )
                        )
                    }
                }
            )
        }
    }

    fun createOutboundQrDraft(decimalConfirmation: String? = null) {
        viewModelScope.launch {
            if (!scanMaterialsReady()) return@launch
            if (!locationReadyForSubmission()) return@launch
            if (_uiState.value.isLoading) return@launch
            val state = _uiState.value
            if (state.pendingSubmissionId != null) {
                _uiState.value = state.copy(error = "上次直出提交结果待核实，请先核实原请求，不可另开扫码确认单")
                return@launch
            }
            if (state.quantityDrafts.isNotEmpty()) {
                _uiState.value = state.copy(error = "请先确定或取消数量修改")
                return@launch
            }
            if (state.outboundQrSession != null && state.outboundQrSession.status == "pending") {
                _uiState.value = state.copy(error = "当前已有待确认的扫码出库单，请先处理")
                return@launch
            }
            val warehouse = state.selectedWarehouse
            if (warehouse == null) {
                _uiState.value = state.copy(error = "请选择仓库")
                return@launch
            }
            val lines = state.scanLines
            if (lines.isEmpty()) {
                _uiState.value = state.copy(error = "请先扫描物料")
                return@launch
            }
            val draftOp = editDraftOperation
            if (draftOp != null) {
                val currentKey = try {
                    repository.editDraftKey(draftOp)
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (_: Exception) {
                    null
                }
                if (currentKey == null || currentKey != editDraftKey) {
                    _uiState.value = _uiState.value.copy(error = "登录账号或服务器已变更，请重新进入本页")
                    return@launch
                }
            }
            if (!reviewScanMaterials()) return@launch
            val qrReqId = _uiState.value.pendingQrRequestId ?: UUID.randomUUID().toString()
            _uiState.value = _uiState.value.copy(isLoading = true, error = null, pendingQrRequestId = qrReqId)
            if (editDraftKey != null) {
                persistEditDraft()
            }
            val latestState = _uiState.value
            val businessType = if (latestState.outboundBusinessType == "其他出库") "其他出库" else "领料单"
            val request = OutboundRequest(
                lines = latestState.scanLines,
                businessType = businessType,
                receiver = if (businessType == "其他出库") latestState.outboundReceiver.trim().ifBlank { null } else null,
                department = latestState.selectedDepartment?.name,
                departmentId = latestState.selectedDepartment?.id,
                picker = latestState.selectedEmployee?.name,
                employeeId = latestState.selectedEmployee?.id,
                purpose = latestState.outboundPurpose.trim().ifBlank { null },
                warehouse = warehouse.code,
                warehouseCode = warehouse.code,
                contractNo = latestState.contractNo.trim().ifBlank { null },
                remark = latestState.outboundRemark.trim().ifBlank { null },
                evidence = latestState.evidence
            )
            val result = repository.createOutboundQrDraft(request, qrReqId, decimalConfirmation)
            result.fold(
                onSuccess = { draft ->
                    val oid = draft.orderId
                    val qrB64 = draft.qrPngBase64.orEmpty()
                    if (oid == null || qrB64.isBlank()) {
                        _uiState.value = _uiState.value.copy(isLoading = false, error = "服务端未返回有效二维码，请重试")
                        return@fold
                    }
                    val ttl = (draft.ttlSeconds ?: 300).coerceAtLeast(1)
                    _uiState.value = _uiState.value.copy(
                        isLoading = false,
                        pendingQrRequestId = null,
                        outboundQrSession = OutboundQrSessionState(
                            orderId = oid,
                            orderNo = draft.orderNo.orEmpty(),
                            businessType = draft.businessType ?: businessType,
                            purpose = draft.purpose.orEmpty(),
                            warehouseLabel = "${warehouse.code} ${warehouse.name.orEmpty()}".trim(),
                            presetPickerName = draft.presetPickerName.orEmpty(),
                            lineCount = latestState.scanLines.size,
                            totalQuantity = latestState.totalQuantity,
                            qrPngBase64 = qrB64,
                            confirmUrl = draft.confirmUrl.orEmpty(),
                            expiresAt = draft.expiresAt.orEmpty(),
                            remainingSeconds = ttl,
                            ttlSeconds = ttl,
                            status = "pending",
                            isPolling = true
                        )
                    )
                    startOutboundQrLoops(oid)
                },
                onFailure = { e ->
                    if (e is WmsRepository.Companion.DecimalReviewException) {
                        pendingDecimalRetry = { token -> createOutboundQrDraft(token) }
                        _uiState.value = _uiState.value.copy(
                            isLoading = false,
                            pendingQrRequestId = null,
                            decimalReview = DecimalReviewPrompt(e.confirmation, e.actionLabel, e.message.orEmpty())
                        )
                    } else {
                        val msg = e.message.orEmpty()
                        val clearReqId = e is WmsRepository.Companion.BusinessException && e.safeToEdit
                        val friendly = if (msg.contains("网络") || msg.contains("连接") || msg.contains("超时")) {
                            "当前离线无法生成扫码确认码，请联网后重试或使用直接出库"
                        } else {
                            msg.ifBlank { "生成扫码确认码失败" }
                        }
                        _uiState.value = _uiState.value.copy(
                            isLoading = false,
                            pendingQrRequestId = if (clearReqId) null else _uiState.value.pendingQrRequestId,
                            error = friendly
                        )
                    }
                }
            )
        }
    }

    fun refreshOutboundQr() {
        val cur = _uiState.value.outboundQrSession ?: return
        if (cur.isRefreshing || cur.isCancelling) return
        viewModelScope.launch {
            _uiState.value = _uiState.value.copy(
                outboundQrSession = cur.copy(isRefreshing = true, error = null)
            )
            repository.refreshOutboundQr(cur.orderId).fold(
                onSuccess = { draft ->
                    val latest = _uiState.value.outboundQrSession ?: return@fold
                    val ttl = (draft.ttlSeconds ?: 300).coerceAtLeast(1)
                    _uiState.value = _uiState.value.copy(
                        outboundQrSession = latest.copy(
                            qrPngBase64 = draft.qrPngBase64 ?: latest.qrPngBase64,
                            confirmUrl = draft.confirmUrl ?: latest.confirmUrl,
                            expiresAt = draft.expiresAt ?: latest.expiresAt,
                            remainingSeconds = ttl,
                            ttlSeconds = ttl,
                            status = "pending",
                            isPolling = true,
                            isRefreshing = false,
                            error = null
                        )
                    )
                    startOutboundQrLoops(cur.orderId)
                },
                onFailure = { e ->
                    val msg = e.message.orEmpty()
                    if (msg.contains("已完成") || msg.contains("已确认") || msg.contains("409")) {
                        val checked = repository.getOutboundQrStatus(cur.orderId).getOrNull()
                        if (checked?.status == "confirmed") {
                            applyOutboundQrConfirmed(cur.orderId, checked.orderNo, checked.confirmedBy, cur.presetPickerName)
                            return@fold
                        }
                    }
                    val latest = _uiState.value.outboundQrSession ?: return@fold
                    _uiState.value = _uiState.value.copy(
                        outboundQrSession = latest.copy(
                            isRefreshing = false,
                            error = msg.ifBlank { "刷新二维码失败" }
                        )
                    )
                }
            )
        }
    }

    fun cancelOutboundQr() {
        val cur = _uiState.value.outboundQrSession ?: return
        if (cur.isCancelling) return
        viewModelScope.launch {
            stopOutboundQrPolling()
            _uiState.value = _uiState.value.copy(
                outboundQrSession = cur.copy(isCancelling = true, error = null)
            )
            repository.cancelOutboundQr(cur.orderId).fold(
                onSuccess = {
                    syncQrInteractiveGuard(false)
                    _uiState.value = _uiState.value.copy(
                        outboundQrSession = null,
                        pendingQrRequestId = null,
                        success = "已取消扫码确认，可继续修改明细"
                    )
                },
                onFailure = { e ->
                    val msg = e.message.orEmpty()
                    if (msg.contains("已确认") || msg.contains("已完成")) {
                        // 领料人刚刚已确认，主动拉一次最新状态闭环
                        val checked = repository.getOutboundQrStatus(cur.orderId).getOrNull()
                        if (checked?.status == "confirmed") {
                            applyOutboundQrConfirmed(cur.orderId, checked.orderNo, checked.confirmedBy, cur.presetPickerName)
                            return@fold
                        }
                    }
                    val latest = _uiState.value.outboundQrSession ?: return@fold
                    _uiState.value = _uiState.value.copy(
                        outboundQrSession = latest.copy(
                            isCancelling = false,
                            error = msg.ifBlank { "取消失败" }
                        )
                    )
                }
            )
        }
    }

    fun onInboundRemarkChange(value: String) {
        if (draftEditingBlocked()) return
        _uiState.value = _uiState.value.copy(inboundRemark = value)
    }

    /** 2026-12-06 切换手机端入库业务类型（采购入库 / 其他入库含生产退料）。 */
    fun selectInboundBusinessType(businessType: String) {
        if (draftEditingBlocked()) return
        val normalized = if (businessType == "其他入库") "其他入库" else "采购入库"
        val current = _uiState.value
        val nextPurpose = if (normalized == "其他入库" && current.inboundPurpose.isBlank()) {
            "生产退料"
        } else {
            current.inboundPurpose
        }
        _uiState.value = current.copy(
            inboundBusinessType = normalized,
            inboundPurpose = nextPurpose
        )
    }

    /** 2026-12-06 其他入库用途（如生产退料 / 盘盈补录 / 样品归还 / 其他入库）。 */
    fun onInboundPurposeChange(value: String) {
        if (draftEditingBlocked()) return
        _uiState.value = _uiState.value.copy(inboundPurpose = value.take(100))
    }

    // ── INV-BATCH-001-E：盘点单选单（电脑端创建进行中盘点单后手机选择） ──

    /** 拉取当前所选仓库的进行中盘点单列表。 */
    fun loadPendingCheckOrders() {
        val code = _uiState.value.selectedWarehouse?.code ?: return

        val version = ++checkOrderRequestVersion
        val owner = RetrofitClient.sessionSnapshot()
        viewModelScope.launch {
            _uiState.value = _uiState.value.copy(checkOrdersLoading = true, checkOrdersError = null)
            repository.loadPendingCheckOrders(code) .let { response ->
                kotlinx.coroutines.currentCoroutineContext().ensureActive()
                if (version != checkOrderRequestVersion || code != _uiState.value.selectedWarehouse?.code || owner.generation != RetrofitClient.sessionSnapshot().generation) return@launch
                response
            }.fold(
                onSuccess = { orders ->
                    val selected = _uiState.value.selectedCheckOrder
                    val boundId = selected?.id ?: stocktakeSourceCheckId
                    val keep = orders.firstOrNull { it.id == boundId }
                    _uiState.value = _uiState.value.copy(
                        checkOrdersLoading = false,
                        checkOrders = orders,
                        selectedCheckOrder = if (_uiState.value.pendingSubmissionId != null) selected else keep,
                        stocktakeIdentityError = if (stocktakeSourceCheckId != null && keep == null &&
                            _uiState.value.scanLines.isNotEmpty()) "原盘点单已不可用，请保留清单并核实" else null
                    )
                },
                onFailure = { e ->
                    _uiState.value = _uiState.value.copy(
                        checkOrdersLoading = false,
                        checkOrders = emptyList(),
                        selectedCheckOrder = if (_uiState.value.pendingSubmissionId != null || stocktakeSourceCheckId != null)
                            _uiState.value.selectedCheckOrder else null,
                        // AI-APP-FIX-201：失败必须留在弹窗里可见（Snackbar 被弹窗
                        // 遮挡且一闪而过，用户会误以为"该仓没有进行中盘点单"）。
                        checkOrdersError = e.message ?: "加载失败"
                    )
                }
            )
        }
    }

    /** 选中一张进行中盘点单（结果统一挂到该单，由电脑端完成统一出调整草稿）。 */
    fun selectCheckOrder(order: CheckOrderDto) {
        if (draftEditingBlocked() || !canChangeQuantityContext(_uiState.value.selectedCheckOrder?.id != order.id)) return
        val current = _uiState.value
        if (current.scanLines.isNotEmpty() && stocktakeSourceCheckId == null)
            stocktakeSourceCheckId = current.selectedCheckOrder?.id
        if (current.scanLines.isNotEmpty() && stocktakeSourceCheckId != null && stocktakeSourceCheckId != order.id) {
            _uiState.value = _uiState.value.copy(error = "清单已绑定原盘点单，请先提交或明确清空后再换单")
            return
        }
        if (_uiState.value.selectedCheckOrder?.id != order.id) scanEntryGeneration++
        if (current.scanLines.isNotEmpty()) {
            stocktakeSourceCheckId = order.id
            stocktakeSourceWarehouse = current.selectedWarehouse?.code ?: stocktakeSourceWarehouse
        }
        _uiState.value = current.copy(selectedCheckOrder = order, stocktakeIdentityError = null)
    }

    fun selectWarehouse(warehouse: WarehouseDto) {
        val current = _uiState.value
        if (current.scanLines.isNotEmpty() &&
            current.selectedWarehouse?.code != null && current.selectedWarehouse.code != warehouse.code) {
            _uiState.value = current.copy(error = "清单已锁定${current.selectedWarehouse.name.orEmpty()}，请先提交或放弃并清空清单后换仓")
            return
        }
        if (_uiState.value.selectedWarehouse?.code != warehouse.code && stockQueryJob?.isActive == true) {
            clearScannedMaterial()
        }
        if (draftEditingBlocked() || !canChangeQuantityContext(_uiState.value.selectedWarehouse?.code != warehouse.code)) return
        if (stocktakeSourceWarehouse != null && _uiState.value.scanLines.isNotEmpty() && stocktakeSourceWarehouse != warehouse.code) {
            _uiState.value = _uiState.value.copy(error = "恢复的清单属于原仓库，请先核对或清空后重新盘点")
            return
        }
        val changed = _uiState.value.selectedWarehouse?.code != warehouse.code
        val refreshList = changed && (current.stockListLoaded || current.stockListLoading || current.stockListLoadingMore)
        if (changed) {
            scanEntryGeneration++
            clearStockList()
        }
        _uiState.value = _uiState.value.copy(
            selectedWarehouse = warehouse,
            outboundStock = if (changed) emptyMap() else current.outboundStock,
            previousSupplier = if (changed) null else current.previousSupplier,
            previousEmployee = if (changed) null else current.previousEmployee,
            previousDepartment = if (changed) null else current.previousDepartment,
            selectedLocation = if (changed) "" else _uiState.value.selectedLocation,
            locationEnabled = if (changed) null else _uiState.value.locationEnabled,
            locationOptions = if (changed) emptyList() else _uiState.value.locationOptions,
            locationError = if (changed) null else _uiState.value.locationError,
            scannedMaterial = if (changed) null else _uiState.value.scannedMaterial,
            error = if (changed) null else _uiState.value.error,
            scanLines = if (changed && editDraftOperation != null)
                _uiState.value.scanLines.map { it.copy(location_code = null) } else _uiState.value.scanLines,
            checkOrders = if (changed) emptyList() else _uiState.value.checkOrders,
            selectedCheckOrder = if (changed) null else _uiState.value.selectedCheckOrder
        )
        if (changed) {
            clearMaterialSuggestions()
            loadLocationOptions()
            _onWarehouseChanged?.invoke(warehouse)
            loadPendingCheckOrders()
            if (refreshList) loadStockList()
        }
    }

    // ── AI-MOB-STOCK-F01：查库存列表模式（分页，复用 /api/mobile/stock/query） ──

    /**
     * 列表模式查询首屏（重置分页）。
     *
     * 仓库必填（AGENTS.md 第二节）：未选仓时不发请求，给出明确提示而非拉全量
     * 或用空数据误导。关键词为空表示"该仓全部物料"，由服务端分页返回。
     */
    fun loadStockList(keyword: String? = null) {
        val warehouse = _uiState.value.selectedWarehouse
        if (warehouse == null) {
            _uiState.value = _uiState.value.copy(
                stockListError = "请先选择仓库后再查询库存",
                stockListLoaded = false
            )
            return
        }
        val whParam = warehouse.code?.takeIf { it.isNotBlank() } ?: warehouse.name.orEmpty()
        if (whParam.isBlank()) {
            _uiState.value = _uiState.value.copy(stockListError = "所选仓库缺少编码，请重新选择仓库")
            return
        }
        if (keyword != null && keyword != _uiState.value.stockListKeyword) onStockListKeywordChange(keyword)
        val state = _uiState.value
        val kw = state.stockListKeyword
        val generation = RetrofitClient.sessionSnapshot().generation
        // P2-2：先取消上一个列表请求再发新的，并用序号丢弃迟到响应
        val seq = ++stockListSequence
        stockListJob?.cancel()
        _uiState.value = _uiState.value.copy(
            stockListKeyword = kw,
            stockListLoading = true,
            stockListError = null,
            stockListItems = emptyList(),
            stockListPage = 0,
            stockListTotalPages = 0,
            stockListTotal = 0,
            // 翻页请求可能还在飞，这里必须一并复位，否则它失败后没人把
            // 底部转圈关掉（其响应已因序号过期被丢弃）
            stockListLoadingMore = false,
            stockListKeywordMaterialTotal = null,
            stockListServerTime = null,
            stockListLoaded = false
        )
        stockListJob = viewModelScope.launch {
            repository.queryStockPage(
                whParam, kw.trim(), page = 1, pageSize = STOCK_LIST_PAGE_SIZE,
                sort = state.stockListSort.takeIf { it.isNotBlank() },
                stockFilter = state.stockListFilter.takeIf { it.isNotBlank() }
            )
                .fold(
                    onSuccess = { data ->
                        if (isCurrentStockList(seq, warehouse, generation)) {
                            _uiState.value = _uiState.value.copy(
                                stockListLoading = false,
                                stockListItems = data.items,
                                stockListPage = data.page,
                                stockListTotalPages = data.totalPages,
                                stockListTotal = data.total,
                                stockListKeywordMaterialTotal = data.keywordMaterialTotal,
                                stockListServerTime = data.serverTime,
                                stockListLoaded = true
                            )
                        }
                    },
                    onFailure = { e ->
                        if (isCurrentStockList(seq, warehouse, generation)) {
                            _uiState.value = _uiState.value.copy(
                                stockListLoading = false,
                                stockListError = e.message ?: "加载失败",
                                stockListLoaded = true
                            )
                        }
                    }
                )
        }
    }

    /**
     * 列表模式加载下一页（滚动到底部触发）。
     *
     * R1：显式按 total_pages 翻页合并，不把默认 page_size 当业务上限。
     * 已在加载中或已是最后一页时直接返回（幂等，避免重复请求）。
     */
    fun loadMoreStockList() {
        val state = _uiState.value
        if (state.stockListLoading || state.stockListLoadingMore) return
        if (state.stockListPage <= 0 || state.stockListPage >= state.stockListTotalPages) return
        val warehouse = state.selectedWarehouse ?: return
        val whParam = warehouse.code?.takeIf { it.isNotBlank() } ?: warehouse.name.orEmpty()
        if (whParam.isBlank()) return
        val nextPage = state.stockListPage + 1
        // 序号在 loadStockList 里自增；用户改了关键词/排序后本页结果即为过期，
        // 不能再往新列表上追加（否则会出现"搜 A 却混入 B 的物料"）。
        val seq = stockListSequence
        val generation = RetrofitClient.sessionSnapshot().generation
        _uiState.value = state.copy(stockListLoadingMore = true)
        stockListJob = viewModelScope.launch {
            repository.queryStockPage(
                whParam, state.stockListKeyword.trim(), page = nextPage,
                pageSize = STOCK_LIST_PAGE_SIZE,
                sort = state.stockListSort.takeIf { it.isNotBlank() },
                stockFilter = state.stockListFilter.takeIf { it.isNotBlank() }
            ).fold(
                onSuccess = { data ->
                    if (isCurrentStockList(seq, warehouse, generation)) {
                        _uiState.value = _uiState.value.copy(
                            stockListLoadingMore = false,
                            // 追加去重，避免翻页期间数据变动导致重复行
                            stockListItems = (_uiState.value.stockListItems + data.items)
                                .distinctBy { it.id },
                            stockListPage = data.page,
                            // total_pages 每页都取：它是翻页边界判定依据，数据变动时需随之更新
                            stockListTotalPages = data.totalPages,
                            // 数据截止时间每页都刷新（用户看到的是最新一页的时点）
                            stockListServerTime = data.serverTime,
                            // BUG-2026-09-12-004（R1）：总数在首页确定后不再被翻页响应覆盖。
                            // 服务端 total 为全量 count()、跨页恒定，但本字段是"共 N 条"统计值，
                            // 语义上应与分页解耦（R1：汇总统计必须与分页解耦）。此处用
                            // takeIf 保护：本页返回 0（字段缺失/异常）时不覆盖既有值，
                            // 避免非空原生类型反序列化缺省为 0 导致统计静默归零。
                            stockListTotal = data.total.takeIf { it > 0 }
                                ?: _uiState.value.stockListTotal
                        )
                    }
                },
                onFailure = { e ->
                    if (isCurrentStockList(seq, warehouse, generation)) {
                        _uiState.value = _uiState.value.copy(
                            stockListLoadingMore = false,
                            stockListError = e.message ?: "加载失败"
                        )
                    }
                }
            )
        }
    }

    /** 列表模式关键词变化（仅更新输入框值，由页面防抖后调用 loadStockList 触发查询）。 */
    fun onStockListKeywordChange(text: String) {
        val state = _uiState.value
        // 从扫码详情清空时，底层列表的关键词可能本来就是空的。
        if (state.stockListKeyword == text && text.isNotBlank()) return
        clearStockList()
        _uiState.value = _uiState.value.copy(stockListKeyword = text)
    }

    /**
     * AI-MOB-STOCK-F02：切换排序方式并重新查询。
     *
     * 排序在服务端对**全集**生效（不是只排当前页），故必须回到第 1 页重新拉取，
     * 不能只重排本地已加载的 items——那样用户看到的仍是"本页重排"的假排序。
     */
    fun setStockListSort(sort: String) {
        if (_uiState.value.stockListSort == sort) return
        _uiState.value = _uiState.value.copy(stockListSort = sort)
        loadStockList()
    }

    /** AI-MOB-STOCK-F02：切换库存筛选并重新查询（同为服务端全量筛选，回到第 1 页）。 */
    fun setStockListFilter(filter: String) {
        if (_uiState.value.stockListFilter == filter) return
        _uiState.value = _uiState.value.copy(stockListFilter = filter)
        loadStockList()
    }

    /** 切仓后清空列表结果，避免显示上一个仓库的数据误导用户。 */
    fun clearStockList() {
        stockListSequence++
        stockListJob?.cancel()
        _uiState.value = _uiState.value.copy(
            stockListLoading = false,
            stockListLoadingMore = false,
            stockListKeywordMaterialTotal = null,
            stockListServerTime = null,
            stockListItems = emptyList(),
            stockListPage = 0,
            stockListTotalPages = 0,
            stockListTotal = 0,
            stockListLoaded = false,
            stockListError = null
        )
    }

    private fun isCurrentStockList(sequence: Int, warehouse: WarehouseDto, generation: Long): Boolean {
        val selected = _uiState.value.selectedWarehouse
        return sequence == stockListSequence && selected?.id == warehouse.id &&
            selected?.code == warehouse.code && generation == RetrofitClient.sessionSnapshot().generation
    }

    fun clearStockListError() {
        _uiState.value = _uiState.value.copy(stockListError = null)
    }

    // ── 合同编号（出库选填）快速匹配 ──

    /** 输入变化时调用：防抖 180ms 后模糊搜索合同（片段如 0709 可匹配 HD260709）。 */
    fun onContractNoChange(text: String) {
        if (draftEditingBlocked()) return
        _uiState.value = _uiState.value.copy(contractNo = text)
        val keyword = text.trim()
        val searchSequence = ++contractSearchSequence
        contractSearchJob?.cancel()
        if (keyword.isBlank()) {
            _uiState.value = _uiState.value.copy(
                contractSuggestions = emptyList(),
                contractSuggestionsLoading = false
            )
            return
        }
        contractSearchJob = viewModelScope.launch {
            delay(180)
            _uiState.value = _uiState.value.copy(contractSuggestionsLoading = true)
            repository.searchContracts(keyword).fold(
                onSuccess = { contracts ->
                    if (searchSequence == contractSearchSequence) {
                        _uiState.value = _uiState.value.copy(
                            contractSuggestions = contracts,
                            contractSuggestionsLoading = false
                        )
                    }
                },
                onFailure = {
                    if (searchSequence == contractSearchSequence) {
                        _uiState.value = _uiState.value.copy(
                            contractSuggestions = emptyList(),
                            contractSuggestionsLoading = false
                        )
                    }
                }
            )
        }
    }

    /** 选中建议项：回填完整合同编号并收起建议列表。 */
    fun selectContract(contract: ContractDto) {
        if (draftEditingBlocked()) return
        contractSearchSequence += 1
        contractSearchJob?.cancel()
        _uiState.value = _uiState.value.copy(
            contractNo = contract.contractNo.orEmpty(),
            contractSuggestions = emptyList(),
            contractSuggestionsLoading = false
        )
    }

    fun clearContractSuggestions() {
        contractSearchSequence += 1
        contractSearchJob?.cancel()
        _uiState.value = _uiState.value.copy(
            contractSuggestions = emptyList(),
            contractSuggestionsLoading = false
        )
    }

    fun searchMaterialByCode(code: String, onResult: (Boolean) -> Unit = {}) {
        runStockQuery(code, allowFuzzy = false, onResult = onResult)
    }

    /** 查询全公司档案候选。仓库库存由点选后的精确查询取得。 */
    fun searchStockArchive(keyword: String) {
        val text = keyword.trim()
        if (text.isEmpty()) return
        clearScannedMaterial()
        clearMaterialSuggestions()
        val owner = RetrofitClient.sessionSnapshot()
        val warehouse = _uiState.value.selectedWarehouse?.code
        _uiState.value = _uiState.value.copy(isLoading = true)
        stockQueryJob = viewModelScope.launch {
            val result = repository.searchMaterialMatches(text)
            kotlinx.coroutines.currentCoroutineContext().ensureActive()
            if (owner.generation != RetrofitClient.sessionSnapshot().generation ||
                warehouse != _uiState.value.selectedWarehouse?.code) {
                _uiState.value = _uiState.value.copy(isLoading = false)
                return@launch
            }
            val matches = result.getOrNull()
            _uiState.value = _uiState.value.copy(
                isLoading = false,
                materialSuggestions = matches?.items.orEmpty().map { it.copy(stock = null) },
                truncatedMaterialTotal = matches?.takeIf { it.truncated }?.total,
                error = result.exceptionOrNull()?.message
            )
        }
    }

    fun queryMaterialByKeyword(keyword: String) {
        runStockQuery(keyword, allowFuzzy = true)
    }

    /** 查库存只走当前仓。更换输入或仓库会取消上一条查询及其反馈。 */
    private fun runStockQuery(keyword: String, allowFuzzy: Boolean, onResult: (Boolean) -> Unit = {}) {
        val code = keyword.trim()
        if (code.isEmpty()) return
        clearScannedMaterial()
        clearMaterialSuggestions()
        val warehouse = _uiState.value.selectedWarehouse?.code?.takeIf { it.isNotBlank() }
        if (warehouse == null) {
            _uiState.value = _uiState.value.copy(error = "请先选择仓库后再查询库存")
            onResult(false)
            return
        }
        val owner = RetrofitClient.sessionSnapshot()
        _uiState.value = _uiState.value.copy(isLoading = true)
        stockQueryJob = viewModelScope.launch {
            val exact = repository.getMaterialInfo(code, warehouse)
            val fuzzy = if (exact.isFailure && allowFuzzy) repository.searchMaterialMatches(code, warehouse) else null
            kotlinx.coroutines.currentCoroutineContext().ensureActive()
            if (warehouse != _uiState.value.selectedWarehouse?.code ||
                owner.generation != RetrofitClient.sessionSnapshot().generation) {
                _uiState.value = _uiState.value.copy(isLoading = false)
                return@launch
            }
            val matches = fuzzy?.getOrNull()
            _uiState.value = _uiState.value.copy(
                isLoading = false,
                scannedMaterial = exact.getOrNull(),
                materialSuggestions = matches?.items.orEmpty(),
                truncatedMaterialTotal = matches?.takeIf { it.truncated }?.total,
                error = (fuzzy ?: exact).exceptionOrNull()?.message
            )
            onResult(exact.isSuccess)
        }
    }

    fun submitInbound(businessType: String? = null, decimalConfirmation: String? = null) {
        viewModelScope.launch {
            if (!scanMaterialsReady()) return@launch
            if (!locationReadyForSubmission()) return@launch
            // BUG-2026-09-12-010：防重复提交守卫。
            // 每次提交都会 newRequestId() 生成**新**幂等键，后端只能靠幂等键去重，
            // 重复触发即两张单据、库存扣两次。此前仅靠 UI 关弹窗遮蔽（时序侥幸），
            // ViewModel 层无任何防护；此处补上源头守卫（UI 层同时禁用按钮为第二道）。
            if (_uiState.value.isLoading) return@launch
            val state = _uiState.value
            val warehouse = state.selectedWarehouse
            if (warehouse == null) {
                _uiState.value = _uiState.value.copy(error = "请选择仓库")
                return@launch
            }
            val lines = state.scanLines
            if (lines.isEmpty()) {
                _uiState.value = _uiState.value.copy(error = "请先扫描物料")
                return@launch
            }
            val resolvedType = when {
                state.pendingSubmissionId != null -> state.inboundBusinessType
                !businessType.isNullOrBlank() -> businessType
                else -> state.inboundBusinessType.ifBlank { "采购入库" }
            }
            _uiState.value = _uiState.value.copy(isLoading = true, error = null)
            _uiState.value = _uiState.value.copy(inboundBusinessType = resolvedType)
            val requestId = prepareDraftSubmission() ?: return@launch
            val isOtherIn = _uiState.value.inboundBusinessType == "其他入库"
            // BUG-2026-09-18-008：单头字段随请求体下发。
            // 离线补传走的也是同一份 payloadJson，因此断网时选的供应商/备注/退料信息同样保留。
            val request = InboundRequest(
                lines = lines,
                businessType = _uiState.value.inboundBusinessType,
                warehouse = warehouse.code,
                warehouseCode = warehouse.code,
                supplierId = if (isOtherIn) null else _uiState.value.selectedSupplier?.id,
                supplier = if (isOtherIn) null else _uiState.value.selectedSupplier?.name,
                contractNo = _uiState.value.contractNo.ifBlank { null },
                purpose = if (isOtherIn) _uiState.value.inboundPurpose.ifBlank { "生产退料" } else null,
                departmentId = if (isOtherIn) _uiState.value.selectedDepartment?.id else null,
                department = if (isOtherIn) _uiState.value.selectedDepartment?.name else null,
                employeeId = if (isOtherIn) _uiState.value.selectedEmployee?.id else null,
                returner = if (isOtherIn) _uiState.value.selectedEmployee?.name else null,
                remark = _uiState.value.inboundRemark.ifBlank { null },
                evidence = _uiState.value.evidence
            )
            val result = repository.submitInbound(request, requestId, decimalConfirmation)
            result.fold(
                onSuccess = { submitResult ->
                    _uiState.value = _uiState.value.nextDocument().copy(
                        isLoading = false,
                        success = "已过账（入库单号: ${submitResult.order_no}）",
                        offlineQueuedNotice = null,
                        scanLines = emptyList(),
                        inboundRemark = "",
                        contractNo = "",
                        contractSuggestions = emptyList(),
                        evidence = emptyList(),
                        totalQuantity = 0.0,
                        submittedPrint = submitResult.id?.let {
                            SubmittedPrintInfo(
                                jobType = "in_order",
                                targetId = it,
                                orderNo = submitResult.order_no
                            )
                        }
                    )
                },
                onFailure = { e ->
                    // AI-MOB-OFFLINE-01 / AND-DEF-09：断网已入本地队列写入独立 offlineQueuedNotice，
                    // 与在线已过账 success 彻底区分，明确告知尚未过账、联网自动补传。
                    if (e is OfflineQueuedException) {
                        _uiState.value = _uiState.value.nextDocument().copy(
                            isLoading = false,
                            success = null,
                            offlineQueuedNotice = e.message,
                            submittedPrint = null,
                            error = null,
                            scanLines = emptyList(),
                            inboundRemark = "",
                            contractNo = "",
                            contractSuggestions = emptyList(),
                            evidence = emptyList(),
                            totalQuantity = 0.0
                        )
                    } else if (e is WmsRepository.Companion.DecimalReviewException) {
                        pendingDecimalRetry = { token -> submitInbound(resolvedType, token) }
                        _uiState.value = _uiState.value.copy(
                            isLoading = false,
                            decimalReview = DecimalReviewPrompt(e.confirmation, e.actionLabel, e.message.orEmpty())
                        )
                    } else {
                        _uiState.value = _uiState.value.copy(isLoading = false, error = e.message)
                    }
                }
            )
            finishDraftSubmission(result)
            if (_uiState.value.scanLines.isEmpty()) {
                if (state.selectedDepartment != null) loadEmployees()
                useHomeWarehouse(homeWarehouseId)
            }
        }
    }

    fun submitOutboundDirect(
        fallbackReason: String? = null,
        fallbackDetail: String? = null
    ) {
        if (_uiState.value.pendingSubmissionId == null) {
            _uiState.value = _uiState.value.copy(
                outboundFallbackReason = fallbackReason?.trim()?.ifBlank { null },
                outboundFallbackDetail = fallbackDetail?.trim()?.ifBlank { null }
            )
        }
        submitOutbound()
    }

    fun submitOutbound() {
        submitOutboundWithConfirmation(null)
    }

    private fun submitOutboundWithConfirmation(decimalConfirmation: String? = null) {
        viewModelScope.launch {
            if (!scanMaterialsReady()) return@launch
            if (!locationReadyForSubmission()) return@launch
            // BUG-2026-09-12-010：防重复提交守卫（同 submitInbound，重复点按＝新幂等键＝重复单据）
            if (_uiState.value.isLoading) return@launch
            val state = _uiState.value
            val warehouse = state.selectedWarehouse
            if (warehouse == null) {
                _uiState.value = _uiState.value.copy(error = "请选择仓库")
                return@launch
            }
            val lines = state.scanLines
            if (lines.isEmpty()) {
                _uiState.value = _uiState.value.copy(error = "请先扫描物料")
                return@launch
            }
            _uiState.value = _uiState.value.copy(isLoading = true, error = null)
            val requestId = prepareDraftSubmission() ?: return@launch
            val businessType = if (state.outboundBusinessType == "其他出库") "其他出库" else "领料单"
            val request = OutboundRequest(
                lines = lines,
                businessType = businessType,
                receiver = if (businessType == "其他出库") state.outboundReceiver.trim().ifBlank { null } else null,
                department = state.selectedDepartment?.name,
                departmentId = state.selectedDepartment?.id,
                picker = state.selectedEmployee?.name,
                employeeId = state.selectedEmployee?.id,
                purpose = state.outboundPurpose.trim().ifBlank { null },
                fallbackReason = _uiState.value.outboundFallbackReason?.trim()?.ifBlank { null },
                fallbackDetail = _uiState.value.outboundFallbackDetail?.trim()?.ifBlank { null },
                warehouse = warehouse.code,
                warehouseCode = warehouse.code,
                contractNo = state.contractNo.trim().ifBlank { null },
                remark = state.outboundRemark.trim().ifBlank { null },
                evidence = state.evidence
            )
            val result = repository.submitOutbound(request, requestId, replay = state.pendingSubmissionId != null, decimalConfirmation = decimalConfirmation)
            result.fold(
                onSuccess = { submitResult ->
                    _uiState.value = _uiState.value.nextDocument().copy(
                        isLoading = false,
                        success = "已过账（出库单号: ${submitResult.order_no}）",
                        offlineQueuedNotice = null,
                        pendingQrRequestId = null,
                        scanLines = emptyList(),
                        outboundRemark = "",
                        outboundPurpose = if (businessType == "其他出库") "其他出库" else "",
                        outboundReceiver = "",
                        evidence = emptyList(),
                        totalQuantity = 0.0,
                        contractNo = "",
                        contractSuggestions = emptyList(),
                        submittedPrint = submitResult.id?.let {
                            SubmittedPrintInfo(
                                jobType = "out_order",
                                targetId = it,
                                orderNo = submitResult.order_no
                            )
                        }
                    )
                },
                onFailure = { e ->
                    // AI-MOB-OFFLINE-01 / AND-DEF-09：断网已入本地队列写入独立 offlineQueuedNotice，
                    // 与在线已过账 success 彻底区分，明确告知尚未过账、联网自动补传。
                    if (e is OfflineQueuedException) {
                        _uiState.value = _uiState.value.nextDocument().copy(
                            isLoading = false,
                            success = null,
                            offlineQueuedNotice = e.message,
                            submittedPrint = null,
                            pendingQrRequestId = null,
                            error = null,
                            scanLines = emptyList(),
                            outboundRemark = "",
                            outboundPurpose = if (businessType == "其他出库") "其他出库" else "",
                            outboundReceiver = "",
                            evidence = emptyList(),
                            totalQuantity = 0.0,
                            contractNo = "",
                            contractSuggestions = emptyList()
                        )
                    } else if (e is WmsRepository.Companion.DecimalReviewException) {
                        pendingDecimalRetry = { token -> submitOutboundWithConfirmation(token) }
                        _uiState.value = _uiState.value.copy(
                            isLoading = false,
                            decimalReview = DecimalReviewPrompt(e.confirmation, e.actionLabel, e.message.orEmpty())
                        )
                    } else {
                        _uiState.value = _uiState.value.copy(isLoading = false, error = e.message)
                    }
                }
            )
            finishDraftSubmission(result)
            if (_uiState.value.scanLines.isEmpty()) {
                if (state.selectedDepartment != null) loadEmployees()
                useHomeWarehouse(homeWarehouseId)
            }
        }
    }

    /** 清除提交后待打印信息（新开一单或离开页面时调用）。 */
    fun clearSubmittedPrint() {
        _uiState.value = _uiState.value.copy(submittedPrint = null, printLoading = false)
    }

    /** 对最近一次提交成功的单据创建远程打印任务（"打印单据"按钮）。 */
    fun printSubmittedOrder() {
        viewModelScope.launch {
            if (_uiState.value.printLoading) return@launch
            val info = _uiState.value.submittedPrint ?: return@launch
            _uiState.value = _uiState.value.copy(printLoading = true, error = null, success = null)
            val result = repository.createPrintJob(
                PrintJobRequest(jobType = info.jobType, targetId = info.targetId)
            )
            result.fold(
                onSuccess = { _ ->
                    _uiState.value = _uiState.value.copy(
                        printLoading = false,
                        success = "已加入打印队列，请到桌面端打印工作站查看"
                    )
                },
                onFailure = { e ->
                    _uiState.value = _uiState.value.copy(printLoading = false, error = e.message)
                }
            )
        }
    }

    fun submitStocktake(decimalConfirmation: String? = null) {
        viewModelScope.launch {
            if (!scanMaterialsReady()) return@launch
            // BUG-2026-09-12-010：防重复提交守卫（同 submitInbound）
            if (_uiState.value.isLoading) return@launch
            if (stocktakeKey != null && runCatching { repository.stocktakeDraftKey() }.getOrNull() != stocktakeKey) {
                _uiState.value = _uiState.value.copy(error = "当前清单属于原账号，请使用原账号恢复核实")
                return@launch
            }
            val submissionOwner = RetrofitClient.sessionSnapshot()
            val state = _uiState.value
            if (state.quantityDrafts.isNotEmpty()) {
                _uiState.value = state.copy(error = "请先确定或取消数量修改")
                return@launch
            }
            if (state.stocktakeIdentityError != null && state.pendingSubmissionId == null) {
                _uiState.value = state.copy(error = state.stocktakeIdentityError)
                return@launch
            }
            val warehouse = state.selectedWarehouse
            if (warehouse == null) {
                _uiState.value = _uiState.value.copy(error = "请选择仓库")
                return@launch
            }
            val lines = state.scanLines
            if (lines.isEmpty()) {
                _uiState.value = _uiState.value.copy(error = "请先扫描盘点物料")
                return@launch
            }
            // INV-BATCH-001-E：盘点必须已选择电脑端建好的进行中盘点单
            val checkOrder = state.selectedCheckOrder
            if (checkOrder == null) {
                _uiState.value = _uiState.value.copy(
                    error = "请选择盘点单（在电脑端创建盘点单后选择，结果统一挂该单）"
                )
                return@launch
            }
            _uiState.value = _uiState.value.copy(isLoading = true, error = null)
            val stocktakeLines = lines.map { line ->
                StocktakeLine(
                    material_code = line.material_code,
                    actual_stock = line.quantity,
                    system_stock = null,
                    area = line.location_code?.trim()?.ifBlank { null }
                )
            }
            val request = StocktakeRequest(
                lines = stocktakeLines,
                mode = "scan",
                warehouse = warehouse.code,
                warehouseCode = warehouse.code,
                checkId = checkOrder.id
            )
            val stored = try { repository.pendingNativeWrites().singleOrNull { it.operation == "stocktake" } }
                catch (cancelled: CancellationException) { throw cancelled }
                catch (error: Exception) {
                    _uiState.value = _uiState.value.copy(isLoading = false, error = "原请求无法读取，请保留清单：${error.message}")
                    return@launch
                }
            val previousPendingId = state.pendingSubmissionId
            val requestId = previousPendingId ?: stored?.requestId ?: UUID.randomUUID().toString()
            _uiState.value = _uiState.value.copy(pendingSubmissionId = requestId)
            if (!persistStocktakeDraftNow()) {
                _uiState.value = _uiState.value.copy(
                    isLoading = false,
                    pendingSubmissionId = previousPendingId,
                    error = "盘点清单未安全保存，暂不提交"
                )
                return@launch
            }
            val result = repository.submitStocktake(request, requestId, decimalConfirmation)
            kotlinx.coroutines.currentCoroutineContext().ensureActive()
            if (submissionOwner.generation != RetrofitClient.sessionSnapshot().generation) return@launch
            result.fold(
                onSuccess = { submitResult ->
                    val msg = if (submitResult.check_no != null)
                        "已挂盘点批次（扫码单号: ${submitResult.check_no}）"
                    else "已挂盘点批次"
                    _uiState.value = _uiState.value.copy(
                        isLoading = false,
                        success = "$msg，已登记实盘，库存尚未调整",
                        offlineQueuedNotice = null,
                        pendingSubmissionId = null,
                        scanLines = emptyList(),
                        totalQuantity = 0.0
                    )
                    // BUG-2026-09-03-003：提交成功即清除断点续盘草稿，防止下次进入盘点误恢复
                    persistStocktakeDraftNow()
                },
                onFailure = { e ->
                    // AI-MOB-OFFLINE-01 / AND-DEF-09：断网已入本地队列写入独立 offlineQueuedNotice，
                    // 与在线提交成功彻底区分，明确告知尚未上传、联网自动补传。
                    if (e is OfflineQueuedException) {
                        _uiState.value = _uiState.value.copy(
                            isLoading = false,
                            success = null,
                            offlineQueuedNotice = e.message,
                            error = null,
                            pendingSubmissionId = null,
                            scanLines = emptyList(),
                            totalQuantity = 0.0
                        )
                    } else if (e is WmsRepository.Companion.DecimalReviewException) {
                        pendingDecimalRetry = { token -> submitStocktake(token) }
                        _uiState.value = _uiState.value.copy(
                            isLoading = false,
                            decimalReview = DecimalReviewPrompt(e.confirmation, e.actionLabel, e.message.orEmpty())
                        )
                    } else {
                        _uiState.value = _uiState.value.copy(isLoading = false, error = e.message)
                    }
                }
            )
            val failure = result.exceptionOrNull()
            if (result.isSuccess || failure is OfflineQueuedException) {
                _uiState.value = _uiState.value.copy(undoLine = null, undoQuantity = null, scanFeedback = null,
                    materialWarnings = emptyMap())
                stocktakeSourceWarehouse = null
                stocktakeSourceCheckId = null
            }
            if (failure is WmsRepository.Companion.BusinessException && failure.safeToEdit)
                _uiState.value = _uiState.value.copy(pendingSubmissionId = null)
            persistStocktakeDraftNow()
            if (result.isSuccess) repository.acknowledgeNativeWrite("stocktake", requestId)
        }
    }

    // ============ 断点续盘（BUG-2026-09-03-003） ============

    private fun stocktakeDraftSnapshot(): StocktakeDraft {
        val state = _uiState.value
        return StocktakeDraft(
            warehouseCode = state.selectedWarehouse?.code ?: stocktakeSourceWarehouse,
            warehouseName = state.selectedWarehouse?.name,
            checkId = state.selectedCheckOrder?.id ?: stocktakeSourceCheckId,
            lines = state.scanLines, requestId = state.pendingSubmissionId,
            selectedArea = state.selectedLocation, quantityDrafts = state.quantityDrafts,
            materialWarnings = state.materialWarnings.filterKeys { code -> state.scanLines.any { it.material_code == code } },
            materialSpecs = state.scanLines.mapNotNull { line -> line.material_spec?.let { line.material_code to it } }.toMap(),
            materialNames = state.scanLines.mapNotNull { line -> line.material_name?.let { line.material_code to it } }.toMap(),
            materialUnits = state.scanLines.mapNotNull { line ->
                line.material_unit?.takeIf { it.isNotBlank() }?.let { quantityDraftKey(line) to it }
            }.toMap()
        )
    }

    /** 将当前盘点清单、仓库与所选盘点单写入本地草稿（盘点页在清单变化时调用）。 */
    private suspend fun persistStocktakeDraftNow(expectedOwnerKey: String? = null): Boolean = stocktakeDraftMutex.withLock {
        if (stocktakeRestoreStarted && !stocktakeRestoreComplete) return@withLock false
        if (stocktakeRestoreStarted && !stocktakeDraftReadComplete) {
            _uiState.value = _uiState.value.copy(draftSaveError = "原盘点草稿未安全读取，未自动覆盖；请先核对或明确清空")
            return@withLock false
        }
        return@withLock try {
            val currentKey = expectedOwnerKey ?: repository.stocktakeDraftKey()
            val key = stocktakeKey ?: currentKey.also { stocktakeKey = it }
            check(key == currentKey) { "账号已变化，原盘点草稿保持不变，请使用原账号恢复" }
            val version = QuantityDraftWriteFence.version(key)
            val snapshot = stocktakeDraftSnapshot()
            repository.saveStocktakeDraft(snapshot, key)
            QuantityDraftWriteFence.saved(key, version)
            _uiState.value = _uiState.value.copy(draftSaveError = null)
            true
        } catch (cancelled: CancellationException) { throw cancelled
        } catch (error: Exception) {
            _uiState.value = _uiState.value.copy(draftSaveError = "盘点清单未保存，请勿退出：${error.message}")
            false
        }
    }

    fun persistStocktakeDraft() { viewModelScope.launch { persistStocktakeDraftNow() } }

    fun clearStocktakeDraft() {
        viewModelScope.launch {
            val key = stocktakeKey ?: repository.stocktakeDraftKey()
            QuantityDraftWriteFence.await(key)
            stocktakeDraftMutex.withLock {
                repository.clearStocktakeDraft(key)
                QuantityDraftWriteFence.discard(key)
            }
        }
    }

    fun maybeRestoreStocktakeDraft() {
        if (stocktakeRestoreStarted) return
        stocktakeRestoreStarted = true
        _uiState.value = _uiState.value.copy(isLoading = true)
        viewModelScope.launch {
            try {
                val key = repository.stocktakeDraftKey()
                QuantityDraftWriteFence.await(key)
                stocktakeKey = key
                val storedDraft = repository.loadStocktakeDraft(key)
                val recovery = QuantityDraftWriteFence.recovery(key) as? StocktakeDraft
                val draft = recovery ?: storedDraft
                if (draft == null || draft.lines.isEmpty()) {
                    stocktakeDraftReadComplete = true
                    val legacy = repository.hasUnownedStocktakeDraft()
                    stocktakeRestoreComplete = true
                    _uiState.value = _uiState.value.copy(isLoading = false,
                        success = if (legacy) "本机保留历史盘点草稿，缺少账号来源，未自动恢复；请联系维护人员核对归属，勿重复录入" else null)
                    if (_uiState.value.warehouses.isNotEmpty() && _uiState.value.selectedWarehouse == null) {
                        val options = _uiState.value.warehouses
                        val defaultWarehouse = if (homeWarehouseId != null) options.singleOrNull { it.id?.toString() == homeWarehouseId }
                            else options.singleOrNull { it.isDefault }
                        _uiState.value = _uiState.value.copy(selectedWarehouse = defaultWarehouse)
                        if (defaultWarehouse?.code != null) {
                            loadPendingCheckOrders()
                        }
                    }
                    return@launch
                }
                stocktakeSourceWarehouse = draft.warehouseCode
                stocktakeSourceCheckId = draft.checkId
                val restoredLines = draft.lines.map { line ->
                    line.copy(material_unit = draft.materialUnits?.get(quantityDraftKey(line)),
                        material_spec = draft.materialSpecs?.get(line.material_code),
                        material_name = draft.materialNames?.get(line.material_code))
                }
                _uiState.value = _uiState.value.copy(scanLines = restoredLines, quantityDrafts = draft.quantityDrafts.orEmpty(),
                    materialWarnings = draft.materialWarnings.orEmpty(),
                    totalQuantity = draft.lines.sumOf { it.quantity }, selectedWarehouse = null,
                    selectedCheckOrder = null, selectedLocation = draft.selectedArea.orEmpty(),
                    pendingSubmissionId = draft.requestId, stocktakeDraftUnreadable = false,
                    draftSaveError = if (recovery != null) "数量输入尚未保存到本机，请勿退出" else null)
                stocktakeDraftReadComplete = true
                val warehouses = if (_uiState.value.warehouses.isNotEmpty()) _uiState.value.warehouses
                    else repository.getWarehouses().getOrThrow()
                val warehouse = warehouses.singleOrNull { it.code == draft.warehouseCode }
                _uiState.value = _uiState.value.copy(warehouses = warehouses, selectedWarehouse = warehouse)
                if (warehouse == null) {
                    // A pending request may already have succeeded; retain its exact warehouse for receipt verification.
                    if (draft.requestId != null && !draft.warehouseCode.isNullOrBlank())
                        _uiState.value = _uiState.value.copy(selectedWarehouse = WarehouseDto(null, draft.warehouseCode, draft.warehouseName))
                    else throw IllegalStateException("原盘点仓库已停用或不存在，请保留清单核对，不可改挂其他仓库")
                }
                if (draft.checkId != null) {
                    val orders = warehouse?.code?.let { repository.loadPendingCheckOrders(it).getOrThrow() }.orEmpty()
                    val check = orders.singleOrNull { it.id == draft.checkId }
                    if (check == null && draft.requestId == null)
                        throw IllegalStateException("原盘点单已不在进行中列表，请保留清单核对")
                    _uiState.value = _uiState.value.copy(checkOrders = orders,
                        selectedCheckOrder = check ?: CheckOrderDto(draft.checkId, "待核实 #${draft.checkId}"))
                } else if (warehouse?.code != null) {
                    loadPendingCheckOrders()
                }
                _uiState.value = _uiState.value.copy(success = if (draft.requestId == null)
                    "已恢复 ${warehouse?.name ?: draft.warehouseName ?: draft.warehouseCode.orEmpty()} 未提交盘点清单，请核对后继续"
                    else "已恢复待核实提交，请使用原请求核实结果")
            } catch (cancelled: CancellationException) { throw cancelled
            } catch (error: Exception) {
                _uiState.value = _uiState.value.copy(stocktakeIdentityError = error.message,
                    stocktakeDraftUnreadable = stocktakeKey != null && !stocktakeDraftReadComplete,
                    error = "盘点恢复未完成：${error.message}")
            } finally {
                stocktakeRestoreComplete = true
                _uiState.value = _uiState.value.copy(isLoading = false)
            }
        }
    }

}

/**
 * AI-MOB-STOCK-F01：查库存列表模式每页条数。
 * 与服务端 MOBILE_API_PAGE_SIZE_DEFAULT 口径一致；仅作为单页请求大小，
 * 不作业务上限（R1：按响应 total_pages 翻页取全）。
 *
 * 清单 P2-1：原为 20。仓库物料常在数百到数千，一页 20 条意味着滑到底要翻十
 * 几次，而手机一屏能放 8~10 行——改成 50（仍在服务端上限 100 之内），翻页
 * 次数降到约 1/2.5，弱网下的体感差别最明显。
 */
private const val STOCK_LIST_PAGE_SIZE = 50
