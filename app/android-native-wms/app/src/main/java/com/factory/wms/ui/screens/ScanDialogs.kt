package com.factory.wms.ui.screens

import android.graphics.BitmapFactory
import android.util.Base64
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Description
import androidx.compose.material.icons.outlined.EditNote
import androidx.compose.material.icons.outlined.Print
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.factory.wms.ui.components.wmsOutlinedTextFieldColors
import com.factory.wms.ui.theme.*
import com.factory.wms.ui.viewmodel.scan.OutboundQrSessionState
import com.factory.wms.ui.viewmodel.scan.SubmittedPrintInfo

@Composable
internal fun OutboundDirectFallbackDialog(
    businessType: String,
    reasons: List<String>,
    onDismiss: () -> Unit,
    onConfirm: (reason: String, detail: String?) -> Unit
) {
    var selectedReason by remember(businessType) { mutableStateOf(reasons.firstOrNull().orEmpty()) }
    var detailText by remember(businessType) { mutableStateOf("") }
    val needsDetail = selectedReason == "其他原因"
    val canSubmit = selectedReason.isNotBlank() && (!needsDetail || detailText.trim().isNotEmpty())

    AlertDialog(
        onDismissRequest = onDismiss,
        shape = RoundedCornerShape(20.dp),
        title = {
            Text(
                if (businessType == "其他出库") "其他出库直接出库" else "应急直接出库（未扫码）",
                fontWeight = FontWeight.SemiBold
            )
        },
        text = {
            Column(modifier = Modifier.verticalScroll(rememberScrollState())) {
                Text(
                    "请选择直接出库原因（系统将记录审计留痕，建议配合拍照取证）：",
                    style = MaterialTheme.typography.bodySmall,
                    color = OnSurfaceVariant
                )
                Spacer(Modifier.height(8.dp))
                reasons.forEach { reason ->
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clickable { selectedReason = reason }
                            .padding(vertical = 4.dp),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        RadioButton(
                            selected = selectedReason == reason,
                            onClick = { selectedReason = reason }
                        )
                        Spacer(Modifier.width(6.dp))
                        Text(reason, style = MaterialTheme.typography.bodyMedium)
                    }
                }
                OutlinedTextField(
                    value = detailText,
                    onValueChange = { detailText = it },
                    label = { Text(if (needsDetail) "补充说明（必填）" else "补充说明（选填）") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth().padding(top = 6.dp),
                    colors = wmsOutlinedTextFieldColors(CardGreen)
                )
            }
        },
        confirmButton = {
            Button(
                onClick = { onConfirm(selectedReason, detailText.trim().ifBlank { null }) },
                enabled = canSubmit,
                colors = ButtonDefaults.buttonColors(containerColor = CardGreen),
                shape = RoundedCornerShape(12.dp)
            ) {
                Text("确认直接出库")
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text("返回") }
        }
    )
}

@Composable
internal fun OutboundQrConfirmDialog(
    quantitySummary: String,
    session: OutboundQrSessionState,
    onRefresh: () -> Unit,
    onCancel: () -> Unit,
    onDismissExpired: () -> Unit
) {
    val qrBitmap = remember(session.qrPngBase64) {
        runCatching {
            val bytes = Base64.decode(session.qrPngBase64, Base64.DEFAULT)
            BitmapFactory.decodeByteArray(bytes, 0, bytes.size)?.asImageBitmap()
        }.getOrNull()
    }
    val mins = session.remainingSeconds / 60
    val secs = session.remainingSeconds % 60
    val clockText = String.format(java.util.Locale.US, "%02d:%02d", mins, secs)
    val isExpired = session.status == "expired" || session.remainingSeconds <= 0

    AlertDialog(
        onDismissRequest = {},
        shape = RoundedCornerShape(20.dp),
        title = {
            Text(
                if (session.businessType == "其他出库") "请领用人微信扫码确认" else "请领料人微信扫码确认",
                fontWeight = FontWeight.SemiBold
            )
        },
        text = {
            Column(
                modifier = Modifier.fillMaxWidth().verticalScroll(rememberScrollState()),
                horizontalAlignment = Alignment.CenterHorizontally
            ) {
                Text(
                    "${session.businessType} · ${session.orderNo}",
                    style = MaterialTheme.typography.bodyMedium,
                    fontWeight = FontWeight.SemiBold,
                    color = CardGreen
                )
                if (session.warehouseLabel.isNotBlank()) {
                    Text(
                        "仓库：${session.warehouseLabel}",
                        style = MaterialTheme.typography.bodySmall,
                        color = OnSurfaceVariant
                    )
                }
                if (session.purpose.isNotBlank() && session.businessType == "其他出库") {
                    Text(
                        "用途：${session.purpose}",
                        style = MaterialTheme.typography.bodySmall,
                        color = OnSurfaceVariant
                    )
                }
                if (session.presetPickerName.isNotBlank()) {
                    Text(
                        "预设领用人：${session.presetPickerName}",
                        style = MaterialTheme.typography.bodySmall,
                        color = OnSurfaceVariant
                    )
                } else {
                    Text(
                        "未选领用人：仅已绑定手机可扫码确认",
                        style = MaterialTheme.typography.bodySmall,
                        color = Warning
                    )
                }
                Text(
                    "${session.lineCount} 行物料 · $quantitySummary",
                    style = MaterialTheme.typography.bodySmall,
                    color = OnSurfaceVariant
                )
                Spacer(Modifier.height(12.dp))
                Surface(
                    shape = RoundedCornerShape(14.dp),
                    color = Color.White,
                    border = BorderStroke(1.dp, Color(0xFFE5E7EB))
                ) {
                    Box(
                        modifier = Modifier.size(224.dp).padding(10.dp),
                        contentAlignment = Alignment.Center
                    ) {
                        if (qrBitmap != null) {
                            Image(
                                bitmap = qrBitmap,
                                contentDescription = "微信确认二维码",
                                modifier = Modifier.fillMaxSize(),
                                contentScale = ContentScale.Fit
                            )
                        } else {
                            Text("二维码渲染失败，请点击刷新", color = Error, style = MaterialTheme.typography.bodySmall)
                        }
                    }
                }
                Spacer(Modifier.height(10.dp))
                Text(
                    if (isExpired) "二维码已过期，请点击下方「刷新二维码」"
                    else "等待微信扫码确认中... 剩余 $clockText",
                    style = MaterialTheme.typography.bodySmall,
                    fontWeight = FontWeight.Medium,
                    color = if (isExpired) Error else Primary
                )
                session.error?.takeIf { it.isNotBlank() }?.let { errMsg ->
                    Spacer(Modifier.height(6.dp))
                    Text(errMsg, style = MaterialTheme.typography.bodySmall, color = Error)
                }
            }
        },
        confirmButton = {
            Button(
                onClick = onRefresh,
                enabled = !session.isRefreshing && !session.isCancelling,
                colors = ButtonDefaults.buttonColors(containerColor = Primary),
                shape = RoundedCornerShape(12.dp)
            ) {
                Text(if (session.isRefreshing) "刷新中..." else "刷新二维码")
            }
        },
        dismissButton = {
            TextButton(
                onClick = if (isExpired) onDismissExpired else onCancel,
                enabled = !session.isCancelling
            ) {
                Text(if (session.isCancelling) "取消中..." else "取消并修改", color = Error)
            }
        }
    )
}

@Composable
internal fun PrintConfirmationDialog(
    info: SubmittedPrintInfo,
    loading: Boolean,
    onPrint: () -> Unit,
    onLater: () -> Unit
) {
    AlertDialog(
        onDismissRequest = onLater,
        shape = RoundedCornerShape(20.dp),
        icon = {
            Icon(
                Icons.Outlined.Print,
                null,
                tint = Primary,
                modifier = Modifier.size(30.dp)
            )
        },
        title = { Text("已过账，单据已生成", fontWeight = FontWeight.SemiBold) },
        text = {
            Text(
                info.orderNo?.let { "单号：$it\n现在加入打印队列？" }
                    ?: "现在加入打印队列？"
            )
        },
        confirmButton = {
            Button(
                onClick = onPrint,
                enabled = !loading,
                shape = RoundedCornerShape(12.dp)
            ) {
                if (loading) {
                    CircularProgressIndicator(
                        modifier = Modifier.size(18.dp),
                        color = Color.White,
                        strokeWidth = 2.dp
                    )
                } else {
                    Icon(Icons.Outlined.Print, null, modifier = Modifier.size(18.dp))
                    Spacer(modifier = Modifier.width(6.dp))
                    Text("打印单据")
                }
            }
        },
        dismissButton = {
            TextButton(onClick = onLater) {
                Text("稍后打印")
            }
        }
    )
}

/** 出库页合同编号输入卡片（选填）：输入片段实时模糊匹配合同档案，
 * 如输入 0709 可匹配 HD260709；点击建议项回填完整合同编号。 */
@Composable
internal fun ContractInputCard(
    contractNo: String,
    suggestions: List<com.factory.wms.data.model.ContractDto>,
    loading: Boolean,
    onContractNoChange: (String) -> Unit,
    onSelect: (com.factory.wms.data.model.ContractDto) -> Unit,
    accentColor: Color
) {
    Card(
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 16.dp, vertical = 4.dp),
        shape = RoundedCornerShape(14.dp),
        colors = CardDefaults.cardColors(containerColor = CardBackground),
        elevation = CardDefaults.cardElevation(defaultElevation = 1.dp)
    ) {
        Column(modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp)) {
            OutlinedTextField(
                value = contractNo,
                onValueChange = onContractNoChange,
                label = { Text("合同编号（选填）") },
                placeholder = { Text("输入片段快速匹配，如 0709") },
                singleLine = true,
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(12.dp),
                leadingIcon = {
                    Icon(
                        Icons.Outlined.Description,
                        null,
                        tint = accentColor,
                        modifier = Modifier.size(20.dp)
                    )
                },
                trailingIcon = {
                    if (loading) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(18.dp),
                            color = accentColor,
                            strokeWidth = 2.dp
                        )
                    }
                }
            )
            if (suggestions.isNotEmpty()) {
                Spacer(modifier = Modifier.height(4.dp))
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .heightIn(max = 200.dp)
                        .verticalScroll(rememberScrollState())
                ) {
                    suggestions.forEach { contract ->
                        TextButton(
                            onClick = { onSelect(contract) },
                            modifier = Modifier.fillMaxWidth(),
                            contentPadding = PaddingValues(horizontal = 12.dp, vertical = 4.dp)
                        ) {
                            Column(modifier = Modifier.fillMaxWidth()) {
                                Text(
                                    contract.contractNo.orEmpty(),
                                    fontWeight = FontWeight.SemiBold,
                                    fontSize = 14.sp,
                                    color = OnSurface
                                )
                                if (!contract.projectName.isNullOrBlank()) {
                                    Text(
                                        contract.projectName,
                                        style = MaterialTheme.typography.bodySmall,
                                        color = OnSurfaceVariant,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

/** 入库备注输入卡片（选填，BUG-2026-09-18-008）。 */
@Composable
internal fun InboundRemarkCard(
    remark: String,
    onRemarkChange: (String) -> Unit,
    accentColor: Color,
    hint: String = "如送货单号、采购单号"
) {
    Card(
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 16.dp, vertical = 4.dp),
        shape = RoundedCornerShape(14.dp),
        colors = CardDefaults.cardColors(containerColor = CardBackground),
        elevation = CardDefaults.cardElevation(defaultElevation = 1.dp)
    ) {
        Column(modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp)) {
            OutlinedTextField(
                value = remark,
                onValueChange = onRemarkChange,
                label = { Text("备注（选填）") },
                placeholder = { Text(hint) },
                singleLine = true,
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(12.dp),
                leadingIcon = {
                    Icon(
                        Icons.Outlined.EditNote,
                        null,
                        tint = accentColor,
                        modifier = Modifier.size(20.dp)
                    )
                }
            )
        }
    }
}

/** Recovery remains an explicit operator decision for all three existing edit-draft flows. */
@Composable
internal fun UnreadableDraftRecovery(documentName: String, canClear: Boolean, onClear: () -> Unit) {
    var confirming by remember { mutableStateOf(false) }
    Text("原${documentName}草稿未能读取，已保留原内容；自动保存和提交已停止。",
        color = MaterialTheme.colorScheme.error)
    TextButton(enabled = canClear, onClick = { confirming = true }) {
        Text("清空无法读取的${documentName}草稿")
    }
    if (confirming) {
        AlertDialog(
            onDismissRequest = { confirming = false },
            title = { Text("清空无法读取的${documentName}草稿？") },
            text = { Text("原草稿内容尚未读出，已保留。确认后会删除这份原草稿，请先核对归属和原始记录，再重新录入。") },
            confirmButton = {
                TextButton(enabled = canClear, onClick = { onClear(); confirming = false }) {
                    Text(if (documentName == "盘点") "确认清空并重新盘点" else "确认清空并重新录入")
                }
            },
            dismissButton = { TextButton(onClick = { confirming = false }) { Text("取消") } }
        )
    }
}
