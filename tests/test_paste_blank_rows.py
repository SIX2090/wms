"""Exercise real inbound and outbound paste loops, including their row factories."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("page", ["in", "out"])
def test_paste_reuses_only_blank_rows_in_one_import(page):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required")
    result = subprocess.run(
        [node, "--max-old-space-size=96", str(ROOT / "tests/frontend_paste_rows_runtime.cjs"), str(ROOT), page],
        capture_output=True, text=True, encoding="utf-8", timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
