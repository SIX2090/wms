# -*- coding: utf-8 -*-
"""采购退货出库统一防错校验服务（D-01 / D-02）。

集中校验退货供应商（优先稳定 supplier_id，覆盖供应商改名）、原入库供应商、
来源采购入库单类型/状态、来源行归属、物料一致、原仓一致、可退量，以及开关
``purchase_return_requires_order`` 开启时的全入口有效来源复核。
"""
from __future__ import annotations


def _clean_positive_int(raw):
    """解析可选正整数标识；空值返回 (None, '')，非法格式返回 (None, 错误提示)。"""
    if raw is None:
        return None, ''
    text = str(raw).strip()
    if text == '' or text.lower() in ('none', 'null'):
        return None, ''
    if not (text.isascii() and text.isdecimal() and len(text) <= 18):
        return None, '标识符格式不正确'
    value = int(text)
    if value <= 0:
        return None, '标识符必须为正整数'
    return value, ''


def same_warehouse_identity(left_warehouse, right_warehouse):
    """按稳定仓库标识（Warehouse.id）比对两处仓库是否一致，兼容名称/编码写法。"""
    left_text = str(left_warehouse or '').strip()
    right_text = str(right_warehouse or '').strip()
    if not left_text and not right_text:
        return True
    if not left_text or not right_text:
        return False
    try:
        from services.warehouse_identity import resolve_warehouse_text
        left_wh = resolve_warehouse_text(left_text)
        right_wh = resolve_warehouse_text(right_text)
        if left_wh is not None and right_wh is not None:
            return left_wh.id == right_wh.id
    except Exception:
        pass
    return left_text == right_text


def resolve_purchase_return_supplier(raw_supplier_id, raw_customer_name):
    """解析采购退货出库单的退货供应商，返回 (supplier_obj, display_name, error_msg)。

    优先级：
    1. 若显式传入 ``supplier_id``：以稳定 ``Supplier.id`` 为准；若同时传入的名称
       精确命中另一家供应商，直接拒绝，防止 ID/名称错配；若命中同一家或原供应商已改名，
       统一按稳定 ``Supplier`` 档案处理。
    2. 若未传 ``supplier_id``（兼容旧客户端或历史手工退货）：按名称查找建档供应商，
       找到即绑定稳定 ``supplier_id``；未找到时保留原名称快照供后续无源/有源校验裁决。
    """
    from db import db
    from models import Supplier

    supplier_id, id_err = _clean_positive_int(raw_supplier_id)
    if id_err:
        return None, '', '退货供应商参数无效，请重新选择'
    customer_name = (raw_customer_name or '').strip()

    if supplier_id is not None:
        supplier = db.session.get(Supplier, supplier_id)
        if not supplier:
            return None, '', '所选退货供应商不存在，请重新选择'
        if customer_name and customer_name != supplier.name:
            conflict = Supplier.query.filter_by(name=customer_name).first()
            if conflict and conflict.id != supplier.id:
                return None, '', '退货供应商与所选供应商标识不一致，请重新选择退货供应商'
        return supplier, supplier.name, ''

    if not customer_name:
        return None, '', '采购退货出库单必须选择退货供应商'

    supplier = Supplier.query.filter_by(name=customer_name).first()
    if supplier:
        return supplier, supplier.name, ''
    return None, customer_name, ''


def _check_order_supplier_matches_source(out_order, source_in_order):
    """核对退货单供应商与来源采购入库单供应商是否一致（优先用稳定 supplier_id）。"""
    from db import db
    from models import Supplier

    has_supplier_attr = hasattr(out_order, 'supplier_id') or hasattr(out_order, 'customer')
    if not has_supplier_attr:
        return True, ''

    src_supplier_id = getattr(source_in_order, 'supplier_id', None)
    if src_supplier_id is None:
        return True, ''

    out_supplier_id = getattr(out_order, 'supplier_id', None)
    if out_supplier_id is not None:
        if int(out_supplier_id) != int(src_supplier_id):
            return (
                False,
                f'退货供应商与来源采购入库单 {source_in_order.order_no} 的供应商不一致，不能跨供应商退货',
            )
        return True, ''

    out_customer = (getattr(out_order, 'customer', None) or '').strip()
    if not out_customer:
        return False, '采购退货出库单必须指定与来源采购入库单一致的退货供应商'

    matched = Supplier.query.filter_by(name=out_customer).first()
    if matched is not None:
        if matched.id != src_supplier_id:
            return (
                False,
                f'退货供应商与来源采购入库单 {source_in_order.order_no} 的供应商不一致，不能跨供应商退货',
            )
        return True, ''

    src_supplier = getattr(source_in_order, 'supplier', None)
    if src_supplier is None:
        src_supplier = db.session.get(Supplier, src_supplier_id)
    src_name = (src_supplier.name if src_supplier else '').strip()
    if not src_name or out_customer != src_name:
        return (
            False,
            f'退货供应商与来源采购入库单 {source_in_order.order_no} 的供应商不一致，不能跨供应商退货',
        )
    return True, ''


def validate_purchase_return_order(out_order, *, check_requires_order=False):
    """采购退货出库全要素校验（保存、编辑、单张/批量/手机完成共用）。

    校验维度：
    1. 开关 ``purchase_return_requires_order`` 开启且 ``check_requires_order=True`` 时，
       要求存在有效来源采购入库单且每条明细行均关联有效来源采购入库行（含开关开启前
       遗留的无来源草稿；手工采购入库单本身仍允许无采购订单）。
    2. 来源采购入库单必须存在且 ``business_type == '采购入库'``、``status == 'completed'``；
       来源行物料必须与退货行物料一致。
    3. 聚合后的行级退货数量不得超过原采购入库行剩余可退数量。
    4. 退货供应商必须与来源采购入库单供应商一致（稳定 ``supplier_id`` 优先，覆盖改名），
       且禁止混入不同供应商的来源入库单。
    5. 退货仓库必须与来源采购入库单原仓一致（按稳定仓库标识比对），且禁止混仓退货。
    """
    from sqlalchemy.orm import selectinload
    from core.settings import purchase_return_requires_order
    from db import db
    from models import InOrder, InOrderItem
    from services.document_detail import _purchase_returned_quantity_by_source_item
    from utils import STOCK_COMPARE_EPSILON, round_to_2_decimals

    if not out_order:
        return True, ''

    items = list(getattr(out_order, 'items', None) or [])
    requires_order = bool(check_requires_order and purchase_return_requires_order())

    header_source_id = getattr(out_order, 'source_in_order_id', None)
    source_item_ids = [
        item.source_in_order_item_id
        for item in items
        if getattr(item, 'source_in_order_item_id', None)
    ]

    if requires_order:
        if not items or (not header_source_id and not source_item_ids):
            return (
                False,
                '采购退货必须关联来源采购入库单（如需免关联，请在系统设置关闭「采购退货必须关联订单」）',
            )
        if any(not getattr(item, 'source_in_order_item_id', None) for item in items):
            return (
                False,
                '采购退货明细必须逐行关联来源采购入库行（如需免关联，请在系统设置关闭「采购退货必须关联订单」）',
            )

    if not source_item_ids and not header_source_id:
        return True, ''

    header_source = None
    if header_source_id:
        header_source = InOrder.query.options(
            selectinload(InOrder.supplier),
        ).filter(InOrder.id == header_source_id).first()
        if (not header_source or header_source.business_type != '采购入库'
                or header_source.status != 'completed'):
            return False, '采购退货来源必须是已完成的采购入库单，请先核对或恢复来源单据'

    in_items = {}
    if source_item_ids:
        in_items = {
            ii.id: ii
            for ii in InOrderItem.query.options(
                selectinload(InOrderItem.in_order).selectinload(InOrder.supplier),
            ).filter(InOrderItem.id.in_(source_item_ids)).all()
        }

    requested = {}
    source_orders_by_id = {}
    if header_source is not None:
        source_orders_by_id[header_source.id] = header_source

    for item in items:
        sid = getattr(item, 'source_in_order_item_id', None)
        if not sid:
            continue
        ii = in_items.get(sid)
        if not ii:
            # AUD-030：明细行显式携带的来源采购入库行不存在时必须拦截，不再静默放行
            return False, '来源采购入库明细不存在，请重新关联来源'
        if (not ii.in_order or ii.in_order.business_type != '采购入库'
                or ii.in_order.status != 'completed'):
            return False, '采购退货来源必须是已完成的采购入库单，请先核对或恢复来源单据'
        item_material_id = getattr(item, 'material_id', None)
        if item_material_id is not None and ii.material_id != item_material_id:
            return False, '退货明细物料与来源采购入库行物料不一致，不能退货'
        source_orders_by_id[ii.in_order.id] = ii.in_order
        requested[sid] = round_to_2_decimals(requested.get(sid, 0) + (item.quantity or 0))

    # 先校验可退数量，保持超退报错语义清晰并兼容既有超退回归断言。
    returned_map = _purchase_returned_quantity_by_source_item(list(requested.keys()))
    for sid, return_qty in requested.items():
        ii = in_items.get(sid)
        if not ii:
            continue
        returned = round_to_2_decimals(returned_map.get(sid, 0))
        remaining = round_to_2_decimals((ii.quantity or 0) - returned)
        if return_qty - remaining > STOCK_COMPARE_EPSILON:
            io_no = ii.in_order.order_no if ii.in_order else f'item#{sid}'
            return False, f'退货数量 {return_qty:.2f} 超过采购入库单 {io_no} 的可退数量 {remaining:.2f}'

    checked_orders = list(source_orders_by_id.values())
    if not checked_orders:
        return True, ''

    # 校验多来源单间供应商与仓库一致性，禁止跨供应商或跨仓混单退货。
    seen_supplier_ids = {
        src.supplier_id for src in checked_orders if getattr(src, 'supplier_id', None) is not None
    }
    if len(seen_supplier_ids) > 1:
        return False, '退货明细包含多个不同供应商的采购入库单，不能混单退货'

    first_src_warehouse = None
    for src in checked_orders:
        src_wh = (getattr(src, 'warehouse', None) or '').strip()
        if not src_wh:
            continue
        if first_src_warehouse is None:
            first_src_warehouse = src_wh
        elif not same_warehouse_identity(first_src_warehouse, src_wh):
            return False, '退货明细包含多个不同仓库的采购入库单，不能混仓退货'

    # 校验退货供应商与来源入库单供应商一致（稳定 supplier_id 优先，覆盖供应商改名）。
    for src in checked_orders:
        sup_ok, sup_msg = _check_order_supplier_matches_source(out_order, src)
        if not sup_ok:
            return False, sup_msg

    # 校验退货仓库与来源采购入库单原仓一致（按稳定仓库标识比对）。
    if hasattr(out_order, 'warehouse'):
        out_wh = (getattr(out_order, 'warehouse', None) or '').strip()
        for src in checked_orders:
            src_wh = (getattr(src, 'warehouse', None) or '').strip()
            if src_wh and (not out_wh or not same_warehouse_identity(out_wh, src_wh)):
                return (
                    False,
                    f'采购退货仓库（{out_wh or "未指定"}）必须与来源采购入库单 {src.order_no} 的入库仓库（{src_wh}）一致，不能跨仓退货',
                )

    return True, ''
