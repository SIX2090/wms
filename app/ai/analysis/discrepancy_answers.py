"""AI-C12 库存差异和异常原因说明，保持物料与仓库上下文。"""
from ai.documents.purchase_context import _ai_material_from_context
from ai.inventory_intents import _ai_is_inventory_discrepancy_question
from ai.material_lookup import _ai_find_materials_from_message
from ai.read_answers import can_query as _ai_capability_allowed
from ai.reply_cards import _ai_json_response, _ai_material_payload, _ai_permission_denied_response
from flask import url_for
from models import (
    AdjustmentOrder,
    AdjustmentOrderItem,
    InOrder,
    InOrderItem,
    InventoryCheck,
    InventoryCheckItem,
    OutOrder,
    OutOrderItem,
    StockTransaction,
)
from utils import normalize_stock_quantity


def _ai_exception_explain_response(message, context=None):
    compact = (message or '').replace(' ', '')
    if not any(word in compact for word in ('为什么', '原因', '异常', '不对', '变少', '变多', '不能提交', '库存不准', '库存不对')):
        return None
    material = None
    candidates = _ai_find_materials_from_message(message, limit=3)
    if len(candidates) == 1:
        material = candidates[0]
    if not material:
        material = _ai_material_from_context(context or {})
    if not material:
        return _ai_json_response('请带上物料编码或在物料详情页提问，例如：为什么 A001 库存不对。')
    recent_txns = StockTransaction.query.filter_by(material_id=material.id).order_by(StockTransaction.created_at.desc()).limit(5).all()
    pending_out = OutOrderItem.query.join(OutOrder).filter(OutOrderItem.material_id == material.id, OutOrder.status == 'pending').count()
    pending_in = InOrderItem.query.join(InOrder).filter(InOrderItem.material_id == material.id, InOrder.status == 'pending').count()
    reasons = []
    if pending_in:
        reasons.append(f'有 {pending_in} 行入库草稿未提交，草稿不会增加正式库存。')
    if pending_out:
        reasons.append(f'有 {pending_out} 行出库草稿未提交，草稿不会扣减正式库存，但可能影响现场预期。')
    if recent_txns:
        last = recent_txns[0]
        reasons.append(f'最近一次流水是 {last.transaction_type}，数量 {normalize_stock_quantity(last.quantity or 0)}，时间 {last.created_at.strftime("%Y-%m-%d %H:%M") if last.created_at else "-"}。')
    if not reasons:
        reasons.append('没有查到最近库存流水，可能是期初库存、物料档案库存手工调整，或单据尚未正式提交。')
    unit_name = material.unit.name if material.unit else ''
    reply = f'{material.code} {material.name} 当前库存 {normalize_stock_quantity(material.stock or 0)}{unit_name}。\n可能原因：\n' + '\n'.join(f'- {r}' for r in reasons)
    cards = [_ai_material_payload(material)] + [{
        'title': f'流水 {txn.transaction_type}',
        'meta': f'数量：{normalize_stock_quantity(txn.quantity or 0)}，时间：{txn.created_at.strftime("%Y-%m-%d %H:%M") if txn.created_at else "-"}',
    } for txn in recent_txns[:5]]
    return _ai_json_response(reply, cards, [{'label': '查看物料', 'url': url_for('material_list', search=material.code or material.name or '')}])


_CORRECTION = (
    '先核实原因，漏单补单，错单由有权限的经办人核对原单能否反提交。'
    '确认账实差异后录入盘点，可分次保存，完成盘点时自动过账差异，不要重复调整。'
    '如需单独办理库存调整，由有完成权限的经办人整单保存过账。'
)


def _ai_inventory_discrepancy_response(message, context=None):
    if not _ai_is_inventory_discrepancy_question(message):
        return None
    if not _ai_capability_allowed('warehouse_insights'):
        return _ai_permission_denied_response('warehouse_insights')

    material = None
    candidates = _ai_find_materials_from_message(message, limit=3)
    if len(candidates) == 1:
        material = candidates[0]
    if not material:
        material = _ai_material_from_context(context or {})

    actions = [
        {'label': '库存查询', 'url': url_for('stock_query')},
        {'label': '待处理中心', 'url': url_for('pending_documents')},
        {'label': '盘点列表', 'url': url_for('check_list')},
        {'label': '库存调整', 'url': url_for('adjustment_list')},
    ]

    if not material:
        reply = (
            '库存账物不一致不能直接改库存，建议按这条线处理：\n'
            '1. 先冻结或标记差异物料、仓库/库位，暂停继续收发，避免差异扩大。\n'
            '2. 按物料编码、批次/规格、仓库/库位重新实盘，确认是少货、溢余，还是库位放错。\n'
            '3. 到库存查询看系统库存，再查库存流水，重点核对入库、领料/出库、调拨、盘点、调整和反提交记录。\n'
            '4. 查待处理中心和相关草稿单据：入库、领料和调整草稿不影响正式库存。\n'
            '5. 对照扫码/PDA记录和手工单据，排查漏提交、重复提交、扫错物料、选错仓库/库位。\n'
            f'6. {_CORRECTION}\n\n'
            '如果你告诉我具体物料编码或在物料详情页提问，我可以把当前库存、最近流水和未完成单据一起列出来。'
        )
        return _ai_json_response(reply, actions=actions)

    recent_txns = StockTransaction.query.filter_by(material_id=material.id).order_by(StockTransaction.created_at.desc()).limit(5).all()
    pending_out = OutOrderItem.query.join(OutOrder).filter(OutOrderItem.material_id == material.id, OutOrder.status == 'pending').count()
    pending_in = InOrderItem.query.join(InOrder).filter(InOrderItem.material_id == material.id, InOrder.status == 'pending').count()
    pending_adjustment = AdjustmentOrderItem.query.join(AdjustmentOrder).filter(
        AdjustmentOrderItem.material_id == material.id,
        AdjustmentOrder.status == 'pending',
    ).count()
    pending_check = InventoryCheckItem.query.join(InventoryCheck).filter(
        InventoryCheckItem.material_id == material.id,
        InventoryCheck.status == 'pending',
    ).count()

    unit_name = material.unit.name if material.unit else ''
    checks = []
    if pending_in:
        checks.append(f'有 {pending_in} 行入库草稿未提交，正式库存还没有增加。')
    if pending_out:
        checks.append(f'有 {pending_out} 行出库/领料草稿未提交，现场可能已经发料但系统未扣减。')
    if pending_adjustment:
        checks.append(f'有 {pending_adjustment} 行库存调整草稿未提交，差异还没有入账。')
    if pending_check:
        checks.append(f'有 {pending_check} 行盘点草稿未完成，盘点差异还没有闭环。')
    if recent_txns:
        last = recent_txns[0]
        checks.append(f'最近一次库存流水：{last.transaction_type}，数量 {normalize_stock_quantity(last.quantity or 0)}，时间 {last.created_at.strftime("%Y-%m-%d %H:%M") if last.created_at else "-"}。')
    if not checks:
        checks.append('没有发现未完成草稿或最近流水，优先核对期初库存、物料档案库存和现场实盘记录。')

    reply = (
        f'{material.code} {material.name} 当前系统库存 {normalize_stock_quantity(material.stock or 0)}{unit_name}。\n'
        '账物不一致建议这样查：\n'
        + '\n'.join(f'- {item}' for item in checks)
        + f'\n- 处理时不要直接改正式库存。{_CORRECTION}'
    )
    cards = [_ai_material_payload(material)] + [{
        'title': f'流水 {txn.transaction_type}',
        'meta': f'数量：{normalize_stock_quantity(txn.quantity or 0)}，时间：{txn.created_at.strftime("%Y-%m-%d %H:%M") if txn.created_at else "-"}',
    } for txn in recent_txns[:5]]
    material_actions = [
        {'label': '查看物料', 'url': url_for('material_list', search=material.code or material.name or '')},
        {'label': '库存查询', 'url': url_for('stock_query', search=material.code or material.name or '')},
        {'label': '待处理中心', 'url': url_for('pending_documents')},
        {'label': '新建盘点单', 'url': url_for('check_legacy_page')},
    ]
    return _ai_json_response(reply, cards, material_actions)
