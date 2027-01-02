package com.factory.wms.ui.screens

import com.factory.wms.ui.components.WmsCard
import com.factory.wms.ui.components.stableOccurrenceKey
import com.factory.wms.ui.theme.readableOn
import androidx.compose.ui.graphics.compositeOver
import com.factory.wms.data.model.StockLedgerSummary
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.sizeIn
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowDownward
import androidx.compose.material.icons.filled.ArrowUpward
import androidx.compose.material.icons.filled.ChevronLeft
import androidx.compose.material.icons.filled.ChevronRight
import androidx.compose.material.icons.automirrored.outlined.MenuBook
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.IconButtonDefaults
import androidx.compose.material3.LocalTextStyle
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarDuration
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.factory.wms.data.model.MaterialDto
import com.factory.wms.data.model.StockLedgerItem
import com.factory.wms.ui.components.WarehouseSelector
import com.factory.wms.ui.components.WmsEmptyState
import com.factory.wms.ui.components.WmsErrorState
import com.factory.wms.ui.components.WmsListSkeleton
import com.factory.wms.ui.components.WmsPullToRefreshBox
import com.factory.wms.ui.components.WmsTopBar
import com.factory.wms.ui.util.formatQty
import com.factory.wms.ui.util.quantityDisplayText
import com.factory.wms.ui.theme.Background
import com.factory.wms.ui.theme.BorderSoft
import com.factory.wms.ui.theme.CardBackground
import com.factory.wms.ui.theme.Error
import com.factory.wms.ui.theme.OnSurface
import com.factory.wms.ui.theme.OnSurfaceVariant
import com.factory.wms.ui.theme.Primary
import com.factory.wms.ui.theme.PrimaryContainer
import com.factory.wms.ui.theme.Success
import com.factory.wms.ui.theme.SurfaceVariant
import com.factory.wms.ui.theme.Warning
import com.factory.wms.ui.viewmodel.report.InOutDetailDateLogic
import com.factory.wms.ui.viewmodel.report.StockLedgerRangeLogic
import com.factory.wms.ui.viewmodel.report.StockLedgerReportViewModel
import androidx.compose.ui.semantics.Role
import java.util.Calendar
/**
 * 库存台账页（AI-MOB-LDG-F01）。
 * 服务端：GET /api/mobile/report/stock_ledger（只读，零写操作）。
 *
 * 按仓库（必填，AGENTS.md §二）+ 单一物料（必填，与电脑端库存台账同口径，
 * AI-OS-LD-001）查看库存流水账：期初结存 → 逐笔入/出 → 行级结存 → 期末结存。
 * 默认全部流水（用户决策口径：start_date 缺省 = 从建账起算），可翻日期收窄范围；
 * 汇总卡基于过滤后全集、与分页解耦（R1）；滚动到底自动翻页。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun StockLedgerReportScreen(
    viewModel: StockLedgerReportViewModel,
    onBack: () -> Unit
) {
    val uiState by viewModel.uiState.collectAsStateWithLifecycle()
    val snackbarHostState = remember { SnackbarHostState() }
    val listState = rememberLazyListState()
    var showMaterialPicker by remember { mutableStateOf(false) }
    // BUG-2026-08-24-006 模式：进入页面才加载（ViewModel 在 App 启动时即被创建）；
    // 只预载仓库列表——物料未选定前不发起台账查询（单一物料口径）。
    LaunchedEffect(Unit) {
        viewModel.loadWarehouses()
    }
    LaunchedEffect(uiState.error) {
        uiState.error?.let {
            // AI-APP-FIX-201：此处只剩"带数据刷新/翻页失败"的瞬态错误（首屏失败
            // 走 loadError 全屏错误态），Snackbar 加长避免现场没看清就消失。
            snackbarHostState.showSnackbar(it, duration = SnackbarDuration.Long)
            viewModel.clearError()
        }
    }
    // 滚动接近底部（倒数第 3 行进入可视区）自动翻页
    val recordCount = uiState.items.size
    val shouldLoadMore by remember(recordCount) {
        derivedStateOf {
            val lastVisible = listState.layoutInfo.visibleItemsInfo.lastOrNull()?.index ?: -1
            // 筛选项占第 0 项，明细从第 1 项开始。
            recordCount > 0 && lastVisible >= maxOf(1, recordCount - 2)
        }
    }
    LaunchedEffect(shouldLoadMore, recordCount, uiState.hasMore, uiState.isLoading) {
        if (shouldLoadMore && uiState.hasMore && uiState.queried && !uiState.isLoading) {
            viewModel.loadMore()
        }
    }
    Scaffold(
        snackbarHost = { SnackbarHost(snackbarHostState) },
        containerColor = Background,
        topBar = {
            // AI-APP-FIX-401：自绘 TopAppBar → 统一 WmsTopBar（含状态栏图标处理）
            WmsTopBar(
                title = "库存台账",
                onBack = onBack
            )
        }
    ) { padding ->
        WmsPullToRefreshBox(
            isRefreshing = uiState.isLoading && uiState.items.isNotEmpty(),
            onRefresh = { viewModel.refreshWithWarehouses() },
            modifier = Modifier.padding(padding).imePadding().fillMaxSize()
        ) {
            LazyColumn(
                state = listState,
                modifier = Modifier.fillMaxSize(),
                contentPadding = PaddingValues(bottom = 16.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp)
            ) {
                item(key = "filters") {
                    Column(modifier = Modifier.fillMaxWidth()) {
                        // ── 仓库选择（必填，只列真实仓库；与出入库明细/库存日报同模式）──
                        WarehouseSelector(
                            currentLabel = null,
                            warehouses = uiState.warehouses,
                            selectedId = uiState.selectedWarehouseId,
                            onSelect = { viewModel.selectWarehouse(it) },
                            showDefaultWarehouse = false,
                            allowAll = false,
                            modifier = Modifier.padding(horizontal = 16.dp, vertical = 4.dp)
                        )
                        // ── 物料选择卡（台账按单一物料查询，AI-OS-LD-001 口径）──
                        Card(
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(horizontal = 16.dp, vertical = 8.dp)
                                .clickable(role = Role.Button, onClickLabel = "选择物料") { showMaterialPicker = true },
                            shape = RoundedCornerShape(14.dp),
                            border = BorderStroke(1.dp, BorderSoft),
                            colors = CardDefaults.cardColors(
                                containerColor = MaterialTheme.colorScheme.surface
                            ),
                            elevation = CardDefaults.cardElevation(defaultElevation = 1.dp)
                        ) {
                            Row(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .padding(horizontal = 14.dp, vertical = 12.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.SpaceBetween
                            ) {
                                Column(modifier = Modifier.weight(1f)) {
                                    val m = uiState.selectedMaterial
                                    if (m == null) {
                                        Text(
                                            "请先选择物料",
                                            fontWeight = FontWeight.SemiBold,
                                            fontSize = 15.sp,
                                            color = Primary
                                        )
                                    } else {
                                        Text(
                                            "${m.name.orEmpty()}（${m.code.orEmpty()}）",
                                            fontWeight = FontWeight.SemiBold,
                                            fontSize = 15.sp,
                                            softWrap = true
                                        )
                                        val sub = listOfNotNull(
                                            m.spec?.takeIf { it.isNotBlank() },
                                            uiState.material?.warehouseStock?.let {
                                                "本仓结存 " + formatQty(it)
                                            }
                                        ).joinToString(" · ")
                                        if (sub.isNotBlank()) {
                                            Text(
                                                sub,
                                                style = MaterialTheme.typography.bodySmall,
                                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                                softWrap = true
                                            )
                                        }
                                    }
                                }
                                if (uiState.selectedMaterial != null) {
                                    TextButton(onClick = { viewModel.clearMaterial() }, modifier = Modifier.heightIn(min = 48.dp)) {
                                        Text("换物料", fontSize = 14.sp)
                                    }
                                } else {
                                    Box(
                                        modifier = Modifier
                                            .size(36.dp)
                                            .clip(RoundedCornerShape(10.dp))
                                            .background(PrimaryContainer),
                                        contentAlignment = Alignment.Center
                                    ) {
                                        Icon(Icons.Outlined.Search, "选择物料", tint = Primary.readableOn(PrimaryContainer), modifier = Modifier.size(20.dp))
                                    }
                                }
                            }
                        }
                        // ── 日期范围（默认全部流水；开始空白=全部，结束空白=今天）──
                        val todayStr = InOutDetailDateLogic.today()
                        val context = LocalContext.current
                        // AI-MOB-LDG-F02：除「±1 天翻」外，点日期文本弹系统日期选择器自由选某天。
                        // 用系统 android.app.DatePickerDialog（日历视图），不改动 OpeningStock 自绘选择器；
                        // 选定后经 ViewModel.setStartDate/setEndDate 钳制生效（防 start>end / end>今天 400）。
                        val openLedgerDatePicker: (Boolean) -> Unit = { isStart ->
                            val current = if (isStart) uiState.startDate.ifBlank { todayStr } else uiState.endDate.ifBlank { todayStr }
                            val cal = Calendar.getInstance()
                            try {
                                val p = current.split("-")
                                if (p.size == 3) cal.set(p[0].toInt(), p[1].toInt() - 1, p[2].toInt())
                            } catch (_: Exception) { }
                            android.app.DatePickerDialog(
                                context,
                                { _, y, m, d ->
                                    val picked = "%04d-%02d-%02d".format(y, m + 1, d)
                                    if (isStart) viewModel.setStartDate(picked) else viewModel.setEndDate(picked)
                                },
                                cal.get(Calendar.YEAR), cal.get(Calendar.MONTH), cal.get(Calendar.DAY_OF_MONTH)
                            ).show()
                        }
                        Card(
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(horizontal = 16.dp),
                            shape = RoundedCornerShape(14.dp),
                            border = BorderStroke(1.dp, BorderSoft),
                            colors = CardDefaults.cardColors(
                                containerColor = MaterialTheme.colorScheme.surface
                            ),
                            elevation = CardDefaults.cardElevation(defaultElevation = 1.dp)
                        ) {
                            Column(modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
                                LedgerDateNavRow(
                                    label = "开始",
                                    date = StockLedgerRangeLogic.displayStart(uiState.startDate),
                                    onPrev = { viewModel.shiftStartDay(-1) },
                                    onNext = { viewModel.shiftStartDay(1) },
                                    nextEnabled = uiState.startDate.isNotBlank() &&
                                        uiState.startDate < StockLedgerRangeLogic.displayEnd(uiState.endDate, todayStr),
                                    onDateClick = { openLedgerDatePicker(true) },
                                    trailing = {
                                        TextButton(onClick = { viewModel.resetAllDates() }, modifier = Modifier.heightIn(min = 48.dp)) {
                                            Text("全部流水", fontSize = 14.sp)
                                        }
                                    }
                                )
                                LedgerDateNavRow(
                                    label = "结束",
                                    date = StockLedgerRangeLogic.displayEnd(uiState.endDate, todayStr),
                                    onPrev = { viewModel.shiftEndDay(-1) },
                                    onNext = { viewModel.shiftEndDay(1) },
                                    // 结束日期后翻不能越过今天
                                    nextEnabled = StockLedgerRangeLogic.displayEnd(uiState.endDate, todayStr) < todayStr,
                                    onDateClick = { openLedgerDatePicker(false) }
                                )
                            }
                        }
                        Spacer(modifier = Modifier.height(8.dp))
                        // ── 汇总卡（期初/入/出/期末，基于过滤后全集，不随分页缩小，R1）──
                        uiState.summary?.let { summary ->
                            Card(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .padding(horizontal = 16.dp),
                                shape = RoundedCornerShape(14.dp),
                                colors = CardDefaults.cardColors(
                                    containerColor = Primary.copy(alpha = 0.08f).compositeOver(MaterialTheme.colorScheme.background)
                                ),
                                elevation = CardDefaults.cardElevation(defaultElevation = 0.dp)
                            ) {
                                LedgerSummaryContent(summary)
                            }
                            if (uiState.truncated) {
                                Text(
                                    "流水过多，结果已被服务端截断，请缩小日期范围",
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .padding(horizontal = 20.dp, vertical = 4.dp),
                                    style = MaterialTheme.typography.bodySmall,
                                    color = Warning
                                )
                            }
                        }
                    }
                }
                when {
                    // AI-APP-FIX-202：首屏（列表为空）转圈 → 骨架列表
                    uiState.isLoading && uiState.items.isEmpty() -> item {
                        WmsListSkeleton(modifier = Modifier.fillMaxWidth())
                    }
                    // 首屏查询失败时在筛选区下方显示重试入口。
                    uiState.warehouseError != null || (uiState.loadError != null && uiState.items.isEmpty()) -> item {
                        WmsErrorState(
                            title = "加载失败",
                            subtitle = uiState.warehouseError ?: uiState.loadError ?: "请检查网络后重试",
                            modifier = Modifier.fillMaxWidth(),
                            onRetry = { viewModel.refreshWithWarehouses() }
                        )
                    }
                    uiState.selectedMaterial != null && uiState.queried && uiState.items.isEmpty() -> item {
                        WmsEmptyState(
                            icon = Icons.AutoMirrored.Outlined.MenuBook,
                            title = "该范围内无库存流水",
                            compact = true,
                            modifier = Modifier.fillMaxWidth()
                        )
                    }
                    uiState.queried -> {
                        itemsIndexed(
                            uiState.items,
                            key = { index, _ ->
                                uiState.items.stableOccurrenceKey(index) {
                                    "${it.date}|${it.referenceNo.orEmpty()}|${it.referenceType.orEmpty()}|${it.inQuantity}|${it.outQuantity}"
                                }
                            }
                        ) { _, item ->
                            Box(Modifier.padding(horizontal = 16.dp)) {
                                StockLedgerItemRow(item, uiState.locationManagementEnabled)
                            }
                        }
                        if (uiState.isLoadingMore) {
                            item {
                                Row(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .padding(vertical = 8.dp),
                                    horizontalArrangement = Arrangement.Center
                                ) {
                                    CircularProgressIndicator(
                                        modifier = Modifier.width(24.dp).height(24.dp),
                                        strokeWidth = 2.dp
                                    )
                                }
                            }
                        } else if (!uiState.hasMore && uiState.items.isNotEmpty()) {
                            item {
                                Text(
                                    "已加载全部 ${uiState.items.size} 条",
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .padding(vertical = 8.dp),
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    textAlign = TextAlign.Center
                                )
                            }
                        }
                    }
                }
            }
        }
    }
    // ── 物料搜索对话框（走既有 /api/material/search，点选即查询台账）──
    if (showMaterialPicker) {
        AlertDialog(
            onDismissRequest = { showMaterialPicker = false },
            title = { Text("选择物料") },
            text = {
                Column(modifier = Modifier.fillMaxWidth()) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp)
                    ) {
                        OutlinedTextField(
                            value = uiState.materialKeyword,
                            onValueChange = { viewModel.updateMaterialKeyword(it) },
                            modifier = Modifier.weight(1f),
                            placeholder = { Text("编码 / 名称 / 规格 / 品牌") },
                            singleLine = true,
                            shape = RoundedCornerShape(12.dp)
                        )
                        IconButton(onClick = { viewModel.searchMaterials() }, modifier = Modifier.sizeIn(minWidth = 48.dp, minHeight = 48.dp)) {
                            Icon(Icons.Outlined.Search, "搜索", tint = Primary)
                        }
                    }
                    Spacer(modifier = Modifier.height(8.dp))
                    when {
                        uiState.materialSearching -> {
                            Row(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .padding(vertical = 16.dp),
                                horizontalArrangement = Arrangement.Center
                            ) {
                                CircularProgressIndicator(
                                    modifier = Modifier.width(24.dp).height(24.dp),
                                    strokeWidth = 2.dp
                                )
                            }
                        }
                        uiState.materialSuggestions.isEmpty() -> {
                            Text(
                                "输入关键词搜索物料",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.padding(vertical = 8.dp)
                            )
                        }
                        else -> {
                            LazyColumn(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .heightIn(max = 360.dp)
                            ) {
                                uiState.truncatedMaterialTotal?.let { total ->
                                    item { MaterialSearchLimitHint(total, uiState.materialSuggestions.size) }
                                }
                                items(
                                    uiState.materialSuggestions,
                                    key = { it.id ?: it.code.hashCode() }
                                ) { candidate ->
                                    MaterialCandidateRow(candidate) {
                                        showMaterialPicker = false
                                        viewModel.selectMaterial(candidate)
                                    }
                                }
                            }
                        }
                    }
                }
            },
            confirmButton = {
                TextButton(onClick = { showMaterialPicker = false }) {
                    Text("关闭")
                }
            }
        )
    }
}

@Composable
private fun MaterialCandidateRow(material: MaterialDto, onClick: () -> Unit) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clickable(role = Role.Button, onClickLabel = "选择物料 ${material.code.orEmpty()}") { onClick() }
            .padding(vertical = 10.dp, horizontal = 4.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(
                "${material.name.orEmpty()}（${material.code.orEmpty()}）",
                fontWeight = FontWeight.SemiBold,
                fontSize = 14.sp,
                softWrap = true
            )
            val sub = listOfNotNull(
                material.spec?.takeIf { it.isNotBlank() },
                material.brand?.takeIf { it.isNotBlank() }
            ).joinToString(" · ")
            if (sub.isNotBlank()) {
                Text(
                    sub,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    softWrap = true
                )
            }
        }
    }
}

@Composable
private fun LedgerDateNavRow(
    label: String,
    date: String,
    onPrev: () -> Unit,
    onNext: () -> Unit,
    nextEnabled: Boolean,
    onDateClick: () -> Unit,
    trailing: (@Composable () -> Unit)? = null
) {
    val navArrowColors = IconButtonDefaults.iconButtonColors(
        containerColor = SurfaceVariant.copy(alpha = 0.72f),
        contentColor = OnSurface,
        disabledContainerColor = SurfaceVariant.copy(alpha = 0.42f),
        disabledContentColor = OnSurfaceVariant.copy(alpha = 0.35f)
    )
    val dateChipBg = PrimaryContainer.copy(alpha = 0.55f).compositeOver(CardBackground)
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 10.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween
    ) {
        IconButton(
            onClick = onPrev,
            modifier = Modifier.sizeIn(minWidth = 48.dp, minHeight = 48.dp),
            colors = navArrowColors
        ) {
            // 注意：必须用 ${label}——"$label前一天" 会被 Kotlin 解析成
            // 标识符 `label前一天`（中文是合法标识符字符）→ 编译期 Unresolved reference。
            Icon(Icons.Filled.ChevronLeft, "${label}前一天")
        }
        // 日期文本可点（onDateClick 弹日期选择器）；柔和胶囊底与上下留白避免顶边挤压。
        Column(
            horizontalAlignment = Alignment.CenterHorizontally,
            modifier = Modifier.weight(1f).padding(horizontal = 6.dp)
        ) {
            Box(
                modifier = Modifier
                    .clip(RoundedCornerShape(10.dp))
                    .background(dateChipBg)
                    .clickable(role = Role.Button, onClickLabel = "选择日期") { onDateClick() }
                    .heightIn(min = 48.dp)
                    .padding(horizontal = 14.dp),
                contentAlignment = Alignment.Center
            ) {
                Text(
                    date,
                    fontWeight = FontWeight.Bold,
                    fontSize = 16.sp,
                    maxLines = 1,
                    softWrap = false,
                    color = Primary.readableOn(dateChipBg)
                )
            }
            Spacer(Modifier.height(4.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    "${label}日期",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
                trailing?.invoke()
            }
        }
        IconButton(
            onClick = onNext,
            enabled = nextEnabled,
            modifier = Modifier.sizeIn(minWidth = 48.dp, minHeight = 48.dp),
            colors = navArrowColors
        ) {
            Icon(Icons.Filled.ChevronRight, "${label}后一天")
        }
    }
}

@Composable
private fun LedgerSummaryCell(
    label: String,
    value: String,
    valueColor: androidx.compose.ui.graphics.Color = Primary,
    modifier: Modifier = Modifier
) {
    Column(modifier = modifier, horizontalAlignment = Alignment.CenterHorizontally) {
        Text(
            quantityDisplayText(value),
            modifier = Modifier.fillMaxWidth(),
            softWrap = true,
            textAlign = TextAlign.Center,
            fontWeight = FontWeight.Bold,
            fontSize = 16.sp,
            style = MaterialTheme.typography.titleMedium.copy(fontFeatureSettings = "tnum"),
            color = valueColor.readableOn(Primary.copy(alpha = 0.08f).compositeOver(MaterialTheme.colorScheme.background))
        )
        Text(
            label,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant
        )
    }
}

internal data class StockLedgerMovementDisplay(
    val text: String,
    val directionDescription: String,
    val isActualOutbound: Boolean,
    val isCorrection: Boolean,
    val showArrow: Boolean
)

internal fun stockLedgerMovementDisplay(item: StockLedgerItem): StockLedgerMovementDisplay {
    val openQty = item.openingQuantity ?: 0.0
    if (item.isOpening == true && kotlin.math.abs(openQty) > 0.0) {
        val sign = if (openQty < 0) "-" else "+"
        return StockLedgerMovementDisplay(
            text = sign + formatQty(kotlin.math.abs(openQty)),
            directionDescription = "期初建账",
            isActualOutbound = openQty < 0,
            isCorrection = false,
            showArrow = false
        )
    }
    return when {
        item.inQuantity < 0 -> StockLedgerMovementDisplay(
            text = "-" + formatQty(kotlin.math.abs(item.inQuantity)),
            directionDescription = "入库更正",
            isActualOutbound = false,
            isCorrection = true,
            showArrow = false
        )
        item.outQuantity < 0 -> StockLedgerMovementDisplay(
            text = "+" + formatQty(kotlin.math.abs(item.outQuantity)),
            directionDescription = "出库更正",
            isActualOutbound = false,
            isCorrection = true,
            showArrow = false
        )
        item.inQuantity > 0 && item.outQuantity <= 0 -> StockLedgerMovementDisplay(
            text = "+" + formatQty(item.inQuantity),
            directionDescription = "入库方向",
            isActualOutbound = false,
            isCorrection = false,
            showArrow = true
        )
        item.outQuantity > 0 && item.inQuantity <= 0 -> StockLedgerMovementDisplay(
            text = "-" + formatQty(item.outQuantity),
            directionDescription = "出库方向",
            isActualOutbound = true,
            isCorrection = false,
            showArrow = true
        )
        else -> StockLedgerMovementDisplay(
            text = "—",
            directionDescription = "无变动",
            isActualOutbound = false,
            isCorrection = false,
            showArrow = false
        )
    }
}

internal fun stockLedgerReferenceLabel(
    item: StockLedgerItem,
    movement: StockLedgerMovementDisplay = stockLedgerMovementDisplay(item)
): String {
    val rawType = item.referenceType?.takeIf { it.isNotBlank() }
    val typeWithTag = when {
        movement.isCorrection && rawType != null && !rawType.contains("更正") ->
            "$rawType（${movement.directionDescription}）"
        movement.isCorrection && rawType == null ->
            movement.directionDescription
        else -> rawType
    }
    return listOfNotNull(
        typeWithTag,
        item.referenceNo?.takeIf { it.isNotBlank() }
    ).joinToString(" · ").ifBlank { "库存流水" }
}

@Composable
internal fun StockLedgerItemRow(item: StockLedgerItem, locationEnabled: Boolean = false) {
    val movement = stockLedgerMovementDisplay(item)
    WmsCard(modifier = Modifier.fillMaxWidth(), contentPadding = PaddingValues(horizontal = 14.dp, vertical = 10.dp)) {
        Column(
            modifier = Modifier
                .fillMaxWidth(),
            verticalArrangement = Arrangement.spacedBy(6.dp)
        ) {
            Column(modifier = Modifier.fillMaxWidth()) {
                // 单据类型 + 单号（台账溯源主信息）
                Row(verticalAlignment = Alignment.CenterVertically) {
                    if (movement.showArrow) {
                        Icon(
                            imageVector = if (movement.isActualOutbound) Icons.Filled.ArrowUpward else Icons.Filled.ArrowDownward,
                            contentDescription = movement.directionDescription,
                            modifier = Modifier.size(18.dp),
                            tint = if (movement.isActualOutbound) Error else Success
                        )
                        Spacer(Modifier.width(4.dp))
                    }
                    Text(
                        stockLedgerReferenceLabel(item, movement),
                        modifier = Modifier.weight(1f),
                        fontWeight = FontWeight.SemiBold,
                        fontSize = 16.sp,
                        softWrap = true
                    )
                }
                item.contractNo?.takeIf { it.isNotBlank() }?.let { Text("合同编号 $it") }
                item.projectName?.takeIf { it.isNotBlank() }?.let { Text("工程名称 $it") }
                item.traceText?.takeIf { it.isNotBlank() }?.let {
                    Text(it, style = MaterialTheme.typography.bodySmall)
                }
                // 日期 + 操作人 + 库位 + 备注（可空字段逐项判空拼接）
                val meta = listOfNotNull(
                    item.date?.takeIf { it.isNotBlank() },
                    item.operator?.takeIf { it.isNotBlank() },
                    item.location?.takeIf { locationEnabled && it.isNotBlank() }?.let { "库位 $it" },
                    item.remark?.takeIf { it.isNotBlank() }
                ).joinToString(" · ")
                if (meta.isNotBlank()) {
                    Text(
                        meta,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        softWrap = true
                    )
                }
            }
            // 入/出量 + 行后结存（台账核心：running balance）
            // 数量使用完整行，保留全部数字、单位与正负号，并支持系统大字体。
            Column(modifier = Modifier.fillMaxWidth(), horizontalAlignment = Alignment.End) {
                Text(
                    quantityDisplayText(movement.text),
                    fontWeight = FontWeight.Bold,
                    fontSize = 16.sp,
                    style = LocalTextStyle.current.copy(fontFeatureSettings = "tnum"),
                    modifier = Modifier.fillMaxWidth(),
                    textAlign = TextAlign.End,
                    softWrap = true,
                    color = when {
                        movement.isActualOutbound -> Error
                        movement.isCorrection -> MaterialTheme.colorScheme.tertiary
                        else -> Success
                    }
                )
                Text(
                    quantityDisplayText("结存 " + formatQty(item.balanceQuantity)),
                    style = MaterialTheme.typography.titleMedium.copy(fontFeatureSettings = "tnum"),
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.fillMaxWidth(),
                    textAlign = TextAlign.End,
                    softWrap = true,
                    color = MaterialTheme.colorScheme.onSurface
                )
            }
        }
    }
}

@Composable
internal fun LedgerSummaryContent(summary: StockLedgerSummary) {
    Column(
        modifier = Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp)
    ) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            LedgerSummaryCell("期初", formatQty(summary.openingBalance), modifier = Modifier.weight(1f))
            LedgerSummaryCell("入库", formatQty(summary.totalInQuantity), Success, modifier = Modifier.weight(1f))
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            LedgerSummaryCell("出库", formatQty(summary.totalOutQuantity), Error, modifier = Modifier.weight(1f))
            LedgerSummaryCell("期末结存", formatQty(summary.endingBalance), Primary, modifier = Modifier.weight(1f))
        }
    }
}
