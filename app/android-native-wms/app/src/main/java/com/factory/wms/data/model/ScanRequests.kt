package com.factory.wms.data.model

import com.google.gson.annotations.SerializedName

data class ScanLine(
    val material_code: String,
    val quantity: Double,
    val price: Double? = null,
    val warehouse_code: String? = null,
    val location_code: String? = null,
    @Transient val material_name: String? = null,
    @Transient val material_spec: String? = null,
    @Transient val material_brand: String? = null,
    @Transient val material_unit: String? = null
)

data class InboundRequest(
    val lines: List<ScanLine>,
    @SerializedName("business_type") val businessType: String = "采购入库",
    val warehouse: String? = null,
    @SerializedName("warehouse_code") val warehouseCode: String? = null,
    /**
     * BUG-2026-09-18-008 供应商（选填）：Supplier 主键，后端写入 InOrder.supplier_id。
     *
     * 此前手机入库单 supplier_id 恒为空，导致每日报表「采购入库」的供应商列
     * 永远空白、采购对账断链。后端对无效 id 会硬拒（'请选择有效的供应商'）。
     */
    @SerializedName("supplier_id") val supplierId: Long? = null,
    /** 供应商名称/编码文本（选填）：仅在 [supplierId] 为空时作为兜底模糊匹配 */
    val supplier: String? = null,
    /** 合同编号（选填）：命中合同档案由后端回填 contract_id/工程名称 */
    @SerializedName("contract_no") val contractNo: String? = null,
    /** 2026-12-06 入库用途（其他入库快捷用途，如生产退料/盘盈补录/样品归还/其他入库） */
    val purpose: String? = null,
    /** 2026-12-06 退料/交料部门主键（其他入库选填，由后端自动写入备注） */
    @SerializedName("department_id") val departmentId: Long? = null,
    /** 2026-12-06 退料/交料部门名称（选填文本兜底） */
    val department: String? = null,
    /** 2026-12-06 退料/交料人员工主键（其他入库选填，由后端自动写入备注） */
    @SerializedName("employee_id") val employeeId: Long? = null,
    /** 2026-12-06 退料/交料人姓名（选填文本兜底） */
    val returner: String? = null,
    /** 入库备注（选填）：现场常用来记送货单号/采购单号/退料说明，留空则后端写默认值 */
    val remark: String? = null,
    val evidence: List<String> = emptyList()
)

val DEFAULT_OTHER_IN_PURPOSES = listOf("生产退料", "盘盈补录", "样品归还", "其他入库")

data class OutboundPreflightResult(
    @SerializedName("warehouse_code") val warehouseCode: String? = null
)

data class OutboundRequest(
    val lines: List<ScanLine>,
    // BUG-2026-09-10-002：手机端出库支持「领料单」(OU) 与「其他出库」(OO)；
    // 旧的 "Android扫码出库" 会让手机出的库进不了每日报表、PC 领料列表也看不到。
    @SerializedName("business_type") val businessType: String = "领料单",
    val warehouse: String? = null,
    @SerializedName("warehouse_code") val warehouseCode: String? = null,
    val receiver: String? = null,
    val department: String? = null,
    /** 2026-09-12 领料部门（选填）：Department 主键，后端写入 OutOrder.department_id */
    @SerializedName("department_id") val departmentId: Long? = null,
    /** 2026-09-12 领料人（选填）：员工姓名，后端写入 OutOrder.picker */
    val picker: String? = null,
    /** 2026-12-06 领用人员工主键（选填）：用于首次微信扫码当面绑定与校验 */
    @SerializedName("employee_id") val employeeId: Long? = null,
    /** 2026-12-06 出库用途（其他出库快捷用途，如破损报损/遗失/样品/外借等） */
    val purpose: String? = null,
    /** 2026-12-06 未扫码直接/应急出库原因（选填/按开关要求） */
    @SerializedName("fallback_reason") val fallbackReason: String? = null,
    /** 2026-12-06 未扫码直接/应急出库补充说明（选“其他原因”时必填） */
    @SerializedName("fallback_detail") val fallbackDetail: String? = null,
    /** 合同编号（选填）：命中合同档案由后端回填 contract_id/工程名称 */
    @SerializedName("contract_no") val contractNo: String? = null,
    /** 出库备注（选填）：后端独立保存，不再被来源标记覆盖 */
    val remark: String? = null,
    val evidence: List<String> = emptyList()
)

val DEFAULT_OTHER_OUT_PURPOSES = listOf("破损报损", "遗失", "样品/外借", "辅助耗材", "其他出库")
val DEFAULT_REQUISITION_DIRECT_REASONS = listOf("未带手机", "手脏不便操作", "拒绝扫码", "网络异常", "其他原因")
val DEFAULT_OTHER_OUT_DIRECT_REASONS = listOf("破损报损", "遗失核销", "无外部领用人", "未带手机", "拒绝扫码", "其他原因")

/** 手机端出库微信扫码确认开关配置（GET /api/mobile/outbound_qr_config）。 */
data class OutboundQrConfigDto(
    @SerializedName("outbound_qr_confirm_enabled") val outboundQrConfirmEnabled: Boolean? = true,
    @SerializedName("outbound_allow_direct_fallback") val outboundAllowDirectFallback: Boolean? = true,
    @SerializedName("other_out_allow_direct") val otherOutAllowDirect: Boolean? = true,
    @SerializedName("outbound_qr_ttl_seconds") val outboundQrTtlSeconds: Int? = 300,
    @SerializedName("other_out_purposes") val otherOutPurposes: List<String>? = null,
    @SerializedName("requisition_direct_reasons") val requisitionDirectReasons: List<String>? = null,
    @SerializedName("other_out_direct_reasons") val otherOutDirectReasons: List<String>? = null
) {
    fun qrConfirmEnabled(): Boolean = outboundQrConfirmEnabled != false
    fun allowDirectFor(businessType: String): Boolean =
        if (businessType == "其他出库") otherOutAllowDirect != false else outboundAllowDirectFallback != false
    fun purposesForOtherOut(): List<String> =
        otherOutPurposes?.takeIf { it.isNotEmpty() } ?: DEFAULT_OTHER_OUT_PURPOSES
    fun directReasonsFor(businessType: String): List<String> =
        if (businessType == "其他出库") {
            otherOutDirectReasons?.takeIf { it.isNotEmpty() } ?: DEFAULT_OTHER_OUT_DIRECT_REASONS
        } else {
            requisitionDirectReasons?.takeIf { it.isNotEmpty() } ?: DEFAULT_REQUISITION_DIRECT_REASONS
        }
}

/** POST /api/outbound/qr_draft & POST /api/outbound/qr_refresh/<id> 响应数据。 */
data class OutboundQrDraftResult(
    @SerializedName("order_id") val orderId: Long? = null,
    @SerializedName("order_no") val orderNo: String? = null,
    @SerializedName("business_type") val businessType: String? = null,
    val purpose: String? = null,
    @SerializedName("confirm_url") val confirmUrl: String? = null,
    @SerializedName("qr_png_base64") val qrPngBase64: String? = null,
    @SerializedName("expires_at") val expiresAt: String? = null,
    @SerializedName("ttl_seconds") val ttlSeconds: Int? = 300,
    @SerializedName("preset_picker_name") val presetPickerName: String? = null,
    @SerializedName("preset_employee_id") val presetEmployeeId: Long? = null
)

/** GET /api/outbound/qr_status/<id> 轮询响应数据。 */
data class OutboundQrStatusResult(
    @SerializedName("order_id") val orderId: Long? = null,
    @SerializedName("order_no") val orderNo: String? = null,
    @SerializedName("business_type") val businessType: String? = null,
    @SerializedName("order_status") val orderStatus: String? = null,
    val status: String? = null,
    @SerializedName("confirmed_by") val confirmedBy: String? = null,
    @SerializedName("confirmed_at") val confirmedAt: String? = null,
    @SerializedName("expires_at") val expiresAt: String? = null,
    @SerializedName("remaining_seconds") val remainingSeconds: Int? = 0
)

/** POST /api/outbound/qr_cancel/<id> 响应数据。 */
data class OutboundQrCancelResult(
    @SerializedName("order_id") val orderId: Long? = null,
    @SerializedName("order_no") val orderNo: String? = null,
    val status: String? = null
)

data class StocktakeLine(
    val material_code: String,
    val actual_stock: Double,
    val system_stock: Double? = null,
    /** 启用库位管理时作为盘点区域/库位写入盘点明细。 */
    val area: String? = null
)

data class StocktakeRequest(
    val lines: List<StocktakeLine>,
    val mode: String = "scan",
    val warehouse: String? = null,
    @SerializedName("warehouse_code") val warehouseCode: String? = null,
    /** INV-BATCH-001-E：所选 PC 进行中盘点单 id（必填，后端强制校验） */
    @SerializedName("check_id") val checkId: Long? = null
)

/** INV-BATCH-001-E 盘点单选单列表项（GET /api/stocktake/check_orders data.orders 元素）。 */
data class CheckOrderDto(
    val id: Long,
    @SerializedName("check_no") val checkNo: String,
    val warehouse: String? = null,
    val date: String? = null,
    val remark: String? = null,
    @SerializedName("frozen_at") val frozenAt: String? = null,
    @SerializedName("item_count") val itemCount: Int? = null,
    @SerializedName("counted_count") val countedCount: Int? = null
) {
    fun progressLabel(): String? = itemCount?.let { total ->
        countedCount?.let { "已盘 $it/$total 行" } ?: "共 $total 行"
    }
}

/** INV-BATCH-001-E 盘点单列表响应（data.orders）。 */
data class CheckOrdersListData(
    val orders: List<CheckOrderDto> = emptyList()
)

/**
 * AI-MOB-CHECK-F01 盘点记录回查项（GET /api/mobile/stocktake/list data.items 元素）。
 *
 * 后端仅返回本人（operator_id == 当前登录用户）提交的记录。
 * 注意 BUG-2026-08-24-007：后端可空列在 Kotlin 侧必须声明为可空，
 * Gson 绕过 Kotlin 默认值，非空声明会在反序列化时抛异常。
 */
data class StocktakeRecordDto(
    val id: Long = 0,
    @SerializedName("check_no") val checkNo: String? = null,
    val date: String? = null,
    val warehouse: String? = null,
    /** completed（正常）/ void（已作废留痕） */
    val status: String? = null,
    val remark: String? = null,
    @SerializedName("created_at") val createdAt: String? = null,
    /** 本单盘点明细条数 */
    @SerializedName("item_count") val itemCount: Int? = null,
    /** 其中有差异的条数 */
    @SerializedName("diff_count") val diffCount: Int? = null,
    /** 关联的 PC 盘点批次单号（INV-BATCH-001-E 后手机盘点一律挂批次） */
    @SerializedName("batch_no") val batchNo: String? = null,
    @SerializedName("batch_status") val batchStatus: String? = null,
    @SerializedName("batch_status_label") val batchStatusLabel: String? = null,
    /** 调整草稿审核状态：pending 待审核 / completed 已审核 / 空串 未生成 */
    @SerializedName("adjustment_status") val adjustmentStatus: String? = null
)

/** AI-MOB-CHECK-F01 盘点记录回查响应（分页信封，R1）。 */
data class StocktakeRecordListData(
    val items: List<StocktakeRecordDto> = emptyList(),
    val total: Int = 0,
    val page: Int = 1,
    @SerializedName("page_size") val pageSize: Int = 20,
    @SerializedName("total_pages") val totalPages: Int = 0
)

/**
 * AI-APP-FIX-505 盘点记录差异明细行（GET /api/mobile/stocktake/detail items 元素）。
 * 服务端已把差异行排在前面；is_diff 口径与 PC 一致（|difference| > STOCK_COMPARE_EPSILON）。
 * 后端可空列一律声明可空（BUG-2026-08-24-007：Gson 绕过 Kotlin 默认值）。
 */
data class StocktakeRecordDetailItemDto(
    @SerializedName("material_code") val materialCode: String? = null,
    @SerializedName("material_name") val materialName: String? = null,
    val spec: String? = null,
    val brand: String? = null,
    val unit: String? = null,
    /** 盘点区域（启用分区盘点时非空） */
    val area: String? = null,
    /** 账面库存 */
    @SerializedName("system_stock") val systemStock: Double? = null,
    /** 实盘数量 */
    @SerializedName("actual_stock") val actualStock: Double? = null,
    val difference: Double? = null,
    @SerializedName("is_diff") val isDiff: Boolean? = null
)

/** AI-APP-FIX-505 盘点记录差异明细下钻响应。 */
data class StocktakeRecordDetailData(
    val id: Long = 0,
    @SerializedName("check_no") val checkNo: String? = null,
    val date: String? = null,
    val warehouse: String? = null,
    val status: String? = null,
    val remark: String? = null,
    val items: List<StocktakeRecordDetailItemDto> = emptyList(),
    @SerializedName("batch_totals") val batchTotals: List<StocktakeRecordDetailItemDto>? = null
)

/**
 * 盘点草稿持久化负载（断点续盘，BUG-2026-09-03-003）：
 * 盘点进行中 APP 被系统回收/误关后，重新进入盘点页可恢复上次未提交清单。
 */
data class StocktakeDraft(
    @SerializedName("warehouse_code") val warehouseCode: String? = null,
    @SerializedName("warehouse_name") val warehouseName: String? = null,
    /** INV-BATCH-001-E：上次所选盘点单（恢复后自动回选，仍进行中才可提交） */
    @SerializedName("check_id") val checkId: Long? = null,
    val lines: List<ScanLine> = emptyList(),
    val requestId: String? = null,
    val selectedArea: String? = null,
    val quantityDrafts: Map<String, QuantityDraft>? = null,
    val materialUnits: Map<String, String>? = null,
    val materialWarnings: Map<String, String>? = null,
    val materialSpecs: Map<String, String>? = null,
    val materialNames: Map<String, String>? = null
)
