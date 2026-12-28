"""销售出库与发退数量校验。原调用方掌握事务和权限。"""

import re
from datetime import date

from flask_login import current_user
from sqlalchemy import func, update as sa_update

from core.settings import sales_outbound_requires_order
from db import db
from models import Customer, DocumentPushLine, Material, OutOrder, OutOrderItem, SalesOrder, SalesOrderItem
from services.document_detail import (
    _sales_returned_quantity_by_source_item, find_pending_sales_outbound_by_source_line,
)
from services.document_line_values import resolve_item_contract
from services.incoming_links import _outbound_open_url
from services.order_numbering import generate_order_no
from services.sales_fulfillment import recalculate_sales_order
from utils import format_quantity, recalculate_order_total, round_money_product, STOCK_COMPARE_EPSILON


def _delivery_customer_references(orders):
    # 同名客户按销售来源核对；无来源只认唯一同名档案，避免取错联系方式。
    customers = {}
    for customer in Customer.query.filter(Customer.name.in_({o.customer for o in orders if o.customer})):
        customers.setdefault(customer.name, {})[customer.id] = customer
    references = {}
    for order in orders:
        candidates = customers.get(order.customer, {})
        if not candidates:
            continue
        sources = [order.source_sales_order] if order.source_sales_order else []
        sources.extend(item.source_sales_order_item.sales_order for item in order.items
                       if item.source_sales_order_item and item.source_sales_order_item.sales_order)
        customer_ids = {source.customer_id for source in sources} or set(candidates)
        if len(customer_ids) != 1:
            continue
        customer = candidates.get(next(iter(customer_ids)))
        if customer:
            references[order.id] = {
                'destination': customer.address or '',
                'contact_hint': ' · '.join(v for v in (customer.contact, customer.phone) if v),
            }
    return references


def sync_sales_order_shipment(outbound, quantity_sign=1):
    from services.document_return_guard import is_detached_sales_copy
    if quantity_sign < 0 and is_detached_sales_copy(outbound):
        return None  # 反提交前已核对：其他已完成出库单能证明现有已发数。
    # 优先使用外键关联，兜底 purpose 字符串解析
    order = None
    if outbound.source_sales_order_id:
        order = SalesOrder.query.get(outbound.source_sales_order_id)
    if not order:
        source_match = re.search(r'来源销售订单\s+([^\s]+)', outbound.purpose or '')
        if source_match:
            order = SalesOrder.query.filter_by(order_no=source_match.group(1)).first()
    if not order and not any(item.source_sales_order_item_id for item in outbound.items):
        return None
    # SALES-AUDIT-001 防御纵深：已取消或已结案的销售订单禁止正向回写发货进度，
    # 防止 cancelled/closed 订单通过完成出库草稿被静默复活或绕过结案继续发货。
    if order and order.status == 'cancelled':
        return None
    if order and quantity_sign > 0 and (order.status == 'closed' or getattr(order, 'shipment_status', None) == 'closed'):
        return None
    items_by_material = {}
    if order:
        for item in order.items:
            items_by_material.setdefault(item.material_id, []).append(item)
    affected_orders = {}
    for outbound_item in outbound.items:
        sales_item = None
        if outbound_item.source_sales_order_item_id:
            candidate = db.session.get(SalesOrderItem, outbound_item.source_sales_order_item_id)
            if candidate and candidate.material_id == outbound_item.material_id and (not order or candidate.sales_order_id == order.id):
                sales_item = candidate
        if sales_item is None:
            candidates = items_by_material.get(outbound_item.material_id, [])
            # Legacy rows without a source line are safe only when the
            # material identifies one and only one sales order line.
            if len(candidates) == 1:
                sales_item = candidates[0]
        if not sales_item:
            continue
        # PC-P0-05：多单选单出库表头 order 为 None，逐行必须检查来源销售订单未取消且正向发货未结案
        if sales_item.sales_order and sales_item.sales_order.status == 'cancelled':
            continue
        if (sales_item.sales_order and quantity_sign > 0
                and (sales_item.sales_order.status == 'closed' or getattr(sales_item.sales_order, 'shipment_status', None) == 'closed')):
            continue
        # SALES-AUDIT-004 / PC-P1-03（2026-11-26 拍板）：全方言（含 SQLite）统一使用可移植
        # CASE + COALESCE 原子回写 shipped_quantity，防止历史 NULL 传播或方言差异。
        from sqlalchemy import case as sa_case
        delta = quantity_sign * (outbound_item.quantity or 0)
        next_shipped = func.coalesce(SalesOrderItem.shipped_quantity, 0) + delta
        shipped_expr = sa_case((next_shipped > 0, next_shipped), else_=0)
        statement = sa_update(SalesOrderItem).where(SalesOrderItem.id == sales_item.id)
        if delta > 0:
            statement = statement.where(next_shipped <= SalesOrderItem.quantity + STOCK_COMPARE_EPSILON)
        if not db.session.execute(statement.values(shipped_quantity=shipped_expr)).rowcount:
            raise ValueError('销售订单可发数量已变化，请刷新后重试')
        # 让 ORM 实例与 DB 一致，供后续 recalculate_sales_order 读取
        db.session.expire(sales_item, ['shipped_quantity'])
        affected_orders[sales_item.sales_order_id] = sales_item.sales_order
    for affected_order in affected_orders.values():
        recalculate_sales_order(affected_order, recalculate_amounts=False)
    return order or next(iter(affected_orders.values()), None)


def _has_active_product_sales_source(outbound):
    """判断销售出库是否具有有效的成品入库下推来源（DocumentPushLine）。"""
    oid = getattr(outbound, 'id', None)
    if not oid:
        return False
    return DocumentPushLine.query.filter_by(
        source_document_type='product_in_order',
        target_document_type='sales_out',
        target_document_id=oid,
        status='active',
    ).first() is not None


def sales_outbound_remaining_check(outbound):
    """按真实销售来源行合计；老单仅在物料唯一对应时恢复来源。"""
    from services.sales_report_analytics import sales_quantity
    if not outbound or not outbound.items:
        return True, ''
    from services.document_return_guard import is_detached_sales_copy
    from services.work_order_sales import check_work_order_receipt_outbound, find_unreconciled_work_order_shipment
    if is_detached_sales_copy(outbound):
        return False, '历史销售复制草稿请从原销售订单重新下推'
    receipt_error = check_work_order_receipt_outbound(outbound)
    if receipt_error:
        return False, receipt_error
    header_id = outbound.source_sales_order_id
    header_order = None
    if header_id:
        header_order = db.session.get(SalesOrder, header_id)
    if not header_id:
        legacy = re.search(r'来源销售订单\s+([^\s]+)', outbound.purpose or '')
        if legacy:
            order = SalesOrder.query.filter_by(order_no=legacy.group(1)).first()
            if not order:
                return False, '无法核对历史销售来源，请从销售订单下推'
            header_id = order.id
            header_order = order
    if header_order and header_order.status == 'cancelled':
        return False, f'销售订单 {header_order.order_no} 已取消，不能完成出库'
    if header_order and (header_order.status == 'closed' or header_order.shipment_status == 'closed'):
        return False, f'销售订单 {header_order.order_no} 已结案，不能完成出库'
    if header_order and header_order.status == 'draft':
        return False, f'销售订单 {header_order.order_no} 尚未确认，请先确认后再出库'
    ids = {row.source_sales_order_item_id for row in outbound.items if row.source_sales_order_item_id}
    if not header_id and outbound.purpose == '选单生成销售出库' and any(not row.source_sales_order_item_id for row in outbound.items):
        return False, '选单生成的销售出库缺少来源明细，请从原销售订单下推'
    require_source = (
        getattr(outbound, 'business_type', None) == '销售出库'
        and (ids or sales_outbound_requires_order())
        and not _has_active_product_sales_source(outbound)
    )
    if not ids and not header_id:
        if require_source:
            return False, '销售出库必须关联来源销售订单，请从销售订单下推；无来源发货请使用「其他出库」（或在系统设置关闭「销售出库必须关联销售订单」）'
        if (getattr(outbound, 'business_type', None) == '销售出库'
                and not (outbound.customer or '').strip() and not _has_active_product_sales_source(outbound)):
            return False, '请填写销售出库客户'
        return True, ''
    condition = SalesOrderItem.id.in_(ids)
    if header_id:
        condition = db.or_(condition, SalesOrderItem.sales_order_id == header_id)
    sources = {row.id: row for row in SalesOrderItem.query.filter(condition).all()}
    by_material = {}
    for row in sources.values():
        if row.sales_order_id == header_id:
            by_material.setdefault(row.material_id, []).append(row.id)
    requested = {}
    for item in outbound.items:
        sid = item.source_sales_order_item_id
        if not sid and header_id:
            candidates = by_material.get(item.material_id, [])
            if len(candidates) != 1:
                return False, '无法唯一确定销售订单明细，请从原销售订单下推'
            sid = candidates[0]
        if not sid and require_source:
            return False, '销售出库明细必须关联来源销售订单行，请从原销售订单下推'
        if sid:
            source = sources.get(sid)
            if not source or source.material_id != item.material_id or (header_id and source.sales_order_id != header_id):
                return False, '销售订单明细与当前物料或订单不匹配'
            if item.quantity != sales_quantity(item.quantity):
                return False, '销售出库数量最多保留四位小数'
            requested[sid] = sales_quantity(requested.get(sid, 0) + (item.quantity or 0))
    from services.reconciliation_reports import sales_statement_currency
    source_orders = {sources[sid].sales_order_id: sources[sid].sales_order for sid in requested}
    if len(source_orders) > 1:
        currencies = {sales_statement_currency(order.currency if order else None) for order in source_orders.values()}
        if len(currencies) != 1 or '' in currencies:
            return False, '来源销售订单币别不一致或待核，请按币别分别办理出库'
    historical_outbound = find_unreconciled_work_order_shipment(list(requested))
    if historical_outbound:
        return False, f'历史出库单 {historical_outbound.order_no} 已出库，销售来源待核对，请先核对原订单发货记录'
    for sid, quantity in requested.items():
        source = sources[sid]
        if source.sales_order and source.sales_order.status == 'cancelled':
            return False, f'销售订单 {source.sales_order.order_no} 已取消，不能完成出库'
        if source.sales_order and (source.sales_order.status == 'closed' or source.sales_order.shipment_status == 'closed'):
            return False, f'销售订单 {source.sales_order.order_no} 已结案，不能完成出库'
        if source.sales_order and source.sales_order.status == 'draft':
            return False, f'销售订单 {source.sales_order.order_no} 尚未确认，请先确认后再出库'
        remaining = sales_quantity((source.quantity or 0) - (source.shipped_quantity or 0))
        if quantity - remaining > STOCK_COMPARE_EPSILON:
            number = source.sales_order.order_no if source.sales_order else f'item#{sid}'
            return False, f'出库数量 {format_quantity(quantity, 2)} 超过销售订单 {number} 的未发货数量 {format_quantity(remaining, 2)}'
    return True, ''


def validate_sales_return_quantity(sales_item, return_qty, material_code=''):
    """P1-5：保存退货入库行时校验退货量 ≤ 原销售行可退数量。

    可退数量 = 原行 shipped_quantity − 已退量聚合（不含当前 pending 单）。
    返回 (ok, error_msg)。
    """
    from services.sales_report_analytics import sales_quantity
    if not sales_item:
        return False, '来源销售订单明细不存在'
    returned_map = _sales_returned_quantity_by_source_item([sales_item.id])
    returned = sales_quantity(returned_map.get(sales_item.id, 0))
    remaining = sales_quantity((sales_item.shipped_quantity or 0) - returned)
    qty = sales_quantity(return_qty or 0)
    if qty - remaining > STOCK_COMPARE_EPSILON:
        so_no = sales_item.sales_order.order_no if sales_item.sales_order else f"item#{sales_item.id}"
        suffix = f'（物料 {material_code}）' if material_code else ''
        return False, f'退货数量 {format_quantity(qty, 2)} 超过销售订单 {so_no} 的可退数量 {format_quantity(remaining, 2)}{suffix}'
    return True, ''


def sales_return_remaining_check(in_order, *, require_shipment=False):
    """P1-5：完成销售退货入库单前整单校验（防超退 + 客户归属真闸，加锁后调用）。

    与 sales_outbound_remaining_check 同构：有来源明细逐行校验客户 ID 一致与可退余量，
    无来源明细跳过（历史退货可不关联原单）。原行已不存在时跳过
    （数据异常另行治理，保持与既有先例一致）。
    返回 (ok, error_msg)。
    """
    from services.sales_report_analytics import sales_quantity
    from sqlalchemy.orm import selectinload
    if require_shipment:
        from services.sales_returns import check_shipment_return
        valid, error = check_shipment_return(in_order, posting=True)
        if not valid:
            return False, error
    if not in_order or not in_order.items:
        return True, ''
    has_customer_attr = hasattr(in_order, 'customer_id')
    header_customer_id = getattr(in_order, 'customer_id', None) if has_customer_attr else None
    header_source_so_id = getattr(in_order, 'source_sales_order_id', None)
    if has_customer_attr and header_source_so_id:
        header_so = db.session.get(SalesOrder, header_source_so_id)
        if header_so and (not header_customer_id or header_so.customer_id != header_customer_id):
            return False, f'退货客户与销售订单 {header_so.order_no} 所属客户不一致，不能跨客户退货'
    source_item_ids = [
        item.source_sales_order_item_id
        for item in in_order.items
        if getattr(item, 'source_sales_order_item_id', None)
    ]
    if not source_item_ids:
        return True, ''
    sales_items = {
        si.id: si
        for si in SalesOrderItem.query.options(
            selectinload(SalesOrderItem.sales_order)
        ).filter(SalesOrderItem.id.in_(source_item_ids)).all()
    }
    returned_map = _sales_returned_quantity_by_source_item(source_item_ids)
    seen_source_customers = set()
    requested = {}
    for item in in_order.items:
        sid = getattr(item, 'source_sales_order_item_id', None)
        if sid:
            si = sales_items.get(sid)
            if si and si.sales_order:
                source_customer_id = si.sales_order.customer_id
                if source_customer_id is not None:
                    seen_source_customers.add(source_customer_id)
                if has_customer_attr and (not header_customer_id or source_customer_id != header_customer_id):
                    return False, f'退货客户与销售订单 {si.sales_order.order_no} 所属客户不一致，不能跨客户退货'
                if len(seen_source_customers) > 1:
                    return False, f'退货明细包含多个不同客户的销售订单（含 {si.sales_order.order_no}），不能混单退货'
            requested[sid] = sales_quantity(requested.get(sid, 0) + (item.quantity or 0))
    for sid, requested_quantity in requested.items():
        si = sales_items.get(sid)
        if not si:
            continue
        returned = sales_quantity(returned_map.get(sid, 0))
        remaining = sales_quantity((si.shipped_quantity or 0) - returned)
        return_qty = requested_quantity
        if return_qty - remaining > STOCK_COMPARE_EPSILON:
            so_no = si.sales_order.order_no if si.sales_order else f'item#{sid}'
            return False, f'退货数量 {format_quantity(return_qty, 2)} 超过销售订单 {so_no} 的可退数量 {format_quantity(remaining, 2)}'
    return True, ''


def build_sales_outbound_draft(order, selected_qty_by_item_id=None):
    # 优先通过外键查找待完成草稿，兜底 purpose 字符串
    from services.sales_report_analytics import sales_quantity
    pending_draft = find_pending_sales_outbound_by_source_line(order)
    if pending_draft:
        return pending_draft, 'existing'
    remaining_by_id = {
        item.id: sales_quantity((item.quantity or 0) - (item.shipped_quantity or 0))
        for item in order.items
        if (item.quantity or 0) - (item.shipped_quantity or 0) > STOCK_COMPARE_EPSILON
    }
    if not remaining_by_id:
        recalculate_sales_order(order, recalculate_amounts=False)
        return None, 'completed'
    if selected_qty_by_item_id is None:
        selected_qty_by_item_id = remaining_by_id
    else:
        selected_qty_by_item_id = {
            item_id: sales_quantity(quantity)
            for item_id, quantity in selected_qty_by_item_id.items()
            if item_id in remaining_by_id and quantity > STOCK_COMPARE_EPSILON
        }
        if not selected_qty_by_item_id:
            return None, 'invalid_selection'
        for item_id, quantity in selected_qty_by_item_id.items():
            if quantity - remaining_by_id[item_id] > STOCK_COMPARE_EPSILON:
                return None, 'over_quantity'
    remaining_items = [item for item in order.items if item.id in selected_qty_by_item_id]
    outbound = OutOrder(order_no=generate_order_no('OU'), date=date.today(), customer=order.customer.name if order.customer else '', business_type='销售出库', warehouse=order.warehouse, purpose=f'来源销售订单 {order.order_no}', source_sales_order_id=order.id, remark=order.remark, status='pending', operator_id=current_user.id)
    db.session.add(outbound)
    db.session.flush()
    for item in remaining_items:
        remaining_quantity = selected_qty_by_item_id[item.id]
        contract_id, contract_no, project_name = resolve_item_contract(order, source_purchase_order_item=item)
        db.session.add(OutOrderItem(
            out_order_id=outbound.id,
            material_id=item.material_id,
            source_sales_order_item_id=item.id,
            quantity=remaining_quantity,
            price=item.price,
            amount=round_money_product(remaining_quantity, item.price or 0),
            contract_id=contract_id,
            contract_no=contract_no,
            project_name=project_name,
            remark=f'来源销售订单 {order.order_no}',
        ))
    db.session.flush()
    recalculate_order_total(outbound)
    order.shipment_order_no = outbound.order_no
    recalculate_sales_order(order, recalculate_amounts=False)
    return outbound, 'created'


def _sales_draft_result(order, outbound, result, location):
    """只给新草稿设置库位，在调用方提交前保存返回信息和操作记录所需的单号。"""
    if result == 'created':
        outbound.location = location.strip()
    response = {
        'status': 'success', 'id': outbound.id, 'order_no': outbound.order_no,
        'url': _outbound_open_url(outbound), 'existing': result == 'existing',
    }
    return response, f'{order.order_no} -> {outbound.order_no}'


def _sales_push_shortages(warehouse, qty_by_material_id, *, order_id, dispatch=None):
    from services.sales_fulfillment import sales_dispatch_snapshot
    from services.sales_report_analytics import sales_quantity
    if not warehouse or not qty_by_material_id:
        return []
    if dispatch is None:
        _, dispatch, _ = sales_dispatch_snapshot(warehouse)
    materials = Material.query.filter(Material.id.in_(list(qty_by_material_id.keys()))).all()
    name_by_id = {m.id: (m.name or m.code) for m in materials}
    shortages = []
    for material_id, qty in qty_by_material_id.items():
        name = name_by_id.get(material_id)
        if not name:
            continue
        available = dispatch.get((order_id, material_id), 0)
        if qty - available > STOCK_COMPARE_EPSILON:
            shortages.append((
                name,
                sales_quantity(qty),
                sales_quantity(available),
                sales_quantity(qty - available),
            ))
    return shortages
