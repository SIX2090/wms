"""AI-R11 到货、短交、超收及供应商跟进查询。"""
from ai.documents.delivery_queries import _ai_query_open_purchase_orders_for_delivery, _ai_query_purchase_order_by_no
from flask_login import current_user
from sqlalchemy.orm import joinedload, selectinload

from db import db
from models import Material, PurchaseOrder, PurchaseOrderItem, Supplier
from models.ai import AIDocumentJob
from services.purchase_execution import (
    _purchase_completed_receipts_subquery,
    _purchase_pending_draft_receipts_subquery,
)
from services.purchase_monitor import purchase_order_overdue_filter
from utils import STOCK_COMPARE_EPSILON, normalize_stock_quantity, round_to_2_decimals
from datetime import date, timedelta
from flask import url_for
from sqlalchemy import func


def _ai_pf_arrival_queue(*, delayed, offset, limit):
    """AI-R11 按未收齐的行划分交期，单据分页和助手共用实收口径。"""
    from datetime import date
    from ai.read_queries import pending_purchase_lines

    today = date.today()
    base, due = pending_purchase_lines()
    query = base.filter(due < today if delayed else due >= today)
    earliest = db.func.min(due)
    orders = query.with_entities(PurchaseOrder.id, earliest).group_by(PurchaseOrder.id)
    count = orders.count()
    page = orders.order_by(earliest, PurchaseOrder.id).offset(offset).limit(limit).all()
    if not page:
        return count, []
    grouped = {}
    for line, order, pending in (query.filter(PurchaseOrder.id.in_([oid for oid, _ in page]))
                                 .options(joinedload(PurchaseOrder.supplier),
                                          joinedload(PurchaseOrderItem.material).joinedload(Material.unit)).all()):
        _, quantities = grouped.setdefault(order.id, (order, {}))
        material = line.material
        unit = material.unit.name if material and material.unit else '未填单位'
        pair = quantities.setdefault(unit, [0, 0])
        pair[0] += pending
        pair[1] += max((line.quantity or 0) - (line.received_quantity or 0), 0)
    items = []
    for oid, expected in page:
        order, quantities = grouped[oid]
        days = (expected - today).days
        timing = f'已延期 {-days} 天' if delayed else ('今天到期' if days == 0 else f'{days} 天后')
        detail = '，'.join(f'{unit}：待收 {normalize_stock_quantity(round(qty, 4))}，可再下推 {normalize_stock_quantity(round(push, 4))}'
                          for unit, (qty, push) in quantities.items())
        extra = {'status': order.status, 'expected_date': expected.isoformat()}
        if delayed:
            extra['delayed_days'] = -days
        if len(quantities) == 1:
            qty, push = next(iter(quantities.values()))
            extra.update(pending_receipt_qty=round(qty, 4), remaining_to_push_qty=round(push, 4))
        items.append({
            'id': oid, 'title': order.order_no or f'采购单#{oid}',
            'subtitle': (order.supplier.name if order.supplier else '') or '无供应商',
            'detail': f'最早应到 {expected}（{timing}） · {detail}',
            'jump_url': f'/purchase_order/{oid}',
            'metric_scope': '只统计此交期范围的待收行，草稿不算实收，可再下推量扣草稿占用',
            'extra': extra,
        })
    return count, items


def _ai_pf_query_pending_arrival(*, offset=0, limit=5):
    return _ai_pf_arrival_queue(delayed=False, offset=offset, limit=limit)


def _ai_pf_query_delayed_arrival(*, offset=0, limit=5):
    return _ai_pf_arrival_queue(delayed=True, offset=offset, limit=limit)


def _purchase_item_short_delivery_basis(po, item, effective_received, today):
    """判定采购明细是否具备“供应商短交”业务依据（AUD-009a）。

    正常未逾期且未结案的分批到货仅属于待收，不得报为供应商短交；
    须有逾期未齐或已结案/完成仍少收等业务依据才认定为短交。
    返回 (shortage_qty, basis_text) 或 (0.0, None)。
    """
    if po is None or item is None:
        return 0.0, None
    order_qty = round_to_2_decimals(item.quantity or 0)
    shortage = round_to_2_decimals(order_qty - round_to_2_decimals(effective_received or 0))
    if shortage <= STOCK_COMPARE_EPSILON:
        return 0.0, None
    status = (po.status or '').strip()
    due = item.confirmed_receipt_date or po.expected_date
    if status in ('pending', 'partial') and due and due < today:
        delayed_days = (today - due).days
        return shortage, f'已逾期 {delayed_days} 天'
    if status == 'closed':
        return shortage, '订单已关闭但未收齐'
    if status == 'completed':
        return shortage, '订单已完成但实收不足'
    return 0.0, None


def _purchase_item_effective_received_map(order_ids):
    """按采购订单集合批量计算每条采购明细的有效实收量（排除待完成草稿占用）。"""
    ids = list({oid for oid in (order_ids or []) if oid})
    if not ids:
        return {}
    receipts = _purchase_completed_receipts_subquery(order_ids=ids)
    drafts = _purchase_pending_draft_receipts_subquery(order_ids=ids)
    rows = db.session.query(
        PurchaseOrderItem.id,
        PurchaseOrderItem.received_quantity,
        receipts.c.received_quantity,
        drafts.c.draft_quantity,
    ).outerjoin(
        receipts, receipts.c.item_id == PurchaseOrderItem.id
    ).outerjoin(
        drafts, drafts.c.item_id == PurchaseOrderItem.id
    ).filter(
        PurchaseOrderItem.purchase_order_id.in_(ids)
    ).all()
    result = {}
    for item_id, reserved_raw, completed_raw, draft_raw in rows:
        reserved = round_to_2_decimals(reserved_raw or 0)
        completed = round_to_2_decimals(completed_raw or 0)
        draft = round_to_2_decimals(draft_raw or 0)
        net_without_draft = round_to_2_decimals(max(reserved - draft, 0))
        result[item_id] = round_to_2_decimals(max(completed, net_without_draft))
    return result


def _ai_pf_query_short_delivery(*, offset=0, limit=5):
    """AI-R11 短交（AUD-009a）：仅认定具备逾期或结案少收等业务依据的短交明细。返回 (count, list[dict])。"""
    try:
        from datetime import date as _date
        today = _date.today()
        candidate_orders = (
            PurchaseOrder.query.options(selectinload(PurchaseOrder.items).joinedload(PurchaseOrderItem.material))
            .filter(
                db.or_(
                    purchase_order_overdue_filter(today),
                    PurchaseOrder.status.in_(['closed', 'completed']),
                )
            )
            .order_by(PurchaseOrder.id.desc(), PurchaseOrder.id.desc())
            .all()
        )
        receipts = _purchase_completed_receipts_subquery(order_ids=[o.id for o in candidate_orders], deduct_returns=True)
        received = {item_id: (net, terminated) for item_id, net, terminated in db.session.query(
            receipts.c.item_id, receipts.c.received_quantity, receipts.c.terminated_quantity)}
        matched = []
        for po in candidate_orders:
            for it in (po.items or []):
                eff_received, terminated = received.get(it.id, (0, 0))
                shortage, basis = _purchase_item_short_delivery_basis(po, it, eff_received + terminated, today)
                if basis:
                    matched.append((po, it, eff_received, shortage, basis))
        count = len(matched)
        items = []
        for po, it, eff_received, shortage, basis in matched[offset:offset + limit]:
            material = it.material
            items.append({
                'id': it.id,
                'title': f'{po.order_no if po else ""} - {(material.code if material else "")}',
                'subtitle': (material.name if material else '') or '未知物料',
                'detail': f'订购 {it.quantity or 0}，实收 {eff_received}，短交 {shortage}（{basis}）',
                'jump_url': f'/purchase_order/{po.id}' if po else '/purchase_order',
                'metric_scope': '已逾期未收齐或已结案、完成仍少收，终止补货不再计入短交',
                'extra': {
                    'quantity': it.quantity or 0,
                    'received': eff_received,
                    'shortage': shortage,
                    'basis': basis,
                },
            })
        return count, items
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError('工作台查询失败') from exc


def _ai_pf_query_over_receive(*, offset=0, limit=5):
    """AI-R11 超收（D-03）：按已完成有效实收量 > 订购量判定，避免将未完成草稿占用误报为已到超收。"""
    try:
        candidate_items = (
            PurchaseOrderItem.query.options(
                joinedload(PurchaseOrderItem.purchase_order),
                joinedload(PurchaseOrderItem.material),
            )
            .filter(PurchaseOrderItem.received_quantity > PurchaseOrderItem.quantity)
            .order_by(PurchaseOrderItem.id.desc(), PurchaseOrderItem.id.desc())
            .all()
        )
        effective_map = _purchase_item_effective_received_map([
            it.purchase_order_id for it in candidate_items if it.purchase_order_id
        ])
        matched = []
        for it in candidate_items:
            order_qty = round_to_2_decimals(it.quantity or 0)
            eff_received = effective_map.get(it.id, round_to_2_decimals(it.received_quantity or 0))
            over = round_to_2_decimals(eff_received - order_qty)
            if over > STOCK_COMPARE_EPSILON:
                matched.append((it, order_qty, eff_received, over))
        count = len(matched)
        items = []
        for it, order_qty, eff_received, over in matched[offset:offset + limit]:
            po = it.purchase_order
            material = it.material
            items.append({
                'id': it.id,
                'title': f'{po.order_no if po else ""} - {(material.code if material else "")}',
                'subtitle': (material.name if material else '') or '未知物料',
                'detail': f'订购 {order_qty}，实收 {eff_received}，超收 {over}',
                'jump_url': f'/purchase_order/{po.id}' if po else '/purchase_order',
                'metric_scope': '已完成实收数量 > 订购数量(completed_qty>quantity)',
                'extra': {'quantity': order_qty, 'received': eff_received, 'over': over},
            })
        return count, items
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError('工作台查询失败') from exc


def _ai_pf_query_unlinked_notices(*, offset=0, limit=5):
    """AI-R11 未关联通知：AIDocumentJob 含送货通知但 source_purchase_order_id 为空。返回 (count, list[dict])。"""
    try:
        from datetime import date as _date, timedelta as _timedelta
        since = _date.today() - _timedelta(days=7)
        notice_type_cond = db.or_(
            AIDocumentJob.document_type.in_(['in_order', 'delivery_note', 'purchase_in']),
            AIDocumentJob.document_type.like('%送货%'),
        )
        query = AIDocumentJob.query
        if current_user.role != 'admin':
            query = query.filter_by(user_id=current_user.id)
        query = query.filter(
            AIDocumentJob.source_purchase_order_id.is_(None),
            notice_type_cond,
            AIDocumentJob.created_at >= since,
        )
        count = query.count()
        records = (
            query.order_by(AIDocumentJob.created_at.desc(), AIDocumentJob.id.desc())
            .offset(offset).limit(limit)
            .all()
        )
        items = []
        for j in records:
            items.append({
                'id': j.id,
                'title': f'通知#{j.id}',
                'subtitle': j.supplier or '未知供应商',
                'detail': f'{j.document_type or "送货通知"} · {(j.source_text_summary or "")[:30]}',
                'jump_url': f'/ai/document_jobs/{j.id}',
                'metric_scope': 'AIDocumentJob 含送货通知但 source_purchase_order_id 为空',
                'extra': {'status': j.status, 'created_at': j.created_at.isoformat() if j.created_at else ''},
            })
        return count, items
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError('工作台查询失败') from exc


def _ai_pf_query_supplier_followup_list():
    """AI-R11 供应商跟进清单：按供应商归组的待跟进订单汇总。返回 list[dict]。"""
    try:
        from datetime import date as _date
        today = _date.today()
        from ai.read_queries import pending_purchase_lines
        base, due = pending_purchase_lines()
        supplier_map = {}
        for line, order, pending in base.filter(due.isnot(None)):
            info = supplier_map.setdefault(order.supplier_id or 0, {'upcoming': set(), 'late': set(), 'short': 0})
            expected = line.confirmed_receipt_date or order.expected_date
            if expected < today:
                info['late'].add(order.id)
                _, basis = _purchase_item_short_delivery_basis(order, line, line.quantity - pending, today)
                if basis:
                    info['short'] += 1
            else:
                info['upcoming'].add(order.id)
        names = dict(db.session.query(Supplier.id, Supplier.name).filter(Supplier.id.in_(supplier_map)).all())
        result = []
        for sid, info in supplier_map.items():
            pending = len(info['upcoming'])
            delayed = len(info['late'])
            short = info['short']
            info['supplier_name'] = names.get(sid) or f'供应商#{sid}'
            # 生成催交话术建议（不自动发送）
            if delayed > 0:
                suggestion = f'{info["supplier_name"]} 有 {delayed} 张延期订单，建议优先催交。'
            elif short > 0:
                suggestion = f'{info["supplier_name"]} 有 {short} 条短交明细，建议跟进补货。'
            elif pending > 0:
                suggestion = f'{info["supplier_name"]} 有 {pending} 张待到订单，建议确认到货时间。'
            else:
                suggestion = f'{info["supplier_name"]} 暂无待跟进事项。'
            result.append({
                'supplier_id': sid,
                'supplier_name': info['supplier_name'],
                'pending_count': pending,
                'delayed_count': delayed,
                'short_delivery_count': short,
                'followup_suggestion': suggestion,
                'needs_manual_confirmation': True,  # 对外沟通必须人工确认
                'jump_url': f'/purchase_order?supplier_id={sid}',
            })
        # 按延期数+短交数降序排序
        result.sort(key=lambda x: (-(x['delayed_count'] + x['short_delivery_count']), x['supplier_name']))
        return result
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError('工作台查询失败') from exc


def _ai_pf_query_multi_order_candidates(*, offset=0, limit=5):
    """AI-R11 多订单候选：AI-R06 delivery_match 多候选未自动选单。

    从最近 7 天 AIDocumentJob 中查 delivery_match 含多候选的记录。
    返回 (count, list[dict])。
    """
    try:
        from datetime import date as _date, timedelta as _timedelta
        since = _date.today() - _timedelta(days=7)
        from ai.documents.delivery_matcher import DeliveryMatchInput, DeliveryMaterialLine, match_delivery
        query = AIDocumentJob.query.options(selectinload(AIDocumentJob.items)).filter(
            AIDocumentJob.status.in_(('recognized', 'pending_confirmation')),
            AIDocumentJob.source_purchase_order_id.is_(None),
            AIDocumentJob.created_at >= since,
            db.or_(AIDocumentJob.document_type.in_(['in_order', 'delivery_note', 'purchase_in']),
                   AIDocumentJob.document_type.like('%送货%')),
        )
        if current_user.role != 'admin':
            query = query.filter_by(user_id=current_user.id)
        # 供应商非空不能证明有多个候选。按当前开放采购单重算，已关联通知不再参与。
        records = []
        count = 0
        for job in query.order_by(AIDocumentJob.created_at.desc(), AIDocumentJob.id.desc()):
            lines = tuple(DeliveryMaterialLine(code=row.code or '', name=row.name or '',
                                               spec=row.spec or '', quantity=float(row.quantity or 0))
                          for row in job.items)
            if not lines:
                continue
            result = match_delivery(
                DeliveryMatchInput(supplier_name=job.supplier or '', purchase_order_no=job.order_no or '',
                                   expected_date='', lines=lines, source_text=job.source_text_summary or '',
                                   is_delivery_notice=True),
                query_open_purchase_orders=_ai_query_open_purchase_orders_for_delivery,
                query_purchase_order_by_no=_ai_query_purchase_order_by_no,
            )
            if len(result.candidates) > 1 and not result.auto_selected:
                count += 1
                if offset < count <= offset + limit:
                    records.append(job)
        items = []
        for j in records:
            items.append({
                'id': j.id,
                'title': f'文档#{j.id}',
                'subtitle': j.supplier or '未知供应商',
                'detail': f'{j.document_type or "未知类型"} · 待人工关联订单',
                'jump_url': f'/ai/document_jobs/{j.id}',
                'metric_scope': 'AI-R06 delivery_match 多候选未自动选单',
                'extra': {'status': j.status, 'created_at': j.created_at.isoformat() if j.created_at else ''},
            })
        return count, items
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError('工作台查询失败') from exc


def _ai_purchase_price_risk_cards(limit=5):
    recent_orders = (
        PurchaseOrder.query.options(
            joinedload(PurchaseOrder.supplier),
            selectinload(PurchaseOrder.items).joinedload(PurchaseOrderItem.material),
        )
        .filter(PurchaseOrder.status.in_(('pending', 'partial', 'completed')))
        .order_by(PurchaseOrder.date.desc(), PurchaseOrder.id.desc())
        .limit(80)
        .all()
    )
    latest_by_material = {}
    history_by_material = {}
    for order in recent_orders:
        for item in order.items or []:
            if not item.material_id or not item.price:
                continue
            history_by_material.setdefault(item.material_id, []).append((order, item))
            if item.material_id not in latest_by_material:
                latest_by_material[item.material_id] = (order, item)

    cards = []
    for material_id, (latest_order, latest_item) in latest_by_material.items():
        history = history_by_material.get(material_id) or []
        older_prices = [item.price for order, item in history[1:] if item.price and item.price > 0]
        if len(older_prices) < 2:
            continue
        avg_price = sum(older_prices) / len(older_prices)
        if avg_price <= 0:
            continue
        increase_pct = (latest_item.price - avg_price) / avg_price * 100
        if increase_pct < 20:
            continue
        material = latest_item.material
        cards.append({
            'title': f'采购价异常 {material.code if material else material_id} {material.name if material else ""}',
            'meta': f'最新价 {latest_item.price:.4f}，近单均价 {avg_price:.4f}，上涨 {increase_pct:.0f}%；供应商 {latest_order.supplier.name if latest_order.supplier else "-"}。',
            'url': url_for('purchase_order_detail', id=latest_order.id),
            'increase_pct': increase_pct,
        })
    cards.sort(key=lambda row: row.get('increase_pct', 0), reverse=True)
    for row in cards:
        row.pop('increase_pct', None)
    return cards[:limit]


def _ai_top_supplier_by_recent_purchase(days=180):
    cutoff = date.today() - timedelta(days=max(1, int(days or 180)))
    row = db.session.query(
        Supplier.id,
        func.coalesce(func.sum(PurchaseOrder.total_amount), 0).label('amount'),
    ).join(PurchaseOrder, PurchaseOrder.supplier_id == Supplier.id).filter(
        PurchaseOrder.date >= cutoff,
    ).group_by(Supplier.id).order_by(func.coalesce(func.sum(PurchaseOrder.total_amount), 0).desc()).first()
    return db.session.get(Supplier, row.id) if row else None
