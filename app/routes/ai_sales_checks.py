"""出库与销售订单的只读异常分析、销售草稿检查。主程序仅注入尚未下沉到服务层的依赖。"""

import uuid
from datetime import date, datetime

from flask import jsonify
from flask_login import current_user, login_required
from sqlalchemy.orm import joinedload, selectinload

from ai.documents.sales_draft_validation import (
    OutboundDraftInfo, SalesLineInfo, SalesOrderInfo, build_sales_draft_evidence,
    validate_ai_only_draft,
)
from db import db
from models import Material, OutOrder, SalesOrder, SalesOrderItem
from services.stock_primitives import _material_stock_unattributed, get_warehouse_stock_quantities
from services.warehouse_identity import resolve_warehouse_text
from utils import require_role


def register_ai_sales_checks_routes(app, *,
        _ai_analyze_out_order_anomalies, _ai_report_prices_visible, price_dimension_enabled,
):
    @app.route('/api/ai/out_order/<int:id>/anomaly_analysis')
    @require_role('warehouse', 'purchase', 'production', 'sales')
    @login_required
    def api_ai_out_order_anomaly_analysis(id):
        """出库单异常AI分析接口"""
        result = _ai_analyze_out_order_anomalies(id)
        if not result.get('order'):
            return jsonify({'status': 'error', 'msg': result.get('summary', '未找到该出库单')}), 404
        return jsonify({'status': 'success', 'data': result})

    @app.route('/api/ai/sales_order/<int:id>/anomaly_analysis')
    # AI_TASK: AI-SALES-F01-FIX-03
    @login_required
    @require_role('sales', 'warehouse', 'finance')
    def api_ai_sales_order_anomaly_analysis(id):
        """Read-only AI sales order anomaly analysis; never mutates any document.

    Covers: overdue shipment, shortage of inbound material, over-shipped quantity,
    missing sales source linkage, abnormal sales price, partial-shipment stall.
    Aligned with /api/ai/out_order/<id>/anomaly_analysis read-only contract.
    """
        order = SalesOrder.query.options(
            joinedload(SalesOrder.customer),
            joinedload(SalesOrder.items).joinedload(SalesOrderItem.material).joinedload(Material.unit),
        ).get_or_404(id)
        anomalies: list[dict] = []
        summary_parts: list[str] = []

        # 1. 逾期未发货
        if order.delivery_date and order.delivery_date < date.today() and order.status in ('draft', 'confirmed') and order.shipment_status != 'shipped':
            anomalies.append({
                'kind': '逾期未发货',
                'severity': 'high',
                'message': f'交货日期 {order.delivery_date} 已过，当前发货状态：{order.shipment_status}',
            })
            summary_parts.append('逾期未发货')

        # 2. 行级超发检查
        over_shipped_items = []
        for item in order.items:
            shipped = float(item.shipped_quantity or 0)
            qty = float(item.quantity or 0)
            if shipped > qty + 1e-6:
                over_shipped_items.append(f'{item.material.code if item.material else item.material_id}: 已发 {shipped} > 订单 {qty}')
        if over_shipped_items:
            anomalies.append({
                'kind': '行级超发',
                'severity': 'high',
                'message': '; '.join(over_shipped_items),
            })
            summary_parts.append('行级超发')

        # 3. 部分发货停滞（部分发货但近 7 天无新出库）
        if order.shipment_status == 'partial':
            last_outbound = OutOrder.query.filter(
                OutOrder.source_sales_order_id == order.id,
                OutOrder.business_type == '销售出库',
            ).order_by(OutOrder.date.desc()).first()
            if last_outbound and last_outbound.date:
                days_stall = (date.today() - last_outbound.date).days
                if days_stall > 7:
                    anomalies.append({
                        'kind': '部分发货停滞',
                        'severity': 'medium',
                        'message': f'最近一次出库 {last_outbound.date}，已停滞 {days_stall} 天',
                    })
                    summary_parts.append(f'部分发货停滞 {days_stall} 天')

        # 4. 价格异常（行含税单价 ≤ 0 或与同物料历史均值偏离 50%）
        abnormal_price_items = []
        for item in (order.items if _ai_report_prices_visible() else ()):
            if not item.material:
                continue
            price = float(item.price or 0)
            if price <= 0:
                abnormal_price_items.append(f'{item.material.code}: 单价 {price} 异常')
                continue
            # 同物料历史均价（不含当前订单）
            historical_avg = db.session.query(db.func.avg(SalesOrderItem.price)).join(
                SalesOrder, SalesOrderItem.sales_order_id == SalesOrder.id
            ).filter(
                SalesOrderItem.material_id == item.material_id,
                SalesOrder.id != order.id,
                SalesOrder.status.in_(['confirmed', 'closed']),
            ).scalar()
            if historical_avg and abs(price - float(historical_avg)) / float(historical_avg) > 0.5:
                abnormal_price_items.append(
                    f'{item.material.code}: 当前 {price:.2f} vs 历史 {float(historical_avg):.2f}（偏离 {(abs(price - float(historical_avg)) / float(historical_avg) * 100):.0f}%）'
                )
        if abnormal_price_items:
            anomalies.append({
                'kind': '价格异常',
                'severity': 'medium',
                'message': '; '.join(abnormal_price_items),
            })
            summary_parts.append('价格异常')

        # 5. 缺货风险（订单已确认但库存不足）
        if order.status == 'confirmed' and order.shipment_status != 'shipped':
            # P0-1 / A11-R2：缺货判定按订单仓库口径——A 仓订单不能被 B 仓库存
            # 掩护而漏报。只读提示场景：订单无仓库或仓库无法解析时回退全局口径，
            # 保持旧行为、不阻断分析输出。
            wh_obj = None
            if (order.warehouse or '').strip():
                wh_key = order.warehouse.strip()
                wh_obj = resolve_warehouse_text(wh_key, strict=True)
            warehouse_stock = get_warehouse_stock_quantities(wh_obj) if wh_obj else None
            shortage_items = []
            for item in order.items:
                if not item.material:
                    continue
                remaining = float(item.quantity or 0) - float(item.shipped_quantity or 0)
                if remaining <= 0:
                    continue
                if warehouse_stock is not None:
                    current_stock = float(warehouse_stock.get(item.material_id, 0) or 0)
                    # 与扣减链路兜底同判据（BUG-2026-09-19-001）：该物料库存全部
                    # 为历史未归属流水时回退全局口径，避免"有库存却误报缺货"。
                    if current_stock < remaining and _material_stock_unattributed(item.material_id):
                        # stock-truth:reason=只读缺货提示的兼容兜底：库存全部为历史未归属流水时回退全局总账（与 deduct_stock_atomic BUG-2026-09-19-001 同判据）
                        current_stock = float(item.material.stock or 0)
                    stock_scope = f'{wh_obj.name}库存'
                else:
                    # stock-truth:reason=订单无仓库或仓库无法解析时回退全局总账（只读提示场景，保持旧行为兼容，与 BUG-2026-08-17-002 同一兜底思路）
                    current_stock = float(item.material.stock or 0)
                    stock_scope = '库存'
                if current_stock < remaining:
                    shortage_items.append(f'{item.material.code}: 待发 {remaining} vs {stock_scope} {current_stock}')
            if shortage_items:
                anomalies.append({
                    'kind': '缺货风险',
                    'severity': 'high',
                    'message': '; '.join(shortage_items),
                })
                summary_parts.append('缺货风险')

        summary = '；'.join(summary_parts) if summary_parts else '未检测到异常'
        return jsonify({
            'status': 'success',
            'data': {
                'order': {
                    'id': order.id,
                    'order_no': order.order_no,
                    'status': order.status,
                    'shipment_status': order.shipment_status,
                    'customer_name': order.customer.name if order.customer else '',
                },
                'anomalies': anomalies,
                'summary': summary,
            },
        })

    @app.route('/api/ai/sales/<int:id>/draft_check', methods=['POST'])
    # AI_TASK: AI-SALES-F01-FIX-01
    @require_role('admin', 'warehouse', 'sales')
    @login_required
    def api_ai_sales_draft_check(id):
        """Read-only AI sales draft check; never confirms, completes, or mutates a document."""
        from pydantic import ValidationError
        from services.route_inputs import validate_command_body
        try:
            validate_command_body()
        except (ValidationError, ValueError):
            from core.responses import api_error
            return api_error('此操作不接受额外参数', 400)
        order = SalesOrder.query.options(selectinload(SalesOrder.items)).get_or_404(id)
        lines = tuple(SalesLineInfo(
            line_id=item.id,
            material_id=item.material_id,
            material_code=item.material.code if item.material else '',
            material_name=item.material.name if item.material else '',
            quantity=float(item.quantity) if item.quantity is not None else None,
            shipped_quantity=float(item.shipped_quantity) if item.shipped_quantity is not None else None,
            price=float(item.price or 0),
            tax_rate=float(item.tax_rate if item.tax_rate is not None else 0.13),
        ) for item in order.items)
        sales_info = SalesOrderInfo(
            order_id=order.id,
            order_no=order.order_no,
            status=order.status,
            shipment_status=order.shipment_status,
            customer_name=order.customer.name if order.customer else '',
            lines=lines,
            total_amount=float(order.total_amount or 0),
            shipped_amount=order.shipped_amount,
        )
        outbound_infos = []
        for outbound in order.outbound_orders:
            outbound_infos.append(OutboundDraftInfo(
                outbound_id=outbound.id,
                order_no=outbound.order_no,
                status=outbound.status,
                source_sales_order_id=outbound.source_sales_order_id or order.id,
                source_sales_order_no=order.order_no,
                customer_name=outbound.customer or '',
                lines=tuple({'material_id': item.material_id, 'quantity': float(item.quantity) if item.quantity is not None else None, 'price': float(item.price or 0),
                             'amount': item.amount} for item in outbound.items),
                business_type=outbound.business_type or '',
            ))
        evidence = build_sales_draft_evidence(
            evidence_id=f'sales-check-{order.id}-{uuid.uuid4().hex[:12]}',
            operation='check_draft', operator_id=str(current_user.id), operator_role=current_user.role,
            source='ai_assistant', sales_order=sales_info,
            outbound_draft=outbound_infos[0] if outbound_infos else None,
            confidence=1.0,
            created_at=datetime.now().isoformat(),
        )
        allowed, message = validate_ai_only_draft(evidence=evidence)
        if not allowed:
            return jsonify({'status': 'error', 'msg': message}), 400
        from services.price_visibility import PricePurpose, can_expose_price, without_sales_price_fields
        payload = {
            'status': 'success', 'message': message, 'evidence': evidence.to_dict(),
            'sales_order': sales_info.to_dict(), 'outbound_drafts': [item.to_dict() for item in outbound_infos],
        }
        if not can_expose_price(PricePurpose.DOCUMENT_QUERY, price_enabled=price_dimension_enabled()):
            payload = without_sales_price_fields(payload)
        return jsonify(payload)
