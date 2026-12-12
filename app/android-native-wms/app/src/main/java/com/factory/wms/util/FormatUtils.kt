package com.factory.wms.util

import com.factory.wms.data.model.ScanLine

internal fun unitSummary(lines: List<ScanLine>): String =
    lines.groupBy { it.material_unit?.trim()?.takeIf(String::isNotEmpty) ?: "单位未提供" }
        .entries.joinToString(" · ") { (unit, group) -> formatQuantity(group.sumOf { it.quantity }) + " " + unit }


/**
 * 格式化数量：整数时不显示小数位 (1.0 → "1", 2.5 → "2.5")
 */
fun formatQuantity(value: Double): String {
    if (!value.isFinite()) return "—"
    return java.math.BigDecimal.valueOf(value)
        .setScale(4, java.math.RoundingMode.HALF_UP).stripTrailingZeros().toPlainString()
}

fun formatQuantity(value: Double?): String {
    return value?.let { formatQuantity(it) } ?: "-"
}