"""单据分享的按需加载和单据抬头，不生成文件或发送。"""
from flask import abort
from models import InOrder, InOrderItem, Material, OutOrder, OutOrderItem
from routes.in_order import _in_order_print_title
from routes.out_order import _out_order_party_label, _out_order_title
from sqlalchemy.orm import joinedload, selectinload


def _share_order_labels(order, module_key):
    '''Match the original document heading and party across PDF and image output.'''
    business_type = getattr(order, 'business_type', None)
    if module_key == 'in_order':
        title = _in_order_print_title(order) if business_type else '入库单'
        if business_type in ('产品入库', '销售退货入库', '其他入库'):
            label = '退货客户' if business_type == '销售退货入库' else '客户'
            customer = getattr(order, 'customer', None)
            party = getattr(customer, 'name', customer)
        else:
            label = '供应商'
            party = getattr(getattr(order, 'supplier', None), 'name', None)
        return title, '入库明细', label, party or '-', '入库日期'

    title = _out_order_title(business_type)
    action = '领料' if title == '领料单' else '出库'
    party = order.customer or getattr(getattr(order, 'department', None), 'name', None)
    return title, action + '明细', _out_order_party_label(business_type), party or '-', action + '日期'


def _load_share_order(module_key, id):
    if module_key == 'in_order':
        return InOrder.query.options(
            joinedload(InOrder.supplier),
            joinedload(InOrder.operator),
            selectinload(InOrder.items).joinedload(InOrderItem.material).joinedload(Material.unit)
        ).get_or_404(id)
    if module_key == 'out_order':
        return OutOrder.query.options(
            joinedload(OutOrder.department),
            joinedload(OutOrder.operator),
            selectinload(OutOrder.items).joinedload(OutOrderItem.material).joinedload(Material.unit)
        ).get_or_404(id)
    abort(404)
