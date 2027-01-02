"""AI-C12 供应商画像，调用方先确认采购洞察权限并选定供应商。"""
from datetime import date

from flask import url_for
from sqlalchemy import func

from db import db
from models import InOrder, Material, PurchaseOrder, PurchaseOrderItem, Unit
# AI_FIX_TASK: AI-C01-FIX-ABILITY-20270101
from services.purchase_monitor import (
    get_purchase_in_transit, pending_purchase_lines, purchase_due_orders, purchase_order_overdue_filter,
    purchase_order_status_label,
)
from utils import round_to_2_decimals


def _pending_order_quantities():
    """每个采购单按计量单位合计待收，交期取仍有待收量的最早分段。"""
    base, segments = pending_purchase_lines()
    return (base.outerjoin(Material, Material.id == PurchaseOrderItem.material_id)
            .outerjoin(Unit, Unit.id == Material.unit_id)
            .with_entities(PurchaseOrder.supplier_id, PurchaseOrder.id, Unit.name,
                           func.min(segments.due), func.sum(segments.qty))
            .group_by(PurchaseOrder.supplier_id, PurchaseOrder.id, Unit.name))


def _unit_quantities_text(quantities):
    from ai.read_scope import _number
    return '、'.join(f'{_number(round(value, 4))}{unit or "未填单位"}' for unit, value in quantities.items()) or '0'


def build_supplier_profile(supplier, *, prices_visible):
    """在当前请求内生成画像正文、卡片和操作链接，金额权限也决定排名方式。"""
    today_value = date.today()
    po_query = PurchaseOrder.query.filter(PurchaseOrder.supplier_id == supplier.id)
    total_po_count = po_query.count()
    opened = po_query.filter(PurchaseOrder.status.in_(('pending', 'partial')))
    open_count = opened.count()
    overdue_count = opened.filter(purchase_order_overdue_filter(today_value)).count()
    preview = purchase_due_orders().filter(PurchaseOrder.supplier_id == supplier.id).limit(5).all()
    preview_ids = [order.id for order, _ in preview]
    quantities = {}
    if preview_ids:
        for _, oid, unit, _, qty in _pending_order_quantities().filter(PurchaseOrder.id.in_(preview_ids)):
            quantities.setdefault(oid, {})[unit] = qty

    amount_row = db.session.query(
        func.coalesce(func.sum(PurchaseOrder.total_amount), 0),
    ).filter(
        PurchaseOrder.supplier_id == supplier.id,
        PurchaseOrder.status != 'closed',
    ).first()
    purchase_amount = round_to_2_decimals(amount_row[0] if amount_row else 0)
    # P2-9 收口：未入库数量改走统一在途函数（行级 max(0) 防超收负数抵消）。
    # statuses 含 completed 以保留原 != 'closed' 的尾差语义（completed 单
    # 未收完的行仍计入），与补货链路的默认口径（pending/partial）区分。
    remaining = get_purchase_in_transit(
        supplier_id=supplier.id, statuses=('pending', 'partial', 'completed'), by_unit=True)

    recent_in_orders = InOrder.query.filter(
        InOrder.supplier_id == supplier.id,
        InOrder.status == 'completed',
        InOrder.business_type == '采购入库',
    ).order_by(InOrder.date.desc(), InOrder.id.desc()).limit(5).all()

    include_prices = prices_visible()
    rank = PurchaseOrderItem.amount if include_prices else PurchaseOrderItem.quantity
    material_rows = db.session.query(
        Material.code,
        Material.name,
        Material.spec,
        Unit.name.label('unit'),
        func.coalesce(func.sum(PurchaseOrderItem.quantity), 0).label('qty'),
        func.coalesce(func.sum(PurchaseOrderItem.amount), 0).label('amount'),
    ).select_from(Material).outerjoin(Unit, Unit.id == Material.unit_id).join(
        PurchaseOrderItem, PurchaseOrderItem.material_id == Material.id,
    ).join(
        PurchaseOrder, PurchaseOrderItem.purchase_order_id == PurchaseOrder.id
    ).filter(
        PurchaseOrder.supplier_id == supplier.id,
        PurchaseOrder.status != 'closed',
    ).group_by(Material.id).order_by(func.coalesce(func.sum(rank), 0).desc(), Material.id).limit(5).all()

    cards = [
        {
            'title': f'{supplier.code} {supplier.name}',
            'meta': f'联系人 {supplier.contact or "-"}；电话 {supplier.phone or "-"}；地址 {supplier.address or "-"}',
            'url': url_for('supplier_list', search=supplier.name),
        }
    ]
    for order, due in preview:
        remain = _unit_quantities_text(quantities.get(order.id, {}))
        cards.append({
            'title': f'未完成采购 {order.order_no}',
            'meta': f'预计到货 {due or "-"}；状态 {purchase_order_status_label(order.status)}；未入库 {remain}'
                    + (f'；金额 {round_to_2_decimals(order.total_amount or 0):,.2f}' if include_prices else ''),
            'url': url_for('purchase_order_detail', id=order.id),
        })
    for in_order in recent_in_orders[:3]:
        cards.append({
            'title': f'最近采购入库 {in_order.order_no}',
            'meta': f'日期 {in_order.date or "-"}；状态 {in_order.status}'
                    + (f'；金额 {round_to_2_decimals(in_order.total_amount or 0):,.2f}' if include_prices else ''),
            'url': url_for('in_order_detail', id=in_order.id),
        })

    lines = [
        f'**供应商画像：{supplier.name}**',
        f'- 采购订单：{total_po_count} 张；未完成 {open_count} 张；逾期 {overdue_count} 张。',
        (f'- 未关闭采购金额：{purchase_amount:,.2f}；' if include_prices else '- ')
        + f'未入库数量合计：{_unit_quantities_text(remaining)}。',
        f'- 联系人：{supplier.contact or "-"}；电话：{supplier.phone or "-"}。',
    ]
    if recent_in_orders:
        lines.append(f'- 最近到货：{recent_in_orders[0].date}，单号 {recent_in_orders[0].order_no}。')
    if material_rows:
        lines.append('')
        lines.append('| 常购物料 | 规格 | 数量 |' + (' 金额 |' if include_prices else ''))
        lines.append('|---|---|---:|' + ('---:|' if include_prices else ''))
        for row in material_rows:
            lines.append(f'| {row.code} {row.name} | {row.spec or ""} | {_unit_quantities_text({row.unit: row.qty or 0})} |'
                         + (f' {round_to_2_decimals(row.amount or 0):,.2f} |' if include_prices else ''))
    advice = []
    if overdue_count:
        advice.append('优先催交逾期采购订单，并更新预计到货日')
    if remaining:
        advice.append('核对未入库数量，避免重复补货')
    if not supplier.contact and not supplier.phone:
        advice.append('补齐联系人和电话，方便采购跟进')
    if not advice:
        advice.append('当前未发现明显逾期待处理项，可继续跟踪价格和到货稳定性')
    lines.append('')
    lines.append('建议：' + '；'.join(advice) + '。')

    return (
        '\n'.join(lines),
        cards[:12],
        [
            {'label': '供应商档案', 'url': url_for('supplier_list', search=supplier.name)},
            {'label': '采购订单', 'url': url_for('purchase_order_list', supplier_id=supplier.id)},
            {'label': '采购报表', 'url': url_for('report_view', report_type='supplier_purchase_summary', supplier=supplier.name)},
        ],
    )
