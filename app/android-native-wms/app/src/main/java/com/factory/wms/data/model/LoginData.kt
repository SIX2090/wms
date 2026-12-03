package com.factory.wms.data.model

import com.google.gson.annotations.SerializedName

data class LoginData(
    val token: String,
    @SerializedName("expires_in") val expiresIn: Int,
    val user: UserInfo,
    /** AND-DEF-08：服务端下发的当前角色/AI 灰度实际可用能力映射（旧服务端缺省为 null） */
    val capabilities: Map<String, Boolean>? = null
)

data class UserProfileData(
    val id: Int,
    val username: String,
    val name: String? = null,
    val role: String? = null,
    val capabilities: Map<String, Boolean>? = null,
    @SerializedName("account_instance") val accountInstance: String? = null
)

data class UserInfo(
    val id: Int,
    val username: String,
    val name: String?,
    val role: String?,
    @SerializedName("account_instance") val accountInstance: String? = null
)
