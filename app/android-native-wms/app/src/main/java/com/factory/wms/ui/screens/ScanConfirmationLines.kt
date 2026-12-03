package com.factory.wms.ui.screens

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import com.factory.wms.data.model.ScanLine
import com.factory.wms.util.formatQuantity

@Composable
internal fun ScanConfirmationLines(lines: List<ScanLine>, stocktake: Boolean = false) {
    if (lines.isEmpty()) return
    var expanded by rememberSaveable { mutableStateOf(false) }
    TextButton(onClick = { expanded = !expanded }) {
        Text(if (expanded) "收起明细" else "核对明细（${lines.size} 行）")
    }
    if (expanded) {
        for (line in lines) {
            HorizontalDivider()
            Column(Modifier.fillMaxWidth()) {
                line.material_name?.takeIf { it.isNotBlank() }?.let { Text(it, fontWeight = FontWeight.SemiBold) }
                Text("编码：${line.material_code}")
                Text("规格：${line.material_spec?.takeIf { it.isNotBlank() } ?: "未提供"}")
                val zeroCount = stocktake && line.quantity == 0.0
                val label = if (stocktake) "实盘" else "数量"
                val unit = line.material_unit?.takeIf { it.isNotBlank() } ?: "（单位未提供）"
                Text("$label：${formatQuantity(line.quantity)} $unit",
                    color = if (zeroCount) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurface,
                    fontWeight = if (zeroCount) FontWeight.Bold else FontWeight.Normal)
                if (zeroCount) Text("实盘为零", color = MaterialTheme.colorScheme.error)
            }
        }
    }
}