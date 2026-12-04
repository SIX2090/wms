package com.factory.wms.ui.components

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.sizeIn
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.KeyboardArrowDown
import androidx.compose.material.icons.rounded.Warehouse
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.factory.wms.data.model.WarehouseDto
import com.factory.wms.ui.theme.BorderSoft
import com.factory.wms.ui.theme.CardBackground
import com.factory.wms.ui.theme.OnSurface
import com.factory.wms.ui.theme.OnSurfaceVariant
import com.factory.wms.ui.theme.Primary
import com.factory.wms.ui.theme.readableOn

/**
 * 仓库切换下拉（默认仓库 / 各仓 / 全部仓库汇总）。
 *
 * BUG-2026-09-10-009（日报）与 BUG-2026-09-10-010（首页概览）同根因：多仓用户
 * 此前只能看系统默认仓。两个页面需要一致的切换体验，故提取为共享组件，避免
 * 两处实现逐渐漂移。
 *
 * 布局由调用方通过 [modifier] 控制（默认水平内边距 16dp，与报表页一致）。
 *
 * @param currentLabel 当前口径显示名（由服务端回传，如"成品仓"/"全部仓库"）
 * @param selectedId null=默认仓，"all"=全部仓库汇总，其余=仓库 id
 * @param allowAll 是否提供"全部仓库（汇总）"选项（首页支持；每日报表按需求不提供）
 * @param showDefaultWarehouse 是否提供"默认仓库"选项（首页支持；每日报表按需求不提供，
 *        此时下拉只列真实仓库，进入页默认选中第一个仓库）。
 * @param contentColor 前景色（文字+箭头）。默认 null=主题色（浅底场景）；
 *        BUG-2026-10-04-003：组件放进 Hero 深蓝底时必须显式传 Color.White，
 *        否则深色文字压蓝底对比度不足不可读。
 */
@Composable
fun WarehouseSelector(
    currentLabel: String?,
    warehouses: List<WarehouseDto>,
    selectedId: String?,
    onSelect: (String?) -> Unit,
    allowAll: Boolean = true,
    showDefaultWarehouse: Boolean = true,
    modifier: Modifier = Modifier,
    contentColor: Color? = null,
    labelStyle: TextStyle = MaterialTheme.typography.labelLarge
) {
    var expanded by remember { mutableStateOf(false) }
    // 当前选中仓库（无回传标签时取名称兜底，避免去掉"默认仓库"后显示成空/错名称）
    val chosen = warehouses.firstOrNull { it.id?.toString() == selectedId }
    val label = when {
        !currentLabel.isNullOrBlank() -> currentLabel
        chosen != null -> chosen.name ?: chosen.code ?: chosen.id?.toString() ?: "选择仓库"
        showDefaultWarehouse -> "默认仓库"
        else -> warehouses.firstOrNull()?.name
            ?: warehouses.firstOrNull()?.code
            ?: "选择仓库"
    }
    Box(modifier = modifier) {
        if (contentColor != null) {
            // Hero 深色顶区：去左内边距，使仓库名与上方「当前仓库」严格左对齐
            TextButton(
                onClick = { expanded = true },
                modifier = Modifier.sizeIn(minWidth = 48.dp, minHeight = 48.dp),
                contentPadding = PaddingValues(start = 0.dp, top = 4.dp, end = 6.dp, bottom = 4.dp),
                colors = ButtonDefaults.textButtonColors(contentColor = contentColor)
            ) {
                Text(label, style = labelStyle)
                Spacer(Modifier.width(2.dp))
                Icon(
                    Icons.Rounded.KeyboardArrowDown,
                    "切换仓库",
                    tint = contentColor,
                    modifier = Modifier.size(22.dp)
                )
            }
        } else {
            // 浅底报表页：精致纯白胶囊按钮 + 柔和描边 + 仓库圆润图标，与 16dp 边距齐平
            OutlinedButton(
                onClick = { expanded = true },
                modifier = Modifier.sizeIn(minWidth = 48.dp, minHeight = 48.dp),
                shape = RoundedCornerShape(12.dp),
                border = BorderStroke(1.dp, BorderSoft),
                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 10.dp),
                colors = ButtonDefaults.outlinedButtonColors(
                    containerColor = CardBackground,
                    contentColor = OnSurface
                )
            ) {
                Icon(
                    Icons.Rounded.Warehouse,
                    contentDescription = null,
                    tint = Primary.readableOn(CardBackground),
                    modifier = Modifier.size(18.dp)
                )
                Spacer(Modifier.width(6.dp))
                Text(label, style = labelStyle, fontWeight = FontWeight.SemiBold, color = OnSurface)
                Spacer(Modifier.width(4.dp))
                Icon(
                    Icons.Rounded.KeyboardArrowDown,
                    "切换仓库",
                    tint = OnSurfaceVariant,
                    modifier = Modifier.size(20.dp)
                )
            }
        }
        DropdownMenu(expanded = expanded, onDismissRequest = { expanded = false }) {
            if (showDefaultWarehouse) {
                DropdownMenuItem(
                    text = { Text("默认仓库") },
                    onClick = { expanded = false; onSelect(null) }
                )
            }
            warehouses.forEach { wh ->
                val id = wh.id?.toString() ?: return@forEach
                DropdownMenuItem(
                    text = { Text(wh.name ?: wh.code ?: id) },
                    onClick = { expanded = false; onSelect(id) }
                )
            }
            if (allowAll) {
                DropdownMenuItem(
                    text = { Text("全部仓库（汇总）") },
                    onClick = { expanded = false; onSelect("all") }
                )
            }
        }
    }
}
