package com.factory.wms.data.model

import com.google.gson.annotations.SerializedName

data class ReceiptOrderDetail(
    @SerializedName("order_no") val number: String?,
    val warehouse: String?,
    val date: String?,
    val operator: String?,
    val status: String?,
    val items: List<ReceiptOrderLine> = emptyList(),
    val supplier: String? = null,
    @SerializedName("party_type") val partyType: String? = null,
    @SerializedName("party_name") val partyName: String? = null
)

data class ReceiptOrderLine(
    @SerializedName("material_code") val code: String?,
    @SerializedName("material_name") val name: String?,
    @SerializedName("material_spec") val spec: String?,
    val quantity: Double?,
    val unit: String?
)
