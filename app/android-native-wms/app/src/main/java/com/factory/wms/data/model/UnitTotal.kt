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
