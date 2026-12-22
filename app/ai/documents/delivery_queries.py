"""AI-R06 送货通知的采购订单候选、来源行余量及联合匹配查询。"""
from datetime import date
import logging

from sqlalchemy import or_
from sqlalchemy.orm import joinedload, selectinload

from models import Material, PurchaseOrder, PurchaseOrderItem, Supplier
from utils import STOCK_COMPARE_EPSILON, round_to_2_decimals


def _ai_purchase_match_qty_map(matched):
    qty_by_material = {}
    for row in matched or []:
        material = row.get('material')
        if not material:
            continue
        qty_by_material[material.id] = round_to_2_decimals(qty_by_material.get(material.id, 0) + (row.get('quantity') or 0))
    return {mid: qty for mid, qty in qty_by_material.items() if qty > 0}


def _ai_find_purchase_order_candidates_for_matches(matched, limit=5):
    qty_by_material = _ai_purchase_match_qty_map(matched)
    if not qty_by_material:
        return []
    material_ids = set(qty_by_material.keys())
    orders = PurchaseOrder.query.options(
        joinedload(PurchaseOrder.supplier),
        selectinload(PurchaseOrder.items).joinedload(PurchaseOrderItem.material),
    ).join(PurchaseOrderItem).filter(
        PurchaseOrder.status.in_(('pending', 'partial', 'open')),
        PurchaseOrderItem.material_id.in_(material_ids),
    ).order_by(PurchaseOrder.expected_date.asc().nullslast(), PurchaseOrder.date.asc(), PurchaseOrder.id.asc()).limit(50).all()
    candidates = []
    for order in orders:
        submitted = {}
        score = 0
        for material_id, need_qty in qty_by_material.items():
            remaining = []
            for item in order.items or []:
                if item.material_id != material_id:
                    continue
                remain_qty = round_to_2_decimals((item.quantity or 0) - (item.received_quantity or 0))
                if remain_qty > 0:
                    remaining.append((item, remain_qty))
            if not remaining:
                submitted = None
                break
            exact = next(((item, remain) for item, remain in remaining if abs(remain - need_qty) <= STOCK_COMPARE_EPSILON), None)
            item, remain_qty = exact or remaining[0]
            receive_qty = need_qty
            if receive_qty - remain_qty > STOCK_COMPARE_EPSILON:
                submitted = None
                break
            submitted[item.id] = receive_qty
            score += 3 if exact else 1
        if submitted:
            candidates.append({'order': order, 'submitted_qty_by_id': submitted, 'score': score})
    candidates.sort(key=lambda row: (-row['score'], row['order'].expected_date or date.max, row['order'].date or date.max, row['order'].id))
    return candidates[:limit]

# AI_TASK: AI-R06
# ORM adapter：把 PurchaseOrder ORM 查询结果转成 delivery_matcher 的纯数据结构
def _ai_purchase_order_to_info(order):
    """把 PurchaseOrder ORM 对象转成 PurchaseOrderInfo 纯数据结构。"""
    from ai.documents.delivery_matcher import PurchaseOrderInfo, PurchaseOrderLineInfo
    supplier_name = ''
    try:
        if order.supplier:
            supplier_name = order.supplier.name or ''
    except Exception:  # noqa: BLE001
        pass
    lines = tuple(
        PurchaseOrderLineInfo(
            line_id=item.id,
            material_id=item.material_id or 0,
            material_code=(item.material.code if item.material else '') or '',
            material_name=(item.material.name if item.material else '') or '',
            material_spec=(item.material.spec if item.material else '') or '',
            quantity=float(item.quantity or 0),
            received_quantity=float(item.received_quantity or 0),
        )
        for item in (order.items or [])
    )
    expected_date_str = ''
    try:
        if order.expected_date:
            expected_date_str = order.expected_date.strftime('%Y-%m-%d') if hasattr(order.expected_date, 'strftime') else str(order.expected_date)[:10]
    except Exception:  # noqa: BLE001
        pass
    return PurchaseOrderInfo(
        order_id=order.id,
        order_no=order.order_no or '',
        supplier_id=(order.supplier_id or 0),
        supplier_name=supplier_name,
        status=order.status or 'pending',
        expected_date=expected_date_str,
        lines=lines,
    )


def _ai_query_open_purchase_orders_for_delivery(supplier_name, material_codes):
    """联合匹配注入回调：按供应商名称 + 物料编码/名称查开放采购订单。

    Args:
        supplier_name: 送货通知提取的供应商名称
        material_codes: 物料编码与名称的合并列表
    """
    try:
        # 先按物料编码查 Material.id 集合
        material_ids = set()
        code_or_name_list = [c for c in material_codes if c]
        if not code_or_name_list:
            return []
        materials = Material.query.filter(
            or_(
                Material.code.in_(code_or_name_list),
                Material.name.in_(code_or_name_list),
            )
        ).all()
        for m in materials:
            material_ids.add(m.id)
        if not material_ids:
            return []

        query = PurchaseOrder.query.options(
            joinedload(PurchaseOrder.supplier),
            selectinload(PurchaseOrder.items).joinedload(PurchaseOrderItem.material),
        ).join(PurchaseOrderItem).filter(
            PurchaseOrder.status.in_(('pending', 'partial', 'open')),
            PurchaseOrderItem.material_id.in_(material_ids),
        )
        # 供应商名称过滤（如果有）
        if supplier_name:
            try:
                query = query.join(Supplier, PurchaseOrder.supplier_id == Supplier.id).filter(
                    or_(
                        Supplier.name.like(f'%{supplier_name}%'),
                        Supplier.name.ilike(f'%{supplier_name}%'),
                    )
                )
            except Exception:  # noqa: BLE001 - 供应商关联查询失败不阻塞
                pass
        orders = query.order_by(
            PurchaseOrder.expected_date.asc().nullslast(),
            PurchaseOrder.date.asc(),
            PurchaseOrder.id.asc(),
        ).limit(20).all()
        return [_ai_purchase_order_to_info(o) for o in orders]
    except Exception as exc:  # noqa: BLE001 - 查询失败返回空，不阻塞主流程
        logging.getLogger('app').warning(f'查询开放采购订单异常: {exc}')
        return []


def _ai_query_purchase_order_by_no(order_no):
    """联合匹配注入回调：按订单号精确查采购订单（含关闭订单，用于差异展示）。"""
    if not order_no:
        return None
    try:
        order = PurchaseOrder.query.options(
            joinedload(PurchaseOrder.supplier),
            selectinload(PurchaseOrder.items).joinedload(PurchaseOrderItem.material),
        ).filter(PurchaseOrder.order_no == order_no).first()
        if not order:
            return None
        return _ai_purchase_order_to_info(order)
    except Exception as exc:  # noqa: BLE001
        logging.getLogger('app').warning(f'按订单号查询采购订单异常: {exc}')
        return None
