plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
    id("com.google.devtools.ksp")
}

android {
    namespace = "com.factory.wms"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.factory.wms.mobile"
        minSdk = 26
        targetSdk = 35
        // BUG-2026-09-14-027：versionCode 自 14 起被冻结，导致多次发版都显示 3.8.0、
        // 系统按"同版本号"拒绝覆盖安装——现场设备长期停留在修复前的旧包，崩溃"屡次复现"
        // 却始终装不上新代码。每次发版必须递增 versionCode，否则新旧包无法区分、无法覆盖。
        // 3.8.2(16)=BUG-2026-09-14-028 应用内崩溃报告页（捕获第三根因的真实堆栈）。
        // 3.8.3(17)=BUG-2026-09-14-029 离线队列 api 改惰性解析，修 fresh install 冷启动闪退。
        // 3.8.4(18)=BUG-2026-09-14-035 手机端物料档案展示全部物料（空关键字浏览返回全量）。
        // 3.8.6(20)=BUG-2026-09-18-006 出库/入库页提交按钮被顶部内容顶出屏幕（两处候选列表限高 + 顶部区可滚）；
        //           BUG-2026-09-18-007 扫码页标题去掉写死的"扫码"（与手动添加/语音建单路径对齐）。
        // 3.8.7(21)=BUG-2026-09-18-008 手机端入库单头字段补全（供应商下拉 + 备注输入，写入 InOrder.supplier_id/remark）。
        // 3.8.8(22)=BUG-2026-09-18-009 扫码页基类改用显式布尔参数驱动库位/取证功能，不再比对按钮文案。
        // 3.8.9(23)=BUG-2026-09-18-010 入库确认弹窗补齐收货仓库/供应商/合同/备注，并加"已选仓库"前置校验。
        // 3.9.0(24)=BUG-2026-09-18-011 出库提交按钮文案统一为「确认出库」（原先按钮「提交出库」与弹窗「确认出库」两套说法并存）。
        // 3.9.1(25)=AI-MOB-RPT-F01 收尾：出入库明细 Android 消费页（日期范围 + 按仓流水，只读）。
        // 3.9.2(26)=AI-MOB-LDG-F01 手机端库存台账页（单一物料期初/入/出/结存流水链，只读；后端 /api/mobile/report/stock_ledger）。
        // 3.9.3(27)=BUG-2026-09-21-005 删库重建前备份并回补离线待同步队列（修静默丢单），
        //           并强制构建后立即打开库文件，让删库恢复分支对"库损坏/迁移缺失"真实可达。
        // 3.9.4(28)=BUG-2026-10-002 DataStore 访问加 5s 超时/降级，actor 死亡时提交/登录不再永久挂起。
        // BUG-2026-10-30-009：入库/出库/盘点清单点数量修改，期初沿用既有编辑。
        // 3.9.6(30)=AI-MOB-VOICE-F01-UI-HIDE-001：隐藏手机端语音入口及说明。
        // 3.9.8(32)=IA-05：已有期初明细编辑携带读取版本，避免覆盖另一账号。
        // 3.9.9(33): request credentials bound to origin/session; stale 401 isolation.
        // 3.9.10(34): complete cold-login nonblank guard and CI correction.
        // 3.9.11(35): coalesce overview/report loading after warehouse selection.
        // 3.9.12(36)=BUG-2026-11-08-012 队列归属、旧记录隔离及非破坏性升级。
        // 3.9.14(38): R8 rollback of BUG-2026-11-14-005; retain v3 schema/ownership protection.
        // 3.9.15(39): BUG-2026-11-14-005 queue wakeup with complete version-test binding.
        // 3.9.18(42): parallel mobile App, fixed signing and verified in-app updates.
        // 3.9.19(43): readable quantities, persistent input errors and scoped queue status.
        // 3.9.22(46): retain complete warehouse and party identities at large font sizes.
        // 3.9.25(49): current-workbench polish, complete labels and aligned action areas.
        // 3.9.26(50): checkpoint of the reviewed workbench layout; visual approval remains pending.
        // 3.9.31(55): distinguish this verified mobile release for Android updates.
        // 3.9.34(58): deep indigo palette, immersive home header, unified card elevation.
        // 3.9.35(59): overview separators drawn instead of occupying layout (keeps four columns aligned).
        // 3.9.36(60): read DividerSoft in composition scope for drawBehind (fixes Kotlin compile error).
        // 3.9.37(61): add measured rectangles to the four-column overview assertion for CI diagnosis.
        // 3.9.38(62): also report fontScale and bodyMedium label width in that assertion.
        // 3.9.39(63): tighten overview column threshold so 1.3x font keeps four columns.
        // 3.9.40(64): align home with design A1 - compact appbar, summary tiles, collapsible sections, neutral icon chips, A1 indigo palette.
        // 3.9.42(66): enlarge the stock query scan icon and scroll report filters with the records.
        // 3.9.43(67): match the stock query scan and search buttons.
        // 3.9.44(68): fix warehouse-scoped stock queries and mobile audit findings.
        // 3.9.45(69): accept print receipts, restore material details and fix opening-stock paging.
        // 3.9.46(70): read-only opening stock by warehouse for non-writing roles.
        // 3.9.47(71): cold-start IO/gate fixes, SyncStatusViewModel, location paging, scanner 720p, and audit coverage.
        // 3.9.48(72): harden AppUpdateManager startup broadcast/lock, Sherpa lifecycle/copy sync, auth no-flash restore, SyncStatusViewModel busy isolation, ledger registration.
        // 3.9.49(73): stocktake/adjustment audit fixes (location options force-load on stocktake, preserve area whitespace during input, rollback pendingSubmissionId on draft save failure, stocktake pagination dedup).
        // 3.9.50(74): retain native print request IDs across retries.
        // 3.9.56(80): Android 现场审计三批修复（生产角色直出拦截、三表入库更正与漏仓校验、AI草稿供应商与出库备注、三态清晰区分、按角色/AI灰度显隐、稳定userId草稿隔离与旧草稿迁移）。
        // 3.9.57(81): 递增版本号以触发应用内稳定通道覆盖升级（含日报非空仓参收紧 AUD-001b 与台账入/出库更正标签 AUD-011b）。
        // 现场作业、账号隔离和补传回执；此版本仅验收构建。
        // 3.9.59(83)：识物权限刷新覆盖灰度撤回。3.9.60(84)：复核识物盘点的异步查档及返回导航。
        // 3.9.64(88)：全应用明亮现代云蓝配色焕新、首页工作台重做及公共组件质感升级。
        // 3.9.65(89)→3.9.68(92)：统一全部扫码按钮图标尺寸为 22dp（同步查库存布局单测），升级首页独立浮卡与彩色圆角功能卡。
        // 3.9.69(93)→3.9.70(94)：首页全部 14 个功能图标切换为 Google 官方 Material Rounded 专业矢量图标，扫码图标升级为标准 Material qr_code_scanner（重跑避开 Maven 429）。
        // 3.9.71(95)：全应用 22 页本机实图核查精修（去硬黑边框与暖米黄割裂芯片、修 320dp 每日报表日期折行、修盘点/查库存/仓库选择器对齐、修日期栏对称圆底与留白、统一 Material Rounded 图标并补齐 AI 采集与助手空态引导）。
        // 3.9.72(96)：按用户要求还原三天前（8cbd9959a）深海蓝视觉与全套原版立体功能图标及扫码图标，统一全应用扫码图标为 22dp，并精准修复盘点/查库存/仓库选择器对齐、期初底部间距及 320dp 每日报表日期防折行。
        // 3.9.73(97)：在完整保留三天前深海蓝视觉与原版立体图标基础上，找回首页工作台立体仓库小房子插画（warehouse_model），柔化全应用边框与数量步进器，清零暖米黄筛选芯片，统一报表日期胶囊与深海蓝搜索按钮，并补齐 AI 识别与 AI 助手空态引导卡（实图综合 96.8/100）。
        // 3.9.74(98)：全应用含输入页面补齐 Android 15 Edge-to-Edge 软键盘 imePadding 避让，打印横幅关闭按钮扩至 48dp 触控标准，并修复每日报表/库存台账/盘点记录列表稳定 key（含 StableOccurrenceKeyTest 单测，零视觉变动）。
        // 3.9.75(99)→3.9.76(100)：合入 3.9.74 全部修复并一并解决 6 项独立审计真问题（底栏/路由/期初接通服务端 capabilities、WmsSubmitConfirmDialog 确认按钮对比度 readableOn 兜底、AI 建议动作去伪按钮化并保持单条完整换行、剩余 3 处 44dp 扩至 48dp、首页分组改显式枚举去 subList、暗色语义色对比度与 values-night 冷启动防闪白、OfflineQueueManager 计数锁与补传锁解耦）。
        // 3.9.77(101)：查库存页顶栏统一为深海蓝底白字（blueBackground = true），与入库/出库等主作业页保持一致，去除橙色标题。
        // 3.9.78(102)：零视觉破坏的工程与交互精修——打印横幅按钮 44dp→48dp 触控标准并加白字对比度
        //           readableOn 兜底；ui/ 全部 collectAsState() 升级为 collectAsStateWithLifecycle()（退后台不再收集）；
        //           20 个纯不可变 UiState/只读模型补 @Immutable 收窄重组；首页功能卡及主屏幕裸 clickable 补
        //           Role.Button/onClickLabel 无障碍语义；删除 HomeScreen 4 个 0 引用死函数（保留 TodayOverviewBar/
        //           FunctionCardItem）；语音关闭时不再实例化 VoiceOutDraftViewModel；NavHost 加 220ms 轻量转场
        //           （底栏 Tab 仅淡入、其余微滑动）；「我的」页队列状态仅待同步/失败时占位；骨架屏微光尊重
        //           系统「减少动态效果」。
        // 3.9.85(109)→3.9.86(110)：递增 versionCode 解除 android-apk-digest-v109 哈希占位冲突，保持 Android APK Build 与 Windows Portable Release 全绿。
        // 3.9.86(110)→3.9.87(111)：BUG-2026-12-09-008 区分 schedule 定时体检与新版本发布，根治已占位版本定时复检必报 SHA-256 冲突并递增发布新包。
        // 3.9.87(111)→3.9.88(112)：BUG-2026-12-09-008 补齐剩余 6 个 Robolectric 测试的 Application 隔离并清理 ScanFeedbackTest 协程，根治 unit-test 跨用例竞态并完成五工作流全绿。
        // 3.9.88(112)→3.9.89(113)：BUG-2026-12-09-011 子批 4 修复原生台账期初建账行显示、库存日报空集 hasMore、出入库零数量与跨天日期安全、每日报表可空金额脱敏适配并递增版本。
        // 3.9.89(113)→3.9.90(114)：BUG-2026-12-09-011 修复 InOutDetailItemRow 保留 formatQty( 契约并递增防 APK 摘要占位冲突。
        // 3.9.90(114)→3.9.91(115)：放行局域网私网 HTTP 直连与用户自签 CA（公网仍强制 HTTPS），优化证书与端口错误提示。
        // 3.9.91(115)→3.9.92(116)：BUG-2026-12-10-006 修复手机端出入库明细按入库/出库单向筛选时仍显示反向合计的问题。
        // 3.9.92(116)→3.9.93(117)：BUG-2026-12-10-006 补齐 InOutSummaryDirectionTest 导入并拆分大字体用例，同步版本基线防 APK 摘要占位冲突。
        // 3.9.93(117)→3.9.94(118)：BUG-2026-12-10-008 收口 f21a4f8af 遗留 RetrofitClient 契约与回环主机名兼容并补齐单测失败摘要。
        // 3.9.94(118)→3.9.95(119)：BUG-2026-12-10-006 修复 InOutSummaryCell 标签 2x 大字体居中折行防溢出。
        // 3.9.95(119)→3.9.95(120)：沿用版本名称，以新构建号完成已占位 APK 的稳定发布。
        // 回退后 120 和 121 均已绑定 APK 摘要，沿用 3.9.95 并使用新构建号。
        // 3.9.99(125)：已建账期初按服务端价格开关编辑，关闭时仅更新数量。
        // 3.10.0(126)：按仓查单、分单位统计、扫码撤销与盘点草稿归属保护。
        // 3.10.1(127)：按登录会话重建首页草稿标记，修复 126 的 Compose Lint 错误。
        // 3.10.2(128)：127 已用于候选包，修正两位数版本比较后按新编号重新验收。
        // 3.10.3(129)：128 已绑定已发布 APK 的摘要，新构建使用独立版本号。
        // 3.10.4(130)：修复仅重试测试时的原包核验，新构建独立登记摘要。
        // 3.10.5(131)：130 已登记摘要，补齐台账回归后使用独立版本号。
        // 3.10.10 (136): preserve the mixed-unit report fix and reconcile its CI contract tests.
        // 3.10.11 (137): the scan toolbar changed after the signed 136 build.
        // 3.10.12 (138)：查库存首次进入和清空输入时不再自动请求整仓。
        // 3.10.13 (139)：版本检查和安装包下载优先使用 gd2026.top。
        // 3.10.14 (140)：全面审计修复（ReportViewModel 会话隔离、401 监听容错、登出竞态、清零 !! 与散落 Gson、apiService 缓存、更新门闩退避、Room schema 导出、NavGraph 去重与副作用清理、崩溃日志限长、ATOMIC_MOVE 回退与 Lint 清理）。
        // 3.10.15 (141)：140 已绑定候选构建 #1047 摘要，因定时 pip-audit 上游新公告未晋升；修复门禁后以独立新编号自动晋升发布。
        // 3.10.16 (142)：141 已绑定候选构建 #1049 摘要，同步 ci.yml pip-audit 快照校验后以独立新编号完成同 SHA 三绿自动晋升。
        // 3.10.17 (143)：更新须手动操作，扫码查询限次恢复 502；暂不分发。
        // 3.10.18 (144)：计划维护保护、图片传输检查及图标兼容，仅限本地验证。
        // 3.10.19 (145)：已由 #1053 预占摘要但单测因上游网络中断未发布；门控已拦截。
        // 3.10.20 (146)：BUG-2026-12-22-019 兼容既有源码契约并以独立新编号完成三绿门控发布。
        // 3.10.21 (147)：BUG-2026-12-22-020..023 工程框架深度整改、Android 三大类高内聚拆分及门禁升级发布。
        // 3.10.22 (148)：修复 WMS CI #3035 存量契约兼容（ContractInputCard 锚点回归 ScanScreens.kt 等）并以独立版本号完成三绿发布。
        // 3.10.23 (149)：出库备注紧跟合同编号，入库、出库完成后不再弹窗询问打印。
        // 3.10.24 (150)：查库存支持按所选仓库播报扫码结果。
        // 3.11.0(156)：全品牌智能扫码建档升级（多品牌自动识别、AI标签核对、低压参数校验、连续扫码统计）。
        // 3.11.1 (157)：出入库明细按物料显示合同编号和工程名称。
        // 3.11.2 (158)：全品牌智能扫码建档、三菱G/C解析、物料合并安全保护与三绿稳定渠道正式发布。
        // 3.11.3 (159)：出入库明细按原单行显示合同和工程，移除操作人。
        // 3.11.4 (160)：补齐 BUG-2027-01-01-002 台账校验后重新发布出入库明细修正。
        // 3.11.5 (161)：简化扫码建档，优先展示物料和库存，候选条码核对后绑定。
        // 3.11.6 (162)：扫码核对、连扫恢复、多码选择和补传图片。
        // 3.11.7 (163)：扫码建档增强小图识别和标签相机清晰度。
        // 3.11.8 (164)：三菱批号二维码、施耐德外箱和首屏扫码。
        // 3.11.9 (165)：库存台账与出入库明细按原单行显示追溯信息。
        // 3.11.10 (166)：三批统一发布，按同一提交验收服务端与移动端。
        versionCode = 166
        versionName = "3.11.10"
        // 2026-10-30：按用户要求暂时隐藏语音 UI，保留底层实现以便后续恢复。
        buildConfigField("boolean", "VOICE_UI_ENABLED", "false")

        // sherpa-onnx 本地语音识别开关：通过 -Pwms.sherpa=true 启用，
        // 默认 false（保持现有国内 / 离线构建无网络依赖）。启用后会引入
        // sherpa-onnx AAR 并通过 downloadSherpaModel task 拉取模型。
        val enableSherpa = (project.findProperty("wms.sherpa") as String?)
            ?.toBooleanStrictOrNull() ?: false
        buildConfigField("boolean", "SHERPA_ENABLED", enableSherpa.toString())
        buildConfigField(
            "String",
            "SHERPA_MODEL_DIR",
            "\"${System.getenv("WMS_SHERPA_MODEL_DIR") ?: "sherpa-onnx/stream"}\""
        )
        // 登录页默认服务器地址：构建时可用 -PDEFAULT_SERVER_URL=xxx 覆盖，
        // 默认生产域名，不再散落在代码里（避免换环境要改源码重打包）。
        val defaultServerUrl = (project.findProperty("DEFAULT_SERVER_URL") as String?)
            ?: System.getenv("WMS_SERVER_URL")
            ?: "https://gd2026.top"
        buildConfigField("String", "DEFAULT_SERVER_URL", "\"$defaultServerUrl\"")
    }

    // 发布签名：keystore 和密码从环境变量读取，绝不上传仓库。
    // 构建前需设置：WMS_STORE_FILE, WMS_STORE_PASSWORD, WMS_KEY_ALIAS, WMS_KEY_PASSWORD
    // 注意：signingConfigs 须在 buildTypes 之前声明，否则 buildTypes 引用
    // signingConfigs.getByName("release") 时因尚未创建而报 "not found"。
    signingConfigs {
        create("release") {
            storeFile = file(System.getenv("WMS_STORE_FILE") ?: "../keystore/wms-release.jks")
            storePassword = System.getenv("WMS_STORE_PASSWORD") ?: ""
            keyAlias = System.getenv("WMS_KEY_ALIAS") ?: "wms"
            keyPassword = System.getenv("WMS_KEY_PASSWORD") ?: ""
        }
    }

    // 发布签名校验：构建 release 时必须提供完整签名参数，缺一个即立即失败，
    // 避免用空密码/缺 alias 打出无法安装或无法更新的 APK。
    tasks.configureEach {
        if (name == "validateSigningRelease" || name == "packageRelease") {
            doFirst {
                if (System.getenv("WMS_STORE_FILE") != null) {
                    // 配置了正式签名：参数必须给全，防止打出无法安装/更新的包。
                    val pwd = System.getenv("WMS_STORE_PASSWORD")
                    val keyPwd = System.getenv("WMS_KEY_PASSWORD")
                    val alias = System.getenv("WMS_KEY_ALIAS")
                    if (pwd.isNullOrBlank() || keyPwd.isNullOrBlank() || alias.isNullOrBlank()) {
                        throw GradleException(
                            "release 构建缺少签名参数。请设置 WMS_STORE_PASSWORD / " +
                                "WMS_KEY_ALIAS / WMS_KEY_PASSWORD（keystore 与密码绝不上传仓库）。"
                        )
                    }
                } else if (System.getenv("WMS_ALLOW_DEBUG_SIGNED_RELEASE") != "1") {
                    // F3.12（审计 §4.6）：未设 WMS_STORE_FILE 时构建**失败**，
                    // 不再静默回退 debug 签名——防止本地误打出
                    // 「名为 release 实为 debug 签名」的包流出当正式包分发。
                    throw GradleException(
                        "F3.12：未配置 WMS_STORE_FILE，release 构建拒绝静默回退 debug 签名。" +
                            "请设置 WMS_STORE_FILE / WMS_STORE_PASSWORD / WMS_KEY_ALIAS / " +
                            "WMS_KEY_PASSWORD 走正式签名；如确需 debug 签名的内部测试包，" +
                            "显式设置 WMS_ALLOW_DEBUG_SIGNED_RELEASE=1。"
                    )
                }
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            // F3.12（审计 §4.6）签名三态：
            //   配置 WMS_STORE_FILE → 正式签名（CI 发布/本地出包）；
            //   显式 WMS_ALLOW_DEBUG_SIGNED_RELEASE=1 → debug 签名
            //     （CI 内部测试包，runner 固定 debug.keystore 跨构建稳定，
            //      见 android-build.yml 与 BUG-2026-09-04-003）；
            //   两者皆无 → null，由 validateSigningRelease/packageRelease
            //     阶段的校验抛出明确错误（执行期失败，不影响
            //     lintRelease/testReleaseUnitTest 的配置解析）。
            signingConfig = when {
                System.getenv("WMS_STORE_FILE") != null -> signingConfigs.getByName("release")
                System.getenv("WMS_ALLOW_DEBUG_SIGNED_RELEASE") == "1" -> signingConfigs.getByName("debug")
                else -> null
            }
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    buildFeatures {
        compose = true
        buildConfig = true
    }

    ksp {
        arg("room.schemaLocation", "$projectDir/schemas")
    }

    // BUG-2026-09-14-033：补 JVM 单元测试基础设施。
    //
    // 背景：CI 的 `testReleaseUnitTest` 步骤自 BUG-2026-08-16-021 加入以来**一直在空跑**
    // ——`app/src/test` 目录不存在、dependencies 里也**没有任何测试依赖**
    // （junit/robolectric 全无），测试门禁形同虚设。项目 55 个"Android 测试"全部是
    // Python 正则匹配 Kotlin 源码字符串，测不出任何运行时行为——这正是
    // BUG-2026-09-14-029（冷启动闪退）要修 5 轮才定位到真凶的根因。
    //
    // includeAndroidResources：Robolectric 需要访问合并后的资源与 Manifest，
    // 否则 @Config 声明的 Application/资源读取会失败。
    //
    // BUG-2026-10-01-001（M2' 诊断）：testReleaseUnitTest 挂起时 Gradle 默认
    // 零输出（测试 stdout 只在失败时展示），#760/#761 两轮挂起日志里完全没有
    // "卡在哪个测试"的证据。开 STARTED 逐用例事件 + 标准流直显：
    // 挂起被 timeout-minutes 击杀后，日志中**最后一个 STARTED** 即卡点，
    // println 探针输出（showStandardStreams）即卡点内部位置。
    testOptions {
        unitTests {
            isIncludeAndroidResources = true
            isReturnDefaultValues = true
            all {
                // Robolectric 自行下载 Android SDK，避免 CI 访问 repo1 时被限流。
                if (System.getenv("GITHUB_ACTIONS") == "true") {
                    it.systemProperty("robolectric.dependency.repo.url", "https://repo.maven.apache.org/maven2")
                }
                it.testLogging {
                    events(
                        org.gradle.api.tasks.testing.logging.TestLogEvent.STARTED,
                        org.gradle.api.tasks.testing.logging.TestLogEvent.PASSED,
                        org.gradle.api.tasks.testing.logging.TestLogEvent.FAILED,
                        org.gradle.api.tasks.testing.logging.TestLogEvent.SKIPPED
                    )
                    exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL
                    showStandardStreams = true
                }
            }
        }
    }
}

dependencies {
    // Compose BOM
    val composeBom = platform("androidx.compose:compose-bom:2024.12.01")
    implementation(composeBom)

    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.7")
    implementation("androidx.activity:activity-compose:1.9.3")

    // Compose UI
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-graphics")
    implementation("androidx.compose.ui:ui-tooling-preview")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-extended")

    // Navigation
    implementation("androidx.navigation:navigation-compose:2.8.5")

    // Lifecycle & ViewModel
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.8.7")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.8.7")

    // Retrofit
    implementation("com.squareup.retrofit2:retrofit:2.11.0")
    implementation("com.squareup.retrofit2:converter-gson:2.11.0")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("com.squareup.okhttp3:logging-interceptor:4.12.0")
    // Verify the APK cryptographically before giving it to the system installer.
    implementation("com.android.tools.build:apksig:8.7.3")

    // CameraX
    val cameraxVersion = "1.4.1"
    implementation("androidx.camera:camera-camera2:$cameraxVersion")
    implementation("androidx.camera:camera-lifecycle:$cameraxVersion")
    implementation("androidx.camera:camera-view:$cameraxVersion")

    // ML Kit Barcode Scanning
    implementation("com.google.mlkit:barcode-scanning:17.3.0")

    // sherpa-onnx 本地离线中文语音识别：仅在 -Pwms.sherpa=true 时引入 AAR
    // （保持默认构建无网络依赖；启用后由 downloadSherpaModel 拉模型、downloadSherpaAar 拉 AAR）
    // 2026-08-26 修复：sherpa-onnx 的 Android AAR 从未发布到 Maven Central
    // （com.k2fsa group 不存在，CI run 32930112111 checkDebugAarMetadata 失败），
    // 官方分发渠道是 GitHub Releases 资产，改为本地 AAR 文件依赖，
    // 由 downloadSherpaAar task 下载到 app/libs/。
    if ((project.findProperty("wms.sherpa") as String?)?.toBooleanStrictOrNull() == true) {
        implementation(files("libs/sherpa-onnx-1.13.6.aar"))
    }

    // DataStore (non-sensitive data)
    implementation("androidx.datastore:datastore-preferences:1.1.1")

    // EncryptedSharedPreferences (sensitive data like token)
    implementation("androidx.security:security-crypto:1.1.0-alpha06")

    // Coil for image loading（2.x 网络层内置于 coil-base，用 callFactory 注入共享 OkHttpClient）
    implementation("io.coil-kt:coil-compose:2.7.0")

    // Room
    implementation("androidx.room:room-runtime:2.6.1")
    implementation("androidx.room:room-ktx:2.6.1")
    ksp("androidx.room:room-compiler:2.6.1")

    debugImplementation("androidx.compose.ui:ui-tooling")
    debugImplementation("androidx.compose.ui:ui-test-manifest")

    // ---- 单元测试依赖（BUG-2026-09-14-033）----
    // 此前**完全没有任何测试依赖**，CI 的 testReleaseUnitTest 一直在空跑。
    testImplementation("androidx.compose.ui:ui-test-junit4")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.jetbrains.kotlinx:kotlinx-coroutines-test:1.8.1")
    // Robolectric：在 JVM 上模拟 Android 运行时，可真实实例化 ViewModel/Repository、
    // 访问 Application/Context/SharedPreferences，无需真机或模拟器。
    testImplementation("org.robolectric:robolectric:4.14.1")
    testImplementation("androidx.test:core:1.6.1")
    testImplementation("androidx.test.ext:junit:1.2.1")
    testImplementation("com.squareup.okhttp3:mockwebserver:4.12.0")
    testImplementation("androidx.arch.core:core-testing:2.2.0")
}

// -----------------------------------------------------------------------------
// sherpa-onnx 模型下载任务
// -----------------------------------------------------------------------------
// 用法：
//   ./gradlew :app:downloadSherpaModel -Pwms.sherpa=true
//
// 模型下载到 app/src/main/assets/sherpa-onnx/stream/（平铺为引擎期望的标准四件套
// tokens.txt / encoder.onnx / decoder.onnx / joiner.onnx），运行时会随 APK 一起打包，
// 首次启动由 SherpaVoiceSttEngine 复制到 filesDir 后使用，
// 在国内 / 无 Google 服务的设备上提供本地离线中文识别。
// 失败时 task 不抛异常，只 warn；运行时由 SherpaVoiceSttEngine.isAvailable 检测
// 缺失并 fallback 到 AndroidVoiceSttEngine，保证 UI 不退化。
//
// 2026-08-26 修复（AI-MOB-VOICE-F01-fix3）：
// - 原默认 URL 的模型名（sherpa-onnx-streaming-zh-en-2023-06-26）在官方 release
//   中不存在（GitHub 返回 Not Found），改为实际存在的
//   sherpa-onnx-streaming-zipformer-zh-14M-2023-02-23（70.6MB，纯中文流式，
//   transducer 结构 encoder/decoder/joiner 三件套，与引擎期望一致）。
// - 原逻辑 untar 直接落 targetDir，但真实模型包有顶层目录且文件名带 epoch/int8
//   后缀（如 encoder-epoch-99-avg-1.int8.onnx），与引擎期望的四件套文件名不符；
//   现解到临时目录后按"前缀匹配、优先 int8"挑选并平铺重命名为标准文件名。
// - 手机端选 int8 量化变体（体积约为 fp32 的 1/4，APK 增量约 15-20MB），
//   无 int8 时回退 fp32。
// -----------------------------------------------------------------------------
// sherpa-onnx Android AAR 下载任务（官方 AAR 只发 GitHub Releases，不在 Maven Central）。
// 用法：./gradlew :app:downloadSherpaAar -Pwms.sherpa=true
// 下载到 app/libs/sherpa-onnx-1.13.6.aar（构建产物，已在 .gitignore 排除）。
tasks.register("downloadSherpaAar") {
    group = "sherpa"
    description = "下载 sherpa-onnx Android AAR 到 app/libs/"
    val aarVersion = "1.13.6"
    val defaultAarUrl =
        "https://github.com/k2-fsa/sherpa-onnx/releases/download/" +
            "v$aarVersion/sherpa-onnx-$aarVersion.aar"
    val aarUrl = (project.findProperty("aarUrl") as String?) ?: defaultAarUrl
    val targetAar = file("libs/sherpa-onnx-$aarVersion.aar")

    doLast {
        if (targetAar.isFile && targetAar.length() > 1024 * 1024) {
            logger.lifecycle("sherpa-onnx AAR already present at $targetAar, skipping")
            return@doLast
        }
        targetAar.parentFile.mkdirs()
        try {
            ant.withGroovyBuilder {
                "get"(
                    "src" to aarUrl,
                    "dest" to targetAar.absolutePath,
                    "verbose" to true,
                    "usetimestamp" to true
                )
            }
            // AAR 是 zip 结构且体积应为 MB 级；GitHub 302/404 时会落到很小的文件，显式拦截
            if (!targetAar.isFile || targetAar.length() <= 1024 * 1024) {
                targetAar.delete()
                throw IllegalStateException("AAR 下载不完整（${targetAar.length()} bytes），疑似 302/404 未跟随")
            }
            logger.lifecycle("sherpa-onnx AAR downloaded to $targetAar (${targetAar.length() / 1024 / 1024}MB)")
        } catch (t: Throwable) {
            logger.warn(
                "downloadSherpaAar 失败：${t.message}。开启 -Pwms.sherpa=true 构建将缺 AAR 依赖。"
            )
        }
    }
}

tasks.register("downloadSherpaModel") {
    group = "sherpa"
    description = "下载 sherpa-onnx 中文流式识别模型到 assets/sherpa-onnx/stream/（平铺标准四件套）"
    val defaultUrl =
        "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/" +
            "sherpa-onnx-streaming-zipformer-zh-14M-2023-02-23.tar.bz2"
    val modelUrl = (project.findProperty("modelUrl") as String?) ?: defaultUrl
    val targetDir = file("src/main/assets/sherpa-onnx/stream")
    val tmpFile = file("build/sherpa-model.tar.bz2")
    val extractDir = file("build/sherpa-model-extract")

    doLast {
        val required = listOf("tokens.txt", "encoder.onnx", "decoder.onnx", "joiner.onnx")
        if (targetDir.isDirectory && required.all { File(targetDir, it).isFile }) {
            logger.lifecycle("sherpa-onnx model already present at $targetDir, skipping")
            return@doLast
        }
        targetDir.mkdirs()
        tmpFile.parentFile.mkdirs()
        try {
            // Gradle Kotlin DSL 中 AntBuilder 不支持 ant.invoke(mapOf(...)) 的写法；
            // 官方文档标准写法是 ant.withGroovyBuilder { "task"("attr" to value) }，
            // 多属性用 vararg Pair 展开，不是 mapOf(...) 包一层。
            ant.withGroovyBuilder {
                "get"(
                    "src" to modelUrl,
                    "dest" to tmpFile.absolutePath,
                    "verbose" to true,
                    "usetimestamp" to true
                )
            }
            ant.withGroovyBuilder {
                "bunzip2"(
                    "src" to tmpFile.absolutePath
                )
            }
            // 解 bunzip2 后通常得到 .tar
            val tarFile = File(tmpFile.parentFile, "sherpa-model.tar")
            if (!tarFile.isFile) {
                throw IllegalStateException("bunzip2 后未找到 $tarFile（下载可能不完整）")
            }
            extractDir.deleteRecursively()
            extractDir.mkdirs()
            ant.withGroovyBuilder {
                "untar"(
                    "src" to tarFile.absolutePath,
                    "dest" to extractDir.absolutePath,
                    "overwrite" to true
                )
            }
            tarFile.delete()
            tmpFile.delete()

            // 模型包结构：<顶层目录>/{tokens.txt, encoder-*.onnx, decoder-*.onnx, joiner-*.onnx, ...}
            // 顶层目录名随模型版本变化，在解出目录中递归定位含 tokens.txt 的那一层。
            val modelRoot = extractDir.walkTopDown()
                .firstOrNull { it.isFile && it.name == "tokens.txt" }
                ?.parentFile
                ?: throw IllegalStateException("解包后未找到 tokens.txt，模型包结构异常")
            // 按前缀挑选变体：优先 int8（手机端体积/速度最优），无 int8 回退首个匹配（fp32）。
            fun pickVariant(prefix: String): File {
                val cands = modelRoot.listFiles()?.filter {
                    it.isFile && it.name.startsWith(prefix) && it.name.endsWith(".onnx")
                } ?: emptyList()
                return cands.firstOrNull { it.name.contains("int8") }
                    ?: cands.firstOrNull()
                    ?: throw IllegalStateException("模型包中未找到 $prefix*.onnx")
            }
            val renameMap = linkedMapOf(
                File(modelRoot, "tokens.txt") to File(targetDir, "tokens.txt"),
                pickVariant("encoder") to File(targetDir, "encoder.onnx"),
                pickVariant("decoder") to File(targetDir, "decoder.onnx"),
                pickVariant("joiner") to File(targetDir, "joiner.onnx"),
            )
            renameMap.forEach { (src, dst) ->
                src.copyTo(dst, overwrite = true)
                logger.lifecycle("  $dst <- ${src.name} (${src.length() / 1024 / 1024}MB)")
            }
            extractDir.deleteRecursively()

            // 落盘后校验四件套齐全（任一缺失视为失败，保证 CI 校验步骤能拦到）
            val missing = required.filter { !File(targetDir, it).isFile }
            if (missing.isNotEmpty()) {
                throw IllegalStateException("模型落盘不完整，缺：$missing")
            }
            logger.lifecycle("sherpa-onnx model downloaded to $targetDir")
        } catch (t: Throwable) {
            logger.warn(
                "downloadSherpaModel 失败：${t.message}。运行时将 fallback 到 AndroidVoiceSttEngine。"
            )
        }
    }
}
