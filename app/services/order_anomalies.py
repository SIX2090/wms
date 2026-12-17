"""出入库历史异常提示；仅查询，不改变库存和单据状态。"""

from datetime import date

from sqlalchemy.orm import selectinload

from models import InOrder, OutOrder


def _check_in_order_anomalies(order):
    """同日同往来方，表头关键字段及全部明细一致才提醒（R2-ISSUE-006）。"""
    from services.document_duplicate import documents_match_for_duplicate_warning, duplicate_order_warning, is_within_duplicate_check_window

    anomalies = []
    if not order.items:
        return anomalies

    today = date.today()

    # 整单重复检测：近 7 天内同日同供应商，仅完整业务内容一致才提醒
    if order.supplier_id and is_within_duplicate_check_window(order.date, today):
        order_material_ids = {oi.material_id for oi in order.items if oi.material_id}
        if order_material_ids:
            today_orders = (
                InOrder.query
                .options(selectinload(InOrder.items))
                .filter(
                    InOrder.date == order.date,
                    InOrder.supplier_id == order.supplier_id,
                    InOrder.id != order.id
                )
                .all()
            )
            for to in today_orders:
                if documents_match_for_duplicate_warning(order, to):
                    anomalies.append(duplicate_order_warning(order, to))

    return anomalies


def _check_out_order_anomalies(order):
    """同日同往来方，表头关键字段及全部明细一致才提醒（R2-ISSUE-006）。"""
    from services.document_duplicate import documents_match_for_duplicate_warning, duplicate_order_warning, is_within_duplicate_check_window

    anomalies = []
    if not order.items:
        return anomalies

    today = date.today()

    # 整单重复检测：近 7 天内同日同客户/部门，仅完整业务内容一致才提醒
    if is_within_duplicate_check_window(order.date, today):
        order_material_ids = {oi.material_id for oi in order.items if oi.material_id}
        if not order_material_ids:
            return anomalies
        today_orders = OutOrder.query.options(selectinload(OutOrder.items)).filter(
            OutOrder.date == order.date,
            OutOrder.id != order.id
        )
        # 按客户或部门过滤（OutOrder 使用 customer 字符串字段，非 customer_id 外键）
        customer_name = getattr(order, 'customer', None)
        if customer_name:
            today_orders = today_orders.filter(OutOrder.customer == customer_name)
        elif order.department_id:
            today_orders = today_orders.filter(OutOrder.department_id == order.department_id)
        else:
            today_orders = None  # 无客户/部门信息时不检测重复

        if today_orders:
            today_orders = today_orders.all()
            for to in today_orders:
                if documents_match_for_duplicate_warning(order, to):
                    anomalies.append(duplicate_order_warning(order, to))

    return anomalies
