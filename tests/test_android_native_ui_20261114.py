"""Consumer wiring contracts; real measurement and interaction run in Android unit tests."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "app/android-native-wms/app/src/main/java/com/factory/wms"


def read(relative):
    return (SRC / relative).read_text(encoding="utf-8")


def function(source, name):
    start = source.index("fun " + name + "(")
    # Default callback lambdas belong to the signature, not the function body.
    paren = source.index("(", start)
    depth = 0
    for end in range(paren, len(source)):
        depth += (source[end] == "(") - (source[end] == ")")
        if depth == 0:
            break
    brace = source.index("{", end)
    depth = 0
    for index in range(brace, len(source)):
        depth += (source[index] == "{") - (source[index] == "}")
        if depth == 0:
            return source[start:index + 1]
    raise AssertionError("Unclosed function: " + name)


def test_all_four_report_rows_keep_complete_quantities():
    for filename, name in (
        ("InOutDetailReportScreen.kt", "InOutDetailItemRow"),
        ("ReportScreens.kt", "DailyReportItemRow"),
        ("StockDailyReportScreen.kt", "StockDailyItemRow"),
        ("StockLedgerReportScreen.kt", "StockLedgerItemRow"),
    ):
        body = function(read("ui/screens/" + filename), name)
        assert "width(110.dp)" not in body, filename
        assert "softWrap = true" in body, filename
        assert "fontFeatureSettings = \"tnum\"" in body, filename
        # Keep the existing format and source quantity; never fit by rounding again.
        assert "formatQty(" in body, filename


def test_manual_entry_has_persistent_error_and_respects_stocktake_zero_policy():
    base = read("ui/screens/ScanScreenBase.kt").split("// Manual add dialog", 1)[1]
    assert "isError = quantityInputError(manualQty, allowZeroQuantity) != null" in base
    assert "supportingText =" in base
    assert "KeyboardActions(onDone = { recordManualLine() })" in base
    assert "onClick = { recordManualLine() }" in base
    assert "manualCode.isNotBlank() && quantityInputError(manualQty, allowZeroQuantity) == null" in base
    stocktake = function(read("ui/screens/ScanScreens.kt"), "StocktakeScreen")
    assert stocktake.count("manualQty.toQtyOrNull(allowZero = true)") == 1
    camera = stocktake.split("onScanBarcode = { barcode ->", 1)[1].split("onSubmitClick", 1)[0]
    assert "quantity = 1.0" in camera and "manualQty" not in camera
    assert "allowZeroQuantity = true" in stocktake


def test_stocktake_and_confirmation_keep_numeric_details_complete():
    row = function(read("ui/screens/StocktakeRecordScreens.kt"), "StocktakeRecordDetailRow")
    quantities = row.split("val unit =", 1)[1]
    assert "maxLines" not in quantities
    assert "softWrap = true" in quantities and "本卡板实盘" in quantities
    assert "item.difference" not in quantities
    totals = read("ui/screens/StocktakeRecordScreens.kt").split("detail.batchTotals.orEmpty().forEach", 1)[1].split("confirmButton =", 1)[0]
    assert all(field in totals for field in ("total.systemStock", "total.actualStock", "total.difference", "softWrap = true"))
    assert "maxLines" not in totals and "TextOverflow.Ellipsis" not in totals
    ledger = read("ui/screens/StockLedgerReportScreen.kt")
    selected_material = ledger.split("val sub = listOfNotNull(", 1)[1].split("Spacer", 1)[0]
    assert "本仓结存" in selected_material
    assert "TextOverflow.Ellipsis" not in selected_material
    assert 'unitSummary(uiState.scanLines)}" to Int.MAX_VALUE' in read("ui/screens/ScanScreens.kt")
    voice = read("ui/components/VoiceOutDraftDialogs.kt").split("val parsedBits =", 1)[1].split("@Composable", 1)[0]
    assert "state.quantity" in voice and "softWrap = true" in voice
    assert "maxLines" not in voice


def test_global_and_scan_status_share_account_scoped_projection():
    manager = read("data/repository/OfflineQueueManager.kt")
    assert "_displayState.value = queueDisplayState(rows, session)" in manager
    global_status = read("ui/components/GlobalQueueStatus.kt")
    sync_vm = read("ui/viewmodel/sync/SyncStatusViewModel.kt")
    assert "snapshot.forSession(session)" in global_status
    assert "syncViewModel.retryFailed()" in global_status
    assert "queueManager?.retryFailed()" in sync_vm
    assert "WmsRepository(" not in global_status
    scan = read("ui/viewmodel/scan/ScanViewModel.kt")
    assert "queue.displayState.collect" in scan
    assert "snapshot.forSession(RetrofitClient.sessionSnapshot())" in scan
    assert "queue.pendingCount.collect" not in scan
    nav = read("ui/navigation/NavGraph.kt")
    # 2026-12-05：「我的」页加了 onlyWhenPending 形参，调用点跨行；
    # 断言仍锁定「用当前会话快照渲染 GlobalQueueStatus」这一接线。
    assert re.search(r"GlobalQueueStatus\(\s*RetrofitClient\.sessionSnapshot\(\)", nav) is not None
    assert "onlyWhenPending = currentRoute == Screen.Profile.route" in nav
    assert "authState.isLoggedIn" in nav
    assert "currentRoute !in setOf(Screen.Inbound.route, Screen.Outbound.route, Screen.Stocktake.route))" in nav


def test_all_primary_entry_points_use_saved_navigation_and_input():
    nav = read("ui/navigation/NavGraph.kt")
    assert "navController.navigatePrimary(screen.route)" in nav
    helper = function(nav, "NavHostController.navigatePrimary")
    for contract in ("saveState = true", "launchSingleTop = true", "restoreState = true"):
        assert contract in helper
    assert nav.count("navController.navigatePrimary(") == 4
    for filename in ("ScanScreens.kt", "OpeningStockScreen.kt"):
        source = read("ui/screens/" + filename)
        assert 'var manualCode by rememberSaveable { mutableStateOf("") }' in source
        assert 'var manualQty by rememberSaveable { mutableStateOf("1") }' in source


def test_report_summaries_wrap_without_competing_for_one_row():
    for filename, name, count in (
        ("ReportScreens.kt", "DailyReportSummaryContent", 3),
        ("InOutDetailReportScreen.kt", "InOutSummaryContent", 3),
        ("StockDailyReportScreen.kt", "StockDailySummaryContent", 4),
        ("StockLedgerReportScreen.kt", "LedgerSummaryContent", 4),
    ):
        source = read("ui/screens/" + filename)
        assert "fun " + name + "(" in source, filename
        body = function(source, name)
        assert "Column(" in body
        if filename == "ReportScreens.kt":
            assert "summary.unitTotalsData.singleReportQuantityLabel(summary.unitTotals)" in body
            assert "quantity?.let { measurer.measure(it, style = valueStyle, softWrap = false)" in body
            assert "density.fontScale <= 1.3f && measured <" in body
            assert "if (inline)" in body and "} else {" in body
            for required in ("单据", "明细"):
                assert body.count(f'SummaryCell("{required}",') == 2
            assert body.count('quantity?.let { SummaryCell("总数量", it,') == 2
            assert body.count("Row(Modifier.fillMaxWidth()") == 3
            assert body.count("modifier = Modifier.weight(1f)") == count * 2
        elif filename == "InOutDetailReportScreen.kt":
            # Two rows when both totals qualify; a single first row otherwise,
            # always retaining the count. Direction and omission tested separately.
            assert body.count("Row(Modifier.fillMaxWidth()") == 2
            assert body.count('InOutSummaryCell("笔数", "${summary.totalCount}",') == 1
            assert "if (inbound != null && outbound != null)" in body
            assert body.count("modifier = Modifier.weight(1f)") == count + 1
        else:
            assert body.count("Row(Modifier.fillMaxWidth()") == 2
            assert body.count("modifier = Modifier.weight(1f)") == count
            if filename == "StockDailyReportScreen.kt":
                assert "summary.unitTotalsData.singleReportQuantityLabel(summary.unitTotals)?.let" in body
                assert 'StockDailySummaryCell("合计数量", it,' in body
        assert "quantityDisplayText(value)" in source
        assert "containerColor = Primary.copy(alpha = 0.08f).compositeOver(MaterialTheme.colorScheme.background)" in source


def test_surface_headers_use_matching_theme_foregrounds():
    assert "Color.Black.copy(alpha = 0.12f)" in read("ui/theme/Color.kt")
    home = function(read("ui/screens/HomeScreen.kt"), "HomeWorkbench")
    header = function(read("ui/components/WmsComponents.kt"), "WmsGradientHeader")
    assert 'WmsIdentityPanel(' in home and 'color = OnPrimary' in home
    assert 'if (blueBackground) PrimaryDark' in header
    if 'Surface(color = headerColor)' in header:
        assert 'accent.copy(alpha = 0.05f).compositeOver(MaterialTheme.colorScheme.surface)' in header
        assert 'if (blueBackground) Color.White else accent.readableOn(headerColor)' in header
    else:
        assert 'else MaterialTheme.colorScheme.surface' in header
        assert 'Surface(color = background)' in header
        assert 'if (blueBackground) Color.White else MaterialTheme.colorScheme.onSurface' in header
    assert 'if (blueBackground) Color.White else MaterialTheme.colorScheme.onSurfaceVariant' in header
    # Real contrast and 48dp back action: NativeHeaderContrastTest on Android CI.
