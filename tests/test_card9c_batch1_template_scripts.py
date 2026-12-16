# -*- coding: utf-8 -*-
"""卡片 9C（第 1 批）离线契约与运行时行为回归测试。

验证首批清理的 5 个模板内联 <script> 块：
1. 全部可被 lint_no_raw_post_fetch.py 完整解析且 0 裸调非 GET fetch、0 无法解析告警；
2. 全部通过 Jinja2 模板语法解析与 Node.js JS 语法检查（node --check）；
3. 通过 Jinja2 真实渲染 + Node.js VM 沙箱，验证各模板数据注入、XSS 特殊字符、
   关价隐藏金额、角色条件渲染和自动打印份数边界行为与重构前完全一致。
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
from jinja2 import Environment, FileSystemLoader

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES_DIR = ROOT / "app" / "templates"
BATCH1_TEMPLATES = (
    "print_template_editor.html",
    "mobile_app_qr_landing.html",
    "sales_reconciliation_report.html",
    "_autoprint_script.html",
    "report_dashboard.html",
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


@pytest.mark.parametrize("template_name", BATCH1_TEMPLATES)
def test_batch1_templates_have_zero_lint_no_raw_post_fetch_warnings(template_name: str):
    tpl_path = TEMPLATES_DIR / template_name
    violations = _SCAN_TEMPLATE_FILE(tpl_path, ROOT)
    assert violations == [], f"{template_name} 仍存在脚本解析告警或裸调非 GET fetch: {violations}"


@pytest.mark.parametrize("template_name", BATCH1_TEMPLATES)
def test_batch1_templates_jinja_and_inline_js_syntax_valid(template_name: str):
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


def test_print_template_editor_config_json_runtime():
    tpl_text = (TEMPLATES_DIR / "print_template_editor.html").read_text(encoding="utf-8")
    start = tpl_text.index('<script type="application/json" id="print-editor-config">')
    end = tpl_text.index("<script src=", start)
    fragment = tpl_text[start:end]

    env = Environment(autoescape=True)
    rendered = env.from_string(fragment).render(
        prefix="in_order",
        template_id=42,
        field_catalog=[{"value": "code", "label": '物料</script>"测试&标签'}],
    )
    json_match = re.search(
        r'<script type="application/json" id="print-editor-config">([\s\S]*?)</script>',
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
                getElementById: (id) => id === 'print-editor-config' ? { textContent: p.jsonText } : null
            }
        };
        ctx.window = ctx;
        vm.runInNewContext(p.script, ctx);
        process.stdout.write(JSON.stringify(ctx.__PRINT_EDITOR_CONFIG__));
        """,
        {"jsonText": json_match.group(1), "script": js_blocks[0]},
    )
    assert out == {
        "prefix": "in_order",
        "templateId": 42,
        "fields": [{"value": "code", "label": '物料</script>"测试&标签'}],
    }


def test_mobile_app_qr_landing_runtime_wechat_and_browser():
    env = Environment(loader=FileSystemLoader(TEMPLATES_DIR), autoescape=True)
    rendered = env.get_template("mobile_app_qr_landing.html").render(
        app_version_label="v2.1.0",
        apk_download_url='/mobile/download/wms.apk?tag="v2"&from=qr',
    )
    json_match = re.search(
        r'<script type="application/json" id="mobile-app-qr-landing-config">([\s\S]*?)</script>',
        rendered,
    )
    assert json_match is not None
    js_blocks = _extract_inline_js_blocks(rendered)
    assert len(js_blocks) == 1

    program = r"""
    const vm = require('node:vm');
    const p = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
    function run(ua) {
        const classes = new Set();
        let navigated = null;
        let copied = null;
        const copyStatus = { textContent: '' };
        const handlers = {};
        const ctx = {
            navigator: {
                userAgent: ua,
                clipboard: { writeText: (val) => { copied = val; return Promise.resolve(); } }
            },
            location: { origin: 'https://wms.example.local', href: '' },
            setTimeout: (fn) => fn(),
            document: {
                getElementById: (id) => {
                    if (id === 'mobile-app-qr-landing-config') return { textContent: p.jsonText };
                    if (id === 'wechatMask') return { classList: { add: (c) => classes.add(c), remove: (c) => classes.delete(c) } };
                    if (id === 'dismissWechatMask') return { addEventListener: (ev, fn) => { handlers.dismiss = fn; } };
                    if (id === 'copyApkLinkBtn') return { addEventListener: (ev, fn) => { handlers.copy = fn; } };
                    if (id === 'copyStatus') return copyStatus;
                    return null;
                }
            }
        };
        ctx.window = ctx;
        vm.runInNewContext(p.script, ctx);
        navigated = ctx.location.href;
        handlers.copy();
        return { wechatActive: classes.has('is-active'), navigated, copied };
    }
    process.stdout.write(JSON.stringify({
        wechat: run('Mozilla/5.0 MicroMessenger/8.0'),
        browser: run('Mozilla/5.0 Chrome/120.0')
    }));
    """
    out = _run_node(program, {"jsonText": json_match.group(1), "script": js_blocks[0]})
    expected_url = '/mobile/download/wms.apk?tag="v2"&from=qr'
    assert out["wechat"]["wechatActive"] is True
    assert out["wechat"]["navigated"] == ""
    assert out["wechat"]["copied"] == "https://wms.example.local" + expected_url
    assert out["browser"]["wechatActive"] is False
    assert out["browser"]["navigated"] == expected_url


def test_sales_reconciliation_chart_data_runtime():
    tpl_text = (TEMPLATES_DIR / "sales_reconciliation_report.html").read_text(encoding="utf-8")
    start = tpl_text.index('<script type="application/json" id="sales-reconciliation-chart-data">')
    end = tpl_text.index("{% endblock %}", start)
    fragment = tpl_text[start:end]

    env = Environment(autoescape=True)
    rendered = env.from_string(fragment).render(
        chart_data={
            "summary": {
                "passed": 8,
                "failed": 2,
                "total": 10,
                "total_shipped": 100.5,
                "total_completed": 98.5,
                "total_inventory": 98.5,
                "total_diff": None,
            }
        }
    )
    json_match = re.search(
        r'<script type="application/json" id="sales-reconciliation-chart-data">([\s\S]*?)</script>',
        rendered,
    )
    assert json_match is not None
    js_blocks = _extract_inline_js_blocks(rendered)
    assert len(js_blocks) == 1

    out = _run_node(
        r"""
        const vm = require('node:vm');
        const p = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
        const charts = [];
        let readyFn = null;
        function Chart(ctxNode, cfg) { charts.push({ id: ctxNode.id, type: cfg.type, data: cfg.data.datasets[0].data }); }
        const ctx = {
            Chart,
            document: {
                addEventListener: (ev, fn) => { if (ev === 'DOMContentLoaded') readyFn = fn; },
                getElementById: (id) => {
                    if (id === 'sales-reconciliation-chart-data') return { textContent: p.jsonText };
                    if (id === 'reconPieChart' || id === 'reconBarChart') return { id };
                    return null;
                }
            }
        };
        ctx.window = ctx;
        vm.runInNewContext(p.script, ctx);
        readyFn();
        process.stdout.write(JSON.stringify(charts));
        """,
        {"jsonText": json_match.group(1), "script": js_blocks[0]},
    )
    assert out == [
        {"id": "reconPieChart", "type": "doughnut", "data": [8, 2]},
        {"id": "reconBarChart", "type": "bar", "data": [100.5, 98.5, 98.5, None]},
    ]


@pytest.mark.parametrize(
    "query_args,expected_prints,expected_rendered",
    [
        ({"autoprint": "1", "copies": "3"}, 3, True),
        ({"autoprint": "1", "copies": "0"}, 1, True),
        ({"autoprint": "1", "copies": "999"}, 1, True),
        ({"autoprint": "1", "copies": "bad"}, 1, True),
        ({}, 0, False),
    ],
)
def test_autoprint_script_copies_parsing_and_bounds(query_args, expected_prints, expected_rendered):
    env = Environment(loader=FileSystemLoader(TEMPLATES_DIR), autoescape=True)
    rendered = env.get_template("_autoprint_script.html").render(
        request=SimpleNamespace(args=query_args)
    )
    if not expected_rendered:
        assert rendered.strip() == ""
        return

    copies_match = re.search(r'id="wmsAutoprintConfig"[^>]*data-copies="([^"]*)"', rendered)
    assert copies_match is not None
    js_blocks = _extract_inline_js_blocks(rendered)
    assert len(js_blocks) == 1

    out = _run_node(
        r"""
        const vm = require('node:vm');
        const p = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
        let prints = 0, closes = 0;
        const timers = [];
        const ctx = {
            document: {
                readyState: 'complete',
                getElementById: (id) => {
                    if (id === 'wmsAutoprintConfig') return { getAttribute: (k) => k === 'data-copies' ? p.copiesAttr : null };
                    return null;
                },
                body: { appendChild() {} },
                createElement: () => ({})
            },
            setTimeout: (fn) => timers.push(fn),
            print: () => { prints += 1; },
            close: () => { closes += 1; }
        };
        ctx.window = ctx;
        vm.runInNewContext(p.script, ctx);
        for (let i = 0; i < 30 && timers.length; i++) {
            timers.shift()();
        }
        process.stdout.write(JSON.stringify({ prints, closes }));
        """,
        {"copiesAttr": copies_match.group(1), "script": js_blocks[0]},
    )
    assert out == {"prints": expected_prints, "closes": 1}


@pytest.mark.parametrize(
    "role,price_enabled,expect_ai_fn,expect_amounts",
    [
        ("admin", True, True, [120.5]),
        ("warehouse", False, True, []),
        ("viewer", False, False, []),
        ("finance", True, False, [120.5]),
    ],
)
def test_report_dashboard_chart_data_and_role_gate(role, price_enabled, expect_ai_fn, expect_amounts):
    tpl_text = (TEMPLATES_DIR / "report_dashboard.html").read_text(encoding="utf-8")
    start = tpl_text.index('<script type="application/json" id="report-dashboard-chart-data">')
    end = tpl_text.index("<style>", start)
    # 片段位于 {% if stats %} 内，移除尾部对应的一个 {% endif %} 即可独立渲染
    fragment = tpl_text[start:end].rsplit("{% endif %}", 1)[0]

    env = Environment(autoescape=True)
    rendered = env.from_string(fragment).render(
        price_dimension_enabled=price_enabled,
        current_user=SimpleNamespace(role=role),
        chart_data={
            "trend": {"labels": ["2026-12"], "in_qty": [10], "out_qty": [4]},
            "category": {"labels": ["轴承"], "values": [6]},
            "top_stock": {"labels": ["6204"], "values": [6]},
            "monthly_amount": {"labels": ["2026-12"], "in_amount": [120.5], "out_amount": [48.2]},
        },
    )
    json_match = re.search(
        r'<script type="application/json" id="report-dashboard-chart-data">([\s\S]*?)</script>',
        rendered,
    )
    assert json_match is not None
    payload = json.loads(json_match.group(1))
    assert payload["monthly_amount"]["in_amount"] == expect_amounts
    if not price_enabled:
        assert "120.5" not in rendered and "48.2" not in rendered

    assert ("function requestAiInsights()" in rendered) is expect_ai_fn
    js_blocks = _extract_inline_js_blocks(rendered)
    assert len(js_blocks) == (2 if expect_ai_fn else 1)
