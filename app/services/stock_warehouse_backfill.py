"""仅由显式启动维护调度的历史库存流水归仓。"""
from db import db
from models import StockTransaction, Warehouse
from services.stock_primitives import _ledger_source_warehouse_map


def _bind_backfill_probe(app):
    def _stock_txn_backfill_ready():
        """探测 stock_transaction.warehouse_id 启动回填的前置表是否已建好。

        BUG-2026-09-20-005：``backfill_stock_txn_warehouse_id()`` 在模块导入期执行，
        而 ``initialize_database()``（建表）发生在导入期之后——CI / 全新部署的空库
        场景下 ``warehouse`` 表尚不存在，函数第一步 ``Warehouse.query.all()`` 即抛
        ``sqlite3.OperationalError: no such table: warehouse``，被外层 ``except``
        捕获后记一整组 ERROR traceback（「下次启动重试」）。虽不阻断开机，但每个
        verify 脚本/每次导入都刷一组堆栈，把日志噪音混进真实故障里。

        本函数在回填前做一次表存在性探测（``sqlalchemy.inspect(...).has_table``，
        与 ``app/routes/native_api.py::_ensure_login_schema`` 同款写法），任一前置表
        缺失即返回 False，由调用方降级为 INFO 静默跳过而非 ERROR 刷 traceback。

        探测本身失败（引擎未就绪等）同样返回 False：宁可静默跳过（下次启动重试，
        回填幂等）也不要在导入期抛异常污染日志。

        本函数自带 app context 兜底（``db.engine`` 在 Flask-SQLAlchemy 3.x 下必须
        有活跃 app context 才能取到，否则抛 ``RuntimeError: Working outside of
        application context``）——调用方无论是否已 push context 都能安全调用。

        返回 True 仅当 ``stock_transaction``、``warehouse``、``location_inventory``
        三张回填必需的表都存在。
        """
        try:
            from sqlalchemy import inspect as sa_inspect

            def _probe(engine):
                inspector = sa_inspect(engine)
                return all(
                    inspector.has_table(t)
                    for t in ('stock_transaction', 'warehouse', 'location_inventory')
                )

            try:
                # 已有活跃 app context（生产调用点即此形态）→ 直接探测
                return _probe(db.engine)
            except RuntimeError:
                # 无 app context（测试/离线探测）→ 自建临时 context 再探
                with app.app_context():
                    return _probe(db.engine)
        except Exception:
            return False

    return _stock_txn_backfill_ready


def backfill_stock_txn_warehouse_id(batch_size=2000):
    """幂等回填 stock_transaction.warehouse_id（BUG-2026-08-27-004 治本 B1）。

    背景：location 历史上承载仓库名/编码、库位名、空值三种语义，仓库级报表
    全靠字符串匹配重建归属、口径分散（102/220 个历史 BUG 属此类）。加
    warehouse_id 外键后归属成为精确匹配；本函数负责历史数据回填。

    回填规则（与台账/月报仓库口径同源）：
    1. location 同时作为库位、仓库名或编码核对。所有匹配都指向同一仓库时才归属；
    2. 旧位置有歧义或与来源单据仓库不符时保留 NULL；
    3. location 为空 → 按来源单据仓库推断（复用 _ledger_source_warehouse_map，
       调拨按数量正负归 to/from 仓库）；
    4. 无法唯一确定 → 保留 NULL，不猜（AGENTS.md：不自动归入任意默认仓库）。

    幂等：仅处理 warehouse_id IS NULL 的行，可重复执行；启动时调用，
    新数据写入端（B2）落 warehouse_id 后本函数常态空跑直接返回。
    返回本次回填成功的行数。
    """
    # 仓库名/编码 → id（唯一匹配才生效；同名/同编码歧义置 None 不回填）
    name_map = {}
    for w in Warehouse.query.all():
        for key in ((w.name or '').strip(), (w.code or '').strip()):
            if not key:
                continue
            if key in name_map:
                if name_map[key] != w.id:
                    name_map[key] = None  # 歧义
            else:
                name_map[key] = w.id
    from services.warehouse_identity import legacy_warehouse_location_owners
    loc_map = dict(db.session.execute(legacy_warehouse_location_owners()).all())

    total = 0
    last_id = 0
    while True:
        batch = (StockTransaction.query
                 .filter(StockTransaction.warehouse_id.is_(None), StockTransaction.id > last_id)
                 .order_by(StockTransaction.id.asc())
                 .limit(batch_size).all())
        if not batch:
            break
        last_id = batch[-1].id
        sources = _ledger_source_warehouse_map(batch, include_located=True)
        changed = 0
        for t in batch:
            location = (t.location or '').strip()
            source = sources.get(t.id)
            source_id = name_map.get(source)
            wid = loc_map.get(location) if location else source_id
            if wid and (not source or source_id == wid):
                t.warehouse_id = wid
                changed += 1
        if changed:
            db.session.commit()
            total += changed
    return total
