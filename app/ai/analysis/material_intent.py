"""AI-C02 物料查询与流水。分仓统计全量汇总，卡片只展示前 50 行。"""
import re

from flask import url_for
from sqlalchemy.orm import joinedload

from ai.daily_movements import _ai_stock_transactions
from ai.documents.purchase_context import _ai_material_from_context
from ai.material_lookup import _ai_material_query
from ai.material_terms import _ai_guess_keyword
from ai.reply_cards import _ai_json_response, _ai_material_payload
from db import db
from models import Material
from services.stock_primitives import get_warehouse_stock_quantities
from services.warehouse_identity import resolve_warehouse_text
from utils import normalize_stock_quantity


def _material_intent(message, intent, params, keyword, context):
    if intent == 'query_material' and params.get('warehouse') and params.get('keyword') == '':
        keyword = ''
    if intent == 'query_material' and keyword:
        from ai.read_queries import _stock_response
        scope = str(params.get('warehouse') or '').strip()
        scoped_response = _stock_response(f'查{scope}的{keyword}库存', [])
        if scoped_response is not None:
            return scoped_response
    # BUG-2026-10-07-006：用户问「某仓有什么物料/某仓所有物料库存」时，
    # params.warehouse 有值但 keyword 可能为空或不相关。此时按仓库列出库存物料。
    warehouse_param = str(params.get('warehouse') or '').strip()
    # AI_FIX_TASK: AI-C01-FIX-ABILITY-20270101
    from ai.read_scope import _QUERY_PERIOD, _movement_materials, _warehouse
    if intent == 'stock_transactions' and (warehouse_param or _QUERY_PERIOD.search(message)):
        from ai.inventory_intents import _ai_parse_flow_time_range
        from ai.inventory_replies import movement_reply
        try:
            start, end, label = _ai_parse_flow_time_range(message, strict=True)
        except ValueError as exc:
            return _ai_json_response(str(exc))
        wh, error = _warehouse(message)
        if error or (not wh and not re.search('所有仓库|各仓库|每个仓库|全部仓库', message)):
            return _ai_json_response(error or '请明确要查询流水的仓库。')
        selected = _movement_materials(message, wh)
        if not selected or len(selected) != 1:
            return _ai_json_response('请明确一个物料编码后查询流水。')
        material = selected[0]
        reply = movement_reply(
            message, material, [material.id], wh, f'{material.code} {material.name}',
            start, end, label, complete=lambda prompt: None,
        )
        return _ai_json_response(reply, actions=[{
            'label': '打开库存查询', 'url': url_for('stock_query', warehouse_id=wh.id, search=material.code),
        }] if wh else [])
    if warehouse_param:
        warehouse_obj = resolve_warehouse_text(warehouse_param, strict=True)
        if not warehouse_obj:
            return _ai_json_response(f'没有找到仓库「{warehouse_param}」，可以换仓库名称或编码再试一次。')
        stock_map = get_warehouse_stock_quantities(warehouse_obj)
        stock_map = {mid: qty for mid, qty in stock_map.items() if qty}
        if not stock_map:
            return _ai_json_response(f'仓库「{warehouse_obj.name}」当前没有库存物料。')
        # keyword 有值时在仓库内过滤，否则列出全部
        material_ids = list(stock_map.keys())
        q = Material.query.options(
            joinedload(Material.unit), joinedload(Material.category), joinedload(Material.supplier)
        ).filter(Material.id.in_(material_ids))
        if keyword:
            like = f'%{keyword}%'
            q = q.filter(db.or_(
                Material.code.ilike(like),
                Material.name.ilike(like),
                Material.spec.ilike(like),
            ))
        materials = q.order_by(Material.code.asc()).all()
        if not materials:
            return _ai_json_response(f'仓库「{warehouse_obj.name}」没有找到匹配「{keyword}」的物料。')
        cards = []
        # 汇总覆盖全量；明细预览最多 50 行，其余到同仓库存查询。
        for m in materials[:50]:
            payload = _ai_material_payload(m)
            payload['stock'] = normalize_stock_quantity(stock_map.get(m.id, 0))
            payload['warehouse'] = warehouse_obj.name
            payload['title'] = f'{m.code} {m.name} {m.spec or ""}'
            payload['url'] = url_for('stock_query', search=m.code, warehouse_id=warehouse_obj.id)
            cards.append(payload)
        from ai.read_queries import _number
        from decimal import Decimal
        totals = {}
        for m in materials:
            label = m.unit.name if m.unit else f'（{m.code}单位未填）'
            totals[label] = totals.get(label, Decimal(0)) + Decimal(str(stock_map.get(m.id,0)))
        total_qty = '、'.join(f'{_number(qty)}{unit}' for unit,qty in totals.items())
        actions = [{'label': '打开库存查询', 'url': url_for('stock_query', search=keyword or '', warehouse_id=warehouse_obj.id)}]
        return _ai_json_response(
            f'仓库「{warehouse_obj.name}」非零结存共 {len(materials)} 种物料，合计库存 {total_qty}。显示前 {len(cards)} 种。',
            cards,
            actions,
        )
    materials = _ai_material_query(keyword, limit=8)
    if not materials and keyword:
        materials = _ai_material_query(_ai_guess_keyword(message), limit=8)
    # 上下文感知：用户在物料详情页或列表选中行问"这个库存"时，从 page_url 提取物料 id
    if not materials:
        ctx_material = _ai_material_from_context(context)
        if ctx_material:
            materials = [ctx_material]
    if not materials:
        return _ai_json_response('没有找到相关物料，可以换物料编码、名称或规格再查一次。')
    cards = [_ai_material_payload(material) for material in materials]
    actions = [{'label': '打开物料列表', 'url': url_for('material_list', search=keyword)}]
    if intent == 'stock_transactions' and len(materials) == 1:
        cards = _ai_stock_transactions(materials[0]) or cards
        actions.append({'label': '查看物料', 'url': url_for('material_list', search=materials[0].code or materials[0].name or '')})
    return _ai_json_response(
        f'找到 {len(materials)} 个相关物料。可以继续问“查 {materials[0].code} 流水”或“生成领料单 {materials[0].code} 10”。',
        cards,
        actions,
    )
