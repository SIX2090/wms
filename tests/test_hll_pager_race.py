"""Read-only audit of the actual export script using the existing isolated two-page DOM."""
import ast
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _pager_fixture():
    src = (ROOT / 'tests/test_hll_audit_fixes.py').read_text(encoding='utf-8')
    fn = next(f for f in ast.parse(src).body if isinstance(f, ast.FunctionDef)
              and f.name == 'test_hll12_export_history_pagination_integrity')
    body = next(stmt for stmt in fn.body if isinstance(stmt, ast.Assign)
                and stmt.targets[0].id == 'js')
    return ast.literal_eval(body.value)


@pytest.mark.parametrize('race', ['late_rows', 'changed_first'])
def test_hll12_history_must_not_accept_stale_pages(race):
    js = _pager_fixture()
    # Preserve the shared query, filter, modal, timer and order mocks.
    changes = [
        ("['paginated_incomplete', 'paginated_complete']", "['paginated_complete']"),
        ('let fresh = [];', "let fresh = [], readyAt = 0, flipped = false, returned = false;"),
        ('if (hPage === 1) hPage = 2;', 'if (hPage === 1) { hPage = 2; flipped = true; readyAt = now + 360; }'),
        ('if (hPage === 2) hPage = 1;', 'if (hPage === 2) { hPage = 1; returned = true; }'),
        ('return hPage === 1 ? [...fresh, oldP1] : [oldP2];', """
            return hPage === 1
                ? (returned && race === 'changed_first' ? [row('2026-12-14 07:00:00', '导出中')] : [oldP1])
                : (race === 'late_rows' ? [now < readyAt ? oldP1 : oldP2] : [row('2026-12-14 06:00:00', '已完成')]);
        """),
    ]
    for original, replacement in changes:
        assert js.count(original) == 1, original
        js = js.replace(original, replacement)
    prefix, marker, _ = js.partition("if (mode === 'paginated_incomplete') {")
    assert marker
    js = "const race = '" + race + "';\n" + prefix + r"""
        assert.ok(flipped, 'must actually try the second page');
        if (race === 'changed_first') assert.ok(returned, 'must reach changed first page');
        assert.equal(exports, 0);
        if (task.error) {
            assert.ok(!task.canCreate && !task.readyCount && task.prior === undefined,
                      'an ambiguous page must stop before proposing export');
        } else {
            assert.equal(task.prior, 1, race + ': one pending task exists, unsafe to authorize another export');
            assert.equal(hPage, 1);
        }
    });
}
"""
    subprocess.run(['node', '--unhandled-rejections=strict', '-e', js], cwd=ROOT, check=True, timeout=20)
