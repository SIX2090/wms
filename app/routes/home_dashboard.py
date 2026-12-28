"""首页与仓库预警。主程序仅注入尚未下沉到服务层的依赖。"""

from datetime import date

from flask import render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.orm import joinedload

from db import db
from models import InOrder, Material, Notification, OutOrder, PurchaseRequest
from services.stock_primitives import (
    _material_alert_status_values, get_active_warehouses, get_default_warehouse,
    get_warehouse_stock_quantities,
)
from services.warehouse_scope import _warehouse_document_match_clause


def register_home_dashboard_routes(app, *,
        _alert_filter_warehouse, _material_low_stock_filter, build_purchase_order_todo_summary,
        inventory_alert_enabled,
):
    @app.route('/')
    @login_required
    def index():
        today = date.today()
        total_materials = Material.query.count()
        # BUG-2026-09-18-005：首页「库存预警物料」计数新增可选仓库维度，对齐手机端首页
        # 与电脑端 /alert。默认 0 = 全部仓库（全局 _material_low_stock_filter，保持原总览）；
        # 选定仓库后按 get_warehouse_stock_quantities 仓库级判定（缺记录物料按 0，不回退全局）。
        alert_warehouse = None
        alert_warehouse_id = 0
        if inventory_alert_enabled():
            alert_warehouse = _alert_filter_warehouse(request.args.get('alert_warehouse_id'))
            alert_warehouse_id = alert_warehouse.id if alert_warehouse else 0
            if alert_warehouse:
                from services.warehouse_material_scope import get_warehouse_scoped_material_ids
                alert_quantities = get_warehouse_stock_quantities(alert_warehouse)
                scoped_alert_ids = get_warehouse_scoped_material_ids(
                    alert_warehouse, warehouse_quantities=alert_quantities)
                low_stock = sum(
                    1 for m in Material.query.filter(
                        db.or_(Material.min_stock > 0, Material.reorder_point > 0),
                        Material.id.in_(scoped_alert_ids),
                    ).all()
                    if _material_alert_status_values(m, stock=alert_quantities.get(m.id, 0))[3] in ('low', 'danger')
                ) if scoped_alert_ids else 0
            else:
                low_stock = Material.query.filter(_material_low_stock_filter()).count()
        else:
            low_stock = 0
        activity_warehouse = get_default_warehouse()
        pending_receipts = InOrder.query.filter_by(status='pending')
        pending_requisitions = OutOrder.query.filter_by(status='pending').filter(OutOrder.requisition_filter())
        if activity_warehouse:
            pending_receipts = pending_receipts.filter(_warehouse_document_match_clause(InOrder.warehouse, activity_warehouse))
            pending_requisitions = pending_requisitions.filter(_warehouse_document_match_clause(OutOrder.warehouse, activity_warehouse))
        else:
            pending_receipts = pending_receipts.filter(db.false())
            pending_requisitions = pending_requisitions.filter(db.false())
        pending_in = pending_receipts.count()
        pending_out = pending_requisitions.count()
        pending_purchase = PurchaseRequest.query.filter_by(status='pending').count()
        purchase_order_summary = build_purchase_order_todo_summary()
        today_in = today_out = None
        if activity_warehouse:
            today_in = InOrder.query.filter_by(date=today, status='completed').filter(
                _warehouse_document_match_clause(InOrder.warehouse, activity_warehouse)
            ).count()
            today_out = OutOrder.query.filter_by(date=today, status='completed').filter(
                OutOrder.requisition_filter(),
                _warehouse_document_match_clause(OutOrder.warehouse, activity_warehouse)
            ).count()

        recent_in = InOrder.query.options(joinedload(InOrder.supplier), joinedload(InOrder.customer)).order_by(InOrder.created_at.desc()).limit(5).all()
        recent_out = OutOrder.query.options(joinedload(OutOrder.department)).order_by(OutOrder.created_at.desc()).limit(5).all()
        recent_purchase = PurchaseRequest.query.order_by(PurchaseRequest.created_at.desc()).limit(5).all()

        in_progress_orders = (
            pending_receipts.options(joinedload(InOrder.supplier), joinedload(InOrder.customer))
            .order_by(InOrder.created_at.desc(), InOrder.id.desc())
            .limit(5)
            .all()
        )
        out_progress_orders = (
            pending_requisitions.options(joinedload(OutOrder.department))
            .order_by(OutOrder.created_at.desc(), OutOrder.id.desc())
            .limit(5)
            .all()
        )
        purchase_pending_orders = (
            PurchaseRequest.query.filter(PurchaseRequest.status == 'pending')
            .order_by(PurchaseRequest.created_at.desc(), PurchaseRequest.id.desc())
            .limit(5)
            .all()
        )

        def inbound_counterparty(order):
            if order.business_type == '采购入库':
                return order.supplier.name if order.supplier else '未选择供应商'
            if order.business_type in ('其他入库', '销售退货入库') and order.customer:
                return order.customer.name
            return ''

        inbound_todo_parties = {order.id: inbound_counterparty(order) for order in in_progress_orders}
        displayed_in = {order.id for order in in_progress_orders}
        displayed_out = {order.id for order in out_progress_orders}
        displayed_requests = {order.id for order in purchase_pending_orders}
        recent_work_items = []
        for order in recent_in:
            if order.id in displayed_in:
                continue
            recent_work_items.append({
                'type': order.business_type or '入库单',
                'icon': 'bi-box-arrow-in-down',
                'badge': 'success',
                'order_no': order.order_no,
                'date': order.date,
                'status': order.status,
                'link': url_for('in_order_detail', id=order.id),
                'summary': inbound_counterparty(order)
            })
        for order in recent_out:
            if order.id in displayed_out:
                continue
            recent_work_items.append({
                'type': order.business_type or '领料单',
                'icon': 'bi-box-arrow-up',
                'badge': 'primary',
                'order_no': order.order_no,
                'date': order.date,
                'status': order.status,
                'link': url_for('out_order_detail', id=order.id),
                'summary': (order.department.name if order.department else '') or order.purpose or '未填写领用对象'
            })
        for order in recent_purchase:
            if order.id in displayed_requests:
                continue
            recent_work_items.append({
                'type': '采购申请',
                'icon': 'bi-cart-plus',
                'badge': 'warning',
                'order_no': order.request_no,
                'date': order.date,
                'status': order.status,
                'link': url_for('purchase_request_detail', id=order.id),
                'summary': order.applicant or '未填写申请人'
            })
        recent_work_items.sort(key=lambda item: item['date'] or date.min, reverse=True)
        recent_work_items = recent_work_items[:6]

        # 先取最近一次巡检，再判断是否恢复，避免重新显示往日未读告警。
        readiness = None
        if current_user.role == 'admin':
            readiness = (Notification.query.filter_by(type='operations_readiness')
                         .order_by(Notification.created_at.desc(), Notification.id.desc()).first())

        return render_template('index.html',
                             readiness=readiness,
                             total_materials=total_materials,
                             low_stock=low_stock,
                             alert_warehouses=get_active_warehouses(),
                             alert_warehouse=alert_warehouse,
                             alert_warehouse_id=alert_warehouse_id,
                             pending_in=pending_in,
                             pending_out=pending_out,
                             pending_purchase=pending_purchase,
                             purchase_order_summary=purchase_order_summary,
                             today_in=today_in,
                             today_out=today_out,
                             today_date=today.isoformat(),
                             activity_warehouse=activity_warehouse,
                             recent_in=recent_in,
                             recent_out=recent_out,
                             in_progress_orders=in_progress_orders,
                             inbound_todo_parties=inbound_todo_parties,
                             out_progress_orders=out_progress_orders,
                             purchase_pending_orders=purchase_pending_orders,
                             recent_work_items=recent_work_items)
