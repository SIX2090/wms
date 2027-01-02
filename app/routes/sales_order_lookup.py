"""销售订单选单。主程序仅注入尚未下沉到服务层的依赖。"""

from datetime import date

from flask import jsonify, request
from flask_login import login_required
from sqlalchemy.orm import joinedload

from db import db
from models import Customer, Material, SalesOrder, SalesOrderItem
from services.warehouse_identity import resolve_warehouse_text, warehouse_id_or_legacy_text
from utils import require_role, round_money_product, round_to_2_decimals


def register_sales_order_lookup_routes(app, *,
        STOCK_COMPARE_EPSILON, price_dimension_enabled,
):
    @app.route('/api/sales_order/selectable')
    @require_role('warehouse', 'purchase', 'sales')
    @login_required
    def api_sales_order_selectable():
        from services.sales_report_analytics import sales_quantity
        from services.reconciliation_reports import sales_statement_currency
        show_price = price_dimension_enabled()
        customer_id = request.args.get('customer_id', type=int) or 0
        salesperson_id = request.args.get('salesperson_id', type=int) or 0
        warehouse = (request.args.get('warehouse') or '').strip()
        search = (request.args.get('search') or '').strip().lower()
        limit = min(max(request.args.get('limit', 150, type=int), 1), 300)
        page = max(request.args.get('page', 1, type=int), 1)
        pending = SalesOrderItem.quantity - db.func.coalesce(SalesOrderItem.shipped_quantity, 0) > STOCK_COMPARE_EPSILON

        query = SalesOrder.query.options(
            joinedload(SalesOrder.customer),
            joinedload(SalesOrder.items).joinedload(SalesOrderItem.material).joinedload(Material.unit),
        ).filter(
            SalesOrder.status == 'confirmed',
            SalesOrder.shipment_status.notin_(['shipped', 'closed']),
            SalesOrder.items.any(pending),
        )
        if customer_id:
            query = query.filter(SalesOrder.customer_id == customer_id)
        if salesperson_id:
            query = query.filter(SalesOrder.salesperson_id == salesperson_id)
        if warehouse:
            query = query.filter(warehouse_id_or_legacy_text(SalesOrder, resolve_warehouse_text(warehouse)))
        if search:
            material_text = db.func.lower(db.func.coalesce(Material.code, '') + ' '
                                         + db.func.coalesce(Material.name, '') + ' '
                                         + db.func.coalesce(Material.spec, ''))
            query = query.filter(db.or_(
                db.func.lower(SalesOrder.order_no).contains(search, autoescape=True),
                SalesOrder.customer.has(db.func.lower(Customer.name).contains(search, autoescape=True)),
                SalesOrder.items.any(db.and_(pending, SalesOrderItem.material.has(
                    material_text.contains(search, autoescape=True)))),
            ))
        # 按订单分页，确保同单的同料来源行始终在一页内，共享一个下推上限。
        total = query.count()
        total_pages = (total + limit - 1) // limit
        earliest = (db.session.query(db.func.min(db.func.coalesce(SalesOrderItem.delivery_date,
                                                                   SalesOrder.delivery_date)))
                    .filter(SalesOrderItem.sales_order_id == SalesOrder.id, pending)
                    .correlate(SalesOrder).scalar_subquery())
        orders = (query.order_by(earliest.asc().nullslast(), SalesOrder.date.asc(), SalesOrder.id.asc())
                  .offset((page - 1) * limit).limit(limit).all()) if page <= total_pages else []

        items = []
        for order in orders:
            customer_name = order.customer.name if order.customer else ''
            order_match = not search or search in (order.order_no or '').lower() or search in customer_name.lower()
            for item in sorted(order.items, key=lambda i: (i.delivery_date or order.delivery_date or date.max, i.id)):
                due = item.delivery_date or order.delivery_date
                remaining = sales_quantity((item.quantity or 0) - (item.shipped_quantity or 0))
                if remaining <= STOCK_COMPARE_EPSILON:
                    continue
                material = item.material
                material_code = material.code if material else ''
                material_name = material.name if material else ''
                spec = material.spec if material else ''
                if search and not order_match:
                    if search not in ' '.join((material_code, material_name, spec)).lower():
                        continue
                row = {
                    'sales_order_id': order.id,
                    'sales_order_no': order.order_no,
                    'sales_order_item_id': item.id,
                    'customer_id': order.customer_id,
                    'customer_name': customer_name,
                    'currency': sales_statement_currency(order.currency),
                    'warehouse': order.warehouse or '',
                    'salesperson_id': order.salesperson_id,
                    'date': order.date.strftime('%Y-%m-%d') if order.date else '',
                    'delivery_date': due.isoformat() if due else '',
                    'is_overdue': bool(due and due < date.today()),
                    'material_id': item.material_id,
                    'material_code': material_code,
                    'material_name': material_name,
                    'spec': spec,
                    'unit': material.unit.name if material and material.unit else '',
                    'quantity': sales_quantity(item.quantity or 0),
                    'shipped_quantity': sales_quantity(item.shipped_quantity or 0),
                    'remaining_quantity': remaining,
                }
                if show_price:
                    row['price'] = round_to_2_decimals(item.price or 0)
                    row['amount'] = round_money_product(remaining, item.price or 0)
                items.append(row)
        return jsonify(status='success', items=items, truncated=page < total_pages,
                       total=total, page=page, page_size=limit, total_pages=total_pages)
