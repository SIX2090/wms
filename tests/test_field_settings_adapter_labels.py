"""Check the material and engineering BOM adapters through the common field dialog."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("page", ["material", "material-mobile", "bom"])
def test_column_adapter_labels(page):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required")
    result = subprocess.run(
        [node, "--max-old-space-size=96", str(ROOT / "tests/frontend_adapter_labels_runtime.cjs"), str(ROOT), page],
        capture_output=True, text=True, encoding="utf-8", timeout=25,
    )
    assert result.returncode == 0, result.stdout + result.stderr
