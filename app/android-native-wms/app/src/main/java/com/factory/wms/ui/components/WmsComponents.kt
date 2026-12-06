package com.factory.wms.ui.components

import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.ChevronLeft
import androidx.compose.material.icons.filled.ChevronRight
import androidx.compose.material.icons.outlined.CloudOff
import androidx.compose.material.icons.outlined.CloudSync
import androidx.compose.material.icons.outlined.ErrorOutline
import androidx.compose.material.icons.outlined.Refresh
import androidx.compose.material3.*
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.ReadOnlyComposable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.MotionDurationScale
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.compositeOver
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.factory.wms.ui.theme.WmsDimens
import androidx.compose.ui.platform.LocalDensity
import com.factory.wms.ui.theme.Background
import com.factory.wms.ui.theme.BorderSoft
import com.factory.wms.ui.theme.CardBackground
import com.factory.wms.ui.theme.DividerSoft
import com.factory.wms.ui.theme.Error
import com.factory.wms.ui.theme.ErrorContainer
import com.factory.wms.ui.theme.OnSurface
import com.factory.wms.ui.theme.OnSurfaceSecondary
import com.factory.wms.ui.theme.OnSurfaceVariant
import com.factory.wms.ui.theme.Primary
import com.factory.wms.ui.theme.PrimaryContainer
import com.factory.wms.ui.theme.SurfaceVariant
import com.factory.wms.ui.theme.Warning
import com.factory.wms.ui.theme.WarningContainer
import com.factory.wms.ui.theme.wmsColors
import com.factory.wms.ui.theme.PrimaryDark
import com.factory.wms.ui.theme.readableOn
import com.factory.wms.ui.theme.GradientControlScrim
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone

// ─────────────────────────────────────────────────────────────────────────────
// WMS 移动端共享设计组件（AI-APP-UI-001）
// 统一顶栏、卡片、空态和操作层级：中性表面、少量模块色、内容自适应尺寸。
// ─────────────────────────────────────────────────────────────────────────────

/** 把颜色按比例调暗（保持透明度），用于生成模块色渐变的结束色。 */
fun Color.darken(factor: Float = 0.72f): Color =
    Color(red * factor, green * factor, blue * factor, alpha)

/** 把颜色按比例调亮（向白色靠拢）。 */
fun Color.lighten(factor: Float = 0.25f): Color =
    Color(
        red + (1f - red) * factor,
        green + (1f - green) * factor,
        blue + (1f - blue) * factor,
        alpha
    )

/**
 * 统一白色顶栏：圆形返回按钮 + 粗体标题 + 灰色副标题 + 底部分隔线。
 * 替代各屏重复书写的 TopAppBar 模板代码。
 */
@Composable
fun WmsTopBar(
    title: String,
    subtitle: String? = null,
    onBack: (() -> Unit)? = null,
    actions: @Composable RowScope.() -> Unit = {}
) {
    // 白色顶栏 → 深色状态栏图标（显式声明，防止从渐变头部页面返回后图标颜色残留）
    StatusBarIconEffect(darkIcons = MaterialTheme.colorScheme.surface.luminance() > 0.5f)
    Surface(
        color = MaterialTheme.colorScheme.surface,
        shadowElevation = 0.dp
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .statusBarsPadding()
                .heightIn(min = 64.dp)
                .padding(horizontal = 8.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            if (onBack != null) {
                IconButton(onClick = onBack, modifier = Modifier.sizeIn(minWidth = 48.dp, minHeight = 48.dp),
                    colors = IconButtonDefaults.iconButtonColors(containerColor = SurfaceVariant)) {
                    Icon(
                        Icons.AutoMirrored.Filled.ArrowBack,
                        contentDescription = "返回",
                        tint = MaterialTheme.colorScheme.onSurface
                    )
                }
            } else {
                Spacer(modifier = Modifier.width(12.dp))
            }
            Spacer(Modifier.width(8.dp))
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    title,
                    fontWeight = FontWeight.Bold,
                    fontSize = 20.sp,
                    color = MaterialTheme.colorScheme.onSurface
                )
                if (!subtitle.isNullOrBlank()) {
                    Text(
                        subtitle,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
            }
            actions()
        }
    }
}

/**
 * 作业头部：中性表面与模块色细标识。保留历史函数名及调用接口，
 * 返回、标题和尾部操作跟随实际表面前景，内容决定高度。
 */
@Composable
fun WmsGradientHeader(
    title: String,
    subtitle: String? = null,
    accent: Color,
    onBack: (() -> Unit)? = null,
    trailing: (@Composable () -> Unit)? = null,
    blueBackground: Boolean = false
) {
    val headerColor = if (blueBackground) PrimaryDark
        else accent.copy(alpha = 0.05f).compositeOver(MaterialTheme.colorScheme.surface)
    StatusBarIconEffect(darkIcons = headerColor.luminance() > 0.5f)
    Surface(color = headerColor) {
        Row(Modifier.fillMaxWidth().statusBarsPadding().heightIn(min = if (subtitle.isNullOrBlank()) 56.dp else 64.dp)
            .padding(horizontal = 8.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
            if (onBack != null) {
                IconButton(onClick = onBack, modifier = Modifier.sizeIn(minWidth = 48.dp, minHeight = 48.dp),
                    colors = IconButtonDefaults.iconButtonColors(
                        containerColor = if (blueBackground) GradientControlScrim else CardBackground)) {
                    Icon(Icons.AutoMirrored.Filled.ArrowBack, "返回", tint = if (blueBackground) Color.White else MaterialTheme.colorScheme.onSurface)
                }
            } else Spacer(Modifier.width(8.dp))
            Spacer(Modifier.width(8.dp))
            Column(Modifier.weight(1f)) {
                Text(title, style = MaterialTheme.typography.titleLarge,
                    fontWeight = FontWeight.Bold, color = if (blueBackground) Color.White else accent.readableOn(headerColor))
                if (!subtitle.isNullOrBlank()) {
                    Text(subtitle, style = MaterialTheme.typography.bodyMedium,
                        color = if (blueBackground) Color.White else MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
            trailing?.invoke()
            Spacer(Modifier.width(8.dp))
        }
    }
}

/** 统一主题表面卡片：使用公共形状令牌，层级由布局与间距表达。 */
@Composable
fun WmsCard(
    modifier: Modifier = Modifier,
    onClick: (() -> Unit)? = null,
    corner: Dp = WmsDimens.CornerLg,
    containerColor: Color = CardBackground,
    contentPadding: PaddingValues = PaddingValues(16.dp),
    content: @Composable ColumnScope.() -> Unit
) {
    val shape = RoundedCornerShape(corner)
    val clickModifier = if (onClick != null) {
        // 简单 clickable 重载自带默认波纹 indication，兼容性最好
        Modifier.clickable(onClick = onClick)
    } else {
        Modifier
    }
    Card(
        modifier = modifier.then(clickModifier),
        shape = shape,
        border = BorderStroke(1.dp, BorderSoft),
        // 2026-11-17 视觉批次：由 0dp 改为 1dp 极浅投影，让卡片从页面底色上"浮"起来。
        elevation = CardDefaults.cardElevation(defaultElevation = 1.dp),
        colors = CardDefaults.cardColors(containerColor = containerColor)
    ) {
        Column(modifier = Modifier.padding(contentPadding)) {
            content()
        }
    }
}

/** 统一空态：双层淡色圆环图标 + 标题 + 副标题。 */
@Composable
fun WmsEmptyState(
    icon: ImageVector,
    title: String,
    subtitle: String = "",
    modifier: Modifier = Modifier,
    accentColor: Color = Primary,
    /** AI-APP-FIX-405：AI 采集页空态的虚线圆角图标井样式（替代圆环井）。 */
    dashedBorder: Boolean = false,
    compact: Boolean = false
) {
    Column(
        modifier = modifier.padding(horizontal = 20.dp, vertical = if (compact) 12.dp else 24.dp),
        horizontalAlignment = Alignment.CenterHorizontally
    ) {
        if (dashedBorder) {
            Box(
                modifier = Modifier
                    .size(72.dp)
                    .clip(RoundedCornerShape(24.dp))
                    .dashedBorderStroke(2.dp, accentColor.copy(alpha = 0.3f), 24.dp)
                    .background(accentColor.copy(alpha = 0.04f)),
                contentAlignment = Alignment.Center
            ) {
                Icon(
                    icon,
                    contentDescription = null,
                    modifier = Modifier.size(36.dp),
                    tint = accentColor.readableOn(CardBackground)
                )
            }
        } else {
            Box(
                modifier = Modifier
                    .size(if (compact) 44.dp else 64.dp)
                    .clip(MaterialTheme.shapes.large)
                    .background(accentColor.copy(alpha = 0.09f)),
                contentAlignment = Alignment.Center
            ) {
                Icon(icon, contentDescription = null,
                    modifier = Modifier.size(if (compact) 24.dp else 32.dp),
                    tint = accentColor.readableOn(CardBackground))
            }
        }
        Spacer(modifier = Modifier.height(16.dp))
        Text(
            title,
            style = MaterialTheme.typography.titleMedium,
            fontWeight = FontWeight.SemiBold,
            color = OnSurface
        )
        if (subtitle.isNotBlank()) {
            Spacer(modifier = Modifier.height(4.dp))
            Text(
                subtitle,
                style = MaterialTheme.typography.bodyMedium,
                color = OnSurfaceVariant,
                textAlign = TextAlign.Center,
                lineHeight = if (dashedBorder) 20.sp else androidx.compose.ui.unit.TextUnit.Unspecified
            )
        }
    }
}

/** 虚线描边（AI-APP-FIX-405）：drawBehind + dashPathEffect，供空态图标井使用。 */
private fun Modifier.dashedBorderStroke(width: Dp, color: Color, corner: Dp): Modifier =
    this.drawBehind {
        drawRoundRect(
            color = color,
            size = size,
            cornerRadius = CornerRadius(corner.toPx()),
            style = Stroke(
                width = width.toPx(),
                pathEffect = PathEffect.dashPathEffect(floatArrayOf(12f, 9f), 0f)
            )
        )
    }

/** 统一主按钮：最小 52dp、自适应高度，支持加载态与触觉反馈。 */
@Composable
fun WmsPrimaryButton(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    icon: ImageVector? = null,
    color: Color = Primary,
    loading: Boolean = false,
    enabled: Boolean = true,
    /** 点击时给出触觉确认（现场戴手套作业时，"按没按上"主要靠体感）。 */
    haptic: Boolean = true
) {
    val haptics = LocalHapticFeedback.current
    val foreground = if (color == MaterialTheme.colorScheme.tertiary) MaterialTheme.colorScheme.onTertiary else Color.White
    val buttonColor = color.readableOn(foreground)
    Button(
        onClick = {
            if (haptic) haptics.performHapticFeedback(HapticFeedbackType.LongPress)
            onClick()
        },
        modifier = modifier.heightIn(min = WmsDimens.ButtonHeightPrimary),
        enabled = enabled && !loading,
        shape = MaterialTheme.shapes.medium,
        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 12.dp),
        colors = ButtonDefaults.buttonColors(
            containerColor = buttonColor,
            contentColor = foreground,
            // 忙碌时禁用重复点击，但进度和文字仍须清楚；普通禁用态继续弱化。
            disabledContainerColor = if (loading) buttonColor else color.copy(alpha = 0.35f),
            disabledContentColor = if (loading) foreground else MaterialTheme.colorScheme.onSurface.copy(alpha = 0.38f)
        ),
        elevation = ButtonDefaults.buttonElevation(
            // 2026-11-17 视觉批次：主操作按钮加 1dp 极浅投影，按压时回到 0dp 形成"按下"手感。
            defaultElevation = 1.dp,
            pressedElevation = 0.dp
        )
    ) {
        if (loading) {
            CircularProgressIndicator(
                modifier = Modifier.size(20.dp),
                color = foreground,
                strokeWidth = 2.dp
            )
            Spacer(modifier = Modifier.width(8.dp))
        } else if (icon != null) {
            Icon(icon, contentDescription = null, modifier = Modifier.size(22.dp))
            Spacer(modifier = Modifier.width(7.dp))
        }
        Text(text, fontSize = 16.sp, fontWeight = FontWeight.SemiBold, textAlign = TextAlign.Center)
    }
}

/** 统一次要（描边）按钮：最小 48dp、自适应高度、模块色描边。 */
@Composable
fun WmsOutlinedActionButton(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    icon: ImageVector? = null,
    color: Color = Primary,
    enabled: Boolean = true
) {
    val textColor = color.readableOn(CardBackground)
    OutlinedButton(
        onClick = onClick,
        modifier = modifier.heightIn(min = 48.dp),
        enabled = enabled,
        shape = RoundedCornerShape(12.dp),
        contentPadding = PaddingValues(horizontal = 16.dp, vertical = 10.dp),
        colors = ButtonDefaults.outlinedButtonColors(contentColor = textColor),
        border = ButtonDefaults.outlinedButtonBorder(enabled).copy(
            brush = androidx.compose.ui.graphics.SolidColor(color.copy(alpha = 0.35f))
        )
    ) {
        if (icon != null) {
            Icon(icon, contentDescription = null, modifier = Modifier.size(22.dp), tint = textColor)
            Spacer(modifier = Modifier.width(6.dp))
        }
        Text(text, color = textColor, fontWeight = FontWeight.Medium, fontSize = 14.sp, textAlign = TextAlign.Center)
    }
}

/** 统一胶囊徽标：图标 + 文本，活跃态模块色 / 非活跃态灰色。 */
@Composable
fun WmsPillBadge(
    text: String,
    icon: ImageVector? = null,
    activeColor: Color = Primary,
    active: Boolean = true
) {
    val background = if (active) activeColor.copy(alpha = 0.12f).compositeOver(CardBackground) else SurfaceVariant
    val foreground = if (active) activeColor.readableOn(background) else OnSurfaceVariant
    Surface(
        shape = RoundedCornerShape(20.dp),
        color = background
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            if (icon != null) {
                Icon(
                    icon,
                    contentDescription = null,
                    tint = foreground,
                    modifier = Modifier.size(14.dp)
                )
                Spacer(modifier = Modifier.width(4.dp))
            }
            Text(
                text,
                fontSize = 14.sp,
                fontWeight = FontWeight.SemiBold,
                color = foreground
            )
        }
    }
}

/** 统一分组标题：小色块图标 + 粗体标题 + 可选尾部操作。 */
@Composable
fun WmsSectionHeader(
    title: String,
    icon: ImageVector? = null,
    iconTint: Color = Primary,
    trailing: (@Composable () -> Unit)? = null
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically
    ) {
        if (icon != null) {
            Box(
                modifier = Modifier
                    .size(28.dp)
                    .clip(RoundedCornerShape(8.dp))
                    .background(iconTint.copy(alpha = 0.12f)),
                contentAlignment = Alignment.Center
            ) {
                Icon(
                    icon,
                    contentDescription = null,
                    tint = iconTint,
                    modifier = Modifier.size(16.dp)
                )
            }
            Spacer(modifier = Modifier.width(8.dp))
        }
        Text(
            title,
            style = MaterialTheme.typography.titleMedium,
            fontWeight = FontWeight.SemiBold,
            color = OnSurface,
            modifier = Modifier.weight(1f)
        )
        trailing?.invoke()
    }
}

/** 统一信息格：上标签下数值，用于库存/档案等信息网格。 */
@Composable
fun WmsInfoCell(
    label: String,
    value: String,
    modifier: Modifier = Modifier,
    valueColor: Color = OnSurface
) {
    Column(
        modifier = modifier,
        horizontalAlignment = Alignment.CenterHorizontally
    ) {
        Text(
            label,
            style = MaterialTheme.typography.labelSmall,
            color = OnSurfaceVariant
        )
        Spacer(modifier = Modifier.height(3.dp))
        Text(
            value,
            style = MaterialTheme.typography.titleMedium,
            fontWeight = FontWeight.Bold,
            color = valueColor,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis
        )
    }
}

/** 统一柔和分隔线。 */
@Composable
fun WmsDivider(modifier: Modifier = Modifier) {
    HorizontalDivider(
        modifier = modifier,
        color = DividerSoft,
        thickness = 1.dp
    )
}

/** 统一页面背景 Scaffold 容器色，避免各处散落引用。 */
val WmsPageBackground: Color
    @Composable
    @ReadOnlyComposable
    get() = Background

/** 统一浅色调色板（图标底色），Active 时 PrimaryContainer。 */
val WmsIconWellColor: Color
    @Composable
    @ReadOnlyComposable
    get() = PrimaryContainer

/** 辅助：弱化文本颜色（提示/次要说明）。 */
val WmsHintColor: Color
    @Composable
    @ReadOnlyComposable
    get() = OnSurfaceSecondary

/**
 * 离线（缓存回退）数据提示横幅（AI-MOB-OFFLINE-HINT-01）。
 *
 * 使用场景：`WmsRepository.getMaterialInfo` 在网络失败时回退到 Room 本地缓存，
 * 返回的 `MaterialDto.fromCache == true`。此时界面上的库存数字**不是实时的**。
 *
 * 为什么必须显示：不给任何提示的话，用户无法区分
 * 「实时库存 5」和「三天前缓存的 5」，看到数字就出库 5 ——
 * 这是**业务风险**（超发/账面为负），不是单纯的体验问题。
 *
 * @param cachedAtMillis 缓存写入时间（epoch millis），为 null 时只提示"离线"不显示时长
 */
@Composable
fun OfflineDataBanner(
    cachedAtMillis: Long?,
    modifier: Modifier = Modifier,
    text: String = "离线数据"
) {
    val detail = remember(cachedAtMillis) { formatCacheAge(cachedAtMillis) }
    Row(
        modifier = modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .background(WarningContainer)
            .padding(horizontal = 12.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        Icon(
            Icons.Outlined.CloudOff,
            null,
            tint = Warning,
            modifier = Modifier.size(16.dp)
        )
        Spacer(modifier = Modifier.width(8.dp))
        Column(modifier = Modifier.weight(1f)) {
            Text(
                if (detail.isNullOrEmpty()) text else "$text · $detail",
                color = Warning,
                fontSize = 14.sp,
                fontWeight = FontWeight.SemiBold
            )
            Text(
                "当前无网络，显示的是本地缓存，可能不是最新库存",
                color = Warning,
                fontSize = 14.sp
            )
        }
    }
}

/**
 * 把缓存时间戳转成"多久之前"的中文描述。
 *
 * 精度只给到分钟/小时/天 —— 现场用户关心的是"这个数还新不新"，
 * 不需要精确到秒（反而增加阅读负担）。
 */
internal fun formatCacheAge(cachedAtMillis: Long?): String? {
    if (cachedAtMillis == null || cachedAtMillis <= 0L) return null
    val deltaMs = System.currentTimeMillis() - cachedAtMillis
    // 时钟回拨或未来时间戳：不显示负数时长，退化成"刚刚"
    if (deltaMs < 0) return "刚刚"
    val minutes = deltaMs / 60_000L
    return when {
        minutes < 1L -> "刚刚"
        minutes < 60L -> "$minutes 分钟前"
        minutes < 60L * 24L -> "${minutes / 60L} 小时前"
        else -> "${minutes / (60L * 24L)} 天前"
    }
}

/**
 * 统一加载骨架（AI-APP-UI-002）：呼吸微光占位块。
 *
 * 用法：按真实内容的形状拼若干 WmsShimmerBox，替代"数据没到就整块消失"的
 * 布局跳动（典型如首页概览块：dashboard 为 null 时整块不渲染，
 * 数据到达瞬间下方功能卡网格猛地下沉一截）。
 */
@Composable
fun WmsShimmerBox(
    modifier: Modifier = Modifier,
    corner: Dp = 12.dp
) {
    val shape = RoundedCornerShape(corner)
    // AI-APP-FIX-301：微光基础 alpha 亮 0.14 / 暗 0.30（暗底上 0.14 太淡）
    val baseAlpha = MaterialTheme.wmsColors.shimmerAlpha
    if (rememberReducedMotion()) {
        // 2026-12-05：系统开启「减少动态效果」（MotionDurationScale == 0f）时
        // 不启动无限动画，改为静态柔和底色——前庭敏感用户长时间盯着闪烁骨架会不适。
        // 取动画区间（0.45~1.0）的中值，保证静态下仍有"占位块"的可辨识度。
        Box(modifier = modifier.clip(shape).background(OnSurfaceVariant.copy(alpha = baseAlpha * 0.7f)))
        return
    }
    val transition = rememberInfiniteTransition(label = "wms_shimmer")
    val alpha by transition.animateFloat(
        initialValue = 0.45f,
        targetValue = 1f,
        animationSpec = infiniteRepeatable(
            animation = tween(durationMillis = 900, easing = FastOutSlowInEasing),
            repeatMode = RepeatMode.Reverse
        ),
        label = "wms_shimmer_alpha"
    )
    Box(
        modifier = modifier
            .clip(shape)
            .background(OnSurfaceVariant.copy(alpha = baseAlpha * alpha))
    )
}

/**
 * 系统是否开启了「减少动态效果」。
 *
 * Compose 把 MotionDurationScale 放在组合的 apply 协程上下文里（由 WindowRecomposer
 * 从系统 ANIMATOR_DURATION_SCALE 注入），rememberCoroutineScope() 继承该上下文，
 * 因此这里能直接读到；取不到时按"未开启"处理，不改变既有动效。
 */
@Composable
private fun rememberReducedMotion(): Boolean {
    val scope = rememberCoroutineScope()
    return scope.coroutineContext[MotionDurationScale]?.scaleFactor == 0f
}

/**
 * 列表页首屏骨架（AI-APP-FIX-202）：N 行圆角卡片微光，替代居中转圈。
 * 转圈只表达"在加载"，骨架同时表达"加载出来长什么样"，且与加载完成后的
 * 列表高度接近，数据到达时页面不跳变。
 */
@Composable
fun WmsListSkeleton(
    modifier: Modifier = Modifier,
    rows: Int = 5,
    rowHeight: Dp = 72.dp
) {
    Column(
        modifier = modifier.padding(horizontal = 16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp)
    ) {
        Spacer(modifier = Modifier.height(4.dp))
        repeat(rows) {
            WmsShimmerBox(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(rowHeight),
                corner = 14.dp
            )
        }
    }
}

/**
 * 统一错误态（AI-APP-UI-002）：图标 + 标题 + 副标题 + 重试按钮。
 * 与 [WmsEmptyState] 视觉同源，但语义是"加载失败"，必须给出重试入口——
 * 只画一个红叉不给动作，用户只能杀进程重进。
 */
@Composable
fun WmsErrorState(
    title: String,
    subtitle: String,
    modifier: Modifier = Modifier,
    onRetry: (() -> Unit)? = null,
    retryLabel: String = "重试"
) {
    Column(
        modifier = modifier.padding(32.dp),
        horizontalAlignment = Alignment.CenterHorizontally
    ) {
        Box(
            modifier = Modifier
                .size(96.dp)
                .clip(CircleShape)
                .background(Error.copy(alpha = 0.05f)),
            contentAlignment = Alignment.Center
        ) {
            Box(
                modifier = Modifier
                    .size(72.dp)
                    .clip(CircleShape)
                    .background(Error.copy(alpha = 0.08f)),
                contentAlignment = Alignment.Center
            ) {
                Icon(
                    Icons.Outlined.ErrorOutline,
                    contentDescription = null,
                    modifier = Modifier.size(34.dp),
                    tint = Error.copy(alpha = 0.65f)
                )
            }
        }
        Spacer(modifier = Modifier.height(16.dp))
        Text(
            title,
            style = MaterialTheme.typography.titleMedium,
            fontWeight = FontWeight.SemiBold,
            color = OnSurface
        )
        Spacer(modifier = Modifier.height(4.dp))
        Text(
            subtitle,
            style = MaterialTheme.typography.bodyMedium,
            color = OnSurfaceVariant
        )
        if (onRetry != null) {
            Spacer(modifier = Modifier.height(16.dp))
            WmsOutlinedActionButton(
                text = retryLabel,
                onClick = onRetry,
                icon = Icons.Outlined.Refresh,
                color = Primary
            )
        }
    }
}

/**
 * 统一日期导航条（AI-APP-FIX-402）：前一天 / 日期（可点弹 DatePicker）/ 后一天。
 * 替换每日报表、库存日报、出入库明细（开始/结束）共四份自绘实现。
 *
 * @param label "开始"/"结束" 等范围前缀；非空时副标题默认 "${label}日期"，无障碍描述带前缀
 * @param subtitle 副标题（如 "数据截至 23:59"），优先级高于 label 默认副标题；都不给则无副标题行
 * @param nextEnabled 「后一天」禁用态由调用方按业务钳制（不超过今天 / 不越过结束日期）
 * @param wrapInCard 出入库明细等需要"一卡两行"的场景传 false，由调用方自行包 Card
 * @param onResetToday 非空时显示「回到今天」
 * @param onDateSelected 非空时中间日期可点击，弹 Material3 DatePicker 直接跳日
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun WmsDateNavRow(
    date: String,
    onPrev: () -> Unit,
    onNext: () -> Unit,
    modifier: Modifier = Modifier,
    nextEnabled: Boolean = true,
    label: String? = null,
    subtitle: String? = null,
    wrapInCard: Boolean = true,
    onResetToday: (() -> Unit)? = null,
    onDateSelected: ((String) -> Unit)? = null
) {
    var showPicker by remember { mutableStateOf(false) }

    val fontScale = LocalDensity.current.fontScale
    val navArrowColors = IconButtonDefaults.iconButtonColors(
        containerColor = SurfaceVariant.copy(alpha = 0.72f),
        contentColor = OnSurface,
        disabledContainerColor = SurfaceVariant.copy(alpha = 0.42f),
        disabledContentColor = OnSurfaceVariant.copy(alpha = 0.35f)
    )
    val dateChipBg = PrimaryContainer.copy(alpha = 0.55f).compositeOver(CardBackground)
    val rowContent: @Composable () -> Unit = {
        BoxWithConstraints(Modifier.fillMaxWidth()) {
            val inlineReset = fontScale <= 1f && maxWidth >= 340.dp && label == null && subtitle == null
            Row(Modifier.fillMaxWidth().padding(horizontal = 10.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically) {
                IconButton(
                    onClick = onPrev,
                    modifier = Modifier.sizeIn(minWidth = 48.dp, minHeight = 48.dp),
                    colors = navArrowColors
                ) {
                    Icon(Icons.Filled.ChevronLeft, if (label != null) "${label}前一天" else "前一天")
                }
                Column(Modifier.weight(1f).padding(horizontal = 6.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                    Text(
                        date,
                        style = MaterialTheme.typography.titleMedium.copy(fontFeatureSettings = "tnum"),
                        fontWeight = FontWeight.Bold,
                        color = if (onDateSelected != null) Primary.readableOn(dateChipBg) else OnSurface,
                        maxLines = 1,
                        softWrap = false,
                        overflow = TextOverflow.Visible,
                        modifier = if (onDateSelected != null) {
                            Modifier
                                .clip(RoundedCornerShape(10.dp))
                                .background(dateChipBg)
                                .clickable { showPicker = true }
                                .heightIn(min = 48.dp)
                                .padding(horizontal = 14.dp)
                                .wrapContentHeight()
                        } else {
                            Modifier
                        }
                    )
                    val sub = subtitle ?: label?.let { "${it}日期" }
                    if (sub != null) {
                        Spacer(Modifier.height(4.dp))
                        Text(
                            sub,
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            textAlign = TextAlign.Center
                        )
                    }
                    if (!inlineReset && onResetToday != null) {
                        TextButton(onClick = onResetToday, modifier = Modifier.heightIn(min = 48.dp)) { Text("回到今天") }
                    }
                }
                IconButton(
                    onClick = onNext,
                    enabled = nextEnabled,
                    modifier = Modifier.sizeIn(minWidth = 48.dp, minHeight = 48.dp),
                    colors = navArrowColors
                ) {
                    Icon(Icons.Filled.ChevronRight, if (label != null) "${label}后一天" else "后一天")
                }
                if (inlineReset && onResetToday != null) {
                    TextButton(onClick = onResetToday, modifier = Modifier.heightIn(min = 48.dp)) { Text("回到今天") }
                }
            }
        }
    }

    if (wrapInCard) {
        Card(
            modifier = modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp, vertical = 8.dp),
            shape = MaterialTheme.shapes.large,
            border = BorderStroke(1.dp, BorderSoft),
            colors = CardDefaults.cardColors(
                containerColor = MaterialTheme.colorScheme.surface
            ),
            elevation = CardDefaults.cardElevation(defaultElevation = 1.dp)
        ) { rowContent() }
    } else {
        rowContent()
    }

    if (showPicker && onDateSelected != null) {
        val pickerState = rememberDatePickerState()
        DatePickerDialog(
            onDismissRequest = { showPicker = false },
            confirmButton = {
                TextButton(onClick = {
                    pickerState.selectedDateMillis?.let { millis ->
                        // DatePicker 返回 UTC 零点毫秒，必须按 UTC 格式化，
                        // 否则非零时区会差一天
                        onDateSelected(
                            SimpleDateFormat("yyyy-MM-dd", Locale.US).apply {
                                timeZone = TimeZone.getTimeZone("UTC")
                            }.format(Date(millis))
                        )
                    }
                    showPicker = false
                }) { Text("确定") }
            },
            dismissButton = {
                TextButton(onClick = { showPicker = false }) { Text("取消") }
            }
        ) {
            DatePicker(state = pickerState)
        }
    }
}

/**
 * 统一提交确认弹窗（AI-APP-FIX-406）：标题 + 正文信息行 + 确认/取消按钮。
 * 合并入库/出库/盘点三份自绘实现。正文（仓库/往来单位/数量/警示行）各页不同，
 * 由调用方在 [text] 槽位组装；本组件固定弹窗骨架与按钮口径：
 * 20dp 圆角、确认按钮 12dp 圆角模块色、取消为 TextButton。
 *
 * @param confirmEnabled 提交前置校验（已选仓库/盘点单、非提交中），由调用方给出
 */
@Composable
fun WmsSubmitConfirmDialog(
    title: String,
    confirmLabel: String,
    onConfirm: () -> Unit,
    onDismiss: () -> Unit,
    accent: Color = Primary,
    confirmEnabled: Boolean = true,
    text: @Composable () -> Unit
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        shape = RoundedCornerShape(20.dp),
        title = { Text(title, fontWeight = FontWeight.SemiBold) },
        text = text,
        confirmButton = {
            val confirmBg = accent.readableOn(Color.White)
            Button(
                onClick = onConfirm,
                enabled = confirmEnabled,
                shape = RoundedCornerShape(12.dp),
                colors = ButtonDefaults.buttonColors(
                    containerColor = confirmBg,
                    contentColor = Color.White
                )
            ) {
                Text(confirmLabel)
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text("取消") }
        }
    )
}

/**
 * AI-MOB-OFFLINE-01：待同步作业横幅。
 *
 * 使用场景：断网提交时数据已暂存本地队列（[com.factory.wms.data.repository.OfflineQueueManager]），
 * 联网后自动补传。此横幅让作业员**明确知道数据没有丢**，可以放心离开继续下一单。
 *
 * ## 为什么必须区分「待同步」与「失败」（关键）
 *
 * 两者混用一个提示是危险的：
 * - 「待同步」= 数据安全，只是还没传上去 → 用户可以走开，不用重做
 * - 「失败」  = 重试已耗尽，需要人工介入 → 用户必须重做或找管理员
 *
 * 若把"待同步"显示成"提交失败"，用户会**重扫一遍**，反而制造重复单据。
 * 故 [failedCount] > 0 时文案与配色都升级为警示态，并提供人工重试入口。
 *
 * @param pendingCount 待自动补传条数
 * @param failedCount 重试耗尽、需人工处理的条数
 * @param onRetry 人工触发重试（重试全部失败记录并立即尝试补传）
 */
@Composable
fun PendingSyncBanner(
    pendingCount: Int,
    failedCount: Int,
    onRetry: () -> Unit,
    modifier: Modifier = Modifier,
    message: String? = null,
    canRetry: Boolean = true,
    needsReview: Boolean = false,
    readError: Boolean = false
) {
    if (pendingCount <= 0 && failedCount <= 0 && !needsReview && !readError) return

    val isFailed = failedCount > 0 || needsReview || readError
    val container = if (isFailed) ErrorContainer else WarningContainer
    val accent = (if (isFailed) Error else Warning).readableOn(container)

    Row(
        modifier = modifier
            .fillMaxWidth()
            .semantics { liveRegion = LiveRegionMode.Polite }
            .clip(RoundedCornerShape(10.dp))
            .background(container)
            .padding(horizontal = 12.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        Icon(
            if (isFailed) Icons.Outlined.ErrorOutline else Icons.Outlined.CloudSync,
            null,
            tint = accent,
            modifier = Modifier.size(16.dp)
        )
        Spacer(modifier = Modifier.width(8.dp))
        Column(modifier = Modifier.weight(1f)) {
            Text(
                when {
                    readError -> "离线状态暂不可用"
                    pendingCount > 0 && failedCount > 0 -> "$pendingCount 条待同步 · $failedCount 条需处理"
                    failedCount > 0 -> "$failedCount 条需处理"
                    pendingCount > 0 -> "$pendingCount 条待同步"
                    else -> "历史记录需核对"
                },
                color = accent,
                fontSize = 14.sp,
                fontWeight = FontWeight.SemiBold
            )
            Text(
                if (readError) {
                    "不能确认本地记录状态，请保留记录并核对"
                } else if (needsReview) {
                    "存在历史归属待核对记录，禁止自动补传；请联系管理员处理"
                } else message ?: if (isFailed) {
                    "记录已保留，请核对失败原因；历史归属不明的记录需联系管理员处理"
                } else {
                    "已暂存手机，尚待同步（尚未过账）；原账号连接原服务器时自动补传，无需重做"
                },
                color = accent,
                fontSize = 14.sp
            )
        }
        if (canRetry && !readError) {
            Spacer(modifier = Modifier.width(8.dp))
            TextButton(onClick = onRetry, modifier = Modifier.heightIn(min = 48.dp)) {
                Text("重试", color = accent, fontSize = 14.sp, fontWeight = FontWeight.Bold)
            }
        }
    }
}

/**
 * AI-APP-FIX-505：列表页下拉刷新统一容器。
 *
 * 此前各列表页刷新入口不一致（有的靠顶栏刷新图标、有的只能退出重进），
 * 现场最直觉的"下拉一下"反而处处没有。统一用本容器包裹列表区：
 * 下拉手势 → 触发 [onRefresh] → [isRefreshing] 归零后指示器自动收起。
 *
 * 约定：[isRefreshing] 只在"用户主动刷新"期间为 true（一般取
 * `isLoading && 列表非空`），首屏加载仍走骨架屏，避免骨架与刷新指示器叠加。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun WmsPullToRefreshBox(
    isRefreshing: Boolean,
    onRefresh: () -> Unit,
    modifier: Modifier = Modifier,
    content: @Composable BoxScope.() -> Unit
) {
    PullToRefreshBox(
        isRefreshing = isRefreshing,
        onRefresh = onRefresh,
        modifier = modifier,
        content = content
    )
}

/** 统一柔和筛选标签配色：未选中纯白轻卡，选中柔和主题浅底 + 高对比深色文字。 */
@Composable
fun wmsFilterChipColors(accent: Color = Primary): SelectableChipColors {
    val selectedBg = accent.copy(alpha = MaterialTheme.wmsColors.accentWashAlpha).compositeOver(CardBackground)
    val selectedFg = accent.readableOn(selectedBg)
    return FilterChipDefaults.filterChipColors(
        containerColor = CardBackground,
        labelColor = OnSurfaceVariant,
        iconColor = OnSurfaceVariant,
        selectedContainerColor = selectedBg,
        selectedLabelColor = selectedFg,
        selectedLeadingIconColor = selectedFg
    )
}

/** 统一柔和筛选标签描边：消除偏黑细线，改为柔和蓝灰 / 主题浅边。 */
@Composable
fun wmsFilterChipBorder(
    selected: Boolean,
    accent: Color = Primary,
    enabled: Boolean = true
): BorderStroke = FilterChipDefaults.filterChipBorder(
    enabled = enabled,
    selected = selected,
    borderColor = BorderSoft,
    selectedBorderColor = accent.copy(alpha = 0.30f),
    borderWidth = 1.dp,
    selectedBorderWidth = 1.dp
)

/** 统一纯白柔边输入框配色：纯白底 + 柔和蓝灰描边 + 主题焦点高亮。 */
@Composable
fun wmsOutlinedTextFieldColors(accent: Color = Primary): TextFieldColors =
    OutlinedTextFieldDefaults.colors(
        focusedContainerColor = CardBackground,
        unfocusedContainerColor = CardBackground,
        disabledContainerColor = SurfaceVariant.copy(alpha = 0.5f),
        focusedBorderColor = accent,
        unfocusedBorderColor = BorderSoft,
        focusedLabelColor = accent
    )

/**
 * Material 3 带浮动 label 的 [OutlinedTextField] 顶部固定预留 8.dp（OutlinedTextFieldTopPadding）。
 * 在 [Row](verticalAlignment = Alignment.CenterVertically) 中将此顶边距前置在左右 `-`/`+` 按钮外侧，
 * 可使按钮视觉中心在任意系统字体缩放下严格对齐输入框边框中心。
 */
internal val QuantityStepperButtonTopOffset = 8.dp

/**
 * 数量步进器行下方的全宽辅助/错误提示文案。
 * 移出 [OutlinedTextField] 的 supportingText 槽位，避免窄弹窗下提示折行撑高输入框底部、
 * 导致左右 `-`/`+` 按钮与输入框本体视觉错位。
 */
@Composable
internal fun QuantityStepperSupportingText(
    supportingText: String,
    isError: Boolean,
    modifier: Modifier = Modifier
) {
    Text(
        text = supportingText,
        style = MaterialTheme.typography.bodySmall,
        color = if (isError) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = modifier
            .fillMaxWidth()
            .padding(top = 4.dp, start = 4.dp, end = 4.dp)
    )
}

/**
 * 为可能含重复业务键的列表项生成稳定唯一 key：业务键在前 + 同键第 N 次出现序号。
 * 避免直接拼接列表 index 导致增删行时状态/动画错位，也避免重复业务键触发 LazyColumn 崩溃。
 */
internal fun <T> List<T>.stableOccurrenceKey(
    index: Int,
    baseKey: (T) -> String
): String {
    val currentBase = baseKey(this[index])
    var occurrence = 0
    for (i in 0 until index) {
        if (baseKey(this[i]) == currentBase) occurrence++
    }
    return "$currentBase#$occurrence"
}


