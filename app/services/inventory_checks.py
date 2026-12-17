"""盘点明细、扫码批次及调整草稿。"""

from datetime import date, datetime

from flask import current_app
from flask_login import current_user
from sqlalchemy.orm import selectinload

from core.audit import get_request_ip
from core.settings import location_management_enabled
from db import db
from models import (
    AdjustmentOrder, AdjustmentOrderItem, InventoryCheck, InventoryCheckItem, InventoryCheckScan,
    InventoryCheckScanItem, Material, OperationLog,
)
from services.order_numbering import generate_order_no
from services.stock_primitives import _acquire_order_write_lock
from services.warehouse_scope import _warehouse_document_match_clause
from services.warehouse_validation import validate_inventory_warehouse
from utils import normalize_stock_quantity, round_to_2_decimals, STOCK_COMPARE_EPSILON


def _create_adjustment_drafts_from_check(check):
    """Create pending adjustment draft(s) from inventory check differences."""
    from services.stocktake import grouped_stocktake_counts, overlapping_stocktake_adjustment, stocktake_quantities

    existing = AdjustmentOrder.query.filter_by(source_type='check', source_id=check.id).filter(
        AdjustmentOrder.status.notin_(('cancelled', 'deleted'))).first()
    if existing:
        return None, '该盘点单已生成库存调整单，请勿重复生成'

    by_material = grouped_stocktake_counts(check)
    locations = location_management_enabled()
    grouped = {'surplus': [], 'loss': []}
    for material_id, (first, counted) in by_material.items():
        if not counted:
            continue
        areas = {(row.area or '').strip() for row in counted}
        book, total, net = stocktake_quantities(first, counted)
        code = first.material.code if first.material else str(material_id)
        if locations and len(areas) > 1:
            return None, '启用库位管理时，同一物料不能跨多个区域合并生成调整，请按单一库位分别盘点：' + code
        if abs(net) <= STOCK_COMPARE_EPSILON:
            continue
        if locations and not any(areas):
            return None, '启用库位管理后，盘点差异行必须填写库位/区域：' + code
        item = counted[0]
        if len(counted) > 1:
            reason = f'盘点差异：{len(counted)} 行实盘合计 {total}，账面 {book}，净调整 {net}'
        else:
            reason = item.reason or f'盘点差异：账面 {book}，实盘 {total}'
        grouped['surplus' if net > 0 else 'loss'].append((item, abs(net), reason))

    drafts = []
    materials_to_adjust = {item.material_id for rows in grouped.values() for item, _, _ in rows}
    if materials_to_adjust:
        warehouse, _ = validate_inventory_warehouse(check.warehouse)
        conflict = overlapping_stocktake_adjustment(check, materials_to_adjust, warehouse)
        if conflict:
            return None, f'同仓物料已有盘点差异关联 {conflict.adjustment_no}，请核对后重新盘点'
    for adjustment_type, rows in grouped.items():
        if not rows:
            continue
        order = AdjustmentOrder(
            adjustment_no=generate_order_no('ADJ'),
            date=date.today(),
            adjustment_type=adjustment_type,
            source_type='check',
            source_id=check.id,
            status='pending',
            operator_id=current_user.id if current_user.is_authenticated else None,
            # BUG-2026-08-02-013：盘点生成的调整草稿带上盘点仓库，保证 complete_adjustment 能按仓库同步库位库存
            warehouse=getattr(check, 'warehouse', None),
            remark=f'由盘点单 {check.check_no} 自动生成，请审核后提交'
        )
        db.session.add(order)
        db.session.flush()
        for item, qty, reason in rows:
            signed_qty = qty if adjustment_type == 'surplus' else -qty
            db.session.add(AdjustmentOrderItem(
                adjustment_order_id=order.id,
                material_id=item.material_id,
                quantity=signed_qty,
                unit_id=item.material.unit_id if item.material else None,
                location=(item.area or '').strip() or None,
                reason=reason
            ))
        drafts.append(order)
    return drafts, None


def _create_adjustment_drafts_from_check_scan(check):
    """Create pending adjustment draft(s) from mobile/native stocktake differences."""
    existing = (AdjustmentOrder.query.filter_by(source_type='check_scan', source_id=check.id)
                .filter(AdjustmentOrder.status.is_distinct_from('deleted')).first())
    if existing:
        return None, '该扫码盘点单已生成库存调整单，请勿重复生成'

    # INV-GUARD-001（BUG-2026-09-02-002）：跨盘点单重复盘点护栏。
    # 调整草稿 pending 期间不动库存，同仓库同物料被不同扫码盘点单重复
    # 盘点时，每次都基于同一账面值生成一张草稿，多张提交后库存被重复
    # 调整且全程无提示（静默双重计数）。此处拦截：同仓库同物料已有
    # 未提交的扫码盘点调整草稿时拒绝生成，提示先处理存量草稿。
    # 不误伤：不同物料 / 不同仓库 / 已提交草稿（库存已真实调整、账面
    # 已更新，再盘属合法二次盘点）均放行。历史无仓库字段的草稿按潜在
    # 冲突处理（宁拦不漏，处理方式为审核或删除存量草稿，成本低）。
    _guard_material_ids = [item.material_id for item in check.items if item.material_id]
    if _guard_material_ids:
        from services.stocktake import STOCKTAKE_SOURCES
        _pending_q = AdjustmentOrder.query.filter(
            AdjustmentOrder.source_type.in_(STOCKTAKE_SOURCES),
            AdjustmentOrder.status == 'pending',
            db.or_(AdjustmentOrder.source_type != 'check_scan',
                   AdjustmentOrder.source_id != check.id,
                   AdjustmentOrder.source_id.is_(None)),
        )
        if check.warehouse:
            _wh_obj, _ = validate_inventory_warehouse(check.warehouse)
            if _wh_obj is not None:
                _pending_q = _pending_q.filter(db.or_(
                    _warehouse_document_match_clause(AdjustmentOrder.warehouse, _wh_obj),
                    AdjustmentOrder.warehouse.is_(None),
                ))
            else:
                _pending_q = _pending_q.filter(db.or_(
                    AdjustmentOrder.warehouse == check.warehouse,
                    AdjustmentOrder.warehouse.is_(None),
                ))
        _pending_orders = _pending_q.all()
        if _pending_orders:
            _conflicts = (
                db.session.query(AdjustmentOrderItem.material_id, AdjustmentOrder.adjustment_no)
                .join(AdjustmentOrder, AdjustmentOrderItem.adjustment_order_id == AdjustmentOrder.id)
                .filter(
                    AdjustmentOrderItem.adjustment_order_id.in_([o.id for o in _pending_orders]),
                    AdjustmentOrderItem.material_id.in_(_guard_material_ids),
                )
                .all()
            )
            if _conflicts:
                _mat_codes = {
                    m.id: m.code
                    for m in Material.query.filter(Material.id.in_([c[0] for c in _conflicts])).all()
                }
                _detail = '、'.join(
                    f'{_mat_codes.get(mid, str(mid))}({no})'
                    for mid, no in _conflicts[:8]
                )
                return None, (
                    f'以下物料已有待审核的扫码盘点差异（库存调整草稿）：{_detail}。'
                    '请先在「库存调整」中审核或删除这些草稿后再盘点，否则库存会被重复调整'
                )

    # 盘点支持"物料+区域"分行：同一物料跨多行时按首次账面一次扣减，实盘合计后算净差。
    _net = {}
    for item in sorted(check.items, key=lambda row: row.id or 0):
        if not item.material_id:
            continue
        system_stock = normalize_stock_quantity(item.system_stock or 0)
        actual_stock = normalize_stock_quantity(item.actual_stock or 0)
        entry = _net.setdefault(item.material_id, {
            'system_stock': system_stock, 'actual_total': 0.0, 'areas': set(), 'item': item,
        })
        entry['actual_total'] = round_to_2_decimals(entry['actual_total'] + actual_stock)
        entry['areas'].add((item.area or '').strip() or '未分区')
    grouped = {'surplus': [], 'loss': []}
    for _material_id, _entry in _net.items():
        _net_diff = round_to_2_decimals(_entry['actual_total'] - _entry['system_stock'])
        if abs(_net_diff) <= STOCK_COMPARE_EPSILON:
            continue
        _direction = 'surplus' if _net_diff > 0 else 'loss'
        grouped[_direction].append((_entry['item'], abs(_net_diff), _material_id, _entry['areas'], _entry['system_stock'], _entry['actual_total']))

    drafts = []
    for adjustment_type, rows in grouped.items():
        if not rows:
            continue
        order = AdjustmentOrder(
            adjustment_no=generate_order_no('ADJ'),
            date=date.today(),
            adjustment_type=adjustment_type,
            source_type='check_scan',
            source_id=check.id,
            status='pending',
            operator_id=getattr(check, 'operator_id', None) or (current_user.id if current_user.is_authenticated else None),
            # BUG-2026-08-02-013：扫码盘点生成的调整草稿带上盘点仓库
            warehouse=getattr(check, 'warehouse', None),
            remark=f'由扫码盘点单 {check.check_no} 自动生成，请审核后提交'
        )
        db.session.add(order)
        db.session.flush()
        for item, qty, material_id, areas, book_stock, actual_total in rows:
            signed_qty = qty if adjustment_type == 'surplus' else -qty
            if len(areas) > 1:
                reason = f'扫码盘点差异（{len(areas)} 个区域），净调整 {signed_qty}'
            else:
                reason = '扫码盘点差异：账面 %s，实盘 %s' % (book_stock, actual_total)
            db.session.add(AdjustmentOrderItem(
                adjustment_order_id=order.id,
                material_id=material_id,
                quantity=signed_qty,
                unit_id=item.material.unit_id if item.material else None,
                location=(item.area or '').strip() or None,
                reason=reason
            ))
        drafts.append(order)
    return drafts, None


def _void_check_scan(check_id, *, actor):
    """作废扫码盘点单（INV-REVERT-001 / BUG-2026-09-02-003）。

    扫码盘点单创建即 completed 且此前无任何回退路径：扫错物料/数量/仓库
    后无法纠正，只能放任错误调整草稿被审核（库存错调），或在库存调整页
    删草稿（单据永远挂着 completed，审计无法区分哪次盘点被采纳）。

    作废语义（对齐 PC 盘点单 revert_check 的库存安全边界）：
    - 软标记 status='void' 留痕（不物理删除，保审计轨迹）；
    - 级联删除该单生成的未提交（pending）调整草稿及明细——草稿本就
      不动库存，删除即恢复原状，且 INV-GUARD-001 护栏随之解除，同物料
      可重新盘点；
    - 任一关联调整单已提交（completed，库存已真实变动）则拒绝作废，
      提示先反提交调整单，防止"账已调、单作废"的账实脱钩。

    actor 为执行作废的已认证用户。审计和批次回退随作废一起提交。

    返回 (check, deleted_draft_nos, error, error_code)：
    - 成功：check 为作废后的单据，deleted_draft_nos 为已删除草稿号；
    - 失败：error 为中文提示，error_code 由调用方映射 HTTP 状态码。
    """
    from services.document_stock_audit import snapshot_audit_row, stage_order_audit
    from services.stocktake import stocktake_adjustment_history

    locked, ok = _acquire_order_write_lock(
        InventoryCheckScan, check_id, 'completed',
        selectinload(InventoryCheckScan.items))
    if not ok:
        if locked is None:
            return None, None, '扫码盘点单不存在', 'not_found'
        return None, None, '只有已完成的扫码盘点单可以作废（可能已被作废）', 'invalid_status'
    check = locked

    linked_adjustments = AdjustmentOrder.query.filter_by(
        source_type='check_scan', source_id=check.id).all()
    completed_nos = [o.adjustment_no for o in linked_adjustments if o.status == 'completed']
    if completed_nos:
        db.session.rollback()
        return None, None, (
            '该盘点单生成的调整单已提交，不能直接作废：' + '、'.join(completed_nos)
            + '。请先在「库存调整」中反提交这些调整单，库存恢复后再作废重盘'
        ), 'adjustment_completed'

    deleted_draft_nos = []
    old_drafts = []
    old_batch_rows = []
    restored_batch_rows = []
    for order in linked_adjustments:
        if order.status == 'pending':
            old_drafts.append({**snapshot_audit_row(order),
                               'items': [snapshot_audit_row(item) for item in order.items]})
            if stocktake_adjustment_history(order.id):
                order.status = 'cancelled'
            else:
                for item in list(order.items):
                    db.session.delete(item)
                db.session.delete(order)
                deleted_draft_nos.append(order.adjustment_no)

    # INV-BATCH-001-E / BUG-2026-09-04-005：挂批次的扫码盘点作废需回退批次行。
    # 强制挂批次后 CS 的差异已直接 upsert 进批次 InventoryCheckItem，若只作废
    # CS 不改批次行，会出现：同(物料,区域)再扫被 _apply_scan_to_batch 以
    # "已盘"拒绝、且批次完成仍按脏行出调整草稿（账实双错）。
    # 作废语义（防误删他人成果）：
    # - 批次已完成 → 拒绝作废（差异已被 PC 采纳生成调整单，回退会造成
    #   "账已调、行已删"脱钩），提示先反提交批次生成的调整单；
    # - 批次仍 pending：本 CS 新建的批次行（reason 以「手机扫码盘点」开头，
    #   可能带行级差异原因，且 counted_by==本 CS 操作人）删除，解禁同物料重盘；
    #   PC 预置行被本 CS 补盘的（reason 非扫码标记且 counted_by==本 CS
    #   操作人）重置回"待盘"（actual_stock=system_stock、difference=0、
    #   counted_by/counted_at=NULL）；
    # - counted_by 已被他人（PC 行级确认/他人扫码）改写的行一律不动。
    if check.check_id is not None:
        # SQLite 已在本事务持有写锁。再次 BEGIN 会回滚刚才的草稿删除。
        batch = InventoryCheck.query.filter_by(id=check.check_id).with_for_update().populate_existing().first()
        if batch is not None and batch.status != 'pending':
            db.session.rollback()
            return None, None, (
                f'该扫码盘点已并入批次 {batch.check_no} 且批次已完成，不能作废；'
                '如需更正请先在电脑端反提交该批次生成的调整单'
            ), 'adjustment_completed'
        if batch is not None:
            batch_rows = InventoryCheckItem.query.filter_by(
                inventory_check_id=batch.id).all()
            by_id = {row.id: row for row in batch_rows}
            bound_ids = {
                row_id for (row_id,) in db.session.query(InventoryCheckScanItem.batch_item_id)
                .join(InventoryCheckScan, InventoryCheckScan.id == InventoryCheckScanItem.check_scan_id)
                .join(InventoryCheckItem, InventoryCheckItem.id == InventoryCheckScanItem.batch_item_id)
                .filter(
                    InventoryCheckItem.inventory_check_id == batch.id,
                    InventoryCheckScan.status != 'void',
                )
            }
            scan_operator = check.operator_id
            for scan_item in check.items:
                if not scan_item.material_id:
                    continue
                if scan_item.created_batch_item is not None:
                    row = by_id.get(scan_item.batch_item_id)
                    scan_created = scan_item.created_batch_item
                else:
                    # 旧扫码没有行引用。多条候选时不能推断该撤销哪张盘点纸。
                    candidates = [r for r in batch_rows if r.material_id == scan_item.material_id
                                  and (r.area or '').strip() == (scan_item.area or '').strip()
                                  and r.counted_by == scan_operator and r.id not in bound_ids]
                    if len(candidates) > 1:
                        db.session.rollback()
                        return None, None, '历史扫码对应多条盘点明细，请在电脑端核对后更正', 'ambiguous_batch_item'
                    row = candidates[0] if candidates else None
                    scan_created = row is not None and str(row.reason or '').startswith('手机扫码盘点')
                if row is None:
                    scan_item.batch_item_id = None
                    continue
                # FEATURE-2026-09-05-004：手机端可填行级差异原因，扫码新建行
                # reason 形如「手机扫码盘点：破损2件」——此处改用前缀判定识别
                # 本 CS 新建行（原精确相等判定会因带了原因而误判为 PC 预置行、
                # 只重置不删除，撤销后留下孤儿未盘行）。
                if scan_created and row.counted_by is not None and row.counted_by == scan_operator:
                    old_batch_rows.append(snapshot_audit_row(row))
                    scan_item.batch_item_id = None
                    db.session.delete(row)
                elif not scan_created and row.counted_by == scan_operator and row.counted_at is not None:
                    old_batch_rows.append(snapshot_audit_row(row))
                    row.actual_stock = normalize_stock_quantity(row.system_stock)
                    row.difference = 0.0
                    row.counted_by = None
                    row.counted_at = None
                    if str(row.reason or '').startswith('手机扫码盘点'):
                        row.reason = ''
                    scan_item.batch_item_id = None
                    restored_batch_rows.append(snapshot_audit_row(row))
            # 批次被本 CS 清空时撤销首次冻结时点，批次回到初始"待冻结"空态
            if InventoryCheckItem.query.filter_by(
                    inventory_check_id=batch.id).count() == 0:
                batch.frozen_at = None

    old = {'status': check.status, 'batch_id': check.check_id,
           'batch_items': old_batch_rows, 'adjustments': old_drafts}
    check.status = 'void'
    content = (
        f'扫码盘点单：{check.check_no}，作废并删除未提交调整草稿：'
        f'{"、".join(deleted_draft_nos) if deleted_draft_nos else "无"}'
    )
    try:
        stage_order_audit(
            'void_check_scan', check, old=old,
            new={'status': check.status, 'batch_id': check.check_id, 'batch_items': restored_batch_rows,
                 'deleted_adjustment_nos': deleted_draft_nos},
            actor=actor, target_name=check.check_no, reason='作废扫码盘点',
        )
        db.session.add(OperationLog(
            user_id=actor.id,
            operation_type='作废扫码盘点',
            operation_content=content,
            target_type='inventory_check_scan',
            target_id=check.id,
            ip_address=get_request_ip(),
        ))
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception('扫码盘点作废及审计保存失败')
        return None, None, '扫码盘点作废失败，请稍后重试', 'save_failed'
    return check, deleted_draft_nos, None, None


def _find_active_check_batch(warehouse_name):
    """查找指定仓库的活动盘点批次（status='pending' 的 PC 盘点单）。

    INV-BATCH-001-C：扫码盘点挂钩批次。同仓库多个 pending 批次并存时
    取最新创建的一个（扫码总是落入当前正在进行的盘点活动）。
    """
    if not warehouse_name:
        return None
    return (InventoryCheck.query
            .filter_by(warehouse=warehouse_name, status='pending')
            .order_by(InventoryCheck.id.desc())
            .first())


def _list_pending_check_orders(warehouse=None):
    """列出可供手机端盘点的进行中盘点单（status='pending'）。

    INV-BATCH-001-E（移动盘点强制选单）：手机扫码/手工盘点必须先选择
    PC 端已建好的盘点单，结果统一挂到该单、由 PC「完成盘点」统一生成
    调整草稿。此 helper 供 Android（GET /api/stocktake/check_orders）与
    H5（GET /mobile/api/check_orders）两个列表接口共用。
    """
    query = InventoryCheck.query.options(selectinload(InventoryCheck.items)).filter_by(status='pending')
    if warehouse:
        wh_obj, _ = validate_inventory_warehouse(warehouse)
        if wh_obj is not None:
            query = query.filter(_warehouse_document_match_clause(InventoryCheck.warehouse, wh_obj))
        else:
            query = query.filter_by(warehouse=warehouse)
    orders = query.order_by(InventoryCheck.id.desc()).all()
    result = []
    for order in orders:
        result.append({
            'id': order.id,
            'check_no': order.check_no,
            'warehouse': order.warehouse,
            'date': order.date.isoformat() if order.date else '',
            'remark': order.remark or '',
            'frozen_at': order.frozen_at.isoformat() if order.frozen_at else '',
            'item_count': len(order.items),
            # FEATURE-2026-09-05-003：已盘行数沿用实盘判定，供 H5/Android
            # 选单下拉里直接展示「已盘 X/Y」进度
            'counted_count': sum(1 for it in order.items
                                 if it.material_id and it.has_actual_count),
        })
    return result


def _apply_scan_to_batch(batch, check_scan, warehouse_stock_map, operator_id=None, reason='', allow_supplement=False):
    """在调用方持有的批次写锁内记录每份实盘，返回校验错误或 None。"""
    now = datetime.now()
    existing = {}
    waiting = {}
    frozen = {}
    for item in sorted(batch.items, key=lambda row: row.id):
        frozen.setdefault(item.material_id, item.system_stock)
        key = (item.material_id, (item.area or '').strip())
        existing[key] = item
        if (item.counted_at is None and item.counted_by is None
                and (not allow_supplement or item.actual_stock == item.system_stock)):
            waiting.setdefault(key, []).append(item)
    allow_supplement = allow_supplement and not location_management_enabled()
    for scan_item in check_scan.items:
        if not scan_item.material_id:
            continue
        area = (scan_item.area or '').strip()
        key = (scan_item.material_id, area)
        slots = waiting.get(key)
        row = slots.pop(0) if slots else None
        previous = existing.get(key)
        if row is None and previous is not None and (area or not allow_supplement):
            who = previous.counted_by_user.username if previous.counted_by_user else '他人'
            when = previous.counted_at.strftime('%m-%d %H:%M') if previous.counted_at else '此前'
            code = scan_item.material.code if scan_item.material else str(scan_item.material_id)
            area_tip = f'（区域 {area}）' if area else ''
            return (
                f'物料 {code}{area_tip} 已由 {who} 于 {when} 盘点（批次 {batch.check_no}），'
                '如需修改请到 PC 端盘点单中更正'
            )
        scan_item.created_batch_item = row is None
        if row is not None:
            row.actual_stock = normalize_stock_quantity(scan_item.actual_stock or 0)
            row.difference = round_to_2_decimals(row.actual_stock - row.system_stock)
            row.counted_by = operator_id
            row.counted_at = now
            # FEATURE-2026-09-05-004：行级差异原因（手机端可选填），空值不覆盖
            # PC 端已填的原因
            if reason:
                row.reason = reason
        else:
            system_stock = normalize_stock_quantity(warehouse_stock_map.get(scan_item.material_id) or 0)
            if not area:
                system_stock = frozen.setdefault(scan_item.material_id, system_stock)
            actual = normalize_stock_quantity(scan_item.actual_stock or 0)
            # 新建行保留「手机扫码盘点」哨兵前缀（_void_check_scan 据此识别本
            # 次扫码新建行并在撤销时整行删除），行级原因以「：」形式追加
            row = InventoryCheckItem(
                inventory_check_id=batch.id,
                material_id=scan_item.material_id,
                area=area,
                system_stock=system_stock,
                actual_stock=actual,
                difference=round_to_2_decimals(actual - system_stock),
                reason=('手机扫码盘点：' + reason if reason else '手机扫码盘点'),
                counted_by=operator_id,
                counted_at=now,
            )
            db.session.add(row)
        scan_item.batch_item = row
        existing[(scan_item.material_id, area)] = row
    # 空批次（建单后未存明细）直接开扫时，以首次写入时点为冻结时点
    if batch.frozen_at is None:
        batch.frozen_at = now
    return None
