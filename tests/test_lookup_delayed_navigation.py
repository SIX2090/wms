"""BUG-2026-12-27-001: list navigation must expire with its owning sheet."""
from pathlib import Path
import subprocess


def test_lookup_navigation_expires_after_sheet_turn_and_global_import_unlocks():
    subprocess.run(
        ['node', str(Path(__file__).with_name('lookup_delayed_navigation.cjs'))],
        check=True, timeout=30,
    )
