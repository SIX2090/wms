"""WMS-AI-THINK-001-SCOPE 按日期、仓库与供应商读取已完成单据及物料流水。"""
from ai.reply_cards import _ai_card
from datetime import date, timedelta
from db import db
from flask import url_for
from models import InOrder, InOrderItem, Material, OutOrder, OutOrderItem, StockTransaction, Supplier
from services.report_filters import _document_warehouse_scope
from sqlalchemy.orm import joinedload
from utils import normalize_stock_quantity


def _ai_today_received_materials(limit=12, warehouse=None, *, business_type=None, supplier=None, today=None):
    today = today or date.today()
    filters = [InOrder.date == today, InOrder.status == 'completed']
    if business_type:
        filters.append(InOrder.business_type == business_type)
    if supplier:
        filters.append(InOrder.supplier_id == supplier.id)
    if warehouse:
        filters.append(_document_warehouse_scope(InOrder, {'warehouse':warehouse.name, 'warehouse_code':warehouse.code}))
    details = (
        InOrderItem.query
        .join(InOrder, InOrderItem.in_order_id == InOrder.id)
        .join(Material, InOrderItem.material_id == Material.id)
        .filter(*filters)
    )
    rows = (details.options(joinedload(InOrderItem.material).joinedload(Material.unit),
                            joinedload(InOrderItem.in_order))
            .order_by(InOrder.id.desc(), InOrderItem.id.asc()).limit(limit).all())
    cards = []
    for item in rows:
        material = item.material
        order = item.in_order
        cards.append({
            'title': f'{material.code if material else ""} {material.name if material else ""}'.strip(),
            'meta': f'{order.business_type or "入库"} {normalize_stock_quantity(item.quantity or 0)} {material.unit.name if material and material.unit else ""}，仓库 {order.warehouse}，单据 {order.order_no}',
            'url': url_for('in_order_detail', id=order.id) if order else '',
        })
    total_orders = InOrder.query.filter(*filters).count()
    label = business_type or '入库'
    total_items = details.count() if len(cards) == limit else len(cards)
    reply = (f'今天共有 {total_orders} 张{label}单，合计 {total_items} 条物料明细。'
             if cards else f'今天还没有{label}物料记录。')
    if total_items > len(cards):
        reply += f'当前显示前 {len(cards)} 条，点击下方仓库按钮可查看全部明细。'
    return reply, cards


def _ai_today_issued_materials(limit=12, warehouse=None):
    today = date.today()
    filters = [OutOrder.date == today, OutOrder.status == 'completed']
    if warehouse:
        filters.append(_document_warehouse_scope(OutOrder, {'warehouse':warehouse.name, 'warehouse_code':warehouse.code}))
    rows = (
        OutOrderItem.query
        .options(joinedload(OutOrderItem.material).joinedload(Material.unit), joinedload(OutOrderItem.out_order))
        .join(OutOrder, OutOrderItem.out_order_id == OutOrder.id)
        .join(Material, OutOrderItem.material_id == Material.id)
        .filter(*filters)
        .order_by(OutOrder.id.desc(), OutOrderItem.id.asc())
        .limit(limit)
        .all()
    )
    cards = []
    for item in rows:
        material = item.material
        order = item.out_order
        cards.append({
            'title': f'{material.code if material else ""} {material.name if material else ""}'.strip(),
            'meta': f'出库 {normalize_stock_quantity(item.quantity or 0)} {material.unit.name if material and material.unit else ""}，单据 {order.order_no if order else ""}',
            'url': url_for('out_order_detail', id=order.id) if order else '',
        })
    total_orders = OutOrder.query.filter(*filters).count()
    reply = f'今天共有 {total_orders} 张出库/领料单，下面列出前 {len(cards)} 条出库物料。' if cards else '今天还没有出库/领料物料记录。'
    return reply, cards


def _ai_supplier_deliveries(supplier_name, days=1, limit=20, warehouse=None):
    """BUG-2026-10-07-008：按供应商查入库单。
    用户问「X今天送了什么货」「X最近送了什么」时调用。
    """
    supplier = Supplier.query.filter(
        db.or_(
            Supplier.name.ilike(f'%{supplier_name}%'),
            Supplier.code.ilike(f'%{supplier_name}%')
        )
    ).order_by(Supplier.id.asc()).first()
    if not supplier:
        return f'没有找到供应商「{supplier_name}」，可以换名称或编码再试一次。', []

    start_date = date.today() - timedelta(days=days - 1)
    filters = [InOrder.supplier_id == supplier.id, InOrder.date >= start_date,
               InOrder.date <= date.today(), InOrder.status == 'completed']
    if warehouse:
        filters.append(_document_warehouse_scope(InOrder, {'warehouse':warehouse.name, 'warehouse_code':warehouse.code}))
    rows = (
        InOrderItem.query
        .options(joinedload(InOrderItem.material).joinedload(Material.unit), joinedload(InOrderItem.in_order))
        .join(InOrder, InOrderItem.in_order_id == InOrder.id)
        .join(Material, InOrderItem.material_id == Material.id)
        .filter(*filters)
        .order_by(InOrder.date.desc(), InOrder.id.desc(), InOrderItem.id.asc())
        .limit(limit)
        .all()
    )

    cards = []
    for item in rows:
        material = item.material
        order = item.in_order
        cards.append({
            'title': f'{material.code if material else ""} {material.name if material else ""}'.strip(),
            'meta': f'入库 {normalize_stock_quantity(item.quantity or 0)} {material.unit.name if material and material.unit else ""}，单号 {order.order_no if order else ""}，日期 {order.date if order else ""}',
            'url': url_for('in_order_detail', id=order.id) if order else '',
        })

    total_orders = InOrder.query.filter(*filters).count()

    if days == 1:
        time_desc = '今天'
    elif days == 7:
        time_desc = '最近7天'
    else:
        time_desc = f'最近{days}天'

    reply = (
        f'供应商「{supplier.name}」{time_desc}共有 {total_orders} 张入库单，下面列出前 {len(cards)} 条明细。'
        if cards else
        f'供应商「{supplier.name}」{time_desc}没有入库记录。'
    )
    return reply, cards


def _ai_stock_transactions(material, limit=8):
    rows = StockTransaction.query.filter_by(material_id=material.id).order_by(StockTransaction.created_at.desc()).limit(limit).all()
    cards = []
    for row in rows:
        when = row.created_at.strftime('%m-%d %H:%M') if row.created_at else ''
        cards.append(_ai_card(
            f'{row.transaction_type or "库存流水"} {normalize_stock_quantity(row.quantity or 0)}',
            f'{when} {row.remark or ""}',
            url_for('material_list', search=material.code or material.name or '')
        ))
    return cards
