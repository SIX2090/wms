"""AI-C12 预计可用天数和盘点差异只读报告，保留原窗口、汇总和显示口径"""
from datetime import date, datetime, timedelta
from db import db
from models import InventoryCheck, InventoryCheckItem, Material, StockTransaction
from sqlalchemy import func
from sqlalchemy.orm import joinedload
from utils import normalize_stock_quantity


def _ai_stage4_out_qty_by_material(days=30):
    cutoff = datetime.now() - timedelta(days=max(1, int(days or 30)))
    rows = db.session.query(
        StockTransaction.material_id,
        func.coalesce(func.sum(func.abs(StockTransaction.quantity)), 0),
    ).filter(
        StockTransaction.transaction_type.in_(('out', 'transfer_out', 'adjustment_out')),
        StockTransaction.created_at >= cutoff,
    ).group_by(StockTransaction.material_id).all()
    return {material_id: float(qty or 0) for material_id, qty in rows}


def _ai_stage4_days_of_supply_report(days=30, limit=12):
    out_qty = _ai_stage4_out_qty_by_material(days)
    material_ids = list(out_qty)
    if not material_ids:
        return '最近没有出库类库存流水，暂时无法计算预计可用天数。'
    materials = Material.query.options(joinedload(Material.unit)).filter(Material.id.in_(material_ids)).all()
    rows = []
    for material in materials:
        total_out = out_qty.get(material.id, 0)
        if total_out <= 0:
            continue
        avg_daily = total_out / max(1, int(days or 30))
        # stock-truth:reason=AI 预计可用天数报表（只读），总账口径计算，非扣减校验
        available_days = (material.stock or 0) / avg_daily if avg_daily > 0 else 999999
        rows.append((available_days, avg_daily, material))
    rows.sort(key=lambda row: row[0])
    lines = [f'**预计可用天数分析（最近{days}天消耗）**']
    lines.append('| 物料 | 当前库存 | 日均消耗 | 预计可用天数 | 判断 |')
    lines.append('|---|---:|---:|---:|---|')
    for available_days, avg_daily, material in rows[:limit]:
        unit_name = material.unit.name if material.unit else ''
        status = '紧急' if available_days <= 7 else ('关注' if available_days <= 30 else '正常')
        lines.append(
            # stock-truth:reason=AI 预计可用天数报表（只读），总账口径展示当前库存，非扣减校验
            f'| {material.code} {material.name} | {normalize_stock_quantity(material.stock or 0)}{unit_name} | '
            f'{normalize_stock_quantity(avg_daily)}{unit_name}/天 | {available_days:.1f} | {status} |'
        )
    return '\n'.join(lines)


def _ai_stage4_stocktake_variance_report(days=90, limit=12):
    from services.stocktake import stocktake_report_totals

    cutoff = date.today() - timedelta(days=max(1, int(days or 90)))
    base = InventoryCheckItem.query.join(InventoryCheck).filter(InventoryCheck.date >= cutoff)
    totals = stocktake_report_totals(base).subquery()
    rows = db.session.query(InventoryCheckItem, totals.c.book, totals.c.actual, totals.c.net).join(
        totals, InventoryCheckItem.id == totals.c.first_id).filter(totals.c.net != 0).options(
        joinedload(InventoryCheckItem.material),
        joinedload(InventoryCheckItem.inventory_check),
    ).order_by(func.abs(totals.c.net).desc()).limit(limit).all()
    pending = db.session.query(totals).filter(totals.c.net.is_(None)).count()
    pending_note = f'另有 {pending} 组物料尚未盘齐，差异待盘齐后计算。' if pending else ''
    if not rows:
        return f'最近{days}天没有已确认的盘点差异。{pending_note}' if pending else f'最近{days}天没有盘点差异记录。'
    lines = [f'**盘点差异分析（最近{days}天）**']
    lines.append('| 盘点单 | 物料 | 系统数 | 实盘数 | 差异 | 原因 |')
    lines.append('|---|---|---:|---:|---:|---|')
    for item, book, actual, net in rows:
        material = item.material
        check = item.inventory_check
        lines.append(
            f'| {check.check_no if check else "-"} | {material.code if material else item.material_id} {material.name if material else ""} | '
            f'{book} | {actual} | {net} | {item.reason or "-"} |'
        )
    if pending_note:
        lines.append(pending_note)
    return '\n'.join(lines)
