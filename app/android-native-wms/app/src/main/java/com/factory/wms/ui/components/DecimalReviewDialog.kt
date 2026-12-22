package com.factory.wms.ui.components

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Immutable
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp

@Immutable
data class DecimalReviewPrompt(
    val confirmation: String,
    val actionLabel: String,
    val message: String
)

/**
 * 复用服务端 409 DECIMAL_REVIEW 协议的统一两位小数核对弹窗：
 * 展示原值与十进制四舍五入两位结果，取消不落库，确认后携带 confirmation 重发一次。
 */
@Composable
fun DecimalReviewDialog(
    prompt: DecimalReviewPrompt,
    onDismiss: () -> Unit,
    onConfirm: () -> Unit
) {
    val verb = prompt.actionLabel.ifBlank { "提交" }
    AlertDialog(
        onDismissRequest = onDismiss,
        shape = RoundedCornerShape(20.dp),
        title = {
            Text(
                text = "${verb}前核对小数",
                fontWeight = FontWeight.SemiBold
            )
        },
        text = {
            Column(modifier = Modifier.verticalScroll(rememberScrollState())) {
                Text(text = prompt.message)
            }
        },
        confirmButton = {
            Button(onClick = onConfirm) {
                Text("按两位小数$verb")
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) {
                Text("取消")
            }
        }
    )
}
