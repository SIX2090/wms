package com.factory.wms.data.api

import com.factory.wms.data.model.*
import com.google.gson.annotations.SerializedName
import okhttp3.MultipartBody
import okhttp3.ResponseBody
import okhttp3.RequestBody
import retrofit2.Response
import retrofit2.http.*

interface WmsApiService {

    @POST("api/login")
    suspend fun login(@Body request: LoginRequest): Response<ApiEnvelope<LoginData>>

    /** AND-DEF-08：冷启动恢复会话后刷新当前账号角色与真实 AI 灰度能力。 */
    @GET("api/mobile/profile")
    suspend fun getProfile(): Response<ApiEnvelope<UserProfileData>>

    @GET("api/material/search")
    suspend fun searchMaterial(
        @Query("keyword") keyword: String,
        // BUG-2026-09-03-004：已选仓库时传仓库名/编码，返回该仓仓库级账面库存
        @Query("warehouse") warehouse: String? = null
    ): Response<ApiEnvelope<List<MaterialDto>>>

    @GET("api/material/info")
    suspend fun materialInfo(
        @Query("code") code: String,
        @Query("warehouse") warehouse: String? = null,
        @Query("check_id") checkId: Long? = null,
        @Query("stock_barcode") stockBarcode: Int? = null
    ): Response<ApiEnvelope<MaterialDto>>

    @GET("api/material/all")
    suspend fun allMaterials(): Response<ApiEnvelope<List<MaterialDto>>>

    /**
     * AI-MOB-STOCK-F01：库存列表查询（分页）。
     *
     * 复用既有后端端点 `GET /api/mobile/stock/query`（native_api.py），不新增/修改后端。
     * 返回**仓库级账面库存**（服务端经 get_warehouse_stock_quantities 实时聚合，
     * 绝不回退全局 Material.stock）。
     *
     * - warehouse：仓库名或编码，**必填**（AGENTS.md 第二节）。服务端未取到仓库
     *   返回 400「请选择仓库」，Android 侧须先选仓再发起请求。
     * - keyword：按 编码/名称/规格 模糊匹配；为空则返回全部物料分页。
     * - 响应含完整分页元数据（total/page/page_size/total_pages），调用方按
     *   total_pages 翻页合并取全，不得把默认 page_size 当业务上限（R1）。
     *
     * AI-MOB-STOCK-F02（清单 P1-1/P1-2）：sort / stock_filter 为可选参数，
     * 不传时服务端走原 SQL 分页路径、行为不变。
     * - sort：code_asc / code_desc / stock_asc / stock_desc（按仓库级库存排序）
     * - stock_filter：all / nonzero / zero / low（AI-CI-GREEN-005-F04：low 与告警页
     *   同两级口径，即「库存 <= 安全库存」，不再只比最低库存）
     */
    @GET("api/mobile/stock/query")
    suspend fun stockQuery(
        @Query("warehouse") warehouse: String,
        @Query("keyword") keyword: String? = null,
        @Query("page") page: Int = 1,
        @Query("page_size") pageSize: Int = 20,
        @Query("sort") sort: String? = null,
        @Query("stock_filter") stockFilter: String? = null
    ): Response<ApiEnvelope<StockQueryPageData>>

    @POST("api/inbound")
    suspend fun submitInbound(
        @Header("X-Idempotency-Key") requestId: String,
        @Body request: InboundRequest,
        @Tag delivery: SubmissionDelivery? = null,
        @Header("X-WMS-Decimal-Confirmation") decimalConfirmation: String? = null
    ): Response<ApiEnvelope<SubmitResult>>

    @POST("api/outbound/preflight")
    suspend fun preflightOutbound(
        @Body request: OutboundRequest
    ): Response<ApiEnvelope<OutboundPreflightResult>>

    @POST("api/outbound")
    suspend fun submitOutbound(
        @Header("X-Idempotency-Key") requestId: String,
        @Body request: OutboundRequest,
        @Tag delivery: SubmissionDelivery? = null,
        @Header("X-WMS-Decimal-Confirmation") decimalConfirmation: String? = null
    ): Response<ApiEnvelope<SubmitResult>>

    @GET("api/mobile/outbound_qr_config")
    suspend fun getOutboundQrConfig(): Response<ApiEnvelope<OutboundQrConfigDto>>

    @POST("api/outbound/qr_draft")
    suspend fun createOutboundQrDraft(
        @Header("X-Idempotency-Key") requestId: String,
        @Body request: OutboundRequest,
        @Header("X-WMS-Decimal-Confirmation") decimalConfirmation: String? = null
    ): Response<ApiEnvelope<OutboundQrDraftResult>>

    @GET("api/outbound/qr_status/{orderId}")
    suspend fun getOutboundQrStatus(
        @Path("orderId") orderId: Long
    ): Response<ApiEnvelope<OutboundQrStatusResult>>

    @POST("api/outbound/qr_refresh/{orderId}")
    suspend fun refreshOutboundQr(
        @Path("orderId") orderId: Long
    ): Response<ApiEnvelope<OutboundQrDraftResult>>

    @POST("api/outbound/qr_cancel/{orderId}")
    suspend fun cancelOutboundQr(
        @Path("orderId") orderId: Long
    ): Response<ApiEnvelope<OutboundQrCancelResult>>

    @POST("api/stocktake")
    suspend fun submitStocktake(
        @Header("X-Idempotency-Key") requestId: String,
        @Body request: StocktakeRequest,
        @Tag delivery: SubmissionDelivery? = null,
        @Header("X-WMS-Decimal-Confirmation") decimalConfirmation: String? = null
    ): Response<ApiEnvelope<SubmitResult>>

    /** INV-BATCH-001-E：某仓库进行中盘点单列表（盘点提交前必须先选单） */
    @GET("api/stocktake/check_orders")
    suspend fun listPendingCheckOrders(
        @Query("warehouse") warehouse: String? = null
    ): Response<ApiEnvelope<CheckOrdersListData>>

    /**
     * AI-MOB-CHECK-F01：盘点记录回查（仅本人提交的扫码盘点单，分页）。
     * warehouse 为 null 时回看本人全部经手记录；status 缺省只看正常记录。
     */
    @GET("api/mobile/stocktake/list")
    suspend fun listStocktakeRecords(
        @Query("warehouse") warehouse: String? = null,
        @Query("status") status: String? = null,
        @Query("page") page: Int = 1,
        @Query("page_size") pageSize: Int = 20
    ): Response<ApiEnvelope<StocktakeRecordListData>>

    /**
     * AI-APP-FIX-505：盘点记录差异明细下钻（仅本人记录，差异行服务端已排前）。
     */
    @GET("api/mobile/stocktake/detail")
    suspend fun getStocktakeRecordDetail(
        @Query("id") id: Long
    ): Response<ApiEnvelope<StocktakeRecordDetailData>>

    @GET("api/mobile/stocktake/list")
    suspend fun findReceiptScans(@Query("warehouse") warehouse: String, @Query("check_no") number: String,
        @Query("page") page: Int, @Query("status") status: String = "all"): Response<ApiEnvelope<StocktakeRecordListData>>

    @GET("api/mobile/{kind}/list")
    suspend fun findReceiptOrders(@Path("kind") kind: String, @Query("warehouse_code") warehouse: String,
        @Query("keyword") number: String, @Query("page") page: Int): Response<ApiEnvelope<MobileOrderListData>>

    @GET("api/mobile/{kind}/{id}")
    suspend fun getOverviewOrder(@Path("kind") kind: String, @Path("id") id: Int,
        @Query("warehouse_id") warehouseId: String): Response<ApiEnvelope<ReceiptOrderDetail>>

    @GET("api/mobile/{kind}/{id}")
    suspend fun getReceiptOrder(@Path("kind") kind: String, @Path("id") id: Int,
        @Query("warehouse_code") warehouse: String): Response<ApiEnvelope<ReceiptOrderDetail>>

    @Multipart
    @POST("api/ai/document_ocr")
    suspend fun documentOcr(
        @Part image: MultipartBody.Part,
        @Part("document_type") documentType: RequestBody? = null
    ): Response<ApiEnvelope<DocumentOcrResult>>

    /**
     * FEATURE-2026-10-08-EXCEL：单据图片 OCR 提取结果导出 Excel。
     * 服务端返回二进制 xlsx 流；失败时返回 ApiEnvelope JSON 错误。
     */
    @Streaming
    @Multipart
    @POST("api/ai/document_ocr_excel")
    suspend fun documentOcrExcel(
        @Part image: MultipartBody.Part,
        @Part("document_type") documentType: RequestBody? = null
    ): Response<ResponseBody>

    @Multipart
    @POST("mobile/api/recognize_material")
    suspend fun recognizeMaterial(
        @Part image: MultipartBody.Part
    ): Response<ApiEnvelope<RecognizeMaterialResult>>

    @GET("api/warehouses")
    suspend fun getWarehouses(): Response<ApiEnvelope<WarehousesListData>>

    @GET("api/mobile/location/options")
    suspend fun getLocationOptions(
        @Query("warehouse_code") warehouseCode: String,
        @Query("page") page: Int,
        @Query("page_size") pageSize: Int = 100
    ): Response<ApiEnvelope<LocationOptions>>


    /** 2026-09-12 领料部门下拉：启用部门列表 */
    @GET("api/departments")
    suspend fun getDepartments(): Response<ApiEnvelope<DepartmentsListData>>

    /** 2026-09-12 领料人下拉：员工列表，department_id 过滤（选了部门后联动） */
    @GET("api/employees")
    suspend fun getEmployees(
        @Query("department_id") departmentId: Long? = null
    ): Response<ApiEnvelope<EmployeesListData>>

    /** 合同编号模糊搜索（选填合同字段快速匹配：如 0709 匹配 HD260709） */
    @GET("api/mobile/contracts")
    suspend fun searchContracts(
        @Query("keyword") keyword: String? = null
    ): Response<ApiEnvelope<ContractsListData>>

    /** BUG-2026-09-18-008：入库页「供应商」下拉数据源（形状同 api/departments） */
    @GET("api/mobile/suppliers")
    suspend fun getSuppliers(): Response<ApiEnvelope<SuppliersListData>>

    /**
     * 每日明细报表：type=purchase_in（采购入库）/ requisition（领料单），date 缺省为今天。
     * warehouseId 必传：仓 id 字符串或 "all"（全部仓库汇总），禁止漏传（AUD-001b）。
     */
    @GET("api/mobile/report/daily_detail")
    suspend fun dailyReportDetail(
        @Query("type") type: String,
        @Query("date") date: String? = null,
        @Query("warehouse_id") warehouseId: String,
        @Query("page") page: Int = 1,
        @Query("page_size") pageSize: Int = 20
    ): Response<ApiEnvelope<DailyReportData>>

    /**
     * 库存日报（AI-MOB-RPT-F02）：按仓库查看当天各物料结存明细（只读）。
     * warehouseId 必传（仓库必填，AGENTS.md §二；不支持全部仓库汇总——
     * 结存跨仓无意义）；summary 基于过滤后全集，与分页解耦（R1）。
     */
    @GET("api/mobile/report/stock_daily")
    suspend fun stockDailyReport(
        @Query("warehouse_id") warehouseId: String,
        @Query("keyword") keyword: String? = null,
        @Query("sort") sort: String = "code_asc",
        @Query("page") page: Int = 1,
        @Query("page_size") pageSize: Int = 20,
        // AI-MOB-RPT-F03：历史日期（yyyy-MM-dd），null 时服务端按今天
        @Query("date") date: String? = null
    ): Response<ApiEnvelope<StockDailyReportData>>

    /**
     * 出入库明细（AI-MOB-RPT-F01 收尾：Android 消费页）：按仓库查看指定
     * 日期范围内的出入库流水明细（只读，零写操作）。
     * warehouseId 必传（仓库必填，AGENTS.md §二）；startDate/endDate 默认今天，
     * 结束日期不允许晚于今天（服务端 400，客户端前置钳制）；direction 方向过滤
     * in=入库 / out=出库 / all=不限；summary 基于过滤后全集，与分页解耦（R1）。
     */
    @GET("api/mobile/report/in_out_detail")
    suspend fun inOutDetailReport(
        @Query("warehouse_id") warehouseId: String,
        @Query("start_date") startDate: String? = null,
        @Query("end_date") endDate: String? = null,
        @Query("direction") direction: String = "all",
        @Query("keyword") keyword: String? = null,
        @Query("sort") sort: String = "time_desc",
        @Query("page") page: Int = 1,
        @Query("page_size") pageSize: Int = 20
    ): Response<ApiEnvelope<InOutDetailReportData>>

    /**
     * 库存台账（AI-MOB-LDG-F01）：按单一物料查看库存流水账——期初结存/逐笔
     * 入出/行级结存/期末结存（只读，零写操作），口径与电脑端库存台账同源。
     * warehouseId 必传（仓库必填，AGENTS.md §二）；materialCode 必传且为精确
     * 编码（单一物料口径，AI-OS-LD-001；模糊找料先走 api/material/search）；
     * startDate/endDate 可空——空 = 全部流水/今天（用户决策默认口径）；
     * summary 基于过滤后全集，与分页解耦（R1）。
     */
    @GET("api/mobile/report/stock_ledger")
    suspend fun stockLedgerReport(
        @Query("warehouse_id") warehouseId: String,
        @Query("material_code") materialCode: String,
        @Query("start_date") startDate: String? = null,
        @Query("end_date") endDate: String? = null,
        @Query("page") page: Int = 1,
        @Query("page_size") pageSize: Int = 20
    ): Response<ApiEnvelope<StockLedgerReportData>>

    /**
     * 已建账明细列表（P1-C）。
     *
     * R1：此前无分页参数，服务端写死 200 条上限，第 201 条之后手机端看不到。
     * 现在支持 page/page_size，响应带 total/total_pages/built_total/built_quantity。
     */
    @GET("api/opening_stock")
    suspend fun getOpeningStock(
        @Query("warehouse_id") warehouseId: Int? = null,
        @Query("keyword") keyword: String? = null,
        @Query("page") page: Int = 1,
        @Query("page_size") pageSize: Int = 20
    ): Response<ApiEnvelope<OpeningStockListData>>

    @POST("api/opening_stock")
    suspend fun submitOpeningStock(
        @Header("X-Idempotency-Key") requestId: String,
        @Body request: OpeningStockRequest,
        @Header("X-WMS-Decimal-Confirmation") decimalConfirmation: String? = null
    ): Response<ApiEnvelope<SubmitResult>>

    /**
     * 编辑已建账明细（P1-C）：按差额调整数量/单价。
     *
     * 只提交要改的字段（PATCH 语义）；服务端走 _apply_opening_stock_balance，
     * 按 delta = new − old 调整总账并写 opening 流水，不允许换物料/换仓库。
     */
    @POST("api/opening_stock/{lineId}")
    suspend fun updateOpeningStock(
        @Header("X-Idempotency-Key") requestId: String,
        @Path("lineId") lineId: Int,
        @Body request: OpeningStockUpdateRequest,
        @Header("X-WMS-Decimal-Confirmation") decimalConfirmation: String? = null
    ): Response<ApiEnvelope<OpeningStockUpdateResult>>

    @POST("api/mobile/inbound_draft")
    suspend fun createInboundDraft(
        @Header("X-Idempotency-Key") requestId: String,
        @Body request: InboundDraftRequest,
        @Header("X-WMS-Decimal-Confirmation") decimalConfirmation: String? = null
    ): Response<ApiEnvelope<InboundDraftResult>>

    /**
     * 语音建单：说「领8*25螺丝 1000个」→ 生成领料单草稿（pending，不扣库存）。
     *
     * 两阶段：dry_run=true 只解析匹配（消歧）；dry_run=false 建草稿。
     * 多命中时后端返回 match_status=multiple + matches，由客户端点选后再建单。
     */
    /**
     * AI-VOICE-INTENT-001：语音意图理解——ASR 文本交后端 LLM 意图路由，
     * 返回移动端动作（navigate/reply/fallback_local）。
     * App 本地 contains 解析降级为该端点不可用时的兜底。
     */
    @POST("api/mobile/voice_intent")
    suspend fun voiceIntent(
        @Header("X-Idempotency-Key") requestId: String,
        @Body request: VoiceIntentRequest
    ): Response<ApiEnvelope<VoiceIntentResult>>

    /**
     * AI-ASSISTANT-MOBILE-001：App 端 AI 助手对话（与 PC 共用处理链，
     * 支持 28 个意图：查库存/查单号/今日概况/建单草稿/分析问答）。
     */
    @POST("api/mobile/assistant_chat")
    suspend fun assistantChat(
        @Header("X-Idempotency-Key") requestId: String,
        @Body request: AssistantChatRequest
    ): Response<ApiEnvelope<AssistantChatResult>>

    @POST("api/mobile/voice_out_draft")
    suspend fun voiceOutDraft(
        @Header("X-Idempotency-Key") requestId: String,
        @Body request: VoiceOutDraftRequest,
        @Header("X-WMS-Decimal-Confirmation") decimalConfirmation: String? = null
    ): Response<ApiEnvelope<VoiceOutDraftResult>>

    @GET("api/mobile/dashboard")
    suspend fun getDashboard(
        // BUG-2026-09-10-010：首页概览支持指定仓库 / all（全部仓库汇总）；
        // 不传则由服务端回退默认仓（兼容旧行为）
        @Query("warehouse_id") warehouseId: String? = null
    ): Response<ApiEnvelope<DashboardDto>>

    // ── 首页概览下钻（AI-MOB-DRILLDOWN-01）──
    // 后端三个列表接口早已存在，手机端此前未接入：首页「库存告警」只跳到
    // 查库存的空搜索框、「待处理单据」点了完全没反应。以下为对应声明。

    // 仓库统一传 warehouse_id（服务端 resolve_request_warehouse 支持 id/code/name）：
    // 首页存的本来就是仓库 id，用 id 可规避同名仓库的歧义。

    /** 库存告警清单：仓库级库存 <= 安全库存的物料（含低于最低库存的），按缺口排序。 */
    @GET("api/mobile/alert/list")
    suspend fun getAlertList(
        @Query("warehouse_id") warehouseId: String,
        @Query("page") page: Int = 1,
        @Query("page_size") pageSize: Int = 20
    ): Response<ApiEnvelope<AlertListData>>

    /** 入库单列表：status 传 pending/completed 筛选，留空为全部。 */
    @GET("api/mobile/in_order/list")
    suspend fun getInOrderList(
        @Query("warehouse_id") warehouseId: String,
        @Query("status") status: String? = null,
        @Query("keyword") keyword: String? = null,
        @Query("page") page: Int = 1,
        @Query("page_size") pageSize: Int = 20
    ): Response<ApiEnvelope<MobileOrderListData>>

    /** 出库单列表：status 传 pending/completed 筛选，留空为全部。 */
    @GET("api/mobile/out_order/list")
    suspend fun getOutOrderList(
        @Query("warehouse_id") warehouseId: String,
        @Query("status") status: String? = null,
        @Query("keyword") keyword: String? = null,
        @Query("page") page: Int = 1,
        @Query("page_size") pageSize: Int = 20
    ): Response<ApiEnvelope<MobileOrderListData>>

    @Multipart
    @POST("mobile/api/asr")
    suspend fun asrAudio(
        @Part audio: MultipartBody.Part
    ): Response<AsrResult>

    // ── 物料档案（多图） ──

    @GET("mobile/api/enroll/options")
    suspend fun enrollmentOptions(): Response<ApiEnvelope<EnrollmentOptions>>

    @GET("mobile/api/enroll/lookup")
    suspend fun enrollmentLookup(
        @Query("warehouse") warehouse: String,
        @Query("code") code: String,
        @Query("reference") reference: String,
        @Query("brand") brand: String = "",
        @Query("model") model: String = ""
    ): Response<ApiEnvelope<EnrollmentResult>>

    @GET("mobile/api/enroll/next-code")
    suspend fun enrollmentNextCode(
        @Query("category_id") categoryId: Int
    ): Response<ApiEnvelope<PredictedCodeResult>>

    @POST("mobile/api/enroll/save")
    suspend fun saveEnrollment(@Body data: Map<String, @JvmSuppressWildcards Any>): Response<ApiEnvelope<EnrollmentResult>>

    @Multipart
    @POST("mobile/api/enroll/ocr")
    suspend fun readEnrollmentLabel(@Part image: MultipartBody.Part): Response<ApiEnvelope<EnrollmentResult>>

    @GET("mobile/api/material_archive/search")
    suspend fun searchMaterialArchive(
        @Query("keyword") keyword: String
    ): Response<ApiEnvelope<List<MaterialArchiveDto>>>

    @GET("mobile/api/material_archive/{id}/images")
    suspend fun getMaterialArchiveImages(
        @Path("id") id: Int
    ): Response<ApiEnvelope<MaterialArchiveImagesData>>

    @Multipart
    @POST("mobile/api/material_archive/{id}/images")
    suspend fun uploadMaterialArchiveImage(
        @Path("id") id: Int,
        @Part image: MultipartBody.Part
    ): Response<ApiEnvelope<MaterialArchiveImageDto>>

    @DELETE("mobile/api/material_archive/images/{imageId}")
    suspend fun deleteMaterialArchiveImage(
        @Path("imageId") imageId: Int
    ): Response<ApiEnvelope<Unit>>

    // ── 远程打印队列（提交入库/出库后"打印单据"、物料档案"打印"） ──

    // 和网页共用的接口，job_id 在顶层。客户端只需确认入队成功。
    @POST("print_queue/jobs")
    suspend fun createPrintJob(
        @Header("X-Idempotency-Key") requestId: String,
        @Body request: PrintJobRequest
    ): Response<ApiEnvelope<Unit>>

    /**
     * AI-MOB-CRASH-01：崩溃上报。服务端不强制鉴权（崩溃可能发生在登录前 /
     * token 失效后），仅在有合法 Bearer 时记录用户名。上报失败由
     * [com.factory.wms.util.CrashReporter] 保留本地文件待下次启动重试。
     */
    @POST("api/mobile/crash_report")
    suspend fun reportCrash(@Body request: CrashReportRequest): Response<ApiEnvelope<Unit>>
}

/**
 * 语音指令云识别结果。
 *
 * 后端 /mobile/api/asr 走后端中转（腾讯云一句话识别），返回结构不是
 * [ApiEnvelope] 包裹，而是扁平的 `{status, text, msg}`：
 * - 成功：`{"status": "success", "text": "入库"}`
 * - 失败：`{"status": "error", "msg": "..."}`（HTTP 400/500/502）
 */
data class AsrResult(
    @SerializedName("status") val status: String?,
    @SerializedName("text") val text: String?,
    @SerializedName("msg") val msg: String?
) {
    fun isOk(): Boolean = status == "success"
}

data class OcrItem(
    val code: String?,
    val name: String?,
    val spec: String?,
    val quantity: Double?,
    val price: Double?,
    val matched: Boolean?,
    val unit: String?
)

data class DocumentOcrResult(
    val document_type: String?,
    val supplier: String?,
    val order_no: String?,
    val date: String?,
    val items: List<OcrItem>?,
    val remarks: String?,
    val reply: String?,
    val matches: List<MaterialDto>?,
    val match_count: Int?,
    val extracted: ExtractedDocument?
)

data class ExtractedDocument(
    @SerializedName("document_type") val documentType: String?,
    val supplier: String?,
    @SerializedName("order_no") val orderNo: String?,
    @SerializedName("purchase_order_no") val purchaseOrderNo: String?,
    val date: String?,
    val items: List<OcrItem>?,
    val remarks: String?
)

data class RecognizeMaterialResult(
    val reply: String?,
    val extracted: ExtractedMaterial?,
    val matches: List<MaterialDto>?,
    val match_count: Int?
)

data class ExtractedMaterial(
    val code: String?,
    val name: String?,
    val spec: String?,
    val quantity: Double?,
    val confidence: Double?,
    val description: String?
)
