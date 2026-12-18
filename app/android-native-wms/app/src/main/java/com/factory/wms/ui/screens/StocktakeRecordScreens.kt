package com.factory.wms.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import com.factory.wms.ui.components.stableOccurrenceKey
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.sizeIn
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.ChevronRight
import androidx.compose.material.icons.filled.History
import androidx.compose.material.icons.filled.Info
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarDuration
import androidx.compose.material3.Surface
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.material3.OutlinedTextField
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.compositeOver
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.factory.wms.data.model.StocktakeRecordDetailData
import com.factory.wms.data.model.StocktakeRecordDetailItemDto
import com.factory.wms.data.model.StocktakeRecordDto
import com.factory.wms.ui.components.WmsEmptyState
import com.factory.wms.ui.components.WmsErrorState
import com.factory.wms.ui.components.WmsListSkeleton
import com.factory.wms.ui.components.WmsPillBadge
import com.factory.wms.ui.components.WmsPullToRefreshBox
import com.factory.wms.ui.components.WmsTopBar
import com.factory.wms.ui.components.wmsFilterChipBorder
import com.factory.wms.ui.components.wmsFilterChipColors
import com.factory.wms.ui.util.formatQty
import com.factory.wms.ui.util.quantityDisplayText
import com.factory.wms.ui.theme.readableOn
import com.factory.wms.ui.theme.WmsDimens
import com.factory.wms.ui.theme.Background
import com.factory.wms.ui.theme.CardAmber
import com.factory.wms.ui.theme.CardCyan
import com.factory.wms.ui.theme.CardPurple
import com.factory.wms.ui.theme.CardTeal
import com.factory.wms.ui.theme.OnSurface
import com.factory.wms.ui.theme.Primary
import androidx.compose.ui.semantics.Role
import com.factory.wms.ui.viewmodel.stocktake.StocktakeRecordViewModel

/**
 * 盘点记录回查页（AI-MOB-CHECK-F01）。
 *
 * 手机盘点提交后此前"提交即失联"：作业员看不到自己盘过哪些单、差异多少、
 * 是否已被 PC 端采纳。本页按「本人经手」回查，只读。
 * 服务端：GET /api/mobile/stocktake/list
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun StocktakeRecordScreen(
    viewModel: StocktakeRecordViewModel,
    onBack: () -> Unit
) {
    val uiState by viewModel.uiState.collectAsStateWithLifecycle()
    val snackbarHostState = remember { SnackbarHostState() }

    // BUG-2026-08-24-006：进入页面时才加载（ViewModel 在 App 启动导航图组合阶段
    // 即被创建，不能依赖 init 拉数据）
    LaunchedEffect(Unit) {
        viewModel.load()
    }

    LaunchedEffect(uiState.error) {
        uiState.error?.let {
            // AI-APP-FIX-201：此处只剩"翻页失败"的瞬态错误（首屏失败走
            // loadError 全屏错误态），Snackbar 加长避免现场没看清就消失。
            snackbarHostState.showSnackbar(it, duration = SnackbarDuration.Long)
            viewModel.clearError()
        }
    }

    Scaffold(
        snackbarHost = { SnackbarHost(snackbarHostState) },
        containerColor = Background,
        topBar = {
            // AI-APP-FIX-401：自绘 TopAppBar → 统一 WmsTopBar
            WmsTopBar(
                title = "盘点记录",
                subtitle = if (uiState.total > 0) "本人 ${uiState.total} 条" else "本人记录",
                onBack = onBack,
                actions = {
                    // AI-APP-FIX-406：Restore → Refresh（Restore 语义是"还原"，易误解）；
                    // 加载中禁用，防连点触发并发请求
                    IconButton(onClick = { viewModel.load() }, enabled = !uiState.isLoading, modifier = Modifier.sizeIn(minWidth = 48.dp, minHeight = 48.dp)) {
                        Icon(
                            Icons.Filled.Refresh,
                            "刷新",
                            tint = MaterialTheme.colorScheme.onSurface
                        )
                    }
                }
            )
        }
    ) { padding ->
        Column(
            modifier = Modifier
                .padding(padding)
                .fillMaxSize()
        ) {
            // ── 视图切换：正常记录 / 已作废 ──
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp, vertical = 8.dp),
                horizontalArrangement = Arrangement.spacedBy(10.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                val normalSelected = !uiState.showVoided
                FilterChip(
                    selected = normalSelected,
                    modifier = Modifier.height(WmsDimens.TouchTargetMin),
                    onClick = { if (uiState.showVoided) viewModel.toggleVoided() },
                    label = { Text("正常记录", fontWeight = if (normalSelected) FontWeight.SemiBold else FontWeight.Medium) },
                    shape = RoundedCornerShape(10.dp),
                    colors = wmsFilterChipColors(Primary),
                    border = wmsFilterChipBorder(normalSelected, Primary)
                )
                val voidSelected = uiState.showVoided
                FilterChip(
                    selected = voidSelected,
                    modifier = Modifier.height(WmsDimens.TouchTargetMin),
                    onClick = { if (!uiState.showVoided) viewModel.toggleVoided() },
                    label = { Text("已作废", fontWeight = if (voidSelected) FontWeight.SemiBold else FontWeight.Medium) },
                    shape = RoundedCornerShape(10.dp),
                    colors = wmsFilterChipColors(Primary),
                    border = wmsFilterChipBorder(voidSelected, Primary)
                )
            }

            when {
                // AI-APP-FIX-202：首屏转圈 → 骨架列表
                uiState.isLoading && uiState.records.isEmpty() -> {
                    WmsListSkeleton()
                }

                // AI-APP-FIX-201：首屏加载失败 → 全屏错误态 + 重试，
                // 不再落入下方"还没有盘点记录"的误导性空态
                uiState.loadError != null && uiState.records.isEmpty() -> {
                    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                        WmsErrorState(
                            title = "加载失败",
                            subtitle = uiState.loadError ?: "请检查网络后重试",
                            onRetry = { viewModel.load() }
                        )
                    }
                }

                uiState.isEmpty -> {
                    WmsEmptyState(
                        icon = Icons.Filled.History,
                        title = if (uiState.showVoided) "没有已作废的盘点记录" else "还没有盘点记录",
                        compact = true,
                        modifier = Modifier.fillMaxSize(),
                        accentColor = CardPurple
                    )
                }

                else -> {
                    // AI-APP-FIX-505：下拉刷新统一入口（顶栏刷新图标保留）。
                    // 仅在"已有数据时的刷新"期间亮指示器，首屏交给骨架屏。
                    WmsPullToRefreshBox(
                        isRefreshing = uiState.isLoading && uiState.records.isNotEmpty(),
                        onRefresh = { viewModel.load() },
                        modifier = Modifier.fillMaxSize()
                    ) {
                    LazyColumn(
                        modifier = Modifier.fillMaxSize(),
                        contentPadding = androidx.compose.foundation.layout.PaddingValues(
                            horizontal = 16.dp, vertical = 4.dp
                        ),
                        verticalArrangement = Arrangement.spacedBy(6.dp)
                    ) {
                        // BUG-2026-09-14-031：`key = { it.id }` 看似安全（id 非空 Long），但该字段
                        // 有默认值 0，Gson 反序列化遇缺失/异常响应会落 0——同页多条即 key 冲突崩溃。
                        // 统一为「id 有效则用 id，否则退 checkNo → hashCode」。
                        items(uiState.records, key = { if (it.id != 0L) it.id else it.checkNo ?: it.hashCode() }) { record ->
                            // AI-APP-FIX-505：点卡片下钻差异明细（id=0 的脏数据不可下钻）
                            StocktakeRecordCard(
                                record = record,
                                onClick = if (record.id != 0L) {
                                    { viewModel.loadDetail(record.id) }
                                } else {
                                    null
                                }
                            )
                        }
                        if (uiState.hasMore) {
                            item {
                                Box(
                                    Modifier
                                        .fillMaxWidth()
                                        .padding(vertical = 12.dp),
                                    contentAlignment = Alignment.Center
                                ) {
                                    if (uiState.isLoading) {
                                        CircularProgressIndicator(
                                            modifier = Modifier.size(22.dp),
                                            color = Primary
                                        )
                                    } else {
                                        TextButton(onClick = { viewModel.loadMore() }) {
                                            Text("加载更多（共 ${uiState.totalPages} 页）")
                                        }
                                    }
                                }
                            }
                        }
                    }
                    }
                }
            }
        }
    }

    // AI-APP-FIX-505：差异明细下钻对话框（加载中/失败/成功三态都在框内闭环）
    if (uiState.detailTargetId != null) {
        val source = uiState.detailTargetId
        val index = uiState.records.indexOfFirst { it.id == source }
        val ready = index >= 0 && !uiState.isLoading && !uiState.detailLoading
        var search by remember(source) { mutableStateOf("") }
        var request by remember(source) { mutableStateOf<String?>(null) }
        var message by remember(source) { mutableStateOf("") }
        LaunchedEffect(request, uiState.page, uiState.isLoading) {
            val number = request ?: return@LaunchedEffect
            if (!ready) return@LaunchedEffect
            val target = if (number.isEmpty()) uiState.records.getOrNull(index + 1)
                         else uiState.records.firstOrNull { it.checkNo.equals(number, true) }
            when {
                target != null -> { request = null; viewModel.loadDetail(target.id) }
                uiState.error != null -> { request = null; message = "读取失败，请重试" }
                uiState.hasMore -> viewModel.loadMore()
                else -> { request = null; message = "当前列表没有匹配的记录" }
            }
        }
        StocktakeRecordDetailDialog(
            previous = if (ready && index > 0) ({ viewModel.loadDetail(uiState.records[index - 1].id) }) else null,
            next = if (ready && (index < uiState.records.lastIndex || uiState.hasMore))
                ({ message = ""; request = "" }) else null,
            find = {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    OutlinedTextField(value = search, onValueChange = { search = it },
                        modifier = Modifier.weight(1f), singleLine = true, label = { Text("本人盘点单号") })
                    TextButton(enabled = ready && search.isNotBlank(),
                        onClick = { message = ""; request = search.trim() }) { Text("查找") }
                }
                if (message.isNotEmpty()) Text(message)
            },
            detail = uiState.detail,
            loading = uiState.detailLoading,
            error = uiState.detailError,
            onRetry = { uiState.detailTargetId?.let { viewModel.loadDetail(it) } },
            onDismiss = { viewModel.clearDetail() }
        )
    }
}

@Composable
internal fun StocktakeRecordCard(record: StocktakeRecordDto, onClick: (() -> Unit)? = null) {
    val isVoid = record.status == "void"
    val status = when (record.status) {
        "void" -> "已作废"
        "completed" -> "已完成"
        null, "" -> "状态未获取"
        else -> "状态：${record.status}"
    }
    val diff = record.diffCount
    Card(
        modifier = Modifier.fillMaxWidth().then(if (onClick != null) Modifier.clickable(role = Role.Button, onClickLabel = "查看记录明细") { onClick() } else Modifier),
        shape = RoundedCornerShape(14.dp),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
        elevation = CardDefaults.cardElevation(defaultElevation = 1.dp)
    ) {
        Column(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Text(record.checkNo?.takeIf { it.isNotBlank() } ?: "单号未获取",
                    modifier = Modifier.weight(1f), fontFamily = FontFamily.Monospace,
                    style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Bold,
                    color = MaterialTheme.colorScheme.onSurface, softWrap = true)
                Spacer(Modifier.width(8.dp))
                WmsPillBadge(text = status, activeColor = if (isVoid) CardAmber else CardTeal,
                    active = record.status == "completed" || isVoid)
                if (onClick != null) {
                    Icon(Icons.Filled.ChevronRight, "查看盘点明细", modifier = Modifier.size(24.dp),
                        tint = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
            val context = listOfNotNull(record.date?.takeIf { it.isNotBlank() },
                record.warehouse?.takeIf { it.isNotBlank() }).joinToString(" · ")
            if (context.isNotBlank()) Text(context, style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant, softWrap = true)
            Text("本次扫码 ${record.itemCount?.toString() ?: "—"} 项 · 批次差异 ${diff?.toString() ?: "—"} 项",
                style = MaterialTheme.typography.bodyMedium,
                fontWeight = if (diff != null && diff > 0) FontWeight.SemiBold else FontWeight.Normal,
                color = MaterialTheme.colorScheme.onSurface, softWrap = true)
            if (!record.batchNo.isNullOrBlank()) Text("批次 ${record.batchNo}",
                style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant,
                fontFamily = FontFamily.Monospace, softWrap = true)
            if (!isVoid) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Icon(if (record.adjustmentStatus == "completed") Icons.Filled.CheckCircle else Icons.Filled.Info,
                        null, modifier = Modifier.size(18.dp), tint = MaterialTheme.colorScheme.onSurfaceVariant)
                    Spacer(Modifier.width(6.dp))
                    Text(adoptionText(record), style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant, softWrap = true)
                }
            }
            if (!record.createdAt.isNullOrBlank()) Text("提交时间 ${record.createdAt}",
                style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant,
                softWrap = true)
        }
    }
}

/** 采纳状态文案：把后端三个状态位翻译成作业员能看懂的一句话。 */
private fun adoptionText(record: StocktakeRecordDto): String = when {
    record.adjustmentStatus == "completed" -> "差异已审核，库存已调整"
    record.adjustmentStatus == "cancelled" -> "批次调整已撤回"
    record.adjustmentStatus == "pending" -> "差异已生成调整草稿，等待审核"
    record.batchStatus == "pending" -> "已并入盘点批次，等待电脑端完成盘点"
    record.diffCount == 0 -> "无差异，无需调整"
    record.diffCount == null -> "差异状态未获取"
    else -> "暂无采纳状态"
}

/**
 * AI-APP-FIX-505：盘点记录差异明细下钻对话框。
 *
 * 卡板逐行展示本次实盘；同一物料的冻结、实盘合计与净差列在批次汇总。
 * 加载中/加载失败都留在对话框内闭环（失败给重试），不吞成"点了没反应"。
 */
@Composable
private fun StocktakeRecordDetailDialog(
    previous: (() -> Unit)?,
    next: (() -> Unit)?,
    find: @Composable () -> Unit,
    detail: StocktakeRecordDetailData?,
    loading: Boolean,
    error: String?,
    onRetry: () -> Unit,
    onDismiss: () -> Unit
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        shape = RoundedCornerShape(20.dp),
        title = {
            Column {
                find()
                Text(
                detail?.checkNo?.let { "盘点单 $it" } ?: "盘点明细",
                fontWeight = FontWeight.SemiBold,
                softWrap = true
                )
            }
        },
        text = {
            when {
                loading -> Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .height(120.dp),
                    contentAlignment = Alignment.Center
                ) {
                    CircularProgressIndicator(color = Primary)
                }

                error != null -> Column(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalAlignment = Alignment.CenterHorizontally
                ) {
                    Text(
                        error,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.error
                    )
                    Spacer(Modifier.height(12.dp))
                    TextButton(onClick = onRetry) { Text("重试") }
                }

                detail != null -> Column(modifier = Modifier.fillMaxWidth()) {
                    // 单头信息（备注限 2 行截断，防长备注撑破对话框）
                    val headerLine = listOfNotNull(
                        detail.date?.takeIf { it.isNotBlank() },
                        detail.warehouse?.takeIf { it.isNotBlank() }
                    ).joinToString(" · ")
                    if (headerLine.isNotBlank()) {
                        Text(
                            headerLine,
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            softWrap = true
                        )
                    }
                    if (!detail.remark.isNullOrBlank()) {
                        Spacer(Modifier.height(2.dp))
                        Text(
                            "备注：${detail.remark}",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis
                        )
                    }
                    Spacer(Modifier.height(10.dp))
                    if (detail.items.isEmpty()) {
                        Text(
                            "该单没有明细行",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    } else {
                        // 限高内滚：明细可能几十行，对话框不能撑出屏幕
                        LazyColumn(
                            modifier = Modifier
                                .fillMaxWidth()
                                .heightIn(max = 360.dp),
                            verticalArrangement = Arrangement.spacedBy(8.dp)
                        ) {
                            itemsIndexed(
                                detail.items,
                                key = { index, _ ->
                                    detail.items.stableOccurrenceKey(index) { "${it.materialCode}|${it.area.orEmpty()}" }
                                }
                            ) { _, item ->
                                StocktakeRecordDetailRow(item)
                            }
                            detail.batchTotals.orEmpty().forEach { total ->
                                item {
                                    val book = total.systemStock?.let { formatQty(it) } ?: "—"
                                    val counted = total.actualStock?.let { formatQty(it) } ?: "待盘齐"
                                    val diff = total.difference?.let { formatQty(it) } ?: "待盘齐"
                                    Text("批次合计 ${total.materialCode.orEmpty()} · 冻结 $book · 实盘 $counted · 差异 $diff",
                                        style = MaterialTheme.typography.bodyMedium, softWrap = true)
                                }
                            }
                        }
                    }
                }
            }
        },
        dismissButton = {
            Row {
                TextButton(enabled = previous != null, onClick = { previous?.invoke() }) { Text("上一张") }
                TextButton(enabled = next != null, onClick = { next?.invoke() }) { Text("下一张") }
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) { Text("关闭") }
        }
    )
}

/** 卡板明细只列本次实盘；冻结数、合计和差异显示在批次汇总。 */
@Composable
internal fun StocktakeRecordDetailRow(item: StocktakeRecordDetailItemDto) {
    val background = MaterialTheme.colorScheme.surface

    Surface(
        shape = RoundedCornerShape(10.dp),
        color = background
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 10.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp)
        ) {
            Column(modifier = Modifier.fillMaxWidth()) {
                Text(
                    item.materialCode.orEmpty(),
                    style = MaterialTheme.typography.bodyMedium,
                    fontWeight = FontWeight.SemiBold,
                    color = Primary,
                    softWrap = true
                )
                val subLine = listOfNotNull(
                    item.materialName?.takeIf { it.isNotBlank() },
                    item.spec?.takeIf { it.isNotBlank() }?.let { "规格 $it" },
                    item.area?.takeIf { it.isNotBlank() }?.let { "区域 $it" }
                ).joinToString(" · ")
                if (subLine.isNotBlank()) {
                    Text(
                        subLine,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        softWrap = true
                    )
                }
            }
            val unit = item.unit.orEmpty()
            Column(modifier = Modifier.fillMaxWidth(), horizontalAlignment = Alignment.End) {
                val actualText = item.actualStock?.let { formatQty(it) + unit } ?: "—"
                Text(
                    quantityDisplayText("本卡板实盘 $actualText"),
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    softWrap = true,
                    modifier = Modifier.fillMaxWidth(),
                    textAlign = TextAlign.End
                )
            }
        }
    }
}

