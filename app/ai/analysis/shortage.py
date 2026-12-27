"""阶段4：缺料分析工具。

识别当前库存不足且有未满足需求的物料。
AI_FIX_TASK: AI-C01-FIX-TRANSIT-20261227-001
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Optional

logger = logging.getLogger(__name__)


def stock_demand_reply(message, material_id, warehouse, quantity, current, unit):
    """分别回答即时领用和按期采购。只有采购权限不足时返回 None。"""
    from ai.read_answers import can_query
    from ai.read_scope import _number

    if quantity is None:
        return '请明确本次需求数量，安全库存不能代替本次需求判断。'
    if (not re.search(r'在途|未转订单的请购|采购净缺口', message)
            or re.search(r'(?:不|别|无需)(?:要)?(?:扣|减|计|算|考虑|含)', message)):
        shortage = max(quantity - current, Decimal(0))
        return (f'本次需求 {_number(quantity)}{unit}，缺口 {_number(shortage)}{unit}，'
                + ('库存不足。' if shortage > 0 else '数量足够。'))
    if not can_query('purchase_insights'):
        return None

    # 到货承诺不能当成现在可以领取的库存。
    from services.purchase_execution import unplaced_request_quantities
    from services.purchase_followup import allocate_purchase_supply, purchase_followup_supply

    dates = re.findall(r'(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)', message)
    try:
        required = date.fromisoformat(dates[0]) if len(dates) == 1 else None
    except ValueError:
        required = None
    today = date.today()
    if required is None or required < today:
        return '请提供一个有效的需料日期（年-月-日，今天或以后），才能按期核对在途采购。'
    if Decimal(str(round(float(quantity), 4))) != quantity or current < 0:
        return '需求精度或库存数量异常，无法判断采购缺口，请先人工核对。'
    ids = {material_id}
    plans, _ = purchase_followup_supply(ids, warehouse)
    demand = dict(id=1, material_id=material_id, quantity=float(quantity), required_date=required)
    row, = allocate_purchase_supply([demand], {material_id: float(current)}, plans, today=today)
    pending = unplaced_request_quantities(ids, warehouse).get(material_id, 0)
    additional = max(Decimal(str(row['shortage'])) - Decimal(str(pending)), Decimal(0))
    return (f'按 {required} 单仓单料试算，需求 {_number(quantity)}{unit}。'
            f'已实收的部分已计入库存，不重复抵扣。按期在途 {_number(row["arrival_quantity"])}{unit}可抵扣，'
            f'净缺口 {_number(row["shortage"])}{unit}。未转订单的请购 {_number(pending)}{unit}，'
            f'尚需新增请购 {_number(additional)}{unit}。未分配其他工单需求，请按合同核对后再办理。')


def shortage_analysis(
    db=None,
    Material=None,
    Stock=None,
    OutOrder=None,
    OutOrderItem=None,
    PurchaseOrder=None,
    PurchaseOrderItem=None,
    limit: int = 50,
) -> dict[str, Any]:
    """缺料分析。

    Args:
        db: 数据库会话
        Material: Material模型
        Stock: Stock模型
        OutOrder: OutOrder模型
        OutOrderItem: OutOrderItem模型
        PurchaseOrder: PurchaseOrder模型
        PurchaseOrderItem: PurchaseOrderItem模型
        limit: 返回物料数量限制

    Returns:
        包含 shortage_count / materials 的字典
    """
    if db is None or Material is None or Stock is None:
        return {
            'shortage_count': 0,
            'materials': [],
        }

    result = {
        'shortage_count': 0,
        'materials': [],
    }

    try:
        materials = Material.query.filter(Material.min_stock.isnot(None)).limit(limit).all()

        for m in materials:
            stock = Stock.query.filter_by(material_id=m.id).first()
            current_qty = stock.quantity if stock else 0

            # 只处理低于最低库存的物料（比较对象是 min_stock）
            if current_qty >= m.min_stock:
                continue

            # 计算待出库量
            pending_out = 0
            if OutOrder and OutOrderItem:
                pending_out = db.session.query(
                    db.func.coalesce(db.func.sum(OutOrderItem.quantity), 0)
                ).join(OutOrder).filter(
                    OutOrderItem.material_id == m.id,
                    OutOrder.status == 'pending',
                ).scalar() or 0

            # 计算未到货采购量
            open_po = 0
            if PurchaseOrder and PurchaseOrderItem:
                po_items = PurchaseOrderItem.query.join(PurchaseOrder).filter(
                    PurchaseOrderItem.material_id == m.id,
                    PurchaseOrder.status.in_(['submitted', 'approved']),
                ).all()
                open_po = sum(
                    (item.quantity or 0) - (item.received or 0)
                    for item in po_items
                )

            # 净缺口 = 最低库存 - 当前库存 - 未到货 + 待出库
            net_shortage = m.min_stock - current_qty - open_po + pending_out

            if net_shortage > 0:
                result['shortage_count'] += 1
                result['materials'].append({
                    'material_id': m.id,
                    'code': m.code,
                    'name': m.name,
                    'current_qty': current_qty,
                    'min_stock': m.min_stock,
                    'pending_out': pending_out,
                    'open_po': open_po,
                    'net_shortage': round(net_shortage, 2),
                    'unit': m.unit.name if hasattr(m, 'unit') and m.unit else '',
                })

        # 按净缺口降序排序
        result['materials'].sort(key=lambda x: x['net_shortage'], reverse=True)

    except Exception as e:
        logger.warning('Shortage analysis failed: %s', e)

    return result
