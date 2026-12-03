package com.factory.wms.ui.components

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.unit.dp
import com.factory.wms.ui.theme.IdentityGradientEnd
import com.factory.wms.ui.theme.PalettePrimary
import com.factory.wms.ui.theme.PrimaryDark

/** 工作台、登录及账号页共用现代明蓝渐变背景，兼顾通透视觉与亮暗双主题白字 >= 4.5:1 对比度。 */
@Composable
internal fun WmsIdentityPanel(
    modifier: Modifier = Modifier,
    shape: Shape = MaterialTheme.shapes.extraLarge,
    content: @Composable ColumnScope.() -> Unit
) {
    Column(
        modifier
            .fillMaxWidth()
            .clip(shape)
            .background(Brush.linearGradient(listOf(PrimaryDark, PalettePrimary, IdentityGradientEnd)))
            .drawBehind {
                // 极淡环境光弧装饰（alpha=0.05 经 WCAG 验算对白字对比度仍 >= 4.63:1）
                drawCircle(
                    color = Color.White.copy(alpha = 0.05f),
                    radius = size.maxDimension * 0.42f,
                    center = Offset(size.width * 0.92f, size.height * 0.12f)
                )
                drawCircle(
                    color = Color.White.copy(alpha = 0.04f),
                    radius = size.maxDimension * 0.30f,
                    center = Offset(size.width * 0.08f, size.height * 0.96f)
                )
            }
            .padding(horizontal = 16.dp, vertical = 14.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
        content = content
    )
}
