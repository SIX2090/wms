package com.factory.wms.data.model

data class QuantityDraft(val raw: String, val expected: Double, val error: String)

data class DraftScanLine(
    val line: ScanLine,
    val name: String? = null,
    val spec: String? = null,
    val brand: String? = null,
    val unit: String? = null
)

data class PersistedQrSessionDraft(
    val orderId: Long,
    val orderNo: String? = null,
    val businessType: String? = null,
    val purpose: String? = null,
    val warehouseLabel: String? = null,
    val presetPickerName: String? = null,
    val lineCount: Int? = null,
    val totalQuantity: Double? = null,
    val qrPngBase64: String? = null,
    val confirmUrl: String? = null,
    val expiresAt: String? = null,
    val remainingSeconds: Int? = null,
    val ttlSeconds: Int? = null
)

data class ScanEditDraft(
    val lines: List<DraftScanLine>,
    val warehouse: WarehouseDto?,
    val department: DepartmentDto?,
    val employee: EmployeeDto?,
    val contractNo: String,
    val requestId: String? = null,
    val inboundBusinessType: String = "采购入库",
    val selectedLocation: String? = null,
    val locationEnabled: Boolean? = null
    ,val evidence: List<String> = emptyList()
    /** 入库供应商（BUG-2026-09-18-008）：与 contractNo 同样属于"用户已填但还没提交"的单头数据，
     *  进程被回收后必须一起恢复，否则断点续传会静默丢掉供应商关联。 */
    ,val supplier: SupplierDto? = null
    ,val inboundRemark: String = ""
    ,val quantityDrafts: Map<String, QuantityDraft>? = null
    ,val materialWarnings: Map<String, String>? = null
    ,val outboundRemark: String? = null
    ,val outboundBusinessType: String? = null
    ,val outboundPurpose: String? = null
    ,val outboundReceiver: String? = null
    ,val inboundPurpose: String? = null
    ,val pendingQrSession: PersistedQrSessionDraft? = null
    ,val pendingQrRequestId: String? = null
    ,val outboundFallbackReason: String? = null
    ,val outboundFallbackDetail: String? = null
)
