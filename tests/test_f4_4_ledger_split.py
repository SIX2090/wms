# -*- coding: utf-8 -*-
"""F4.4 台账拆分契约测试：巨型台账 → 「主文件（活头部）+ docs/ledger/ 按月分片 + INDEX」。

验收（修复计划 §5）：
1. 任一任务详情 ≤2 次文件读取可得 → query_ledger.py 走「INDEX 定位 + 分片提取」；
2. git diff 噪声下降 → 主文件不再承载历史记录（体积上限回归锁）；
3. 拆分零丢失 → 条目 ID 集合与拆分前（git HEAD 基线硬编码于本测试）守恒；
4. monthly_bug_review 的状态分布与拆分前逐项一致（315/141/19/1 回归锁）；
5. A13 门禁覆盖分片路径（详见 test_lint_wms_rules_a13_golden.py 的两个分片用例）。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts' / 'query_ledger.py'
LEDGER = ROOT / 'docs' / 'ledger'
BUG_SHARDS = LEDGER / 'bugs'
AI_SHARDS = LEDGER / 'ai'

# 拆分时（2026-10-13，HEAD=dbe79410）的守恒基线
AI_TASK_IDS_BASELINE = 83
BUG_IDS_BASELINE = 490
STATUS_DIST_BASELINE = {'fixed': 315, 'unknown': 141, 'deferred': 19, 'false_positive': 1}
# Explicitly verify new registrations while preserving the exact pre-split snapshot.
POST_SPLIT_BUGS = {'BUG-2026-10-14-001': 'fixed', 'BUG-2026-10-15-001': 'fixed',
                   'BUG-2026-10-16-001': 'fixed', 'BUG-2026-10-16-002': 'fixed', 'BUG-2026-10-16-003': 'fixed', 'BUG-2026-10-17-001': 'fixed', 'BUG-2026-10-17-002': 'fixed', 'BUG-2026-10-17-003': 'fixed', 'BUG-2026-10-17-004': 'fixed', 'BUG-2026-10-17-005': 'fixed', 'BUG-2026-10-17-006': 'fixed', 'BUG-2026-10-17-007': 'fixed', 'BUG-2026-10-17-008': 'fixed', 'BUG-2026-10-17-009': 'fixed', 'BUG-2026-10-17-010': 'fixed', 'BUG-2026-10-17-011': 'fixed', 'BUG-2026-10-17-012': 'fixed', 'BUG-2026-10-17-013': 'fixed', 'BUG-2026-10-17-014': 'fixed', 'BUG-2026-10-17-015': 'fixed',
                   'BUG-2026-10-20-001': 'fixed',
                   'BUG-2026-10-20-002': 'fixed',
                   'BUG-2026-10-20-003': 'fixed',
                   'BUG-2026-10-20-004': 'fixed',
                   'BUG-2026-10-20-005': 'fixed',
                   'BUG-2026-10-20-006': 'fixed',
                   'BUG-2026-10-20-007': 'fixed',
                   'BUG-2026-10-20-008': 'fixed',
                   'BUG-2026-10-20-009': 'fixed',
                   'BUG-2026-10-20-010': 'fixed',
                   'BUG-2026-10-21-001': 'open',
                   'BUG-2026-10-21-002': 'fixed',
                   'BUG-2026-10-21-003': 'fixed',
                   'BUG-2026-10-21-004': 'fixed',
                   'BUG-2026-10-21-005': 'fixed',
                   'BUG-2026-10-21-006': 'fixed',
                   'BUG-2026-10-21-007': 'fixed',
                   'BUG-2026-10-21-008': 'fixed',
                   'BUG-2026-10-21-009': 'fixed',
                   'BUG-2026-10-21-010': 'fixed',
                   'BUG-2026-10-21-011': 'fixed',
                   'BUG-2026-10-21-012': 'fixed',
                   'BUG-2026-10-21-013': 'fixed',
                   'BUG-2026-10-21-014': 'fixed',
                   'BUG-2026-10-21-015': 'fixed',
                   'BUG-2026-10-21-016': 'fixed',
                   'BUG-2026-10-21-017': 'fixed',
                   'BUG-2026-10-21-018': 'fixed',
                   'BUG-2026-10-22-001': 'fixed',
                   'BUG-2026-10-22-002': 'fixed',
                   'BUG-2026-10-22-003': 'fixed', 'BUG-2026-10-22-004': 'fixed', 'BUG-2026-10-22-005': 'fixed', 'BUG-2026-10-22-006': 'fixed', 'BUG-2026-10-22-007': 'fixed', 'BUG-2026-10-22-008': 'fixed', 'BUG-2026-10-22-010': 'fixed', 'BUG-2026-10-22-009': 'fixed', 'BUG-2026-10-22-011': 'fixed', 'BUG-2026-10-22-012': 'fixed'}
POST_SPLIT_BUGS['BUG-2026-10-22-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-22-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-22-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-22-016'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-22-017'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-22-018'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-22-019'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-22-020'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-23-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-23-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-23-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-23-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-23-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-23-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-23-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-23-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-23-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-23-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-23-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-23-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-23-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-23-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-23-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-24-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-24-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-24-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-24-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-24-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-24-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-24-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-24-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-24-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-24-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-24-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-24-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-24-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-24-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-24-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-24-016'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-24-017'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-24-018'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-24-019'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-24-020'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-24-021'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-08-014'] = 'fixed'  # monthly parser normalizes repair suffixes
POST_SPLIT_BUGS['BUG-2026-10-25-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-016'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-017'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-018'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-019'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-020'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-021'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-022'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-023'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-024'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-025'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-25-026'] = 'open'
POST_SPLIT_BUGS['BUG-2026-10-25-027'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-26-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-26-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-26-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-26-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-26-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-26-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-26-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-26-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-26-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-27-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-27-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-27-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-27-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-27-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-27-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-27-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-28-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-28-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-28-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-28-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-28-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-28-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-28-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-28-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-28-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-28-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-28-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-28-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-28-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-28-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-28-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-28-016'] = 'fixed'
# 2026-10-29: register this batch after the split; preserve the original status-distribution assertion.
POST_SPLIT_BUGS['BUG-2026-10-29-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-016'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-017'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-018'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-019'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-020'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-021'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-022'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-29-023'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-30-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-30-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-30-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-30-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-30-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-30-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-30-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-30-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-30-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-30-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-016'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-017'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-018'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-019'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-020'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-021'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-022'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-023'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-024'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-025'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-026'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-10-31-027'] = 'fixed'
MAIN_FILE_SIZE_LIMIT_KB = 400  # 两份主文件体积上限（拆分后约 232/263KB）


def _run(args, cwd=ROOT):
    env = os.environ.copy()
    env['PYTHONIOENCODING'] = 'utf-8'
    return subprocess.run(
        [sys.executable, str(SCRIPT)] + args,
        cwd=str(cwd), capture_output=True, text=True,
        encoding='utf-8', errors='replace', env=env, timeout=120,
    )


class TestQueryLedgerCli:
    def test_exact_table_row(self):
        """表格行条目：BUG-ID 精确命中，输出分片路径与行内容。"""
        r = _run(['--task', 'BUG-2026-10-05-001'])
        assert r.returncode == 0, r.stdout + r.stderr
        assert 'entries-2026-10.md' in r.stdout
        assert '出库单' in r.stdout  # 标题语义命中

    def test_exact_completion_row(self):
        """完成记录行：F 系任务编号精确命中。"""
        r = _run(['--task', 'F3.14'])
        assert r.returncode == 0, r.stdout + r.stderr
        assert 'completions-2026-10.md' in r.stdout
        assert 'vision' in r.stdout

    def test_section_entry(self):
        """小节条目：无日期历史小节也能命中（records-unknown）。"""
        r = _run(['--task', 'SM-P6-FIX-01'])
        assert r.returncode == 0, r.stdout + r.stderr
        assert 'records-unknown.md' in r.stdout

    def test_ambiguous_prefix_lists_candidates(self):
        """非唯一前缀 → 列候选、退出码 2（不猜）。"""
        r = _run(['--task', 'AI-R0'])
        assert r.returncode == 2, r.returncode
        assert 'AI-R0' in r.stdout  # 候选清单

    def test_unknown_task_fails_loud(self):
        r = _run(['--task', 'NO-SUCH-ID-XYZ'])
        assert r.returncode == 1
        assert '未找到' in r.stdout

    def test_list_shards(self):
        r = _run(['--list'])
        assert r.returncode == 0
        assert 'completions-2026-10.md' in r.stdout
        assert 'entries-2026-09.md' in r.stdout


class TestShardIntegrity:
    def test_unified_index_targets_exist(self):
        """统一索引的每一行都指向真实存在的分片（≤2 次读取的前提）。"""
        import re
        index = (LEDGER / 'INDEX.md').read_text(encoding='utf-8')
        rows = [l for l in index.splitlines() if l.startswith('| ') and not l.startswith('| 条目')]
        assert len(rows) > 600
        indexed_ids = set()
        for line in rows:
            cols = [c.strip() for c in line.split('|')]
            tid, cat, shard = cols[1], cols[2], cols[3]
            indexed_ids.add(tid)
            assert (LEDGER / cat / shard).exists(), f'索引悬空: {tid} -> {cat}/{shard}'
        heading_ids = set()
        for shard in BUG_SHARDS.glob('*.md'):
            heading_ids.update(re.findall(
                r'^#{2,4}\s+(BUG-\d{4}-\d{2}-\d{2}-\d{3})(?=[:：\s])',
                shard.read_text(encoding='utf-8'), re.M))
        assert heading_ids <= indexed_ids, f'新增BUG缺少查询索引: {sorted(heading_ids - indexed_ids)}'

    def test_main_files_no_longer_carry_history(self):
        """git diff 噪声目标：主文件体积低于上限。"""
        for name in ('WMS_BUG_BASELINE.md', 'WMS_AI_FUNCTION_DEVELOPMENT_PLAN.md'):
            size = (ROOT / name).stat().st_size
            assert size < MAIN_FILE_SIZE_LIMIT_KB * 1024, f'{name} {size // 1024}KB 超限'

    def test_id_conservation(self):
        """拆分零丢失（棘轮）：当前全量 ID 数不低于拆分时基线。

        拆分时（2026-10-13）验证过与拆分前 git HEAD 逐 ID 守恒（83 任务 /
        490 BUG-ID）；此后 HEAD 随新提交推进，本断言固化为「只增不减」棘轮，
        新登记必然增加 ID，丢失会被基线拦下。
        """
        import re
        task_re = re.compile(r'\|\s*([A-Z]+(?:-[A-Z0-9]+)+)\s*\|\s*\d{4}-\d{2}-\d{2}\s*\|')
        bug_re = re.compile(r'(?:BUG|LABEL-FIX)-\d{4}-\d{2}-\d{2}-\d{3}')

        texts = [(ROOT / n).read_text(encoding='utf-8')
                 for n in ('WMS_BUG_BASELINE.md', 'WMS_AI_FUNCTION_DEVELOPMENT_PLAN.md')]
        texts += [p.read_text(encoding='utf-8') for p in LEDGER.rglob('*.md')]
        t, b = set(), set()
        for text in texts:
            t |= set(task_re.findall(text))
            b |= set(bug_re.findall(text))
        assert len(b) >= BUG_IDS_BASELINE, f'BUG-ID 低于基线 {BUG_IDS_BASELINE}: {len(b)}'
        assert len(t) >= AI_TASK_IDS_BASELINE, f'任务 ID 低于基线 {AI_TASK_IDS_BASELINE}: {len(t)}'


class TestMonthlyReviewEquivalence:
    def test_status_distribution_matches_pre_split(self):
        """monthly_bug_review 状态判定与拆分前逐项一致（拼接顺序回归锁）。"""
        sys.path.insert(0, str(ROOT / 'scripts'))
        from monthly_bug_review import _load_baseline_text, build_status_index
        from collections import Counter
        statuses = build_status_index(_load_baseline_text())
        for bug_id, expected_status in POST_SPLIT_BUGS.items():
            assert statuses.pop(bug_id) == expected_status
        dist = Counter(statuses.values())
        assert dict(dist) == STATUS_DIST_BASELINE, dict(dist)

# Reimplemented registrations are verified individually; historical snapshot unchanged.
POST_SPLIT_BUGS['BUG-2026-11-01-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-016'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-017'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-018'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-019'] = 'fixed'  # software fix; exact release CI is recorded separately
POST_SPLIT_BUGS['BUG-2026-11-01-020'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-021'] = 'fixed'  # history cleanup; deployment acceptance tracked separately
POST_SPLIT_BUGS['BUG-2026-11-01-022'] = 'fixed'  # merge consent; local candidate, not deployed
POST_SPLIT_BUGS['BUG-2026-11-01-023'] = 'fixed'  # failed print stale callback; local only
POST_SPLIT_BUGS['BUG-2026-11-01-024'] = 'fixed'  # browser report; deployment tracked separately
POST_SPLIT_BUGS['BUG-2026-11-01-025'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-026'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-027'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-028'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-01-029'] = 'fixed'  # sales duplicate-number feedback; release tracked separately
POST_SPLIT_BUGS['BUG-2026-11-01-030'] = 'fixed'  # download guide wrapping; real browser evidence in audit
POST_SPLIT_BUGS['BUG-2026-11-01-031'] = 'fixed'  # decimal entry rounding; exact release evidence in audit
POST_SPLIT_BUGS['BUG-2026-11-02-001'] = 'fixed'  # software fix; exact release CI tracked separately
POST_SPLIT_BUGS['BUG-2026-11-02-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-02-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-02-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-02-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-02-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-02-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-02-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-02-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-02-010'] = 'fixed'

POST_SPLIT_BUGS['BUG-2026-11-02-011'] = 'fixed'  # exact duplicate comparison; delivery tracked separately
POST_SPLIT_BUGS['BUG-2026-11-02-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-02-013'] = 'fixed'  # local software fix; exact release CI tracked separately
POST_SPLIT_BUGS['BUG-2026-11-02-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-02-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-02-016'] = 'fixed'  # startup dispatch software fix; real startup/release acceptance pending
POST_SPLIT_BUGS['BUG-2026-11-03-001'] = 'fixed'  # isolated browser report batch; release evidence tracked separately
POST_SPLIT_BUGS['BUG-2026-11-03-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-011'] = 'fixed'  # software fix; target CI/deployment tracked separately
POST_SPLIT_BUGS['BUG-2026-11-03-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-016'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-017'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-018'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-019'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-020'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-021'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-022'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-023'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-024'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-025'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-026'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-03-027'] = 'fixed'

POST_SPLIT_BUGS['BUG-2026-11-03-101'] = 'fixed'  # local software fix; CI/deployment tracked separately

POST_SPLIT_BUGS['BUG-2026-11-04-101'] = 'fixed'  # software fix; delivery separately tracked
POST_SPLIT_BUGS['BUG-2026-11-04-102'] = 'fixed'  # software fix; delivery separately tracked
POST_SPLIT_BUGS['BUG-2026-11-04-103'] = 'fixed'  # software fix; delivery separately tracked
POST_SPLIT_BUGS['BUG-2026-11-04-104'] = 'fixed'  # software fix; delivery separately tracked
POST_SPLIT_BUGS['BUG-2026-11-04-105'] = 'fixed'  # software fix; delivery separately tracked
POST_SPLIT_BUGS['BUG-2026-11-04-106'] = 'fixed'  # fail-closed secret storage; CI/deployment tracked separately
POST_SPLIT_BUGS['BUG-2026-11-04-201'] = 'fixed'  # category navigation; CI/deployment tracked separately

POST_SPLIT_BUGS['BUG-2026-11-04-107'] = 'fixed'  # index repair; delivery separately tracked
POST_SPLIT_BUGS['BUG-2026-11-04-108'] = 'fixed'  # startup Git timeout; delivery separately tracked

POST_SPLIT_BUGS['BUG-2026-11-04-202'] = 'fixed'  # selected unused archive cleanup; CI/deployment tracked separately

POST_SPLIT_BUGS['BUG-2026-11-04-109'] = 'fixed'  # stale web edits; delivery separately tracked

POST_SPLIT_BUGS['BUG-2026-11-04-110'] = 'fixed'  # software fix; exact delivery separately tracked
POST_SPLIT_BUGS['BUG-2026-11-04-111'] = 'fixed'  # source URI; exact delivery separately tracked

POST_SPLIT_BUGS['BUG-2026-11-04-112'] = 'fixed'  # entry lifecycle;exact delivery separately tracked

POST_SPLIT_BUGS['BUG-2026-11-04-113'] = 'fixed'  # unused dependency; release acceptance tracked separately
POST_SPLIT_BUGS['BUG-2026-11-04-114'] = 'fixed'  # explicit first install; release acceptance tracked separately
POST_SPLIT_BUGS['BUG-2026-11-04-115'] = 'fixed'  # package UTF8 preservation; release acceptance tracked separately
POST_SPLIT_BUGS['BUG-2026-11-04-116'] = 'fixed'  # print navigation permissions; production activation tracked separately
POST_SPLIT_BUGS['BUG-2026-11-04-117'] = 'fixed'  # warehouse-scoped paste; delivery and activation tracked separately
POST_SPLIT_BUGS['BUG-2026-11-04-118'] = 'fixed'  # zero-stock filter residue; delivery and activation tracked separately
POST_SPLIT_BUGS['BUG-2026-11-04-119'] = 'fixed'  # runtime dependency gate; delivery and activation tracked separately
POST_SPLIT_BUGS['BUG-2026-11-04-120'] = 'fixed'  # remember-cookie security; delivery and activation tracked separately
POST_SPLIT_BUGS['BUG-2026-11-05-101'] = 'fixed'  # column settings naming; exact delivery and activation tracked separately
POST_SPLIT_BUGS['BUG-2026-11-05-102'] = 'fixed'  # blank unknown stock; exact delivery and activation tracked separately
POST_SPLIT_BUGS['BUG-2026-11-05-001'] = 'fixed'  # independent daily backup; production activation tracked separately
POST_SPLIT_BUGS['BUG-2026-11-05-002'] = 'fixed'  # finite process recovery; production activation tracked separately

POST_SPLIT_BUGS['BUG-2026-11-05-003'] = 'fixed'  # signed edits; production separately tracked
POST_SPLIT_BUGS['BUG-2026-11-05-004'] = 'fixed'  # typed document JSON boundaries

POST_SPLIT_BUGS['BUG-2026-11-05-005'] = 'fixed'  # fresh transaction rows for derived totals
POST_SPLIT_BUGS['BUG-2026-11-05-006'] = 'fixed'  # product receipts omit the supplier source picker
POST_SPLIT_BUGS['BUG-2026-11-05-007'] = 'fixed'  # product header resolves the contract master project
POST_SPLIT_BUGS['BUG-2026-11-06-001'] = 'fixed'  # smoke isolation guard; exact CI acceptance tracked separately
POST_SPLIT_BUGS['BUG-2026-11-06-002'] = 'fixed'  # product detail fields and sorting; production acceptance tracked separately
POST_SPLIT_BUGS['BUG-2026-11-06-003'] = 'fixed'  # finished goods to sales draft; production acceptance tracked separately
POST_SPLIT_BUGS['BUG-2026-11-06-004'] = 'fixed'  # declared external material-script overlay is served by the production package
POST_SPLIT_BUGS['BUG-2026-11-06-005'] = 'fixed'  # document detail follow-up; production activation tracked separately
POST_SPLIT_BUGS['BUG-2026-11-06-006'] = 'fixed'  # document detail follow-up; production activation tracked separately
POST_SPLIT_BUGS['BUG-2026-11-06-007'] = 'fixed'  # document detail follow-up; production activation tracked separately
POST_SPLIT_BUGS['BUG-2026-11-06-008'] = 'fixed'  # document detail follow-up; production activation tracked separately

POST_SPLIT_BUGS['BUG-2026-11-06-009'] = 'fixed'  # menu/document correction; exact CI and production tracked separately

POST_SPLIT_BUGS['BUG-2026-11-06-010'] = 'fixed'  # menu/document correction; exact CI and production tracked separately

POST_SPLIT_BUGS['BUG-2026-11-06-011'] = 'fixed'  # menu/document correction; exact CI and production tracked separately

POST_SPLIT_BUGS['BUG-2026-11-06-012'] = 'fixed'  # menu/document correction; exact CI and production tracked separately

POST_SPLIT_BUGS['BUG-2026-11-06-013'] = 'fixed'  # menu/document correction; exact CI and production tracked separately

POST_SPLIT_BUGS['BUG-2026-11-06-014'] = 'fixed'  # menu/document correction; exact CI and production tracked separately

POST_SPLIT_BUGS['BUG-2026-11-06-015'] = 'fixed'  # menu/document correction; exact CI and production tracked separately

POST_SPLIT_BUGS['BUG-2026-11-06-016'] = 'fixed'  # menu/document correction; exact CI and production tracked separately

POST_SPLIT_BUGS['BUG-2026-11-06-017'] = 'fixed'  # menu/document correction; exact CI and production tracked separately

POST_SPLIT_BUGS['BUG-2026-11-07-001'] = 'fixed'  # product master category; CI and production tracked separately

POST_SPLIT_BUGS['BUG-2026-11-07-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-07-003'] = 'fixed'  # empty entry cell hints; delivery and activation tracked separately

POST_SPLIT_BUGS['BUG-2026-11-07-004'] = 'fixed'  # local acceptance complete; delivery still requires exact-target CI
POST_SPLIT_BUGS['BUG-2026-11-07-005'] = 'fixed'  # print layout acceptance; CI and activation tracked separately
POST_SPLIT_BUGS['BUG-2026-11-07-006'] = 'fixed'  # namespace candidate verified locally; exact CI and deployment tracked separately

POST_SPLIT_BUGS['BUG-2026-11-07-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-07-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-07-009'] = 'fixed'  # local candidate verified; exact CI and production tracked separately
POST_SPLIT_BUGS['BUG-2026-11-08-001'] = 'fixed'  # B6 candidate; exact CI and production recorded separately
POST_SPLIT_BUGS['BUG-2026-11-08-002'] = 'fixed'  # B7 exact code CI accepted; production tracked separately

POST_SPLIT_BUGS['BUG-2026-11-08-003'] = 'fixed'  # B8 candidate; exact delivery and production tracked separately

POST_SPLIT_BUGS['BUG-2026-11-08-004'] = 'fixed'  # B9 local acceptance; exact CI and production tracked separately

POST_SPLIT_BUGS['BUG-2026-11-08-005'] = 'fixed'  # B10 local evidence; exact CI and production tracked separately

POST_SPLIT_BUGS['BUG-2026-11-08-006'] = 'fixed'  # N2 local candidate; exact CI/runtime release acceptance separate

POST_SPLIT_BUGS['BUG-2026-11-08-007'] = 'fixed'  # N3 candidate; exact CI tracked separately
POST_SPLIT_BUGS['BUG-2026-11-08-008'] = 'fixed'  # N3 same-batch receipt semantics
POST_SPLIT_BUGS['BUG-2026-11-08-009'] = 'fixed'  # N7 local list return regression; exact CI tracked separately
POST_SPLIT_BUGS['BUG-2026-11-09-002'] = 'fixed'  # Windows version conflict; exact release acceptance tracked separately

# 2026-11-10 补齐：拆分后新增（或由 unknown 判定为 fixed）但未登记的 30 条。
# 依据：以拆分时点 dbe79410 的文档状态为基准做差集，30 条全部为新增、丢失 0 条，
# 因此 STATUS_DIST_BASELINE 保持不变（不靠调基线数值来「变绿」）。
for _bug in (
    'BUG-2026-08-30-007', 'BUG-2026-10-26-005',
    'BUG-2026-11-08-010', 'BUG-2026-11-08-011', 'BUG-2026-11-08-012', 'BUG-2026-11-08-013',
    'BUG-2026-11-08-014', 'BUG-2026-11-08-015', 'BUG-2026-11-08-016', 'BUG-2026-11-08-017',
    'BUG-2026-11-08-018', 'BUG-2026-11-08-019', 'BUG-2026-11-08-020', 'BUG-2026-11-08-021',
    'BUG-2026-11-08-022', 'BUG-2026-11-08-023', 'BUG-2026-11-08-024', 'BUG-2026-11-08-025',
    'BUG-2026-11-08-026', 'BUG-2026-11-08-027',
    'BUG-2026-11-09-001', 'BUG-2026-11-09-003', 'BUG-2026-11-09-004', 'BUG-2026-11-09-005',
    'BUG-2026-11-09-006', 'BUG-2026-11-09-007',
    'BUG-2026-11-10-001', 'BUG-2026-11-10-002', 'BUG-2026-11-10-003', 'BUG-2026-11-10-004',
):
    POST_SPLIT_BUGS[_bug] = 'fixed'
del _bug

# 2026-11-10 微信修复批次：新增两条「已修复」登记，逐个核对后从分布中排除，
# STATUS_DIST_BASELINE 仍保持拆分前的 315/141/19/1（不靠调基线数值变绿）。
POST_SPLIT_BUGS['BUG-2026-11-10-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-10-006'] = 'fixed'
# 2026-11-11 企微明确拒绝归一化批次：新增 1 条「已修复」登记，逐个核对后从分布中排除。
POST_SPLIT_BUGS['BUG-2026-11-10-012'] = 'fixed'
# 2026-11-11 批量分享逐单异常隔离批次：新增 1 条「已修复」登记，历史分布基线不变。
POST_SPLIT_BUGS['BUG-2026-11-11-001'] = 'fixed'
# 2026-11-11 重发缺配置 fail-closed 批次：新增 1 条「已修复」登记，历史分布基线不变。
POST_SPLIT_BUGS['BUG-2026-11-11-002'] = 'fixed'
# 2026-11-11 助手地址环境变量优先级批次：新增 1 条「已修复」登记，历史分布基线不变。
POST_SPLIT_BUGS['BUG-2026-11-11-003'] = 'fixed'
# 2026-11-11 queued_v2 人工恢复出口批次：新增 1 条「已修复」登记，历史分布基线不变。
POST_SPLIT_BUGS['BUG-2026-11-11-004'] = 'fixed'
# 2026-11-11 微信最小化/托盘发送批次：新增 1 条「已修复」登记，历史分布基线不变。
POST_SPLIT_BUGS['BUG-2026-11-11-005'] = 'fixed'
# 2026-11-11 微信 4.x 假成功/托盘唤出/抢前台批次：新增 1 条「已修复」登记，基线不变。
POST_SPLIT_BUGS['BUG-2026-11-11-006'] = 'fixed'
# 2026-11-12 G10 默认凭证/停用 admin 自动解锁批次：新增 1 条「已修复」登记，基线不变。
POST_SPLIT_BUGS['BUG-2026-11-12-001'] = 'fixed'
# 2026-11-13「发送打印」防误操作 / 防重复出纸批次：新增 1 条「已修复」登记，基线不变。
POST_SPLIT_BUGS['BUG-2026-11-13-001'] = 'fixed'
# 2026-11-13 重复点击拦截提示由绿色改黄色批次：新增 1 条「已修复」登记，基线不变。
POST_SPLIT_BUGS['BUG-2026-11-13-002'] = 'fixed'

POST_SPLIT_BUGS['BUG-2026-11-13-003'] = 'fixed'
# Archive-section parser compatibility only; delivery remains the entry's exact CI status.
POST_SPLIT_BUGS['BUG-2026-11-13-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-13-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-13-006'] = 'fixed'  # local candidate; exact CI and production tracked separately

# Parser registration only; local candidate, exact CI and production are separate evidence.
POST_SPLIT_BUGS['BUG-2026-11-14-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-14-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-14-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-14-005'] = 'fixed'  # archive parser only; runtime/CI/activation tracked separately

POST_SPLIT_BUGS['BUG-2026-11-14-006'] = 'fixed'  # parser only; exact CI and production tracked separately

# 2026-11-14 模板生命周期子修复；仅归档分类，CI及生产生效另行验收。
POST_SPLIT_BUGS['BUG-2026-11-14-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-14-008'] = 'fixed'  # parser only; exact CI and activation tracked separately

POST_SPLIT_BUGS['BUG-2026-11-14-009'] = 'fixed'  # archive classification only; exact CI and activation tracked separately

POST_SPLIT_BUGS['BUG-2026-11-14-010'] = 'fixed'  # archive classification only; exact CI and activation tracked separately

POST_SPLIT_BUGS['BUG-2026-11-14-011'] = 'fixed'  # archive classification only; exact CI and activation tracked separately

POST_SPLIT_BUGS['BUG-2026-11-14-012'] = 'fixed'  # archive classification only; exact CI and activation tracked separately

POST_SPLIT_BUGS['BUG-2026-11-14-013'] = 'fixed'  # archive classification only; exact CI and activation tracked separately

POST_SPLIT_BUGS['BUG-2026-11-15-001'] = 'fixed'  # archive classification only; target CI and activation verified separately

POST_SPLIT_BUGS['BUG-2026-11-15-002'] = 'fixed'  # archive classification only; exact CI and activation are separate

POST_SPLIT_BUGS['BUG-2026-11-15-003'] = 'fixed'  # archive classification only; exact CI and activation are separate

POST_SPLIT_BUGS['BUG-2026-11-15-004'] = 'fixed'  # archive classification only; exact CI and activation are separate

POST_SPLIT_BUGS['BUG-2026-11-15-006'] = 'fixed'  # Code registration only; exact CI and activation remain separate.
POST_SPLIT_BUGS['BUG-2026-11-15-008'] = 'fixed'  # Parser classification only; target CI and device activation remain separate.

# Native audit registrations: archive parser classification only; exact CI/delivery remains in the task receipt.
POST_SPLIT_BUGS['BUG-2026-11-15-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-15-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-15-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-15-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-15-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-15-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-15-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-15-016'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-15-017'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-15-018'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-15-019'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-15-020'] = 'fixed'

# Android UI refinement: local code classification; exact CI and activation are separate.
POST_SPLIT_BUGS['BUG-2026-11-16-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-16-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-16-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-16-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-16-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-16-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-16-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-16-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-16-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-16-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-16-011'] = 'fixed'  # Existing parent registration; CI and activation are separate.
POST_SPLIT_BUGS['BUG-2026-11-16-012'] = 'fixed'  # Traceability guard repair; retain the original archive snapshot.
POST_SPLIT_BUGS['BUG-2026-11-16-013'] = 'fixed'  # Per-request admin password for material removal.
POST_SPLIT_BUGS['BUG-2026-11-16-014'] = 'fixed'  # Native fullscreen guide restoration.
POST_SPLIT_BUGS['BUG-2026-11-16-015'] = 'fixed'  # H5 normal decode misses and fullscreen guide.
POST_SPLIT_BUGS['BUG-2026-11-16-016'] = 'fixed'  # Preserve valid Android ancestor build selection.
POST_SPLIT_BUGS['BUG-2026-11-17-001'] = 'fixed'  # Reject newly selected inactive materials.
POST_SPLIT_BUGS['BUG-2026-11-17-002'] = 'fixed'  # Refresh stock after batch warehouse changes.
POST_SPLIT_BUGS['BUG-2026-11-17-003'] = 'fixed'  # Keep home alert warehouse scope.
POST_SPLIT_BUGS['BUG-2026-11-17-004'] = 'fixed'  # Ledger labels follow actual outbound type.
POST_SPLIT_BUGS['BUG-2026-11-17-005'] = 'fixed'  # Translate report network errors.
POST_SPLIT_BUGS['BUG-2026-11-17-006'] = 'fixed'  # Use the shared escape function in stocktake rows.
POST_SPLIT_BUGS['BUG-2026-11-17-007'] = 'fixed'  # Discard progress from obsolete stocktake contexts.
POST_SPLIT_BUGS['BUG-2026-11-17-008'] = 'fixed'  # Aggregate monthly report rows over the selected period.
POST_SPLIT_BUGS['BUG-2026-11-18-001'] = 'fixed'  # Explain disabled-material import rejection.
POST_SPLIT_BUGS['BUG-2026-11-18-002'] = 'fixed'  # Require linked sales to ship from the source order.
POST_SPLIT_BUGS['BUG-2026-11-18-003'] = 'fixed'  # Preserve distinct source lines for the same SKU.
POST_SPLIT_BUGS['BUG-2026-11-18-004'] = 'fixed'  # Use posted receipts for each subcontract product.
POST_SPLIT_BUGS['BUG-2026-11-18-005'] = 'fixed'  # Resolve warehouse before reserving purchase quantities.
POST_SPLIT_BUGS['BUG-2026-11-18-006'] = 'fixed'  # Block disabled products at subcontract receipt entry and posting.
POST_SPLIT_BUGS['BUG-2026-11-18-007'] = 'fixed'  # Separate processing fees from reference stock valuation.
POST_SPLIT_BUGS['BUG-2026-11-19-001'] = 'fixed'  # Use the material expiry alert window.
POST_SPLIT_BUGS['BUG-2026-11-19-002'] = 'fixed'  # Block printing truncated ledgers.
POST_SPLIT_BUGS['BUG-2026-11-19-003'] = 'fixed'  # Archived entry; the later field decision restored optional reasons.
POST_SPLIT_BUGS['BUG-2026-11-19-004'] = 'fixed'  # Align idle stock analysis.
POST_SPLIT_BUGS['BUG-2026-11-19-005'] = 'fixed'  # Check the stock ledgers daily.
POST_SPLIT_BUGS['BUG-2026-11-19-006'] = 'fixed'  # Commit document audit with inventory changes.
POST_SPLIT_BUGS['BUG-2026-11-19-007'] = 'fixed'  # Recheck purchase quantities under the write lock.
POST_SPLIT_BUGS['BUG-2026-11-20-001'] = 'fixed'  # Enlarge the stock query scan icon.
POST_SPLIT_BUGS['BUG-2026-11-20-002'] = 'fixed'  # Scroll report filters with the records.
POST_SPLIT_BUGS['BUG-2026-11-20-003'] = 'fixed'  # Android stock, photo and loading regressions.
POST_SPLIT_BUGS['BUG-2026-11-20-004'] = 'fixed'  # Apply purchase order read roles to each document channel.
POST_SPLIT_BUGS['BUG-2026-11-20-005'] = 'fixed'  # Keep stock adjustment visible without location management.
POST_SPLIT_BUGS['BUG-2026-11-20-006'] = 'fixed'  # Accept native print confirmations.
POST_SPLIT_BUGS['BUG-2026-11-20-007'] = 'fixed'  # Restore the selected material archive.
POST_SPLIT_BUGS['BUG-2026-11-20-008'] = 'fixed'  # Page against the current opening-stock list.
POST_SPLIT_BUGS['BUG-2026-11-20-009'] = 'fixed'  # Sum pallet counts and distinguish blank from zero.
POST_SPLIT_BUGS['BUG-2026-11-20-010'] = 'fixed'  # Keep one completion action per stock document.
POST_SPLIT_BUGS['BUG-2026-11-20-011'] = 'fixed'  # Preserve stocktake linkage, counts and posting history.
POST_SPLIT_BUGS['BUG-2026-11-21-031'] = 'fixed'  # Reject negative physical counts at all entry points.
POST_SPLIT_BUGS['BUG-2026-11-21-030'] = 'fixed'  # Show one net variance across pallet lines.
POST_SPLIT_BUGS['BUG-2026-11-21-001'] = 'fixed'  # Require all stocktake rows to have an actual count.
POST_SPLIT_BUGS['BUG-2026-11-21-002'] = 'fixed'  # Require a quantity in native stocktake submissions.
POST_SPLIT_BUGS['BUG-2026-11-21-003'] = 'fixed'  # Preserve receipt push selections and reversal history.
POST_SPLIT_BUGS['BUG-2026-11-21-004'] = 'fixed'  # Keep issue documents aligned with their source, warehouse and unit.
POST_SPLIT_BUGS['BUG-2026-11-21-005'] = 'fixed'  # Align issue entry, reversal and editable lines on both forms.
POST_SPLIT_BUGS['BUG-2026-11-21-006'] = 'fixed'  # Freeze warehouse balance for imported stocktakes.
POST_SPLIT_BUGS['BUG-2026-11-21-007'] = 'fixed'  # Enforce one adjustment direction per imported order.
POST_SPLIT_BUGS['BUG-2026-11-21-008'] = 'fixed'  # Count a material only after all its lines are counted.
POST_SPLIT_BUGS['BUG-2026-11-21-020'] = 'fixed'  # Register the existing catalog audit entry.
POST_SPLIT_BUGS['BUG-2026-11-21-021'] = 'fixed'  # Reconcile ledger and detail report quantities and outputs.
POST_SPLIT_BUGS['BUG-2026-11-21-022'] = 'fixed'  # Product receipt corrections and filtered export.
POST_SPLIT_BUGS['BUG-2026-11-21-023'] = 'fixed'  # Align issue detail ordering and spreadsheet columns.
POST_SPLIT_BUGS['BUG-2026-11-21-024'] = 'fixed'  # Preserve customer ownership during other receipt edits.
POST_SPLIT_BUGS['BUG-2026-11-21-025'] = 'fixed'  # Identify the recipient on other outbound outputs.
POST_SPLIT_BUGS['BUG-2026-11-21-026'] = 'fixed'  # Keep transfer warehouses separate from bins.
POST_SPLIT_BUGS['BUG-2026-11-22-001'] = 'fixed'  # Preserve partially entered adjustment rows.
POST_SPLIT_BUGS['BUG-2026-11-22-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-22-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-22-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-22-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-22-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-22-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-22-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-22-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-22-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-22-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-22-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-22-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-22-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-22-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-22-016'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-22-017'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-22-018'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-22-019'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-22-020'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-22-021'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-22-022'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-22-023'] = 'fixed'

# The new registration is checked separately from the historical snapshot.
POST_SPLIT_BUGS['BUG-2026-11-25-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-25-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-25-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-25-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-25-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-25-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-26-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-26-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-26-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-26-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-26-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-26-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-26-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-26-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-26-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-27-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-27-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-27-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-27-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-27-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-27-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-27-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-28-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-28-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-28-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-28-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-28-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-28-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-28-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-28-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-28-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-28-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-28-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-28-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-28-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-28-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-016'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-017'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-018'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-019'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-020'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-021'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-022'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-023'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-024'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-025'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-026'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-027'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-028'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-029'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-030'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-031'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-032'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-033'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-034'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-035'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-036'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-29-037'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-30-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-30-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-30-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-30-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-30-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-30-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-11-30-007'] = 'fixed'
POST_SPLIT_BUGS.update({f'BUG-2026-12-01-{number:03}': 'fixed' for number in range(1, 27)})
POST_SPLIT_BUGS.update({f'BUG-2026-12-02-{number:03}': 'fixed' for number in range(1, 9)})
POST_SPLIT_BUGS['BUG-2026-12-02-009'] = 'fixed'
POST_SPLIT_BUGS.update({f'BUG-2026-12-02-{number:03}': 'fixed' for number in range(10, 21)})
POST_SPLIT_BUGS.update({f'BUG-2026-12-03-{number:03}': 'fixed' for number in range(1, 36)})
POST_SPLIT_BUGS['BUG-2026-12-06-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-09-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-09-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-09-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-09-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-09-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-09-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-09-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-09-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-09-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-09-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-09-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-09-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-09-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-09-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-10-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-10-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-10-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-10-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-10-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-10-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-10-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-10-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-10-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-10-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-10-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-10-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-10-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-10-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-10-015'] = 'fixed'

POST_SPLIT_BUGS['BUG-2026-12-11-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-11-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-11-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-11-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-11-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-11-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-11-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-11-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-11-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-11-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-11-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-11-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-11-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-12-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-12-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-12-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-12-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-12-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-12-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-12-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-12-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-12-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-12-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-12-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-12-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-12-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-12-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-12-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-12-016'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-12-017'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-12-018'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-12-019'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-13-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-13-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-13-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-13-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-13-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-13-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-13-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-13-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-13-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-13-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-13-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-13-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-13-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-13-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-13-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-13-016'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-13-017'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-016'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-017'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-018'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-019'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-020'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-021'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-022'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-023'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-024'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-025'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-026'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-027'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-028'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-029'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-030'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-031'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-032'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-033'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-034'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-035'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-036'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-037'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-038'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-039'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-040'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-041'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-14-042'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-016'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-017'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-018'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-019'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-020'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-021'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-022'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-023'] = 'fixed'

POST_SPLIT_BUGS['BUG-2026-12-15-024'] = 'fixed'

# Local software changes. Deployment and application-level acceptance are tracked separately.
POST_SPLIT_BUGS.update({f'BUG-2026-12-15-{number:03}': 'fixed' for number in range(25, 30)})
POST_SPLIT_BUGS['BUG-2026-12-15-030'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-031'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-032'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-033'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-034'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-035'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-036'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-037'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-15-038'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-016'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-017'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-018'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-019'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-020'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-021'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-022'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-16-023'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-17-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-17-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-17-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-17-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-17-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-17-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-17-007'] = 'fixed'  # code fix; production acceptance is tracked separately
POST_SPLIT_BUGS['BUG-2026-12-18-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-18-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-18-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-18-016'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-18-017'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-18-018'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-18-019'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-18-020'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-18-021'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-18-022'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-18-023'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-18-024'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-18-025'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-18-026'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-18-027'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-18-028'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-18-029'] = 'fixed'

# Candidate-specific registrations must not shift the historical baseline.
POST_SPLIT_BUGS['BUG-2026-12-19-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-19-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-20-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-20-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-20-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-20-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-20-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-20-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-20-007'] = 'fixed'
POST_SPLIT_BUGS.update({f'BUG-2026-12-20-{number:03}': 'fixed' for number in range(8, 16)})
POST_SPLIT_BUGS['BUG-2026-12-20-016'] = 'fixed'  # 2026-12-21 新单两位，保留历史来源。
POST_SPLIT_BUGS.update({f'BUG-2026-12-20-{number:03}': 'fixed' for number in range(17, 23)})
POST_SPLIT_BUGS['BUG-2026-12-20-024'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-20-023'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-21-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-21-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-21-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-21-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-21-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-21-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-20-028'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-20-025'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-20-031'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-20-032'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-20-029'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-20-030'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-20-026'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-20-036'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-20-027'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-20-033'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-20-034'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-20-035'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-21-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-21-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-21-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-21-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-21-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-21-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-21-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-21-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-016'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-017'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-018'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-019'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-020'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-021'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-022'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-22-023'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-23-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-23-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-23-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-23-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-23-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-23-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-23-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-23-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-23-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-23-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-24-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-24-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-24-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-24-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-25-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-25-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-26-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-26-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-26-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-26-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-26-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-26-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-26-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-26-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-26-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-26-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-26-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-26-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-26-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-26-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-26-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-26-016'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-26-017'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-26-018'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-26-019'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-013'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-014'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-015'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-016'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-017'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-018'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-019'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-020'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-021'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-022'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-023'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-024'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-025'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-026'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-027'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-028'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-029'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-030'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-031'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-032'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-033'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-034'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-035'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-036'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-037'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-038'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-039'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-040'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-041'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-042'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-043'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-044'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-045'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-046'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-047'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-048'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-050'] = 'fixed'

# The December 27 batch added entries in two successive releases. Preserve any prior explicit registration.
for _dec27 in (49, 51, 52, 53, 54, 55):
    POST_SPLIT_BUGS.setdefault(f'BUG-2026-12-27-{_dec27:03}', 'fixed')
del _dec27

def test_december_27_post_split_registrations():
    """A new entry must have an individual expected status, even if two counts offset each other."""
    sys.path.insert(0, str(ROOT / 'scripts'))
    try:
        from monthly_bug_review import _load_baseline_text, build_status_index
    finally:
        sys.path.pop(0)

    recorded = build_status_index(_load_baseline_text())
    prefix = 'BUG-2026-12-27-'
    assert {key: value for key, value in recorded.items() if key.startswith(prefix)} == {
        key: value for key, value in POST_SPLIT_BUGS.items() if key.startswith(prefix)
    }


POST_SPLIT_BUGS['BUG-2026-12-27-056'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-057'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-058'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-059'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-060'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-061'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-062'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-063'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-064'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-065'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-066'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-067'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-068'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-069'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-070'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-071'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-072'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-073'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-074'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-075'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-076'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-077'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-078'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-079'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-080'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-084'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-087'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-090'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-088'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-091'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-089'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-081'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-083'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-28-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-105'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-103'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-093'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-096'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-097'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-098'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-102'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-104'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-092'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-28-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-28-202'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-28-203'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-28-204'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-28-205'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-28-206'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-28-102'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-28-103'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-28-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-094'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-099'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-082'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-101'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-100'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-085'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-27-086'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-28-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-003'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-004'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-005'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-006'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-007'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-008'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-009'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-010'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-011'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-28-305'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-301'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-302'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-303'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-304'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-28-304'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-28-303'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-28-302'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-28-403'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-101'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-201'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-401'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-402'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-403'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-102'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-103'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-104'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-202'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-203'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-404'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-012'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-29-013'] = 'fixed'

POST_SPLIT_BUGS.update({f'BUG-2026-12-29-{n}': 'fixed' for n in (501, 502, 503)})
POST_SPLIT_BUGS['BUG-2026-12-30-001'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-30-002'] = 'fixed'
POST_SPLIT_BUGS['BUG-2026-12-30-003'] = 'open'
POST_SPLIT_BUGS['BUG-2026-12-31-001'] = 'open'
POST_SPLIT_BUGS['BUG-2026-12-31-002'] = 'open'
POST_SPLIT_BUGS['BUG-2026-12-31-003'] = 'open'
POST_SPLIT_BUGS.update({f'BUG-2026-12-30-{n}': 'open' for n in range(501, 511)})
POST_SPLIT_BUGS.update({f'BUG-2026-12-31-{n}': 'open' for n in range(501, 507)})
POST_SPLIT_BUGS.update({f'BUG-2026-12-31-{n}': 'open' for n in range(507, 512)})
POST_SPLIT_BUGS.update({f'BUG-2026-12-31-{n}': 'open' for n in range(512, 514)})
POST_SPLIT_BUGS.update({f'BUG-2026-12-31-{n}': 'open' for n in range(514, 519)})
POST_SPLIT_BUGS.update({f'BUG-2026-12-31-{n}': 'open' for n in range(519, 520)})
POST_SPLIT_BUGS['BUG-2026-12-31-520'] = 'open'
POST_SPLIT_BUGS['BUG-2027-01-01-001'] = 'open'
POST_SPLIT_BUGS['BUG-2027-01-01-002'] = 'open'
POST_SPLIT_BUGS['BUG-2027-01-01-003'] = 'open'
POST_SPLIT_BUGS['BUG-2027-01-01-004'] = 'open'
POST_SPLIT_BUGS['BUG-2027-01-01-005'] = 'open'
POST_SPLIT_BUGS.update({f'BUG-2027-01-01-{n}': 'open' for n in range(601, 606)})
POST_SPLIT_BUGS.update({f'BUG-2027-01-01-{n}': 'open' for n in (890, 891, 892)})
POST_SPLIT_BUGS['BUG-2027-01-02-018'] = 'open'
POST_SPLIT_BUGS['BUG-2027-01-02-019'] = 'open'
POST_SPLIT_BUGS['BUG-2027-01-02-020'] = 'open'
POST_SPLIT_BUGS['BUG-2027-01-02-021'] = 'open'
POST_SPLIT_BUGS['BUG-2027-01-02-022'] = 'open'
POST_SPLIT_BUGS['BUG-2027-01-02-023'] = 'fixed'
POST_SPLIT_BUGS.update({f'BUG-2027-01-02-{n}': 'open' for n in (621, 622, 623, 624)})
POST_SPLIT_BUGS['BUG-2027-01-02-641'] = 'open'
POST_SPLIT_BUGS['BUG-2027-01-02-642'] = 'open'
POST_SPLIT_BUGS.update({f'BUG-2027-01-02-{n}': 'open' for n in (643, 644, 645, 646, 647)})
