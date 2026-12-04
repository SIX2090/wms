package com.factory.wms.ui.components

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.CheckCircle
import androidx.compose.material.icons.rounded.Clear
import androidx.compose.material.icons.rounded.KeyboardArrowDown
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.factory.wms.ui.theme.BorderSoft
import com.factory.wms.ui.theme.CardBackground
import com.factory.wms.ui.theme.OnSurface
import com.factory.wms.ui.theme.OnSurfaceVariant
import com.factory.wms.ui.theme.SurfaceVariant
import com.factory.wms.ui.theme.readableOn

/**
 * 通用下拉选择卡片（2026-09-12 出库「领料部门/领料人」）。
 * 与 WarehouseSelectorCard 同款视觉；valueText 为 null 时显示 placeholder。
 */
@Composable
fun PartySelectorCard(
    label: String,
    placeholder: String,
    valueText: String?,
    icon: ImageVector,
    accentColor: Color,
    onClick: () -> Unit
) {
    PartySelectorCard(
        label = label,
        placeholder = placeholder,
        valueText = valueText,
        icon = icon,
        accentColor = accentColor,
        modifier = Modifier.padding(horizontal = 16.dp, vertical = 6.dp),
        onClick = onClick
    )
}

@Composable
fun PartySelectorCard(
    label: String,
    placeholder: String,
    valueText: String?,
    icon: ImageVector,
    accentColor: Color,
    modifier: Modifier,
    onClick: () -> Unit
) {
    val elevation = if (CardBackground.luminance() > 0.5f) 1.dp else 0.dp
    Card(
        onClick = onClick,
        modifier = modifier.fillMaxWidth(),
        shape = RoundedCornerShape(16.dp),
        border = BorderStroke(1.dp, BorderSoft),
        elevation = CardDefaults.cardElevation(defaultElevation = elevation),
        colors = CardDefaults.cardColors(containerColor = CardBackground)
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 14.dp, vertical = 12.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Box(
                modifier = Modifier
                    .size(40.dp)
                    .clip(RoundedCornerShape(12.dp))
                    .background(accentColor.copy(alpha = 0.12f)),
                contentAlignment = Alignment.Center
            ) {
                Icon(icon, null, tint = accentColor.readableOn(CardBackground), modifier = Modifier.size(20.dp))
            }
            Spacer(modifier = Modifier.width(12.dp))
            Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(label, modifier = Modifier.fillMaxWidth(), style = MaterialTheme.typography.bodyMedium, color = OnSurfaceVariant)
                Text(
                    valueText ?: placeholder,
                    modifier = Modifier.fillMaxWidth(),
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.Bold,
                    color = if (valueText != null) OnSurface else OnSurfaceVariant
                )
            }
            Spacer(modifier = Modifier.width(8.dp))
            Box(
                modifier = Modifier
                    .size(28.dp)
                    .clip(CircleShape)
                    .background(SurfaceVariant),
                contentAlignment = Alignment.Center
            ) {
                Icon(Icons.Rounded.KeyboardArrowDown, null, tint = OnSurfaceVariant, modifier = Modifier.size(18.dp))
            }
        }
    }
}

/** 通用选择条目：主标题 + 副标题（如部门编码、员工职位/部门）。 */
data class PartyPickerItem(
    val id: Long,
    val title: String,
    val subtitle: String = ""
)

/**
 * 通用下拉选择对话框（2026-09-12 出库「领料部门/领料人」）。
 * 与 WarehousePickerDialog 同款交互；allowClear 时首行提供「清除选择」。
 */
@Composable
fun PartyPickerDialog(
    title: String,
    items: List<PartyPickerItem>,
    selectedId: Long?,
    loading: Boolean,
    icon: ImageVector,
    accentColor: Color,
    allowClear: Boolean = true,
    onDismiss: () -> Unit,
    onSelect: (PartyPickerItem?) -> Unit,
    onRetry: () -> Unit
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(20.dp),
        title = { Text(title, fontWeight = FontWeight.SemiBold) },
        text = {
            if (loading) {
                Box(modifier = Modifier.fillMaxWidth().padding(24.dp), contentAlignment = Alignment.Center) {
                    CircularProgressIndicator(color = accentColor)
                }
            } else if (items.isEmpty() && !allowClear) {
                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    Text("暂无数据", color = OnSurfaceVariant)
                    Spacer(modifier = Modifier.height(8.dp))
                    TextButton(onClick = onRetry) { Text("重新加载") }
                }
            } else {
                LazyColumn(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    if (allowClear) {
                        item {
                            Row(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clip(RoundedCornerShape(14.dp))
                                    .clickable { onSelect(null) }
                                    .padding(horizontal = 12.dp, vertical = 10.dp),
                                verticalAlignment = Alignment.CenterVertically
                            ) {
                                Box(
                                    modifier = Modifier
                                        .size(36.dp)
                                        .clip(RoundedCornerShape(10.dp))
                                        .background(SurfaceVariant),
                                    contentAlignment = Alignment.Center
                                ) {
                                    Icon(Icons.Rounded.Clear, null, tint = OnSurfaceVariant, modifier = Modifier.size(19.dp))
                                }
                                Spacer(modifier = Modifier.width(12.dp))
                                Text(
                                    "不选择（留空）",
                                    style = MaterialTheme.typography.titleSmall,
                                    color = OnSurfaceVariant
                                )
                            }
                        }
                    }
                    if (items.isEmpty()) {
                        item {
                            Column(
                                modifier = Modifier.fillMaxWidth().padding(vertical = 12.dp),
                                horizontalAlignment = Alignment.CenterHorizontally
                            ) {
                                Text("暂无数据", color = OnSurfaceVariant)
                                Spacer(modifier = Modifier.height(8.dp))
                                TextButton(onClick = onRetry) { Text("重新加载") }
                            }
                        }
                    } else {
                        itemsIndexed(items) { _, item ->
                            val isSelected = selectedId == item.id
                            Row(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clip(RoundedCornerShape(14.dp))
                                    .background(if (isSelected) accentColor.copy(alpha = 0.10f) else Color.Transparent)
                                    .clickable { onSelect(item) }
                                    .padding(horizontal = 12.dp, vertical = 10.dp),
                                verticalAlignment = Alignment.CenterVertically
                            ) {
                                Box(
                                    modifier = Modifier
                                        .size(36.dp)
                                        .clip(RoundedCornerShape(10.dp))
                                        .background(
                                            if (isSelected) accentColor.copy(alpha = 0.16f)
                                            else SurfaceVariant
                                        ),
                                    contentAlignment = Alignment.Center
                                ) {
                                    Icon(
                                        icon,
                                        null,
                                        tint = if (isSelected) accentColor else OnSurfaceVariant,
                                        modifier = Modifier.size(19.dp)
                                    )
                                }
                                Spacer(modifier = Modifier.width(12.dp))
                                Column(modifier = Modifier.weight(1f)) {
                                    Text(
                                        item.title,
                                        modifier = Modifier.fillMaxWidth(),
                                        style = MaterialTheme.typography.titleSmall,
                                        fontWeight = FontWeight.SemiBold
                                    )
                                    if (item.subtitle.isNotBlank()) {
                                        Text(
                                            item.subtitle,
                                            modifier = Modifier.fillMaxWidth(),
                                            style = MaterialTheme.typography.bodySmall,
                                            color = OnSurfaceVariant
                                        )
                                    }
                                }
                                if (isSelected) {
                                    Icon(Icons.Rounded.CheckCircle, null, tint = accentColor, modifier = Modifier.size(20.dp))
                                }
                            }
                        }
                    }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) { Text("取消") }
        }
    )
}
