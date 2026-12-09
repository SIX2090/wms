package com.factory.wms.ui.viewmodel.report

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.factory.wms.data.model.StockDailyItem
import com.factory.wms.data.model.StockDailySummary
import com.factory.wms.data.model.WarehouseDto
import com.factory.wms.data.repository.WmsRepository
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.Job
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import com.factory.wms.data.api.RetrofitClient
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Date
import java.util.Locale
import androidx.compose.runtime.Immutable

/**
 * 库存日报分页状态机（AI-MOB-RPT-F02）：纯 Kotlin 逻辑，不依赖 Android 运行时，
 * 单元测试直接覆盖（与 OfflineQueueStateMachine 同一"抽逻辑出来测"模式）。
 *
 * 语义：nextPage 从 1 开始；服务端返回第 N 页后 nextPage = N+1；
 * totalPages=0 表示"尚未拉过任何一页"（此时 hasMore=true，允许首次加载）。
 */
class StockDailyPager {
    var nextPage: Int = 1
        private set
    var totalPages: Int = 0
        private set
    private var loaded: Boolean = false

    /** 是否还有页可拉：尚未加载过，或下一页不超过总页数 */
    val hasMore: Boolean
        get() = !loaded || nextPage <= totalPages

    /** 记录一页加载成功：fetchedPage 为服务端返回的 page 字段 */
    fun onPageLoaded(fetchedPage: Int, totalPages: Int) {
        require(fetchedPage >= 1) { "fetchedPage 必须 >= 1" }
        require(totalPages >= 0) { "totalPages 必须 >= 0" }
        loaded = true
        nextPage = fetchedPage + 1
        this.totalPages = totalPages
    }

    /** 换仓/换关键字/刷新时重置，从第 1 页重新拉 */
    fun reset() {
        loaded = false
        nextPage = 1
        totalPages = 0
    }
}

@Immutable
data class StockDailyReportUiState(
    /** 首次加载 / 下拉刷新中（整页 loading） */
    val isLoading: Boolean = false,
    /** 滚动翻页加载中（列表底部 footer） */
    val isLoadingMore: Boolean = false,
    val error: String? = null,
    /** AI-APP-FIX-201：首屏（列表为空时）查询失败的持久错误（全屏错误态 + 重试） */
    val loadError: String? = null,
    val warehouseError: String? = null,
    /** 当前查询日期（yyyy-MM-dd）。AI-MOB-RPT-F03：可翻日期，历史日期为当天收市结存 */
    val date: String = "",
    /** 日期是否处于「今天模式」：true 时每次刷新自动跟随系统当天（跨天不重启也生效） */
    val dateIsToday: Boolean = true,
    /** 数据截止时间（服务端下发 hh:mm，只用于显示） */
    val generatedAt: String? = null,
    val warehouses: List<WarehouseDto> = emptyList(),
    /**
     * 当前查询仓库：只提供真实仓库（不含"默认仓库"/"全部仓库"——结存跨仓
     * 无意义），进入页加载仓库后若为空则使用系统配置的默认仓库仓库（与每日报表同模式）
     */
    val selectedWarehouseId: String? = null,
    val keyword: String = "",
    val summary: StockDailySummary? = null,
    val items: List<StockDailyItem> = emptyList(),
    val hasMore: Boolean = true,
    /** 是否已完成过一次查询（区分"还没查"与"查了确实为空"两种空态） */
    val queried: Boolean = false
)

/**
 * 库存日报 ViewModel（AI-MOB-RPT-F02）：按仓库查看当天各物料结存明细。
 * 服务端：GET /api/mobile/report/stock_daily（只读，零写操作）。
 */
class StockDailyReportViewModel(application: Application) : AndroidViewModel(application) {
    private val repository = WmsRepository(application)
    private val _uiState = MutableStateFlow(StockDailyReportUiState())
    val uiState: StateFlow<StockDailyReportUiState> = _uiState.asStateFlow()

    private val pager = StockDailyPager()
    private var warehouseJob: Job? = null
    private var pageJob: Job? = null
    private var queryVersion = 0L
    private var displayedQuery: List<Any?>? = null
    private fun pageQuery(): List<Any?> {
        val s = _uiState.value
        return listOf(s.selectedWarehouseId, s.date, s.keyword)
    }

    private val apiDateFormat = SimpleDateFormat("yyyy-MM-dd", Locale.US)

    init {
        // BUG-2026-08-24-006 模式：不在 init 自动加载（ViewModel 在 App 启动组合
        // 期即被创建，可能尚未登录）；加载统一由 Screen LaunchedEffect 触发。
        _uiState.value = _uiState.value.copy(date = apiDateFormat.format(Date()))
    }

    /** 加载可选仓库。恢复网络后可由页面重试。 */
    fun loadWarehouses() {
        if (_uiState.value.warehouses.isNotEmpty() || warehouseJob?.isActive == true) return
        warehouseJob = viewModelScope.launch {
            repository.ensureSession()
            val owner = RetrofitClient.sessionSnapshot()
            val response = repository.getWarehouses()
            currentCoroutineContext().ensureActive()
            if (owner.generation != RetrofitClient.sessionSnapshot().generation) return@launch
            response.fold(
                onSuccess = { list ->
                    val current = _uiState.value.selectedWarehouseId
                    val nextSelected = current?.takeIf { it.isNotBlank() }
                        ?: list.singleOrNull { it.isDefault }?.id?.toString()
                    _uiState.value = _uiState.value.copy(
                        warehouses = list,
                        selectedWarehouseId = nextSelected,
                        warehouseError = null
                    )
                    if (nextSelected != current) refresh()
                },
                onFailure = { error ->
                    _uiState.value = _uiState.value.copy(
                        warehouseError = "仓库加载失败：" + (error.message ?: "请检查网络")
                    )
                }
            )
        }
    }

    fun selectWarehouse(warehouseId: String?) {
        if (_uiState.value.selectedWarehouseId == warehouseId) return
        _uiState.value = _uiState.value.copy(selectedWarehouseId = warehouseId)
        refresh()
    }

    /** 编辑时使旧查询失效；仍只在点「搜索」时发送新请求。 */
    fun updateKeyword(keyword: String) {
        if (_uiState.value.keyword == keyword) return
        pageJob?.cancel()
        queryVersion++
        displayedQuery = null
        pager.reset()
        _uiState.value = _uiState.value.copy(keyword = keyword, isLoading = false,
            isLoadingMore = false, generatedAt = null, summary = null, items = emptyList(),
            error = null, loadError = null, queried = false, hasMore = false)
    }

    fun refreshWithWarehouses() {
        loadWarehouses()
        refresh()
    }

    /** 点搜索 / 换仓 / 下拉刷新：从第 1 页重新拉 */
    fun refresh() {
        // BUG-2026-09-10-003 模式：App 跨天未重启时进入页面仍按旧日期展示，
        // 处于今天模式时每次刷新前校正为系统当天（历史翻页模式不强制校正）
        if (_uiState.value.dateIsToday) {
            val today = apiDateFormat.format(Date())
            if (today != _uiState.value.date) {
                _uiState.value = _uiState.value.copy(date = today)
            }
        }
        // 仓库必填（AGENTS.md §二）：未选仓不发请求（不拉全量、不回退默认仓）
        val warehouseId = _uiState.value.selectedWarehouseId
        if (warehouseId == null) {
            pageJob?.cancel(); queryVersion++; displayedQuery = null
            _uiState.value = _uiState.value.copy(isLoading = false, isLoadingMore = false, generatedAt = null, summary = null, items = emptyList(), queried = false, hasMore = false)
            return
        }
        pager.reset()
        loadPage(warehouseId, page = 1, append = false)
    }

    /** 日期前后翻页（AI-MOB-RPT-F03）：翻到历史日期看当天收市结存；不允许翻到未来 */
    fun shiftDay(offset: Int) {
        val current = runCatching { apiDateFormat.parse(_uiState.value.date) }.getOrNull() ?: Date()
        val cal = Calendar.getInstance().apply {
            time = current
            add(Calendar.DAY_OF_YEAR, offset)
        }
        val today = apiDateFormat.format(Date())
        val next = apiDateFormat.format(cal.time)
        if (next > today) return // 服务端对未来日期 400，此处直接钳制
        _uiState.value = _uiState.value.copy(date = next, dateIsToday = next == today)
        refresh()
    }

    /** 回到今天并切回「今天模式」（跨天自动跟随恢复） */
    fun resetToday() {
        val today = apiDateFormat.format(Date())
        if (_uiState.value.date == today && _uiState.value.dateIsToday) return
        _uiState.value = _uiState.value.copy(date = today, dateIsToday = true)
        refresh()
    }

    /** AI-APP-FIX-402：DatePicker 直接跳日（与 shiftDay 同钳制：不允许未来日期） */
    fun setDate(date: String) {
        val today = apiDateFormat.format(Date())
        if (date > today || date == _uiState.value.date) return
        _uiState.value = _uiState.value.copy(date = date, dateIsToday = date == today)
        refresh()
    }

    /** AI-APP-FIX-402：今天日期串由 ViewModel 提供（替代页面层每次重组新建 SimpleDateFormat） */
    fun today(): String = apiDateFormat.format(Date())

    /** 滚动到底翻页：只在还有页、不在加载中、且已查出过数据时才拉下一页 */
    fun loadMore() {
        val s = _uiState.value
        if (s.isLoading || s.isLoadingMore || !pager.hasMore || !s.queried) return
        val warehouseId = s.selectedWarehouseId ?: return
        loadPage(warehouseId, page = pager.nextPage, append = true)
    }

    private fun loadPage(warehouseId: String, page: Int, append: Boolean) {
        val query = pageQuery()
        if (append && query != displayedQuery) return
        pageJob?.cancel()
        val version = ++queryVersion
        val owner = RetrofitClient.sessionSnapshot()
        val captured = _uiState.value
        if (!append && displayedQuery != query) {
            _uiState.value = _uiState.value.copy(generatedAt = null, summary = null, items = emptyList(), queried = false, hasMore = false)
        }
        pageJob = viewModelScope.launch {
            _uiState.value = if (append) {
                _uiState.value.copy(isLoadingMore = true, error = null)
            } else {
                _uiState.value.copy(isLoading = true, error = null, loadError = null)
            }
            val response = repository.getStockDailyReport(
                warehouseId = warehouseId,
                keyword = captured.keyword,
                page = page,
                date = captured.date.takeIf { it.isNotBlank() }
            )
            currentCoroutineContext().ensureActive()
            if (version != queryVersion || query != pageQuery() || owner.generation != RetrofitClient.sessionSnapshot().generation) return@launch
            response.fold(
                onSuccess = { data ->
                    displayedQuery = query
                    pager.onPageLoaded(data.page, data.totalPages)
                    val merged = if (append) _uiState.value.items + data.items else data.items
                    _uiState.value = _uiState.value.copy(
                        isLoading = false,
                        isLoadingMore = false,
                        generatedAt = data.generatedAt,
                        summary = data.summary,
                        items = merged,
                        hasMore = pager.hasMore,
                        queried = true
                    )
                },
                onFailure = { e ->
                    // AI-APP-FIX-201：首屏失败（列表还空着）→ 全屏错误态；
                    // 带数据刷新/翻页失败 → Snackbar，保留已有数据。
                    if (!append && _uiState.value.items.isEmpty()) {
                        _uiState.value = _uiState.value.copy(
                            isLoading = false,
                            isLoadingMore = false,
                            loadError = e.message ?: "加载失败"
                        )
                    } else {
                        _uiState.value = _uiState.value.copy(
                            isLoading = false,
                            isLoadingMore = false,
                            error = e.message ?: "加载失败"
                        )
                    }
                }
            )
        }
    }

    fun clearError() {
        _uiState.value = _uiState.value.copy(error = null)
    }
}
