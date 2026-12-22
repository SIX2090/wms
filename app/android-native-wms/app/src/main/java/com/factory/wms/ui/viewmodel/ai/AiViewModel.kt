package com.factory.wms.ui.viewmodel.ai

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.factory.wms.data.api.DocumentOcrResult
import com.factory.wms.data.api.RecognizeMaterialResult
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.model.InboundDraftRequest
import com.factory.wms.data.model.InboundDraftResult
import com.factory.wms.data.model.WarehouseDto
import com.factory.wms.data.repository.WmsRepository
import com.factory.wms.ui.components.DecimalReviewPrompt
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import okhttp3.MultipartBody
import androidx.compose.runtime.Immutable

@Immutable
data class AiUiState(
    val isLoading: Boolean = false,
    val error: String? = null,
    // Document OCR
    val ocrResult: DocumentOcrResult? = null,
    val ocrReply: String? = null,
    // Object recognition
    val recognizedMaterial: RecognizeMaterialResult? = null,
    val recognizedReply: String? = null,
    // Inbound draft from OCR confirmation
    val warehouses: List<WarehouseDto> = emptyList(),
    val selectedWarehouse: WarehouseDto? = null,
    val draftSupplierName: String = "",
    val draftSubmitting: Boolean = false,
    val draftResult: InboundDraftResult? = null,
    // FEATURE-2026-10-08-EXCEL：OCR 结果导出 Excel
    val isExportingExcel: Boolean = false,
    val excelExportedPath: String? = null,
    val excelExportedName: String? = null,
    val decimalReview: DecimalReviewPrompt? = null
)

class AiViewModel(application: Application) : AndroidViewModel(application) {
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

    private val _uiState = MutableStateFlow(AiUiState())
    val uiState: StateFlow<AiUiState> = _uiState.asStateFlow()

    // AI-APP-FIX-507：识别任务句柄——OCR/识物都要可取消（识别动辄十几秒，
    // 拍错照片时用户只能干等）。取消即中止协程并复位 isLoading。
    private var ocrJob: Job? = null
    private var recognizeJob: Job? = null
    private var excelExportJob: Job? = null

    fun clearError() {
        _uiState.value = _uiState.value.copy(error = null)
    }

    fun clearOcrResult() {
        _uiState.value = _uiState.value.copy(
            ocrResult = null,
            ocrReply = null,
            draftSupplierName = "",
            draftResult = null
        )
    }

    fun updateDraftSupplierName(name: String) {
        _uiState.value = _uiState.value.copy(draftSupplierName = name)
    }

    fun clearRecognizedMaterial() {
        _uiState.value = _uiState.value.copy(recognizedMaterial = null, recognizedReply = null)
    }

    fun documentOcr(imagePart: MultipartBody.Part) {
        ocrJob?.cancel()
        val owner = RetrofitClient.sessionSnapshot()
        ocrJob = viewModelScope.launch {
            _uiState.value = _uiState.value.copy(isLoading = true, error = null, ocrResult = null, ocrReply = null)
            val result = repository.documentOcr(imagePart)
            if (owner.generation != RetrofitClient.sessionSnapshot().generation) return@launch
            result.fold(
                onSuccess = { data ->
                    val detectedSupplier = data?.supplier?.trim().orEmpty()
                        .ifBlank { data?.extracted?.supplier?.trim().orEmpty() }
                    _uiState.value = _uiState.value.copy(
                        isLoading = false,
                        ocrResult = data,
                        ocrReply = data?.reply,
                        draftSupplierName = detectedSupplier
                    )
                },
                onFailure = { e ->
                    _uiState.value = _uiState.value.copy(isLoading = false, error = e.message)
                }
            )
        }
    }

    /**
     * FEATURE-2026-10-08-EXCEL：OCR 识别结果导出 Excel。
     * 独立 isExporting 状态，不占用 isLoading（避免「识别中」文案复用）。
     */
    fun exportOcrExcel(imagePart: MultipartBody.Part) {
        if (_uiState.value.isExportingExcel) return
        excelExportJob?.cancel()
        val owner = RetrofitClient.sessionSnapshot()
        excelExportJob = viewModelScope.launch {
            _uiState.value = _uiState.value.copy(isExportingExcel = true, excelExportedPath = null, error = null)
            val result = repository.documentOcrExcel(imagePart)
            if (owner.generation != RetrofitClient.sessionSnapshot().generation) return@launch
            result.fold(
                onSuccess = { (path, name) ->
                    _uiState.value = _uiState.value.copy(
                        isExportingExcel = false,
                        excelExportedPath = path,
                        excelExportedName = name,
                    )
                },
                onFailure = { e ->
                    _uiState.value = _uiState.value.copy(isExportingExcel = false, error = e.message)
                }
            )
        }
    }

    fun clearExcelExport() {
        _uiState.value = _uiState.value.copy(excelExportedPath = null, excelExportedName = null)
    }

    /** AI-APP-FIX-507：取消进行中的 OCR 识别（复位按钮态，不写错误）。 */
    fun cancelOcr() {
        ocrJob?.cancel()
        ocrJob = null
        if (_uiState.value.isLoading) {
            _uiState.value = _uiState.value.copy(isLoading = false)
        }
    }

    fun recognizeMaterial(imagePart: MultipartBody.Part) {
        recognizeJob?.cancel()
        val owner = RetrofitClient.sessionSnapshot()
        recognizeJob = viewModelScope.launch {
            _uiState.value = _uiState.value.copy(isLoading = true, error = null, recognizedMaterial = null, recognizedReply = null)
            val result = repository.recognizeMaterial(imagePart)
            if (owner.generation != RetrofitClient.sessionSnapshot().generation) return@launch
            result.fold(
                onSuccess = { data ->
                    _uiState.value = _uiState.value.copy(
                        isLoading = false,
                        recognizedMaterial = data,
                        recognizedReply = data?.reply
                    )
                },
                onFailure = { e ->
                    _uiState.value = _uiState.value.copy(isLoading = false, error = e.message)
                }
            )
        }
    }

    /** AI-APP-FIX-507：取消进行中的识物识别（复位按钮态，不写错误）。 */
    fun cancelRecognition() {
        recognizeJob?.cancel()
        recognizeJob = null
        if (_uiState.value.isLoading) {
            _uiState.value = _uiState.value.copy(isLoading = false)
        }
    }

    fun loadWarehouses() {
        if (_uiState.value.warehouses.isNotEmpty() || _uiState.value.isLoading) return
        val owner = RetrofitClient.sessionSnapshot()
        viewModelScope.launch {
            val result = repository.getWarehouses()
            if (owner.generation != RetrofitClient.sessionSnapshot().generation) return@launch
            result.fold(
                onSuccess = { warehouses ->
                    _uiState.value = _uiState.value.copy(
                        warehouses = warehouses,
                        selectedWarehouse = _uiState.value.selectedWarehouse
                            ?: warehouses.singleOrNull { it.isDefault }
                    )
                },
                onFailure = { e ->
                    _uiState.value = _uiState.value.copy(error = e.message)
                }
            )
        }
    }

    fun selectWarehouse(warehouse: WarehouseDto) {
        _uiState.value = _uiState.value.copy(selectedWarehouse = warehouse)
    }

    fun submitInboundDraft(
        businessType: String,
        remark: String? = null,
        autoCreateMaterial: Boolean = false,
        decimalConfirmation: String? = null
    ) {
        if (_uiState.value.draftSubmitting) return
        val ocr = _uiState.value.ocrResult ?: run {
            _uiState.value = _uiState.value.copy(error = "请先识别单据")
            return
        }
        val allItems = ocr.items ?: emptyList()
        val lines = if (autoCreateMaterial) {
            // 自动建档模式：所有有名称的行都提交，未匹配行由后端按 name/spec/unit 自动建档
            allItems
                .filter { !it.name.isNullOrBlank() }
                .map {
                    com.factory.wms.data.model.InboundDraftLine(
                        materialCode = it.code.orEmpty(),
                        quantity = it.quantity ?: 1.0,
                        price = it.price,
                        name = it.name,
                        spec = it.spec,
                        unit = it.unit
                    )
                }
        } else {
            // 仅提交已匹配建档物料的识别行，未建档行拦截
            allItems
                .filter { it.matched == true && !it.code.isNullOrBlank() }
                .map {
                    com.factory.wms.data.model.InboundDraftLine(
                        materialCode = it.code.orEmpty(),
                        quantity = it.quantity ?: 1.0,
                        price = it.price
                    )
                }
        }
        if (lines.isEmpty()) {
            _uiState.value = _uiState.value.copy(
                error = if (autoCreateMaterial) "没有可识别的物料行，无法生成入库草稿"
                else "没有已匹配到建档物料的识别行，无法生成入库草稿"
            )
            return
        }
        val warehouse = _uiState.value.selectedWarehouse
        if (warehouse == null) {
            _uiState.value = _uiState.value.copy(error = "请选择仓库")
            return
        }
        val supplierName = _uiState.value.draftSupplierName.trim().ifBlank { null }
        val request = InboundDraftRequest(
            lines = lines,
            businessType = businessType,
            warehouseCode = warehouse.code,
            supplierName = supplierName,
            remark = remark,
            autoCreateMaterial = autoCreateMaterial
        )
        val owner = RetrofitClient.sessionSnapshot()
        viewModelScope.launch {
            _uiState.value = _uiState.value.copy(draftSubmitting = true, error = null)
            val result = repository.createInboundDraft(request, decimalConfirmation)
            if (owner.generation != RetrofitClient.sessionSnapshot().generation) return@launch
            _uiState.value = _uiState.value.copy(draftSubmitting = false)
            result.fold(
                onSuccess = { data ->
                    _uiState.value = _uiState.value.copy(draftResult = data)
                    repository.acknowledgeNativeWrite("inbound_draft")
                },
                onFailure = { e ->
                    if (e is WmsRepository.Companion.DecimalReviewException) {
                        pendingDecimalRetry = { token -> submitInboundDraft(businessType, remark, autoCreateMaterial, token) }
                        _uiState.value = _uiState.value.copy(
                            decimalReview = DecimalReviewPrompt(e.confirmation, e.actionLabel, e.message.orEmpty())
                        )
                    } else {
                        _uiState.value = _uiState.value.copy(error = e.message)
                    }
                }
            )
        }
    }
}