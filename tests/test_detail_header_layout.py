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


if __name__ == "__main__":
    unittest.main()
