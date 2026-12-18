package com.factory.wms.ui.viewmodel.stocktake

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.factory.wms.data.model.StocktakeRecordDetailData
import com.factory.wms.data.model.StocktakeRecordDto
import com.factory.wms.data.repository.WmsRepository
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.Job
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import com.factory.wms.data.api.RetrofitClient
import androidx.compose.runtime.Immutable

/**
 * 盘点记录回查（AI-MOB-CHECK-F01）。
 *
 * 手机盘点提交后记录只挂在 PC 批次详情，作业员本人无从回看自己盘过哪些单、
 * 差异多少、批次是否已被 PC 采纳，出错时无处对账。本页按「本人经手」回查。
 */
@Immutable
data class StocktakeRecordUiState(
    val isLoading: Boolean = false,
    val error: String? = null,
    /** AI-APP-FIX-201：首屏（列表为空时）加载失败的持久错误（全屏错误态 + 重试） */
    val loadError: String? = null,
    /** 记录列表（服务端只返回本人记录） */
    val records: List<StocktakeRecordDto> = emptyList(),
    val total: Int = 0,
    val page: Int = 1,
    val pageSize: Int = 20,
    val totalPages: Int = 0,
    /** true 时展示已作废记录（默认只看正常记录） */
    val showVoided: Boolean = false,
    /** AI-APP-FIX-505：差异明细下钻——非 null 时页面弹出明细对话框 */
    val detail: StocktakeRecordDetailData? = null,
    val detailLoading: Boolean = false,
    val detailError: String? = null,
    /** 下钻目标记录 id（加载中/失败时对话框标题仍可用） */
    val detailTargetId: Long? = null
) {
    val isEmpty: Boolean get() = !isLoading && records.isEmpty()
    val hasMore: Boolean get() = page < totalPages
}

class StocktakeRecordViewModel(application: Application) : AndroidViewModel(application) {
    private val repository = WmsRepository(application)
    private val _uiState = MutableStateFlow(StocktakeRecordUiState())
    val uiState: StateFlow<StocktakeRecordUiState> = _uiState.asStateFlow()

    private var listVersion = 0L
    private var detailVersion = 0L
    private var listJob: Job? = null
    private var detailJob: Job? = null

    init {
        // BUG-2026-08-24-006：ViewModel 在 App 启动导航图组合阶段即被创建，
        // 此时可能尚未登录/会话未还原，不能在 init 拉数据（会留下过期错误态）。
        // 加载统一由页面进入时的 LaunchedEffect 触发。
    }

    /** 首次加载 / 下拉刷新：回到第 1 页覆盖。 */
    fun load() {
        fetch(page = 1, append = false)
    }

    /** 上拉加载下一页（追加）。 */
    fun loadMore() {
        if (_uiState.value.isLoading || !_uiState.value.hasMore) return
        fetch(page = _uiState.value.page + 1, append = true)
    }

    /** 切换「已作废」视图：重新从第 1 页拉取。 */
    fun toggleVoided() {
        if (_uiState.value.isLoading) return
        _uiState.value = _uiState.value.copy(showVoided = !_uiState.value.showVoided,
            records = emptyList(), total = 0, page = 1, totalPages = 0)
        load()
    }

    private fun fetch(page: Int, append: Boolean) {
        val state = _uiState.value
        listJob?.cancel()
        val version = ++listVersion
        val owner = RetrofitClient.sessionSnapshot()
        listJob = viewModelScope.launch {
            _uiState.value = _uiState.value.copy(
                isLoading = true,
                error = null,
                loadError = if (append) _uiState.value.loadError else null
            )
            // 服务端 status 缺省为 completed；显式传 void 才看已作废记录
            val status = if (state.showVoided) "void" else "completed"
            val response = repository.loadStocktakeRecords(
                warehouse = null, // 回看本人全部经手记录（跨仓），不做仓库过滤
                status = status,
                page = page,
                pageSize = state.pageSize
            )
            currentCoroutineContext().ensureActive()
            if (version != listVersion || owner.generation != RetrofitClient.sessionSnapshot().generation) return@launch
            response.fold(
                onSuccess = { data ->
                    val merged = if (append) {
                        (state.records + data.items).distinctBy {
                            if (it.id != 0L) it.id else it.checkNo ?: it
                        }
                    } else {
                        data.items.distinctBy { if (it.id != 0L) it.id else it.checkNo ?: it }
                    }
                    _uiState.value = _uiState.value.copy(
                        isLoading = false,
                        records = merged,
                        total = data.total,
                        page = data.page,
                        pageSize = data.pageSize,
                        totalPages = data.totalPages
                    )
                },
                onFailure = { e ->
                    // AI-APP-FIX-201：首屏失败（列表还空着）→ 全屏错误态；
                    // 翻页失败 → Snackbar，保留已有数据。
                    if (!append && _uiState.value.records.isEmpty()) {
                        _uiState.value = _uiState.value.copy(
                            isLoading = false,
                            loadError = e.message ?: "加载失败"
                        )
                    } else {
                        _uiState.value = _uiState.value.copy(
                            isLoading = false,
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

    /**
     * AI-APP-FIX-505：差异明细下钻。点记录卡即弹对话框并拉取明细；
     * 失败留在对话框内展示错误 + 重试，不吞成"没反应"。
     */
    fun loadDetail(id: Long) {
        if (id == 0L) return
        val prior = _uiState.value.detail
        _uiState.value = _uiState.value.copy(
            detail = null,
            detailLoading = true,
            detailError = null,
            detailTargetId = id
        )
        detailJob?.cancel()
        val version = ++detailVersion
        val owner = RetrofitClient.sessionSnapshot()
        detailJob = viewModelScope.launch {
            val response = repository.loadStocktakeRecordDetail(id)
            currentCoroutineContext().ensureActive()
            if (version != detailVersion || _uiState.value.detailTargetId != id || owner.generation != RetrofitClient.sessionSnapshot().generation) return@launch
            response.fold(
                onSuccess = { data ->
                    if (data.id != id) {
                        _uiState.value = _uiState.value.copy(detail = prior, detailTargetId = prior?.id ?: id,
                            detailLoading = false, detailError = "记录已变化，请刷新列表")
                        return@launch
                    }
                    _uiState.value = _uiState.value.copy(
                        detail = data,
                        detailLoading = false
                    )
                },
                onFailure = { e ->
                    _uiState.value = _uiState.value.copy(
                        detailLoading = false,
                        detail = prior, detailTargetId = prior?.id ?: id,
                        detailError = e.message ?: "明细加载失败"
                    )
                }
            )
        }
    }

    /** 关闭明细对话框。 */
    fun clearDetail() {
        detailJob?.cancel(); detailVersion++
        _uiState.value = _uiState.value.copy(
            detail = null,
            detailLoading = false,
            detailError = null,
            detailTargetId = null
        )
    }
}
