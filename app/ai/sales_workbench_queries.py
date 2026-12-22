"""AI-SALES-F02 销售履约工作台的只读查询。"""
from flask import current_app
from sqlalchemy.orm import joinedload

from db import db
from models import Material, SalesOrder, SalesOrderItem
from services.stock_primitives import get_warehouse_stock_quantities
from services.warehouse_validation import validate_sales_warehouse


def _ai_sf_query_pending_shipment(*, offset=0, limit=5):
    """AI-SALES-F02 待发货：SalesOrder status in (draft,confirmed) 且 shipment_status in (pending,partial) 且 delivery_date>=today。返回 (count, list[dict])。"""
    try:
        from datetime import date as _date
        today = _date.today()
        count = SalesOrder.query.filter(
            SalesOrder.status.in_(['draft', 'confirmed']),
            SalesOrder.shipment_status.in_(['pending', 'partial']),
            SalesOrder.delivery_date >= today,
        ).count()
        records = (
            SalesOrder.query.options(joinedload(SalesOrder.customer))
            .filter(
                SalesOrder.status.in_(['draft', 'confirmed']),
                SalesOrder.shipment_status.in_(['pending', 'partial']),
                SalesOrder.delivery_date >= today,
            )
            .order_by(SalesOrder.delivery_date.asc(), SalesOrder.id.asc())
            .offset(offset).limit(limit)
            .all()
        )
        items = []
        for o in records:
            days_until = (o.delivery_date - today).days if o.delivery_date else 0
            items.append({
                'id': o.id,
                'title': o.order_no or f'销售单#{o.id}',
                'subtitle': (o.customer.name if o.customer else '') or '无客户',
                'detail': f'应发 {o.delivery_date.strftime("%Y-%m-%d") if o.delivery_date else "未定"}（{days_until} 天后）',
                'jump_url': f'/sales/{o.id}',
                'metric_scope': 'status in (draft,confirmed) 且 shipment_status in (pending,partial) 且 delivery_date>=today',
                'extra': {'status': o.status, 'delivery_date': o.delivery_date.isoformat() if o.delivery_date else ''},
            })
        return count, items
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError('工作台查询失败') from exc


def _ai_sf_query_overdue_shipment(*, offset=0, limit=5):
    """AI-SALES-F02 逾期未发货：SalesOrder status in (draft,confirmed) 且 shipment_status in (pending,partial) 且 delivery_date<today。返回 (count, list[dict])。"""
    try:
        from datetime import date as _date
        today = _date.today()
        count = SalesOrder.query.filter(
            SalesOrder.status.in_(['draft', 'confirmed']),
            SalesOrder.shipment_status.in_(['pending', 'partial']),
            SalesOrder.delivery_date < today,
        ).count()
        records = (
            SalesOrder.query.options(joinedload(SalesOrder.customer))
            .filter(
                SalesOrder.status.in_(['draft', 'confirmed']),
                SalesOrder.shipment_status.in_(['pending', 'partial']),
                SalesOrder.delivery_date < today,
            )
            .order_by(SalesOrder.delivery_date.asc(), SalesOrder.id.asc())
            .offset(offset).limit(limit)
            .all()
        )
        items = []
        for o in records:
            overdue_days = (today - o.delivery_date).days if o.delivery_date else 0
            items.append({
                'id': o.id,
                'title': o.order_no or f'销售单#{o.id}',
                'subtitle': (o.customer.name if o.customer else '') or '无客户',
                'detail': f'应发 {o.delivery_date.strftime("%Y-%m-%d") if o.delivery_date else ""}，已逾期 {overdue_days} 天',
                'jump_url': f'/sales/{o.id}',
                'metric_scope': 'status in (draft,confirmed) 且 shipment_status in (pending,partial) 且 delivery_date<today',
                'extra': {'status': o.status, 'overdue_days': overdue_days, 'delivery_date': o.delivery_date.isoformat() if o.delivery_date else ''},
            })
        return count, items
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError('工作台查询失败') from exc


def _ai_sf_query_partial_stalled(*, offset=0, limit=5):
    """AI-SALES-F02 部分发货停滞：shipment_status=partial 且 created_at 距今 >= 7 天。返回 (count, list[dict])。"""
    try:
        from datetime import datetime as _dt, timedelta as _timedelta
        cutoff = _dt.now() - _timedelta(days=7)
        count = SalesOrder.query.filter(
            SalesOrder.shipment_status == 'partial',
            SalesOrder.status.in_(['draft', 'confirmed']),
            SalesOrder.created_at <= cutoff,
        ).count()
        records = (
            SalesOrder.query.options(joinedload(SalesOrder.customer))
            .filter(
                SalesOrder.shipment_status == 'partial',
                SalesOrder.status.in_(['draft', 'confirmed']),
                SalesOrder.created_at <= cutoff,
            )
            .order_by(SalesOrder.created_at.asc(), SalesOrder.id.asc())
            .offset(offset).limit(limit)
            .all()
        )
        items = []
        for o in records:
            days_stalled = (_dt.now() - (o.created_at or _dt.now())).days
            items.append({
                'id': o.id,
                'title': o.order_no or f'销售单#{o.id}',
                'subtitle': (o.customer.name if o.customer else '') or '无客户',
                'detail': f'创建已满 {days_stalled} 天，仍有未发明细',
                'jump_url': f'/sales/{o.id}',
                'metric_scope': '创建满 7 天且仍处于部分发货状态',
                'extra': {'status': o.status, 'days_stalled': days_stalled},
            })
        return count, items
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError('工作台查询失败') from exc


def _ai_sf_query_short_stock(*, offset=0, limit=5):
    """AI-SALES-F02 查询缺货（待发货数量 > 仓库库存）的销售订单行。"""
    try:
        records = (db.session.query(SalesOrderItem, Material, SalesOrder)
                   .join(Material, SalesOrderItem.material_id == Material.id)
                   .join(SalesOrder, SalesOrderItem.sales_order_id == SalesOrder.id)
                   .filter(SalesOrder.status.in_(['draft', 'confirmed']),
                           SalesOrder.shipment_status.in_(['pending', 'partial']))
                   .order_by(SalesOrderItem.id.desc(), SalesOrderItem.id.desc()).all())
        warehouse_by_order, stock_by_warehouse = {}, {}
        for _, _, order in records:
            if order.id in warehouse_by_order:
                continue
            warehouse, error = validate_sales_warehouse(order.warehouse, order.warehouse_id)
            if not warehouse:
                current_app.logger.warning('AI-SALES-F02 skip order %s: invalid warehouse (%s)', order.id, error or 'unknown')
                continue
            warehouse_by_order[order.id] = warehouse
            stock_by_warehouse.setdefault(warehouse.id, get_warehouse_stock_quantities(warehouse))
        items, count = [], 0
        for item, material, order in records:
            warehouse = warehouse_by_order.get(order.id)
            if not warehouse:
                continue
            stock_val = float(stock_by_warehouse[warehouse.id].get(material.id, 0) or 0)
            quantity = float(item.quantity or 0)
            shipped = float(item.shipped_quantity or 0)
            pending_qty = max(0.0, quantity - shipped)
            if pending_qty > stock_val:
                count += 1
                if offset < count <= offset + limit:
                    shortage = pending_qty - stock_val
                    items.append({'id': item.id, 'title': f'{order.order_no or ""} - {material.code or ""}',
                                  'subtitle': material.name or '未命名物料',
                                  'detail': f'仓库 {warehouse.name}：待发 {pending_qty}，库存 {stock_val}，缺口 {shortage}',
                                  'jump_url': f'/sales/{order.id}',
                                  'metric_scope': 'SalesOrderItem.pending_quantity > warehouse stock; count is full result set',
                                  'extra': {'quantity': quantity, 'shipped': shipped, 'stock': stock_val,
                                            'shortage': shortage, 'warehouse_id': warehouse.id}})
        return count, items
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError('工作台查询失败') from exc


def _ai_sf_query_customer_urgency(*, offset=0, limit=5):
    """AI-SALES-F02 客户催发货话术：按客户归组逾期订单，生成话术（不自动发送）。返回 (count, list[dict])。"""
    try:
        from datetime import date as _date
        today = _date.today()
        orders = (
            SalesOrder.query.options(joinedload(SalesOrder.customer))
            .filter(
                SalesOrder.status.in_(['draft', 'confirmed']),
                SalesOrder.shipment_status.in_(['pending', 'partial']),
                SalesOrder.delivery_date < today,
            )
            .order_by(SalesOrder.delivery_date.asc(), SalesOrder.id.asc())
            .all()
        )
        # 按客户归组
        customer_map: dict[int, dict] = {}
        for o in orders:
            cid = o.customer_id or 0
            if cid not in customer_map:
                cname = (o.customer.name if o.customer else '') or f'客户#{cid}'
                customer_map[cid] = {
                    'customer_id': cid,
                    'customer_name': cname,
                    'overdue_orders': [],
                }
            customer_map[cid]['overdue_orders'].append(o)
        items = []
        for cid, info in customer_map.items():
            overdue_count = len(info['overdue_orders'])
            suggestion = f'{info["customer_name"]}您好，贵司有 {overdue_count} 笔订单已逾期未发货，请确认收货地址与时间，我方将尽快安排发货。'
            items.append({
                'id': cid,
                'title': info['customer_name'],
                'subtitle': f'逾期 {overdue_count} 单',
                'detail': suggestion,
                'jump_url': f'/sales?customer_id={cid}',
                'metric_scope': '按客户归组的催发货话术建议，需人工确认后发送',
                'extra': {'customer_id': cid, 'overdue_count': overdue_count, 'needs_manual_confirmation': True},
            })
        # 总数按客户数计
        count = len(customer_map)
        return count, items[offset:offset + limit]
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError('工作台查询失败') from exc


def _ai_sf_query_merge_candidates(*, offset=0, limit=5):
    """AI-SALES-F02 多笔订单合并发货候选：同客户+同仓库+未来 7 天到期的多笔订单。返回 (count, list[dict])。"""
    try:
        from datetime import date as _date, timedelta as _timedelta
        today = _date.today()
        cutoff = today + _timedelta(days=7)
        orders = (
            SalesOrder.query.options(joinedload(SalesOrder.customer))
            .filter(
                SalesOrder.status.in_(['draft', 'confirmed']),
                SalesOrder.shipment_status.in_(['pending', 'partial']),
                SalesOrder.delivery_date.isnot(None),
                SalesOrder.delivery_date >= today,
                SalesOrder.delivery_date <= cutoff,
            )
            .order_by(SalesOrder.delivery_date.asc(), SalesOrder.id.asc())
            .all()
        )
        # 按 (customer_id, warehouse_id) 归组，找 >1 笔的组合
        group_map: dict[tuple, list] = {}
        for o in orders:
            key = (o.customer_id or 0, o.warehouse_id or 0)
            group_map.setdefault(key, []).append(o)
        candidates = [(k, v) for k, v in group_map.items() if len(v) > 1]
        count = len(candidates)
        items = []
        for (cid, wid), order_list in candidates[offset:offset + limit]:
            cname = (order_list[0].customer.name if order_list[0].customer else '') or f'客户#{cid}'
            order_nos = ', '.join(o.order_no or f'SO{o.id}' for o in order_list[:3])
            items.append({
                'id': cid,
                'title': f'{cname} - 仓库#{wid or "?"}',
                'subtitle': f'{len(order_list)} 笔订单可合并',
                'detail': f'订单：{order_nos}{"..." if len(order_list) > 3 else ""}',
                'jump_url': f'/sales?customer_id={cid}&warehouse_id={wid}',
                'metric_scope': '同客户+同仓库+相近交期的多笔订单候选',
                'extra': {'customer_id': cid, 'warehouse_id': wid, 'order_count': len(order_list)},
            })
        return count, items
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError('工作台查询失败') from exc


def _ai_sf_query_customer_followup_list():
    """AI-SALES-F02 客户催发货清单：按客户汇总待发/逾期/缺货订单，供人工跟进。"""
    try:
        from datetime import date as _date
        today = _date.today()
        orders = (SalesOrder.query.options(joinedload(SalesOrder.customer))
                  .filter(SalesOrder.status.in_(['draft', 'confirmed']))
                  .filter(SalesOrder.shipment_status.in_(['pending', 'partial'])).all())
        customer_map = {}
        for order in orders:
            cid = order.customer_id or 0
            if cid not in customer_map:
                cname = (order.customer.name if order.customer else '') or f'客户#{cid}'
                customer_map[cid] = {'customer_id': cid, 'customer_name': cname,
                                     'pending_count': 0, 'overdue_count': 0,
                                     'short_stock_count': 0, 'order_ids': []}
            customer_map[cid]['order_ids'].append(order.id)
            if order.delivery_date and order.delivery_date >= today:
                customer_map[cid]['pending_count'] += 1
            elif order.delivery_date and order.delivery_date < today:
                customer_map[cid]['overdue_count'] += 1
        warehouse_by_order, stock_by_warehouse = {}, {}
        for order in orders:
            warehouse, error = validate_sales_warehouse(order.warehouse, order.warehouse_id)
            if not warehouse:
                current_app.logger.warning('AI-SALES-F02 skip order %s: invalid warehouse (%s)', order.id, error or 'unknown')
                continue
            warehouse_by_order[order.id] = warehouse
            stock_by_warehouse.setdefault(warehouse.id, get_warehouse_stock_quantities(warehouse))
        for order in orders:
            warehouse = warehouse_by_order.get(order.id)
            if not warehouse:
                continue
            stock_map = stock_by_warehouse[warehouse.id]
            for item in (order.items or []):
                stock_val = float(stock_map.get(item.material_id, 0) or 0)
                pending_qty = max(0.0, float(item.quantity or 0) - float(item.shipped_quantity or 0))
                if pending_qty > stock_val:
                    customer_map[order.customer_id or 0]['short_stock_count'] += 1
        result = []
        for cid, info in customer_map.items():
            pending, overdue, short = info['pending_count'], info['overdue_count'], info['short_stock_count']
            if overdue > 0:
                suggestion = f'{info["customer_name"]}：{overdue} 张订单逾期未发货，请优先催办。'
            elif short > 0:
                suggestion = f'{info["customer_name"]}：{short} 行待发货缺库存，建议先补货再发货。'
            elif pending > 0:
                suggestion = f'{info["customer_name"]}：{pending} 张订单待发货，可提醒仓库安排出库。'
            else:
                suggestion = f'{info["customer_name"]}：暂无需跟催的订单。'
            result.append({'customer_id': cid, 'customer_name': info['customer_name'],
                           'pending_count': pending, 'overdue_count': overdue,
                           'short_stock_count': short, 'followup_suggestion': suggestion,
                           'needs_manual_confirmation': True,
                           'jump_url': f'/sales?customer_id={cid}'})
        result.sort(key=lambda x: (-(x['overdue_count'] + x['short_stock_count']), x['customer_name']))
        return result
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError('工作台查询失败') from exc
