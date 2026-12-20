"""Document detail number labels may be inline, number cells must remain table cells."""
from pathlib import Path
import re
import unittest


CSS = Path(__file__).resolve().parents[1] / "app" / "static" / "css"


class DetailHeaderLayoutTests(unittest.TestCase):
    def check_number_style(self, name):
        source = (CSS / name).read_text(encoding="utf-8")
        for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", source):
            if ".order-table" not in selectors or ".row-num" not in selectors:
                continue
            if re.search(r"display\s*:\s*inline-block\b", body):
                self.assertIn("span.row-num", selectors, "inline-block on th.row-num breaks the table grid")
        self.assertRegex(source, r"\.order-table\s+span\.row-num\s*\{[^}]*display\s*:\s*inline-block\b")

    def test_order_detail_number_style(self):
        self.check_number_style("order-detail.css")

    def test_excel_table_number_style(self):
        self.check_number_style("excel-table.css")

    def test_mobile_detail_last_data_column_scrolls_but_actions_stay_pinned(self):
        from bs4 import BeautifulSoup

        source = (CSS / "custom.css").read_text(encoding="utf-8")
        mobile = source.split("@media (max-width: 768px) {", 1)[1].split("@media print", 1)[0]
        mobile = re.sub(r"/\*.*?\*/", "", mobile, flags=re.S)
        rules = []
        for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", mobile):
            if ".wms-mobile-table" in selector and "last-child" in selector and "position:" in body:
                rules.append((selector.strip(), dict(re.findall(r"([\w-]+):\s*([^;]+);", body))))

        def last_cells(key, detail, extra=""):
            attrs = 'class="wms-mobile-table wms-detail-column-table" data-sheet-lines' if detail else 'class="wms-mobile-table"'
            page = BeautifulSoup(
                f'<table {attrs}>'
                f'<thead><tr><th {extra} data-column-key="{key}"></th></tr></thead>'
                f'<tbody><tr><td {extra} data-column-key="{key}"></td></tr></tbody></table>',
                "html.parser",
            )
            return [next((styles for selector, styles in reversed(rules) if cell in page.select(selector)), {})
                    for cell in page.select("th, td")]

        for key in ("remark", "colSourceStatus", "colSourceSales", "spec"):
            for cell in last_cells(key, True):
                self.assertEqual(cell.get("position"), "relative", key)
                self.assertEqual(cell.get("right"), "auto", key)
                self.assertEqual(cell.get("box-shadow"), "none", key)
        pinned = last_cells("actions", True) + last_cells("actions", False) + last_cells("remark", False)
        pinned += last_cells("tools", True, 'class="action-col"')
        for cell in pinned:
            self.assertEqual(cell.get("position"), "sticky")
            self.assertEqual(cell.get("right"), "0")


if __name__ == "__main__":
    unittest.main()
