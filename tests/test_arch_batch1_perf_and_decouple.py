"""批次一隔离回归：分物料仓库库存聚合、仓库月报下推与期初跳价、services->routes 零反向依赖、模板静态资源缓存破坏。

使用最小独立 Flask + 内存 SQLite 绑定真实 models / services，不导入 app.py，
遵循项目 LPAC 与隔离测试规范。
"""
import ast
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path

from flask import Flask
from sqlalchemy import event

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def _create_isolated_db_app():
    from db import db
    import models  # noqa: F401 - 注册业务表

    app = Flask(__name__)
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///:memory:'
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    app.config['SECRET_KEY'] = 'isolated-test-key'
    db.init_app(app)
    with app.app_context():
        db.create_all()
    return app, db


def _seed_four_warehouse_dataset(db):
    from models import (
        InOrder, InOrderItem, Material, OutOrder, OutOrderItem,
        StockTransaction, Supplier, Unit, Warehouse,
    )

    unit = Unit(code='PCS', name='件')
    sup_a = Supplier(code='SUP-A', name='甲供应商')
    sup_b = Supplier(code='SUP-B', name='乙供应商')
    db.session.add_all([unit, sup_a, sup_b])
    db.session.flush()

    warehouses = [
        Warehouse(code=f'WH{i}', name=f'{i}号仓', is_default=(i == 1), status='active')
        for i in range(1, 5)
    ]
    db.session.add_all(warehouses)
    db.session.flush()

    materials = []
    for idx in range(1, 31):
        mat = Material(
            code=f'M{idx:04d}',
            name=f'测试物料{idx}',
            unit_id=unit.id,
            supplier_id=sup_a.id if idx <= 10 else sup_b.id,
            price=float(idx * 2),
            stock=0.0,
        )
        materials.append(mat)
    db.session.add_all(materials)
    db.session.flush()

    # 为每个物料在 4 个仓写入历史期初（2026-10）与本期（2026-11）流水
    in_hist = InOrder(
        order_no='IN-HIST-001',
        warehouse=warehouses[0].name,
        business_type='采购入库',
        status='completed',
        date=date(2026, 10, 15),
    )
    in_curr = InOrder(
        order_no='IN-CURR-001',
        warehouse=warehouses[0].name,
        business_type='采购入库',
        status='completed',
        date=date(2026, 11, 10),
    )
    out_curr = OutOrder(
        order_no='OUT-CURR-001',
        warehouse=warehouses[0].name,
        business_type='领料出库',
        status='completed',
        date=date(2026, 11, 12),
    )
    db.session.add_all([in_hist, in_curr, out_curr])
    db.session.flush()

    for idx, mat in enumerate(materials, start=1):
        # 历史期初（10月）在 1 号仓 +100
        db.session.add(InOrderItem(
            in_order_id=in_hist.id, material_id=mat.id,
            quantity=100.0, price=10.0, amount=1000.0,
        ))
        db.session.add(StockTransaction(
            material_id=mat.id, warehouse_id=warehouses[0].id, location=warehouses[0].name,
            transaction_type='in', quantity=100.0,
            reference_type='in_order', reference_id=in_hist.id,
            created_at=datetime(2026, 10, 15, 9, 0, 0),
        ))
        # 本期（11月）前 5 个物料有入库 +20、出库 -5
        if idx <= 5:
            db.session.add(InOrderItem(
                in_order_id=in_curr.id, material_id=mat.id,
                quantity=20.0, price=12.5, amount=250.0,
            ))
            db.session.add(StockTransaction(
                material_id=mat.id, warehouse_id=warehouses[0].id, location=warehouses[0].name,
                transaction_type='in', quantity=20.0,
                reference_type='in_order', reference_id=in_curr.id,
                created_at=datetime(2026, 11, 10, 10, 0, 0),
            ))
            db.session.add(OutOrderItem(
                out_order_id=out_curr.id, material_id=mat.id,
                quantity=5.0, price=12.5, amount=62.5,
            ))
            db.session.add(StockTransaction(
                material_id=mat.id, warehouse_id=warehouses[0].id, location=warehouses[0].name,
                transaction_type='out', quantity=-5.0,
                reference_type='out_order', reference_id=out_curr.id,
                created_at=datetime(2026, 11, 12, 14, 0, 0),
            ))
            mat.stock = 115.0
        else:
            mat.stock = 100.0

        # 2 号仓 +idx * 3，验证四仓隔离与全仓汇总
        db.session.add(StockTransaction(
            material_id=mat.id, warehouse_id=warehouses[1].id, location=warehouses[1].name,
            transaction_type='in', quantity=float(idx * 3),
            reference_type='opening', reference_id=None,
            created_at=datetime(2026, 10, 1, 8, 0, 0),
        ))
        mat.stock += idx * 3

    db.session.commit()
    return warehouses, materials, (sup_a, sup_b)


def test_scoped_warehouse_stock_matches_full_and_deduct_avoids_full_scan():
    from models import Material
    from services.stock_primitives import (
        deduct_stock_atomic,
        get_all_warehouses_stock_quantities,
        get_warehouse_stock_quantities,
        get_warehouse_stock_quantities_for_materials,
    )

    app, db = _create_isolated_db_app()
    with app.app_context():
        warehouses, materials, _ = _seed_four_warehouse_dataset(db)
        wh1, wh2 = warehouses[0], warehouses[1]
        subset_ids = [materials[0].id, materials[4].id, materials[15].id]

        full_wh1 = get_warehouse_stock_quantities(wh1)
        scoped_wh1 = get_warehouse_stock_quantities_for_materials(wh1, subset_ids)
        for mid in subset_ids:
            assert scoped_wh1.get(mid, 0.0) == full_wh1.get(mid, 0.0)

        full_all = get_all_warehouses_stock_quantities()
        scoped_all = get_all_warehouses_stock_quantities(material_ids=subset_ids)
        assert set(scoped_all.keys()) == set(subset_ids)
        for mid in subset_ids:
            assert scoped_all[mid] == full_all[mid]

        # 监听 deduct_stock_atomic 的 SQL：仓库聚合必须带 material_id 过滤，不能全仓扫所有物料
        executed_sql = []

        def _capture_sql(conn, cursor, statement, parameters, context, executemany):
            executed_sql.append(statement)

        event.listen(db.engine, 'before_cursor_execute', _capture_sql)
        try:
            target = materials[0]
            before_wh1 = get_warehouse_stock_quantities_for_materials(wh1, [target.id])[target.id]
            before_wh2 = get_warehouse_stock_quantities_for_materials(wh2, [target.id])[target.id]
            executed_sql.clear()

            ok, err, _mat = deduct_stock_atomic(
                target.id, 10.0,
                transaction_type='out',
                reference_type='out_order',
                reference_id=9999,
                warehouse=wh1.name,
                operator_id=0,
            )
            assert ok, f'deduct_stock_atomic 失败: {err}'
            db.session.commit()
        finally:
            event.remove(db.engine, 'before_cursor_execute', _capture_sql)

        txn_queries = [sql for sql in executed_sql if 'FROM stock_transaction' in sql and 'SUM(' in sql.upper()]
        assert txn_queries, 'deduct_stock_atomic 必须执行仓级库存聚合校验'
        assert all('material_id' in sql for sql in txn_queries), (
            f'仓级扣减库存聚合存在未按 material_id 过滤的全仓扫描: {txn_queries}'
        )

        # 验证扣减后 1 号仓精确减少 10，2 号仓纹丝不动，总账同步减少 10
        after_wh1 = get_warehouse_stock_quantities_for_materials(wh1, [target.id])[target.id]
        after_wh2 = get_warehouse_stock_quantities_for_materials(wh2, [target.id])[target.id]
        assert after_wh1 == before_wh1 - 10.0
        assert after_wh2 == before_wh2
        reloaded = db.session.get(Material, target.id)
        assert reloaded.stock == after_wh1 + after_wh2


def test_warehouse_monthly_report_pushes_filter_and_skips_opening_price_lookup(monkeypatch):
    import services.warehouse_monthly_report as wmr

    app, db = _create_isolated_db_app()
    with app.app_context():
        warehouses, materials, (sup_a, _sup_b) = _seed_four_warehouse_dataset(db)
        wh1 = warehouses[0]

        price_map_batches = []
        orig_price_map = wmr._monthly_txn_price_map

        def _spy_price_map(txns):
            price_map_batches.append(len(txns))
            return orig_price_map(txns)

        monkeypatch.setattr(wmr, '_monthly_txn_price_map', _spy_price_map)

        executed_sql = []

        def _capture_sql(conn, cursor, statement, parameters, context, executemany):
            executed_sql.append(statement)

        event.listen(db.engine, 'before_cursor_execute', _capture_sql)
        try:
            _cols, rows, summary = wmr.build_warehouse_monthly_report({
                'warehouse_id': wh1.id,
                'start_month': '2026-11',
                'end_month': '2026-11',
                'supplier_id': sup_a.id,
            })
        finally:
            event.remove(db.engine, 'before_cursor_execute', _capture_sql)

        # 甲供应商仅 10 个物料，前 5 个本期有出入库（期初100、入20、出5、结存115、入额250、出额62.5）
        # 后 5 个仅有期初 100，无本期变动
        assert len(rows) == 10
        row_by_code = {r['material_code']: r for r in rows}
        for idx in range(1, 6):
            r = row_by_code[f'M{idx:04d}']
            assert r['beginning_quantity'] == 100.0
            assert r['in_quantity'] == 20.0
            assert r['out_quantity'] == 5.0
            assert r['ending_quantity'] == 115.0
            assert r['in_amount'] == 250.0
            assert r['out_amount'] == 62.5
        for idx in range(6, 11):
            r = row_by_code[f'M{idx:04d}']
            assert r['beginning_quantity'] == 100.0
            assert r['in_quantity'] == 0.0
            assert r['out_quantity'] == 0.0
            assert r['ending_quantity'] == 100.0

        # 验证历史期初流水（10 条）未进入 _monthly_txn_price_map，仅本期 10 条（5 入 + 5 出）进入
        assert sum(price_map_batches) == 10, f'期初流水不应进入明细价格回查: {price_map_batches}'
        # 验证 supplier_id 条件被下推到 stock_transaction 查询的 material_id IN (...) 子查询
        st_selects = [s for s in executed_sql if 'FROM stock_transaction' in s]
        assert any('material_id IN' in s for s in st_selects), (
            f'supplier_id 筛选未下推到 stock_transaction 查询: {st_selects}'
        )
        assert summary['material_count'] == 10


def test_zero_services_to_routes_reverse_dependencies():
    from services.out_order_completion import _out_order_party_label

    assert _out_order_party_label('其他出库') == '客户/领用单位'
    assert _out_order_party_label('采购退货出库') == '供应商'
    assert _out_order_party_label('销售出库') == '客户'
    assert _out_order_party_label('领料出库') == '领料部门'

    services_dir = APP_DIR / 'services'
    offenders = []
    for py_file in sorted(services_dir.rglob('*.py')):
        tree = ast.parse(py_file.read_text(encoding='utf-8'), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module == 'routes' or node.module.startswith('routes.'):
                    offenders.append(f'{py_file.relative_to(ROOT)}:{node.lineno} -> {node.module}')
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == 'routes' or alias.name.startswith('routes.'):
                        offenders.append(f'{py_file.relative_to(ROOT)}:{node.lineno} -> {alias.name}')
    assert offenders == [], f'发现 services -> routes 反向依赖: {offenders}'


def test_templates_have_no_undefined_static_version_or_unversioned_static_assets():
    templates_dir = APP_DIR / 'templates'
    bare_static_version = re.compile(r'\{\{\s*STATIC_VERSION\s*\}\}')
    unversioned_asset = re.compile(
        r'''(?:src|href)\s*=\s*["'](?:/static/[^"']+\.(?:js|css)|\{\{\s*url_for\(\s*['"]static['"]\s*,\s*filename\s*=\s*['"][^'"]+\.(?:js|css)['"]\s*\)\s*\}\})["']'''
    )
    bare_hits = []
    unversioned_hits = []
    for html_file in sorted(templates_dir.rglob('*.html')):
        text = html_file.read_text(encoding='utf-8')
        rel = html_file.relative_to(ROOT)
        for line_no, line in enumerate(text.splitlines(), start=1):
            if bare_static_version.search(line):
                bare_hits.append(f'{rel}:{line_no}: {line.strip()}')
            for match in unversioned_asset.finditer(line):
                snippet = match.group(0)
                if '?v=' not in snippet and 'cdn/' not in snippet:
                    unversioned_hits.append(f'{rel}:{line_no}: {snippet}')
    assert bare_hits == [], f'模板存在未定义的裸 STATIC_VERSION: {bare_hits}'
    assert unversioned_hits == [], f'模板存在缺少 ?v= 的本地静态 CSS/JS 引用: {unversioned_hits}'
