"""抽取旧脚本的七个静态判据，绝不运行其应用导入和动态写入段。"""
import ast
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]


def test_transfer_and_adjustment_location_guards_follow_current_services():
    script = (ROOT / 'scripts/verify_bug_2026_08_02_007.py').read_text(encoding='utf8')
    checks = script[script.index('def _func_body('):script.index('# ============== 动态检查')]
    results = {}

    def record(key, value, detail):
        assert key not in results
        results[key] = value

    def read_text(relative):
        return (ROOT / relative).read_text(encoding='utf8')

    exec(checks, dict(ast=ast, re=re, record=record, read_text=read_text))
    assert len(results) == 7
    assert all(results.values()), results

    def missing_leg(relative):
        content = read_text(relative)
        if relative == 'app/services/warehouse_stock_service.py':
            pos = content.index('def apply_transfer_pair(')
            return content[:pos] + content[pos:].replace('add_stock_transaction(', 'missing_leg(', 1)
        return content

    results.clear()
    exec(checks, dict(ast=ast, re=re, record=record, read_text=missing_leg))
    assert len(results) == 7
    assert not results['S7-transfer-txn-outside-guard']
