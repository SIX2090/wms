package com.factory.wms.ui.screens

import com.factory.wms.ui.viewmodel.scan.MATERIAL_PENDING

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.provider.MediaStore
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.*
import androidx.compose.material.icons.outlined.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import kotlinx.coroutines.launch
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import coil.compose.AsyncImage
import com.factory.wms.data.api.DocumentOcrResult
import com.factory.wms.data.api.RecognizeMaterialResult
import com.factory.wms.data.model.ScanLine
import com.factory.wms.ui.components.AiCaptureScaffold
import com.factory.wms.ui.components.DecimalReviewDialog
import com.factory.wms.ui.components.QuantityStepperButtonTopOffset
import com.factory.wms.ui.components.WmsCard
import com.factory.wms.ui.components.WmsEmptyState
import com.factory.wms.ui.components.WmsOutlinedActionButton
import com.factory.wms.ui.components.WmsPrimaryButton
import com.factory.wms.ui.theme.*
import com.factory.wms.ui.util.toQtyOrNull
import com.factory.wms.ui.viewmodel.ai.AiViewModel
import com.factory.wms.ui.viewmodel.scan.ScanViewModel
import com.factory.wms.util.formatQuantity
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.MultipartBody
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.ByteArrayOutputStream
import java.io.File
import androidx.lifecycle.compose.collectAsStateWithLifecycle

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DocumentOcrScreen(
    viewModel: AiViewModel,
    onBack: () -> Unit
) {
    val uiState by viewModel.uiState.collectAsStateWithLifecycle()
    val context = LocalContext.current
    val coroutineScope = rememberCoroutineScope()
    var warehouseMenuExpanded by remember { mutableStateOf(false) }
    var autoCreateMaterial by remember { mutableStateOf(false) }
    // AI-APP-FIX-103：自动建档是批量不可逆写操作，提交前需二次确认。
    var showAutoCreateConfirm by remember { mutableStateOf(false) }

    // BUG-2026-08-09-004: 仓库列表仅在 OCR 识别完成、用户进入"确认生成草稿"阶段展示
    // 仓库下拉时才需要。原先在页面挂载瞬间 (`LaunchedEffect(Unit)`) 即触发 getWarehouses()，
    // 未配置 baseUrl 时 (默认 fallback http://127.0.0.1:5000/) 会立即 ConnectException，
    // 错误经 Snackbar 弹给用户，体感"页面一打开就报错"。改为仅在 ocrResult 非空时再请求。
    LaunchedEffect(uiState.ocrResult != null) {
        if (uiState.ocrResult != null) {
            viewModel.loadWarehouses()
        }
    }

    // AI-APP-FIX-405：采集区（拍照/相册/预览/空态/错误提示）统一由 AiCaptureScaffold 提供
    AiCaptureScaffold(
        title = "识别单据",
        accent = CardTeal,
        onBack = onBack,
        error = uiState.error,
        onClearError = { viewModel.clearError() },
        imageContentDescription = "单据图片",
        onImageChanged = { viewModel.clearOcrResult() }
    ) { imageUri, _ ->
        if (imageUri == null && uiState.ocrResult == null && uiState.ocrReply.isNullOrBlank()) {
            Spacer(modifier = Modifier.height(16.dp))
            WmsCard(modifier = Modifier.fillMaxWidth()) {
                WmsEmptyState(
                    icon = Icons.Outlined.DocumentScanner,
                    title = "拍送货单或入库单，一键识别",
                    subtitle = "支持拍照或从相册选图，识别后可核对明细、导出 Excel 或生成入库草稿",
                    accentColor = CardTeal,
                    dashedBorder = true,
                    modifier = Modifier.fillMaxWidth()
                )
            }
        }
        if (imageUri != null) {
            // AI-APP-FIX-404：自绘主按钮 → WmsPrimaryButton
            WmsPrimaryButton(
                text = if (uiState.isLoading) "识别中..." else "开始识别",
                onClick = {
                    coroutineScope.launch {
                        viewModel.documentOcr(uriToMultipart(imageUri, context, "image"))
                    }
                },
                modifier = Modifier.fillMaxWidth(),
                icon = Icons.Outlined.DocumentScanner,
                color = CardTeal,
                loading = uiState.isLoading
            )
            // AI-APP-FIX-507：识别可取消——OCR 动辄十几秒，拍错图不该干等
            if (uiState.isLoading) {
                Spacer(modifier = Modifier.height(8.dp))
                WmsOutlinedActionButton(
                    text = "取消识别",
                    onClick = { viewModel.cancelOcr() },
                    modifier = Modifier.fillMaxWidth(),
                    color = CardTeal
                )
            }
        }

            // OCR Results
            uiState.ocrResult?.let { result ->
                Spacer(modifier = Modifier.height(12.dp))
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text(
                        "核对识别结果",
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.Bold
                    )
                    // FEATURE-2026-10-08-EXCEL：识别结果一键导出 Excel
                    WmsOutlinedActionButton(
                        text = if (uiState.isExportingExcel) "导出中..." else "导出Excel",
                        onClick = {
                            imageUri?.let { uri ->
                                coroutineScope.launch {
                                    viewModel.exportOcrExcel(uriToMultipart(uri, context, "image"))
                                }
                            }
                        },
                        modifier = Modifier.heightIn(min = 48.dp),
                        color = CardTeal,
                        enabled = !uiState.isExportingExcel && imageUri != null
                    )
                }
                // FEATURE-2026-10-08-EXCEL：导出成功提示 + 打开文件
                uiState.excelExportedPath?.let { excelPath ->
                    Spacer(modifier = Modifier.height(8.dp))
                    Card(
                        modifier = Modifier.fillMaxWidth(),
                        shape = RoundedCornerShape(12.dp),
                        colors = CardDefaults.cardColors(containerColor = PrimaryContainer)
                    ) {
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(horizontal = 14.dp, vertical = 10.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Icon(
                                Icons.Outlined.CheckCircle,
                                contentDescription = "导出成功",
                                tint = Primary,
                                modifier = Modifier.size(20.dp)
                            )
                            Spacer(modifier = Modifier.width(8.dp))
                            Column(modifier = Modifier.weight(1f)) {
                                Text(
                                    "已导出：${uiState.excelExportedName ?: "单据明细.xlsx"}",
                                    style = MaterialTheme.typography.bodySmall,
                                    color = OnPrimaryContainer
                                )
                            }
                            TextButton(onClick = {
                                openExportedExcel(context, excelPath)
                            }) {
                                Text("打开")
                            }
                        }
                    }
                }
                Spacer(modifier = Modifier.height(10.dp))

                Card(
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(20.dp),
                    elevation = CardDefaults.cardElevation(defaultElevation = 2.dp),
                    colors = CardDefaults.cardColors(containerColor = CardBackground)
                ) {
                    Column(modifier = Modifier.padding(20.dp)) {
                        if (!result.supplier.isNullOrBlank()) {
                            OcrResultRow("供应商", result.supplier)
                        }
                        if (!result.order_no.isNullOrBlank()) {
                            OcrResultRow("单据编号", result.order_no)
                        }
                        if (!result.document_type.isNullOrBlank()) {
                            OcrResultRow("单据类型", docTypeLabel(result.document_type))
                        }
                        if (!result.date.isNullOrBlank()) {
                            OcrResultRow("日期", result.date)
                        }

                        if (!result.items.isNullOrEmpty()) {
                            Spacer(modifier = Modifier.height(16.dp))
                            HorizontalDivider(color = SurfaceVariant, thickness = 1.dp)
                            Spacer(modifier = Modifier.height(14.dp))

                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.SpaceBetween,
                                verticalAlignment = Alignment.CenterVertically
                            ) {
                                Text(
                                    "物料明细",
                                    style = MaterialTheme.typography.labelLarge,
                                    fontWeight = FontWeight.SemiBold,
                                    color = Primary
                                )
                                Surface(
                                    shape = RoundedCornerShape(20.dp),
                                    color = PrimaryContainer
                                ) {
                                    Text(
                                        "${result.items.size} 项",
                                        modifier = Modifier.padding(horizontal = 12.dp, vertical = 4.dp),
                                        color = Primary,
                                        fontSize = 14.sp,
                                        fontWeight = FontWeight.SemiBold
                                    )
                                }
                            }
                            Spacer(modifier = Modifier.height(10.dp))

                            result.items.forEachIndexed { index, item ->
                                DocumentOcrItemCard(item, index)
                                if (index < result.items.size - 1) {
                                    Spacer(modifier = Modifier.height(8.dp))
                                }
                            }
                        }
                    }
                }
            }

            // AI reply text
            uiState.ocrReply?.let { reply ->
                if (reply.isNotBlank() && uiState.ocrResult?.items == null) {
                    Spacer(modifier = Modifier.height(16.dp))
                    Card(
                        modifier = Modifier.fillMaxWidth(),
                        shape = RoundedCornerShape(20.dp),
                        colors = CardDefaults.cardColors(
                            containerColor = InfoContainer.copy(alpha = 0.5f)
                        ),
                        elevation = CardDefaults.cardElevation(defaultElevation = 0.dp)
                    ) {
                        Column(modifier = Modifier.padding(16.dp)) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Icon(
                                    Icons.Outlined.Info,
                                    null,
                                    tint = Info,
                                    modifier = Modifier.size(18.dp)
                                )
                                Spacer(modifier = Modifier.width(6.dp))
                                Text(
                                    "AI 识别详情",
                                    style = MaterialTheme.typography.labelLarge,
                                    fontWeight = FontWeight.SemiBold,
                                    color = Info
                                )
                            }
                            Spacer(modifier = Modifier.height(8.dp))
                            Text(
                                reply,
                                style = MaterialTheme.typography.bodyMedium,
                                color = OnSurfaceVariant
                            )
                        }
                    }
                }
            }

// 确认识别结果 -> 生成入库草稿
            uiState.ocrResult?.let { result ->
                if (!result.items.isNullOrEmpty()) {
                    val unmatchedCount = result.items.count { it.matched != true }
                    val matchedCount = result.items.count { it.matched == true }

                    // 未匹配物料拦截提示
                    if (unmatchedCount > 0) {
                        Spacer(modifier = Modifier.height(16.dp))
                        Card(
                            modifier = Modifier.fillMaxWidth(),
                            shape = RoundedCornerShape(20.dp),
                            colors = CardDefaults.cardColors(
                                containerColor = ErrorContainer.copy(alpha = 0.5f)
                            ),
                            elevation = CardDefaults.cardElevation(defaultElevation = 0.dp)
                        ) {
                            Column(modifier = Modifier.padding(16.dp)) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Icon(
                                        Icons.Outlined.Warning,
                                        null,
                                        tint = Error,
                                        modifier = Modifier.size(18.dp)
                                    )
                                    Spacer(modifier = Modifier.width(6.dp))
                                    Text(
                                        "存在 $unmatchedCount 行尚未确认匹配",
                                        style = MaterialTheme.typography.labelLarge,
                                        fontWeight = FontWeight.SemiBold,
                                        color = Error
                                    )
                                }
                                Spacer(modifier = Modifier.height(6.dp))
                                Text(
                                    "存在 $unmatchedCount 行尚未匹配到档案。开启自动建档后，将按识别出的名称/规格自动建立物料档案并生成入库草稿；不开启则这些行会被拦截。",
                                    style = MaterialTheme.typography.bodySmall,
                                    color = OnSurfaceVariant,
                                    lineHeight = 18.sp
                                )
                            }
                        }
                    }

                    // 仓库选择
                    Spacer(modifier = Modifier.height(16.dp))
                    Text(
                        "选择入库仓库",
                        style = MaterialTheme.typography.labelLarge,
                        fontWeight = FontWeight.SemiBold,
                        color = OnSurface
                    )
                    Spacer(modifier = Modifier.height(8.dp))
                    ExposedDropdownMenuBox(
                        expanded = warehouseMenuExpanded,
                        onExpandedChange = { warehouseMenuExpanded = it }
                    ) {
                        OutlinedButton(
                            onClick = { warehouseMenuExpanded = true },
                            modifier = Modifier
                                .fillMaxWidth()
                                .menuAnchor(MenuAnchorType.PrimaryNotEditable),
                            shape = RoundedCornerShape(14.dp)
                        ) {
                            Icon(
                                Icons.Outlined.Warehouse,
                                null,
                                tint = Primary,
                                modifier = Modifier.size(18.dp)
                            )
                            Spacer(modifier = Modifier.width(8.dp))
                            Text(
                                uiState.selectedWarehouse?.let { "${it.name} (${it.code})" }
                                    ?: "选择仓库",
                                modifier = Modifier.weight(1f),
                                fontWeight = FontWeight.Medium
                            )
                            Icon(Icons.Filled.ArrowDropDown, null, tint = OnSurfaceVariant)
                        }
                        ExposedDropdownMenu(
                            expanded = warehouseMenuExpanded,
                            onDismissRequest = { warehouseMenuExpanded = false }
                        ) {
                            if (uiState.warehouses.isEmpty()) {
                                DropdownMenuItem(
                                    text = { Text("暂无可用仓库") },
                                    onClick = { warehouseMenuExpanded = false }
                                )
                            } else {
                                uiState.warehouses.forEach { wh ->
                                    DropdownMenuItem(
                                        text = { Text("${wh.name} (${wh.code})") },
                                        onClick = {
                                            viewModel.selectWarehouse(wh)
                                            warehouseMenuExpanded = false
                                        }
                                    )
                                }
                            }
                        }
                    }

                    // AND-DEF-10：展示并保留用户确认的供应商名称（同名/未精确匹配由后端留待人工选择）
                    Spacer(modifier = Modifier.height(12.dp))
                    OutlinedTextField(
                        value = uiState.draftSupplierName,
                        onValueChange = { viewModel.updateDraftSupplierName(it) },
                        modifier = Modifier.fillMaxWidth(),
                        label = { Text("供应商（选填）") },
                        placeholder = { Text("输入供应商名称") },
                        singleLine = true,
                        shape = RoundedCornerShape(14.dp)
                    )

                    // 自动建档开关
                    Spacer(modifier = Modifier.height(16.dp))
                    Surface(
                        modifier = Modifier.fillMaxWidth(),
                        shape = RoundedCornerShape(14.dp),
                        color = SurfaceVariant.copy(alpha = 0.5f)
                    ) {
                        Row(
                            modifier = Modifier.padding(horizontal = 14.dp, vertical = 6.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Icon(
                                Icons.Outlined.AutoAwesome,
                                null,
                                tint = Primary,
                                modifier = Modifier.size(20.dp)
                            )
                            Spacer(modifier = Modifier.width(10.dp))
                            Column(modifier = Modifier.weight(1f)) {
                                Text(
                                    "自动建档未识别物料",
                                    style = MaterialTheme.typography.bodyMedium,
                                    fontWeight = FontWeight.SemiBold,
                                    color = OnSurface
                                )
                                Text(
                                    "未建档的识别行按识别名称/规格自动建立物料档案",
                                    style = MaterialTheme.typography.bodySmall,
                                    color = OnSurfaceVariant
                                )
                            }
                            Switch(
                                checked = autoCreateMaterial,
                                onCheckedChange = { autoCreateMaterial = it }
                            )
                        }
                    }

                    // 确认生成草稿按钮（AI-APP-FIX-404：自绘主按钮 → WmsPrimaryButton）
                    Spacer(modifier = Modifier.height(12.dp))
                    WmsPrimaryButton(
                        text = if (uiState.draftSubmitting) "生成中..." else "生成入库草稿",
                        onClick = {
                            if (autoCreateMaterial && unmatchedCount > 0) {
                                showAutoCreateConfirm = true
                            } else {
                                viewModel.submitInboundDraft("采购入库", autoCreateMaterial = autoCreateMaterial)
                            }
                        },
                        modifier = Modifier.fillMaxWidth(),
                        icon = Icons.Outlined.AssignmentTurnedIn,
                        color = CardTeal,
                        loading = uiState.draftSubmitting,
                        // AI-APP-FIX-103 / BUG-2026-09-26-003：draftResult 非空（已成功生成）后
                        // 必须保持禁用——原写法按钮恢复可点，误触即生成重复入库草稿（业务脏数据）。
                        enabled = uiState.draftResult == null &&
                            (if (autoCreateMaterial) matchedCount + unmatchedCount > 0 else matchedCount > 0)
                    )
                    Text(
                        "仅生成待处理草稿，不直接增加库存；须在电脑端人工核对并完成入库。",
                        modifier = Modifier.padding(top = 8.dp),
                        style = MaterialTheme.typography.bodySmall,
                        color = OnSurfaceVariant
                    )

                    // 草稿生成结果
                    uiState.draftResult?.let { draft ->
                        Spacer(modifier = Modifier.height(16.dp))
                        Card(
                            modifier = Modifier.fillMaxWidth(),
                            shape = RoundedCornerShape(20.dp),
                            colors = CardDefaults.cardColors(
                                containerColor = PrimaryContainer.copy(alpha = 0.5f)
                            ),
                            elevation = CardDefaults.cardElevation(defaultElevation = 0.dp)
                        ) {
                            Column(modifier = Modifier.padding(16.dp)) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Icon(
                                        Icons.Filled.CheckCircle,
                                        null,
                                        tint = Primary,
                                        modifier = Modifier.size(20.dp)
                                    )
                                    Spacer(modifier = Modifier.width(6.dp))
                                    Text(
                                        "已保存草稿（未过账）",
                                        style = MaterialTheme.typography.labelLarge,
                                        fontWeight = FontWeight.SemiBold,
                                        color = Primary
                                    )
                                }
                                draft.orderNo?.let {
                                    Spacer(modifier = Modifier.height(6.dp))
                                    Text(
                                        "单号：$it（状态：${draft.status ?: "pending"}）",
                                        style = MaterialTheme.typography.bodyMedium,
                                        color = OnSurfaceVariant
                                    )
                                }
                                if (draft.supplierMatchStatus == "matched" && !draft.supplierName.isNullOrBlank()) {
                                    Spacer(modifier = Modifier.height(4.dp))
                                    Text(
                                        "供应商：${draft.supplierName}（已关联）",
                                        style = MaterialTheme.typography.bodySmall,
                                        color = Primary
                                    )
                                } else if (!draft.supplierMessage.isNullOrBlank()) {
                                    Spacer(modifier = Modifier.height(4.dp))
                                    Text(
                                        draft.supplierMessage,
                                        style = MaterialTheme.typography.bodySmall,
                                        color = MaterialTheme.colorScheme.tertiary
                                    )
                                }
                                if (!draft.items.isNullOrEmpty()) {
                                    Spacer(modifier = Modifier.height(4.dp))
                                    Text(
                                        "共 ${draft.items.size} 行物料",
                                        style = MaterialTheme.typography.bodySmall,
                                        color = OnSurfaceVariant
                                    )
                                }
                                if (!draft.autoCreated.isNullOrEmpty()) {
                                    Spacer(modifier = Modifier.height(6.dp))
                                    Text(
                                        "自动建档 ${draft.autoCreated.size} 个物料：${draft.autoCreated.joinToString("、") { "${it.name ?: ""}(${it.code ?: ""})" }}",
                                        style = MaterialTheme.typography.bodySmall,
                                        color = Primary,
                                        fontWeight = FontWeight.Medium
                                    )
                                }
                                // AI-APP-FIX-103：生成成功后提供明确出口（生成按钮此时已禁用，
                                // 防重复提交），避免页面停留状态不明导致误操作。
                                Spacer(modifier = Modifier.height(12.dp))
                                // AI-APP-FIX-404：自绘主按钮 → WmsPrimaryButton
                                WmsPrimaryButton(
                                    text = "完成，返回",
                                    onClick = onBack,
                                    modifier = Modifier.fillMaxWidth(),
                                    color = CardTeal
                                )
                            }
                        }
                    }

                    // AI-APP-FIX-103：自动建档会按识别结果批量新建物料档案（不可逆写操作），
                    // 提交前二次确认，防止误触生成错误档案。
                    if (showAutoCreateConfirm) {
                        AlertDialog(
                            onDismissRequest = { showAutoCreateConfirm = false },
                            title = { Text("确认自动建档") },
                            text = {
                                Text("将自动新建 $unmatchedCount 个物料档案，并生成入库草稿。确认继续？")
                            },
                            confirmButton = {
                                TextButton(onClick = {
                                    showAutoCreateConfirm = false
                                    viewModel.submitInboundDraft("采购入库", autoCreateMaterial = true)
                                }) { Text("确认生成") }
                            },
                            dismissButton = {
                                TextButton(onClick = { showAutoCreateConfirm = false }) { Text("取消") }
                            }
                        )
                    }
                }
            }

            Spacer(modifier = Modifier.height(12.dp))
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
fun ObjectRecognizeScreen(
    viewModel: AiViewModel,
    onBack: () -> Unit,
    /**
     * AI-APP-FIX-507：识别出匹配物料后的去向 CTA（跳查库存查该物料）。
     * 此前识别结果只能"看"，看完想查库存要手动抄编码换页输入。
     */
    onQueryStock: (String) -> Unit = {}
) {
    val uiState by viewModel.uiState.collectAsStateWithLifecycle()
    val context = LocalContext.current
    val coroutineScope = rememberCoroutineScope()

    // AI-APP-FIX-405：采集区统一由 AiCaptureScaffold 提供
    AiCaptureScaffold(
        title = "识物",
        accent = CardPink,
        onBack = onBack,
        error = uiState.error,
        onClearError = { viewModel.clearError() },
        imageContentDescription = "物料图片",
        onImageChanged = { viewModel.clearRecognizedMaterial() }
    ) { imageUri, _ ->
        if (imageUri == null && uiState.recognizedMaterial == null) {
            Spacer(modifier = Modifier.height(16.dp))
            WmsCard(modifier = Modifier.fillMaxWidth()) {
                WmsEmptyState(
                    icon = Icons.Outlined.CenterFocusWeak,
                    title = "拍物料实物或铭牌，智能识物",
                    subtitle = "自动提取型号、规格与特征，匹配仓库物料档案并直达实时库存",
                    accentColor = CardPink,
                    dashedBorder = true,
                    modifier = Modifier.fillMaxWidth()
                )
            }
        }
        if (imageUri != null) {
            // AI-APP-FIX-404：自绘主按钮 → WmsPrimaryButton
            WmsPrimaryButton(
                text = if (uiState.isLoading) "识别中..." else "开始识别",
                onClick = {
                    coroutineScope.launch {
                        viewModel.recognizeMaterial(uriToMultipart(imageUri, context, "image"))
                    }
                },
                modifier = Modifier.fillMaxWidth(),
                icon = Icons.Outlined.Search,
                color = CardPink,
                loading = uiState.isLoading
            )
            // AI-APP-FIX-507：识别可取消——识别动辄十几秒，拍错图不该干等
            if (uiState.isLoading) {
                Spacer(modifier = Modifier.height(8.dp))
                WmsOutlinedActionButton(
                    text = "取消识别",
                    onClick = { viewModel.cancelRecognition() },
                    modifier = Modifier.fillMaxWidth(),
                    color = CardPink
                )
            }
        }

            // Recognition results
            uiState.recognizedMaterial?.let { result ->
                Spacer(modifier = Modifier.height(12.dp))
                Text(
                    "识别结果",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold
                )
                Spacer(modifier = Modifier.height(10.dp))

                // Extracted info
                result.extracted?.let { extracted ->
                    if (extracted.code != null || extracted.name != null) {
                        Card(
                            modifier = Modifier.fillMaxWidth(),
                            shape = RoundedCornerShape(20.dp),
                            colors = CardDefaults.cardColors(
                                containerColor = CardPink.copy(alpha = 0.04f)
                            ),
                            elevation = CardDefaults.cardElevation(defaultElevation = 0.dp)
                        ) {
                            Column(modifier = Modifier.padding(20.dp)) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Icon(
                                        Icons.Outlined.AutoAwesome,
                                        null,
                                        tint = CardPink,
                                        modifier = Modifier.size(20.dp)
                                    )
                                    Spacer(modifier = Modifier.width(6.dp))
                                    Text(
                                        "AI 提取信息",
                                        style = MaterialTheme.typography.labelLarge,
                                        fontWeight = FontWeight.SemiBold,
                                        color = MaterialTheme.colorScheme.onSurface
                                    )
                                }
                                Spacer(modifier = Modifier.height(12.dp))
                                OcrResultRow("物料编码", extracted.code?.takeIf { it.isNotBlank() } ?: "未识别")
                                extracted.name?.let { OcrResultRow("物料名称", it) }
                                extracted.spec?.let { OcrResultRow("规格型号", it) }
                                extracted.description?.let { OcrResultRow("外观特征", it) }
                                extracted.quantity?.let { OcrResultRow("数量", "约 ${formatQuantity(it)}") }
                                extracted.confidence?.let {
                                    OcrResultRow("图像识别置信度", "${"%.0f".format(it * 100)}%")
                                }
                            }
                        }
                        Spacer(modifier = Modifier.height(12.dp))
                    }
                }

                // Matched materials
                if (!result.matches.isNullOrEmpty()) {
                    Text(
                        "匹配物料 (${result.matches.size} 项)",
                        style = MaterialTheme.typography.labelLarge,
                        fontWeight = FontWeight.SemiBold
                    )
                    Spacer(modifier = Modifier.height(10.dp))

                    result.matches.forEach { material ->
                        Card(
                            modifier = Modifier.fillMaxWidth(),
                            shape = RoundedCornerShape(16.dp),
                            elevation = CardDefaults.cardElevation(defaultElevation = 2.dp),
                            colors = CardDefaults.cardColors(containerColor = CardBackground)
                        ) {
                            Column(modifier = Modifier.padding(16.dp)) {
                                Row(
                                    modifier = Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                    verticalAlignment = Alignment.CenterVertically
                                ) {
                                    Text(
                                        material.code ?: "",
                                        fontWeight = FontWeight.Bold,
                                        color = Primary,
                                        fontSize = 16.sp,
                                        modifier = Modifier.weight(1f),
                                        fontFamily = FontFamily.Monospace,
                                        softWrap = true
                                    )
                                    val matchedStock = material.stock
                                    val stockAvailable = matchedStock != null && matchedStock > (material.minStock ?: 0.0)
                                    Surface(
                                        shape = RoundedCornerShape(20.dp),
                                        color = when {
                                            matchedStock == null -> MaterialTheme.colorScheme.surfaceVariant
                                            stockAvailable -> SuccessContainer
                                            else -> ErrorContainer
                                        }
                                    ) {
                                        Text(
                                            "库存: ${matchedStock?.let(::formatQuantity) ?: "未获取"}",
                                            modifier = Modifier.padding(horizontal = 12.dp, vertical = 4.dp),
                                            fontSize = 14.sp,
                                            fontWeight = FontWeight.Medium,
                                            color = when {
                                                matchedStock == null -> MaterialTheme.colorScheme.onSurfaceVariant
                                                stockAvailable -> Success
                                                else -> Error
                                            }
                                        )
                                    }
                                }
                                Text(
                                    material.name ?: "",
                                    style = MaterialTheme.typography.bodyMedium,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis
                                )
                                if (!material.spec.isNullOrBlank()) {
                                    Text(
                                        "规格: ${material.spec}",
                                        style = MaterialTheme.typography.bodySmall,
                                        color = OnSurfaceVariant
                                    )
                                }
                                Row(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .padding(top = 8.dp),
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                    verticalAlignment = Alignment.CenterVertically
                                ) {
                                    Text(
                                        "${material.unit ?: ""} · ${material.category ?: ""}",
                                        style = MaterialTheme.typography.bodySmall,
                                        color = OnSurfaceVariant
                                    )
                                    Text(
                                        material.price?.let { "¥${"%.2f".format(it)}" } ?: "未获取",
                                        style = MaterialTheme.typography.bodySmall,
                                        fontWeight = FontWeight.SemiBold,
                                        color = OnSurface
                                    )
                                }
                                // AI-APP-FIX-507：识别结果去向 CTA——一键跳查库存查该物料，
                                // 不再靠手抄编码换页输入。
                                if (!material.code.isNullOrBlank()) {
                                    TextButton(
                                        onClick = { onQueryStock(material.code) },
                                        modifier = Modifier.align(Alignment.End)
                                    ) {
                                        Text("查该物料库存", color = MaterialTheme.colorScheme.onSurface)
                                        Spacer(modifier = Modifier.width(2.dp))
                                        Icon(
                                            Icons.Outlined.ChevronRight,
                                            contentDescription = null,
                                            tint = CardPink,
                                            modifier = Modifier.size(16.dp)
                                        )
                                    }
                                }
                            }
                        }
                        Spacer(modifier = Modifier.height(8.dp))
                    }
                }

                result.reply?.let { reply ->
                    if (reply.isNotBlank()) {
                        Card(
                            modifier = Modifier.fillMaxWidth(),
                            shape = RoundedCornerShape(20.dp),
                            colors = CardDefaults.cardColors(
                                containerColor = InfoContainer.copy(alpha = 0.5f)
                            ),
                            elevation = CardDefaults.cardElevation(defaultElevation = 0.dp)
                        ) {
                            Column(modifier = Modifier.padding(16.dp)) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Icon(
                                        Icons.Outlined.Info,
                                        null,
                                        tint = Info,
                                        modifier = Modifier.size(18.dp)
                                    )
                                    Spacer(modifier = Modifier.width(6.dp))
                                    Text(
                                        "AI 识别详情",
                                        style = MaterialTheme.typography.labelLarge,
                                        fontWeight = FontWeight.SemiBold,
                                        color = Info
                                    )
                                }
                                Spacer(modifier = Modifier.height(8.dp))
                                Text(
                                    reply,
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = OnSurfaceVariant
                                )
                            }
                        }
                    }
                }
            }

            Spacer(modifier = Modifier.height(12.dp))
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun StocktakeRecognizeScreen(
    aiViewModel: AiViewModel,
    scanViewModel: ScanViewModel,
    onBack: () -> Unit
) {
    val uiState by aiViewModel.uiState.collectAsStateWithLifecycle()
    val scanState by scanViewModel.uiState.collectAsStateWithLifecycle()
    val context = LocalContext.current
    val coroutineScope = rememberCoroutineScope()
    // 盘点实际数量（默认取识别数量，可编辑）
    var countQty by remember { mutableStateOf("1") }
    var duplicateLine by remember { mutableStateOf<Pair<ScanLine, Double>?>(null) }
    var duplicateError by remember { mutableStateOf<String?>(null) }

    duplicateLine?.let { (line, previous) ->
        val sum = previous + line.quantity
        val unit = line.material_unit?.takeIf { it.isNotBlank() }?.let { " $it" }.orEmpty()
        AlertDialog(
            onDismissRequest = { duplicateLine = null; duplicateError = null },
            title = { Text("该物料已盘点") },
            text = {
                Column {
                    Text("${line.material_code}｜${line.material_name.orEmpty()}")
                    Text("原实盘：${formatQuantity(previous)}$unit；本次：${formatQuantity(line.quantity)}$unit")
                    Text(if (sum.isFinite()) "累加后 ${formatQuantity(sum)}$unit；替换后 ${formatQuantity(line.quantity)}$unit" else "累加数量过大，请重新核对")
                    duplicateError?.let { Text(it, color = MaterialTheme.colorScheme.error) }
                }
            },
            confirmButton = {
                Column {
                    TextButton(onClick = {
                        val current = scanViewModel.uiState.value.scanLines.singleOrNull {
                            it.material_code == line.material_code && it.location_code.orEmpty() == line.location_code.orEmpty()
                        }
                        val ok = current != null && current.quantity == previous && sum.isFinite() &&
                            scanViewModel.updateScanLineQuantity(current, sum, allowZero = true)
                        if (ok) { duplicateLine = null; onBack() }
                        else duplicateError = "清单已变化或数量无效，请重新核对"
                    }, modifier = Modifier.heightIn(min = 48.dp)) { Text("累加") }
                    TextButton(onClick = {
                        val current = scanViewModel.uiState.value.scanLines.singleOrNull {
                            it.material_code == line.material_code && it.location_code.orEmpty() == line.location_code.orEmpty()
                        }
                        val ok = current != null && current.quantity == previous &&
                            scanViewModel.updateScanLineQuantity(current, line.quantity, allowZero = true)
                        if (ok) { duplicateLine = null; onBack() }
                        else duplicateError = "清单已变化，请重新核对"
                    }, modifier = Modifier.heightIn(min = 48.dp)) { Text("替换为本次数量") }
                }
            },
            dismissButton = { TextButton(onClick = { duplicateLine = null; duplicateError = null },
                modifier = Modifier.heightIn(min = 48.dp)) { Text("取消") } }
        )
    }

    // 识别结果带出数量时作为默认盘点数量
    LaunchedEffect(uiState.recognizedMaterial) {
        val extractedQty = uiState.recognizedMaterial?.extracted?.quantity
        if (extractedQty != null && extractedQty > 0) {
            countQty = formatQuantity(extractedQty)
        }
    }

    // AI-APP-FIX-405：采集区统一由 AiCaptureScaffold 提供
    AiCaptureScaffold(
        title = "识物盘点",
        accent = CardPurple,
        onBack = onBack,
        error = uiState.error,
        onClearError = { aiViewModel.clearError() },
        imageContentDescription = "物料图片",
        onImageChanged = {
            countQty = "1"
            aiViewModel.clearRecognizedMaterial()
        },
        contextContent = {
            Card(modifier = Modifier.fillMaxWidth().padding(bottom = 12.dp),
                colors = CardDefaults.cardColors(containerColor = CardBackground), shape = RoundedCornerShape(12.dp)) {
                Column(Modifier.fillMaxWidth().padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text("盘点单：${scanState.selectedCheckOrder?.checkNo ?: "未选择"}", style = MaterialTheme.typography.bodyMedium)
                    Text("仓库：${scanState.selectedWarehouse?.name ?: scanState.selectedWarehouse?.code ?: "未选择"}", style = MaterialTheme.typography.bodyMedium)
                    Text("区域：${scanState.selectedLocation.ifBlank { "未选择" }}", style = MaterialTheme.typography.bodyMedium)
                }
            }
        }
    ) { imageUri, snackbarHostState ->
        if (imageUri == null && uiState.recognizedMaterial == null) {
            Spacer(modifier = Modifier.height(16.dp))
            WmsCard(modifier = Modifier.fillMaxWidth()) {
                WmsEmptyState(
                    icon = Icons.Outlined.AutoAwesome,
                    title = "拍实物识别物料，快速加入盘点",
                    subtitle = "拍照或选图识别匹配物料后，可直接确认数量加入当前盘点清单",
                    accentColor = CardPurple,
                    dashedBorder = true,
                    modifier = Modifier.fillMaxWidth()
                )
            }
        }
        if (imageUri != null) {
            // AI-APP-FIX-404：自绘主按钮 → WmsPrimaryButton
            WmsPrimaryButton(
                text = if (uiState.isLoading) "识别中..." else "开始识别",
                onClick = {
                    coroutineScope.launch {
                        aiViewModel.recognizeMaterial(uriToMultipart(imageUri, context, "image"))
                    }
                },
                modifier = Modifier.fillMaxWidth(),
                icon = Icons.Outlined.AutoAwesome,
                color = CardPurple,
                loading = uiState.isLoading
            )
            // AI-APP-FIX-507：识别可取消——识别动辄十几秒，拍错图不该干等
            if (uiState.isLoading) {
                Spacer(modifier = Modifier.height(8.dp))
                WmsOutlinedActionButton(
                    text = "取消识别",
                    onClick = { aiViewModel.cancelRecognition() },
                    modifier = Modifier.fillMaxWidth(),
                    color = CardPurple
                )
            }
        }

            // Recognition results
            uiState.recognizedMaterial?.let { result ->
                Spacer(modifier = Modifier.height(12.dp))
                Text(
                    "识别结果",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold
                )
                Spacer(modifier = Modifier.height(10.dp))

                // AI-APP-FIX-104 / BUG-2026-09-26-004：多候选匹配不再强制取 Top1——
                // AI Top1 选错就会把数量盘到错误物料上。多候选时必须用户点选确认，
                // 未选择时"添加到盘点清单"保持禁用。
                var selectedMatchCode by remember(result) { mutableStateOf<String?>(null) }
                val matches = result.matches.orEmpty()
                val materialCode = when {
                    matches.size > 1 -> selectedMatchCode
                    matches.size == 1 -> matches.first().code
                    else -> result.extracted?.code
                }
                val matched = matches.isNotEmpty()
                val selectionPending = matches.size > 1 && selectedMatchCode == null

                // Extracted info
                result.extracted?.let { extracted ->
                    if (extracted.code != null || extracted.name != null || extracted.spec != null) {
                        Card(
                            modifier = Modifier.fillMaxWidth(),
                            shape = RoundedCornerShape(20.dp),
                            colors = CardDefaults.cardColors(
                                containerColor = CardPurple.copy(alpha = 0.04f)
                            ),
                            elevation = CardDefaults.cardElevation(defaultElevation = 0.dp)
                        ) {
                            Column(modifier = Modifier.padding(20.dp)) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Icon(
                                        Icons.Outlined.AutoAwesome,
                                        null,
                                        tint = CardPurple,
                                        modifier = Modifier.size(20.dp)
                                    )
                                    Spacer(modifier = Modifier.width(6.dp))
                                    Text(
                                        "AI 提取信息",
                                        style = MaterialTheme.typography.labelLarge,
                                        fontWeight = FontWeight.SemiBold,
                                        color = MaterialTheme.colorScheme.onSurface
                                    )
                                }
                                Spacer(modifier = Modifier.height(12.dp))
                                extracted.code?.let { OcrResultRow("物料编码", it) }
                                extracted.name?.let { OcrResultRow("物料名称", it) }
                                extracted.spec?.let { OcrResultRow("规格型号", it) }
                                extracted.description?.let { OcrResultRow("外观特征", it) }
                                extracted.confidence?.let {
                                    OcrResultRow("置信度", "${"%.0f".format(it * 100)}%")
                                }
                            }
                        }
                        Spacer(modifier = Modifier.height(12.dp))
                    }
                }

                // AI-APP-FIX-104：多候选时渲染可点选列表，用户确认要盘点的物料。
                if (matches.size > 1) {
                    Text(
                        "找到 ${matches.size} 个候选物料，请人工选择",
                        style = MaterialTheme.typography.labelLarge,
                        fontWeight = FontWeight.SemiBold,
                        color = OnSurface
                    )
                    Spacer(modifier = Modifier.height(8.dp))
                    matches.forEach { material ->
                        val selected = material.code != null && material.code == selectedMatchCode
                        Card(
                            modifier = Modifier
                                .fillMaxWidth()
                                .clip(RoundedCornerShape(16.dp))
                                .selectable(selected = selected, enabled = material.code != null, role = Role.RadioButton,
                                    onClick = { selectedMatchCode = material.code }),
                            shape = RoundedCornerShape(16.dp),
                            border = if (selected) BorderStroke(2.dp, CardPurple) else null,
                            colors = CardDefaults.cardColors(
                                containerColor = if (selected) CardPurple.copy(alpha = 0.08f) else CardBackground
                            ),
                            elevation = CardDefaults.cardElevation(defaultElevation = if (selected) 0.dp else 2.dp)
                        ) {
                            Row(
                                modifier = Modifier.padding(14.dp),
                                verticalAlignment = Alignment.CenterVertically
                            ) {
                                Column(modifier = Modifier.weight(1f)) {
                                    Text(
                                        material.code ?: "",
                                        fontWeight = FontWeight.Bold,
                                        color = Primary,
                                        fontSize = 15.sp
                                    )
                                    Text(
                                        material.name ?: "",
                                        style = MaterialTheme.typography.bodyMedium
                                    )
                                    if (!material.spec.isNullOrBlank()) {
                                        Text(
                                            "规格: ${material.spec}",
                                            style = MaterialTheme.typography.bodySmall,
                                            color = OnSurfaceVariant
                                        )
                                    }
                                }
                                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                                    RadioButton(selected = selected, onClick = null)
                                    if (selected) Text("已人工选择", style = MaterialTheme.typography.bodyMedium)
                                }
                            }
                        }
                        Spacer(modifier = Modifier.height(8.dp))
                    }
                }

                // 匹配状态提示
                Card(
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(14.dp),
                    colors = CardDefaults.cardColors(
                        containerColor = when {
                            selectionPending -> WarningContainer.copy(alpha = 0.5f)
                            matched -> SuccessContainer.copy(alpha = 0.5f)
                            else -> ErrorContainer.copy(alpha = 0.5f)
                        }
                    ),
                    elevation = CardDefaults.cardElevation(defaultElevation = 0.dp)
                ) {
                    Row(
                        modifier = Modifier.padding(14.dp),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Icon(
                            if (matched && !selectionPending) Icons.Outlined.CheckCircle
                            else Icons.Outlined.Warning,
                            null,
                            tint = when {
                                selectionPending -> Warning
                                matched -> Success
                                else -> Error
                            },
                            modifier = Modifier.size(20.dp)
                        )
                        Spacer(modifier = Modifier.width(8.dp))
                        Text(
                            when {
                                selectionPending -> "存在多个候选物料，请先选择要盘点的物料"
                                matched -> "已匹配物料：${materialCode ?: ""} ${matches.firstOrNull { it.code == materialCode }?.name ?: ""}"
                                else -> "未匹配到建档物料，请确认编码后添加"
                            },
                            style = MaterialTheme.typography.bodySmall,
                            color = when {
                                selectionPending -> Warning
                                matched -> Success
                                else -> Error
                            },
                            fontWeight = FontWeight.Medium
                        )
                    }
                }

                // 数量输入
                Spacer(modifier = Modifier.height(16.dp))
                Text(
                    "盘点实际数量",
                    style = MaterialTheme.typography.labelLarge,
                    fontWeight = FontWeight.SemiBold,
                    color = OnSurface
                )
                Spacer(modifier = Modifier.height(8.dp))
                if (result.extracted?.quantity != null) {
                    Text("识别数量仅供参考，请人工核对实盘数量", style = MaterialTheme.typography.bodyMedium,
                        color = OnSurfaceVariant)
                }
                Row(
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    FilledIconButton(
                        onClick = {
                            countQty.toQtyOrNull(allowZero = true)?.let { current ->
                                val next = java.math.BigDecimal.valueOf(current).subtract(java.math.BigDecimal.ONE).toDouble()
                                if (next.isFinite() && next >= 0.0) countQty = formatQuantity(next)
                            }
                        },
                        modifier = Modifier
                            .padding(top = QuantityStepperButtonTopOffset)
                            .size(WmsDimens.TouchTargetMin),
                        shape = RoundedCornerShape(12.dp),
                        colors = IconButtonDefaults.filledIconButtonColors(
                            containerColor = CardPurple.copy(alpha = 0.1f)
                        )
                    ) {
                        Icon(
                            Icons.Outlined.Remove,
                            "减1",
                            tint = CardPurple,
                            modifier = Modifier.size(22.dp)
                        )
                    }
                    Spacer(modifier = Modifier.width(8.dp))
                    OutlinedTextField(
                        value = countQty,
                        onValueChange = { countQty = it },
                        label = { Text("数量") },
                        singleLine = true,
                        modifier = Modifier.weight(1f),
                        shape = RoundedCornerShape(12.dp),
                        // AI-APP-FIX-105：非法或负数量即时标红，配合添加按钮拦截提示。
                        isError = countQty.toQtyOrNull(allowZero = true) == null,
                        // AI-MOB-SCAN-UX-01：识物盘点的实盘数量同样弹数字键盘。
                        keyboardOptions = KeyboardOptions(
                            keyboardType = KeyboardType.Decimal,
                            imeAction = ImeAction.Done
                        ),
                        colors = OutlinedTextFieldDefaults.colors(
                            focusedBorderColor = CardPurple,
                            focusedLabelColor = CardPurple
                        )
                    )
                    Spacer(modifier = Modifier.width(8.dp))
                    FilledIconButton(
                        onClick = {
                            countQty.toQtyOrNull(allowZero = true)?.let { current ->
                                val next = java.math.BigDecimal.valueOf(current).add(java.math.BigDecimal.ONE).toDouble()
                                if (next.isFinite() && next != current) countQty = formatQuantity(next)
                            }
                        },
                        modifier = Modifier
                            .padding(top = QuantityStepperButtonTopOffset)
                            .size(WmsDimens.TouchTargetMin),
                        shape = RoundedCornerShape(12.dp),
                        colors = IconButtonDefaults.filledIconButtonColors(
                            containerColor = CardPurple
                        )
                    ) {
                        Icon(
                            Icons.Outlined.Add,
                            "加1",
                            tint = Color.White,
                            modifier = Modifier.size(22.dp)
                        )
                    }
                }

                // 添加到盘点清单（AI-APP-FIX-404：自绘主按钮 → WmsPrimaryButton）
                Spacer(modifier = Modifier.height(12.dp))
                WmsPrimaryButton(
                    text = "加入盘点清单",
                    onClick = {
                        val code = materialCode?.trim()
                        // AI-APP-FIX-105 / BUG-2026-09-26-001：非法数量必须拦截提示，
                        // 禁止 ?: 1.0 静默兜底（清空输入即按 1 盘入，现场无感知）。
                        // 注：自定义组件的命名参数 lambda 不支持参数名做 return 标签，
                        // 校验分支用 if/else 串联，不用 return@onClick 提前退出。
                        val qty = countQty.toQtyOrNull(allowZero = true)
                        if (code.isNullOrBlank()) {
                            coroutineScope.launch {
                                snackbarHostState.showSnackbar("无法识别物料编码，请重试或手动添加", duration = SnackbarDuration.Short)
                            }
                        } else if (qty == null) {
                            coroutineScope.launch {
                                snackbarHostState.showSnackbar("请输入大于或等于 0 的有效数量", duration = SnackbarDuration.Short)
                            }
                        } else {
                            val selected = matches.firstOrNull { it.code == code }
                            val line = ScanLine(material_code = code, quantity = qty,
                                location_code = scanViewModel.uiState.value.selectedLocation.ifBlank { null },
                                material_name = selected?.name, material_spec = selected?.spec,
                                material_brand = selected?.brand, material_unit = selected?.unit)
                            coroutineScope.launch {
                                val warning = scanViewModel.checkScanInput(code, scanState.selectedCheckOrder?.id)
                                val previous = scanViewModel.existingLineQuantity(code, line.location_code)
                                if (warning != null && warning != MATERIAL_PENDING) {
                                    snackbarHostState.showSnackbar(warning)
                                } else if (previous != null) {
                                    duplicateError = null
                                    duplicateLine = line to previous
                                } else if (scanViewModel.addScanLine(line)) {
                                    onBack()
                                } else {
                                    snackbarHostState.showSnackbar(scanViewModel.uiState.value.error ?: "未能加入清单，请核对后重试")
                                }
                            }
                        }
                    },
                    modifier = Modifier.fillMaxWidth(),
                    icon = Icons.Outlined.AddCircle,
                    color = CardPurple,
                    // 多候选未选择时 materialCode == null，按钮自然禁用（状态卡同步提示先选择）。
                    enabled = materialCode != null && !scanState.isLoading &&
                        scanState.pendingSubmissionId == null && scanState.stocktakeIdentityError == null
                )
                Text("加入清单后仍需提交盘点", style = MaterialTheme.typography.bodyMedium, color = OnSurfaceVariant)
                WmsOutlinedActionButton("返回盘点", onClick = onBack, modifier = Modifier.fillMaxWidth(), color = CardPurple)
            }

            Spacer(modifier = Modifier.height(12.dp))
    }
}

@Composable
private fun OcrResultRow(label: String, value: String) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(vertical = 5.dp),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically
    ) {
        Text(
            label,
            style = MaterialTheme.typography.bodyMedium,
            color = OnSurfaceVariant
        )
        Text(
            value,
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = FontWeight.SemiBold,
            color = OnSurface,
            textAlign = TextAlign.End,
            modifier = Modifier.widthIn(max = 200.dp)
        )
    }
}

/**
 * FEATURE-2026-10-08-EXCEL：打开导出的 Excel 文件（FileProvider + 系统打开方式）。
 */
private fun openExportedExcel(context: android.content.Context, path: String) {
    try {
        val file = java.io.File(path)
        if (!file.exists()) {
            android.widget.Toast.makeText(context, "文件不存在或已被清理", android.widget.Toast.LENGTH_SHORT).show()
            return
        }
        val uri = FileProvider.getUriForFile(
            context, "${context.packageName}.fileprovider", file
        )
        val intent = Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(uri, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        context.startActivity(Intent.createChooser(intent, "打开单据 Excel"))
    } catch (e: Exception) {
        android.widget.Toast.makeText(context, "打开失败：${e.message}", android.widget.Toast.LENGTH_SHORT).show()
    }
}

fun docTypeLabel(type: String?): String = when (type) {
    "in_order" -> "入库单 / 送货单"
    "out_order" -> "出库单 / 领料单"
    "transfer" -> "调拨单"
    "check" -> "盘点单"
    "wechat" -> "微信通知"
    else -> type ?: "未知"
}

internal suspend fun uriToMultipart(
    uri: android.net.Uri,
    context: android.content.Context,
    partName: String
): MultipartBody.Part = withContext(Dispatchers.IO) {
    val bytes = context.contentResolver.openInputStream(uri)?.use { it.readBytes() }
        ?: throw IllegalStateException("无法读取图片")

    val compressed = if (bytes.size > 2 * 1024 * 1024) {
        // AI-APP-FIX-102：先 inJustDecodeBounds 读尺寸，再按 inSampleSize（2 的幂）降采样
        // 解码。原写法 decodeByteArray 全尺寸解码，FIX-101 后拍照可达数十 MP
        // （全尺寸 Bitmap 数百 MB），有直接 OOM 风险。
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
        if (bounds.outWidth <= 0 || bounds.outHeight <= 0) {
            // 尺寸无法解析（异常格式）：不重编码，原样上传交由服务端处理。
            bytes
        } else {
            val maxDim = 1920
            var sample = 1
            while (maxOf(bounds.outWidth, bounds.outHeight) / (sample * 2) >= maxDim) {
                sample *= 2
            }
            val decodeOpts = BitmapFactory.Options().apply { inSampleSize = sample }
            val bitmap = BitmapFactory.decodeByteArray(bytes, 0, bytes.size, decodeOpts)
                ?: throw IllegalStateException("图片解码失败")
            val bos = ByteArrayOutputStream()
            bitmap.compress(Bitmap.CompressFormat.JPEG, 85, bos)
            bos.toByteArray()
        }
    } else bytes

    val requestBody = compressed.toRequestBody("image/jpeg".toMediaTypeOrNull())
    MultipartBody.Part.createFormData(partName, "image_${System.currentTimeMillis()}.jpg", requestBody)
}
