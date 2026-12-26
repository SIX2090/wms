"""BUG-2026-12-26-013: navigation in a multiline timer belongs to the originating sheet."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from scripts import lint_architecture as gate


class SheetTimers(TestCase):
    def test_sheet_navigation_scope(self):
        for source, count in [
            ("setTimeout(() => {\n location.reload();\n}, 500);", 1),
            ("setTimeout(function() {\n if (ok) { window.location.href = path(a); }\n}, ms);", 1),
            ("window.setTimeout(() => {\nlocation.assign('/list');\n}, 2);", 1),
            ("setTimeout(() => show(')'), 5);\nlocation.reload();", 0),
            ("setTimeout(function(){ search(); }, 50);\nWmsSheet.timeout(() => location.reload(), 4);", 0),
            ("setTimeout(search, 5);\nsetTimeout(() => {\nlocation.reload();\n}, 3);", 1),
        ]:
            with self.subTest(source=source), TemporaryDirectory() as directory:
                root = Path(directory)
                template = root / 'sheet.html'
                template.write_text(source, encoding='utf-8')
                with mock.patch.multiple(gate, ROOT=root, SHEET_MANAGED_FILES=[template]):
                    self.assertEqual(len(gate._check_sheet_bare_nav_timeouts()), count)

    def test_purchase_request_and_subcontract_included(self):
        names = {p.name for p in gate.SHEET_MANAGED_FILES}
        self.assertTrue({'purchase_request_add.html', 'subcontract.html'} <= names)
