# -*- coding: utf-8 -*-
"""BUG-2026-09-10-009 回归（Android 静态契约）：日报可切换仓库 / 看全部仓库。

背景：用户有 4 个以上在用仓库，手机每日报表请求不带仓库参数，服务端一律回退
系统默认仓，录在其他仓的单据在日报里完全看不到——「今天的记录查不到」的直接原因。

配套改动（后端见 test_bug_2026_09_10_009_daily_report_warehouse_scope.py）：
- WmsApiService.dailyReportDetail 增加 warehouse_id（仓 id 或 "all"）
- WmsRepository.getDailyReport 透传 warehouseId（含逐页翻页，R1）
- ReportViewModel：warehouses / selectedWarehouseId / load / selectWarehouse
- ReportScreens：顶部 WarehouseSelector（默认仓库 / 各仓 / 全部仓库汇总）
- DailyReportItem 增加可空 warehouse（全部仓库模式逐行显示来源仓）

验收：
- T1 API 必须带 warehouse_id 查询参数
- T2 Repository 签名带 warehouseId 且首屏与翻页都透传
- T3 ViewModel 必须持有 warehouses / selectedWarehouseId 并提供切换与加载
- T4 页面调用 WarehouseSelector；报表下拉关闭「默认仓库」与「全部仓库（汇总）」选项
- T5 明细行 warehouse 字段必须可空（旧版后端不下发，Gson 置 null）
- T6 加载顺序：进入页面先拉仓库列表再查报表

2026-11-15 A11：仅在尚未选仓时采用显式唯一默认仓；无默认则等待选择，
不按列表首项猜仓库，不发送无仓库报表请求。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ANDROID = ROOT / "app/android-native-wms/app/src/main/java/com/factory/wms"
API = ANDROID / "data/api/WmsApiService.kt"
REPO = ANDROID / "data/repository/WmsRepository.kt"
VM = ANDROID / "ui/viewmodel/report/ReportViewModel.kt"
SCREEN = ANDROID / "ui/screens/ReportScreens.kt"
SHARED = ANDROID / "ui/components/WarehouseSelector.kt"
MODELS = ANDROID / "data/model/ReportModels.kt"


def test_t1_api_has_warehouse_param():
    src = API.read_text(encoding="utf-8")
    assert '@Query("warehouse_id")' in src, "dailyReportDetail 必须支持 warehouse_id"


def test_t2_repository_passes_warehouse_on_every_page():
    src = REPO.read_text(encoding="utf-8")
    body = src[src.index("suspend fun getDailyReport("):]
    body = body[:body.index("\n    suspend fun getOpeningStock")]
    # AUD-001b：已收紧为非空 String，禁止再退回可空默认值
    assert "warehouseId: String" in body and "warehouseId: String? = null" not in body, "getDailyReport 必须强制接收非空 warehouseId"
    # R1：逐页拉取时也必须带上，否则第 2 页起会退回默认仓
    assert body.count("api.dailyReportDetail(") == 2
    assert body.count("api.dailyReportDetail(type, date, warehouseId") == 2


def test_t3_view_model_holds_warehouse_state():
    src = VM.read_text(encoding="utf-8")
    assert "val warehouses: List<WarehouseDto> = emptyList()" in src
    assert "val selectedWarehouseId: String? = null" in src
    assert "fun load(forceRefreshWarehouses: Boolean = false)" in src
    assert "fun selectWarehouse(warehouseId: String?)" in src
    assert "state.selectedWarehouseId" in src, "load() 必须把选中仓传给 repository"


def test_t4_screen_has_selector_with_all_option():
    # BUG-2026-09-10-010：选择器已从报表页提取为共享组件
    # （ui/components/WarehouseSelector.kt），选项定义随组件迁移；报表页只需确认仍在使用该组件。
    # 用户需求：共享组件仍保留「默认仓库」/「全部仓库（汇总）」能力（可被其它页面启用），
    # 但每日报表下拉关闭这两个选项，只列真实仓库。
    src = SCREEN.read_text(encoding="utf-8")
    assert "WarehouseSelector(" in src

    shared = SHARED.read_text(encoding="utf-8")
    assert 'onSelect("all")' in shared, "共享组件必须保留「全部仓库（汇总）」选项能力"
    assert "onSelect(null)" in shared, "共享组件必须保留「默认仓库」选项能力"

    # 报表下拉必须关闭「默认仓库」与「全部仓库（汇总）」（用户需求）
    assert "showDefaultWarehouse = false" in src, "日报下拉必须关闭「默认仓库」选项"
    assert "allowAll = false" in src, "日报下拉必须关闭「全部仓库（汇总）」选项"


def test_t5_item_warehouse_nullable():
    src = MODELS.read_text(encoding="utf-8")
    assert '@SerializedName("warehouse") val warehouse: String? = null' in src


def test_t6_loads_warehouses_before_report():
    src = SCREEN.read_text(encoding="utf-8")
    block = src[src.index("LaunchedEffect(Unit) {"):]
    block = block[:block.index("LaunchedEffect(uiState.error)")]
    assert block.count("viewModel.load()") == 1
    assert "loadWarehouses()" not in block
    vm = VM.read_text(encoding="utf-8")
    load = vm[vm.index("fun load("):vm.index("fun selectWarehouse(")]
    assert load.index("fetchWarehouses()") < load.index("fetchReport(")
    assert 'options.singleOrNull { it.isDefault }?.id?.toString()' in vm
    assert 'val selected = _uiState.value.selectedWarehouseId' in load
    assert 'initialReportWarehouse(list.orEmpty(), selected ?: initialWarehouseId)' in load
    assert 'return preferred.takeIf { id -> options.any { it.id?.toString() == id } }' in vm
    assert 'options.first()' not in vm
    assert 'list.first()' not in load, '仓库列表顺序不代表默认配置'
    assert load.index('check(!state.selectedWarehouseId.isNullOrBlank())') < load.index('fetchReport(')
    assert "selectedWarehouseId = nextSelected" in load
    model = (ANDROID / 'data/model/OpeningStockModels.kt').read_text(encoding='utf-8')
    assert '@SerializedName("is_default") val isDefault: Boolean = false' in model
