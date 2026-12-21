"""Non-document toolbar regressions, with no live WMS or database dependency."""
from pathlib import Path
import re
import subprocess
import unittest

from bs4 import BeautifulSoup


APP = Path(__file__).resolve().parents[1] / "app"


def source(name):
    return (APP / "templates" / (name + ".html")).read_text(encoding="utf-8")


def html(name):
    return BeautifulSoup(source(name), "html.parser")


class TestPageActions(unittest.TestCase):
    def test_empty_results_guide_without_duplicate_creation(self):
        for name, marker, selector in (
            ("material", "#materialEmptyState", '[data-bs-target="#addModal"]'),
            ("requisition", ".empty-orders", 'a[href="/requisition/add"]'),
            ("in_order", "tbody tr:last-child", 'a[href*="/add"]'),
        ):
            with self.subTest(name=name):
                page = html(name)
                empty = page.select_one(marker)
                assert empty and "暂无" in empty.get_text()
                assert page.select_one(selector)
                assert not empty.select("button, a.btn")
                assert "上方" in empty.get_text()

    def test_narrow_toast_keeps_close_button_within_visible_width(self):
        css = (APP / "static/css/custom.css").read_text(encoding="utf-8")
        assert re.search(r"\.cb-toast-stack\s*\{[^}]*width:\s*min\(420px, calc\(100% - 24px\)\)", css)
        assert re.search(r"\.cb-toast-body\s*\{[^}]*overflow-wrap:\s*anywhere", css)

    def test_header_and_actions_can_wrap_independently(self):
        for name in ("sales_report", "ai_replenishment", "print_alerts",
                     "ai_ops_dashboard", "ai_business_quality"):
            with self.subTest(name=name):
                row = html(name).select_one(".container-fluid > .justify-content-between")
                assert "flex-wrap" in row["class"]
                actions = row.select_one(".wms-responsive-actions.flex-wrap")
                assert actions and actions.select_one(".btn")

    def test_report_actions_name_their_target(self):
        page = html("report")
        actions = page.select(".btn.flex-fill")
        assert len(actions) >= 4
        for action in actions:
            assert "card.title" in action.get("aria-label", "")
            assert "card.title" in action.get_text(strip=True)

    def test_workbench_links_keep_distinct_sections(self):
        for name in ("ai_warehouse_workbench", "ai_purchase_workbench", "ai_sales_workbench"):
            with self.subTest(name=name):
                markup = source(name)
                link = re.search(r'<a [^>]*safeJumpUrl\(section\.jump_url\).*?</a>', markup, re.S)
                assert link and "查看全部" in link.group()
                assert "escapeHtml(section.title)" in link.group()
                assert "escapeHtml(section.title)" in BeautifulSoup(link.group(), "html.parser").get_text()

    def test_download_and_precheck_identify_each_object(self):
        markup = source("batch_import")
        page = html("batch_import")
        downloads = [a.get_text(strip=True) for a in page.select("a[href]") if "模板" in a.get_text()]
        assert len(downloads) == len(set(downloads)) == 13
        for prefix, target in (("materialLocation", "物料库位"), ("openingStock", "期初库存")):
            label = target + "预检（不导入）"
            assert page.select_one("#" + prefix + "PrecheckBtn").get_text(strip=True) == label
            # Both reset paths must retain the target after cancel or an error.
            assert markup.count(label) >= 3

    def test_print_header_wraps_and_each_apply_button_names_the_axis(self):
        page = html("print_template_editor")
        assert page.select_one("#btnColW").get_text(strip=True) == "应用列宽"
        assert page.select_one("#btnRowH").get_text(strip=True) == "应用行高"
        assert re.search(r"\.editor-header-actions\s*\{[^}]*flex-wrap:\s*wrap", page.style.string)

    def test_h5_batch_mode_labels_local_enqueue_without_claiming_stock_change(self):
        markup = source("mobile_scan")
        assert "加入清单" in markup
        # Execute the actual mode transition code, including restoring the original label.
        start = markup.index("    if (batchMode) {")
        end = markup.index("    function resetForNextScan(", start)
        logic = markup[start:end]
        for label in ("确认入库", "确认出库"):
            program = """
const assert = require('node:assert/strict');
let listener;
const batchMode = { checked: false, addEventListener(event, fn) {
    assert.equal(event, 'change'); listener = fn;
}};
const label = { textContent: process.argv[1] };
const submitBtn = { querySelector: () => label };
""" + logic + """
assert.equal(label.textContent, process.argv[1]);
batchMode.checked = true;
listener();
assert.equal(label.textContent, '加入清单');
batchMode.checked = false;
listener();
assert.equal(label.textContent, process.argv[1]);
"""
            result = subprocess.run(["node", "-e", program, label], capture_output=True,
                                    text=True, encoding="utf-8", timeout=10)
            assert result.returncode == 0, result.stderr

    def test_h5_uses_bottom_nav_once_and_preserves_embedded_paths(self):
        from jinja2 import DictLoader, Environment

        env = Environment(loader=DictLoader({
            "base.html": '{% block content %}{% endblock %}{% if h5_app %}{% include "_mobile_app_nav.html" %}{% endif %}',
            "home.html": source("mobile_home"),
            "_mobile_app_nav.html": source("_mobile_app_nav"),
        }))
        for mobile_shell in (True, False):
            body = env.get_template("home.html").render(
                h5_app=mobile_shell, current_user={"role": "warehouse"},
                request={"endpoint": "mobile_home", "args": {}},
                url_for=lambda name, **kw: "/" + name + "?mode=" + kw.get("mode", ""),
            )
            page = BeautifulSoup(body, "html.parser")
            cards = page.select(".h5-function-card")
            assert len(cards) == 10
            assert [c.strong.get_text(strip=True) for c in cards[:3]] == ["入库", "出库", "查库存"]
            for mode in ("in", "out", "query"):
                assert len(page.select(f'a[href="/mobile_scan?mode={mode}"]')) == 1

    def test_touch_scanner_controls_cover_wide_embedded_landscape(self):
        css = (APP / "static/css/custom.css").read_text(encoding="utf-8")
        landscape = re.search(r"@media \(min-width: 769px\) and \(pointer: coarse\)\s*\{(.*?)\n\}", css, re.S)
        assert landscape
        for part in (".mobile-scan-tab", ".mobile-scan-input-row", ".mobile-scan-submit",
                     "min-height: 44px", "min-width: 44px"):
            assert part in landscape.group(1)

    def test_readonly_h5_does_not_repeat_the_bottom_stock_link(self):
        from jinja2 import Template

        nav = source("mobile_scan").split('<nav class="mobile-scan-tabs"', 1)[1].split('</nav>', 1)[0]
        rendered = Template('<nav class="mobile-scan-tabs"' + nav + '</nav>').render(
            can_write=False, mode="query", url_for=lambda _, mode: "/" + mode,
        )
        tabs = BeautifulSoup(rendered, "html.parser")
        assert tabs.select_one('a[href="/query"].mobile-scan-tab-nav-dup')
        assert tabs.select_one('a[href="/confirm"]:not(.mobile-scan-tab-nav-dup)')
        assert not tabs.select('a[href="/in"], a[href="/out"]')

    def test_scan_candidates_yield_to_actions_and_busy_guard_for_new_lines(self):
        path = APP / "android-native-wms/app/src/main/java/com/factory/wms/ui/screens/ScanScreenBase.kt"
        src = path.read_text(encoding="utf-8")
        actions = src.split("// Bottom actions", 1)[1].split("// Action buttons", 1)
        assert ".weight(1f, fill = false)" in actions[0]
        assert "val canAddLine = !isLoading && scanState.pendingSubmissionId == null" in actions[0]
        assert actions[1].count("enabled = canAddLine") >= 3
        assert ".imePadding()" in src
