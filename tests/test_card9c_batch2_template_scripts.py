# -*- coding: utf-8 -*-
"""卡片 9C（第 2 批）离线契约与运行时行为回归测试。

验证次批清理的 5 个模板内联 <script> 块：
1. 全部可被 lint_no_raw_post_fetch.py 完整解析且 0 裸调非 GET fetch、0 无法解析告警；
2. 全部通过 Jinja2 模板语法解析与 Node.js JS 语法检查（node --check）；
3. 通过 Jinja2 真实渲染 + Node.js VM 沙箱，验证 5 个页面的配置注入、关价隐列、
   工单状态回刷开关、多版本 BOM 匹配及自定义单据标签与重构前行为一致。
"""
from __future__ import annotations

import json
import re
import runpy
import shutil
import subprocess
import tempfile
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

import pytest
from jinja2 import Environment

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES_DIR = ROOT / "app" / "templates"
BATCH2_TEMPLATES = (
    "sales_order_detail.html",
    "work_order_detail.html",
    "after_sale_out_detail.html",
    "work_order_add.html",
    "purchase_request_detail.html",
)

_LINT_MOD = runpy.run_path(str(ROOT / "scripts" / "lint_no_raw_post_fetch.py"))
_SCAN_TEMPLATE_FILE = _LINT_MOD["scan_template_file"]
_SCRIPT_BLOCK = _LINT_MOD["_SCRIPT_BLOCK"]


class _ScriptTagParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.attrs: dict[str, str | None] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "script":
            self.attrs = {k.lower(): v for k, v in attrs}


def _extract_inline_js_blocks(html_text: str) -> list[str]:
    blocks: list[str] = []
    for match in _SCRIPT_BLOCK.finditer(html_text):
        open_tag = html_text[match.start():match.start(1)]
        parser = _ScriptTagParser()
        parser.feed(open_tag)
        script_type = (parser.attrs.get("type") or "").strip().lower()
        if script_type == "application/json":
            continue
        blocks.append(match.group(1))
    return blocks


def _run_node(program: str, payload: dict) -> dict:
    node = shutil.which("node")
    assert node, "需要 Node.js 执行模板脚本运行时回归测试"
    result = subprocess.run(
        [node, "--max-old-space-size=64", "-e", program],
        input=json.dumps(payload, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )
    assert result.returncode == 0, f"Node 执行失败:\nSTDOUT: {result.stdout}\nSTDERR: {result.stderr}"
    return json.loads(result.stdout) if result.stdout.strip() else {}


@pytest.mark.parametrize("template_name", BATCH2_TEMPLATES)
def test_batch2_templates_have_zero_lint_no_raw_post_fetch_warnings(template_name: str):
    tpl_path = TEMPLATES_DIR / template_name
    violations = _SCAN_TEMPLATE_FILE(tpl_path, ROOT)
    assert violations == [], f"{template_name} 仍存在脚本解析告警或裸调非 GET fetch: {violations}"


@pytest.mark.parametrize("template_name", BATCH2_TEMPLATES)
def test_batch2_templates_jinja_and_inline_js_syntax_valid(template_name: str):
    tpl_path = TEMPLATES_DIR / template_name
    text = tpl_path.read_text(encoding="utf-8")
    env = Environment(autoescape=True)
    env.parse(text)

    js_blocks = _extract_inline_js_blocks(text)
    assert js_blocks, f"{template_name} 应包含至少一个可执行内联 <script>"

    node = shutil.which("node")
    assert node, "需要 Node.js 执行 JS 语法检查"
    with tempfile.TemporaryDirectory() as td:
        for idx, code in enumerate(js_blocks):
            js_file = Path(td) / f"{template_name}_{idx}.js"
            js_file.write_text(code, encoding="utf-8")
            proc = subprocess.run(
                [node, "--check", str(js_file)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=10,
            )
            assert proc.returncode == 0, f"{template_name} 第 {idx} 段内联 JS 语法无效:\n{proc.stderr}"


def test_sales_order_detail_config_json_runtime():
    tpl_text = (TEMPLATES_DIR / "sales_order_detail.html").read_text(encoding="utf-8")
    start = tpl_text.index('<script type="application/json" id="sales-order-detail-config">')
    end = tpl_text.index("{% endblock %}", start)
    fragment = tpl_text[start:end]

    env = Environment(autoescape=True)
    rendered = env.from_string(fragment).render(
        sales_return_url='/sales?q="A&B"&page=2',
        order=SimpleNamespace(id=77),
        url_for=lambda ep, **kw: f"/u/{ep}/{kw.get('id', '')}",
    )
    json_match = re.search(
        r'<script type="application/json" id="sales-order-detail-config">([\s\S]*?)</script>',
        rendered,
    )
    assert json_match is not None
    js_blocks = _extract_inline_js_blocks(rendered)
    assert len(js_blocks) == 1

    out = _run_node(
        r"""
        const vm = require('node:vm');
        const p = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
        const ctx = {
            document: {
                getElementById: (id) => id === 'sales-order-detail-config' ? { textContent: p.jsonText } : null
            }
        };
        ctx.window = ctx;
        vm.runInNewContext(p.script, ctx);
        process.stdout.write(JSON.stringify(ctx.getSalesOrderDetailConfig()));
        """,
        {"jsonText": json_match.group(1), "script": js_blocks[0]},
    )
    assert out == {
        "salesReturnUrl": '/sales?q="A&B"&page=2',
        "createOutboundUrl": "/u/create_sales_outbound_draft/77",
        "createWorkOrderUrl": "/u/create_work_order_from_sales/77",
        "closeSalesOrderUrl": "/u/close_sales_order/77",
        "reopenSalesOrderUrl": "/u/reopen_sales_order/77",
        "aiAnomalyUrl": "/u/api_ai_sales_order_anomaly_analysis/77",
    }


@pytest.mark.parametrize("status,expect_listener", [("draft", False), ("released", True)])
def test_work_order_detail_config_and_visibility_sync(status: str, expect_listener: bool):
    tpl_text = (TEMPLATES_DIR / "work_order_detail.html").read_text(encoding="utf-8")
    start = tpl_text.index('<script type="application/json" id="work-order-detail-config">')
    end = tpl_text.index("{% endblock %}", start)
    fragment = tpl_text[start:end]

    env = Environment(autoescape=True)
    rendered = env.from_string(fragment).render(
        order=SimpleNamespace(id=19, status=status),
        url_for=lambda ep, **kw: f"/wo/{ep}" + (f"/{kw['id']}" if "id" in kw else ""),
    )
    json_match = re.search(
        r'<script type="application/json" id="work-order-detail-config">([\s\S]*?)</script>',
        rendered,
    )
    assert json_match is not None
    cfg = json.loads(json_match.group(1))
    assert cfg["syncProgressOnReturn"] is expect_listener
    assert cfg["deleteUrl"] == "/wo/work_order_delete/19"
    assert cfg["listUrl"] == "/wo/work_order_list"
    js_blocks = _extract_inline_js_blocks(rendered)
    assert len(js_blocks) == 1

    out = _run_node(
        r"""
        const vm = require('node:vm');
        const p = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
        const events = [];
        const ctx = {
            Date,
            location: { reload() {} },
            document: {
                hidden: false,
                getElementById: (id) => id === 'work-order-detail-config' ? { textContent: p.jsonText } : null,
                addEventListener: (ev) => events.push(ev),
                querySelector: () => null,
                querySelectorAll: () => []
            }
        };
        ctx.window = ctx;
        vm.runInNewContext(p.script, ctx);
        process.stdout.write(JSON.stringify({ hasVisibility: events.includes('visibilitychange') }));
        """,
        {"jsonText": json_match.group(1), "script": js_blocks[0]},
    )
    assert out["hasVisibility"] is expect_listener


@pytest.mark.parametrize("doc_label,price_enabled", [("售后出库单", False), ("售后补发单", True)])
def test_after_sale_out_detail_config_columns_and_label(doc_label: str, price_enabled: bool):
    tpl_text = (TEMPLATES_DIR / "after_sale_out_detail.html").read_text(encoding="utf-8")
    start = tpl_text.index('<span id="after-sale-out-detail-config"')
    end = tpl_text.index("<script src=", start)
    fragment = tpl_text[start:end]

    env = Environment(autoescape=True)
    rendered = env.from_string(fragment).render(
        doc_label=doc_label,
        price_dimension_enabled=price_enabled,
    )
    label_match = re.search(r'data-doc-label="([^"]*)"', rendered)
    price_match = re.search(r'data-price-enabled="([^"]*)"', rendered)
    assert label_match and label_match.group(1) == doc_label
    assert price_match and price_match.group(1) == ("1" if price_enabled else "0")

    js_blocks = _extract_inline_js_blocks(rendered)
    assert len(js_blocks) == 1

    out = _run_node(
        r"""
        const vm = require('node:vm');
        const p = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
        let initOpts = null;
        let readyFn = null;
        let confirmText = null;
        const cfgNode = {
            getAttribute: (k) => k === 'data-doc-label' ? p.docLabel : k === 'data-price-enabled' ? p.priceAttr : null
        };
        const ctx = {
            ExcelImportExport: function(opts) { initOpts = opts; },
            WMS: { runDocumentAction: (_k, fn) => fn() },
            showConfirm: (msg) => { confirmText = msg; return Promise.resolve(false); },
            document: {
                getElementById: (id) => id === 'after-sale-out-detail-config' ? cfgNode : null,
                addEventListener: (ev, fn) => { if (ev === 'DOMContentLoaded') readyFn = fn; }
            }
        };
        ctx.window = ctx;
        vm.runInNewContext(p.script, ctx);
        readyFn();
        ctx.completeOrder(5);
        process.stdout.write(JSON.stringify({
            fileName: initOpts.fileName,
            fields: initOpts.columns.map(c => c.field),
            confirmText
        }));
        """,
        {"docLabel": doc_label, "priceAttr": price_match.group(1), "script": js_blocks[0]},
    )
    assert out["fileName"] == f"{doc_label}明细"
    assert ("price" in out["fields"]) is price_enabled
    assert ("amount" in out["fields"]) is price_enabled
    assert doc_label in out["confirmText"]


def test_work_order_add_bom_config_json_runtime():
    tpl_text = (TEMPLATES_DIR / "work_order_add.html").read_text(encoding="utf-8")
    start = tpl_text.index("{% set _wo_boms_payload = [] %}")
    end = tpl_text.index("{% endblock %}", start)
    fragment = tpl_text[start:end]

    env = Environment(autoescape=True)
    rendered = env.from_string(fragment).render(
        boms=[
            SimpleNamespace(id=1, bom_no='BOM-"A"', product_code="P01", product_name="成品A", version="1.0"),
            SimpleNamespace(id=2, bom_no="BOM-B1", product_code="P02", product_name="成品B", version="v2"),
            SimpleNamespace(id=3, bom_no="BOM-B2", product_code="P02", product_name="成品B", version="3.0"),
        ],
        url_for=lambda ep: f"/wo/{ep}",
    )
    json_match = re.search(
        r'<script type="application/json" id="work-order-add-config">([\s\S]*?)</script>',
        rendered,
    )
    assert json_match is not None
    payload = json.loads(json_match.group(1))
    assert payload["addUrl"] == "/wo/work_order_add"
    assert payload["listUrl"] == "/wo/work_order_list"
    assert len(payload["boms"]) == 3
    assert payload["boms"][0]["bom_no"] == 'BOM-"A"'

    js_blocks = _extract_inline_js_blocks(rendered)
    assert len(js_blocks) == 1
    out = _run_node(
        r"""
        const vm = require('node:vm');
        const p = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
        let pickerCfg = null;
        const bomOptions = [];
        const bomSelect = {
            value: '',
            set innerHTML(_) { bomOptions.length = 0; },
            appendChild(opt) { bomOptions.push(opt); },
            addEventListener() {}
        };
        const listEl = { replaceChildren() {}, appendChild() {} };
        const preview = { hidden: true, querySelector: () => listEl };
        const ctx = {
            URLSearchParams,
            WMS: { MaterialPicker: { create: (cfg) => { pickerCfg = cfg; } } },
            document: {
                createElement: () => ({ value: '', textContent: '', title: '' }),
                querySelector: () => ({ value: '', addEventListener() {} }),
                getElementById: (id) => {
                    if (id === 'work-order-add-config') return { textContent: p.jsonText };
                    if (id === 'woBomSelect') return bomSelect;
                    if (id === 'woBomPreview') return preview;
                    if (id === 'woMaterialSearch' || id === 'woMaterialDropdown' || id === 'woMaterialId') return { value: '' };
                    return null;
                }
            }
        };
        ctx.window = ctx;
        vm.runInNewContext(p.script, ctx);
        pickerCfg.onSelect({ id: 10, code: 'P01', name: '成品A' });
        const singleVal = bomSelect.value;
        pickerCfg.onSelect({ id: 20, code: 'P02', name: '成品B' });
        const multiVal = bomSelect.value;
        const multiCount = bomOptions.length;
        process.stdout.write(JSON.stringify({ singleVal, multiVal, multiCount }));
        """,
        {"jsonText": json_match.group(1), "script": js_blocks[0]},
    )
    assert out == {"singleVal": "1", "multiVal": "", "multiCount": 3}


@pytest.mark.parametrize("price_enabled", [False, True])
def test_purchase_request_detail_price_columns_toggle(price_enabled: bool):
    tpl_text = (TEMPLATES_DIR / "purchase_request_detail.html").read_text(encoding="utf-8")
    start = tpl_text.index('<script type="application/json" id="purchase-request-detail-config">')
    end = tpl_text.index("<script src=", start)
    fragment = tpl_text[start:end]

    env = Environment(autoescape=True)
    rendered = env.from_string(fragment).render(price_dimension_enabled=price_enabled)
    json_match = re.search(
        r'<script type="application/json" id="purchase-request-detail-config">([\s\S]*?)</script>',
        rendered,
    )
    assert json_match is not None
    js_blocks = _extract_inline_js_blocks(rendered)
    assert len(js_blocks) == 1

    out = _run_node(
        r"""
        const vm = require('node:vm');
        const p = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
        let initOpts = null;
        const readyFns = [];
        const ctx = {
            ExcelImportExport: function(opts) { initOpts = opts; },
            document: {
                getElementById: (id) => id === 'purchase-request-detail-config' ? { textContent: p.jsonText } : null,
                querySelectorAll: () => [],
                addEventListener: (ev, fn) => { if (ev === 'DOMContentLoaded') readyFns.push(fn); }
            }
        };
        ctx.window = ctx;
        vm.runInNewContext(p.script, ctx);
        readyFns.forEach(fn => fn());
        process.stdout.write(JSON.stringify(initOpts.columns.map(c => c.field)));
        """,
        {"jsonText": json_match.group(1), "script": js_blocks[0]},
    )
    assert ("estimated_price" in out) is price_enabled
    assert ("estimated_amount" in out) is price_enabled
    assert "material_code" in out and "contract_no" in out and "remark" in out
