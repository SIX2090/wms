"""The ledger CLI must identify the implementation, including split historical IDs."""
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def _lookup(task):
    result = subprocess.run(
        [sys.executable, '-I', '-B', '-X', 'utf8', 'scripts/query_ledger.py', '--task', task],
        cwd=ROOT, text=True, encoding='utf-8', capture_output=True, timeout=20,
    )
    assert result.returncode == 0, (task, result.stdout, result.stderr)
    lines = [s for s in result.stdout.splitlines() if s.startswith('| ' + task + ' |')]
    assert len(lines) == 1, result.stdout
    return [v.strip() for v in re.split(r'(?<!\\)\|', lines[0].strip('|'))]


def test_two_historical_security_entries_are_individually_queryable():
    first = _lookup('AI-SEC-F01')
    assert first[1] == '2026-07-16' and '2fc51dc' in first[2]
    assert 'ensure_bootstrap_admin_user' in first[3] and 'install.bat' not in first[3]
    deploy = _lookup('AI-SEC-F01-DEPLOY-20260723-001')
    assert deploy[1] == '2026-07-23'
    assert deploy[2] == 'c1d41ebb2a466382073c2c7f83c7ff25d39940eb'
    assert all(p in deploy[3] for p in ('app/config.py', 'install.bat', 'scripts/health_check.ps1'))
    assert 'ensure_bootstrap_admin_user' not in deploy[3]


def test_offline_queue_proof_does_not_treat_missing_script_as_reproducible():
    record = _lookup('AI-MOB-OFFLINE-01')
    assert all(rev in record[2] for rev in ('3202abb', '76c4c5c', 'f85288d', '4f2db59', 'ec1437f'))
    assert 'scripts/verify_ai_mob_offline_01.py' in record[4]
    assert '9 场景' in record[4] and '原始脚本未找到' in record[4]
    assert '未复验' in record[5] and '真机' in record[6]


def test_completed_entries_have_real_commit_references():
    for task, rev in (('AI-SALES-F01', 'bee4041e42411a020b540615f66280c874af8893'),
                      ('AI-DEPLOY-F01', '9741f72b4018bdbfded2cef798ed0a77e8347645')):
        assert rev in _lookup(task)[2]


def test_delivery_unit_fix_has_its_own_record():
    record = _lookup('AI-R07-F01-FIX-DELIVERY-UNIT-20261227-001')
    assert 'da0e5775f8fdb474ecfbb23044ffa4be10b9151e' in record[2]
    assert 'app/ai/documents/matching.py' in record[3]
    assert 'BUG-2026-12-27-065' in record[3]


def test_monthly_completion_tables_keep_seven_columns():
    files = sorted((ROOT / 'docs/ledger/ai').glob('completions-*.md'))
    assert files
    mismatch = []
    seen = {}
    for path in files:
        for line_number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
            if not line.startswith('|') or not re.match(r'\|\s*[A-Z0-9-]+\s*\|\s*\d{4}-\d\d-\d\d\s*\|', line):
                continue
            cells = re.split(r'(?<!\\)\|', line.strip('|'))
            task = cells[0].strip()
            assert task not in seen, (task, path.name, line_number, seen.get(task))
            seen[task] = (path.name, line_number)
            if len(cells) != 7 or any(not c.strip() for c in cells):
                mismatch.append((path.name, line_number, task, len(cells)))
    assert {'AI-SEC-F01', 'AI-MOB-OFFLINE-01', 'AI-C13-LOCATION-FIX-20261129-001'} <= set(seen)
    assert not mismatch, mismatch
