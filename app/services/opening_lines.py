"""期初库存进度、行校验和余额更新。仅在调用层既有事务中工作。"""

import math
from datetime import date, datetime

from flask import current_app, request
from flask_login import current_user
from sqlalchemy import update as sa_update
from sqlalchemy.orm import joinedload

from core.settings import location_management_enabled
from db import db
from models import LocationInventory, Material, OpeningStock, Warehouse
from services.document_line_values import is_future_date
from services.opening_stock_legacy import _parse_opening_stock_date
from services.stock_primitives import add_location_inventory_atomic, get_warehouse_stock_quantities
from utils import (
    normalize_stock_quantity, parse_float_value, round_money_product, round_to_2_decimals,
    STOCK_COMPARE_EPSILON,
)


def opening_stock_lines_query(warehouse_id, keyword):
    """电脑与手机共用按仓库、物料筛选的期初明细，包含未归单的历史行。"""
    query = OpeningStock.query.options(
        joinedload(OpeningStock.material).joinedload(Material.unit),
        joinedload(OpeningStock.warehouse),
    ).filter(OpeningStock.warehouse_id == warehouse_id)
    if keyword:
        like = f'%{keyword}%'
        query = query.join(Material, OpeningStock.material_id == Material.id).filter(
            db.or_(
                Material.code.like(like),
                Material.name.like(like),
                Material.spec.like(like),
            )
        )

    return query.order_by(OpeningStock.created_at.desc(), OpeningStock.id.desc())


def _opening_stock_payload_from_request():
    material_id = request.form.get('material_id', type=int)
    warehouse_id = request.form.get('warehouse_id', type=int)
    # AI-OS-APP-001：支持表单日期，缺省当天；AUD-019 严格校验格式与未来日期
    raw_date = (request.form.get('date') or '').strip()
    try:
        doc_date = _parse_opening_stock_date(raw_date, strict=True)
    except ValueError as date_err:
        return None, str(date_err)
    if is_future_date(doc_date):
        return None, '期初建账日期不能晚于今天'
    # BUG-2026-08-16-002：期初库位（可选，空则以仓库名作占位行落库位账）
    location = (request.form.get('location') or '').strip()
    try:
        quantity = float(request.form.get('quantity') or '')
    except (TypeError, ValueError):
        quantity = None
    raw_price = request.form.get('price')
    price = (0 if raw_price is None or (isinstance(raw_price, str) and not raw_price.strip())
             else parse_float_value(raw_price, None))
    if price is None:
        return None, '单价无效，必须是大于等于0的有限数字'
    remark = (request.form.get('remark') or '').strip()
    if not material_id:
        return None, '请选择物料'
    material = Material.query.filter_by(id=material_id).with_for_update().first()
    if not material:
        return None, '物料不存在'
    if not warehouse_id:
        return None, '请选择仓库'  # AI-OS-MW-001: 仓库必填
    warehouse = Warehouse.query.filter_by(id=warehouse_id).with_for_update().first()
    if not warehouse:
        return None, '仓库不存在'
    if (warehouse.status or 'active') != 'active':
        return None, f'仓库 {warehouse.name} 已停用，禁止期初建账'  # AI-OS-MW-001: 禁止停用仓库
    if quantity is None:
        return None, '请输入数量'
    if not math.isfinite(quantity):
        return None, '数量必须是有限数字'
    if quantity < 0:
        return None, '期初数量不能小于 0'
    if price < 0:
        return None, '单价不能小于 0'
    try:
        return {
            '_raw_quantity': quantity,
            '_raw_price': price,
            'material': material,
            'warehouse': warehouse,
            'date': doc_date,
            'location': location,
            'quantity': normalize_stock_quantity(quantity),
            'price': round_to_2_decimals(price),
            'amount': round_money_product(normalize_stock_quantity(quantity), round_to_2_decimals(price)),
            'remark': remark or None,
        }, None
    except (ArithmeticError, ValueError, OverflowError):
        return None, '数量或金额超出可处理范围'


def _apply_opening_stock_balance(opening, material, new_quantity, new_price, new_amount, remark,
                                 warehouse=None, doc_date=None, location='', doc_id=None, *, operator_id=None):
    """按差额把期初数量落到总账（ARCH-OS-DOC-01：opening 现在是单据明细行）。

    差额算法本身与改造前完全一致（old = 该行旧值，delta = new - old，
    Material.stock += delta）——这正是"允许同物料同仓多张单"能几乎不动账务
    代码的原因：算法是行级的，天然支持同一物料多行。

    doc_id：所属单据头。**必须由参数传入**，不能在调用方对返回值赋值——
    opening 为 None（新建）时调用方手里的变量仍是 None，赋值会静默丢失，
    导致明细行建出来不归属任何单据（首/上/下/末 永远找不到它）。
    """
    old_quantity = normalize_stock_quantity(opening.quantity or 0) if opening else 0
    quantity_delta = (0.0 if opening is not None and new_quantity == opening.quantity
                      else normalize_stock_quantity(new_quantity - old_quantity))
    doc_date = doc_date or getattr(opening, 'date', None) or date.today()
    location = (location or getattr(opening, 'location', '') or '').strip()

    if opening is not None and location != (opening.location or '').strip():
        raise ValueError('期初库存编辑不能更换库位，请通过库存调拨调整库位')

    actor_id = operator_id if operator_id is not None else (current_user.id if current_user.is_authenticated else None)
    if opening is None:
        opening = OpeningStock(
            doc_id=doc_id,
            material_id=material.id,
            warehouse_id=warehouse.id if warehouse else None,
            date=doc_date,
            location=location,
            quantity=new_quantity,
            price=new_price,
            amount=new_amount,
            remark=remark,
            operator_id=actor_id,
        )
        db.session.add(opening)
        db.session.flush()
    else:
        if doc_id is not None and opening.doc_id not in (None, doc_id):
            raise ValueError('期初行已有单据归属，不能转移到其他单据')
        if doc_id is not None: opening.doc_id = doc_id  # 仅收养 NULL，保留已有归属
        opening.quantity = new_quantity
        opening.price = new_price
        opening.amount = new_amount
        opening.remark = remark
        opening.date = doc_date
        opening.location = location
        opening.operator_id = actor_id
        opening.updated_at = datetime.now()
        db.session.flush()

    if abs(quantity_delta) > STOCK_COMPARE_EPSILON:
        db.session.execute(
            sa_update(Material)
            .where(Material.id == material.id)
            .values(stock=Material.stock + quantity_delta)
        )
        db.session.expire(material, ['stock'])
        # P1-7③（2026-09-25）：③流水 + ②库位账收敛到建账专用入口
        # apply_opening_balance；①总账仍由上面的 sa_update 自己改（建账语义：
        # ① 由调用方负责，入口绝不碰——否则与 Material.stock 双改、直接翻倍）。
        #
        # 落库口径逐条对齐旧实现（不是换皮）：
        #   - 流水 location：旧值恒为 `warehouse.name`（warehouse 为 None 时回退
        #     `opening.warehouse.name`，再没有则 ''）。入口传 warehouse 后由
        #     _stock_location_from_warehouse 解析出同样的名字；warehouse 为 None
        #     时这里把 opening.warehouse 顶上去，回退口径因此完全一致。
        #   - 库位键：旧值 `location or warehouse.name`，入口传 location 即可。
        #   - warehouse 为 None 时旧代码根本不写库位账（旧条件 `and warehouse`），
        #     故显式 sync_location=bool(warehouse) 保持该口径。
        #   - delta 的 EPSILON 门槛仍在最外层（小于 1e-6 的差额一笔账都不写），
        #     与旧实现的两处 `abs(quantity_delta) > STOCK_COMPARE_EPSILON` 一致。
        #
        # legacy 回填（老库位账缺行时先按旧期初数量补基线）是**准备动作**，
        # 必须发生在库位账写入之前，故保留在入口调用之前原样执行。
        #   顺序变化：旧实现是 ③ → 回填 → ②，现在是 回填 → ③+②。
        #   回填只动 LocationInventory、③只动 StockTransaction，两者无交互，安全。
        if location_management_enabled() and warehouse:
            effective_location = location or (warehouse.name or '').strip()
            if effective_location and quantity_delta < 0 and old_quantity > 0:
                legacy_row = LocationInventory.query.filter(
                    LocationInventory.material_id == material.id,
                    LocationInventory.location == effective_location,
                    LocationInventory.warehouse_id == warehouse.id,
                ).first()
                if not legacy_row:
                    ok_backfill, msg_backfill = add_location_inventory_atomic(
                        material.id, effective_location, old_quantity,
                        material_code_hint=material.code, warehouse_id=warehouse.id,
                    )
                    if not ok_backfill:
                        raise ValueError(msg_backfill)
        from services.warehouse_stock_service import apply_opening_balance
        ok_open, msg_open = apply_opening_balance(
            material,
            quantity_delta,
            warehouse=warehouse or (opening.warehouse if opening.warehouse_id else None),
            location=location or None,
            reference_id=opening.id, line=opening,
            remark=remark or '期初库存调整',
            sync_location=bool(warehouse),
            operator_id=operator_id,
        )
        if not ok_open:
            raise ValueError(msg_open)
    return opening, quantity_delta


def _reverse_opening_stock_line(line, reason='期初删除回冲'):
    """删除期初明细行前的库存回冲 + 流水清理（ARCH-OS-DOC-01 / BUG-2026-09-16-007）。

    期初建账时已经通过 _apply_opening_stock_balance 把 quantity 加进了
    Material.stock 并写了 StockTransaction。删除单据/明细行时必须原路减回，
    否则库存虚高、账实分裂——这是"允许同物料同仓多张单"后新增的销毁路径
    （改造前删除只是一条台账记录，现在每条记录都真实影响过总账）。

    BUG-2026-09-16-007 口径变更（用户明确要求"删除了就没有流水"）：
    旧行为是追加一条 quantity=-N 的回冲流水（remark=reason），删单后库存台账
    仍残留 +N/-N 两条记录、且单据编号 opening_stock-<id> 指向已物理删除的
    明细行（悬挂引用）。现改为**物理删除该明细行的全部库存流水**（建账 +N
    与历次编辑的差额流水一并移除），与入库单/出库单/调整单/售后出库单删除时
    同步清理自身流水的既有惯例一致（in_order.py / out_order.py /
    adjustment.py / after_sale_out.py 同口径）。库存余额照常回冲（Material.stock
    与库位账），只是流水不留痕。reason 参数保留仅兼容既有调用点与审计文案，
    流水本身不再落库；历史遗留的悬挂流水由启动期
    cleanup_dangling_opening_stock_transactions() 统一清理。

    返回 (ok, msg)：
      - (True, '')        回冲成功（或无差额，无需回冲）
      - (False, msg)      库位账回冲失败（如库位库存不足），调用方必须 rollback

    不在这里提交事务——由调用方统一 commit/rollback，保证"删单据 + 回冲
    + 清流水"是一个原子操作。
    """
    from services.warehouse_stock_service import _reverse_recorded_opening_stock
    return _reverse_recorded_opening_stock(line)


def _opening_stock_reverse_all_lines(doc):
    """回冲一张单据的全部明细行。返回 (ok, msg, reversed_count)。

    校验期间任一行失败立即返回，调用方 rollback 后整单不删——保证
    "要么整单连同库存一起消失，要么都保留"。
    """
    reversed_count = 0
    for line in list(doc.lines):
        ok, msg = _reverse_opening_stock_line(line, reason='期初单据删除回冲')
        if not ok:
            return False, msg, reversed_count
        reversed_count += 1
    return True, '', reversed_count


def _opening_stock_negative_hint(lines):
    """删除回冲后按仓库账提示，未知归属或查询失败时提示人工核对。"""
    hints = []
    unknown_hints = []
    unavailable_hints = []
    seen = set()
    balances = {}
    unavailable = set()
    for line in lines:
        material = line.material
        if not material:
            continue
        warehouse = line.warehouse
        warehouse_id = warehouse.id if warehouse else None
        key = (material.id, warehouse_id)
        if key in seen:
            continue
        seen.add(key)
        if warehouse_id is None:
            unknown_hints.append(
                f'删除后 {material.code} 的仓库归属未知，无法核验库存，请核对历史流水'
            )
            continue
        if warehouse_id not in balances:
            try:
                # 提示是附加查询；单仓查询失败只回滚保存点，不回滚已完成的回冲。
                with db.session.begin_nested():
                    balances[warehouse_id] = get_warehouse_stock_quantities(warehouse)
            except Exception as exc:
                balances[warehouse_id] = None
                try:
                    current_app.logger.warning('期初库存提示查询失败（仓库 ID=%s，错误类型=%s）',
                                       warehouse_id, type(exc).__name__)
                except Exception:
                    pass
        stock_map = balances[warehouse_id]
        if stock_map is None:
            if warehouse_id not in unavailable:
                unavailable_hints.append(f'删除后仓库 [{warehouse.name}] 的库存暂时无法核验，请稍后查询')
                unavailable.add(warehouse_id)
            continue
        quantity = stock_map.get(material.id, 0)
        if quantity < 0:
            hints.append(
                f'删除后 {material.code} 在仓库 [{warehouse.name}] 的已归属库存为 '
                f'{normalize_stock_quantity(quantity)}，请核对后续出库单据'
            )
    # 三个删除入口最多展示前三条，未知归属和核验失败必须优先显示。
    return unavailable_hints + unknown_hints + hints


def _opening_stock_saved_number(value):
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _opening_stock_preserve_validated_line(opening, item, *, guarded):
    """Apply server-owned historical amounts only to an authenticated line snapshot."""
    line_id = item.get('line_id')
    if line_id is None:
        return item
    if not guarded or opening is None or line_id != opening.id:
        raise ValueError('期初库存明细已变化，请刷新核对后重试')
    if (opening.quantity is None or _opening_stock_saved_number(opening.quantity) is None
            or any(value is not None and _opening_stock_saved_number(value) is None
                   for value in (opening.price, opening.amount))):
        raise ValueError('历史期初数量或金额无效，请先人工核对；本次未保存')
    shown_quantity = normalize_stock_quantity(opening.quantity or 0)
    shown_price = round_to_2_decimals(opening.price or 0)
    quantity_unchanged = item['_raw_quantity'] == shown_quantity
    price_unchanged = item['_raw_price'] == shown_price
    item = dict(item)
    if quantity_unchanged:
        item['quantity'] = opening.quantity
    if price_unchanged:
        item['price'] = opening.price
    item['amount'] = (opening.amount if quantity_unchanged and price_unchanged
                      and opening.amount is not None else
                      round_money_product(item['quantity'] or 0, item['price'] or 0))
    return item


def _opening_stock_normalize_items(items, Material, Warehouse, normalize_stock_quantity,
                                   parse_float_value, round_to_2_decimals):
    """校验并规整期初库存明细行（ARCH-OS-DOC-01，batch_save / save 共用）。

    返回 (normalized_items, error)；error 为 None 或 {'msg': str, 'code': int}。

    校验口径与改造前 batch_save 逐条一致（R6：不能因为重构而放松校验）：
      · 物料必填且存在；仓库必填、存在且未停用；
      · 同一张单内 (物料, 仓库) 不得重复（不同单据之间允许重复）；
      · 数量必填且不小于 0；单价不小于 0。
    只有 date 的解析从"必填回落到今天"改为"允许为空"——空值由调用方按
    单头日期补，这样"改单据日期"才能真正生效。
    """
    if not isinstance(items, list):
        return None, {'msg': '明细数据格式错误', 'code': 400}

    seen_keys = set()
    normalized_items = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            return None, {'msg': f'第 {index} 行明细格式错误', 'code': 400}
        material_id = item.get('material_id')
        try:
            material_id = int(material_id)
        except (TypeError, ValueError):
            return None, {'msg': f'第 {index} 行请选择物料', 'code': 400}
        warehouse_id = item.get('warehouse_id')
        try:
            warehouse_id = int(warehouse_id) if warehouse_id not in (None, '') else None
        except (TypeError, ValueError):
            warehouse_id = None
        if not warehouse_id:
            return None, {'msg': f'第 {index} 行请选择仓库', 'code': 400}
        dedup_key = (material_id, warehouse_id)
        if dedup_key in seen_keys:
            return None, {'msg': f'第 {index} 行物料+仓库重复，请合并后保存', 'code': 400}
        seen_keys.add(dedup_key)

        material = Material.query.filter_by(id=material_id).with_for_update().first()
        if not material:
            return None, {'msg': f'第 {index} 行物料不存在', 'code': 400}
        warehouse = Warehouse.query.filter_by(id=warehouse_id).with_for_update().first()
        if not warehouse:
            return None, {'msg': f'第 {index} 行仓库不存在', 'code': 400}
        if (warehouse.status or 'active') != 'active':
            return None, {'msg': f'第 {index} 行仓库 [{warehouse.name}] 已停用，禁止期初建账', 'code': 400}

        quantity = parse_float_value(item.get('quantity'), None)
        if quantity is not None:
            from services.device_quantities import check_device_quantity
            try:
                check_device_quantity(material, item.get('quantity'))
            except ValueError as error:
                return None, {'msg': f'第 {index} 行 {material.code}：{error}', 'code': 400}
        raw_price = item.get('price')
        price = (0 if raw_price is None or (isinstance(raw_price, str) and not raw_price.strip())
                 else parse_float_value(raw_price, None))
        if price is None:
            return None, {'msg': f'第 {index} 行单价无效，必须是大于等于0的有限数字', 'code': 400}
        if quantity is None:
            # BUG-2026-09-16-015：负数/非数字/空值都会走到这里（parse_float_value
            # 对非法值统一返回 default=None），提示需覆盖三种情况，不能只说"请输入"。
            raw_qty = item.get('quantity')
            if raw_qty is None or (isinstance(raw_qty, str) and not raw_qty.strip()):
                hint = '请输入数量'
            else:
                hint = f'数量 [{raw_qty}] 无效，必须是大于等于 0 的数字'
            return None, {'msg': f'第 {index} 行{hint}', 'code': 400}
        if price < 0:
            return None, {'msg': f'第 {index} 行单价不能小于 0', 'code': 400}

        line_id = item.get('line_id')
        if line_id is not None:
            if isinstance(line_id, bool) or not isinstance(line_id, (int, str)):
                return None, {'msg': f'第 {index} 行明细标识无效', 'code': 400}
            try:
                line_id = int(line_id)
            except (ValueError, TypeError):
                return None, {'msg': f'第 {index} 行明细标识无效', 'code': 400}
            if not 0 < line_id < 2**63:
                return None, {'msg': f'第 {index} 行明细标识超出范围', 'code': 400}

        raw_date = (item.get('date') or '').strip()
        item_date = None
        if raw_date:
            try:
                item_date = _parse_opening_stock_date(raw_date, strict=True)
            except ValueError as date_err:
                return None, {'msg': f'第 {index} 行{date_err}', 'code': 400}
            if is_future_date(item_date):
                return None, {'msg': f'第 {index} 行期初建账日期不能晚于今天', 'code': 400}
        try:
            normalized_items.append({
                'line_id': line_id,
                '_raw_quantity': quantity,
                '_raw_price': price,
                'material': material,
                'warehouse': warehouse,
                # 空表示"跟随单据头日期"，由调用方补；非空则用明细自带日期
                'date': item_date,
                # BUG-2026-08-16-002：期初库位（可选，空则以仓库名占位）
                'location': ((item.get('location') or '')).strip(),
                'quantity': normalize_stock_quantity(quantity),
                'price': round_to_2_decimals(price),
                'amount': round_money_product(normalize_stock_quantity(quantity), round_to_2_decimals(price)),
                'remark': ((item.get('remark') or '').strip() or None),
            })
        except (ArithmeticError, ValueError, OverflowError):
            return None, {'msg': f'第 {index} 行数量或金额超出可处理范围', 'code': 400}

    if not normalized_items:
        return None, {'msg': '请至少录入一行期初库存', 'code': 400}
    return normalized_items, None


def _opening_stock_progress_matrix(OpeningStock, db, warehouse_ids):
    """建账进度聚合：{(material_id): {warehouse_id: 累计期初数量}} 与 NULL 仓库行。

    P1-A 建账进度看板与它的 CSV 导出共用本函数——两处各自实现一遍 SUM 聚合
    与"0 算未建账"的判定，是典型的 R6 同根因漂移风险（改一处忘另一处，
    页面显示已建账、导出却说未建账）。口径只有一份，就在这里。

    口径（INVENTORY_TRUTH.md §2.1.2）：
    - 某 (物料, 仓库) 期初 = 该组合下**全部单据** quantity 之和（一次分组查询
      拿全量，避免逐物料 N+1）；
    - 合计为 0 视为未建账（录 0 与没录在库存上等价）；
    - warehouse_id 为 NULL 的历史行归入 None 键，不猜归属。

    返回 qty_map；调用方自行决定怎么展示/筛选。
    """
    agg_rows = (db.session.query(
        OpeningStock.material_id,
        OpeningStock.warehouse_id,
        db.func.coalesce(db.func.sum(OpeningStock.quantity), 0),
    ).group_by(OpeningStock.material_id, OpeningStock.warehouse_id).all())
    qty_map = {}
    for material_id, warehouse_id, qty in agg_rows:
        qty_map.setdefault(material_id, {})[warehouse_id] = float(qty or 0)
    return qty_map


def _opening_stock_progress_cells(qty_map, material_id, warehouse_ids):
    """把某物料的聚合结果摊成建账进度行数据（页面与导出共用的唯一判定处）。

    返回 (cells, built_count, orphan_quantity, has_orphan, is_gap)：
    - cells: 每个启用仓库一个格子 {'warehouse_id','quantity','built'}
    - built_count: 已建账的启用仓库数
    - orphan_*: warehouse_id 为 NULL 的历史行（不归属任何仓库）
    - is_gap: 完全未建账（一个已建账仓位都没有，含历史行也没有）
    """
    per_wh = qty_map.get(material_id, {})
    cells = []
    built_count = 0
    for wid in warehouse_ids:
        qty = per_wh.get(wid)
        # 0 视为未建账：录 0 与没录在库存上等价
        is_built = qty is not None and abs(qty) > 1e-9
        if is_built:
            built_count += 1
        cells.append({
            'warehouse_id': wid,
            'quantity': qty if qty is not None else 0,
            'built': is_built,
        })
    orphan = per_wh.get(None)
    has_orphan = orphan is not None and abs(orphan) > 1e-9
    is_gap = (built_count + (1 if has_orphan else 0)) == 0
    return cells, built_count, (orphan if has_orphan else None), has_orphan, is_gap


def _opening_stock_progress_unbuilt_clause(Material, OpeningStock, db, warehouse_ids):
    """构造“未建账（仅含缺口）”SQL 过滤条件，替代大列表 NOT IN 规避 SQLite 参数上限。"""
    wh_cond = (
        db.or_(OpeningStock.warehouse_id.in_(warehouse_ids), OpeningStock.warehouse_id.is_(None))
        if warehouse_ids else OpeningStock.warehouse_id.is_(None)
    )
    built_subq = (
        db.session.query(OpeningStock.material_id)
        .filter(wh_cond)
        .group_by(OpeningStock.material_id, OpeningStock.warehouse_id)
        .having(db.func.abs(db.func.coalesce(db.func.sum(OpeningStock.quantity), 0)) > 1e-9)
        .subquery()
    )
    return ~db.exists().where(built_subq.c.material_id == Material.id)
