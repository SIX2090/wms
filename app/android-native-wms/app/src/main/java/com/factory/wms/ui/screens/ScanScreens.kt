package com.factory.wms.ui.screens

import com.factory.wms.ui.viewmodel.scan.MATERIAL_PENDING

import androidx.activity.compose.BackHandler
import android.graphics.BitmapFactory
import android.util.Base64
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.*
import androidx.compose.material.icons.outlined.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.res.vectorResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.factory.wms.R
import com.factory.wms.data.model.CheckOrderDto
import com.factory.wms.data.model.DEFAULT_OTHER_IN_PURPOSES
import com.factory.wms.data.model.ScanLine
import com.factory.wms.data.model.WarehouseDto
import com.factory.wms.ui.components.DecimalReviewDialog
import com.factory.wms.ui.components.OfflineDataBanner
import com.factory.wms.ui.components.PartyPickerDialog
import com.factory.wms.ui.components.PartyPickerItem
import com.factory.wms.ui.components.PartySelectorCard
import com.factory.wms.ui.components.ScannerDialog
import com.factory.wms.ui.components.VoiceDraftCreatedBanner
import com.factory.wms.ui.components.WarehousePickerDialog
import com.factory.wms.ui.components.WmsEmptyState
import com.factory.wms.ui.components.WmsGradientHeader
import com.factory.wms.ui.components.WmsInfoCell
import com.factory.wms.ui.components.WmsSubmitConfirmDialog
import com.factory.wms.ui.components.wmsFilterChipBorder
import com.factory.wms.ui.components.wmsFilterChipColors
import com.factory.wms.ui.components.wmsOutlinedTextFieldColors
import com.factory.wms.ui.theme.*
import com.factory.wms.ui.viewmodel.scan.OutboundQrSessionState
import com.factory.wms.ui.viewmodel.scan.ScanViewModel
import com.factory.wms.ui.viewmodel.scan.SubmittedPrintInfo
import com.factory.wms.util.formatQuantity
import com.factory.wms.util.unitSummary
import com.factory.wms.util.ScanFeedback
import com.factory.wms.ui.util.formatQty
import com.factory.wms.ui.util.toPositiveQtyOrNull
import com.factory.wms.ui.util.toQtyOrNull
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import androidx.lifecycle.compose.collectAsStateWithLifecycle

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun InboundScreen(
    viewModel: ScanViewModel,
    onBack: () -> Unit,
    homeWarehouseId: String? = null
) {
    val uiState by viewModel.uiState.collectAsStateWithLifecycle()
    var showSubmitDialog by remember { mutableStateOf(false) }
    var showScannerDialog by rememberSaveable { mutableStateOf(false) }
    var showWarehouseDialog by remember { mutableStateOf(false) }
    // BUG-2026-09-18-008：供应商下拉（选填）弹窗开关
    var showSupplierDialog by remember { mutableStateOf(false) }
    // 2026-12-06：其他入库（生产退料）复用部门/员工下拉弹窗开关
    var showDepartmentDialog by remember { mutableStateOf(false) }
    var showEmployeeDialog by remember { mutableStateOf(false) }
    var manualCode by rememberSaveable { mutableStateOf("") }
    var manualQty by rememberSaveable { mutableStateOf("1") }
    var acknowledgedPrintTargetId by remember { mutableStateOf<Int?>(null) }
    val snackbarHostState = remember { SnackbarHostState() }
    val scope = rememberCoroutineScope()

    LaunchedEffect(homeWarehouseId) {
        viewModel.restoreEditDraft("inbound")
        viewModel.useHomeWarehouse(homeWarehouseId)
        if (uiState.warehouses.isEmpty() && !uiState.warehousesLoading) {
            viewModel.loadWarehouses()
        }
        // BUG-2026-09-18-008：供应商档案只需拉一次，用于「供应商」下拉
        if (uiState.suppliers.isEmpty() && !uiState.suppliersLoading) {
            viewModel.loadSuppliers()
        }
        // 2026-12-06：其他入库（生产退料）复用出库页现有的「部门 / 员工」下拉
        if (uiState.departments.isEmpty() && !uiState.departmentsLoading) {
            viewModel.loadDepartments()
        }
        if (uiState.employees.isEmpty() && !uiState.employeesLoading) {
            viewModel.loadEmployees()
        }
    }

    LaunchedEffect(uiState.error) {
        uiState.error?.let {
            snackbarHostState.showSnackbar(it, duration = SnackbarDuration.Short)
            viewModel.clearError()
        }
    }
    LaunchedEffect(uiState.success) {
        uiState.success?.let {
            snackbarHostState.showSnackbar(it, duration = SnackbarDuration.Short)
            viewModel.clearSuccess()
        }
    }
    LaunchedEffect(uiState.offlineQueuedNotice) {
        uiState.offlineQueuedNotice?.let {
            snackbarHostState.showSnackbar(it, duration = SnackbarDuration.Long)
            viewModel.clearOfflineQueuedNotice()
        }
    }

    ScanScreenBase(
        // BUG-2026-09-18-007：标题不再写死"扫码入库"。
        // 本页支持 扫码添加 / 手动添加 / 语音建单 三种录入口，标题写"扫码"与
        // 底部 Tab「入库」两套口径，用户从"手工添加"进来看到"扫码入库"会怀疑
        // 进错了页面（现场反馈）。统一为业务动作名，与 Tab 一致；
        // "扫码"只作为其中一种录入方式出现在按钮文案里。
        title = "入库",
        gradient = CardBlue,
        onBack = onBack,
        scanLines = uiState.scanLines,
        totalQuantity = uiState.totalQuantity,
        viewModel = viewModel,
        snackbarHostState = snackbarHostState,
        isLoading = uiState.isLoading,
        showScannerDialog = showScannerDialog,
        onShowScanner = { showScannerDialog = true },
        onDismissScanner = {
            showScannerDialog = false
            viewModel.clearMaterialSuggestions()
        },
        manualCode = manualCode,
        manualQty = manualQty,
        onManualCodeChange = {
            manualCode = it
            viewModel.searchMaterialSuggestions(it)
        },
        onManualQtyChange = { manualQty = it },
        materialSuggestions = uiState.materialSuggestions,
        materialSuggestionsLoading = uiState.materialSuggestionsLoading,
        truncatedMaterialTotal = uiState.truncatedMaterialTotal,
        onMaterialSuggestionSelected = { material ->
            manualCode = material.code.orEmpty()
            viewModel.clearMaterialSuggestions()
        },
        // AI-MOB-OFFLINE-01：断网提交已暂存条数 / 失败条数 / 人工重试
        offlinePendingCount = uiState.offlinePendingCount,
        offlineFailedCount = uiState.offlineFailedCount,
        offlineNeedsReview = uiState.offlineNeedsReview,
        offlineReadError = uiState.offlineReadError,
        offlineSyncMessage = uiState.offlineSyncMessage,
        offlineRetryAvailable = uiState.offlineRetryAvailable,
        onRetryOffline = { viewModel.retryOfflineSync() },
        onManualAdd = {
            // AI-APP-FIX-105 / BUG-2026-09-26-001：非法/非正数量拦截提示，
            // 禁止 `?: 1.0` 静默兜底（输入 "abc" 按 1 入库、"0"/负数直接放行，现场无感知即错账）。
            val qty = manualQty.toPositiveQtyOrNull()
            if (manualCode.isNotBlank() && qty != null) {
                val accepted = viewModel.checkAndAddScanLine(
                    ScanLine(
                        material_code = manualCode.trim(),
                        quantity = qty,
                        location_code = uiState.selectedLocation.ifBlank { null }
                    )
                )
                if (accepted) {
                    manualCode = ""
                    manualQty = "1"
                    viewModel.clearMaterialSuggestions()
                    showScannerDialog = false
                } else scope.launch {
                    snackbarHostState.showSnackbar("未能加入清单，已保留本次输入")
                }
            } else if (manualCode.isNotBlank()) {
                scope.launch {
                    snackbarHostState.showSnackbar("请输入大于 0 的有效数量", duration = SnackbarDuration.Short)
                }
            }
        },
        onScanBarcode = { barcode ->
            if (viewModel.addCameraScanLine(barcode, uiState.selectedLocation.ifBlank { null }))
                ScanBarcodeResult.Added else ScanBarcodeResult.Rejected
        },
        onSubmitClick = { scope.launch { if (viewModel.reviewScanMaterials()) showSubmitDialog = true } },
        submitLabel = "提交入库",
        submitColor = CardBlue,
        // BUG-2026-09-18-009：入库产生单据，需要库位选择 + 拍照取证（原先靠文案隐式开启）
        showLocationSelector = true,
        showEvidenceCapture = true,
        submittedPrint = uiState.submittedPrint,
        printLoading = uiState.printLoading,
        onPrintOrder = { viewModel.printSubmittedOrder() },
        onDismissPrint = { viewModel.clearSubmittedPrint() },
        header = {
            Column {
                if (uiState.editDraftUnreadable) {
                    UnreadableDraftRecovery("入库", uiState.pendingSubmissionId == null) { viewModel.clearScanLines() }
                }
                // AI-APP-FIX-406：WarehouseSelectorCard 并入 PartySelectorCard（同款视觉，消除重复实现）
                PartySelectorCard(
                    label = "收货仓库",
                    placeholder = "请选择仓库",
                    valueText = uiState.selectedWarehouse?.let { "${it.code} ${it.name.orEmpty()}" },
                    icon = Icons.Outlined.Warehouse,
                    accentColor = CardBlue,
                    onClick = { showWarehouseDialog = true }
                )
                Spacer(Modifier.height(8.dp))
                if (uiState.inboundBusinessType == "采购入库") {
                    uiState.selectedSupplier?.let {
                        TextButton(onClick = { showSupplierDialog = true }) { Text("供应商 · " + it.name.orEmpty()) }
                    } ?: uiState.previousSupplier?.let {
                        TextButton(onClick = viewModel::reusePreviousParty) { Text("沿用上单供应商 · " + it.name.orEmpty()) }
                    }
                }
                // 2026-12-06：方案 A —— 入库页顶部切换「采购入库 / 其他入库（生产退料）」，与出库页对称
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    listOf("采购入库" to "采购入库", "其他入库" to "其他入库 / 退料").forEach { (typeKey, typeLabel) ->
                        val selected = uiState.inboundBusinessType == typeKey
                        FilterChip(
                            selected = selected,
                            onClick = { viewModel.selectInboundBusinessType(typeKey) },
                            label = { Text(typeLabel, fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal) },
                            colors = wmsFilterChipColors(CardBlue),
                            border = wmsFilterChipBorder(selected, CardBlue),
                            modifier = Modifier.weight(1f)
                        )
                    }
                }
            }
        },
        detailsCount = if (uiState.inboundBusinessType == "其他入库") {
            listOf(
                uiState.inboundPurpose.isNotBlank(),
                uiState.selectedDepartment != null,
                uiState.selectedEmployee != null,
                uiState.contractNo.isNotBlank(),
                uiState.inboundRemark.isNotBlank()
            ).count { it }
        } else {
            listOf(uiState.selectedSupplier != null, uiState.inboundRemark.isNotBlank()).count { it }
        },
        details = {
            Column {
                val isOtherIn = uiState.inboundBusinessType == "其他入库"
                if (isOtherIn) {
                    Text(
                        "入库用途（默认生产退料）",
                        style = MaterialTheme.typography.labelMedium,
                        color = OnSurfaceVariant,
                        modifier = Modifier.padding(top = 4.dp, bottom = 4.dp)
                    )
                    Row(
                        modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(6.dp)
                    ) {
                        DEFAULT_OTHER_IN_PURPOSES.forEach { tag ->
                            val picked = uiState.inboundPurpose == tag
                            FilterChip(
                                selected = picked,
                                onClick = { viewModel.onInboundPurposeChange(tag) },
                                label = { Text(tag, fontSize = 12.sp) },
                                colors = wmsFilterChipColors(CardBlue),
                                border = wmsFilterChipBorder(picked, CardBlue)
                            )
                        }
                    }
                    OutlinedTextField(
                        value = uiState.inboundPurpose,
                        onValueChange = viewModel::onInboundPurposeChange,
                        label = { Text("自定义入库用途") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp),
                        colors = wmsOutlinedTextFieldColors(CardBlue)
                    )
                    PartySelectorCard(
                        label = "退料/交料部门（选填）",
                        placeholder = "请选择退料部门",
                        valueText = uiState.selectedDepartment?.let { "${it.code.orEmpty()} ${it.name.orEmpty()}".trim() },
                        icon = Icons.Outlined.AccountBox,
                        accentColor = CardBlue,
                        onClick = { showDepartmentDialog = true }
                    )
                    PartySelectorCard(
                        label = "退料/交料人（选填）",
                        placeholder = "请选择退料人",
                        valueText = uiState.selectedEmployee?.let {
                            "${it.code.orEmpty()} ${it.name.orEmpty()}".trim()
                        },
                        icon = Icons.Outlined.Person,
                        accentColor = CardBlue,
                        onClick = { showEmployeeDialog = true }
                    )
                    InboundRemarkCard(
                        remark = uiState.inboundRemark,
                        onRemarkChange = { viewModel.onInboundRemarkChange(it) },
                        accentColor = CardBlue,
                        hint = "如生产退料原因、工单号或说明（部门/人将自动写入备注）"
                    )
                    ContractInputCard(
                        contractNo = uiState.contractNo,
                        suggestions = uiState.contractSuggestions,
                        loading = uiState.contractSuggestionsLoading,
                        onContractNoChange = { viewModel.onContractNoChange(it) },
                        onSelect = { viewModel.selectContract(it) },
                        accentColor = CardBlue
                    )
                } else {
                    // BUG-2026-09-18-008：供应商/备注（均选填）。
                    // 此前入库请求体只有明细行，InOrder.supplier_id 恒为 NULL，
                    // 每日报表「采购入库」的供应商列永远空白、采购对账断链。
                    PartySelectorCard(
                        label = "供应商（选填）",
                        placeholder = "请选择供应商",
                        valueText = uiState.selectedSupplier?.let {
                            "${it.code.orEmpty()} ${it.name.orEmpty()}".trim()
                        },
                        icon = Icons.Outlined.Storefront,
                        accentColor = CardBlue,
                        onClick = { showSupplierDialog = true }
                    )
                    InboundRemarkCard(
                        remark = uiState.inboundRemark,
                        onRemarkChange = { viewModel.onInboundRemarkChange(it) },
                        accentColor = CardBlue
                    )
                }
            }
        }
    )

    uiState.submittedPrint?.let { printInfo ->
        if (acknowledgedPrintTargetId != printInfo.targetId) {
            PrintConfirmationDialog(
                info = printInfo,
                loading = uiState.printLoading,
                onPrint = {
                    acknowledgedPrintTargetId = printInfo.targetId
                    viewModel.printSubmittedOrder()
                },
                onLater = { acknowledgedPrintTargetId = printInfo.targetId }
            )
        }
    }

    if (showWarehouseDialog) {
        WarehousePickerDialog(
            warehouses = uiState.warehouses,
            selected = uiState.selectedWarehouse,
            loading = uiState.warehousesLoading,
            onDismiss = { showWarehouseDialog = false },
            onSelect = { warehouse ->
                viewModel.selectWarehouse(warehouse)
                showWarehouseDialog = false
            },
            onRetry = { viewModel.loadWarehouses() },
            accentColor = CardBlue
        )
    }

    // BUG-2026-09-18-008：供应商选择对话框（选填，与出库页领料部门同款）
    if (showSupplierDialog) {
        PartyPickerDialog(
            title = "选择供应商",
            items = uiState.suppliers.map {
                PartyPickerItem(
                    id = it.id,
                    title = "${it.code.orEmpty()} ${it.name.orEmpty()}".trim(),
                    subtitle = ""
                )
            },
            selectedId = uiState.selectedSupplier?.id,
            loading = uiState.suppliersLoading,
            icon = Icons.Outlined.Storefront,
            accentColor = CardBlue,
            onDismiss = { showSupplierDialog = false },
            onSelect = { item ->
                viewModel.selectSupplier(item?.let { sel ->
                    uiState.suppliers.firstOrNull { it.id == sel.id }
                })
                showSupplierDialog = false
            },
            onRetry = { viewModel.loadSuppliers() }
        )
    }

    // 2026-12-06：其他入库（生产退料）退料部门选择对话框
    if (showDepartmentDialog) {
        PartyPickerDialog(
            title = "选择退料部门",
            items = uiState.departments.map {
                PartyPickerItem(id = it.id, title = "${it.code.orEmpty()} ${it.name.orEmpty()}".trim())
            },
            selectedId = uiState.selectedDepartment?.id,
            loading = uiState.departmentsLoading,
            icon = Icons.Outlined.AccountBox,
            accentColor = CardBlue,
            onDismiss = { showDepartmentDialog = false },
            onSelect = { item ->
                viewModel.selectDepartment(item?.let { sel ->
                    uiState.departments.firstOrNull { it.id == sel.id }
                })
                showDepartmentDialog = false
            },
            onRetry = { viewModel.loadDepartments() }
        )
    }

    // 2026-12-06：其他入库（生产退料）退料人选择对话框
    if (showEmployeeDialog) {
        PartyPickerDialog(
            title = "选择退料人",
            items = uiState.employees.map {
                PartyPickerItem(
                    id = it.id,
                    title = "${it.code.orEmpty()} ${it.name.orEmpty()}".trim(),
                    subtitle = listOfNotNull(it.position, it.departmentName).filter { s -> s.isNotBlank() }.joinToString(" · ")
                )
            },
            selectedId = uiState.selectedEmployee?.id,
            loading = uiState.employeesLoading,
            icon = Icons.Outlined.Person,
            accentColor = CardBlue,
            onDismiss = { showEmployeeDialog = false },
            onSelect = { item ->
                viewModel.selectEmployee(item?.let { sel ->
                    uiState.employees.firstOrNull { it.id == sel.id }
                })
                showEmployeeDialog = false
            },
            onRetry = { viewModel.loadEmployees() }
        )
    }

    if (showSubmitDialog) {
        // AI-APP-FIX-406：自绘弹窗骨架 → WmsSubmitConfirmDialog（正文信息行保留本页口径）
        WmsSubmitConfirmDialog(
            title = "确认入库",
            confirmLabel = "确认入库",
            onConfirm = {
                showSubmitDialog = false
                viewModel.submitInbound()
            },
            onDismiss = { showSubmitDialog = false },
            accent = CardBlue,
            // BUG-2026-09-12-010：提交中禁用，配合 ViewModel 层守卫双保险。
            // BUG-2026-09-18-010：在"非提交中"之上追加"已选仓库"前置校验，
            // 不能用 isLoading 覆盖前置条件（对照盘点弹窗的同一写法）。
            confirmEnabled = uiState.selectedWarehouse != null && !uiState.isLoading,
            text = {
                // BUG-2026-09-18-010：本弹窗原先是四个页里**信息最少**的一个
                // （出库页显示领料部门/领料人，盘点页显示仓库+盘点单并在未选时警告）。
                // 入库单的仓库是决定库存记到哪个仓的唯一依据，多仓场景下选错仓
                // 提交是一次**真实账目错误**（库存进错仓），而提交后单据已 completed
                // 无补录入口。此处补齐仓库与单头信息，并给出未选仓库的前置提示。
                val wh = uiState.selectedWarehouse
                val isOtherIn = uiState.inboundBusinessType == "其他入库"
                // AI-APP-FIX-508：逐行渲染——长备注限 2 行省略，其余行限 1 行，
                // 避免一条长备注把确认弹窗撑到看不清「确认提交」按钮。
                val lines = buildList<Pair<String, Int>> {
                    add("单据类型：${uiState.inboundBusinessType}" to 1)
                    add("过账成功后增加库存" to Int.MAX_VALUE)
                    if (wh == null) {
                        add("尚未选择收货仓库，请先选择仓库" to 2)
                    } else {
                        add("收货仓库：${wh.code} ${wh.name.orEmpty()}" to 1)
                    }
                    if (isOtherIn) {
                        val purpose = uiState.inboundPurpose.ifBlank { "生产退料" }
                        add("入库用途：$purpose" to 1)
                        uiState.selectedDepartment?.let {
                            add("退料部门：${it.name.orEmpty()}" to 1)
                        }
                        uiState.selectedEmployee?.let {
                            add("退料人：${it.name.orEmpty()}" to 1)
                        }
                    } else {
                        uiState.selectedSupplier?.let {
                            add("供应商：${it.name.orEmpty()}" to 1)
                        }
                    }
                    if (uiState.contractNo.isNotBlank()) {
                        add("合同编号：${uiState.contractNo}" to 1)
                    }
                    if (uiState.inboundRemark.isNotBlank()) {
                        add("备注：${uiState.inboundRemark}" to 2)
                    }
                    add("${uiState.scanLines.size} 行物料 · 数量 ${unitSummary(uiState.scanLines)}" to Int.MAX_VALUE)
                }
                Column(modifier = Modifier.verticalScroll(rememberScrollState())) {
                    lines.forEach { (line, maxLines) ->
                        Text(line, maxLines = maxLines, overflow = TextOverflow.Ellipsis)
                    }
                    ScanConfirmationLines(uiState.scanLines)
                }
            }
        )
    }

    uiState.decimalReview?.let { prompt ->
        DecimalReviewDialog(
            prompt = prompt,
            onDismiss = { viewModel.dismissDecimalReview() },
            onConfirm = { viewModel.confirmDecimalReview() }
        )
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun OutboundScreen(
    viewModel: ScanViewModel,
    onBack: () -> Unit,
    /**
     * AI-VOICE-OUT-F01：语音建单草稿预填。
     *
     * 由 NavGraph 在语音建单成功后设置（元素为 物料编码 to 数量），
     * 本页在 [LaunchedEffect] 中消费一次即回调 [onVoicePrefillConsumed] 清空，
     * 避免用户从底部 Tab 再次进出时被重复添加。
     */
    voicePrefillLines: List<Pair<String, Double>> = emptyList(),
    onVoicePrefillConsumed: () -> Unit = {},
    /** 语音草稿单号：非空时页顶展示"语音草稿已生成"提示条 */
    voiceDraftOrderNo: String? = null,
    onDismissVoiceDraft: () -> Unit = {},
    /** 出库页换仓时回写语音建单流程的仓库（单向同步，见 ScanViewModel.setOnWarehouseChanged） */
    onVoiceWarehouseChanged: ((WarehouseDto) -> Unit)? = null,
    homeWarehouseId: String? = null
) {
    val uiState by viewModel.uiState.collectAsStateWithLifecycle()
    var showSubmitDialog by remember { mutableStateOf(false) }
    var showScannerDialog by rememberSaveable { mutableStateOf(false) }
    var showWarehouseDialog by remember { mutableStateOf(false) }
    // 2026-09-12 领料部门/领料人下拉对话框
    var showDepartmentDialog by remember { mutableStateOf(false) }
    var showEmployeeDialog by remember { mutableStateOf(false) }
    var showDirectFallbackDialog by remember { mutableStateOf(false) }
    var manualCode by rememberSaveable { mutableStateOf("") }
    var manualQty by rememberSaveable { mutableStateOf("1") }
    var acknowledgedPrintTargetId by remember { mutableStateOf<Int?>(null) }
    val snackbarHostState = remember { SnackbarHostState() }
    val scope = rememberCoroutineScope()

    // 语音建单跳转过来的物料行：只消费一次，随后立刻通知外部清空
    LaunchedEffect(voicePrefillLines) {
        if (voicePrefillLines.isNotEmpty()) {
            viewModel.restoreEditDraft("outbound")
            viewModel.useHomeWarehouse(homeWarehouseId)
            // AI-APP-FIX-504：预填被丢弃（有待提交单据/加载中）时必须告知用户——
            // 此前静默 return，语音建的物料行"无声消失"，用户以为已加入清单。
            // 同时消费掉预填，避免残留在导航状态里、下次进页又意外生效。
            if (viewModel.uiState.value.pendingSubmissionId != null || viewModel.uiState.value.isLoading) {
                snackbarHostState.showSnackbar(
                    "语音预填的 ${voicePrefillLines.size} 行物料未生效：当前有单据待提交或正在加载，请稍后重试",
                    duration = SnackbarDuration.Long
                )
                onVoicePrefillConsumed()
                return@LaunchedEffect
            }
            voicePrefillLines.forEach { (code, qty) ->
                viewModel.checkAndAddScanLine(ScanLine(material_code = code, quantity = qty))
            }
            onVoicePrefillConsumed()
        }
    }

    // 出库页换仓回写语音建单的仓库（单向），保证"界面显示 A 仓，草稿就不会落 B 仓"
    DisposableEffect(viewModel) {
        viewModel.setOnWarehouseChanged { warehouse ->
            onVoiceWarehouseChanged?.invoke(warehouse)
        }
        onDispose { viewModel.setOnWarehouseChanged(null) }
    }

    LaunchedEffect(homeWarehouseId) {
        viewModel.restoreEditDraft("outbound")
        viewModel.useHomeWarehouse(homeWarehouseId)
        if (uiState.warehouses.isEmpty() && !uiState.warehousesLoading) {
            viewModel.loadWarehouses()
        }
        // 2026-09-12：进入出库页加载领料部门与员工下拉数据
        if (uiState.departments.isEmpty() && !uiState.departmentsLoading) {
            viewModel.loadDepartments()
        }
        if (uiState.employees.isEmpty() && !uiState.employeesLoading) {
            viewModel.loadEmployees()
        }
        viewModel.loadOutboundQrConfig()
    }

    LaunchedEffect(uiState.error) {
        uiState.error?.let {
            snackbarHostState.showSnackbar(it, duration = SnackbarDuration.Short)
            viewModel.clearError()
        }
    }
    LaunchedEffect(uiState.success) {
        uiState.success?.let {
            snackbarHostState.showSnackbar(it, duration = SnackbarDuration.Short)
            viewModel.clearSuccess()
        }
    }
    LaunchedEffect(uiState.offlineQueuedNotice) {
        uiState.offlineQueuedNotice?.let {
            snackbarHostState.showSnackbar(it, duration = SnackbarDuration.Long)
            viewModel.clearOfflineQueuedNotice()
        }
    }

    ScanScreenBase(
        // BUG-2026-09-18-007：同入库页，标题与底部 Tab「出库」统一。
        // 该页入口更多：扫码、手动添加、语音建单、首页/概览下钻，
        // 写死"扫码"会与"手工添加"的实际路径矛盾。
        title = "出库",
        gradient = CardGreen,
        onBack = onBack,
        scanLines = uiState.scanLines,
        totalQuantity = uiState.totalQuantity,
        viewModel = viewModel,
        snackbarHostState = snackbarHostState,
        isLoading = uiState.isLoading,
        showScannerDialog = showScannerDialog,
        onShowScanner = { showScannerDialog = true },
        onDismissScanner = {
            showScannerDialog = false
            viewModel.clearMaterialSuggestions()
        },
        manualCode = manualCode,
        manualQty = manualQty,
        onManualCodeChange = {
            manualCode = it
            viewModel.searchMaterialSuggestions(it)
        },
        onManualQtyChange = { manualQty = it },
        materialSuggestions = uiState.materialSuggestions,
        materialSuggestionsLoading = uiState.materialSuggestionsLoading,
        truncatedMaterialTotal = uiState.truncatedMaterialTotal,
        onMaterialSuggestionSelected = { material ->
            manualCode = material.code.orEmpty()
            viewModel.clearMaterialSuggestions()
        },
        // AI-MOB-OFFLINE-01：断网提交已暂存条数 / 失败条数 / 人工重试
        offlinePendingCount = uiState.offlinePendingCount,
        offlineFailedCount = uiState.offlineFailedCount,
        offlineNeedsReview = uiState.offlineNeedsReview,
        offlineReadError = uiState.offlineReadError,
        offlineSyncMessage = uiState.offlineSyncMessage,
        offlineRetryAvailable = uiState.offlineRetryAvailable,
        onRetryOffline = { viewModel.retryOfflineSync() },
        onManualAdd = {
            // AI-APP-FIX-105 / BUG-2026-09-26-001：同入库页，非法数量拦截提示，禁止静默兜底。
            val qty = manualQty.toPositiveQtyOrNull()
            if (manualCode.isNotBlank() && qty != null) {
                val accepted = viewModel.checkAndAddScanLine(
                    ScanLine(
                        material_code = manualCode.trim(),
                        quantity = qty,
                        location_code = uiState.selectedLocation.ifBlank { null }
                    )
                )
                if (accepted) {
                    manualCode = ""
                    manualQty = "1"
                    showScannerDialog = false
                } else scope.launch {
                    snackbarHostState.showSnackbar("未能加入清单，已保留本次输入")
                }
            } else if (manualCode.isNotBlank()) {
                scope.launch {
                    snackbarHostState.showSnackbar("请输入大于 0 的有效数量", duration = SnackbarDuration.Short)
                }
            }
        },
        onScanBarcode = { barcode ->
            if (viewModel.addCameraScanLine(barcode, uiState.selectedLocation.ifBlank { null }))
                ScanBarcodeResult.Added else ScanBarcodeResult.Rejected
        },
        onSubmitClick = { scope.launch { if (viewModel.reviewScanMaterials()) showSubmitDialog = true } },
        submitLabel = "确认出库",
        submitColor = CardGreen,
        // BUG-2026-09-18-009：出库产生单据，需要库位选择 + 拍照取证（原先靠文案隐式开启）
        showLocationSelector = true,
        showEvidenceCapture = true,
        submittedPrint = uiState.submittedPrint,
        printLoading = uiState.printLoading,
        onPrintOrder = { viewModel.printSubmittedOrder() },
        onDismissPrint = { viewModel.clearSubmittedPrint() },
        header = {
            Column {
                if (uiState.editDraftUnreadable) {
                    UnreadableDraftRecovery("出库", uiState.pendingSubmissionId == null) { viewModel.clearScanLines() }
                }
                // AI-APP-FIX-406：WarehouseSelectorCard 并入 PartySelectorCard（同款视觉，消除重复实现）
                PartySelectorCard(
                    label = "出库仓库",
                    placeholder = "请选择仓库",
                    valueText = uiState.selectedWarehouse?.let { "${it.code} ${it.name.orEmpty()}" },
                    icon = Icons.Outlined.Warehouse,
                    accentColor = CardGreen,
                    onClick = { showWarehouseDialog = true }
                )
                Spacer(Modifier.height(8.dp))
                run {
                    val selected = listOfNotNull(uiState.selectedDepartment?.name, uiState.selectedEmployee?.name)
                    val previous = listOfNotNull(uiState.previousDepartment?.name, uiState.previousEmployee?.name)
                    val party = if (uiState.outboundBusinessType == "领料单") "领料" else "领用"
                    if (selected.isNotEmpty()) Text("$party · " + selected.joinToString(" / "))
                    else if (uiState.outboundBusinessType == "领料单" && previous.isNotEmpty()) TextButton(onClick = viewModel::reusePreviousParty) {
                        Text("沿用上单 · " + previous.joinToString(" / "))
                    }
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    listOf("领料单" to "生产领料", "其他出库" to "其他出库").forEach { (typeKey, typeLabel) ->
                        val selected = uiState.outboundBusinessType == typeKey
                        FilterChip(
                            selected = selected,
                            onClick = { viewModel.selectOutboundBusinessType(typeKey) },
                            label = { Text(typeLabel, fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal) },
                            colors = wmsFilterChipColors(CardGreen),
                            border = wmsFilterChipBorder(selected, CardGreen),
                            modifier = Modifier.weight(1f)
                        )
                    }
                }
            }
        },
        detailsCount = listOf(
            uiState.selectedDepartment != null,
            uiState.selectedEmployee != null,
            uiState.contractNo.isNotBlank(),
            uiState.outboundRemark.isNotBlank(),
            uiState.outboundBusinessType == "其他出库" && uiState.outboundPurpose.isNotBlank(),
            uiState.outboundBusinessType == "其他出库" && uiState.outboundReceiver.isNotBlank()
        ).count { it },
        details = {
            Column {
                val isOtherOut = uiState.outboundBusinessType == "其他出库"
                if (isOtherOut) {
                    val purposes = uiState.outboundQrConfig.purposesForOtherOut()
                    Text(
                        "出库用途",
                        style = MaterialTheme.typography.labelMedium,
                        color = OnSurfaceVariant,
                        modifier = Modifier.padding(top = 4.dp, bottom = 4.dp)
                    )
                    Row(
                        modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(6.dp)
                    ) {
                        purposes.forEach { tag ->
                            val picked = uiState.outboundPurpose == tag
                            FilterChip(
                                selected = picked,
                                onClick = { viewModel.onOutboundPurposeChange(tag) },
                                label = { Text(tag, fontSize = 12.sp) },
                                colors = wmsFilterChipColors(CardGreen),
                                border = wmsFilterChipBorder(picked, CardGreen)
                            )
                        }
                    }
                    OutlinedTextField(
                        value = uiState.outboundPurpose,
                        onValueChange = viewModel::onOutboundPurposeChange,
                        label = { Text("自定义出库用途") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp),
                        colors = wmsOutlinedTextFieldColors(CardGreen)
                    )
                    OutlinedTextField(
                        value = uiState.outboundReceiver,
                        onValueChange = viewModel::onOutboundReceiverChange,
                        label = { Text("领用单位/客户（选填）") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp),
                        colors = wmsOutlinedTextFieldColors(CardGreen)
                    )
                }
                // 2026-09-12：领料部门/领料人下拉（选填，部门→员工联动过滤）
                PartySelectorCard(
                    label = if (isOtherOut) "领用部门（选填）" else "领料部门（选填）",
                    placeholder = if (isOtherOut) "请选择领用部门" else "请选择领料部门",
                    valueText = uiState.selectedDepartment?.let { "${it.code.orEmpty()} ${it.name.orEmpty()}".trim() },
                    icon = Icons.Outlined.AccountBox,
                    accentColor = CardGreen,
                    onClick = { showDepartmentDialog = true }
                )
                PartySelectorCard(
                    label = if (isOtherOut) "领用人（选填）" else "领料人（选填）",
                    placeholder = if (isOtherOut) "请选择领用人" else "请选择领料人",
                    valueText = uiState.selectedEmployee?.let {
                        "${it.code.orEmpty()} ${it.name.orEmpty()}".trim()
                    },
                    icon = Icons.Outlined.Person,
                    accentColor = CardGreen,
                    onClick = { showEmployeeDialog = true }
                )
                InboundRemarkCard(
                    remark = uiState.outboundRemark,
                    onRemarkChange = viewModel::onOutboundRemarkChange,
                    accentColor = CardGreen,
                    hint = "如领用用途或交接说明"
                )
                ContractInputCard(
                    contractNo = uiState.contractNo,
                    suggestions = uiState.contractSuggestions,
                    loading = uiState.contractSuggestionsLoading,
                    onContractNoChange = { viewModel.onContractNoChange(it) },
                    onSelect = { viewModel.selectContract(it) },
                    accentColor = CardGreen
                )
            }
        },
        banner = {
            voiceDraftOrderNo?.let { orderNo ->
                VoiceDraftCreatedBanner(
                    orderNo = orderNo,
                    onDismiss = onDismissVoiceDraft
                )
            }
        }
    )

    uiState.submittedPrint?.let { printInfo ->
        if (acknowledgedPrintTargetId != printInfo.targetId) {
            PrintConfirmationDialog(
                info = printInfo,
                loading = uiState.printLoading,
                onPrint = {
                    acknowledgedPrintTargetId = printInfo.targetId
                    viewModel.printSubmittedOrder()
                },
                onLater = { acknowledgedPrintTargetId = printInfo.targetId }
            )
        }
    }

    if (showWarehouseDialog) {
        WarehousePickerDialog(
            warehouses = uiState.warehouses,
            selected = uiState.selectedWarehouse,
            loading = uiState.warehousesLoading,
            onDismiss = { showWarehouseDialog = false },
            onSelect = { warehouse ->
                viewModel.selectWarehouse(warehouse)
                showWarehouseDialog = false
            },
            onRetry = { viewModel.loadWarehouses() },
            accentColor = CardGreen
        )
    }

    // 2026-09-12：领料部门选择对话框
    if (showDepartmentDialog) {
        PartyPickerDialog(
            title = "选择领料部门",
            items = uiState.departments.map {
                PartyPickerItem(id = it.id, title = "${it.code.orEmpty()} ${it.name.orEmpty()}".trim())
            },
            selectedId = uiState.selectedDepartment?.id,
            loading = uiState.departmentsLoading,
            icon = Icons.Outlined.AccountBox,
            accentColor = CardGreen,
            onDismiss = { showDepartmentDialog = false },
            onSelect = { item ->
                viewModel.selectDepartment(item?.let { sel ->
                    uiState.departments.firstOrNull { it.id == sel.id }
                })
                showDepartmentDialog = false
            },
            onRetry = { viewModel.loadDepartments() }
        )
    }

    // 2026-09-12：领料人选择对话框
    if (showEmployeeDialog) {
        PartyPickerDialog(
            title = "选择领料人",
            items = uiState.employees.map {
                PartyPickerItem(
                    id = it.id,
                    title = "${it.code.orEmpty()} ${it.name.orEmpty()}".trim(),
                    subtitle = listOfNotNull(it.position, it.departmentName).filter { s -> s.isNotBlank() }.joinToString(" · ")
                )
            },
            selectedId = uiState.selectedEmployee?.id,
            loading = uiState.employeesLoading,
            icon = Icons.Outlined.Person,
            accentColor = CardGreen,
            onDismiss = { showEmployeeDialog = false },
            onSelect = { item ->
                viewModel.selectEmployee(item?.let { sel ->
                    uiState.employees.firstOrNull { it.id == sel.id }
                })
                showEmployeeDialog = false
            },
            onRetry = { viewModel.loadEmployees() }
        )
    }

    if (showSubmitDialog) {
        val qrEnabled = uiState.outboundQrConfig.qrConfirmEnabled()
        val allowDirect = uiState.outboundQrConfig.allowDirectFor(uiState.outboundBusinessType)
        val isOtherOut = uiState.outboundBusinessType == "其他出库"
        val docTypeLabel = if (isOtherOut) "其他出库" else "生产领料"
        // AI-APP-FIX-406：自绘弹窗骨架 → WmsSubmitConfirmDialog
        WmsSubmitConfirmDialog(
            title = "确认出库",
            confirmLabel = if (qrEnabled) "生成领料确认码" else "确认出库",
            onConfirm = {
                showSubmitDialog = false
                if (qrEnabled) {
                    viewModel.createOutboundQrDraft()
                } else {
                    viewModel.submitOutbound()
                }
            },
            onDismiss = { showSubmitDialog = false },
            accent = CardGreen,
            confirmEnabled = uiState.selectedWarehouse != null && !uiState.isLoading,
            text = {
                Column(modifier = Modifier.verticalScroll(rememberScrollState())) {
                    Text(
                        if (qrEnabled) "单据类型：$docTypeLabel（将生成微信扫码确认码）" else "单据类型：$docTypeLabel",
                        style = MaterialTheme.typography.bodySmall,
                        fontWeight = FontWeight.SemiBold,
                        color = CardGreen
                    )
                    if (isOtherOut && uiState.outboundPurpose.isNotBlank()) {
                        Text(
                            "出库用途：${uiState.outboundPurpose}",
                            style = MaterialTheme.typography.bodySmall,
                            color = OnSurfaceVariant
                        )
                    }
                    val wh = uiState.selectedWarehouse
                    if (wh == null) {
                        Text(
                            "尚未选择出库仓库，请先选择仓库",
                            style = MaterialTheme.typography.bodySmall,
                            color = Error,
                            fontWeight = FontWeight.SemiBold
                        )
                    } else {
                        Text(
                            "出库仓库：${wh.code} ${wh.name.orEmpty()}",
                            style = MaterialTheme.typography.bodySmall,
                            color = OnSurfaceVariant
                        )
                    }
                    Text("${uiState.scanLines.size} 行物料 · 数量 ${unitSummary(uiState.scanLines)}")
                    Text(if (qrEnabled) "生成后等待领料人扫码确认，暂不扣库存" else "过账成功后扣减库存")
                    if (uiState.outboundRemark.isNotBlank()) Text("备注：${uiState.outboundRemark}")
                    ScanConfirmationLines(uiState.scanLines)
                    if (isOtherOut && uiState.outboundReceiver.isNotBlank()) {
                        Text("领用单位：${uiState.outboundReceiver}", style = MaterialTheme.typography.bodySmall, color = OnSurfaceVariant)
                    }
                    uiState.selectedDepartment?.let {
                        val deptPrefix = if (isOtherOut) "领用部门：" else "领料部门："
                        Text("$deptPrefix${it.name.orEmpty()}", style = MaterialTheme.typography.bodySmall, color = OnSurfaceVariant)
                    }
                    uiState.selectedEmployee?.let {
                        val empPrefix = if (isOtherOut) "领用人：" else "领料人："
                        Text("$empPrefix${it.name.orEmpty()}", style = MaterialTheme.typography.bodySmall, color = OnSurfaceVariant)
                    }
                    if (qrEnabled && allowDirect) {
                        Spacer(Modifier.height(10.dp))
                        OutlinedButton(
                            onClick = {
                                showSubmitDialog = false
                                showDirectFallbackDialog = true
                            },
                            enabled = uiState.selectedWarehouse != null && !uiState.isLoading,
                            modifier = Modifier.fillMaxWidth(),
                            shape = RoundedCornerShape(10.dp),
                            border = BorderStroke(1.dp, Warning)
                        ) {
                            Text("无法扫码？直接出库（需选原因）", color = Warning, fontSize = 13.sp)
                        }
                    }
                }
            }
        )
    }

    if (showDirectFallbackDialog) {
        OutboundDirectFallbackDialog(
            businessType = uiState.outboundBusinessType,
            reasons = uiState.outboundQrConfig.directReasonsFor(uiState.outboundBusinessType),
            onDismiss = { showDirectFallbackDialog = false },
            onConfirm = { reason, detail ->
                showDirectFallbackDialog = false
                viewModel.submitOutboundDirect(fallbackReason = reason, fallbackDetail = detail)
            }
        )
    }

    uiState.outboundQrSession?.let { session ->
        OutboundQrConfirmDialog(
            quantitySummary = unitSummary(uiState.scanLines),
            session = session,
            onRefresh = { viewModel.refreshOutboundQr() },
            onCancel = { viewModel.cancelOutboundQr() },
            onDismissExpired = { viewModel.cancelOutboundQr() }
        )
    }

    uiState.decimalReview?.let { prompt ->
        DecimalReviewDialog(
            prompt = prompt,
            onDismiss = { viewModel.dismissDecimalReview() },
            onConfirm = { viewModel.confirmDecimalReview() }
        )
    }
}

@Composable
private fun OutboundDirectFallbackDialog(
    businessType: String,
    reasons: List<String>,
    onDismiss: () -> Unit,
    onConfirm: (reason: String, detail: String?) -> Unit
) {
    var selectedReason by remember(businessType) { mutableStateOf(reasons.firstOrNull().orEmpty()) }
    var detailText by remember(businessType) { mutableStateOf("") }
    val needsDetail = selectedReason == "其他原因"
    val canSubmit = selectedReason.isNotBlank() && (!needsDetail || detailText.trim().isNotEmpty())

    AlertDialog(
        onDismissRequest = onDismiss,
        shape = RoundedCornerShape(20.dp),
        title = {
            Text(
                if (businessType == "其他出库") "其他出库直接出库" else "应急直接出库（未扫码）",
                fontWeight = FontWeight.SemiBold
            )
        },
        text = {
            Column(modifier = Modifier.verticalScroll(rememberScrollState())) {
                Text(
                    "请选择直接出库原因（系统将记录审计留痕，建议配合拍照取证）：",
                    style = MaterialTheme.typography.bodySmall,
                    color = OnSurfaceVariant
                )
                Spacer(Modifier.height(8.dp))
                reasons.forEach { reason ->
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clickable { selectedReason = reason }
                            .padding(vertical = 4.dp),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        RadioButton(
                            selected = selectedReason == reason,
                            onClick = { selectedReason = reason }
                        )
                        Spacer(Modifier.width(6.dp))
                        Text(reason, style = MaterialTheme.typography.bodyMedium)
                    }
                }
                OutlinedTextField(
                    value = detailText,
                    onValueChange = { detailText = it },
                    label = { Text(if (needsDetail) "补充说明（必填）" else "补充说明（选填）") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth().padding(top = 6.dp),
                    colors = wmsOutlinedTextFieldColors(CardGreen)
                )
            }
        },
        confirmButton = {
            Button(
                onClick = { onConfirm(selectedReason, detailText.trim().ifBlank { null }) },
                enabled = canSubmit,
                colors = ButtonDefaults.buttonColors(containerColor = CardGreen),
                shape = RoundedCornerShape(12.dp)
            ) {
                Text("确认直接出库")
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text("返回") }
        }
    )
}

@Composable
private fun OutboundQrConfirmDialog(
    quantitySummary: String,
    session: OutboundQrSessionState,
    onRefresh: () -> Unit,
    onCancel: () -> Unit,
    onDismissExpired: () -> Unit
) {
    val qrBitmap = remember(session.qrPngBase64) {
        runCatching {
            val bytes = Base64.decode(session.qrPngBase64, Base64.DEFAULT)
            BitmapFactory.decodeByteArray(bytes, 0, bytes.size)?.asImageBitmap()
        }.getOrNull()
    }
    val mins = session.remainingSeconds / 60
    val secs = session.remainingSeconds % 60
    val clockText = String.format(java.util.Locale.US, "%02d:%02d", mins, secs)
    val isExpired = session.status == "expired" || session.remainingSeconds <= 0

    AlertDialog(
        onDismissRequest = {},
        shape = RoundedCornerShape(20.dp),
        title = {
            Text(
                if (session.businessType == "其他出库") "请领用人微信扫码确认" else "请领料人微信扫码确认",
                fontWeight = FontWeight.SemiBold
            )
        },
        text = {
            Column(
                modifier = Modifier.fillMaxWidth().verticalScroll(rememberScrollState()),
                horizontalAlignment = Alignment.CenterHorizontally
            ) {
                Text(
                    "${session.businessType} · ${session.orderNo}",
                    style = MaterialTheme.typography.bodyMedium,
                    fontWeight = FontWeight.SemiBold,
                    color = CardGreen
                )
                if (session.warehouseLabel.isNotBlank()) {
                    Text(
                        "仓库：${session.warehouseLabel}",
                        style = MaterialTheme.typography.bodySmall,
                        color = OnSurfaceVariant
                    )
                }
                if (session.purpose.isNotBlank() && session.businessType == "其他出库") {
                    Text(
                        "用途：${session.purpose}",
                        style = MaterialTheme.typography.bodySmall,
                        color = OnSurfaceVariant
                    )
                }
                if (session.presetPickerName.isNotBlank()) {
                    Text(
                        "预设领用人：${session.presetPickerName}",
                        style = MaterialTheme.typography.bodySmall,
                        color = OnSurfaceVariant
                    )
                } else {
                    Text(
                        "未选领用人：仅已绑定手机可扫码确认",
                        style = MaterialTheme.typography.bodySmall,
                        color = Warning
                    )
                }
                Text(
                    "${session.lineCount} 行物料 · $quantitySummary",
                    style = MaterialTheme.typography.bodySmall,
                    color = OnSurfaceVariant
                )
                Spacer(Modifier.height(12.dp))
                Surface(
                    shape = RoundedCornerShape(14.dp),
                    color = Color.White,
                    border = BorderStroke(1.dp, Color(0xFFE5E7EB))
                ) {
                    Box(
                        modifier = Modifier.size(224.dp).padding(10.dp),
                        contentAlignment = Alignment.Center
                    ) {
                        if (qrBitmap != null) {
                            Image(
                                bitmap = qrBitmap,
                                contentDescription = "微信确认二维码",
                                modifier = Modifier.fillMaxSize(),
                                contentScale = ContentScale.Fit
                            )
                        } else {
                            Text("二维码渲染失败，请点击刷新", color = Error, style = MaterialTheme.typography.bodySmall)
                        }
                    }
                }
                Spacer(Modifier.height(10.dp))
                Text(
                    if (isExpired) "二维码已过期，请点击下方「刷新二维码」"
                    else "等待微信扫码确认中... 剩余 $clockText",
                    style = MaterialTheme.typography.bodySmall,
                    fontWeight = FontWeight.Medium,
                    color = if (isExpired) Error else Primary
                )
                session.error?.takeIf { it.isNotBlank() }?.let { errMsg ->
                    Spacer(Modifier.height(6.dp))
                    Text(errMsg, style = MaterialTheme.typography.bodySmall, color = Error)
                }
            }
        },
        confirmButton = {
            Button(
                onClick = onRefresh,
                enabled = !session.isRefreshing && !session.isCancelling,
                colors = ButtonDefaults.buttonColors(containerColor = Primary),
                shape = RoundedCornerShape(12.dp)
            ) {
                Text(if (session.isRefreshing) "刷新中..." else "刷新二维码")
            }
        },
        dismissButton = {
            TextButton(
                onClick = if (isExpired) onDismissExpired else onCancel,
                enabled = !session.isCancelling
            ) {
                Text(if (session.isCancelling) "取消中..." else "取消并修改", color = Error)
            }
        }
    )
}

@Composable
private fun PrintConfirmationDialog(
    info: SubmittedPrintInfo,
    loading: Boolean,
    onPrint: () -> Unit,
    onLater: () -> Unit
) {
    AlertDialog(
        onDismissRequest = onLater,
        shape = RoundedCornerShape(20.dp),
        icon = {
            Icon(
                Icons.Outlined.Print,
                null,
                tint = Primary,
                modifier = Modifier.size(30.dp)
            )
        },
        title = { Text("已过账，单据已生成", fontWeight = FontWeight.SemiBold) },
        text = {
            Text(
                info.orderNo?.let { "单号：$it\n现在加入打印队列？" }
                    ?: "现在加入打印队列？"
            )
        },
        confirmButton = {
            Button(
                onClick = onPrint,
                enabled = !loading,
                shape = RoundedCornerShape(12.dp)
            ) {
                if (loading) {
                    CircularProgressIndicator(
                        modifier = Modifier.size(18.dp),
                        color = Color.White,
                        strokeWidth = 2.dp
                    )
                } else {
                    Icon(Icons.Outlined.Print, null, modifier = Modifier.size(18.dp))
                    Spacer(modifier = Modifier.width(6.dp))
                    Text("打印单据")
                }
            }
        },
        dismissButton = {
            TextButton(onClick = onLater) {
                Text("稍后打印")
            }
        }
    )
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun StockQueryScreen(
    viewModel: ScanViewModel,
    onBack: () -> Unit,
    /**
     * AI-APP-FIX-507：外部跳转入站预填（识物结果"查该物料库存"CTA）。
     * 消费一次即回调 [onPrefillConsumed] 清空（与出库页 voicePrefillLines 同口径）。
     */
    prefillCode: String? = null,
    onPrefillConsumed: () -> Unit = {},
    homeWarehouseId: String? = null
) {
    val uiState by viewModel.uiState.collectAsStateWithLifecycle()
    val warehouseCode = uiState.selectedWarehouse?.code
    var showingDetail by rememberSaveable { mutableStateOf(uiState.scannedMaterial != null || !prefillCode.isNullOrBlank()) }
    var searchingArchive by rememberSaveable { mutableStateOf(false) }
    var returnToResults by rememberSaveable { mutableStateOf(false) }
    var detailCode by rememberSaveable { mutableStateOf(uiState.scannedMaterial?.code.orEmpty()) }
    var pendingListKeyword by rememberSaveable { mutableStateOf<String?>(null) }
    var showScannerDialog by rememberSaveable { mutableStateOf(false) }
    var showWarehouseDialog by remember { mutableStateOf(false) }
    var focusManualInput by remember { mutableStateOf(false) }
    val searchFocus = remember { FocusRequester() }
    val focusManager = LocalFocusManager.current
    val keyboard = LocalSoftwareKeyboardController.current
    val listState = rememberLazyListState()
    val snackbarHostState = remember { SnackbarHostState() }
    val queryContext = LocalContext.current

    fun returnToList() {
        showingDetail = false
        searchingArchive = false
        viewModel.clearScannedMaterial()
        viewModel.clearMaterialSuggestions()
    }

    BackHandler(enabled = showingDetail && returnToResults && !showWarehouseDialog && !showScannerDialog) {
        returnToList()
    }

    fun submitListSearch() {
        focusManager.clearFocus()
        if (warehouseCode.isNullOrBlank()) {
            showWarehouseDialog = true
            return
        }
        if (showingDetail) {
            viewModel.onStockListKeywordChange(detailCode)
            returnToList()
        }
        pendingListKeyword = null
        viewModel.loadStockList()
    }

    fun openMaterial(code: String) {
        focusManager.clearFocus()
        detailCode = code
        searchingArchive = false
        returnToResults = true
        showingDetail = true
        viewModel.searchMaterialByCode(code)
    }

    fun queryArchive() {
        focusManager.clearFocus()
        detailCode = uiState.stockListKeyword
        searchingArchive = true
        returnToResults = true
        showingDetail = true
        viewModel.searchStockArchive(detailCode)
    }

    LaunchedEffect(homeWarehouseId) {
        viewModel.useHomeWarehouse(homeWarehouseId)
        if (uiState.warehouses.isEmpty() && !uiState.warehousesLoading) {
            viewModel.loadWarehouses()
        }
    }

    LaunchedEffect(showingDetail, warehouseCode, pendingListKeyword) {
        // 首次选仓和清空输入不请求整仓，空关键词仅由主动查询或筛选触发。
        if (showingDetail || warehouseCode.isNullOrBlank() || pendingListKeyword.isNullOrBlank() ||
            viewModel.uiState.value.selectedWarehouse?.code != warehouseCode) return@LaunchedEffect
        delay(500)
        viewModel.loadStockList()
        pendingListKeyword = null
    }
    LaunchedEffect(warehouseCode, uiState.stockListKeyword, uiState.stockListSort, uiState.stockListFilter) {
        listState.scrollToItem(0)
    }
    LaunchedEffect(focusManualInput, showScannerDialog) {
        if (focusManualInput && !showScannerDialog) {
            searchFocus.requestFocus()
            keyboard?.show()
            focusManualInput = false
        }
    }
    LaunchedEffect(uiState.error, showingDetail) {
        if (showingDetail && !warehouseCode.isNullOrBlank() && uiState.scannedMaterial == null) return@LaunchedEffect
        uiState.error?.let {
            snackbarHostState.showSnackbar(it, duration = SnackbarDuration.Short)
            if (viewModel.uiState.value.error == it) viewModel.clearError()
        }
    }
    LaunchedEffect(prefillCode, warehouseCode) {
        if (!prefillCode.isNullOrBlank()) {
            showingDetail = true
            searchingArchive = false
            detailCode = prefillCode
            if (!warehouseCode.isNullOrBlank() && viewModel.uiState.value.selectedWarehouse?.code == warehouseCode) {
                viewModel.searchMaterialByCode(prefillCode)
                onPrefillConsumed()
            }
        }
    }

    LaunchedEffect(showingDetail, warehouseCode) {
        if (!showingDetail || warehouseCode.isNullOrBlank() || detailCode.isBlank() || !prefillCode.isNullOrBlank()) {
            return@LaunchedEffect
        }
        val current = viewModel.uiState.value
        if (current.selectedWarehouse?.code == warehouseCode &&
            current.scannedMaterial == null && !current.isLoading && current.error == null &&
            current.materialSuggestions.isEmpty()) {
            if (searchingArchive) viewModel.searchStockArchive(detailCode)
            else viewModel.searchMaterialByCode(detailCode)
        }
    }

    Scaffold(
        snackbarHost = { SnackbarHost(snackbarHostState) },
        containerColor = Background,
        topBar = {
            WmsGradientHeader(
                title = "查库存",
                accent = CardOrange,
                onBack = { if (showingDetail && returnToResults) returnToList() else onBack() },
                blueBackground = true
            )
        }
    ) { padding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .imePadding()
                .padding(16.dp)
        ) {
            PartySelectorCard(
                label = "查询仓库",
                placeholder = if (uiState.warehousesLoading) "正在加载仓库" else "请选择仓库",
                valueText = uiState.selectedWarehouse?.let {
                    listOfNotNull(it.code, it.name).filter(String::isNotBlank).joinToString(" ")
                },
                icon = Icons.Outlined.Warehouse,
                accentColor = CardOrange,
                modifier = Modifier.padding(vertical = 4.dp),
                onClick = { showWarehouseDialog = true }
            )
            Spacer(Modifier.height(8.dp))
            val input = if (showingDetail) detailCode else uiState.stockListKeyword
            OutlinedTextField(
                value = input,
                onValueChange = {
                    if (showingDetail) returnToList()
                    viewModel.onStockListKeywordChange(it)
                    pendingListKeyword = it.takeIf(String::isNotBlank)
                },
                placeholder = { Text("名称 / 编码 / 规格", maxLines = 1, overflow = TextOverflow.Ellipsis) },
                modifier = Modifier.fillMaxWidth().focusRequester(searchFocus),
                singleLine = true,
                shape = RoundedCornerShape(12.dp),
                colors = wmsOutlinedTextFieldColors(CardOrange),
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                keyboardActions = KeyboardActions(onSearch = { submitListSearch() }),
                trailingIcon = {
                    Row {
                        if (input.isNotEmpty()) {
                            StockQuerySearchAction(Icons.Outlined.Close, "清空搜索") {
                                if (showingDetail) returnToList()
                                pendingListKeyword = null
                                viewModel.onStockListKeywordChange("")
                            }
                        }
                        StockQuerySearchAction(Icons.Outlined.Search, "查询") { submitListSearch() }
                    }
                }
            )
            Spacer(Modifier.height(4.dp))
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                Button(
                    onClick = {
                        focusManager.clearFocus()
                        if (warehouseCode.isNullOrBlank()) showWarehouseDialog = true else showScannerDialog = true
                    },
                    modifier = Modifier.weight(1f).heightIn(min = WmsDimens.TouchTargetMin),
                    shape = RoundedCornerShape(12.dp),
                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 4.dp)
                ) {
                    Icon(ImageVector.vectorResource(R.drawable.wms_scan), "扫码", modifier = Modifier.size(22.dp))
                    Spacer(Modifier.width(6.dp))
                    Text("扫码查库存")
                }
                if (showingDetail) {
                    TextButton(onClick = { returnToList() }, modifier = Modifier.weight(1f)) {
                        Text("返回库存列表")
                    }
                }
            }
            if (!showingDetail && !warehouseCode.isNullOrBlank()) {
                StockListSection(
                    uiState = uiState,
                    listState = listState,
                    pendingKeyword = pendingListKeyword != null,
                    onSubmit = { submitListSearch() },
                    onLoadMore = { viewModel.clearStockListError(); viewModel.loadMoreStockList() },
                    onSortChange = {
                        if (it != uiState.stockListSort) pendingListKeyword = null
                        viewModel.setStockListSort(it)
                    },
                    onFilterChange = {
                        if (it != uiState.stockListFilter) pendingListKeyword = null
                        viewModel.setStockListFilter(it)
                    },
                    onSelect = ::openMaterial,
                    onSearchArchive = ::queryArchive,
                    modifier = Modifier.weight(1f)
                )
            } else if (showingDetail && !warehouseCode.isNullOrBlank()) {
                Spacer(Modifier.height(8.dp))
                if (!uiState.isLoading && uiState.scannedMaterial == null && uiState.error != null) {
                    Text(uiState.error.orEmpty(), style = MaterialTheme.typography.bodyMedium)
                    TextButton(onClick = {
                        if (searchingArchive) viewModel.searchStockArchive(detailCode)
                        else viewModel.searchMaterialByCode(detailCode)
                    }) { Text("重新查询") }
                }
                if (searchingArchive && !uiState.isLoading && uiState.error == null) {
                    StockQueryArchiveMatches(uiState, ::openMaterial)
                }
                // Loading
                if (uiState.isLoading) {
                    Box(
                        modifier = Modifier.fillMaxWidth().padding(40.dp),
                        contentAlignment = Alignment.Center
                    ) {
                        CircularProgressIndicator(color = CardOrange)
                    }
                }

                // Result
                uiState.scannedMaterial?.takeUnless { searchingArchive }?.let { material ->
                    // AI-APP-FIX-501：结果卡整体限高可滚动——开启库位管理后"库位分布"
                    // 可能几十行，此前卡片无限撑高，库位列表被屏幕底裁掉且无处滚动。
                    // weight(1f, fill=false)：内容短时不强制占满，长时占满剩余空间并
                    // 内部滚动。嵌套安全：模糊候选列表与结果卡互斥（候选仅在
                    // scannedMaterial == null 时展示），不存在同屏双滚动容器。
                    Column(
                        modifier = Modifier
                            .weight(1f, fill = false)
                            .verticalScroll(rememberScrollState())
                    ) {
                    Card(
                        modifier = Modifier.fillMaxWidth(),
                        shape = RoundedCornerShape(20.dp),
                        elevation = CardDefaults.cardElevation(defaultElevation = 4.dp),
                        colors = CardDefaults.cardColors(containerColor = CardBackground)
                    ) {
                        Column(modifier = Modifier.padding(20.dp)) {
                            // AI-MOB-OFFLINE-HINT-01：缓存回退时必须显著提示。
                            // 不给提示的话，用户无法区分「实时库存 5」和「三天前的 5」，
                            // 看到数字就出库 —— 这是业务风险，不是体验问题。
                            if (material.fromCache) {
                                OfflineDataBanner(cachedAtMillis = material.cachedAtMillis)
                                Spacer(modifier = Modifier.height(12.dp))
                            }
                            // BUG-2026-09-18-003：徽标改两级判定（与服务端 _material_alert_status_values 同口径），
                            // 不再只比 minStock —— 低于安全库存(danger)但高于最低库存的物料此前误显示「库存充足」。
                            // 安全库存 = max(reorderPoint, minStock)；未设阈值时只说明有无库存。
                            val scanStock = material.stock
                            val scanMinStock = material.minStock ?: 0.0
                            val scanSafetyStock = maxOf(material.reorderPoint ?: 0.0, scanMinStock)
                            val scanHasThreshold = scanMinStock > 0.0 || scanSafetyStock > 0.0
                            val scanBadge = when {
                                scanStock == null -> Triple("库存未获取", MaterialTheme.colorScheme.onSurfaceVariant, MaterialTheme.colorScheme.surfaceVariant)
                                !scanHasThreshold -> if (scanStock > 0.0)
                                    Triple("有库存", Success, SuccessContainer)
                                else Triple("库存不足", Error, ErrorContainer)
                                scanStock < scanMinStock -> Triple("低于最低库存", Error, ErrorContainer)
                                scanStock == scanMinStock -> Triple("等于最低库存", Error, ErrorContainer)
                                scanStock < scanSafetyStock -> Triple("低于安全库存", Warning, WarningContainer)
                                scanStock == scanSafetyStock -> Triple("等于安全库存", Warning, WarningContainer)
                                else -> Triple("库存充足", Success, SuccessContainer)
                            }
                            // Header
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.SpaceBetween,
                                verticalAlignment = Alignment.CenterVertically
                            ) {
                                Text(
                                    material.code ?: "",
                                    style = MaterialTheme.typography.headlineSmall,
                                    fontWeight = FontWeight.Bold,
                                    color = Primary,
                                    modifier = Modifier.weight(1f),
                                    fontFamily = FontFamily.Monospace,
                                    softWrap = true
                                )
                                Surface(
                                    shape = RoundedCornerShape(20.dp),
                                    color = scanBadge.third
                                ) {
                                    Row(
                                        modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp),
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.spacedBy(4.dp)
                                    ) {
                                        Icon(
                                            imageVector = when (scanBadge.first) {
                                                "有库存", "库存充足" -> Icons.Outlined.CheckCircle
                                                "库存未获取" -> Icons.Outlined.Info
                                                else -> Icons.Outlined.Warning
                                            },
                                            contentDescription = null,
                                            tint = scanBadge.second,
                                            modifier = Modifier.size(18.dp).testTag("stock-status-icon")
                                        )
                                        Text(scanBadge.first, color = scanBadge.second, fontSize = 14.sp,
                                            fontWeight = FontWeight.SemiBold)
                                    }
                                }
                            }

                            Spacer(modifier = Modifier.height(4.dp))

                            Text(
                                material.name ?: "",
                                style = MaterialTheme.typography.titleMedium,
                                color = MaterialTheme.colorScheme.onSurface
                            )

                            if (!material.spec.isNullOrBlank()) {
                                Spacer(modifier = Modifier.height(2.dp))
                                Text(
                                    "规格: ${material.spec}",
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                            }

                            if (!material.brand.isNullOrBlank()) {
                                Text(
                                    material.brand,
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant
                                )
                            }

                            Spacer(modifier = Modifier.height(20.dp))

                            // Divider
                            HorizontalDivider(
                                color = SurfaceVariant,
                                thickness = 1.dp
                            )

                            Spacer(modifier = Modifier.height(16.dp))

                            // Info grid
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.SpaceEvenly
                            ) {
                                Column(modifier = Modifier.weight(1f), horizontalAlignment = Alignment.CenterHorizontally) {
                                    Text("${uiState.selectedWarehouse?.name?.takeIf(String::isNotBlank) ?: warehouseCode}库存", style = MaterialTheme.typography.labelSmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                                    Spacer(modifier = Modifier.height(3.dp))
                                    Text(material.stock?.let(::formatQuantity) ?: "未获取",
                                        style = MaterialTheme.typography.headlineLarge,
                                        fontFamily = FontFamily.Monospace,
                                        fontWeight = FontWeight.Bold,
                                        color = MaterialTheme.colorScheme.onSurface,
                                        softWrap = true)
                                }
                                WmsInfoCell("单位", material.unit ?: "-", modifier = Modifier.weight(1f))
                                WmsInfoCell("最低库存", material.minStock?.let(::formatQuantity) ?: "未获取", modifier = Modifier.weight(1f))
                            }

                            Spacer(modifier = Modifier.height(16.dp))

                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.SpaceEvenly
                            ) {
                                WmsInfoCell("单价", material.price?.let { "¥${"%.2f".format(it)}" } ?: "未获取")
                                // AI-CI-GREEN-005-F04：这里读的是 reorderPoint，对外叫「安全库存」，
                                // 与 PC 物料档案表单、Excel 表头保持一致（命名表见服务端
                                // models/master_data.py 的「库存阈值命名约定」）。
                                WmsInfoCell("安全库存", material.reorderPoint?.let(::formatQuantity) ?: "未获取")
                                WmsInfoCell("分类", material.category ?: "-")
                            }

                            // BUG-2026-09-10-003：库位分布——现场找货第二高频问题「货在哪个
                            // 库位、各多少」。开启库位管理时后端下发各库位数量，逐行展示。
                            if (!material.locations.isNullOrEmpty()) {
                                Spacer(modifier = Modifier.height(16.dp))
                                HorizontalDivider(
                                    color = SurfaceVariant,
                                    thickness = 1.dp
                                )
                                Spacer(modifier = Modifier.height(12.dp))
                                Text(
                                    "库位分布",
                                    style = MaterialTheme.typography.titleSmall,
                                    fontWeight = FontWeight.SemiBold,
                                    color = MaterialTheme.colorScheme.onSurface
                                )
                                Spacer(modifier = Modifier.height(8.dp))
                                material.locations.orEmpty().forEach { loc ->
                                    Row(
                                        modifier = Modifier
                                            .fillMaxWidth()
                                            .padding(vertical = 4.dp),
                                        horizontalArrangement = Arrangement.SpaceBetween,
                                        verticalAlignment = Alignment.CenterVertically
                                    ) {
                                        Text(
                                            loc.location.orEmpty(),
                                            style = MaterialTheme.typography.bodyMedium,
                                            color = MaterialTheme.colorScheme.onSurface
                                        )
                                        Text(
                                            loc.quantity?.let(::formatQuantity) ?: "未获取",
                                            style = MaterialTheme.typography.bodyMedium,
                                            fontWeight = FontWeight.Bold,
                                            color = Primary
                                        )
                                    }
                                }
                            }

                            if (!material.supplier.isNullOrBlank()) {
                                Spacer(modifier = Modifier.height(16.dp))
                                HorizontalDivider(
                                    color = SurfaceVariant,
                                    thickness = 1.dp
                                )
                                Spacer(modifier = Modifier.height(12.dp))
                                Row(
                                    modifier = Modifier.fillMaxWidth(),
                                    verticalAlignment = Alignment.CenterVertically
                                ) {
                                    Icon(
                                        Icons.Outlined.Business,
                                        null,
                                        tint = OnSurfaceVariant,
                                        modifier = Modifier.size(16.dp)
                                    )
                                    Spacer(modifier = Modifier.width(6.dp))
                                    Text(
                                        "供应商: ${material.supplier}",
                                        style = MaterialTheme.typography.bodySmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant
                                    )
                                }
                            }
                        }
                    }
                    }
                }
            }
        }
    }

    if (showScannerDialog) {
        ScannerDialog(
            onDismiss = { showScannerDialog = false },
            onManualInput = {
                showScannerDialog = false
                returnToList()
                focusManualInput = true
            },
            // 查库存是"扫一个看一个"的场景，扫中即退出，保持旧行为不启用连续扫描。
            continuous = false,
            onBarcodeScanned = { barcode ->
                showScannerDialog = false
                returnToResults = true
                showingDetail = true
                searchingArchive = false
                detailCode = barcode
                viewModel.clearMaterialSuggestions()
                // AI-MOB-SCAN-UX-01：查库存同样是"扫到就想知道结果"的场景，
                // 声音+震动让工人不用盯着屏幕等查询返回。
                // AI-APP-FIX-503：反馈音由本次 searchMaterialByCode 的结果驱动，
                // 不再另发一次 materialExists 重复请求（扫一个码打两次后端）。
                viewModel.searchMaterialByCode(barcode) { found ->
                    if (found) {
                        ScanFeedback.success(queryContext)
                    } else {
                        ScanFeedback.failure(queryContext)
                    }
                }
            }
        )
    }

    if (showWarehouseDialog) {
        WarehousePickerDialog(
            warehouses = uiState.warehouses,
            selected = uiState.selectedWarehouse,
            loading = uiState.warehousesLoading,
            onDismiss = { showWarehouseDialog = false },
            onSelect = { warehouse ->
                viewModel.selectWarehouse(warehouse)
                showWarehouseDialog = false
            },
            onRetry = { viewModel.loadWarehouses() },
            accentColor = CardOrange
        )
    }
}

@Composable
private fun StockQuerySearchAction(icon: ImageVector, description: String, onClick: () -> Unit) {
    Box(
        modifier = Modifier.size(WmsDimens.TouchTargetMin)
            .clip(RoundedCornerShape(50)).clickable(role = Role.Button, onClick = onClick),
        contentAlignment = Alignment.Center
    ) {
        Icon(icon, contentDescription = description)
    }
}

@Composable
private fun StockQueryArchiveMatches(
    uiState: com.factory.wms.ui.viewmodel.scan.ScanUiState,
    onSelect: (String) -> Unit
) {
    val matches = uiState.materialSuggestions
    if (matches.isEmpty()) {
        Text("全公司物料档案也没有匹配项", style = MaterialTheme.typography.bodyMedium)
        return
    }
    Text("全公司物料档案", style = MaterialTheme.typography.titleSmall)
    LazyColumn {
        uiState.truncatedMaterialTotal?.let { total ->
            item(key = "truncated") { MaterialSearchLimitHint(total, matches.size) }
        }
        items(matches, key = { it.id ?: it.code ?: it.hashCode() }) { material ->
            val code = material.code.orEmpty()
            Column(
                modifier = Modifier.fillMaxWidth()
                    .clickable(role = Role.Button, onClickLabel = "选择物料 ${material.name.orEmpty().ifBlank { code }}", enabled = code.isNotBlank()) { onSelect(code) }
                    .padding(vertical = 8.dp)
            ) {
                Text(material.name.orEmpty().ifBlank { code }, style = MaterialTheme.typography.titleSmall)
                if (code.isNotBlank() && !material.name.isNullOrBlank()) Text(code)
                if (!material.spec.isNullOrBlank()) Text("规格: ${material.spec}")
                if (!material.brand.isNullOrBlank()) Text("品牌: ${material.brand}")
            }
            HorizontalDivider()
        }
    }
}

/**
 * AI-MOB-STOCK-F01：查库存「列表模式」区块。
 *
 * 按关键字在**所选仓库**内分页浏览库存（仓库级账面库存，复用
 * `/api/mobile/stock/query`）。列表滚到底部自动加载下一页（R1：按 total_pages
 * 翻页取全，不把默认 page_size 当业务上限）。
 *
 * 首次仅在已有选仓时查询，失败可重试。无匹配时按服务端档案命中数解释结果。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun StockListSection(
    uiState: com.factory.wms.ui.viewmodel.scan.ScanUiState,
    listState: LazyListState,
    pendingKeyword: Boolean,
    onSubmit: () -> Unit,
    onLoadMore: () -> Unit,
    onSortChange: (String) -> Unit,
    onFilterChange: (String) -> Unit,
    onSelect: (String) -> Unit,
    onSearchArchive: () -> Unit,
    modifier: Modifier = Modifier
) {
    Column(modifier = modifier.fillMaxWidth()) {
        StockListSortFilterBar(
            sort = uiState.stockListSort,
            filter = uiState.stockListFilter,
            onSortChange = onSortChange,
            onFilterChange = onFilterChange
        )
        if (pendingKeyword) return@Column

        // 结果总数提示（分页元数据来自服务端，R1）
        if (uiState.stockListLoaded && uiState.stockListItems.isNotEmpty() && uiState.stockListTotal > 0) {
            Spacer(modifier = Modifier.height(8.dp))
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically
            ) {
                Text(
                    "${uiState.selectedWarehouse?.name?.takeIf(String::isNotBlank) ?: uiState.selectedWarehouse?.code.orEmpty()} · 共 ${uiState.stockListTotal} 条",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.weight(1f)
                )
                // P2-3：在线查询此前没有任何"数据截止时间"，而查库存是要拿来决策
                // （要不要领、领多少）的，没有时点用户无法判断看到的是实时值还是
                // 几分钟前的。由服务端下发 hh:mm，避免手机时区不准显示错时间。
                val serverTime = uiState.stockListServerTime
                if (!serverTime.isNullOrBlank()) {
                    Text(
                        "数据截止 $serverTime",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
            }
        }

        Spacer(modifier = Modifier.height(8.dp))

        when {
            uiState.stockListLoading -> {
                Box(
                    modifier = Modifier.fillMaxWidth().padding(40.dp),
                    contentAlignment = Alignment.Center
                ) {
                    CircularProgressIndicator(color = CardOrange)
                }
            }

            uiState.stockListError != null && uiState.stockListItems.isEmpty() -> {
                Text(uiState.stockListError.orEmpty(), style = MaterialTheme.typography.bodyMedium)
                TextButton(onClick = onSubmit) { Text("重新查询") }
            }
            uiState.stockListLoaded && uiState.stockListItems.isEmpty() -> {
                // total 统计本仓成员，keyword_material_total 统计全公司档案，不能混用。
                val hitsInArchive = uiState.stockListKeywordMaterialTotal
                val emptyTitle = when {
                    uiState.stockListFilter.isNotBlank() -> "本仓当前筛选无匹配"
                    uiState.stockListKeyword.isBlank() -> "本仓暂无库存记录"
                    else -> "本仓没有匹配的库存记录"
                }
                val emptySubtitle = when {
                    uiState.stockListKeyword.isBlank() && uiState.stockListFilter.isNotBlank() -> "可切换到本仓全部查看"
                    uiState.stockListKeyword.isBlank() || hitsInArchive == null -> ""
                    hitsInArchive == 0 -> "全公司档案按编码、名称、规格也未匹配"
                    else -> "全公司档案匹配 $hitsInArchive 项"
                }
                Column(
                    modifier = Modifier.fillMaxWidth().verticalScroll(rememberScrollState()),
                    horizontalAlignment = Alignment.CenterHorizontally
                ) {
                    WmsEmptyState(
                        icon = Icons.Outlined.Search,
                        title = emptyTitle,
                        subtitle = emptySubtitle,
                        accentColor = CardOrange,
                        compact = true
                    )
                    if (uiState.stockListKeyword.isNotBlank()) {
                        TextButton(onClick = onSearchArchive) { Text("查全公司物料档案") }
                    }
                }
            }

            uiState.stockListItems.isNotEmpty() -> {
                LazyColumn(
                    state = listState,
                    modifier = Modifier
                        .fillMaxWidth()
                        .weight(1f),
                    verticalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    // BUG-2026-09-14-031：key 不得用 `id ?: 0`——id 为可空 Int?，多条为 null 时
                    // key 全等 0，Compose 抛 IllegalArgumentException 直接崩溃（LazyColumn 要求
                    // key 唯一）。三级兜底：id → 物料编码 → hashCode，hashCode 与对象内容绑定，
                    // 同页出现两条相同物料时概率可忽略，且远优于让崩溃发生。
                    items(uiState.stockListItems, key = { it.id ?: it.code ?: it.hashCode() }) { material ->
                        val code = material.code
                        if (code.isNullOrBlank()) {
                            StockListRow(material)
                        } else {
                            Box(Modifier.fillMaxWidth().clickable(role = Role.Button, onClickLabel = "选择物料 ${material.name.orEmpty().ifBlank { code }}") { onSelect(code) }) {
                                StockListRow(material)
                            }
                        }
                    }
                    if (uiState.stockListLoadingMore) {
                        item {
                            Box(
                                modifier = Modifier.fillMaxWidth().padding(16.dp),
                                contentAlignment = Alignment.Center
                            ) {
                                CircularProgressIndicator(
                                    modifier = Modifier.size(24.dp),
                                    color = CardOrange
                                )
                            }
                        }
                    } else if (uiState.stockListError != null) {
                        item {
                            Column {
                                Text(uiState.stockListError.orEmpty(), style = MaterialTheme.typography.bodySmall)
                                TextButton(onClick = onLoadMore) { Text("重试加载下一页") }
                            }
                        }
                    } else if (uiState.stockListPage < uiState.stockListTotalPages) {
                        // 滚到底部触发下一页（R1）
                        item {
                            LaunchedEffect(uiState.stockListPage) { onLoadMore() }
                            Spacer(modifier = Modifier.height(8.dp))
                        }
                    }
                }
            }

        }
    }  // end Column（列表区容器）
}

/**
 * AI-MOB-STOCK-F02：查库存列表的排序与筛选条。
 *
 * 排序按**仓库级库存**（服务端实时聚合值），不是全局 Material.stock；
 * 切换后由服务端对全集重排并回到第 1 页，避免"只排当前页"的假排序。
 */
@Composable
private fun StockListSortFilterBar(
    sort: String,
    filter: String,
    onSortChange: (String) -> Unit,
    onFilterChange: (String) -> Unit
) {
    var expanded by rememberSaveable { mutableStateOf(false) }
    val filterLabel = when (filter) {
        "nonzero" -> "仅有货"
        "zero" -> "零库存"
        "low" -> "低于安全线"
        else -> "本仓全部"
    }
    val sortLabel = when (sort) {
        "stock_desc" -> " · 库存多→少"
        "stock_asc" -> " · 库存少→多"
        else -> ""
    }
    Column(modifier = Modifier.fillMaxWidth()) {
        TextButton(onClick = { expanded = !expanded }) {
            Text(if (expanded) "收起筛选排序" else "筛选排序 · $filterLabel$sortLabel")
            Icon(if (expanded) Icons.Outlined.ExpandLess else Icons.Outlined.ExpandMore, null)
        }
        if (!expanded) return@Column
        Row(
            modifier = Modifier.horizontalScroll(rememberScrollState()),
            horizontalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            listOf("" to "默认排序", "stock_desc" to "库存多→少", "stock_asc" to "库存少→多").forEach { (value, label) ->
                val selected = sort == value
                FilterChip(
                    selected = selected,
                    modifier = Modifier.height(WmsDimens.TouchTargetMin),
                    onClick = { onSortChange(value) },
                    label = { Text(label, fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Medium) },
                    shape = RoundedCornerShape(10.dp),
                    colors = wmsFilterChipColors(CardOrange),
                    border = wmsFilterChipBorder(selected, CardOrange)
                )
            }
        }
        Spacer(modifier = Modifier.height(6.dp))
        Row(
            modifier = Modifier.horizontalScroll(rememberScrollState()),
            horizontalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            listOf("" to "本仓全部", "nonzero" to "仅有货", "zero" to "零库存", "low" to "低于安全线").forEach { (value, label) ->
                val selected = filter == value
                FilterChip(
                    selected = selected,
                    modifier = Modifier.height(WmsDimens.TouchTargetMin),
                    onClick = { onFilterChange(value) },
                    label = { Text(label, fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Medium) },
                    shape = RoundedCornerShape(10.dp),
                    colors = wmsFilterChipColors(CardOrange),
                    border = wmsFilterChipBorder(selected, CardOrange)
                )
            }
        }
    }
}

/** AI-MOB-STOCK-F01：列表模式单行——编码/名称/规格 + 仓库级账面库存数量。 */
@Composable
internal fun StockListRow(material: com.factory.wms.data.model.MaterialDto) {
    val stock = material.stock
    val minStock = material.minStock ?: 0.0
    // BUG-2026-09-18-003：安全库存 = max(reorderPoint, minStock)，与服务端 safety_stock 同口径。
    val safetyStock = maxOf(material.reorderPoint ?: 0.0, minStock)
    // P2-4：零库存行原本与有货行视觉完全一致（同样的蓝编码、同样的红/绿数字），
    // 一屏十条扫下来分不出哪些是真能领的。这里做弱化：主色编码与数量都降到
    // 次要灰、卡片压平，并补一个"无库存"标记。不隐藏——有时就是要确认"确实为 0"。
    // 用配色而非 alpha 实现：本文件没有 androidx.compose.ui.draw.alpha 的既有
    // 用法，不为一个无法本地编译验证的新 import 冒险。
    val noStock = stock != null && stock <= 0.0
    val mutedColor = MaterialTheme.colorScheme.onSurfaceVariant
    Card(
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(14.dp),
        elevation = CardDefaults.cardElevation(defaultElevation = if (noStock) 0.dp else 1.dp),
        colors = CardDefaults.cardColors(containerColor = CardBackground)
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp, vertical = 12.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    material.code.orEmpty(),
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.Bold,
                    color = if (noStock) mutedColor else Primary,
                    modifier = Modifier.fillMaxWidth(),
                    fontFamily = FontFamily.Monospace,
                    softWrap = true
                )
                if (!material.name.isNullOrBlank()) {
                    Spacer(modifier = Modifier.height(2.dp))
                    Text(
                        material.name.orEmpty(),
                        style = MaterialTheme.typography.bodyMedium,
                        color = if (noStock) mutedColor else MaterialTheme.colorScheme.onSurface
                    )
                }
                val specLine = listOfNotNull(
                    material.spec?.takeIf { it.isNotBlank() }?.let { "规格: $it" },
                    material.brand?.takeIf { it.isNotBlank() }?.let { "品牌: $it" }
                ).joinToString("   ")
                if (specLine.isNotBlank()) {
                    Spacer(modifier = Modifier.height(2.dp))
                    Text(
                        specLine,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
            }
            Spacer(modifier = Modifier.width(10.dp))
            Column(horizontalAlignment = Alignment.End) {
                Text(
                    stock?.let(::formatQuantity) ?: "未获取",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold,
                    // BUG-2026-09-18-003：两级判定——破最低库存红线=红、破安全库存预警线=黄、
                    // 其余=绿；不再只比 minStock，否则 danger 档(低于安全库存)会误显绿色。
                    color = if (stock == null || noStock) mutedColor
                    else if (stock <= minStock) Error
                    else if (stock <= safetyStock) Warning
                    else Success
                )
                if (!material.unit.isNullOrBlank()) {
                    Text(
                        material.unit,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
                if (noStock) {
                    Text(
                        "无库存",
                        style = MaterialTheme.typography.labelSmall,
                        color = mutedColor
                    )
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun StocktakeScreen(
    viewModel: ScanViewModel,
    onBack: () -> Unit,
    homeWarehouseId: String? = null,
    onRecognize: (() -> Unit)? = null
) {
    val uiState by viewModel.uiState.collectAsStateWithLifecycle()
    var showSubmitDialog by remember { mutableStateOf(false) }
    var showScannerDialog by rememberSaveable { mutableStateOf(false) }
    var showWarehouseDialog by remember { mutableStateOf(false) }
    // INV-BATCH-001-E：盘点必须先选电脑端建好的进行中盘点单
    var showCheckOrderDialog by remember { mutableStateOf(false) }
    var manualCode by rememberSaveable { mutableStateOf("") }
    var manualQty by rememberSaveable { mutableStateOf("1") }
    val stocktakeArea = uiState.selectedLocation
    val snackbarHostState = remember { SnackbarHostState() }
    val scope = rememberCoroutineScope()
    // BUG-2026-09-03-003：盘点重复扫码须确认，防止误把已盘物料再次累加使实盘数翻倍
    var confirmLine by remember { mutableStateOf<Pair<ScanLine, ScanLine>?>(null) }

    fun addOrConfirmStocktakeLine(line: ScanLine): ScanBarcodeResult {
        val state = viewModel.uiState.value
        if (state.isLoading || state.pendingSubmissionId != null || state.stocktakeDraftUnreadable)
            return ScanBarcodeResult.Rejected
        val existing = state.scanLines.firstOrNull { it.material_code == line.material_code && it.location_code.orEmpty() == line.location_code.orEmpty() }
        return if (existing != null) {
            confirmLine = line to existing
            ScanBarcodeResult.NeedsConfirmation
        } else if (viewModel.addScanLine(line)) ScanBarcodeResult.Added else ScanBarcodeResult.Rejected
    }

    // AI-APP-FIX-403：局部 formatStockQty 已合并为 ui/util/Format.kt 的 formatQty

    LaunchedEffect(homeWarehouseId) {
        viewModel.maybeRestoreStocktakeDraft()
        viewModel.useHomeWarehouse(homeWarehouseId)
        if (uiState.warehouses.isEmpty() && !uiState.warehousesLoading) {
            viewModel.loadWarehouses()
        }
    }

    // AI-APP-FIX-207：盘点页此前从不拉库位配置，locationEnabled 恒为 null，
    // 「盘点库位/区域」的提示文案只能靠猜。选仓后拉取配置，提示与提交校验
    // 才能对齐服务端"启用库位管理且有差异时必填"的口径。
    LaunchedEffect(uiState.selectedWarehouse) {
        if (uiState.selectedWarehouse != null) {
            viewModel.loadLocationOptions(force = true)
        }
    }

    // BUG-2026-09-03-003 断点续盘：清单变化防抖写入本地草稿（进程被杀/误关可恢复）
    LaunchedEffect(uiState.scanLines, uiState.selectedWarehouse, uiState.selectedCheckOrder, uiState.selectedLocation) {
        delay(600)
        viewModel.persistStocktakeDraft()
    }
    LaunchedEffect(uiState.error) {
        uiState.error?.let {
            snackbarHostState.showSnackbar(it, duration = SnackbarDuration.Short)
            viewModel.clearError()
        }
    }
    LaunchedEffect(uiState.success) {
        uiState.success?.let {
            snackbarHostState.showSnackbar(it, duration = SnackbarDuration.Long)
            viewModel.clearSuccess()
        }
    }
    LaunchedEffect(uiState.offlineQueuedNotice) {
        uiState.offlineQueuedNotice?.let {
            snackbarHostState.showSnackbar(it, duration = SnackbarDuration.Long)
            viewModel.clearOfflineQueuedNotice()
        }
    }

    ScanScreenBase(
        // BUG-2026-09-18-007：同入库/出库页，标题与业务动作一致。
        // 该页同样支持扫码、手工输入与"识物盘点"，且入口来自盘点单/首页，
        // 标题写"扫码"与 HomeScreen 的"盘点"入口语感不一致。
        title = "盘点",
        gradient = CardPurple,
        onBack = onBack,
        scanLines = uiState.scanLines,
        totalQuantity = uiState.totalQuantity,
        viewModel = viewModel,
        snackbarHostState = snackbarHostState,
        isLoading = uiState.isLoading,
        showScannerDialog = showScannerDialog,
        onShowScanner = { showScannerDialog = true },
        onDismissScanner = {
            showScannerDialog = false
            viewModel.clearMaterialSuggestions()
        },
        manualCode = manualCode,
        manualQty = manualQty,
        // AI-MOB-ADD-KEYWORD-01：与查库存同口径的关键词模糊联想
        onManualCodeChange = {
            manualCode = it
            viewModel.searchMaterialSuggestions(it)
        },
        onManualQtyChange = { manualQty = it },
        materialSuggestions = uiState.materialSuggestions,
        materialSuggestionsLoading = uiState.materialSuggestionsLoading,
        truncatedMaterialTotal = uiState.truncatedMaterialTotal,
        onMaterialSuggestionSelected = { material ->
            manualCode = material.code.orEmpty()
            viewModel.clearMaterialSuggestions()
        },
        // AI-MOB-OFFLINE-01：断网提交已暂存条数 / 失败条数 / 人工重试
        offlinePendingCount = uiState.offlinePendingCount,
        offlineFailedCount = uiState.offlineFailedCount,
        offlineNeedsReview = uiState.offlineNeedsReview,
        offlineReadError = uiState.offlineReadError,
        offlineSyncMessage = uiState.offlineSyncMessage,
        offlineRetryAvailable = uiState.offlineRetryAvailable,
        onRetryOffline = { viewModel.retryOfflineSync() },
        onManualAdd = {
            // AI-APP-FIX-105 / BUG-2026-09-26-001：同入库/出库页，非法数量拦截提示。
            val qty = manualQty.toQtyOrNull(allowZero = true)
            if (manualCode.isNotBlank() && qty != null) {
                val warning = viewModel.checkScanInput(manualCode.trim(), uiState.selectedCheckOrder?.id)
                val outcome = if (warning != null && warning != MATERIAL_PENDING) ScanBarcodeResult.Rejected else addOrConfirmStocktakeLine(
                    ScanLine(
                        material_code = manualCode.trim(),
                        quantity = qty,
                        location_code = stocktakeArea.trim().ifBlank { null }
                    )
                )
                if (outcome != ScanBarcodeResult.Rejected) {
                    manualCode = ""
                    manualQty = "1"
                    showScannerDialog = false
                } else scope.launch {
                    snackbarHostState.showSnackbar("未能加入清单，已保留本次输入")
                }
            } else if (manualCode.isNotBlank()) {
                scope.launch {
                    snackbarHostState.showSnackbar("请输入大于或等于 0 的有效数量", duration = SnackbarDuration.Short)
                }
            }
        },
        onScanBarcode = { barcode ->
            val code = barcode.trim()
            if (code.isEmpty()) ScanBarcodeResult.Rejected else addOrConfirmStocktakeLine(
                ScanLine(material_code = code, quantity = 1.0,
                    location_code = stocktakeArea.trim().ifBlank { null })
            )
        },
        onSubmitClick = { scope.launch { if (viewModel.reviewScanMaterials(uiState.selectedCheckOrder?.id)) showSubmitDialog = true } },
        submitLabel = "提交盘点",
        submitColor = CardPurple,
        allowZeroQuantity = true,
        // BUG-2026-09-18-009：盘点**不产生出入库单据**，故不需要库位选择器与拍照取证。
        // 这里显式声明为 false —— 原先靠"文案不等于提交入库/出库"隐式决定，
        // 等于把盘点页的行为挂在别人的按钮文案上。
        showLocationSelector = false,
        showEvidenceCapture = false,
        extraActionLabel = onRecognize?.let { "识物盘点" },
        onExtraAction = onRecognize,
        header = {
            Column(modifier = Modifier.fillMaxWidth()) {
                if (uiState.stocktakeDraftUnreadable) {
                    UnreadableDraftRecovery("盘点", !uiState.isLoading && uiState.pendingSubmissionId == null) { viewModel.clearScanLines() }
                }
                // AI-APP-FIX-406：WarehouseSelectorCard 并入 PartySelectorCard（同款视觉，消除重复实现）
                PartySelectorCard(
                    label = "盘点仓库",
                    placeholder = "请选择仓库",
                    valueText = uiState.selectedWarehouse?.let { "${it.code} ${it.name.orEmpty()}" },
                    icon = Icons.Outlined.Warehouse,
                    accentColor = CardPurple,
                    onClick = { showWarehouseDialog = true }
                )
                OutlinedTextField(
                    value = stocktakeArea,
                    onValueChange = { viewModel.updateStocktakeArea(it) },
                    label = { Text("盘点库位/区域") },
                    singleLine = true,
                    // AI-APP-FIX-406：补 ImeAction（现场戴手套，回车即收键盘）
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                    shape = RoundedCornerShape(12.dp),
                    colors = wmsOutlinedTextFieldColors(CardPurple),
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 16.dp, vertical = 4.dp),
                    // AI-APP-FIX-207：提示对齐库位配置真实状态——启用且未填时
                    // 标红警示（有差异的盘点缺库位会被服务端拒绝）；未启用明示"选填"。
                    supportingText = {
                        when (uiState.locationEnabled) {
                            true -> if (stocktakeArea.isBlank()) {
                                Text(
                                    "已启用库位管理：若盘点有差异，库位必填（建议填写）",
                                    color = MaterialTheme.colorScheme.error
                                )
                            } else {
                                Text("已启用库位管理：有差异时按库位生成调整")
                            }
                            false -> Text("选填（本仓未启用库位管理）")
                            null -> Text("启用库位管理且有差异时必填")
                        }
                    }
                )
                Spacer(modifier = Modifier.height(6.dp))
                // INV-BATCH-001-E：盘点必须选电脑端建好的进行中盘点单
                CheckOrderSelectorCard(
                    order = uiState.selectedCheckOrder,
                    ordersEmpty = uiState.checkOrders.isEmpty() &&
                        !uiState.checkOrdersLoading,
                    loading = uiState.checkOrdersLoading,
                    enabled = uiState.selectedWarehouse != null,
                    accentColor = CardPurple,
                    onClick = { showCheckOrderDialog = true }
                )
            }
        }
    )

    if (showWarehouseDialog) {
        WarehousePickerDialog(
            warehouses = uiState.warehouses,
            selected = uiState.selectedWarehouse,
            loading = uiState.warehousesLoading,
            onDismiss = { showWarehouseDialog = false },
            onSelect = { warehouse ->
                viewModel.selectWarehouse(warehouse)
                showWarehouseDialog = false
            },
            onRetry = { viewModel.loadWarehouses() },
            accentColor = CardPurple
        )
    }

    // INV-BATCH-001-E：盘点单选单弹窗（列出所选仓库的进行中盘点单）
    if (showCheckOrderDialog) {
        CheckOrderPickerDialog(
            orders = uiState.checkOrders,
            selected = uiState.selectedCheckOrder,
            loading = uiState.checkOrdersLoading,
            error = uiState.checkOrdersError,
            onDismiss = { showCheckOrderDialog = false },
            onSelect = { order ->
                viewModel.selectCheckOrder(order)
                showCheckOrderDialog = false
            },
            onRefresh = { viewModel.loadPendingCheckOrders() },
            accentColor = CardPurple
        )
    }

    // 重复盘点必须人工选择；数量变化或存在未确认输入时不覆盖原行。
    confirmLine?.let { (incoming, original) ->
        StocktakeDuplicateDialog(incoming, original, viewModel) { confirmLine = null }
    }

    if (showSubmitDialog) {
        // AI-APP-FIX-406：自绘弹窗骨架 → WmsSubmitConfirmDialog
        WmsSubmitConfirmDialog(
            title = "确认盘点",
            confirmLabel = "提交实盘记录",
            onConfirm = {
                showSubmitDialog = false
                viewModel.submitStocktake()
            },
            onDismiss = { showSubmitDialog = false },
            accent = CardPurple,
            // BUG-2026-09-12-010：在原有"仓库+盘点单必选"之上追加"非提交中"，
            // 不能用 isLoading 覆盖前置校验，否则未选盘点单时按钮会变可点。
            confirmEnabled = uiState.selectedWarehouse != null &&
                uiState.selectedCheckOrder != null &&
                !uiState.isLoading,
            text = {
                val wh = uiState.selectedWarehouse
                val co = uiState.selectedCheckOrder
                val base = when {
                    wh == null -> "尚未选择盘点仓库，请先选择仓库"
                    co == null -> "尚未选择盘点单，请先选择进行中的盘点单（电脑端创建后此处选择）"
                    else -> "盘点仓库：${wh.code} ${wh.name.orEmpty()}\n" +
                        "盘点单：${co.checkNo}\n" +
                        "${uiState.scanLines.size} 行盘点明细"
                }
                Column(modifier = Modifier.verticalScroll(rememberScrollState())) {
                    Text(base)
                    Text("只登记实盘，电脑端完成盘点时处理差异。")
                    ScanConfirmationLines(uiState.scanLines, stocktake = true)
                    // AI-APP-FIX-207：启用库位管理但未填库位时提交前最后警示。
                    // 注意不硬禁提交：是否有差异由服务端对比账面数后才知道，客户端
                    // 无法预知——硬禁会误伤"无差异"的合法盘点。
                    if (wh != null && co != null &&
                        uiState.locationEnabled == true && stocktakeArea.isBlank()
                    ) {
                        Spacer(Modifier.height(8.dp))
                        Text(
                            "存在盘点差异时需补填库位",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.error
                        )
                    }
                }
            }
        )
    }

    uiState.decimalReview?.let { prompt ->
        DecimalReviewDialog(
            prompt = prompt,
            onDismiss = { viewModel.dismissDecimalReview() },
            onConfirm = { viewModel.confirmDecimalReview() }
        )
    }
}

/** INV-BATCH-001-E 盘点单选择卡（盘点提交前必须选电脑端建好的进行中盘点单）。 */
@Composable
private fun CheckOrderSelectorCard(
    order: CheckOrderDto?,
    ordersEmpty: Boolean,
    loading: Boolean,
    enabled: Boolean,
    accentColor: Color,
    onClick: () -> Unit
) {
    val subtitle = when {
        !enabled -> "先选择盘点仓库"
        loading -> "正在加载进行中的盘点单..."
        order != null -> listOfNotNull(
            order.warehouse,
            order.progressLabel()
        ).joinToString(" · ")
        ordersEmpty -> "该仓库暂无进行中的盘点单，请先在电脑端创建"
        else -> "请选择盘点单"
    }
    Card(
        onClick = onClick,
        enabled = enabled,
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 16.dp, vertical = 4.dp),
        shape = RoundedCornerShape(16.dp),
        colors = CardDefaults.cardColors(
            containerColor = accentColor.copy(alpha = 0.08f)
        )
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 14.dp, vertical = 12.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Icon(
                Icons.Filled.Description,
                contentDescription = null,
                tint = accentColor
            )
            Spacer(Modifier.width(10.dp))
            Column(Modifier.weight(1f)) {
                Text(
                    if (order != null) "盘点单：${order.checkNo}" else "盘点单（必选）",
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.SemiBold
                )
                Text(
                    subtitle,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis
                )
            }
            if (loading) {
                CircularProgressIndicator(
                    modifier = Modifier.size(16.dp),
                    strokeWidth = 2.dp
                )
            } else {
                Icon(
                    Icons.Filled.ChevronRight,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
        }
    }
}

/** INV-BATCH-001-E 盘点单选单弹窗：列出所选仓库的进行中盘点单。 */
@Composable
private fun CheckOrderPickerDialog(
    orders: List<CheckOrderDto>,
    selected: CheckOrderDto?,
    loading: Boolean,
    error: String?,
    onDismiss: () -> Unit,
    onSelect: (CheckOrderDto) -> Unit,
    onRefresh: () -> Unit,
    accentColor: Color
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        shape = RoundedCornerShape(20.dp),
        title = {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    "选择进行中盘点单",
                    fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.weight(1f)
                )
                TextButton(onClick = onRefresh) { Text("刷新") }
            }
        },
        text = {
            when {
                loading && orders.isEmpty() -> Text("正在加载...")
                // AI-APP-FIX-201：加载失败必须在弹窗内可见（Snackbar 被弹窗遮挡），
                // 否则用户会把"加载失败"误当成"该仓没有进行中盘点单"
                error != null && orders.isEmpty() -> Column {
                    Text(
                        "盘点单加载失败：$error",
                        color = MaterialTheme.colorScheme.error
                    )
                    Spacer(Modifier.height(8.dp))
                    TextButton(onClick = onRefresh) { Text("重试") }
                }
                orders.isEmpty() -> Column(
                    Modifier.verticalScroll(rememberScrollState())
                ) {
                    Text("该仓库暂无进行中的盘点单。")
                    Text("请先在电脑端「盘点管理」创建盘点单。")
                }
                else -> Column(
                    Modifier.verticalScroll(rememberScrollState())
                ) {
                    orders.forEach { order ->
                        val isSelected = selected?.id == order.id
                        Card(
                            onClick = { onSelect(order) },
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(vertical = 4.dp),
                            shape = RoundedCornerShape(12.dp),
                            colors = CardDefaults.cardColors(
                                // AI-APP-FIX-301：消灭裸写 Color(0xFFF5F5F5)（暗色下是一块刺眼的亮灰）；
                                // 选中底 alpha 亮 0.14 / 暗 0.24，未选中走 outlineVariant 浅底
                                containerColor = if (isSelected)
                                    accentColor.copy(alpha = MaterialTheme.wmsColors.accentWashAlpha)
                                else MaterialTheme.colorScheme.surfaceVariant
                            )
                        ) {
                            Row(
                                modifier = Modifier.padding(horizontal = 12.dp, vertical = 10.dp),
                                verticalAlignment = Alignment.CenterVertically
                            ) {
                                Icon(
                                    if (isSelected) Icons.Filled.RadioButtonChecked
                                    else Icons.Filled.RadioButtonUnchecked,
                                    contentDescription = null,
                                    tint = if (isSelected) accentColor
                                    else MaterialTheme.colorScheme.onSurfaceVariant
                                )
                                Spacer(Modifier.width(8.dp))
                                Column(Modifier.weight(1f)) {
                                    Text(order.checkNo, fontWeight = FontWeight.SemiBold)
                                    order.remark?.takeIf(String::isNotBlank)?.let { Text(it) }
                                    Text(
                                        listOfNotNull(
                                            order.warehouse,
                                            order.date?.takeIf(String::isNotBlank),
                                            order.progressLabel()
                                        ).joinToString(" · "),
                                        style = MaterialTheme.typography.bodySmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant
                                    )
                                }
                            }
                        }
                    }
                }
            }
        },
        confirmButton = {},
        dismissButton = {
            TextButton(onClick = onDismiss) { Text("取消") }
        }
    )
}

/** 出库页合同编号输入卡片（选填）：输入片段实时模糊匹配合同档案，
 * 如输入 0709 可匹配 HD260709；点击建议项回填完整合同编号。 */
@Composable
private fun ContractInputCard(
    contractNo: String,
    suggestions: List<com.factory.wms.data.model.ContractDto>,
    loading: Boolean,
    onContractNoChange: (String) -> Unit,
    onSelect: (com.factory.wms.data.model.ContractDto) -> Unit,
    accentColor: Color
) {
    Card(
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 16.dp, vertical = 4.dp),
        shape = RoundedCornerShape(14.dp),
        colors = CardDefaults.cardColors(containerColor = CardBackground),
        elevation = CardDefaults.cardElevation(defaultElevation = 1.dp)
    ) {
        Column(modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp)) {
            OutlinedTextField(
                value = contractNo,
                onValueChange = onContractNoChange,
                label = { Text("合同编号（选填）") },
                placeholder = { Text("输入片段快速匹配，如 0709") },
                singleLine = true,
                // AI-APP-FIX-406：补 ImeAction
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(12.dp),
                leadingIcon = {
                    Icon(
                        Icons.Outlined.Description,
                        null,
                        tint = accentColor,
                        modifier = Modifier.size(20.dp)
                    )
                },
                trailingIcon = {
                    if (loading) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(18.dp),
                            color = accentColor,
                            strokeWidth = 2.dp
                        )
                    }
                }
            )
            if (suggestions.isNotEmpty()) {
                Spacer(modifier = Modifier.height(4.dp))
                // BUG-2026-09-18-006：合同建议原来是无约束的 forEach 平铺。
                // 出库页本卡位于顶部固定区，输入 1 个字符（如 "2"）常能命中十几条合同，
                // 全量展开可高达七八百 dp，把「提交出库」按钮整个顶出屏幕且滚不回来
                // （现场现象：手机端-出库-手工添加 看不到提交按钮）。
                // 与物料候选同口径：限高 + 内部滚动，候选再多也不撑破页面。
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .heightIn(max = 200.dp)
                        .verticalScroll(rememberScrollState())
                ) {
                    suggestions.forEach { contract ->
                        TextButton(
                            onClick = { onSelect(contract) },
                            modifier = Modifier.fillMaxWidth(),
                            contentPadding = PaddingValues(horizontal = 12.dp, vertical = 4.dp)
                        ) {
                            Column(modifier = Modifier.fillMaxWidth()) {
                                Text(
                                    contract.contractNo.orEmpty(),
                                    fontWeight = FontWeight.SemiBold,
                                    fontSize = 14.sp,
                                    color = OnSurface
                                )
                                if (!contract.projectName.isNullOrBlank()) {
                                    Text(
                                        contract.projectName,
                                        style = MaterialTheme.typography.bodySmall,
                                        color = OnSurfaceVariant,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

/**
 * 入库备注输入卡片（选填，BUG-2026-09-18-008）。
 *
 * 现场常用来记送货单号 / 采购单号 / 随货同行单号——这些信息此前在手机端
 * 完全没有落库入口，只能事后翻纸质单据。留空时后端写默认值
 * 「Android原生端提交」，与旧行为一致。
 *
 * 单行输入、无联想，因此不需要限高（对照 -006：只有"无约束候选列表"才需要限高）。
 */
@Composable
private fun InboundRemarkCard(
    remark: String,
    onRemarkChange: (String) -> Unit,
    accentColor: Color,
    hint: String = "如送货单号、采购单号"
) {
    Card(
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 16.dp, vertical = 4.dp),
        shape = RoundedCornerShape(14.dp),
        colors = CardDefaults.cardColors(containerColor = CardBackground),
        elevation = CardDefaults.cardElevation(defaultElevation = 1.dp)
    ) {
        Column(modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp)) {
            OutlinedTextField(
                value = remark,
                onValueChange = onRemarkChange,
                label = { Text("备注（选填）") },
                placeholder = { Text(hint) },
                singleLine = true,
                // AI-APP-FIX-406：补 ImeAction
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(12.dp),
                leadingIcon = {
                    Icon(
                        Icons.Outlined.EditNote,
                        null,
                        tint = accentColor,
                        modifier = Modifier.size(20.dp)
                    )
                }
            )
        }
    }
}


/** Recovery remains an explicit operator decision for all three existing edit-draft flows. */
@Composable
private fun UnreadableDraftRecovery(documentName: String, canClear: Boolean, onClear: () -> Unit) {
    var confirming by remember { mutableStateOf(false) }
    Text("原${documentName}草稿未能读取，已保留原内容；自动保存和提交已停止。",
        color = MaterialTheme.colorScheme.error)
    TextButton(enabled = canClear, onClick = { confirming = true }) {
        Text("清空无法读取的${documentName}草稿")
    }
    if (confirming) {
        AlertDialog(
            onDismissRequest = { confirming = false },
            title = { Text("清空无法读取的${documentName}草稿？") },
            text = { Text("原草稿内容尚未读出，已保留。确认后会删除这份原草稿，请先核对归属和原始记录，再重新录入。") },
            confirmButton = {
                TextButton(enabled = canClear, onClick = { onClear(); confirming = false }) {
                    Text(if (documentName == "盘点") "确认清空并重新盘点" else "确认清空并重新录入")
                }
            },
            dismissButton = { TextButton(onClick = { confirming = false }) { Text("取消") } }
        )
    }
}
