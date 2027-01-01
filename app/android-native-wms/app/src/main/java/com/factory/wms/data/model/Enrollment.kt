package com.factory.wms.data.model

import androidx.annotation.Keep
import com.google.gson.annotations.SerializedName

@Keep
data class EnrollmentOption(val id: Int?, val code: String?, val name: String)

@Keep
data class EnrollmentOptions(
    @SerializedName("can_write") val writable: Boolean,
    val warehouses: List<EnrollmentOption>?,
    val brands: List<EnrollmentOption>? = null,
    val categories: List<EnrollmentOption>?,
    val units: List<EnrollmentOption>?,
    val suppliers: List<EnrollmentOption>?
)

@Keep
data class EnrollmentItem(
    val id: Int, val code: String, val name: String, val brand: String?,
    val spec: String?, val stock: Double?, val unit: String?, val active: Boolean
)

@Keep
data class EnrollmentResult(
    val state: String?,
    val message: String?,
    val id: Int?,
    val name: String?,
    val brand: String? = null,
    @SerializedName("brand_code") val brandCode: String? = null,
    @SerializedName("brand_name") val brandName: String? = null,
    val reference: String?,
    @SerializedName("order_code") val orderCode: String? = null,
    val code: String?,
    val model: String?,
    val series: String? = null,
    @SerializedName("package") val packaging: String?,
    val bound: Boolean = false,
    val source: String? = null,
    val items: List<EnrollmentItem>?,
    @SerializedName("category_id") val categoryId: Int?,
    @SerializedName("unit_id") val unitId: Int?,
    @SerializedName("missing_labels") val missingLabels: List<String>? = null,
    @SerializedName("low_confidence_fields") val lowConfidenceFields: List<String>? = null,
    @SerializedName("confusable_warnings") val confusableWarnings: List<String>? = null
)
