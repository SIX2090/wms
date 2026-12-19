package com.factory.wms.data.model

import com.factory.wms.util.formatQuantity

data class UnitTotal(val unit: String?, val quantity: Double?)

/** 服务端简写文本可能将大数缩为科学计数法。原始分组覆盖全量单据，优先按原数显示。 */
internal fun List<UnitTotal>?.quantityLabel(fallback: String?): String? {
    if (isNullOrEmpty() || any { it.quantity?.isFinite() != true }) return fallback?.takeIf(String::isNotBlank)
    return joinToString(" · ") { item ->
        formatQuantity(item.quantity) + " " + (item.unit?.trim()?.takeIf(String::isNotEmpty) ?: "单位未提供")
    }
}

/** Report KPI cards only show a confirmed single unit. This does not change detail rows or Home. */
internal fun List<UnitTotal>?.singleReportQuantityLabel(legacy: String?): String? {
    if (this != null) {
        val item = singleOrNull() ?: return null
        val unit = item.unit?.trim()?.takeIf { it.isNotEmpty() && it !in setOf("单位未提供", "未设单位") } ?: return null
        val quantity = item.quantity?.takeIf(Double::isFinite) ?: return null
        return formatQuantity(quantity) + " " + unit
    }
    // Older servers may only send a summary label. Accept one number and one unit, never a joined list.
    val label = legacy?.trim() ?: return null
    return label.takeIf { legacySingleReportQuantity.matches(it) }
}

private val legacySingleReportQuantity =
    Regex("""[-+]?\d+(?:,\d{3})*(?:\.\d+)?(?:[eE][-+]?\d+)?\s+(?!(?:单位未提供|未设单位)$)[^\d\s/／·|、]+""")
