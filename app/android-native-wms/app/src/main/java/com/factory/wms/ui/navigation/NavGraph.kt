package com.factory.wms.ui.navigation

import com.factory.wms.BuildConfig

import androidx.compose.animation.AnimatedContentTransitionScope
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.slideOutHorizontally
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.requiredWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowDownward
import androidx.compose.material.icons.filled.ArrowUpward
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.Person
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.outlined.ArrowDownward
import androidx.compose.material.icons.outlined.ArrowUpward
import androidx.compose.material.icons.outlined.Home
import androidx.compose.material.icons.outlined.Person
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material3.Icon
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationBarItemDefaults
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.compose.runtime.LaunchedEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.Alignment
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavBackStackEntry
import androidx.navigation.NavType
import androidx.navigation.NavHostController
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import androidx.navigation.navArgument
import com.factory.wms.data.api.AuthEventBus
import com.factory.wms.data.api.RetrofitClient
import com.factory.wms.data.model.WarehouseDto
import com.factory.wms.ui.components.GlobalQueueStatus
import com.factory.wms.ui.components.VoiceAssistantOverlay
import com.factory.wms.ui.screens.*
import com.factory.wms.ui.theme.Primary
import com.factory.wms.ui.theme.readableOn
import com.factory.wms.ui.theme.WmsDimens
import com.factory.wms.ui.viewmodel.ai.AiViewModel
import com.factory.wms.ui.viewmodel.ai.AssistantChatViewModel
import com.factory.wms.ui.viewmodel.ai.AssistantVoiceInputViewModel
import com.factory.wms.ui.viewmodel.archive.MaterialArchiveViewModel
import com.factory.wms.ui.viewmodel.auth.AuthViewModel
import com.factory.wms.ui.viewmodel.home.HomeViewModel
import com.factory.wms.ui.viewmodel.list.OrderListViewModel
import com.factory.wms.ui.viewmodel.opening.OpeningStockViewModel
import com.factory.wms.ui.viewmodel.report.InOutDetailReportViewModel
import com.factory.wms.ui.viewmodel.report.StockLedgerReportViewModel
import com.factory.wms.ui.viewmodel.report.ReportViewModel
import com.factory.wms.ui.viewmodel.report.StockDailyReportViewModel
import com.factory.wms.ui.viewmodel.scan.ScanViewModel
import com.factory.wms.ui.viewmodel.stocktake.StocktakeRecordViewModel
import com.factory.wms.ui.viewmodel.voice.VoiceCommandViewModel
import com.factory.wms.ui.viewmodel.voice.VoiceOutDraftViewModel

/** 底部 Tab 命中的一级路由：这些页面显示底部导航栏。 */
private val bottomTabRoutes = setOf(
    Screen.Home.route,
    Screen.Inbound.route,
    Screen.Outbound.route,
    Screen.StockQuery.route,
    Screen.Profile.route
)

/** All first-level entry points share one saved back stack per destination. */
internal fun NavHostController.navigatePrimary(route: String) {
    require(route in bottomTabRoutes)
    navigate(route) {
        popUpTo(Screen.Home.route) { saveState = true }
        launchSingleTop = true
        restoreState = true
    }
}

/** 底部 Tab 定义。 */
internal data class BottomTab(
    val screen: Screen,
    val label: String,
    val selectedIcon: ImageVector,
    val unselectedIcon: ImageVector
)

/** 下钻路由的两个可选参数：wid = 仓库 id，wname = 仓库名（标题展示用）。 */
private fun overviewDrilldownArgs() = listOf(
    navArgument("wid") { type = NavType.StringType; defaultValue = "" },
    navArgument("wname") { type = NavType.StringType; defaultValue = "" }
)

/**
 * 导航转场时长（2026-12-05）。220ms：比 navigation-compose 默认的 700ms 淡入快三倍，
 * 现场连续翻页不拖节奏；同时足够长，仍能看出"往里走/往回退"的方向。
 */
private const val NAV_TRANSITION_MS = 220

/**
 * 本次跳转是否发生在两个底部 Tab 之间。
 *
 * Tab 是并列关系（首页/入库/出库/查库存/我的），滑动会暗示层级，所以只淡入；
 * 其余（下钻到二级页、返回）加一个 1/12 屏宽的微滑动保留方向感。
 * 仅影响转场期间的位移与透明度，不改变任何布局尺寸。
 */
private fun AnimatedContentTransitionScope<NavBackStackEntry>.isBottomTabSwitch(): Boolean =
    initialState.destination.route in bottomTabRoutes &&
        targetState.destination.route in bottomTabRoutes

/**
 * 把仓库名等明文拼进路由前做转义。
 *
 * 仓库名可能含 `/`、`?`、空格、中文——直接拼进 route 会被 Navigation 当成
 * 路径分隔或参数起始符，导致下钻页拿到错误参数甚至匹配不到目的地。
 * `Uri.encode` 保留 `/`，所以这里显式把它换成 `%2F`（同出库页合同号的
 * 拼参处理口径一致）。
 */
private fun encodeQueryValue(raw: String?): String =
    android.net.Uri.encode(raw.orEmpty()).replace("/", "%2F")

internal data class MobileCapabilities(
    val canDirectInbound: Boolean,
    val canDirectOutbound: Boolean,
    val canStocktake: Boolean,
    val canOpeningStockEdit: Boolean,
    val canDocumentOcr: Boolean,
    val canObjectRecognize: Boolean,
    val canVoiceOutDraft: Boolean,
    val canAssistantChat: Boolean,
    val canWriteMaterialImages: Boolean = false,
    val canPrintMaterialLabels: Boolean = false
) {
    fun isCardVisible(screen: Screen): Boolean = when (screen) {
        Screen.Inbound -> canDirectInbound
        Screen.Outbound -> canDirectOutbound
        Screen.Stocktake, Screen.StocktakeRecord -> canStocktake
        Screen.DocumentOcr -> canDocumentOcr
        Screen.ObjectRecognize -> canObjectRecognize
        Screen.AssistantChat -> canAssistantChat
        else -> true
    }

    companion object {
        /**
         * AND-DEF-08：严格按当前账号角色与服务端实际启用能力过滤前端入口（绝不为消除 403 扩大授权）。
         * role 为空且 serverCapabilities 为空仅出现在 UI 预览/基准测试默认参数中，保持全显以兼容既有视觉基线测试。
         */
        fun resolve(role: String, serverCapabilities: Map<String, Boolean>? = null): MobileCapabilities {
            val normalized = role.trim().lowercase()
            if (normalized.isEmpty() && serverCapabilities == null) {
                return MobileCapabilities(
                    canDirectInbound = true,
                    canDirectOutbound = true,
                    canStocktake = true,
                    canOpeningStockEdit = true,
                    canDocumentOcr = true,
                    canObjectRecognize = true,
                    canVoiceOutDraft = true,
                    canAssistantChat = true
                )
            }
            val isAdmin = normalized == "admin"
            val isWarehouseWriter = normalized in setOf("admin", "warehouse")
            val directIn = serverCapabilities?.get("direct_inbound") ?: isWarehouseWriter
            val directOut = serverCapabilities?.get("direct_outbound") ?: isWarehouseWriter
            val stocktake = serverCapabilities?.get("stocktake") ?: isWarehouseWriter
            val openingEdit = serverCapabilities?.get("opening_stock_edit") ?: isWarehouseWriter
            // AI 能力以服务端真实灰度为准；旧服务端未下发 capabilities 时仅管理员默认可见，避免非管理员误入 403。
            val docOcr = serverCapabilities?.get("document_ocr") ?: isAdmin
            val objRec = serverCapabilities?.get("object_recognize") ?: isAdmin
            val voiceOut = serverCapabilities?.get("voice_out_draft") ?: isAdmin
            val assistant = serverCapabilities?.get("assistant_chat") ?: isAdmin
            return MobileCapabilities(
                canDirectInbound = directIn,
                canDirectOutbound = directOut,
                canStocktake = stocktake,
                canOpeningStockEdit = openingEdit,
                canDocumentOcr = docOcr,
                canObjectRecognize = objRec,
                canVoiceOutDraft = voiceOut,
                canAssistantChat = assistant,
                canWriteMaterialImages = serverCapabilities?.get("material_image_write") == true,
                canPrintMaterialLabels = serverCapabilities?.get("material_label_print") == true
            )
        }
    }
}

@Composable
private fun UnavailableMobileRoute(message: String, navController: NavHostController, fallback: String) {
    val context = androidx.compose.ui.platform.LocalContext.current
    LaunchedEffect(message, fallback) {
        android.widget.Toast.makeText(context, message, android.widget.Toast.LENGTH_SHORT).show()
        if (!navController.popBackStack(fallback, inclusive = false)) {
            val unavailable = navController.currentDestination?.id
            navController.navigate(fallback) {
                unavailable?.let { popUpTo(it) { inclusive = true } }
                launchSingleTop = true
            }
        }
    }
}

internal fun canDirectInboundForRole(role: String): Boolean {
    val normalized = role.trim().lowercase()
    return normalized.isEmpty() || normalized in setOf("admin", "warehouse")
}

internal fun canDirectOutboundForRole(role: String): Boolean {
    val normalized = role.trim().lowercase()
    return normalized.isEmpty() || normalized in setOf("admin", "warehouse")
}

@Composable
internal fun bottomTabs(): List<BottomTab> = listOf(
    BottomTab(Screen.Home, "首页", Icons.Filled.Home, Icons.Outlined.Home),
    BottomTab(Screen.Inbound, "入库", Icons.Filled.ArrowDownward, Icons.Outlined.ArrowDownward),
    BottomTab(Screen.Outbound, "出库", Icons.Filled.ArrowUpward, Icons.Outlined.ArrowUpward),
    BottomTab(Screen.StockQuery, "查库存", Icons.Filled.Search, Icons.Outlined.Search),
    BottomTab(Screen.Profile, "我的", Icons.Filled.Person, Icons.Outlined.Person)
)

@Composable
internal fun bottomTabsForRole(role: String): List<BottomTab> =
    bottomTabs().filter { tab ->
        when (tab.screen) {
            Screen.Inbound -> canDirectInboundForRole(role)
            Screen.Outbound -> canDirectOutboundForRole(role)
            else -> true
        }
    }

@Composable
fun AppNavGraph(navController: NavHostController = rememberNavController()) {

    // BUG-2026-09-14-032（本次修复的根因）：此处**不得**再饿汉创建全部 ViewModel。
    //
    // 历史：本函数原先在这里一次性创建 14 个 ViewModel，导致「App 启动组合期」就构造了
    // 所有页面的 ViewModel（含语音/AI/期初/报表等用户可能从不打开的页面，以及 4 个
    // ScanViewModel 副本）。三个具体危害：
    //   1) **崩溃放大**：任一 VM 构造期抛异常 = 整个进程闪退（BUG-2026-09-14-029 的
    //      ScanViewModel 崩溃就是被这里放大成"打开应用即闪退"的）；
    //   2) **启动开销与内存常驻**：14 个 VM 及其依赖的 Repository/DAO/协程作用域全部常驻；
    //   3) **竞态温床**：VM 在"会话尚未还原"时就被构造，init 里发起网络请求必然读到空
    //      baseUrl。BUG-2026-08-24-006 已记录过这个竞态（ReportViewModel 报表报错），
    //      当时只给 ReportViewModel 打了"不在 init 加载"的局部补丁，**根因（饿汉创建）
    //      从未消除**——本次一并根治。
    //
    // 现方案：只有 authViewModel 保留在顶层（startDestination 需读其 isLoggedIn 状态，
    // 且它必须在导航建立前就存在）；其余全部下沉到各自 composable 路由内按需创建。
    // 路由内 `viewModel()` 的宿主是 Activity 级 ViewModelStore，同一 key 在跨路由时
    // **复用同一实例**，故：
    //   - 4 个 ScanViewModel 用不同 key，切换页面各自独立（与修复前语义一致）；
    //   - 语音悬浮层、AI 双页面共用等跨路由共享场景，key 相同 → 实例相同，语义不变。
    val authViewModel: AuthViewModel = viewModel()

    // AI-VOICE-OUT-F01：语音建单草稿预填出库页。
    // 出库页消费后立即清空，避免重复累加。
    var voicePrefillLines by remember { mutableStateOf<List<Pair<String, Double>>>(emptyList()) }
    var voiceDraftOrderNo by remember { mutableStateOf<String?>(null) }
    // AI-APP-FIX-507：识物结果"查该物料库存"CTA 预填查库存页
    // （与 voicePrefillLines 同一套跨屏传值惯例，查库存页消费后即清空）
    var stockQueryPrefillCode by remember { mutableStateOf<String?>(null) }

    val authState by authViewModel.uiState.collectAsStateWithLifecycle()
    var homeWarehouseId by androidx.compose.runtime.saveable.rememberSaveable(
        authState.isLoggedIn, authState.baseUrl, authState.username
    ) { mutableStateOf<String?>(null) }
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    DisposableEffect(lifecycle, authState.isLoggedIn) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_RESUME) authViewModel.refreshCapabilities()
        }
        lifecycle.addObserver(observer)
        onDispose { lifecycle.removeObserver(observer) }
    }
    val caps = MobileCapabilities.resolve(authState.role, authState.capabilities)

    // 会话异步恢复期间先渲染纯背景占位，避免已登录用户冷启动闪现一下登录页。
    if (authState.isRestoringSession) {
        Box(
            modifier = Modifier
                .fillMaxSize()
                .background(com.factory.wms.ui.theme.Background)
        )
        return
    }

    // 会话异步恢复时保留 NavHost 的启动目的地，避免重建已恢复的返回栈。
    val startDestination = remember { if (authState.isLoggedIn) Screen.Home.route else Screen.Login.route }

    // 当前目标路由，用于决定是否显示底部 Tab
    val navBackStackEntry by navController.currentBackStackEntryAsState()
    val currentRoute = navBackStackEntry?.destination?.route
    val showBottomBar = currentRoute in bottomTabRoutes

    // Listen for 401 unauthorized events and navigate to login
    LaunchedEffect(Unit) {
        AuthEventBus.unauthorizedEvents.collect {
            navController.navigate(Screen.Login.route) {
                popUpTo(0) { inclusive = true }
            }
        }
    }

    Box(modifier = Modifier.fillMaxSize()) {
        Scaffold(
            containerColor = com.factory.wms.ui.theme.Background,
            bottomBar = {
                Column {
                    if (authState.isLoggedIn && currentRoute != Screen.Login.route) {
                        if (currentRoute !in setOf(Screen.Inbound.route, Screen.Outbound.route, Screen.Stocktake.route)) {
                            // 2026-12-05：「我的」页无作业上下文，仅有待同步/失败记录时才占位。
                            GlobalQueueStatus(
                                RetrofitClient.sessionSnapshot(),
                                onlyWhenPending = currentRoute == Screen.Profile.route
                            )
                        } else {
                            GlobalQueueStatus(RetrofitClient.sessionSnapshot(), receiptsOnly = true)
                        }
                    }
                    if (showBottomBar) {
                        WmsBottomBar(
                            currentRoute = currentRoute,
                            tabs = bottomTabsForRole(authState.role).filter { tab ->
                                when (tab.screen) {
                                    Screen.Inbound -> caps.canDirectInbound
                                    Screen.Outbound -> caps.canDirectOutbound
                                    else -> true
                                }
                            },
                            onTabSelected = { screen ->
                                navController.navigatePrimary(screen.route)
                            }
                        )
                    }
                }
            }
        ) { innerPadding ->
            NavHost(
                navController = navController,
                startDestination = startDestination,
                modifier = Modifier
                    .padding(bottom = innerPadding.calculateBottomPadding())
                    .consumeWindowInsets(PaddingValues(bottom = innerPadding.calculateBottomPadding())),
                // 2026-12-05：轻量转场（220ms）。底栏 Tab 互切只淡入，其余加 1/12 屏宽微滑动。
                // 只改转场期间的位移/透明度，不参与测量，不影响任何布局或截图断言。
                enterTransition = {
                    if (isBottomTabSwitch()) fadeIn(tween(NAV_TRANSITION_MS))
                    else fadeIn(tween(NAV_TRANSITION_MS)) +
                        slideInHorizontally(tween(NAV_TRANSITION_MS)) { it / 12 }
                },
                exitTransition = {
                    if (isBottomTabSwitch()) fadeOut(tween(NAV_TRANSITION_MS))
                    else fadeOut(tween(NAV_TRANSITION_MS)) +
                        slideOutHorizontally(tween(NAV_TRANSITION_MS)) { -it / 12 }
                },
                popEnterTransition = {
                    if (isBottomTabSwitch()) fadeIn(tween(NAV_TRANSITION_MS))
                    else fadeIn(tween(NAV_TRANSITION_MS)) +
                        slideInHorizontally(tween(NAV_TRANSITION_MS)) { -it / 12 }
                },
                popExitTransition = {
                    if (isBottomTabSwitch()) fadeOut(tween(NAV_TRANSITION_MS))
                    else fadeOut(tween(NAV_TRANSITION_MS)) +
                        slideOutHorizontally(tween(NAV_TRANSITION_MS)) { it / 12 }
                }
            ) {
                composable(Screen.Login.route) {
                    LoginScreen(
                        viewModel = authViewModel,
                        onLoginSuccess = {
                            navController.navigate(Screen.Home.route) {
                                popUpTo(Screen.Login.route) { inclusive = true }
                            }
                        }
                    )
                }

                composable(Screen.Home.route) {
                    // 首页 Overview 需读 VM 的 selectedWarehouseId/warehouse 拼下钻参数，
                    // 故在路由内先取实例再传给 Screen（同一 key，跨重组复用）。
                    val homeViewModel: HomeViewModel = viewModel()
                    val homeState by homeViewModel.uiState.collectAsStateWithLifecycle()
                    LaunchedEffect(homeState.selectedWarehouseId) {
                        if (homeState.selectedWarehouseId == null && homeWarehouseId != null) {
                            homeViewModel.selectWarehouse(homeWarehouseId)
                        } else {
                            homeWarehouseId = homeState.selectedWarehouseId
                        }
                    }
                    HomeScreen(
                        authViewModel = authViewModel,
                        homeViewModel = homeViewModel,
                        onWarehouseChanged = { homeWarehouseId = it },
                        onNavigate = { screen ->
                            homeWarehouseId = homeViewModel.uiState.value.selectedWarehouseId
                            if (screen.route in bottomTabRoutes) {
                                navController.navigatePrimary(screen.route)
                            } else {
                                // 下钻路由需要从首页带上当前仓库（后端按仓隔离，
                                // 缺仓库会回退服务端默认仓，与首页口径不一致）
                                navController.navigate(
                                    when (screen) {
                                        Screen.TodayInbound, Screen.TodayOutbound, Screen.PendingOutbound,
                                        Screen.OverviewOrders, Screen.OverviewAlerts -> {
                                            val wid = homeViewModel.uiState.value.selectedWarehouseId.orEmpty()
                                            val wname = homeViewModel.uiState.value.dashboard?.warehouse.orEmpty()
                                            screen.route
                                                .replace("{wid}", encodeQueryValue(wid))
                                                .replace("{wname}", encodeQueryValue(wname))
                                                .replace("{date}", encodeQueryValue(homeState.dashboard?.date.orEmpty()))
                                        }
                                        else -> screen.route
                                    }
                                )
                            }
                        }
                    )
                }

                composable(Screen.Inbound.route) {
                    if (!canDirectInboundForRole(authState.role) || !caps.canDirectInbound) {
                        Box(
                            modifier = Modifier.fillMaxSize().padding(24.dp),
                            contentAlignment = Alignment.Center
                        ) {
                            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                                Text(
                                    text = "当前账号无直接入库权限",
                                    style = MaterialTheme.typography.titleMedium,
                                    fontWeight = FontWeight.SemiBold
                                )
                                Text(
                                    text = "仅管理员或仓管角色可在手机端直接入库过账。",
                                    style = MaterialTheme.typography.bodyMedium,
                                    modifier = Modifier.padding(top = 8.dp, bottom = 16.dp)
                                )
                                androidx.compose.material3.Button(onClick = { navController.popBackStack() }) {
                                    Text("返回")
                                }
                            }
                        }
                    } else {
                        // BUG-2026-10-04-001：ScanViewModel 为 (Application, Long) 两参构造，
                        // 无工厂 viewModel() 反射创建必然闪退，必须传 Factory（下同 3 处）
                        val inboundScanViewModel: ScanViewModel = viewModel(key = "inbound_scan", factory = ScanViewModel.Factory)
                        InboundScreen(
                            viewModel = inboundScanViewModel,
                            homeWarehouseId = homeWarehouseId,
                            onBack = { navController.popBackStack() }
                        )
                    }
                }

                composable(Screen.Outbound.route) {
                    if (!canDirectOutboundForRole(authState.role)) {
                        Box(
                            modifier = Modifier.fillMaxSize().padding(24.dp),
                            contentAlignment = Alignment.Center
                        ) {
                            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                                Text(
                                    text = "当前账号无直接出库权限",
                                    style = MaterialTheme.typography.titleMedium,
                                    fontWeight = FontWeight.SemiBold
                                )
                                Text(
                                    text = "生产角色不能在手机端直接出库扣库存，请在电脑端提交领料草稿或按工单领料流程办理。",
                                    style = MaterialTheme.typography.bodyMedium,
                                    modifier = Modifier.padding(top = 8.dp, bottom = 16.dp)
                                )
                                androidx.compose.material3.Button(onClick = { navController.popBackStack() }) {
                                    Text("返回")
                                }
                            }
                        }
                    } else if (!caps.canDirectOutbound) {
                        Box(
                            modifier = Modifier.fillMaxSize().padding(24.dp),
                            contentAlignment = Alignment.Center
                        ) {
                            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                                Text(
                                    text = "当前账号无直接出库权限",
                                    style = MaterialTheme.typography.titleMedium,
                                    fontWeight = FontWeight.SemiBold
                                )
                                Text(
                                    text = "服务端未对当前账号开放手机端直接出库权限。",
                                    style = MaterialTheme.typography.bodyMedium,
                                    modifier = Modifier.padding(top = 8.dp, bottom = 16.dp)
                                )
                                androidx.compose.material3.Button(onClick = { navController.popBackStack() }) {
                                    Text("返回")
                                }
                            }
                        }
                    } else {
                        val outboundScanViewModel: ScanViewModel = viewModel(key = "outbound_scan", factory = ScanViewModel.Factory)
                        // 2026-12-05：语音 UI 关闭（VOICE_UI_ENABLED=false，当前默认）时不再实例化
                        // 语音建单草稿 VM——原先无条件 viewModel()，语音关闭也白付一次构造与常驻。
                        // 回写回调同步门禁为 null，出库页换仓不会写到一个不存在的语音流程。
                        val voiceDraftViewModel: VoiceOutDraftViewModel? =
                            if (BuildConfig.VOICE_UI_ENABLED) viewModel() else null
                        OutboundScreen(
                            viewModel = outboundScanViewModel,
                            homeWarehouseId = homeWarehouseId,
                            onBack = { navController.popBackStack() },
                            voicePrefillLines = voicePrefillLines,
                            onVoicePrefillConsumed = { voicePrefillLines = emptyList() },
                            voiceDraftOrderNo = voiceDraftOrderNo,
                            onDismissVoiceDraft = { voiceDraftOrderNo = null },
                            // 出库页换仓 → 单向回写语音建单流程，保证草稿仓库与界面一致
                            onVoiceWarehouseChanged = voiceDraftViewModel?.let { vm ->
                                { warehouse: WarehouseDto -> vm.selectWarehouse(warehouse) }
                            }
                        )
                    }
                }

                composable(Screen.StockQuery.route) {
                    val stockQueryViewModel: ScanViewModel = viewModel(key = "stock_query", factory = ScanViewModel.Factory)
                    StockQueryScreen(
                        viewModel = stockQueryViewModel,
                        homeWarehouseId = homeWarehouseId,
                        onBack = { navController.popBackStack() },
                        prefillCode = stockQueryPrefillCode,
                        onPrefillConsumed = { stockQueryPrefillCode = null }
                    )
                }

                composable(Screen.Stocktake.route) {
                    if (!caps.canStocktake) {
                        Box(
                            modifier = Modifier.fillMaxSize().padding(24.dp),
                            contentAlignment = Alignment.Center
                        ) {
                            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                                Text(
                                    text = "当前账号无手机盘点权限",
                                    style = MaterialTheme.typography.titleMedium,
                                    fontWeight = FontWeight.SemiBold
                                )
                                Text(
                                    text = "仅管理员或仓管角色可提交手机扫码盘点。",
                                    style = MaterialTheme.typography.bodyMedium,
                                    modifier = Modifier.padding(top = 8.dp, bottom = 16.dp)
                                )
                                androidx.compose.material3.Button(onClick = { navController.popBackStack() }) {
                                    Text("返回")
                                }
                            }
                        }
                    } else {
                        val stocktakeViewModel: ScanViewModel = viewModel(key = "stocktake", factory = ScanViewModel.Factory)
                        StocktakeScreen(
                            viewModel = stocktakeViewModel,
                            homeWarehouseId = homeWarehouseId,
                            onBack = { navController.popBackStack() },
                            onRecognize = if (caps.canObjectRecognize) ({ navController.navigate(Screen.StocktakeRecognize.route) }) else null
                        )
                    }
                }

                composable(Screen.OpeningStock.route) {
                    val openingStockViewModel: OpeningStockViewModel = viewModel()
                    OpeningStockScreen(
                        viewModel = openingStockViewModel,
                        homeWarehouseId = homeWarehouseId,
                        canEdit = caps.canOpeningStockEdit,
                        onBack = { navController.popBackStack() }
                    )
                }

                composable(Screen.DocumentOcr.route) {
                    if (!caps.canDocumentOcr) {
                        UnavailableMobileRoute("当前账号未开放此功能", navController, Screen.Home.route)
                        return@composable
                    }
                    val aiViewModel: AiViewModel = viewModel()
                    DocumentOcrScreen(
                        viewModel = aiViewModel,
                        onBack = { navController.popBackStack() }
                    )
                }

                // AI-ASSISTANT-MOBILE-001：AI 助手聊天页（VM 惰性创建，同 OCR 路由惯例）
                composable(Screen.AssistantChat.route) {
                    if (!caps.canAssistantChat) {
                        UnavailableMobileRoute("当前账号未开放此功能", navController, Screen.Home.route)
                        return@composable
                    }
                    val assistantChatViewModel: AssistantChatViewModel = viewModel()
                    val assistantVoiceViewModel: AssistantVoiceInputViewModel = viewModel()
                    AssistantChatScreen(
                        viewModel = assistantChatViewModel,
                        voiceViewModel = assistantVoiceViewModel,
                        onBack = { navController.popBackStack() }
                    )
                }

                composable(Screen.ObjectRecognize.route) {
                    if (!caps.canObjectRecognize) {
                        UnavailableMobileRoute("当前账号未开放此功能", navController, Screen.Home.route)
                        return@composable
                    }
                    val aiViewModel: AiViewModel = viewModel()
                    ObjectRecognizeScreen(
                        viewModel = aiViewModel,
                        onBack = { navController.popBackStack() },
                        // AI-APP-FIX-507：识别结果 CTA——预填编码跳查库存
                        onQueryStock = { code ->
                            stockQueryPrefillCode = code
                            navController.navigatePrimary(Screen.StockQuery.route)
                        }
                    )
                }

                composable(Screen.StocktakeRecognize.route) { entry ->
                    val parent = remember(entry) { runCatching { navController.getBackStackEntry(Screen.Stocktake.route) }.getOrNull() }
                    if (!caps.canObjectRecognize || !caps.canStocktake || parent == null) {
                        UnavailableMobileRoute("请使用普通扫码盘点，重新核对仓库与批次", navController,
                            if (caps.canStocktake) Screen.Stocktake.route else Screen.Home.route)
                        return@composable
                    }
                    val aiViewModel: AiViewModel = viewModel()
                    val stocktakeViewModel: ScanViewModel = viewModel(viewModelStoreOwner = parent,
                        key = "stocktake", factory = ScanViewModel.Factory)
                    StocktakeRecognizeScreen(
                        aiViewModel = aiViewModel,
                        scanViewModel = stocktakeViewModel,
                        onBack = { navController.popBackStack() }
                    )
                }

                composable(Screen.MaterialArchive.route) {
                    val materialArchiveViewModel: MaterialArchiveViewModel = viewModel()
                    MaterialArchiveSearchScreen(
                        viewModel = materialArchiveViewModel,
                        onBack = { navController.popBackStack() },
                        onOpenDetail = { material ->
                            material.id?.takeIf { it > 0 }?.let { id ->
                                navController.navigate("${Screen.MaterialArchiveDetail.route}/$id")
                            }
                        }
                    )
                }

                composable(
                    route = "${Screen.MaterialArchiveDetail.route}/{materialId}",
                    arguments = listOf(navArgument("materialId") { type = NavType.IntType })
                ) { entry ->
                    val materialArchiveViewModel: MaterialArchiveViewModel = viewModel()
                    MaterialArchiveDetailRoute(
                        materialId = entry.arguments?.getInt("materialId") ?: 0,
                        isLoggedIn = authState.isLoggedIn,
                        canWriteImages = caps.canWriteMaterialImages,
                        canPrintLabels = caps.canPrintMaterialLabels,
                        viewModel = materialArchiveViewModel,
                        onBack = { navController.popBackStack() }
                    )
                }

                composable(
                    route = Screen.OverviewAlerts.route,
                    arguments = overviewDrilldownArgs()
                ) { entry ->
                    val overviewListViewModel: OrderListViewModel = viewModel(key = "overview_list")
                    OverviewListScreen(
                        target = OverviewTarget.ALERT,
                        viewModel = overviewListViewModel,
                        warehouseId = entry.arguments?.getString("wid").orEmpty(),
                        warehouseName = entry.arguments?.getString("wname").orEmpty(),
                        onBack = { navController.popBackStack() }
                    )
                }

                listOf(Screen.OverviewOrders, Screen.PendingOutbound, Screen.TodayInbound, Screen.TodayOutbound).forEach { screen ->
                    val today = screen == Screen.TodayInbound || screen == Screen.TodayOutbound
                    composable(
                        route = screen.route,
                        arguments = if (today) overviewDrilldownArgs() + navArgument("date") {
                            type = NavType.StringType
                            defaultValue = ""
                        } else overviewDrilldownArgs()
                    ) { entry ->
                        val overviewListViewModel: OrderListViewModel = viewModel(key = "overview_list")
                        OverviewListScreen(
                            target = OverviewTarget.PENDING_ORDERS,
                            viewModel = overviewListViewModel,
                            warehouseId = entry.arguments?.getString("wid").orEmpty(),
                            warehouseName = entry.arguments?.getString("wname").orEmpty(),
                            outbound = screen == Screen.PendingOutbound || screen == Screen.TodayOutbound,
                            businessDate = if (today) entry.arguments?.getString("date").orEmpty() else null,
                            onBack = { navController.popBackStack() }
                        )
                    }
                }

                composable(Screen.DailyReport.route) {
                    val reportViewModel: ReportViewModel = viewModel()
                    reportViewModel.initialWarehouseId = homeWarehouseId
                    DailyReportScreen(
                        viewModel = reportViewModel,
                        onBack = { navController.popBackStack() }
                    )
                }

                composable(Screen.StockDailyReport.route) {
                    val stockDailyReportViewModel: StockDailyReportViewModel = viewModel()
                    stockDailyReportViewModel.initialWarehouseId = homeWarehouseId
                    StockDailyReportScreen(
                        viewModel = stockDailyReportViewModel,
                        onBack = { navController.popBackStack() }
                    )
                }

                composable(Screen.InOutDetailReport.route) {
                    val inOutDetailReportViewModel: InOutDetailReportViewModel = viewModel()
                    inOutDetailReportViewModel.initialWarehouseId = homeWarehouseId
                    InOutDetailReportScreen(
                        viewModel = inOutDetailReportViewModel,
                        onBack = { navController.popBackStack() }
                    )
                }

                composable(Screen.StockLedgerReport.route) {
                    val stockLedgerReportViewModel: StockLedgerReportViewModel = viewModel()
                    stockLedgerReportViewModel.initialWarehouseId = homeWarehouseId
                    StockLedgerReportScreen(
                        viewModel = stockLedgerReportViewModel,
                        onBack = { navController.popBackStack() }
                    )
                }

                composable(Screen.StocktakeRecord.route) {
                    val stocktakeRecordViewModel: StocktakeRecordViewModel = viewModel()
                    StocktakeRecordScreen(
                        viewModel = stocktakeRecordViewModel,
                        onBack = { navController.popBackStack() }
                    )
                }

                composable(Screen.Profile.route) {
                    ProfileScreen(
                        authViewModel = authViewModel,
                        onLogout = {
                            navController.navigate(Screen.Login.route) {
                                popUpTo(0) { inclusive = true }
                            }
                        }
                    )
                }
            }
        }

        // 语音助手悬浮层，仅登录态显示。
        // BUG-2026-09-14-032：语音 VM 惰性创建——未登录时完全不构造（原实现无条件饿汉
        // 创建，未登录也用不上、白占内存与构造开销）。
        // 这里不用 `remember { viewModel() }`：若取出「首次 recall 的实例」在后续重组被
        // 丢弃，会与 ViewModelStore 中的实例脱节。直接在各调用点用 `viewModel<T>()` ——
        // 它就是 ViewModelStore 的按 key 查表，本身是 O(1) 且幂等，无需额外的 remember。
        // 与 Outbound 路由内的 voiceDraftViewModel 类型相同 → 同一 ViewModelStore key
        // → **共享同一实例**，语音建单草稿与出库页读写的是同一份状态（语义未变）。
        // AUDIT-2026-10-07-P2：AI 助手聊天页隐藏悬浮语音球。聊天页输入区有自己的
        // 语音输入（AssistantVoiceInputViewModel），悬浮球（VoiceCommandViewModel）
        // 此时仍可点 → 两个引擎同时抢麦克风，录音互相干扰/失败。进聊天页时隐藏，
        // 语音 UI 启用时返回其他页面自动恢复；当前按用户要求统一隐藏。
        // AI-MOB-VOICE-F01-UI-HIDE-001：统一隐藏语音入口，不构造悬浮层及其引擎。
        if (authState.isLoggedIn && currentRoute != Screen.AssistantChat.route && BuildConfig.VOICE_UI_ENABLED) {
            VoiceAssistantOverlay(
                voiceViewModel = viewModel(),
                voiceDraftViewModel = viewModel(),
                authViewModel = authViewModel,
                navController = navController,
                onDraftCreated = { orderNo, lines ->
                    // 语音建单成功 → 预填出库页并跳过去核对（提交/完成仍由人工在出库页执行）
                    voicePrefillLines = lines
                    voiceDraftOrderNo = orderNo.takeIf { it.isNotBlank() }
                    navController.navigatePrimary(Screen.Outbound.route)
                }
            )
        }
    }
}

/** 底部 Tab 导航栏。 */
@Composable
internal fun WmsBottomBar(
    currentRoute: String?,
    tabs: List<BottomTab>,
    onTabSelected: (Screen) -> Unit
) {
    BoxWithConstraints {
        val density = LocalDensity.current
        val measurer = rememberTextMeasurer()
        val labelStyle = MaterialTheme.typography.labelMedium.copy(fontSize = 14.sp)
        val requestedWidths = tabs.map { tab ->
            val natural = measurer.measure(tab.label, style = labelStyle.copy(fontWeight = FontWeight.SemiBold),
                softWrap = false).size.width
            maxOf(WmsDimens.TouchTargetMin, with(density) { natural.toDp() } + WmsDimens.SpaceSm)
        }
        // 宽度足够时按标签实际宽度分配，避免 360dp/2x 下「查库存」被均分挤成单字换行；
        // 仅在极窄屏总宽不足（如 320dp/2x）时退回均分，保护两字标签不折行。
        val totalRequested = requestedWidths.fold(0.dp) { acc, w -> acc + w }
        val allocatedWeights = if (density.fontScale >= 1.8f && totalRequested > maxWidth) {
            List(tabs.size) { 1f }
        } else {
            requestedWidths.map { it.value }
        }
        val totalWidth = allocatedWeights.sum()
        val labelWidths = allocatedWeights.map {
            (maxWidth * (it / totalWidth) - WmsDimens.SpaceSm).coerceAtLeast(0.dp)
        }
        val labelHeightPx = tabs.mapIndexed { index, tab ->
            val labelConstraints = Constraints(maxWidth = with(density) { labelWidths[index].roundToPx() }.coerceAtLeast(1))
            measurer.measure(tab.label, style = labelStyle.copy(fontWeight = FontWeight.SemiBold),
                constraints = labelConstraints).size.height
        }.maxOrNull() ?: 0
        val labelHeight = with(density) { labelHeightPx.toDp() }
        val navigationBackground = MaterialTheme.colorScheme.surface
        val selectedForeground = Primary.readableOn(navigationBackground)
        val unselectedForeground = MaterialTheme.colorScheme.onSurfaceVariant.readableOn(navigationBackground)
        NavigationBar(
            containerColor = navigationBackground,
            tonalElevation = 0.dp
        ) {
            tabs.forEachIndexed { index, tab ->
                val selected = currentRoute == tab.screen.route
                Box(Modifier.weight(allocatedWeights[index])) {
                this@NavigationBar.NavigationBarItem(
                    modifier = Modifier.fillMaxWidth(),
                    selected = selected,
                    onClick = { onTabSelected(tab.screen) },
                    icon = {
                        Icon(
                            imageVector = if (selected) tab.selectedIcon else tab.unselectedIcon,
                            contentDescription = null,
                            modifier = Modifier.testTag("tab-icon-${tab.screen.route}")
                        )
                    },
                    label = {
                        Box(Modifier.requiredWidth(labelWidths[index]).height(labelHeight), contentAlignment = Alignment.TopCenter) {
                            Text(tab.label, modifier = Modifier.fillMaxWidth(), style = labelStyle,
                                textAlign = androidx.compose.ui.text.style.TextAlign.Center,
                                fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal)
                        }
                    },
                    colors = NavigationBarItemDefaults.colors(
                        selectedIconColor = selectedForeground,
                        selectedTextColor = selectedForeground,
                        unselectedIconColor = unselectedForeground,
                        unselectedTextColor = unselectedForeground,
                        // 2026-11-17 视觉批次：选中态用主色淡底药丸，取代"仅靠图标填充+加粗"
                        indicatorColor = selectedForeground.copy(alpha = 0.14f)
                    )
                )
                }
            }
        }
    }
}
