package com.factory.wms.ui.components

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.factory.wms.data.model.ReceiptOrderDetail
import com.factory.wms.data.model.SyncReceipt
import com.factory.wms.util.formatQuantity
import java.text.DateFormat
import java.util.Date

@Composable
internal fun SyncReceiptHistory(
    receipts: List<SyncReceipt>,
    loadDetail: suspend (SyncReceipt) -> Result<ReceiptOrderDetail>
) {
    if (receipts.isEmpty()) return
    var open by remember { mutableStateOf(false) }
    var selected by remember { mutableStateOf<SyncReceipt?>(null) }
    val format = remember { DateFormat.getDateTimeInstance(DateFormat.SHORT, DateFormat.SHORT) }
    TextButton(onClick = { open = true }) { Text("最近补传结果（${receipts.size}）") }
    if (!open) return
    val receipt = selected
    var retry by remember(receipt) { mutableIntStateOf(0) }
    var result by remember(receipt, retry) { mutableStateOf<Result<ReceiptOrderDetail>?>(null) }
    LaunchedEffect(receipt, retry) { if (receipt != null) result = loadDetail(receipt) }
    val dismiss = { selected = null; open = false }
    AlertDialog(onDismissRequest = dismiss,
        title = { Text(receipt?.number ?: "最近补传结果") },
        text = {
            if (receipt == null) {
                LazyColumn(modifier = Modifier.heightIn(max = 420.dp)) {
                    items(receipts, key = { it.requestId }) { row ->
                        Column(modifier = Modifier.fillMaxWidth().clickable { selected = row }.padding(vertical = 8.dp)) {
                            Text("${row.statusText} · ${row.number}")
                            Text("仓库 ${row.warehouse} · ${format.format(Date(row.time))}")
                        }
                    }
                }
            } else {
                val detail = result?.getOrNull()
                when {
                    result == null -> Text("正在读取单据…")
                    detail == null -> Column {
                        Text(result?.exceptionOrNull()?.localizedMessage ?: "无法读取单据")
                        TextButton(onClick = { retry++ }) { Text("重试") }
                    }
                    else -> OrderDetailLines(detail, receipt.warehouse, receipt.type == "stocktake")
                }
            }
        },
        confirmButton = { TextButton(onClick = dismiss) { Text("关闭") } },
        dismissButton = { if (receipt != null) TextButton(onClick = { selected = null }) { Text("返回结果") } }
    )
}

@Composable
internal fun OrderDetailLines(detail: ReceiptOrderDetail, warehouse: String, stocktake: Boolean = false) {
    LazyColumn(modifier = Modifier.heightIn(max = 420.dp)) {
        item {
            Text("仓库 ${detail.warehouse ?: warehouse}")
            detail.date?.let { Text("业务日期 $it") }
            detail.supplier?.takeIf(String::isNotBlank)?.let { Text("供应商 $it") }
            detail.partyName?.takeIf(String::isNotBlank)?.let { Text("${detail.partyType.orEmpty()} $it") }
            detail.operator?.takeIf { it.isNotBlank() }?.let { Text("经办人 $it") }
            val status = when (detail.status) {
                "completed" -> "已完成"
                "pending" -> if (stocktake) "待处理" else "草稿"
                "void" -> "已作废"
                else -> detail.status
            }
            status?.let { Text("当前状态 $it") }
        }
        items(detail.items) { line ->
            Text(listOfNotNull(line.code, line.name, line.spec,
                line.quantity?.let { "${formatQuantity(it)}${line.unit.orEmpty()}" })
                .filter(String::isNotBlank).joinToString(" · "),
                modifier = Modifier.padding(vertical = 4.dp))
        }
    }
}
