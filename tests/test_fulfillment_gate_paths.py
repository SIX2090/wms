"""按真实履约服务检查门禁，反例仅在内存中更换源码。"""
import ast
import re
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(relative):
    return (ROOT / relative).read_text(encoding='utf8')


def test_purchase_status_gate_rejects_draft_and_reserved_quantity():
    script = _read('scripts/verify_wms_bugs.py')
    function = next(node for node in ast.parse(script).body
                    if isinstance(node, ast.FunctionDef) and node.name == 'function_body')
    block = script[script.index('    purchase_status_body ='):script.index('    migration_body =')]
    source = _read('app/services/purchase_fulfillment.py')

    def accepted(content):
        env = {'app_py': _read('app/app.py'), 're': re, 'checks': [],
               'read_text': {'app/services/purchase_fulfillment.py': content}.__getitem__}
        exec(compile(ast.Module(body=[function], type_ignores=[]), '<checker>', 'exec'), env)
        exec(textwrap.dedent(block), env)
        check, = env['checks']
        assert check[0] == 'BUG-NEW-004'
        return check[1]

    assert accepted(source)
    assert not accepted(source.replace("InOrder.status == 'completed'", "InOrder.status == 'pending'"))
    assert not accepted(source.replace('completed_by_item.get(item.id, 0)', 'item.received_quantity'))


def test_sales_tax_gate_reads_fulfillment_formula():
    script = _read('scripts/verify_sales_module.py')
    block = script[script.index('    recalc_section ='):script.index('    results.append(static_check("SALES-STC-002"')]
    source = _read('app/services/sales_fulfillment.py')

    def accepted(content):
        env = {'app_py': _read('app/app.py'),
               'read_text': {'app/services/sales_fulfillment.py': content}.__getitem__}
        exec(textwrap.dedent(block), env)
        return env['ok']

    assert accepted(source)
    assert not accepted(source.replace('(1 + tax_rate)', '(1 - tax_rate)'))
