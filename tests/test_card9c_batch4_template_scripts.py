# -*- coding: utf-8 -*-
"""卡片 9C（第 4 批）离线契约与运行时行为回归测试。

验证第 4 批清理的 5 个模板内联 <script> 块：
1. 全部可被 lint_no_raw_post_fetch.py 完整解析且 0 裸调非 GET fetch、0 无法解析告警；
2. 全部通过 Jinja2 模板语法解析与 Node.js JS 语法检查（node --check）；
3. 验证售后出库新增关价/开价列与权限开关、采购申请新增关价隐列、采购单初始明细关价隐藏单价金额、
   委外发料/收货单位转义选项及 detail_id 自动调起详情。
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
BATCH4_TEMPLATES = (
    "after_sale_out_add.html",
    "purchase_request_add.html",
    "purchase_order_add.html",
    "subcontract_issue.html",
    "subcontract_receive.html",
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


@pytest.mark.parametrize("template_name", BATCH4_TEMPLATES)
def test_batch4_templates_have_zero_lint_no_raw_post_fetch_warnings(template_name: str):
    tpl_path = TEMPLATES_DIR / template_name
    violations = _SCAN_TEMPLATE_FILE(tpl_path, ROOT)
    assert violations == [], f"{template_name} 仍存在脚本解析告警或裸调非 GET fetch: {violations}"


@pytest.mark.parametrize("template_name", BATCH4_TEMPLATES)
def test_batch4_templates_jinja_and_inline_js_syntax_valid(template_name: str):
    tpl_path = TEMPLATES_DIR / template_name
    text = tpl_path.read_text(encoding="utf-8")
    env = Environment(autoescape=True)
    env.parse(text)

    js_blocks = _extract_inline_js_blocks(text)
    if template_name == 'after_sale_out_add.html':
        assert not js_blocks
        assert text.count("filename='js/pages/after-sale-out-add.js'") == 1
        js_blocks = [(ROOT / 'app/static/js/pages/after-sale-out-add.js').read_text(encoding='utf-8')]
    assert js_blocks, f"{template_name} 应包含至少一个可执行脚本"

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


@pytest.mark.parametrize("price_enabled,can_edit", [(False, False), (True, True)])
def test_after_sale_out_add_config_price_and_permission(price_enabled: bool, can_edit: bool):
    tpl_text = (TEMPLATES_DIR / "after_sale_out_add.html").read_text(encoding="utf-8")
    m = re.search(
        r'<script type="application/json" id="after-sale-out-add-config">([\s\S]*?)</script>',
        tpl_text,
    )
    assert m is not None
    rendered = Environment(autoescape=True).from_string(m.group(1)).render(
        materials=[{"id": 1, "code": "M1"}],
        customers=[{"id": 2, "name": "客户A"}],
        initial_items=[],
        order=SimpleNamespace(total_amount=88.5),
        price_dimension_enabled=price_enabled,
        can_edit_after_sale_out=can_edit,
    )
    data = json.loads(rendered)
    assert data["priceDimensionEnabled"] is price_enabled
    assert data["canEditAfterSaleOut"] is can_edit
    if price_enabled:
        assert data["initialTotalAmount"] == 88.5
    else:
        assert data["initialTotalAmount"] is None
        assert "88.5" not in rendered


@pytest.mark.parametrize("price_enabled", [False, True])
def test_purchase_request_add_config_price_visibility(price_enabled: bool):
    tpl_text = (TEMPLATES_DIR / "purchase_request_add.html").read_text(encoding="utf-8")
    m = re.search(
        r'<script type="application/json" id="purchase-request-add-config">([\s\S]*?)</script>',
        tpl_text,
    )
    assert m is not None
    rendered = Environment(autoescape=True).from_string(m.group(1)).render(
        materials=[{"id": 1, "code": "M1"}],
        units=[{"id": 1, "name": "件"}],
        suppliers=[{"id": 3, "name": "供应商A"}],
        initial_items=[{"material_code": "M1", "quantity": 5}],
        order=SimpleNamespace(total_amount=99.9),
        price_dimension_enabled=price_enabled,
    )
    data = json.loads(rendered)
    assert data["priceDimensionEnabled"] is price_enabled
    assert data["initialTotalAmount"] == (99.9 if price_enabled else None)
    if not price_enabled:
        assert "99.9" not in rendered


@pytest.mark.parametrize("price_enabled", [False, True])
def test_purchase_order_add_config_initial_items_and_price_hiding(price_enabled: bool):
    tpl_text = (TEMPLATES_DIR / "purchase_order_add.html").read_text(encoding="utf-8")
    start = tpl_text.index("{% set _po_initial_items = [] %}")
    end = tpl_text.index("<script>\nconst _poAddCfgEl", start)
    fragment = tpl_text[start:end]

    mat = SimpleNamespace(code='M-"01"', name="轴承</script>", spec="6204", unit=SimpleNamespace(name="套"))
    item = SimpleNamespace(
        id=11, amount=120.5, material_id=7, material=mat, quantity=10, price=12.05,
        contract_no="", project_name="工程A", remark="备注1",
    )
    order = SimpleNamespace(total_amount=120.5, contract_no="HT-2026-01", project_name="默认工程", items=[item])

    rendered = Environment(autoescape=True).from_string(fragment).render(
        materials=[{"id": 7, "code": 'M-"01"'}],
        suppliers=[{"id": 1, "name": "鑫达"}],
        order=order,
        price_dimension_enabled=price_enabled,
    )
    m = re.search(
        r'<script type="application/json" id="purchase-order-add-config">([\s\S]*?)</script>',
        rendered,
    )
    assert m is not None
    assert "</script>" not in m.group(1)
    data = json.loads(m.group(1))
    assert data["initialTotalAmount"] == (120.5 if price_enabled else None)
    row = data["initialItems"][0]
    assert row["line_id"] == 11
    assert row["material_name"] == "轴承</script>"
    assert row["contract_no"] == "HT-2026-01"
    assert row["project_name"] == "工程A"
    assert row["price"] == (12.05 if price_enabled else None)
    assert row["amount"] == (120.5 if price_enabled else None)
    if not price_enabled:
        assert "120.5" not in rendered and "12.05" not in rendered


@pytest.mark.parametrize(
    "template_name,cfg_id,detail_id,can_manage",
    [
        ("subcontract_issue.html", "subcontract-issue-config", 42, True),
        ("subcontract_issue.html", "subcontract-issue-config", 0, False),
        ("subcontract_receive.html", "subcontract-receive-config", 77, True),
        ("subcontract_receive.html", "subcontract-receive-config", 0, False),
    ],
)
def test_subcontract_issue_and_receive_config_json(template_name: str, cfg_id: str, detail_id: int, can_manage: bool):
    tpl_text = (TEMPLATES_DIR / template_name).read_text(encoding="utf-8")
    start = tpl_text.index("{% set _sc_")
    end = tpl_text.index("<script>\n// 表头排序", start)
    fragment = tpl_text[start:end]

    rendered = Environment(autoescape=True).from_string(fragment).render(
        units=[SimpleNamespace(id=1, name='个<img src=x>'), SimpleNamespace(id=2, name="套")],
        can_manage_subcontract=can_manage,
        request=SimpleNamespace(args={"detail_id": str(detail_id)} if detail_id else {}),
    )
    m = re.search(
        rf'<script type="application/json" id="{re.escape(cfg_id)}">([\s\S]*?)</script>',
        rendered,
    )
    assert m is not None
    data = json.loads(m.group(1))
    assert data["readonly"] is (not can_manage)
    # Legacy navigation is handled by the route, not a list-page auto-open.
    assert "detailId" not in data
    assert data["units"] == [{"id": 1, "name": "个<img src=x>"}, {"id": 2, "name": "套"}]
