"""库存台账必须按单一物料查询 + 物料名称/规格列专项验证。

校验：
  1. 静态：_ledger_columns 含 物料编码/物料名称/规格型号 列
  2. 静态：_build_ledger_report 未传 material_id 和 material_code 返回空 + 零汇总
  3. 静态：report_view.html 物料搜索在 ledger 报为 required 并显示提示
  4. 静态：report_view.html loadData 在 material_code 为空时不发请求
  5. 动态：ledger 报表无 material_id 和 material_code 返回 columns + 空 data + 0/0/0 汇总
  6. 动态：ledger 报表带 material_code 返回带物料编码/名称/规格的行
"""

from __future__ import annotations

if __package__:
    from .verify_db_guard import require_synthetic_memory_database, require_isolated_test_runtime
else:
    from verify_db_guard import require_synthetic_memory_database, require_isolated_test_runtime
require_synthetic_memory_database()
require_isolated_test_runtime()

import ast
import re
import sys
import traceback
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
LEDGER_PY = (ROOT / "app/services/ledger_report.py").read_text(encoding="utf-8")
REPORT_HTML = (ROOT / "app/templates/report_view.html").read_text(encoding="utf-8")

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


# ==================== 静态校验 ====================
print("== 静态校验 ==")

# 1. _ledger_columns 含物料三列
column_source = (ROOT / "app/services/report_columns.py").read_text(encoding="utf-8")
ledger_cols = extract_function(column_source, "_ledger_columns")
require(
    "'material_code', 'title': '物料编码'" in ledger_cols,
    "_ledger_columns 含「物料编码」列"
)
require(
    "'material_name', 'title': '物料名称'" in ledger_cols,
    "_ledger_columns 含「物料名称」列"
)
require(
    "'spec', 'title': '规格型号'" in ledger_cols,
    "_ledger_columns 含「规格型号」列"
)

# 2. _build_ledger_report 未传物料时返回空数据
build_ledger = extract_function(LEDGER_PY, "_build_ledger_report")
statements = ast.parse(build_ledger).body[0].body
guard = next((node for node in statements if isinstance(node, ast.If)), None)
require(
    [ast.unparse(stmt) for stmt in statements[:2]] == [
        "mid = filters.get('material_id')",
        "code = (filters.get('material_code') or '').strip()",
    ] and guard is statements[2] and ast.dump(guard.test) == ast.dump(
        ast.parse('not mid and not code', mode='eval').body
    ),
    "_build_ledger_report 同时检测物料 ID 和去空格后的精确编码"
)
require(
    guard is not None and len(guard.body) == 1
    and ast.unparse(guard.body[0]) == "return (_ledger_columns(), [], {'count': 0, 'quantity': 0, 'amount': 0})",
    "_build_ledger_report 未传物料返回空 rows + 零汇总"
)

# 3. report_view.html 物料搜索在 ledger 报为必填
require(
    "{% if report_type == 'ledger' %} <span class=\"text-danger\">*</span>{% endif %}" in REPORT_HTML,
    "report_view.html 物料标签含 ledger 必填星号"
)
require(
    "{% if report_type == 'ledger' %} required{% endif %}" in REPORT_HTML,
    "report_view.html 物料输入框在 ledger 添加 required"
)
require(
    "库存台账需按单一物料查询" in REPORT_HTML,
    "report_view.html 显示 ledger 物料必填提示"
)

# 4. loadData 在 material_code 空时不发请求
require(
    "reportType === 'ledger' && !filterForm.querySelector('#material_code').value.trim()" in REPORT_HTML,
    "loadData 在 ledger 物料为空时拦截请求"
)
require(
    "_defaultLedgerColumns" in REPORT_HTML,
    "loadData 命中拦截时使用 ledger 默认表头"
)

# 5. 空数据提示
require(
    "请先在筛选条件中选择一个物料" in REPORT_HTML,
    "report_view.html ledger 空数据提示引导选择物料"
)


# ==================== 动态校验 ====================
print("\n== 动态校验（Flask test_client）==")

try:
    app_dir = str(ROOT / "app")
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)

    if __package__:
        from .verify_db_guard import load_synthetic_test_app
    else:
        from verify_db_guard import load_synthetic_test_app
    wms_app = load_synthetic_test_app()
    flask_app = wms_app.app
    flask_app.config['WTF_CSRF_ENABLED'] = False

    with flask_app.app_context():
        db = wms_app.db
        if not flask_app.testing or str(db.engine.url) != 'sqlite:///:memory:':
            raise RuntimeError('仅允许合成内存库')
        from services.warehouse_stock_service import apply_stock_delta
        db.create_all()
        admin = wms_app.User(username='ledger-fixture', role='admin', password_hash='unused',
                             status='normal', must_change_password=False)
        unit = wms_app.Unit(name='个', code='PCS')
        warehouses = [wms_app.Warehouse(code=f'W{i}', name=f'测试仓{i}', status='active', is_default=i == 1)
                      for i in range(1, 5)]
        m1 = wms_app.Material(code='TEST-LEDGER-001', name='库存台账测试物料A', spec='M8×20',
                              unit=unit, stock=0, price=5)
        m2 = wms_app.Material(code='TEST-LEDGER-002', name='库存台账测试物料B', spec='M10×30',
                              unit=unit, stock=0, price=8)
        db.session.add_all([unit, admin, m1, m2, *warehouses])
        db.session.flush()
        for material, qty, index in ((m1, 10, 0), (m1, -3, 0), (m2, 5, 0), (m1, 20, 1)):
            ok, why = apply_stock_delta(material, qty, transaction_type='in' if qty > 0 else 'out',
                                        reference_type='ledger_fixture', warehouse=warehouses[index])
            require(ok, f'合成流水写入 {qty}，{why}')
        db.session.commit()
        wid = warehouses[0].id
        with flask_app.test_client() as client:
            with client.session_transaction() as session:
                session.update(_user_id=admin.get_id(), _fresh=True)
            require(client.get('/report/api/ledger').status_code == 400, '已登录且缺仓被拒绝')

            def query(**params):
                return client.get('/report/api/ledger', query_string={'warehouse_id': wid, **params})

            def details(body):
                # 台账列表同时含期初与本期合计，单独核算实际凭证明细。
                records = body['data']
                require(sum(row['reference_type'] == '本期合计' for row in records) == 1, '存在唯一合计行')
                return [row for row in records if row['reference_type'] not in ('期初结存', '本期合计')]

            # 1) 不传 material_code：返回空 + 列齐全
            resp = query()
            require(resp.status_code == 200, f"ledger 报表接口可访问 (status={resp.status_code})")
            data = resp.get_json()
            require(data.get('status') == 'success', f"ledger 返回 success 状态 (实际 {data.get('status')})")
            columns = data.get('columns') or []
            column_fields = [c.get('field') for c in columns]
            require('material_code' in column_fields, f"columns 含 material_code 字段 (实际 {column_fields})")
            require('material_name' in column_fields, f"columns 含 material_name 字段 (实际 {column_fields})")
            require('spec' in column_fields, f"columns 含 spec 字段 (实际 {column_fields})")
            require(len(data.get('data') or []) == 0, f"未传物料时 data 为空 (实际 {len(data.get('data') or [])} 行)")
            summary = data.get('summary') or {}
            require(summary.get('count') == 0, f"未传物料时 count=0 (实际 {summary.get('count')})")
            require(summary.get('quantity') == 0, f"未传物料时 quantity=0 (实际 {summary.get('quantity')})")
            require(summary.get('amount') == 0, f"未传物料时 amount=0 (实际 {summary.get('amount')})")

            # 2) 传 material_code=A：只返回 A 的流水
            resp = query(material_code=m1.code)
            data = resp.get_json()
            require(data.get('status') == 'success', f"ledger 按物料 A 查询 success (实际 {data.get('status')})")
            rows = details(data)
            require(len(rows) == 2, f"物料 A 返回 2 条流水 (实际 {len(rows)})")
            material_codes = {row.get('material_code') for row in rows}
            require(material_codes == {m1.code}, f"全部 row 物料编码 = {m1.code} (实际 {material_codes})")
            material_names = {row.get('material_name') for row in rows}
            require(m1.name in material_names, f"row 物料名称 = {m1.name} (实际 {material_names})")
            specs = {row.get('spec') for row in rows}
            require('M8×20' in specs, f"row 规格 = M8×20 (实际 {specs})")
            summary = data.get('summary') or {}
            require(summary.get('count') == 2, f"物料 A count=2 (实际 {summary.get('count')})")
            # 10 入库 + 3 出库 = 13
            require(abs(summary.get('quantity') - 13) < 0.001, f"物料 A quantity=13 (实际 {summary.get('quantity')})")

            # 3) 物料 B：只返回 B 的 1 条
            resp = query(material_code=m2.code)
            data = resp.get_json()
            rows = details(data)
            require(len(rows) == 1, f"物料 B 返回 1 条流水 (实际 {len(rows)})")
            require((rows[0].get('material_code') if rows else '') == m2.code, f"物料 B 唯一 row 物料编码正确")

            # 4/5. 物料名称和规格走真实联想接口，再将选中 ID 送往单一物料台账。
            for keyword, material, count, ending in [(m1.name, m1, 2, 7), ('M10', m2, 1, 5)]:
                found = client.get('/api/material/search', query_string={'kw': keyword, 'warehouse_id': wid})
                matches = found.get_json()
                require(found.status_code == 200 and matches['total'] == 1 and not matches['truncated'],
                        '名称或规格联想唯一命中')
                chosen = matches['data'][0]
                require(chosen['code'] == material.code, '联想命中目标编码')
                body = query(material_id=chosen['id']).get_json()
                rows = details(body)
                require(len(rows) == count and {r['material_code'] for r in rows} == {material.code},
                        f'联想选择后物料明细 {count} 条')
                require(body['summary']['amount'] == ending, '期末结存等于流水净额')
                require(query(material_code=keyword).get_json()['data'] == [], '台账编码不得模糊匹配')
            require(query(material_id=m1.id, material_code=m2.code).status_code == 400, '物料 ID 和编码不得冲突')
            other = query(warehouse_id=warehouses[1].id, material_id=m1.id).get_json()
            require(other['summary']['amount'] == 20, '另一仓只返回本仓库存')
            require(wms_app.StockTransaction.query.count() == 4, '查询未改变流水')
        db.session.remove()

except Exception as e:
    FAILURES.append(f"动态校验异常: {type(e).__name__}: {e}")
    print(f"FAIL  动态校验异常: {type(e).__name__}: {e}")
    traceback.print_exc()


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
