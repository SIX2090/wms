package com.factory.wms.ui.theme

import androidx.compose.ui.graphics.Color

// ── Primary ── 明亮现代云蓝工作台（2026-12 视觉焕新）
// 令牌名与引用关系保持不变，亮/暗切换由 ThemeTokens.kt 委托到 colorScheme / 语义色扩展。
internal val PalettePrimary = Color(0xFF1D5CE5)
val PrimaryLight = Color(0xFF8AB4FF)
val PrimaryDark = Color(0xFF1543B8)
internal val IdentityGradientEnd = Color(0xFF2266EB)
internal val PalettePrimaryContainer = Color(0xFFE8F0FF)
val OnPrimary = Color.White
// Darken translucent controls on white-text gradients; a white wash lowers contrast.
internal val GradientControlScrim = Color.Black.copy(alpha = 0.12f)
val OnPrimaryContainer = Color(0xFF0F2D7A)

// ── Secondary ── Warm Amber（模块/徽标点缀色，亮暗通用，不参与令牌映射）
val Secondary = Color(0xFFF59E0B)
val SecondaryLight = Color(0xFFFBBF24)
val SecondaryDark = Color(0xFFB45309)
val SecondaryContainer = Color(0xFFFFF3DF)
val OnSecondary = Color(0xFF1A1A1A)
val OnSecondaryContainer = Color(0xFF5C2D00)

// ── Tertiary ── Emerald Teal（清新翡翠青）
val Tertiary = Color(0xFF0B7A72)
val TertiaryLight = Color(0xFF6EE7D8)
val TertiaryDark = Color(0xFF0F766E)
val TertiaryContainer = Color(0xFFD6F5F0)
val OnTertiary = Color.White
val OnTertiaryContainer = Color(0xFF043834)

// ── Surface ── 清透浅云白画布 + 纯白卡片（经 ThemeTokens.kt 映射到 colorScheme）
internal val PaletteSurfaceVariant = Color(0xFFEDF2FA)
internal val PaletteBackground = Color(0xFFF4F7FC)
internal val PaletteCardBackground = Color.White

// ── On Surface ──
internal val PaletteOnSurface = Color(0xFF111827)
internal val PaletteOnSurfaceVariant = Color(0xFF475569)
internal val PaletteTextSecondary = Color(0xFF4F5E72)

// ── Divider / Border ── 轻盈细腻蓝灰分隔线与描边
internal val PaletteDividerSoft = Color(0xFFE7EDF6)
internal val PaletteBorderSoft = Color(0xFFDCE4F0)
internal val PaletteOutlineSoft = Color(0xFFCBD5E1)

// ── Status ──（亮色版；暗色版见 SemanticColors.kt DarkSemanticColors）
internal val PaletteSuccess = Color(0xFF047857)
internal val PaletteSuccessContainer = Color(0xFFD1FAE5)
internal val PaletteWarning = Color(0xFF92400E)
internal val PaletteWarningContainer = Color(0xFFFEF3C7)
internal val PaletteError = Color(0xFFC81E1E)
internal val PaletteErrorContainer = Color(0xFFFEE2E2)
internal val PaletteInfo = Color(0xFF1D4ED8)
internal val PaletteInfoContainer = Color(0xFFDBEAFE)

// ── Card Gradients ── 鲜活现代模块色（亮暗均保留，不映射）
// 扫码入库 - Azure Blue
val CardBlue = Color(0xFF2563EB)
val CardBlueLight = Color(0xFF60A5FA)
val CardBlueDark = Color(0xFF1D4ED8)

// 扫码出库 - Emerald Green
val CardGreen = Color(0xFF10B981)
val CardGreenLight = Color(0xFF34D399)
val CardGreenDark = Color(0xFF047857)

// 扫码查库存 - Vibrant Orange
val CardOrange = Color(0xFFF97316)
val CardOrangeLight = Color(0xFFFB923C)
val CardOrangeDark = Color(0xFFC2410C)

// 扫码盘点 - Modern Violet
val CardPurple = Color(0xFF8B5CF6)
val CardPurpleLight = Color(0xFFA78BFA)
val CardPurpleDark = Color(0xFF6D28D9)

// 扫码识别单据 - Fresh Teal
val CardTeal = Color(0xFF0D9488)
val CardTealLight = Color(0xFF5EEAD4)
val CardTealDark = Color(0xFF0F766E)

// 识物功能 - Coral Rose
val CardPink = Color(0xFFF43F5E)
val CardPinkLight = Color(0xFFFB7185)
val CardPinkDark = Color(0xFFBE123C)

// 期初库存 - Sky Cyan
val CardCyan = Color(0xFF06B6D4)
val CardCyanLight = Color(0xFF22D3EE)
val CardCyanDark = Color(0xFF0E7490)

// 物料档案 - Warm Amber
val CardAmber = Color(0xFFF59E0B)
val CardAmberLight = Color(0xFFFBBF24)
val CardAmberDark = Color(0xFFB45309)

// ── Dark Theme ── 深邃现代暗夜蓝灰（Theme.kt / SemanticColors.kt 使用）
internal val DarkSurface = Color(0xFF162033)
internal val DarkSurfaceVariant = Color(0xFF212E45)
internal val DarkBackground = Color(0xFF0E1525)
internal val DarkPrimaryContainer = Color(0xFF1E3358)
internal val DarkSecondaryContainer = Color(0xFF46331F)
internal val DarkTertiaryContainer = Color(0xFF123C38)
internal val DarkOnPrimary = Color(0xFF081C42)
internal val DarkOnSurface = Color(0xFFECF2FA)
internal val DarkOnSurfaceVariant = Color(0xFFAAB8CE)
internal val DarkOnSurfaceSecondary = Color(0xFFAAB8CE)
internal val DarkDividerSoft = Color(0xFF25344E)
internal val DarkBorderSoft = Color(0xFF304260)
internal val DarkOutlineSoft = Color(0xFF425678)
