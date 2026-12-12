package com.factory.wms.ui.viewmodel.home

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.factory.wms.data.model.DashboardDto
import com.factory.wms.ui.navigation.Screen
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.model.WarehouseDto
import com.factory.wms.data.repository.WmsRepository
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import androidx.compose.runtime.Immutable

@Immutable
data class HomeUiState(
    val isLoading: Boolean = true,
    val dashboard: DashboardDto? = null,
    val error: String? = null,
    /** 可选仓库列表（首页进入时加载一次，供顶部下拉切换） */
    val warehouses: List<WarehouseDto> = emptyList(),
    /**
     * 当前统计口径：首页下拉只提供真实仓库（不含"默认仓库"/"全部仓库（汇总）"），
     * 故此处恒为仓库 id 字符串；进入首页加载仓库后若为空则使用系统配置的默认仓库仓库
     * （见 loadDashboard）。日报页同口径（见 ReportViewModel）。
     */
    val selectedWarehouseId: String? = null
)

class HomeViewModel internal constructor(
    application: Application,
    private val fetchWarehouses: suspend () -> Result<List<WarehouseDto>>,
    private val fetchDashboard: suspend (String?) -> Result<DashboardDto>
) : AndroidViewModel(application) {
    constructor(application: Application) : this(application, WmsRepository(application))

    private constructor(application: Application, repository: WmsRepository) : this(
        application, repository::getWarehouses, repository::getDashboard
    )

    private val _uiState = MutableStateFlow(HomeUiState())
    val uiState: StateFlow<HomeUiState> = _uiState.asStateFlow()

    /** 首页只标记当前登录范围下实际存在的草稿，内容和恢复仍由各作业页校验。 */
    internal suspend fun draftScreens(): Set<Screen> {
        val owner = RetrofitClient.sessionSnapshot()
        if (owner.ownerServer == null || owner.userId == null || owner.token.isNullOrBlank()) return emptySet()
        val repo = WmsRepository(getApplication<Application>())
        return try {
            val result = buildSet {
                if (repo.hasEditDraft(repo.editDraftKey("inbound"))) add(Screen.Inbound)
                if (repo.hasEditDraft(repo.editDraftKey("outbound"))) add(Screen.Outbound)
                if (repo.hasEditDraft(repo.stocktakeDraftKey())) add(Screen.Stocktake)
            }
            if (owner.generation == RetrofitClient.sessionSnapshot().generation) result else emptySet()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Exception) {
            android.util.Log.w("HomeViewModel", "草稿标记读取失败，请进入作业页核实", error)
            emptySet()
        }
    }

    private var loadJob: Job? = null
    private var loadingWarehouseId: String? = null
    private var requestVersion = 0L

    /** 页面进入或重试只走此入口；仓库确定后再查一次概览。 */
    fun loadDashboard() {
        val selected = _uiState.value.selectedWarehouseId
        if (loadJob?.isActive == true && loadingWarehouseId == selected) return
        loadJob?.cancel()
        val version = ++requestVersion
        loadingWarehouseId = selected
        _uiState.value = _uiState.value.copy(isLoading = true, error = null)
        loadJob = viewModelScope.launch {
            try {
                if (_uiState.value.warehouses.isEmpty()) {
                    val list = fetchWarehouses().getOrNull()
                    currentCoroutineContext().ensureActive()
                    if (version != requestVersion) return@launch
                    val current = _uiState.value.selectedWarehouseId
                    val nextSelected = if (current.isNullOrBlank() && !list.isNullOrEmpty()) {
                        list.singleOrNull { it.isDefault }?.id?.toString()
                    } else current
                    _uiState.value = _uiState.value.copy(
                        warehouses = list.orEmpty(),
                        selectedWarehouseId = nextSelected
                    )
                }
                val warehouseId = _uiState.value.selectedWarehouseId
                check(!warehouseId.isNullOrBlank()) { "请先选择仓库；系统未配置有效默认仓库" }
                loadingWarehouseId = warehouseId
                val dashboard = fetchDashboard(warehouseId).getOrThrow()
                // Repository 可能把取消转成 Result，必须再次核对协程存活。
                currentCoroutineContext().ensureActive()
                if (version != requestVersion) return@launch
                _uiState.value = _uiState.value.copy(
                    isLoading = false, dashboard = dashboard, error = null
                )
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                currentCoroutineContext().ensureActive()
                if (version != requestVersion) return@launch
                _uiState.value = _uiState.value.copy(
                    isLoading = false, dashboard = null, error = e.message ?: "概览加载失败"
                )
            }
        }
    }

    /** 切换仓库：null 默认仓 / "all" 全部仓库 / 其余仓 id */
    fun selectWarehouse(warehouseId: String?) {
        if (_uiState.value.selectedWarehouseId == warehouseId) return
        _uiState.value = _uiState.value.copy(
            selectedWarehouseId = warehouseId, dashboard = null
        )
        loadDashboard()
    }
}
