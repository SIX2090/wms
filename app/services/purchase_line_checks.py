"""采购申请、收货和退货校验。"""

from core.settings import purchase_in_order_requires_order
from services.document_detail import _purchase_returned_quantity_by_source_item
from services.purchase_fulfillment import should_block_purchase_over_receive
from utils import round_to_2_decimals, STOCK_COMPARE_EPSILON


def purchase_request_item_has_material(item):
    return bool(
        getattr(item, 'material_id', None) or
        (getattr(item, 'material_code', None) or '').strip() or
        (getattr(item, 'material_name', None) or '').strip()
    )


def purchase_request_item_data_has_material(item_data):
    if not isinstance(item_data, dict):
        return False
    return bool(
        item_data.get('material_id') or
        (item_data.get('material_code') or item_data.get('code') or '').strip() or
        (item_data.get('material_name') or item_data.get('name') or '').strip()
    )


def is_purchase_in_order(order):
    return (getattr(order, 'business_type', None) or '采购入库') == '采购入库'


def validate_purchase_in_order_source(order):
    if not order or not is_purchase_in_order(order) or not purchase_in_order_requires_order():
        return True, None
    items = list(order.items or [])
    if not items:
        return True, None
    if any(not item.source_purchase_order_item_id for item in items):
        return False, '采购入库必须关联采购订单，请从采购订单下推或选单生成入库单'
    return True, None


def validate_purchase_receive_quantity(source_item, receive_qty, material_code=None):
    if source_item and (not source_item.material or source_item.material.status == 'inactive'):
        return False, f'物料 {material_code or source_item.material_id} 不存在或已停用，不能收货'
    if not source_item or not should_block_purchase_over_receive():
        return True, None
    remain_qty = round_to_2_decimals((source_item.quantity or 0) - (source_item.received_quantity or 0))
    if receive_qty - remain_qty > STOCK_COMPARE_EPSILON:
        code = material_code or (source_item.material.code if source_item.material else source_item.material_id)
        return False, f'物料 {code} 入库数量不能大于采购单未入库数量'
    return True, None


def validate_purchase_return_quantity(in_item, return_qty, material_code=''):
    """P1-7：保存退货出库行时校验退货量 ≤ 原采购入库行可退数量。

    可退数量 = 原行 quantity − 已退量聚合（不含当前 pending 单）。
    返回 (ok, error_msg)。
    """
    if not in_item:
        return False, '来源采购入库明细不存在'
    if (not in_item.in_order or in_item.in_order.business_type != '采购入库'
            or in_item.in_order.status != 'completed'):
        return False, '采购退货来源必须是已完成的采购入库单，请先核对或恢复来源单据'
    returned_map = _purchase_returned_quantity_by_source_item([in_item.id])
    returned = round_to_2_decimals(returned_map.get(in_item.id, 0))
    remaining = round_to_2_decimals((in_item.quantity or 0) - returned)
    qty = round_to_2_decimals(return_qty or 0)
    if qty - remaining > STOCK_COMPARE_EPSILON:
        io_no = in_item.in_order.order_no if in_item.in_order else f"item#{in_item.id}"
        suffix = f'（物料 {material_code}）' if material_code else ''
        return False, f'退货数量 {qty:.2f} 超过采购入库单 {io_no} 的可退数量 {remaining:.2f}{suffix}'
    return True, ''


def purchase_return_remaining_check(out_order, *, check_requires_order=False):
    """P1-7 / D-01 / D-02：采购退货出库整单防错真闸（保存/编辑/单张/批量/手机完成共用）。

    委托至 ``services.purchase_return_validation.validate_purchase_return_order``：
    核对退货供应商（稳定 supplier_id 优先，覆盖改名）、原入库供应商、来源行、
    物料、原仓、来源单状态/类型及可退量；``check_requires_order=True`` 时在开关
    ``purchase_return_requires_order`` 开启下拒绝整单或行级无来源退货草稿。
    返回 (ok, error_msg)。
    """
    from services.purchase_return_validation import validate_purchase_return_order
    return validate_purchase_return_order(out_order, check_requires_order=check_requires_order)
