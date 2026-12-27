# -*- coding: utf-8 -*-
"""BUG-2026-12-10-006 回归测试：
1. Android 出入库明细页面：选中「入库」仅显示「笔数 + 入库合计」并隐藏「出库合计」，
   选中「出库」仅显示「笔数 + 出库合计」并隐藏「入库合计」，选中「全部」显示三格。
2. 同类消费点（PC 网页《退货质量分析表》）：按「仅采购退货」/「仅销售退货」筛选时，
   summary['breakdown_text'] 只显示所选方向的次数和金额，不展示反向 0 次 / ¥0.00。
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from services.aging_return_reports import summarize_return_quality_rows  # noqa: E402

IN_OUT_SCREEN = (
    ROOT
    / "app"
    / "android-native-wms"
    / "app"
    / "src"
    / "main"
    / "java"
    / "com"
    / "factory"
    / "wms"
    / "ui"
    / "screens"
    / "InOutDetailReportScreen.kt"
)
ANDROID_DIRECTION_TEST = (
    ROOT
    / "app"
    / "android-native-wms"
    / "app"
    / "src"
    / "test"
    / "java"
    / "com"
    / "factory"
    / "wms"
    / "InOutSummaryDirectionTest.kt"
)
APP_PY = ROOT / "app" / "app.py"


def _kotlin_function_body(source: str, name: str) -> str:
    start = source.index(f"fun {name}(")
    paren = source.index("(", start)
    depth = 0
    for end in range(paren, len(source)):
        depth += (source[end] == "(") - (source[end] == ")")
        if depth == 0:
            break
    brace = source.index("{", end)
    depth = 0
    for idx in range(brace, len(source)):
        depth += (source[idx] == "{") - (source[idx] == "}")
        if depth == 0:
            return source[start:idx + 1]
    raise AssertionError(f"Unclosed function: {name}")


def test_android_inout_summary_respects_selected_direction():
    screen_src = IN_OUT_SCREEN.read_text(encoding="utf-8")
    assert "InOutSummaryContent(summary, uiState.direction)" in screen_src

    body = _kotlin_function_body(screen_src, "InOutSummaryContent")
    assert "direction: InOutDirection = InOutDirection.ALL" in body
    for name, other, units in (("inbound", "OUT", "in"), ("outbound", "IN", "out")):
        assert re.search(
            rf"val {name} = if \(direction != InOutDirection\.{other}\) \{{\s*"
            rf"summary\.{units}UnitsData\.singleReportQuantityLabel\(summary\.{units}Units\)"
            r"\s*\} else null", body,
        )
    assert 'InOutSummaryCell("笔数", "${summary.totalCount}",' in body
    assert re.search(r'if \(inbound != null\) \{\s*InOutSummaryCell\("入库合计", inbound,', body)
    assert re.search(r'else if \(outbound != null\) \{\s*InOutSummaryCell\("出库合计", outbound,', body)
    assert re.search(r'if \(inbound != null && outbound != null\) \{\s*Row\([^\n]+\n'
                     r'\s*InOutSummaryCell\("出库合计", outbound,', body)

    kt_test_src = ANDROID_DIRECTION_TEST.read_text(encoding="utf-8")
    for test_name, labels in (
        ("allDirectionShowsCountInboundAndOutbound", {"入库合计": "assertIsDisplayed", "出库合计": "assertIsDisplayed"}),
        ("inboundDirectionHidesOutboundTotal", {"入库合计": "assertIsDisplayed", "出库合计": "assertDoesNotExist"}),
        ("outboundDirectionHidesInboundTotal", {"入库合计": "assertDoesNotExist", "出库合计": "assertIsDisplayed"}),
        ("mixedUnitsNeverRenderAggregatesOrJoinedZeros", {"入库合计": "assertDoesNotExist", "出库合计": "assertDoesNotExist"}),
    ):
        tested = _kotlin_function_body(kt_test_src, test_name)
        count = '14' if test_name.startswith('mixedUnits') else '笔数'
        assert f'compose.onNodeWithText("{count}").assertIsDisplayed()' in tested
        for label, assertion in labels.items():
            assert f'compose.onNodeWithText("{label}").{assertion}()' in tested


def test_return_quality_summary_hides_opposite_direction_breakdown():
    pur_rows = [
        {
            "direction": "purchase",
            "direction_label": "采购退货",
            "unit": "个",
            "return_count": 3,
            "return_quantity": 12,
            "return_amount": 360.0,
            "reason_summary": "规格不符×3",
        }
    ]
    sal_rows = [
        {
            "direction": "sales",
            "direction_label": "销售退货",
            "unit": "米",
            "return_count": 2,
            "return_quantity": 8,
            "return_amount": 240.0,
            "reason_summary": "表面划伤×2",
        }
    ]

    s_all = summarize_return_quality_rows(pur_rows + sal_rows, include_prices=True, return_direction="all")
    assert "采购退货 3 次 · 销售退货 2 次" in s_all["breakdown_text"]
    assert "采购退货 ¥360.00 · 销售退货 ¥240.00" in s_all["breakdown_text"]

    s_pur = summarize_return_quality_rows(pur_rows, include_prices=True, return_direction="purchase")
    assert "采购退货 3 次" in s_pur["breakdown_text"]
    assert "采购退货 ¥360.00" in s_pur["breakdown_text"]
    assert "销售退货" not in s_pur["breakdown_text"]
    assert s_pur["purchase_return_count"] == 3 and s_pur["sales_return_count"] == 0

    s_sal = summarize_return_quality_rows(sal_rows, include_prices=True, return_direction="sales")
    assert "销售退货 2 次" in s_sal["breakdown_text"]
    assert "销售退货 ¥240.00" in s_sal["breakdown_text"]
    assert "采购退货" not in s_sal["breakdown_text"]
    assert s_sal["sales_return_count"] == 2 and s_sal["purchase_return_count"] == 0

    s_pur_no_price = summarize_return_quality_rows(pur_rows, include_prices=False, return_direction="purchase")
    assert "采购退货 3 次" in s_pur_no_price["breakdown_text"]
    assert "价格维度未启用" in s_pur_no_price["breakdown_text"]
    assert "销售退货" not in s_pur_no_price["breakdown_text"]


def test_app_passes_return_direction_to_summarize_return_quality_rows():
    entry = ast.parse(APP_PY.read_text(encoding="utf-8"))
    assert any(isinstance(n, ast.ImportFrom) and n.module == 'assembly.report_api'
               and any(a.name == '_service_build_return_quality_analysis_report' and not a.asname
                       for a in n.names) for n in entry.body)
    entry.body.extend(ast.parse((APP_DIR / 'assembly/report_api.py').read_bytes()).body)
    service = APP_DIR / "services" / "return_quality_report.py"
    report = ast.parse(service.read_text(encoding="utf-8"))
    assert any(
        isinstance(node, ast.ImportFrom)
        and node.module == "services.return_quality_report"
        and any(alias.name == "_build_return_quality_analysis_report" for alias in node.names)
        for node in entry.body
    )
    found_kw = False
    for node in (*ast.walk(entry), *ast.walk(report)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "summarize_return_quality_rows"
        ):
            kw_names = {kw.arg for kw in node.keywords}
            assert "return_direction" in kw_names
            found_kw = True
    assert found_kw, "报表调用链中未找到 summarize_return_quality_rows(..., return_direction=...)"
