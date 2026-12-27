"""AI-OS-MW-001：期初库存多仓库支持专项验证。

校验内容：
  1. 静态：OpeningStock 模型新增 warehouse_id 外键 + (material_id, warehouse_id, doc_id) 单据内唯一约束
  2. 静态：_opening_stock_payload_from_request 校验 warehouse_id + 仓库状态
  3. 静态：_apply_opening_stock_balance 写入 StockTransaction.location
  4. 静态：add/edit/batch_save 三个路由按 (material_id, warehouse_id) 锁定读取
  5. 动态：使用 Flask test_client 验证以下业务流：
     - 同一物料在两个仓库建账，生成两条独立记录
     - 唯一约束生效：同单重复物料仓库命中 IntegrityError，跨单允许，历史空归属单独核对
     - 仓库月报表能区分两个仓库的期初
     - 编辑仓库不匹配返回 400
     - 停用仓库被拒绝
     - 列表筛选 warehouse_id 生效
  6. 前端模板：opening_stock.html 含仓库下拉、warehouseData、列头包含仓库

运行：python scripts/verify_opening_stock_multi_warehouse.py
退出码：0 = PASS，1 = FAIL
"""

from __future__ import annotations

if __package__:
    from .verify_db_guard import require_synthetic_memory_database, require_isolated_test_runtime
else:
    from verify_db_guard import require_synthetic_memory_database, require_isolated_test_runtime
require_synthetic_memory_database()
require_isolated_test_runtime()

import re
import sys
import traceback
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MODELS = (ROOT / "app/models/documents.py").read_text(encoding="utf-8")
OPENING_ROUTES_PY = (ROOT / "app/routes/opening_stock.py").read_text(encoding="utf-8")
OPENING_HTML = (ROOT / "app/templates/opening_stock.html").read_text(encoding="utf-8")


FAILURES: list[str] = []
PASSED: list[str] = []


def require(condition: bool, message: str) -> None:
    if condition:
        print(f"PASS  {message}")
        PASSED.append(message)
    else:
        print(f"FAIL  {message}")
        FAILURES.append(message)


def extract_function(source: str, name: str) -> str:
    match = re.search(rf"^def\s+{re.escape(name)}\s*\(", source, re.M)
    if not match:
        return ""
    rest = source[match.start():]
    next_match = re.search(r"^(@app\.route|^def\s+\w+\s*\()", rest[1:], re.M)
    if next_match:
        return rest[: next_match.start() + 1]
    return rest


def extract_route_block(source: str, func_name: str) -> str:
    # 路由已迁移到 register_*_routes(app) 内，装饰器与 def 均缩进 4 空格。
    pattern = (
        rf"^    @app\.route\([^)]*\)\s*\n"
        rf"(?:^    @\w[\w\d_\.\(\)']*\s*\n)*"
        rf"^    def\s+{re.escape(func_name)}\s*\("
    )
    match = re.search(pattern, source, re.M)
    if not match:
        # 兼容顶层（未缩进）形式
        pattern2 = (
            rf"^@app\.route\([^)]*\)\s*\n"
            rf"(?:^@\w[\w\d_\.\(\)']*\s*\n)*"
            rf"^def\s+{re.escape(func_name)}\s*\("
        )
        match = re.search(pattern2, source, re.M)
    if not match:
        return ""
    # 从 def 头行结束处开始寻找下一个 @app.route，避免 re-匹配到当前路由自身的装饰器行
    header_newline = source.find("\n", match.end())
    if header_newline == -1:
        return source[match.start():]
    tail_start = header_newline + 1
    tail = source[tail_start:]
    next_match = re.search(r"^[ ]{0,4}@app\.route", tail, re.M)
    if next_match:
        return source[match.start(): tail_start + next_match.start()]
    return source[match.start():]


# ==================== 静态校验 ====================

print("== 静态校验 ==")

# 1. OpeningStock 模型
opening_model_body = re.search(
    r"class\s+OpeningStock\(db\.Model\):.*?(?=\nclass\s+\w+\(db\.Model\):|\Z)",
    MODELS, re.S
).group(0)
require(
    "warehouse_id = db.Column(db.Integer, db.ForeignKey('warehouse.id'))" in opening_model_body,
    "OpeningStock 模型包含 warehouse_id 外键"
)
require(
    "UniqueConstraint('material_id', 'warehouse_id', 'doc_id'," in opening_model_body,
    "OpeningStock 单据内唯一 (material_id, warehouse_id, doc_id)"
)
require(
    "idx_opening_stock_warehouse" in opening_model_body,
    "OpeningStock 增加 warehouse_id 索引"
)
require(
    "warehouse = db.relationship('Warehouse'" in opening_model_body,
    "OpeningStock 关联 Warehouse"
)

# 2. _opening_stock_payload_from_request
payload_body = extract_function((ROOT / "app/services/opening_lines.py").read_text(encoding="utf-8"), "_opening_stock_payload_from_request")
require(
    "warehouse_id = request.form.get('warehouse_id'" in payload_body,
    "payload 解析 warehouse_id"
)
require(
    "warehouse = Warehouse.query.filter_by(id=warehouse_id)" in payload_body,
    "payload 校验仓库存在"
)
require(
    "已停用" in payload_body and "'warehouse'" in payload_body,
    "payload 拒绝停用仓库"
)
require(
    "'warehouse': warehouse" in payload_body,
    "payload 返回 warehouse 对象"
)

# 3. _apply_opening_stock_balance
apply_body = extract_function((ROOT / "app/services/opening_lines.py").read_text(encoding="utf-8"), "_apply_opening_stock_balance")
require(
    "warehouse=None" in apply_body,
    "_apply_opening_stock_balance 接收 warehouse 参数"
)
require(
    "warehouse_id=warehouse.id if warehouse else None" in apply_body,
    "_apply_opening_stock_balance 写入 warehouse_id"
)
require(
    "apply_opening_balance(" in apply_body and "location=location or None" in apply_body
    and "warehouse=warehouse or" in apply_body and "reference_id=opening.id" in apply_body,
    "_apply_opening_stock_balance 将仓库、库位和来源传给建账服务"
)

# 4. add/edit/batch_save 按 (material_id, warehouse_id) 锁定
add_body = extract_route_block(OPENING_ROUTES_PY, "add_opening_stock")
edit_body = extract_route_block(OPENING_ROUTES_PY, "edit_opening_stock")
batch_body = extract_route_block(OPENING_ROUTES_PY, "batch_save_opening_stock")

require(
    "material_id=material.id, warehouse_id=warehouse.id" in add_body,
    "add_opening_stock 按 (material, warehouse) 锁定"
)
legacy = (ROOT / 'app/services/opening_stock_legacy.py').read_text(encoding='utf-8')
ownership = extract_function(legacy, '_resolve_legacy_opening')
normalize = extract_function((ROOT / 'app/services/opening_lines.py').read_text(encoding='utf-8'),
                             '_opening_stock_normalize_items')
require(
    '_resolve_legacy_opening(' in batch_body and '_begin_legacy_opening_write()' in batch_body
    and 'material_id=material.id, warehouse_id=warehouse.id' in ownership
    and 'with_for_update().limit(2).all()' in ownership and 'if len(rows) > 1:' in ownership
    and 'doc_id=doc.id, material_id=material.id, warehouse_id=warehouse.id' in batch_body,
    "批量保存按单据、物料、仓库定位，旧接口锁定并识别多行歧义"
)
require(
    "payload['warehouse'].id != opening.warehouse_id" in edit_body,
    "edit_opening_stock 禁止更换仓库"
)
require(
    '_opening_stock_payload_from_request()' in add_body and '请选择仓库' in payload_body
    and '_opening_stock_normalize_items(' in batch_body and '请选择仓库' in normalize,
    "新增/批量保存接口明确要求仓库必填"
)
require(
    "已停用" in normalize,
    "批量保存拒绝停用仓库"
)

# 5. 列表路由支持 warehouse_id 筛选
list_body = extract_route_block(OPENING_ROUTES_PY, "opening_stock_list")
require(
    "warehouse_id = request.args.get('warehouse_id', type=int)" in list_body,
    "list 路由支持 warehouse_id 筛选"
)
require(
    "OpeningStock.warehouse_id == warehouse_id" in list_body,
    "list 路由按 warehouse_id 过滤"
)
require(
    'opening_stock_lines_query(warehouse.id, search)' in list_body
    and 'joinedload(OpeningStock.warehouse)' in extract_function(
        (ROOT / 'app/services/opening_lines.py').read_text(encoding='utf-8'), 'opening_stock_lines_query'),
    "list 路由预加载 warehouse 关系"
)

# 6. 前端模板
require(
    'id="headerWarehouse"' in OPENING_HTML,
    "前端含表头仓库下拉"
)
require(
    "warehouseData" in OPENING_HTML and "warehouseOptions" in OPENING_HTML,
    "前端注入 warehouseData 和 warehouseOptions"
)
controller = (ROOT / 'app/static/js/pages/opening-stock.js').read_text(encoding='utf-8')
require('data-column-key="warehouse">仓库</th>' in OPENING_HTML, '表头包含仓库列')
require('js/pages/opening-stock.js' in OPENING_HTML and 'warehouse_id: row.warehouse_id' in controller,
        '单据绑定的控制器保留行仓库')
require('item.warehouse_id = uniqueWarehouses[0]' in controller
        and 'if (!item.warehouse_id) item.warehouse_id = headerWarehouseId' in controller,
        '单一仓库及表头回填规则')


# ==================== 动态校验 ====================

print("\n== 动态校验（Flask test_client）==")

try:
    if __package__:
        from .verify_db_guard import load_synthetic_test_app
    else:
        from verify_db_guard import load_synthetic_test_app
    wms_app = load_synthetic_test_app()
    sys.path.insert(0, str(ROOT))
    from tests.document_revision_client import document_post
    from sqlalchemy.exc import IntegrityError
    from flask_login import current_user
    from datetime import date, timedelta

    flask_app = wms_app.app
    flask_app.config['WTF_CSRF_ENABLED'] = False
    db = wms_app.db
    with flask_app.app_context():
        if not flask_app.testing or str(db.engine.url) != 'sqlite:///:memory:':
            raise RuntimeError('仅允许合成内存库')
        db.create_all()
        wms_app.set_system_setting('location_management_enabled', '1')
        wms_app.set_system_setting('price_dimension_enabled', '1')
        admin = wms_app.User(username='opening-fixture', role='admin', password_hash='unused',
                             must_change_password=False)
        unit = wms_app.Unit(name='个', code='PCS')
        material = wms_app.Material(code='SYN-OPEN', name='合成建账物料', unit=unit, stock=0, price=10)
        warehouses = [wms_app.Warehouse(code=f'OW{i}', name=f'合成仓{i}',
                                        status='inactive' if i == 4 else 'active', is_default=i == 1)
                      for i in range(1, 5)]
        wh1, wh2, wh3, wh_inactive = warehouses
        db.session.add_all([admin, unit, material, *warehouses])
        db.session.commit()
        with flask_app.test_client() as client:
            with client.session_transaction() as session:
                session.update(_user_id=admin.get_id(), _fresh=True)
            response = client.get('/opening_stock/list')
            require(response.status_code == 200 and current_user.get_id() == admin.get_id(),
                    '确认合成管理员会话')

            # 1) 同一物料在两个仓库建账
            payload1 = {'items': [{'material_id': material.id, 'warehouse_id': wh1.id, 'quantity': 100, 'price': 10}]}
            resp = document_post(client, '/opening_stock/batch_save', json=payload1)
            data1 = resp.get_json()
            require(resp.status_code == 200 and data1.get('status') == 'success',
                    f"物料 @ wh1 100 期初建账成功 (status={resp.status_code})")

            # The legacy header is monthly. Give each warehouse a separate document
            # to prove the list actually excludes the other document.
            prior = (date.today().replace(day=1) - timedelta(days=1)).isoformat()
            payload2 = {'date': prior, 'items': [{'material_id': material.id, 'warehouse_id': wh2.id, 'quantity': 50, 'price': 10}]}
            resp = document_post(client, '/opening_stock/batch_save', json=payload2)
            data2 = resp.get_json()
            require(resp.status_code == 200 and data2.get('status') == 'success',
                    f"物料 @ wh2 50 期初建账成功 (status={resp.status_code})")

            opens = wms_app.OpeningStock.query.filter_by(material_id=material.id).all()
            require(len(opens) == 2, f"同一物料生成 2 条独立期初记录 (实际 {len(opens)})")
            require({o.warehouse_id for o in opens} == {wh1.id, wh2.id}, "两条记录 warehouse_id 分别落在 wh1/wh2")
            total_qty = sum(o.quantity for o in opens)
            require(len({o.doc_id for o in opens}) == 2 and all(o.doc_id for o in opens),
                    '两个期间的期初明细归属不同单据')
            require(abs(total_qty - 150) < 0.001, f"两条期初数量合计 = 150 (实际 {total_qty})")

            # StockTransaction.location 写入仓库名
            txns = wms_app.StockTransaction.query.filter_by(
                material_id=material.id, transaction_type='opening'
            ).all()
            require(len(txns) == 2, f"产生 2 条 opening 台账流水 (实际 {len(txns)})")
            locations = {t.location for t in txns}
            require(locations == {wh1.name, wh2.name},
                    f"台账 location 分别写入 wh1/wh2 名称 (实际 {locations})")

            # 2) 重复保存 (material, wh1) 在 batch_save 中按 upsert 处理
            payload_dup = {'items': [{'material_id': material.id, 'warehouse_id': wh1.id, 'quantity': 10, 'price': 10}]}
            resp = document_post(client, '/opening_stock/batch_save', json=payload_dup)
            data_dup = resp.get_json() or {}
            require(
                resp.status_code == 200 and data_dup.get('status') == 'success',
                f"batch_save 重复 (material, wh1) 走更新路径 (status={resp.status_code})"
            )
            opens_after_dup = wms_app.OpeningStock.query.filter_by(material_id=material.id).all()
            require(
                len(opens_after_dup) == 2,
                f"重复保存后仍是 2 条期初记录 (实际 {len(opens_after_dup)})"
            )
            wh1_opening = next((o for o in opens_after_dup if o.warehouse_id == wh1.id), None)
            require(
                wh1_opening is not None and abs(wh1_opening.quantity - 10) < 0.001,
                f"wh1 期初数量被更新为 10 (实际 {wh1_opening.quantity if wh1_opening else None})"
            )
            # 直接 SQL 层面验证唯一约束
            dup = wms_app.OpeningStock(
                material_id=material.id,
                warehouse_id=wh1.id,
                doc_id=wh1_opening.doc_id, quantity=1, price=1, amount=1,
            )
            db.session.add(dup)
            try:
                db.session.commit()
                require(False, "DB 唯一约束应拒绝 (material, wh1) 重复")
            except IntegrityError as e:
                db.session.rollback()
                require(
                    'UNIQUE constraint failed: opening_stock.material_id, opening_stock.warehouse_id, opening_stock.doc_id' in str(e.orig),
                    f"DB 唯一约束触发 ({type(e).__name__})"
                )

            # 3) 停用仓库被拒绝
            payload_inactive = {'items': [{'material_id': material.id, 'warehouse_id': wh_inactive.id, 'quantity': 5, 'price': 10}]}
            resp = document_post(client, '/opening_stock/batch_save', json=payload_inactive)
            data_inactive = resp.get_json()
            require(
                resp.status_code == 400 and '停用' in (data_inactive.get('msg') or ''),
                f"停用仓库被拒绝 (实际 {resp.status_code}, msg={data_inactive.get('msg')})"
            )

            # 4) 不传 warehouse_id 被拒绝
            payload_no_wh = {'items': [{'material_id': material.id, 'quantity': 5, 'price': 10}]}
            resp = document_post(client, '/opening_stock/batch_save', json=payload_no_wh)
            data_no_wh = resp.get_json()
            require(
                resp.status_code == 400 and '仓库' in (data_no_wh.get('msg') or ''),
                f"未传 warehouse_id 被拒绝 (实际 {resp.status_code}, msg={data_no_wh.get('msg')})"
            )

            # 5) 列表 warehouse_id 筛选
            resp = client.get(f'/opening_stock?warehouse_id={wh1.id}')
            require(resp.status_code == 200, f"列表 warehouse_id 筛选可用 (status={resp.status_code})")
            html = resp.get_data(as_text=True)
            require(wh1.name in html, "列表渲染包含 wh1 名称")
            # 检查数据表格内不出现 wh2 行（仓库下拉仍会含全部仓库，因此仅断言表格 body）
            import re as _re
            tbody_match = _re.search(r'<tbody[^>]*>(.*?)</tbody>', html, _re.S)
            tbody = tbody_match.group(1) if tbody_match else html
            require(tbody_match and wh1.name in tbody and wh2.name not in tbody, f"列表筛选后表格不含 wh2 记录 (tbody 内未出现 {wh2.name})")

            # 6) 编辑仓库不匹配返回 400
            target = wms_app.OpeningStock.query.filter_by(material_id=material.id, warehouse_id=wh1.id).first()
            resp = document_post(client, f'/opening_stock/edit/{target.id}', data={
                'material_id': material.id, 'warehouse_id': wh2.id, 'quantity': 100, 'price': 10,
            })
            data_edit = resp.get_json()
            require(
                resp.status_code == 400 and '仓库' in (data_edit.get('msg') or ''),
                f"edit 拒绝更换仓库 (实际 {resp.status_code}, msg={data_edit.get('msg')})"
            )

            # 7) 编辑同仓库调整数量
            resp = document_post(client, f'/opening_stock/edit/{target.id}', data={
                'material_id': material.id, 'warehouse_id': wh1.id, 'quantity': 80, 'price': 10,
            })
            data_edit2 = resp.get_json()
            require(
                resp.status_code == 200 and data_edit2.get('status') == 'success',
                f"edit 同仓库调整成功 (status={resp.status_code})"
            )
            db.session.expire_all()
            target = db.session.get(wms_app.OpeningStock, target.id)
            require(abs(target.quantity - 80) < 0.001, f"edit 后数量=80 (实际 {target.quantity})")

            # 8) 不仅检查返回类型，还要对账各仓期初、结存和三账。
            for wh, expected in ((wh1, 80), (wh2, 50)):
                filters = dict(start_date=date.today().replace(day=1), end_date=date.today(),
                               warehouse_id=wh.id)
                _, rows, _ = wms_app._build_warehouse_monthly_report(filters)
                require(isinstance(rows, list), '月报明细为列表')
                balances = [(row['beginning_quantity'], row['ending_quantity']) for row in rows
                            if row.get('material_code') == material.code]
                require(balances == [(expected, expected)], f'月报 {wh.code} 期初与结存 {expected}')
                scoped = wms_app.get_warehouse_stock_quantities(wh)
                require(scoped[material.id] == expected, f'分仓余额 {wh.code} 为 {expected}')
            db.session.expire_all()
            ledger = sum(row.quantity for row in wms_app.StockTransaction.query.all())
            locations = sum(row.quantity for row in wms_app.LocationInventory.query.all())
            require(material.stock == ledger == locations == 130, '三账余额 130')

            # 9) 同仓跨单可并存，此时没有单号的调用不能猜测要更新的行。
            item = dict(material_id=material.id, warehouse_id=wh1.id, quantity=6, price=10)
            result = document_post(client, '/opening_stock/save', json={
                'date': date.today().isoformat(), 'warehouse_id': wh1.id, 'items': [item]})
            require(result.status_code == 200 and result.json['status'] == 'success', '同仓跨单可建账')
            first = wms_app.OpeningStock.query.filter_by(warehouse_id=wh1.id).all()
            require(len({row.doc_id for row in first}) == 2 and sorted(row.quantity for row in first) == [6, 80],
                    '两单明细独立')
            response = document_post(client, '/opening_stock/batch_save', json=payload_dup)
            require(response.status_code == 400 and '明确单据' in response.json['msg'], '多行归属歧义拒绝')
            db.session.expire_all()
            require(material.stock == 136 and sorted(row.quantity for row in first) == [6, 80],
                    '歧义请求不改库存和原单')

            # 10) 仅合成第三仓构造无归属的历史零余额，验证 NULL 不参与单据内唯一约束。
            try:
                db.session.add_all([wms_app.OpeningStock(material_id=material.id, warehouse_id=wh3.id,
                                                       doc_id=None, quantity=0) for _ in range(2)])
                db.session.flush()
                historical = wms_app.OpeningStock.query.filter_by(warehouse_id=wh3.id, doc_id=None)
                require(historical.count() == 2,
                        '历史无单号行兼容')
            finally:
                db.session.rollback()
except Exception as error:
    traceback.print_exc()
    require(False, f'动态校验异常 {type(error).__name__}')


# ==================== 汇总 ====================

print()
print(f"通过: {len(PASSED)}")
print(f"失败: {len(FAILURES)}")

if FAILURES:
    print("\n失败项：")
    for f in FAILURES:
        print(f"  - {f}")
    sys.exit(1)
sys.exit(0)
