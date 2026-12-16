# -*- coding: utf-8 -*-
"""卡片 9C（第 3 批）离线契约与运行时行为回归测试。

验证第 3 批清理的 5 个中等复杂度模板内联 <script> 块：
1. 全部可被 lint_no_raw_post_fetch.py 完整解析且 0 裸调非 GET fetch、0 无法解析告警；
2. 全部通过 Jinja2 模板语法解析与 Node.js JS 语法检查（node --check）；
3. 验证各模板 JSON 配置块的渲染与运行时边界（销售新增/编辑含关价隐藏金额、
   库存调整库位必填与反提交路径、打印路由工作站打印机映射、入库下推普通/售后换货双分支）。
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
BATCH3_TEMPLATES = (
    "sales_order_add.html",
    "sales_order_edit.html",
    "adjustment_add.html",
    "print_routing.html",
    "in_order_push.html",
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


@pytest.mark.parametrize("template_name", BATCH3_TEMPLATES)
def test_batch3_templates_have_zero_lint_no_raw_post_fetch_warnings(template_name: str):
    tpl_path = TEMPLATES_DIR / template_name
    violations = _SCAN_TEMPLATE_FILE(tpl_path, ROOT)
    assert violations == [], f"{template_name} 仍存在脚本解析告警或裸调非 GET fetch: {violations}"


@pytest.mark.parametrize("template_name", BATCH3_TEMPLATES)
def test_batch3_templates_jinja_and_inline_js_syntax_valid(template_name: str):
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


def test_sales_order_add_config_json_rendering():
    tpl_text = (TEMPLATES_DIR / "sales_order_add.html").read_text(encoding="utf-8")
    m = re.search(
        r'<script type="application/json" id="sales-order-add-config">([\s\S]*?)</script>',
        tpl_text,
    )
    assert m is not None
    rendered = Environment(autoescape=True).from_string(m.group(1)).render(
        materials=[{"id": 1, "code": 'M-"01"', "name": "轴承</script>"}],
        default_tax_rate=0.06,
        url_for=lambda ep: f"/u/{ep}",
    )
    assert "</script>" not in rendered
    data = json.loads(rendered)
    assert data["defaultTaxRate"] == 0.06
    assert data["addUrl"] == "/u/sales_order_add"
    assert data["addPageUrl"] == "/u/sales_order_add_page"
    assert data["materials"][0]["name"] == "轴承</script>"


@pytest.mark.parametrize("price_enabled", [False, True])
def test_sales_order_edit_config_price_visibility(price_enabled: bool):
    tpl_text = (TEMPLATES_DIR / "sales_order_edit.html").read_text(encoding="utf-8")
    m = re.search(
        r'<script type="application/json" id="sales-order-edit-config">([\s\S]*?)</script>',
        tpl_text,
    )
    assert m is not None
    rendered = Environment(autoescape=True).from_string(m.group(1)).render(
        material_list=[{"id": 2, "code": "M02"}],
        default_tax_rate=0.13,
        existing_items=[{"code": "M02", "quantity": 5}],
        price_dimension_enabled=price_enabled,
        order=SimpleNamespace(id=88, total_amount=113.0, untaxed_amount=100.0, tax_amount=13.0),
        url_for=lambda ep, id: f"/u/{ep}/{id}",
    )
    data = json.loads(rendered)
    assert data["orderId"] == 88
    assert data["editUrl"] == "/u/sales_order_edit/88"
    if price_enabled:
        assert data["originalFinancialHeader"] == {"included": 113.0, "untaxed": 100.0, "tax": 13.0}
    else:
        assert data["originalFinancialHeader"] == {}
        assert "113.0" not in rendered and "100.0" not in rendered


@pytest.mark.parametrize("loc_enabled,readonly", [(False, False), (True, False), (True, True)])
def test_adjustment_add_config_location_and_revert(loc_enabled: bool, readonly: bool):
    tpl_text = (TEMPLATES_DIR / "adjustment_add.html").read_text(encoding="utf-8")
    m = re.search(
        r'<script type="application/json" id="adjustment-add-config">([\s\S]*?)</script>',
        tpl_text,
    )
    assert m is not None
    rendered = Environment(autoescape=True).from_string(m.group(1)).render(
        materials=[{"id": 1, "code": "M1"}],
        existing_items=[],
        readonly=readonly,
        location_management_enabled=loc_enabled,
        order_id=32,
    )
    data = json.loads(rendered)
    assert data["locationManagementEnabled"] is loc_enabled
    assert data["readonly"] is readonly
    assert data["orderId"] == 32


def test_print_routing_ws_printers_json_runtime():
    tpl_text = (TEMPLATES_DIR / "print_routing.html").read_text(encoding="utf-8")
    start = tpl_text.index("{% set _ws_printers_map = {} %}")
    end = tpl_text.index("function copyToken(", start)
    fragment = tpl_text[start:end]

    rendered = Environment(autoescape=True).from_string(fragment).render(
        workstations=[
            SimpleNamespace(
                id=10,
                print_devices=[
                    SimpleNamespace(id=101, display_name='热敏"主"机', enabled=True),
                    SimpleNamespace(id=102, display_name="备用激光", enabled=False),
                ],
            ),
            SimpleNamespace(id=20, print_devices=[]),
        ]
    )
    m = re.search(
        r'<script type="application/json" id="print-routing-ws-printers">([\s\S]*?)</script>',
        rendered,
    )
    assert m is not None
    js_part = rendered[rendered.index("<script>") + len("<script>"):]
    out = _run_node(
        r"""
        const vm = require('node:vm');
        const p = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
        const ctx = {
            document: {
                getElementById: (id) => id === 'print-routing-ws-printers' ? { textContent: p.jsonText } : null
            }
        };
        ctx.window = ctx;
        vm.runInNewContext(p.script, ctx);
        process.stdout.write(JSON.stringify({ w10: ctx.WS_PRINTERS[10], w20: ctx.WS_PRINTERS[20] }));
        """,
        {"jsonText": m.group(1), "script": js_part},
    )
    assert out == {
        "w10": [
            {"id": 101, "name": '热敏"主"机', "enabled": 1},
            {"id": 102, "name": "备用激光", "enabled": 0},
        ],
        "w20": [],
    }


@pytest.mark.parametrize("is_exchange,expected_title_prefix", [(False, "下推售后出库单"), (True, "下推售后补发单")])
def test_in_order_push_config_exchange_branch(is_exchange: bool, expected_title_prefix: str):
    tpl_text = (TEMPLATES_DIR / "in_order_push.html").read_text(encoding="utf-8")
    m = re.search(
        r'<script type="application/json" id="in-order-push-config">([\s\S]*?)</script>',
        tpl_text,
    )
    assert m is not None
    rendered_cfg = Environment(autoescape=True).from_string(m.group(1)).render(
        is_exchange=is_exchange,
        order=SimpleNamespace(id=55, order_no="IN-2026-0055"),
        url_for=lambda ep, id: f"/in_order/{id}/push",
    )
    js_blocks = _extract_inline_js_blocks(tpl_text)
    assert len(js_blocks) == 1

    out = _run_node(
        r"""
        const vm = require('node:vm');
        const p = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
        let origDeviceClicks = 0;
        const makeEl = (val = '') => ({
            value: val,
            disabled: false,
            classList: { toggle() {} },
            addEventListener() {}
        });
        const nodes = {
            targetType: makeEl('after_sale_out'),
            customerWrap: makeEl(), reasonWrap: makeEl(), purposeWrap: makeEl(),
            departmentWrap: makeEl(), pickerWrap: makeEl(),
            lineSearch: makeEl(), selectAll: makeEl(), clearAll: makeEl(), createDraft: makeEl(),
            purpose: makeEl(), departmentId: makeEl(), picker: makeEl(), customerId: makeEl(), reason: makeEl()
        };
        const origBtn = {
            dataset: { box: 'BOX-9' },
            addEventListener: (_ev, _fn) => { origDeviceClicks += 1; }
        };
        const document = {
            title: '',
            getElementById: (id) => id === 'in-order-push-config' ? { textContent: p.jsonText } : (nodes[id] || null),
            querySelectorAll: (sel) => sel === '.original-device' ? [origBtn] : []
        };
        const ctx = { document, Map, Date, Math };
        ctx.window = ctx;
        vm.runInNewContext(p.script, ctx);
        process.stdout.write(JSON.stringify({ title: document.title, origDeviceClicks }));
        """,
        {"jsonText": rendered_cfg, "script": js_blocks[0]},
    )
    assert out["title"] == f"{expected_title_prefix} - IN-2026-0055"
    assert out["origDeviceClicks"] == (1 if is_exchange else 0)
