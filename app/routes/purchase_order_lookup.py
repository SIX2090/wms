"""采购待办与入库选单查询。读权限与采购订单列表共用。"""
from datetime import date

from flask import jsonify, request, url_for
from flask_login import login_required
from sqlalchemy.orm import joinedload, load_only

from core.settings import price_dimension_enabled
from db import db
from models import InOrder, InOrderItem, Material, PurchaseOrder, PurchaseOrderItem, Supplier
from services.document_result_links import _related_marker
from services.purchase_execution import _purchase_completed_receipts_subquery
from services.purchase_fulfillment import _purchase_commitment_posted, purchase_delivery_split
from services.purchase_monitor import purchase_due_summary
from utils import STOCK_COMPARE_EPSILON, round_money_product, round_to_2_decimals


def register_purchase_order_lookup_routes(
    app, *, purchase_order_read_required, build_purchase_order_todo_summary, purchase_order_status_label,
):
    @app.route('/api/purchase_order/todo_summary')
    @purchase_order_read_required
    @login_required
    def api_purchase_order_todo_summary():
        summary = build_purchase_order_todo_summary()
        latest_orders = PurchaseOrder.query.options(joinedload(PurchaseOrder.supplier)).filter(
            PurchaseOrder.status.in_(('pending', 'partial'))
        ).order_by(
            PurchaseOrder.expected_date.asc().nullslast(),
            PurchaseOrder.date.asc(),
            PurchaseOrder.id.asc()
        ).limit(10).all()
        due = purchase_due_summary(latest_orders, date.today())
        return jsonify({
            'status': 'success',
            'summary': summary,
            'orders': [{
                'id': order.id,
                'order_no': order.order_no,
                'supplier': order.supplier.name if order.supplier else '',
                'date': order.date.strftime('%Y-%m-%d') if order.date else '',
                'expected_date': str(due.get(order.id, {}).get('effective_date') or order.expected_date or ''),
                'status_code': order.status,
                'status_label': purchase_order_status_label(order.status),
                'is_overdue': bool(due.get(order.id, {}).get('overdue_quantity')),
                'overdue_quantity': due.get(order.id, {}).get('overdue_quantity', 0),
                'total_amount': round_to_2_decimals(order.total_amount or 0) if price_dimension_enabled() else None,
                'url': url_for('purchase_order_detail', id=order.id),
            } for order in latest_orders]
        })

    @app.route('/api/purchase_order/selectable')
    @purchase_order_read_required
    @login_required
    def api_purchase_order_selectable():
        purchase_order_id = request.args.get('purchase_order_id', type=int) or 0
        supplier_id = request.args.get('supplier_id', type=int) or 0
        search = (request.args.get('search') or '').strip().lower()
        limit = request.args.get('limit', 80, type=int)
        limit = min(max(limit, 1), 200)
        page = max(1, request.args.get('page', 1, type=int) or 1)

        query = PurchaseOrder.query.options(
            joinedload(PurchaseOrder.supplier),
            joinedload(PurchaseOrder.items).joinedload(PurchaseOrderItem.material).joinedload(Material.unit),
        ).filter(PurchaseOrder.status.in_(('pending', 'partial')))
        if purchase_order_id:
            query = query.filter(PurchaseOrder.id == purchase_order_id)
        if supplier_id:
            query = query.filter(PurchaseOrder.supplier_id == supplier_id)
        available = db.func.round(PurchaseOrderItem.quantity - db.func.coalesce(PurchaseOrderItem.received_quantity, 0), 4) > STOCK_COMPARE_EPSILON
        query = query.filter(PurchaseOrder.items.any(available))
        if search:
            material_match = db.or_(*[
                db.func.lower(column).contains(search, autoescape=True)
                for column in (Material.code, Material.name, Material.spec, Material.brand)
            ])
            query = query.filter(db.or_(
                db.func.lower(PurchaseOrder.order_no).contains(search, autoescape=True),
                PurchaseOrder.supplier.has(db.func.lower(Supplier.name).contains(search, autoescape=True)),
                PurchaseOrder.items.any(db.and_(available, PurchaseOrderItem.material.has(material_match))),
            ))
        pagination = query.order_by(
            PurchaseOrder.expected_date.asc().nullslast(),
            PurchaseOrder.date.asc(),
            PurchaseOrder.id.asc()
        ).paginate(page=page, per_page=limit, error_out=False)

        order_ids = [order.id for order in pagination.items]
        completed_by_item = {}
        drafts_by_item = {}
        draft_open_urls = {}
        posted = {}
        if order_ids:
            promises = _purchase_commitment_posted()
            posted = dict(db.session.query(promises.c.item_id, promises.c.posted).filter(
                promises.c.item_id.in_([item.id for order in pagination.items for item in order.items])).all())
            receipts = _purchase_completed_receipts_subquery(order_ids=order_ids, deduct_returns=True)
            completed_by_item = {item_id: (net, returned, terminated, replaced) for item_id, net, returned, terminated, replaced in
                                 db.session.query(receipts.c.item_id, receipts.c.received_quantity, receipts.c.returned_quantity,
                                                  receipts.c.terminated_quantity, receipts.c.replacement_quantity).all()}
            drafts = db.session.query(
                PurchaseOrderItem.id, InOrder,
            ).options(load_only(InOrder.id, InOrder.order_no, InOrder.status, InOrder.created_at)).select_from(PurchaseOrderItem).join(
                InOrderItem, InOrderItem.source_purchase_order_item_id == PurchaseOrderItem.id,
            ).join(InOrder, InOrder.id == InOrderItem.in_order_id).filter(
                PurchaseOrderItem.purchase_order_id.in_(order_ids), InOrder.status == 'pending',
            ).distinct().order_by(PurchaseOrderItem.id, InOrder.id)
            for item_id, draft in drafts:
                href = url_for('in_order_detail', id=draft.id)
                drafts_by_item.setdefault(item_id, []).append({'order_no': draft.order_no, 'url': href})
                # 既有接口按原路径定位草稿，页面跳转另外携带创建标识。
                draft_open_urls.setdefault(item_id, {})[href] = url_for(
                    'in_order_detail', id=draft.id, from_result=_related_marker(draft),
                )

        orders = []
        flat_items = []
        show_prices = price_dimension_enabled()
        for order in pagination.items:
            order_items = []
            supplier_name = order.supplier.name if order.supplier else ''
            order_match = not search or search in (order.order_no or '').lower() or search in supplier_name.lower()
            for item in order.items:
                remain_qty = round((item.quantity or 0) - (item.received_quantity or 0), 4)
                if remain_qty <= STOCK_COMPARE_EPSILON:
                    continue
                material = item.material
                material_code = material.code if material else ''
                material_name = material.name if material else ''
                material_spec = material.spec if material else ''
                if search and not order_match:
                    haystack = ' '.join([material_code, material_name, material_spec, (material.brand or '') if material else '']).lower()
                    if search not in haystack:
                        continue
                net, returned, terminated, replaced = completed_by_item.get(item.id, (0, 0, 0, 0))
                completed = round(net + returned, 4)
                outstanding = round(max((item.quantity or 0) - net - terminated, 0), 4)
                split = purchase_delivery_split(item, order.expected_date, outstanding, posted.get(item.id, 0), date.today())
                expected_date = split['expected_date']
                row = {
                    'purchase_order_id': order.id,
                    'purchase_order_no': order.order_no,
                    'purchase_order_item_id': item.id,
                    'completed_quantity': completed,
                    'unreceived_quantity': outstanding,
                    'draft_quantity': round(max((item.received_quantity or 0) - completed + replaced, 0), 4),
                    'promised_quantity': split['promised_quantity'],
                    'overdue_quantity': split['overdue_quantity'],
                    'drafts': drafts_by_item.get(item.id, []),
                    'draft_open_urls': draft_open_urls.get(item.id, {}),
                    'supplier_id': order.supplier_id,
                    'supplier_name': supplier_name,
                    'date': order.date.strftime('%Y-%m-%d') if order.date else '',
                    'expected_date': expected_date.isoformat() if expected_date else '',
                    'is_overdue': bool(split['overdue_quantity']),
                    'status': order.status,
                    'status_label': purchase_order_status_label(order.status),
                    'material_id': item.material_id,
                    'material_code': material_code,
                    'material_name': material_name,
                    'brand': material.brand if material else '',
                    'spec': material_spec,
                    'unit': material.unit.name if material and material.unit else '',
                    'quantity': round(item.quantity or 0, 4),
                    'received_quantity': round(item.received_quantity or 0, 4),
                    'remaining_quantity': remain_qty,
                    # Preserve the selector's numeric fields. Hidden-mode receipts use server-side source prices.
                    'price': round_to_2_decimals(item.price or 0) if show_prices else 0,
                    'amount': round_money_product(remain_qty, item.price or 0) if show_prices else 0,
                }
                order_items.append(row)
                flat_items.append(row)
            if order_items:
                orders.append({
                    'id': order.id,
                    'order_no': order.order_no,
                    'supplier_id': order.supplier_id,
                    'supplier_name': supplier_name,
                    'date': order.date.strftime('%Y-%m-%d') if order.date else '',
                    'expected_date': order.expected_date.strftime('%Y-%m-%d') if order.expected_date else '',
                    'status': order.status,
                    'status_label': purchase_order_status_label(order.status),
                    'items': order_items,
                })
        return jsonify({'status': 'success', 'orders': orders, 'items': flat_items,
                        'prices_visible': show_prices,
                        'total': pagination.total, 'page': pagination.page,
                        'page_size': pagination.per_page, 'total_pages': pagination.pages})
