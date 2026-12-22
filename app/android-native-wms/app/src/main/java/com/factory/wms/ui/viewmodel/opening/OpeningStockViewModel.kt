package com.factory.wms.ui.viewmodel.opening

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.factory.wms.data.model.MaterialDto
import com.factory.wms.data.model.OpeningStockDto
import com.factory.wms.data.model.OpeningStockLine
import com.factory.wms.data.model.OpeningStockRequest
import com.factory.wms.data.model.OpeningStockUpdateRequest
import com.factory.wms.data.model.QuantityDraft
import com.factory.wms.data.model.WarehouseDto
import com.factory.wms.data.repository.WmsRepository
import com.factory.wms.ui.viewmodel.scan.MATERIAL_PENDING
import com.factory.wms.ui.components.DecimalReviewPrompt
import com.factory.wms.ui.viewmodel.scan.scanMaterialWarning
import kotlinx.coroutines.Job
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import com.factory.wms.data.api.RetrofitClient
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import java.time.LocalDate
import java.time.format.DateTimeFormatter
import androidx.compose.runtime.Immutable

@Immutable
data class OpeningStockUiState(
    val isLoading: Boolean = false,
    val error: String? = null,
    val success: String? = null,
    // 仓库列表
    val warehouses: List<WarehouseDto> = emptyList(),
    val warehousesLoading: Boolean = false,
    // 选中的仓库
    val selectedWarehouse: WarehouseDto? = null,
    // 建账日期（ISO yyyy-MM-dd）
    val date: String = LocalDate.now().toString(),
    // 扫码/手动录入的行，按物料合并
    val lines: List<OpeningStockLine> = emptyList(),
    val materialWarnings: Map<String, String> = emptyMap(),
    val quantityDrafts: Map<String, QuantityDraft> = emptyMap(),
    // AI-MOB-ADD-KEYWORD-01：「添加期初物料」弹窗的关键词模糊候选
    // （与查库存同口径：名称/规格/品牌都能搜）
    val materialSuggestions: List<MaterialDto> = emptyList(),
    val materialSuggestionsLoading: Boolean = false,
    val truncatedMaterialTotal: Int? = null,

    // ---- P1-C 已建账列表 ----
    /** 当前仓库已建账的明细（分页加载，滚动追加） */
    val builtItems: List<OpeningStockDto> = emptyList(),
    val builtLoading: Boolean = false,
    /** 首屏加载（区别于翻页加载），用于骨架/菊花 */
    val builtFirstLoad: Boolean = true,
    /** AI-APP-FIX-201：已建账列表首屏加载失败的持久错误（全屏错误态 + 重试） */
    val builtError: String? = null,
    val builtLoadingMore: Boolean = false,
    val builtPage: Int = 1,
    val builtTotalPages: Int = 0,
    /** 本仓建账明细条数（后端按仓库全集算，不随分页缩小 —— R1） */
    val builtTotal: Int = 0,
    /** 本仓期初数量合计（同上，全集口径） */
    val builtQuantity: Double = 0.0,
    /** 已建账列表的关键字（前端防抖后传服务端） */
    val builtKeyword: String = "",
    /** 正在编辑的明细行（弹窗） */
    val editingItem: OpeningStockDto? = null,
    /** 编辑提交中（禁用确认按钮，防重复提交） */
    val updating: Boolean = false,
    /** 超两位小数核对弹窗状态（服务端 409 DECIMAL_REVIEW） */
    val decimalReview: DecimalReviewPrompt? = null
)

class OpeningStockViewModel(application: Application) : AndroidViewModel(application) {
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

    private val repository = WmsRepository(application)

    private val _uiState = MutableStateFlow(OpeningStockUiState())
    val uiState: StateFlow<OpeningStockUiState> = _uiState.asStateFlow()

    private val dateFormatter = DateTimeFormatter.ISO_LOCAL_DATE

    // 关键词联想的防抖与竞态控制（与 ScanViewModel.searchMaterialSuggestions 同实现）
    private var materialSearchSequence = 0
    private var materialSearchJob: Job? = null

    // P1-C：已建账列表关键字筛选的防抖与竞态控制（同上策略）
    private var builtSearchSequence = 0
    private var builtSearchJob: Job? = null
    private var builtLoadJob: Job? = null
    private var builtLoadVersion = 0L
    private var displayedBuiltQuery: Pair<Int?, String>? = null

    companion object {
        /** 已建账列表每页条数（与后端 MOBILE_API_PAGE_SIZE_DEFAULT 对齐） */
        private const val BUILT_PAGE_SIZE = 20
    }

    /**
     * AI-MOB-ADD-KEYWORD-01：「添加期初物料」弹窗输入联想。
     * 与查库存同口径——后端 /api/material/search 按 code|name|spec|brand
     * 四字段 LIKE 匹配，输入名称/规格/品牌也能列出候选。
     * 防抖 180ms + 序号防竞态（后发请求先到时丢弃旧结果）。
     * 不传 warehouse：期初建账是全局口径，候选不带仓库级账面库存。
     */
    fun searchMaterialSuggestions(keyword: String) {
        val normalizedKeyword = keyword.trim()
        val searchSequence = ++materialSearchSequence
        materialSearchJob?.cancel()
        if (normalizedKeyword.isBlank()) {
            _uiState.value = _uiState.value.copy(
                materialSuggestions = emptyList(),
                truncatedMaterialTotal = null,
                materialSuggestionsLoading = false
            )
            return
        }

        materialSearchJob = viewModelScope.launch {
            delay(180)
            _uiState.value = _uiState.value.copy(materialSuggestionsLoading = true)
            repository.searchMaterialMatches(normalizedKeyword).fold(
                onSuccess = { matches ->
                    if (searchSequence == materialSearchSequence) {
                        _uiState.value = _uiState.value.copy(
                            materialSuggestions = matches.items,
                            truncatedMaterialTotal = matches.total.takeIf { matches.truncated },
                            materialSuggestionsLoading = false
                        )
                    }
                },
                onFailure = {
                    if (searchSequence == materialSearchSequence) {
                        _uiState.value = _uiState.value.copy(
                            materialSuggestions = emptyList(),
                            truncatedMaterialTotal = null,
                            materialSuggestionsLoading = false
                        )
                    }
                }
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

    /** 期初按精确档案登记实际余额，包含已停用物料。 */
    internal suspend fun checkScanInput(code: String): String? {
        val warehouse = _uiState.value.selectedWarehouse?.code ?: return "请先选择仓库"
        val owner = RetrofitClient.sessionSnapshot()
        val result = repository.getMaterialInfo(code, warehouse)
        currentCoroutineContext().ensureActive()
        val current = _uiState.value
        if (owner.generation != RetrofitClient.sessionSnapshot().generation ||
            current.selectedWarehouse?.code != warehouse || current.isLoading) return "作业状态已变化，请重新录入"
        val warning = scanMaterialWarning(code, result, openingBalance = true)
        val previous = current.materialWarnings[code]
        val chosen = if (warning == MATERIAL_PENDING && previous != null &&
            current.lines.any { it.materialCode == code }) previous else warning
        _uiState.value = current.copy(materialWarnings = if (chosen == null) current.materialWarnings - code
            else current.materialWarnings + (code to chosen), error = chosen?.takeUnless { it == MATERIAL_PENDING })
        return chosen
    }

    fun clearError() {
        _uiState.value = _uiState.value.copy(error = null)
    }

    fun clearSuccess() {
        _uiState.value = _uiState.value.copy(success = null)
    }

    private var homeWarehouseId: String? = null

    fun useHomeWarehouse(id: String?) {
        homeWarehouseId = id
        val state = _uiState.value
        if (id == null || state.lines.isNotEmpty()) return
        val target = state.warehouses.firstOrNull { it.id?.toString() == id }
        if (target != null && target.id != state.selectedWarehouse?.id) selectWarehouse(target)
        if (target == null && state.selectedWarehouse != null) {
            builtLoadJob?.cancel()
            builtLoadVersion++
            _uiState.value = state.copy(selectedWarehouse = null, builtItems = emptyList(), builtTotal = 0,
                builtQuantity = 0.0, editingItem = null, builtFirstLoad = true)
        }
    }

    fun loadWarehouses() {
        viewModelScope.launch {
            _uiState.value = _uiState.value.copy(warehousesLoading = true, error = null)
            val result = repository.getWarehouses()
            result.fold(
                onSuccess = { warehouses ->
                    val selected = _uiState.value.selectedWarehouse
                    val first = if (selected != null) warehouses.singleOrNull { it.code == selected.code }
                        else if (homeWarehouseId != null) warehouses.singleOrNull { it.id?.toString() == homeWarehouseId }
                        else warehouses.singleOrNull { it.isDefault }
                    _uiState.value = _uiState.value.copy(
                        warehousesLoading = false,
                        warehouses = warehouses,
                        selectedWarehouse = first
                    )
                    // P1-C：默认仓库就位后立刻拉已建账列表，用户打开就能看到
                    // "本仓建了什么"，不用先手动选一次仓库。
                    if (_uiState.value.builtItems.isEmpty()) {
                        loadBuiltItems(reset = true)
                    }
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

    fun selectWarehouse(warehouse: WarehouseDto) {
        val changed = _uiState.value.selectedWarehouse?.id != warehouse.id
        if (changed && _uiState.value.selectedWarehouse != null && _uiState.value.lines.isNotEmpty()) {
            _uiState.value = _uiState.value.copy(error = "期初清单已锁定原仓，请先提交或清空清单后换仓")
            return
        }
        _uiState.value = _uiState.value.copy(selectedWarehouse = warehouse)
        if (changed) {
            builtLoadJob?.cancel(); builtLoadVersion++
            // P1-C：切仓库后已建账列表必须重拉——列表是仓库级视角，
            // 沿用上一个仓库的数据会让用户看到串仓的记录。
            _uiState.value = _uiState.value.copy(
                builtItems = emptyList(),
                editingItem = null,
                builtPage = 1,
                builtTotalPages = 0,
                builtTotal = 0,
                builtQuantity = 0.0,
                builtFirstLoad = true
            )
            loadBuiltItems(reset = true)
        }
    }

    fun setDate(date: String) {
        _uiState.value = _uiState.value.copy(date = date)
    }

    fun addLine(code: String, quantity: Double): Boolean {
        val trimmed = code.trim()
        if (trimmed.isEmpty()) return false
        if (quantity < 0) {
            _uiState.value = _uiState.value.copy(error = "数量不能小于 0")
            return false
        }
        val current = _uiState.value.lines.toMutableList()
        val existingIndex = current.indexOfFirst { it.materialCode == trimmed }
        if (existingIndex >= 0) {
            // BUG-2026-09-16-010：同编码合并必须**累加**而非覆盖——
            // 连续扫描场景同一件货扫 N 次就是 N 件，覆盖会让扫 100 个
            // 轴承提交数量恒为 1，连续扫描名存实亡。要改成确切值请用
            // 行点击弹窗（updateLineQuantity），不要退回覆盖语义。
            val existing = current[existingIndex]
            current[existingIndex] = existing.copy(quantity = existing.quantity + quantity)
        } else {
            current.add(OpeningStockLine(materialCode = trimmed, quantity = quantity))
        }
        _uiState.value = _uiState.value.copy(lines = current, error = null)

        viewModelScope.launch {
            val material = repository.getMaterialInfo(trimmed).getOrNull()?.takeIf { it.code == trimmed }
            material?.let {
                val enriched = _uiState.value.lines.map { existing ->
                    if (existing.materialCode == trimmed) {
                        existing.copy(
                            materialCode = existing.materialCode,
                            materialName = it.name,
                            materialSpec = it.spec,
                            materialBrand = it.brand,
                            materialUnit = it.unit
                        )
                    } else {
                        existing
                    }
                }
                _uiState.value = _uiState.value.copy(lines = enriched)
            }
        }
        return true
    }

    fun removeLine(index: Int) {
        val current = _uiState.value.lines.toMutableList()
        if (index in current.indices) {
            val removed = current.removeAt(index)
            _uiState.value = _uiState.value.copy(lines = current, quantityDrafts = _uiState.value.quantityDrafts - removed.uiId)
        }
    }

    /** Remove only the exact line and quantity shown when the edit dialog opened. */
    fun removeLineExpected(id: String, expected: Double): Boolean {
        val state = _uiState.value
        if (state.isLoading || state.quantityDrafts.containsKey(id)) return false
        val current = state.lines.toMutableList()
        val index = current.indexOfFirst { it.uiId == id }
        if (index < 0 || current[index].quantity != expected) return false
        current.removeAt(index)
        _uiState.value = state.copy(lines = current, quantityDrafts = state.quantityDrafts - id)
        return true
    }

    /**
     * AI-APP-FIX-109 / BUG-2026-09-26-008：删行撤销——把刚删除的行插回原位置。
     *
     * 配合 UI 层 Snackbar「撤销」action（约 4 秒窗口）：删除行按钮紧邻数量胶囊，
     * 戴手套误触即丢一条已录行，必须给反悔通道。期间若有新行加入/删除，
     * index 可能漂移，故按 coerceIn 容错插入，不追求严格原位。
     */
    fun restoreLine(index: Int, line: OpeningStockLine, draft: QuantityDraft? = null) {
        val current = _uiState.value.lines.toMutableList()
        current.add(index.coerceIn(0, current.size), line)
        val drafts = if (draft == null) _uiState.value.quantityDrafts else _uiState.value.quantityDrafts + (line.uiId to draft)
        _uiState.value = _uiState.value.copy(lines = current, quantityDrafts = drafts)
    }

    fun setQuantityDraft(id: String, draft: QuantityDraft?) {
        if (_uiState.value.lines.none { it.uiId == id }) return
        val drafts = if (draft == null) _uiState.value.quantityDrafts - id else _uiState.value.quantityDrafts + (id to draft)
        _uiState.value = _uiState.value.copy(quantityDrafts = drafts)
    }

    fun updateLineQuantityExpected(id: String, expected: Double, quantity: Double): Boolean {
        if (_uiState.value.isLoading || !quantity.isFinite() || quantity < 0.0) return false
        val current = _uiState.value.lines.toMutableList()
        val index = current.indexOfFirst { it.uiId == id }
        if (index < 0 || current[index].quantity != expected) return false
        current[index] = current[index].copy(quantity = quantity)
        _uiState.value = _uiState.value.copy(lines = current, error = null)
        return true
    }

    /**
     * BUG-2026-09-16-010：行点击弹窗改数量（设为确切值）。
     *
     * 与 [addLine] 的累加语义互补：扫码/手动添加负责"加"，本函数负责
     * "改成对的数"——此前已录入行数量错了只能删行重扫，操作成本高。
     */
    fun updateLineQuantity(index: Int, quantity: Double) {
        if (quantity < 0) {
            _uiState.value = _uiState.value.copy(error = "数量不能小于 0")
            return
        }
        val current = _uiState.value.lines.toMutableList()
        if (index in current.indices) {
            current[index] = current[index].copy(quantity = quantity)
            _uiState.value = _uiState.value.copy(lines = current, error = null)
        }
    }

    fun clearLines() {
        _uiState.value = _uiState.value.copy(lines = emptyList(), quantityDrafts = emptyMap(), materialWarnings = emptyMap())
        useHomeWarehouse(homeWarehouseId)
    }

    // ==================================================================
    // P1-C 已建账列表 + 编辑
    //
    // 此前手机端只能"建账"：建完之后看不到自己建了什么（PC 单据列表才有），
    // 建错了也改不了。这一段补上"看"和"改"两个能力。
    // ==================================================================

    /**
     * 加载已建账明细（首屏 / 切换仓库时 reset=true）。
     *
     * 不传仓库直接忽略并提示——已建账列表是仓库级视角，
     * 没有仓库上下文时列表无意义（与后端 BUG-2026-08-12-004 口径一致）。
     */
    fun loadBuiltItems(reset: Boolean = true) {
        val warehouse = _uiState.value.selectedWarehouse
        if (warehouse?.id == null) {
            _uiState.value = _uiState.value.copy(
                builtFirstLoad = false,
                builtLoading = false,
                error = "请先选择仓库"
            )
            return
        }
        val state = _uiState.value
        if (!reset && (state.builtLoadingMore || state.builtLoading)) return
        if (!reset && state.builtPage >= state.builtTotalPages) return

        val nextPage = if (reset) 1 else state.builtPage + 1
        val query = warehouse.id to state.builtKeyword
        if (!reset && displayedBuiltQuery != query) return
        builtLoadJob?.cancel()
        val version = ++builtLoadVersion
        val owner = RetrofitClient.sessionSnapshot()
        builtLoadJob = viewModelScope.launch {
            _uiState.value = _uiState.value.copy(
                builtItems = if (reset && displayedBuiltQuery != query) emptyList() else _uiState.value.builtItems,
                builtLoading = true,
                builtFirstLoad = reset && state.builtItems.isEmpty(),
                builtLoadingMore = !reset,
                error = null,
                builtError = if (reset) null else state.builtError
            )
            val response = repository.getOpeningStockPage(
                warehouseId = warehouse.id,
                keyword = state.builtKeyword,
                page = nextPage,
                pageSize = BUILT_PAGE_SIZE
            )
            currentCoroutineContext().ensureActive()
            if (version != builtLoadVersion || query != (_uiState.value.selectedWarehouse?.id to _uiState.value.builtKeyword) || owner.generation != RetrofitClient.sessionSnapshot().generation) return@launch
            response.fold(
                onSuccess = { data ->
                    displayedBuiltQuery = query
                    _uiState.value = _uiState.value.copy(
                        builtLoading = false,
                        builtFirstLoad = false,
                        builtLoadingMore = false,
                        builtItems = if (reset) data.items else _uiState.value.builtItems + data.items,
                        builtPage = data.page,
                        builtTotalPages = data.totalPages,
                        builtTotal = data.builtTotal,
                        builtQuantity = data.builtQuantity
                    )
                },
                onFailure = { e ->
                    // AI-APP-FIX-201：首屏失败（列表还空着）落 builtError 渲染全屏
                    // 错误态，不再伪装成"本仓还没有期初建账"；翻页/带数据刷新失败
                    // 才弹 Snackbar，保留已有数据。
                    val listEmpty = _uiState.value.builtItems.isEmpty()
                    _uiState.value = _uiState.value.copy(
                        builtLoading = false,
                        builtFirstLoad = false,
                        builtLoadingMore = false,
                        builtError = if (reset && listEmpty) (e.message ?: "加载失败") else _uiState.value.builtError,
                        error = if (!reset || !listEmpty) e.message ?: "加载失败" else null
                    )
                }
            )
        }
    }

    /** 上滑加载下一页。 */
    fun loadMoreBuiltItems() = loadBuiltItems(reset = false)

    /**
     * 按关键字筛选已建账明细。
     *
     * 与录入弹窗的物料联想同策略：防抖 + 序号防竞态。注意关键字只筛明细，
     * builtTotal/builtQuantity 仍是整仓口径（由后端保证，见 R1）。
     */
    fun searchBuiltItems(keyword: String) {
        _uiState.value = _uiState.value.copy(builtKeyword = keyword)
        builtSearchJob?.cancel()
        val sequence = ++builtSearchSequence
        builtSearchJob = viewModelScope.launch {
            delay(300)
            if (sequence != builtSearchSequence) return@launch
            loadBuiltItems(reset = true)
        }
    }

    /** 打开编辑弹窗。 */
    fun startEditing(item: OpeningStockDto) {
        _uiState.value = _uiState.value.copy(editingItem = item, error = null)
    }

    fun cancelEditing() {
        _uiState.value = _uiState.value.copy(editingItem = null)
    }

    /**
     * 提交编辑（P1-C）：按差额调整数量/单价。
     *
     * 只提交变化过的字段（PATCH 语义，缺省字段服务端保留原值）。
     * 数量与单价都没变时直接关弹窗，不发无意义请求。
     * 成功后重新拉一次列表——差额调整会影响其他行的侧写（金额/流水），
     * 本地 patch 容易与服务端口径漂移，重拉最稳。
     */
    fun submitEdit(newQuantity: Double, newPrice: Double?, decimalConfirmation: String? = null) {
        val state = _uiState.value
        val item = state.editingItem ?: return
        val lineId = item.id ?: return
        if (state.updating) return
        if (!newQuantity.isFinite() || newQuantity < 0 ||
            (item.showPrice && (newPrice == null || !newPrice.isFinite() || newPrice < 0))) {
            _uiState.value = state.copy(error = "数量与单价不能小于 0")
            return
        }
        val oldQuantity = item.quantity
        val oldPrice = item.price
        if (!item.canEditValues) {
            _uiState.value = state.copy(error = "原数量或单价未获取，请刷新后重试")
            return
        }
        if (newQuantity == oldQuantity && (!item.showPrice || newPrice == oldPrice)) {
            _uiState.value = state.copy(editingItem = null)
            return
        }

        viewModelScope.launch {
            _uiState.value = _uiState.value.copy(updating = true, error = null)
            repository.updateOpeningStock(
                lineId = lineId,
                request = OpeningStockUpdateRequest(
                    quantity = newQuantity,
                    price = if (item.showPrice) newPrice else null,
                    revision = item.revision
                ),
                decimalConfirmation = decimalConfirmation
            ).fold(
                onSuccess = { result ->
                    _uiState.value = _uiState.value.copy(
                        updating = false,
                        editingItem = null,
                        success = buildDeltaMessage(result.delta, result.quantity)
                    )
                    loadBuiltItems(reset = true)
                    repository.acknowledgeNativeWrite("opening_stock_edit:$lineId")
                },
                onFailure = { e ->
                    if (e is WmsRepository.Companion.DecimalReviewException) {
                        pendingDecimalRetry = { token -> submitEdit(newQuantity, newPrice, token) }
                        _uiState.value = _uiState.value.copy(
                            updating = false,
                            decimalReview = DecimalReviewPrompt(e.confirmation, e.actionLabel, e.message.orEmpty())
                        )
                    } else {
                        // 失败保留弹窗，用户可直接改了重试，不用重新找这一行
                        _uiState.value = _uiState.value.copy(
                            updating = false,
                            error = e.message ?: "更新失败"
                        )
                    }
                }
            )
        }
    }

    /** 把差额翻译成人话：减少 40 / 增加 50。 */
    private fun buildDeltaMessage(delta: Double?, quantity: Double?): String {
        if (quantity == null) return "期初库存已更新，当前数量未获取"
        val suffix = "，现为 ${formatQuantityPlain(quantity)}"
        if (delta == null) return "期初库存已更新$suffix"
        val absDelta = kotlin.math.abs(delta)
        return when {
            absDelta < 1e-9 -> "期初库存已更新$suffix"
            delta > 0 -> "期初已增加 ${formatQuantityPlain(absDelta)}$suffix"
            else -> "期初已减少 ${formatQuantityPlain(absDelta)}$suffix"
        }
    }

    /** 去掉无意义的小数尾巴（100.00 → 100，1.50 → 1.5）。 */
    private fun formatQuantityPlain(value: Double): String {
        return if (kotlin.math.abs(value - value.toLong()) < 1e-9) {
            value.toLong().toString()
        } else {
            String.format(java.util.Locale.US, "%.2f", value)
        }
    }

    fun submit(decimalConfirmation: String? = null) {
        val state = _uiState.value
        val bad = state.lines.firstOrNull { state.materialWarnings[it.materialCode]?.let { warning -> warning != MATERIAL_PENDING } == true }
        if (bad != null) {
            _uiState.value = state.copy(error = "${bad.materialCode} ${state.materialWarnings[bad.materialCode]}，请核对后提交")
            return
        }
        if (state.quantityDrafts.isNotEmpty()) {
            _uiState.value = state.copy(error = "请先确定或取消正在修改的数量")
            return
        }
        val warehouse = state.selectedWarehouse
        if (warehouse == null) {
            _uiState.value = _uiState.value.copy(error = "请选择仓库")
            return
        }
        if (state.lines.isEmpty()) {
            _uiState.value = _uiState.value.copy(error = "请先扫码或手动添加期初物料")
            return
        }
        val date = try {
            LocalDate.parse(state.date).toString()
        } catch (_: Exception) {
            state.date
        }
        val request = OpeningStockRequest(
            date = date,
            warehouseCode = warehouse.code ?: "",
            lines = state.lines
        )
        viewModelScope.launch {
            _uiState.value = state.copy(isLoading = true, error = null)
            val result = repository.submitOpeningStock(request, decimalConfirmation)
            result.fold(
                onSuccess = { msg ->
                    _uiState.value = _uiState.value.copy(
                        isLoading = false,
                        success = msg,
                        lines = emptyList()
                    )
                    // P1-C：刚建的账要立刻出现在已建账列表里，否则用户会以为没存上
                    loadBuiltItems(reset = true)
                    repository.acknowledgeNativeWrite("opening_stock")
                },
                onFailure = { e ->
                    if (e is WmsRepository.Companion.DecimalReviewException) {
                        pendingDecimalRetry = { token -> submit(token) }
                        _uiState.value = _uiState.value.copy(
                            isLoading = false,
                            decimalReview = DecimalReviewPrompt(e.confirmation, e.actionLabel, e.message.orEmpty())
                        )
                    } else {
                        _uiState.value = _uiState.value.copy(
                            isLoading = false,
                            error = e.message
                        )
                    }
                }
            )
        }
    }
}
