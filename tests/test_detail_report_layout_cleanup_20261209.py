# -*- coding: utf-8 -*-
"""出入库明细报表精简回归锁（2026-12-09）：
1. 四张出入库明细报表（in_detail / out_detail / requisition_detail / other_out_detail）
   不渲染顶部汇总卡片（#summaryCards）及网页打印顶部汇总行（.print-summary），
   且非明细报表保持原有汇总卡片与打印汇总行不变。
2. 全部入库明细报表（in_detail）移除「用途（purpose）」列、行字段及排序映射，
   同时升级内置 Excel 打印模板版本（detail_v3）以避开旧缓存；
   出库/领料/其他出库明细报表的「用途」列保持不变。
"""
from __future__ import annotations

import ast
import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

from bs4 import BeautifulSoup
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader
import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_PY = ROOT / "app" / "app.py"
REPORT_COLUMNS_PY = APP_PY.parent / "services" / "report_columns.py"
DOC_PRINT_PY = ROOT / "app" / "doc_print_excel.py"
REPORT_VIEW_HTML = ROOT / "app" / "templates" / "report_view.html"

DETAIL_REPORTS = ("in_detail", "out_detail", "requisition_detail", "other_out_detail")
SUMMARY_CARD_REPORTS = (
    "inventory",
    "ledger",
    "warehouse_monthly",
    "material_movement",
    "purchase_order_execution",
)


def _jinja_env():
    env = Environment(
        loader=ChoiceLoader([
            DictLoader({
                "base.html": (
                    "<body class='{% block body_class %}{% endblock %}'>"
                    "{% block content %}{% endblock %}"
                    "{% block extra_js %}{% endblock %}"
                    "</body>"
                )
            }),
            FileSystemLoader(ROOT / "app" / "templates"),
        ]),
        autoescape=True,
    )
    env.globals.update(
        url_for=lambda endpoint, **kw: f"/{endpoint}",
        csrf_token=lambda: "fixture-csrf",
        STATIC_VERSION="test",
        request=SimpleNamespace(args={}),
        current_user=SimpleNamespace(is_authenticated=True, role="warehouse", username="wh", id=1),
    )
    return env


def _render_report(report_type: str, *, price_dimension_enabled: bool) -> BeautifulSoup:
    env = _jinja_env()
    summary_labels = (
        {
            "count": "物料数",
            "beginning_quantity": "期初结存",
            "opening_quantity": "期初结存",
            "in_quantity": "期间入库",
            "out_quantity": "期间出库",
            "ending_quantity": "期末结存",
            "balance_quantity": "期末结存",
        }
        if report_type in ("warehouse_monthly", "material_movement")
        else {"count": "明细行数", "quantity": "数量", "amount": "金额"}
    )
    html = env.get_template("report_view.html").render(
        report_type=report_type,
        title=f"测试报表-{report_type}",
        reconciliation=None,
        null_warehouse_txn_count=0,
        category_rows=[],
        warehouses=[SimpleNamespace(id=1, code="WH001", name="项目仓", status="active")],
        departments=[],
        default_warehouse=SimpleNamespace(id=1, code="WH001", name="项目仓", status="active"),
        summary_labels=summary_labels,
        summary_types={"count": "number", "quantity": "number", "amount": "money"},
        filters_config={"date": True, "material": True, "supplier": True, "customer": True, "status": True},
        price_dimension_enabled=price_dimension_enabled,
    )
    return BeautifulSoup(html, "html.parser")


@pytest.mark.parametrize("report_type", DETAIL_REPORTS)
@pytest.mark.parametrize("price_enabled", [False, True])
def test_detail_reports_omit_summary_cards(report_type, price_enabled):
    soup = _render_report(report_type, price_dimension_enabled=price_enabled)
    assert soup.select_one("#summaryCards") is None
    assert soup.select_one("#summaryCount") is None
    assert soup.select_one("#summaryQuantity") is None
    assert soup.select_one("#reportAmountCard") is None


@pytest.mark.parametrize("report_type", SUMMARY_CARD_REPORTS)
def test_non_detail_reports_keep_summary_cards(report_type):
    soup = _render_report(report_type, price_dimension_enabled=False)
    assert soup.select_one("#summaryCards") is not None


def test_detail_reports_render_summary_safe_and_omit_print_summary_runtime():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required for report runtime verification")
    script = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const src = fs.readFileSync(JSON.parse(process.argv[1]), 'utf8');
const shared = fs.readFileSync(JSON.parse(process.argv[2]), 'utf8');

function sliceBetween(text, startToken, endToken) {
  const s = text.indexOf(startToken);
  const e = text.indexOf(endToken, s);
  assert(s >= 0 && e > s, `missing slice ${startToken} -> ${endToken}`);
  return text.slice(s, e);
}

const escapeFn = sliceBetween(shared, 'function escapeHtml(', '\nfunction openAdd(');
const printFn = sliceBetween(src, 'function renderPrintArea(', '\nfunction buildParams(');
const formatAndSummary = sliceBetween(src, 'const STATUS_LABELS = {', '\nfunction renderTable(');

function runFor(reportType, withDomCards) {
  const area = { innerHTML: '' };
  const cards = withDomCards
    ? { summaryCount: { textContent: '' }, summaryQuantity: { textContent: '' }, summaryAmount: { textContent: '' } }
    : {};
  const ctx = {
    reportType,
    reportTitle: '测试报表',
    summaryLabels: { count: '明细行数', quantity: '入库数量', amount: '入库金额' },
    summaryTypes: { count: 'number', quantity: 'number', amount: 'money' },
    MAX_PRINT_ROWS: 10000,
    window: {},
    Date,
    document: {
      getElementById(id) {
        if (id === 'printArea') return area;
        return cards[id] || null;
      },
    },
  };
  vm.createContext(ctx);
  vm.runInContext(escapeFn + '\n' + formatAndSummary + '\n' + printFn, ctx);
  ctx.renderSummary(null);
  ctx.renderSummary({ count: 12, quantity: 34, amount: 56, unit_totals: [{unit:'件', quantity:34}] });
  ctx.renderPrintArea(
    [{ field: 'material_code', title: '物料编码' }, { field: 'quantity', title: '数量', type: 'number' }],
    [{ material_code: 'M01', quantity: 34 }],
    false,
    {
      title: '测试报表',
      metaParts: ['仓库：项目仓'],
      summary: { count: 12, quantity: 34, amount: 56 },
      summaryLabels: { count: '明细行数', quantity: '入库数量', amount: '入库金额' },
      summaryTypes: { count: 'number', quantity: 'number', amount: 'money' },
    },
  );
  return { area, cards };
}

for (const rt of ['in_detail', 'out_detail', 'requisition_detail', 'other_out_detail']) {
  const { area } = runFor(rt, false);
  assert.equal(area.innerHTML.includes('print-summary'), false, rt + ' should omit print-summary');
  assert.equal(area.innerHTML.includes('筛选结果汇总'), false, rt + ' should omit summary header');
  assert.match(area.innerHTML, /<td>M01<\/td>/);
}

const inv = runFor('inventory', true);
assert.equal(inv.cards.summaryCount.textContent, '12');
assert.equal(inv.cards.summaryQuantity.textContent, '34 件');
assert.equal(inv.cards.summaryAmount.textContent, '¥56.00');
assert.equal(inv.area.innerHTML.includes('print-summary'), true);
assert.match(inv.area.innerHTML, /筛选结果汇总/);
"""
    res = subprocess.run(
        [node, "-e", script, json.dumps(str(REPORT_VIEW_HTML)), json.dumps(str(ROOT / "app" / "static" / "js" / "app.js"))],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert res.returncode == 0, res.stderr


def _func_source(path: Path, func_name: str) -> str:
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            return ast.get_source_segment(src, node) or ""
    raise AssertionError(f"Function {func_name} not found in {path}")


def test_in_detail_removes_purpose_while_out_detail_keeps_purpose():
    in_cols_src = _func_source(REPORT_COLUMNS_PY, "_in_detail_columns")
    assert "'purpose'" not in in_cols_src
    assert "'用途'" not in in_cols_src

    in_row_src = _func_source(APP_PY.parent / "services/in_detail_report.py", "_in_detail_row")
    assert "'purpose'" not in in_row_src

    in_detail_src = (APP_PY.parent / "services/in_detail_report.py").read_text(encoding="utf-8")
    in_detail_tree = ast.parse(in_detail_src)
    sort_node = next(
        node for node in in_detail_tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "_IN_DETAIL_SORT_MAP" for t in node.targets)
    )
    sort_seg = ast.get_source_segment(in_detail_src, sort_node) or ""
    assert "'purpose'" not in sort_seg

    # 出库/领料/其他出库明细仍保留「用途」列（表示物料用在哪个产品上）
    out_cols_src = _func_source(REPORT_COLUMNS_PY, "_out_detail_columns")
    assert out_cols_src.count("{'field': 'purpose', 'title': '用途'}") == 3
    out_row_src = _func_source(APP_PY.parent / "services/out_detail_report.py", "_out_detail_row")
    assert "'purpose': order.purpose or ''" in out_row_src


def test_in_detail_builtin_excel_template_bumps_cache_version():
    dyn_src = _func_source(DOC_PRINT_PY, "_dynamic_report_template")
    assert "detail_v3_price" in dyn_src and "detail_v3_quantity" in dyn_src
    assert "detail_v2_price" in dyn_src and "detail_v2_quantity" in dyn_src

    path_src = _func_source(DOC_PRINT_PY, "_report_builtin_abspath")
    assert "'detail_v3' if report_type == 'in_detail' else 'detail_v2'" in path_src
