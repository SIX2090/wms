"""BUG-2026-12-27-042/043. Old source locations must not stand in for active owners."""
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import verify_sales_module as sales


def test_real_sales_contracts():
    results = sales.run_static_checks()
    assert len(results) >= 12
    assert not [key for key, ok, _ in results if not ok]


@pytest.mark.parametrize('path,old,new,check', [
    ('app/legacy_migrate.py', 'sales_order_item ADD COLUMN tax_amount', 'other ADD COLUMN tax_amount', '001'),
    ('app/legacy_migrate.py', 'ADD COLUMN source_sales_order_item_id', 'ADD COLUMN wrong_id', '007'),
    ('app/models/documents.py', "source_sales_order_item_id = db.Column(db.Integer, db.ForeignKey('sales_order_item.id'))",
     'source_sales_order_item_id = db.Column(db.Integer)', '007'),
    ('app/legacy_migrate.py', 'sales_order ADD COLUMN warehouse_id', 'other ADD COLUMN warehouse_id', '009'),
    ('app/routes/sales.py', "exec_driver_sql('BEGIN IMMEDIATE')", "exec_driver_sql('BEGIN')", '010'),
    ('app/routes/sales.py', 'and find_pending_sales_outbound_by_source_line(order):', 'and False:', '010'),
    ('app/routes/sales_quote.py', "@require_role('warehouse', 'sales')", '@login_required', '004'),
])
def test_sales_checks_reject_broken_bindings(monkeypatch, path, old, new, check):
    read = sales.read_text
    original = read(path)
    assert old in original
    changed = original.replace(old, new)
    monkeypatch.setattr(sales, 'read_text', lambda p: changed if str(p) == path else read(p))
    result = {key: ok for key, ok, _ in sales.run_static_checks()}
    assert result['SALES-STC-' + check] is False


def test_inventory_ledger_verifier_uses_real_requests():
    command = Path(__file__).resolve().parents[1] / 'scripts/verify_ledger_required_material.py'
    result = subprocess.run([sys.executable, str(command)], capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stdout[-1200:]
    assert '物料 A quantity=13' in result.stdout and '物料 B 返回 1 条流水' in result.stdout


def test_opening_verifier_checks_scope_and_ownership():
    command = Path(__file__).resolve().parents[1] / 'scripts/verify_opening_stock_multi_warehouse.py'
    result = subprocess.run([sys.executable, str(command)], capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stdout[-1300:]
    for marker in ('月报 OW1 期初与结存 80', '月报 OW2 期初与结存 50', '三账余额 130',
                   '两单明细独立', '歧义请求不改库存和原单', '历史无单号行兼容'):
        assert 'PASS  ' + marker in result.stdout
