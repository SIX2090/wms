"""Regression for master data that changes after a document has already loaded."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("page", ["sales_order_add", "sales_order_edit", "in_order_add", "purchase_order_add", "purchase_request_add"])
def test_open_document_refreshes_master_choices(page):
    node = shutil.which("node")
    assert node, "Node.js is required for the master choice regression"
    result = subprocess.run(
        [node, str(ROOT / "tests/frontend_open_document_master.cjs"), page],
        capture_output=True, text=True, encoding="utf-8", timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "ok"
