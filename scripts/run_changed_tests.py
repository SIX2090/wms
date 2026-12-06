#!/usr/bin/env python3
"""快速预检本次提交改动到的 tests/test_*.py（不替代全量 8 分片回归）。"""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_WORKERS = 4


def parse_changed_test_files(raw: str, repo_root: Path = REPO_ROOT) -> list[str]:
    """仅保留真实存在且合法的 tests/test_*.py 相对路径，去重保序。"""
    selected: list[str] = []
    seen: set[str] = set()
    for token in (raw or '').replace(',', '\n').splitlines():
        item = token.strip().replace('\\', '/')
        if not item:
            continue
        path = PurePosixPath(item)
        if path.is_absolute() or '..' in path.parts:
            continue
        if len(path.parts) != 2 or path.parts[0] != 'tests':
            continue
        name = path.parts[1]
        if not (name.startswith('test_') and name.endswith('.py')):
            continue
        rel = f'tests/{name}'
        if rel in seen:
            continue
        if (repo_root / 'tests' / name).is_file():
            seen.add(rel)
            selected.append(rel)
    return selected


def main() -> int:
    files = parse_changed_test_files(os.environ.get('WMS_CHANGED_TEST_FILES', ''))
    if not files:
        print('本次未改动 tests/test_*.py，跳过快速预检（仍由全量 8 分片完整校验）。', flush=True)
        return 0

    try:
        sys.path.insert(0, str(REPO_ROOT))
        from scripts.linux_test_runtime import require_subprocess_boundary
        from scripts.run_tests_sharded import report_failures
        require_subprocess_boundary()
    except SystemExit as exc:
        print('[error] 数据库、备份与网络隔离尚未证明：' + str(exc), flush=True)
        return 1

    env = os.environ.copy()
    for key in ('DATABASE_URL', 'WMS_DATABASE_URI'):
        if env.get(key, '') not in ('', 'sqlite:///:memory:'):
            print(f'[error] 验证已阻止：{key} 不是已确认的内存数据库', flush=True)
            return 1
    for key in ('PYTEST_ADDOPTS', 'PYTEST_PLUGINS', 'PYTHONPATH', 'PYTHONHOME'):
        if env.get(key, ''):
            print(f'[error] 验证已阻止：请清除继承的 {key}', flush=True)
            return 1
    env['DATABASE_URL'] = 'sqlite:///:memory:'
    env['WMS_DATABASE_URI'] = 'sqlite:///:memory:'
    env['WMS_SKIP_AUTO_UPDATE'] = '1'
    env['PYTEST_DISABLE_PLUGIN_AUTOLOAD'] = '1'
    env['PYTHONNOUSERSITE'] = '1'

    workers = min(DEFAULT_WORKERS, max(1, len(files)))
    print(f'改动测试快速预检：{len(files)} 个文件（pytest-xdist -n {workers} --dist loadfile）', flush=True)
    cmd = [
        sys.executable, '-m', 'pytest', *files,
        '-q', '-p', 'no:pylama', '-p', 'xdist.plugin',
        '-n', str(workers), '--dist', 'loadfile',
    ]
    report = REPO_ROOT / 'output' / 'changed-tests.xml'
    report.parent.mkdir(parents=True, exist_ok=True)
    report.unlink(missing_ok=True)
    report.with_suffix('.md').unlink(missing_ok=True)
    result = subprocess.call([*cmd, '--junitxml', str(report)], cwd=str(REPO_ROOT), env=env)
    verified = report_failures(report)
    return result if result else (0 if verified else 1)


if __name__ == '__main__':
    sys.exit(main())
