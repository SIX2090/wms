"""AI-C01 仓库问答。调用方完成权限、物料消歧、仓库选择和模型选择。"""
from ai.schema_meta import get_schema_meta
from models import Material, StockTransaction
from services.report_filters import _warehouse_scoped_txn_condition
from services.stock_primitives import _filter_txn_list_by_warehouse_scope
from utils import inventory_alert_status_label, normalize_stock_quantity


def movement_reply(message, material, material_ids, warehouse, scope_label, start, end, time_label, *, complete):
    """在所选仓库和半开时间区间统计同单位流水。"""
    # AI_FIX_TASK: AI-C01-FIX-ABILITY-20270101
    txns_query = StockTransaction.query.filter(
        StockTransaction.material_id.in_(material_ids),
        StockTransaction.created_at >= start,
        StockTransaction.created_at < end,
    )

    loc_names, scope_condition, warehouse_id = [], None, None
    if warehouse:
        loc_names, scope_condition, warehouse_id = _warehouse_scoped_txn_condition({
            'warehouse_id':warehouse.id, 'warehouse':warehouse.name, 'warehouse_code':warehouse.code})
        if scope_condition is not None:
            txns_query = txns_query.filter(scope_condition)
        scope_label = f'{warehouse.name}：{scope_label}'
    txns = txns_query.order_by(StockTransaction.created_at.desc()).all()
    if warehouse:
        txns = _filter_txn_list_by_warehouse_scope(txns, loc_names, warehouse_id)

    in_total = sum(t.quantity or 0 for t in txns if (t.quantity or 0) > 0)
    out_total = abs(sum(t.quantity or 0 for t in txns if (t.quantity or 0) < 0))
    unit_name = material.unit.name if material.unit else ''

    type_names = {'in': '入库', 'out': '出库', 'transfer_in': '调入', 'transfer_out': '调出',
                  'adjustment_in': '盘盈', 'adjustment_out': '盘亏'}

    # LLM 生成自然回复（带明细数据）
    spec_by_id = {m.id: (m.spec or '') for m in Material.query.filter(Material.id.in_(material_ids)).all()}
    detail_lines = []
    for t in txns[:8]:
        t_spec = spec_by_id.get(t.material_id, '')
        spec_tag = f'[{t_spec}] ' if (len(material_ids) > 1 and t_spec) else ''
        detail_lines.append(f'{spec_tag}{type_names.get(t.transaction_type, t.transaction_type)} '
                            f'{normalize_stock_quantity(abs(t.quantity or 0))}{unit_name} '
                            f'{t.created_at.strftime("%m-%d %H:%M") if t.created_at else ""}')
    prompt = f"""你是仓库管理助手。用户查询出入库流水，请根据数据生成简洁回复。

【系统数据说明】
{get_schema_meta('flow')}

【用户问题】{message}
【物料】{material.code} {material.name} 规格{material.spec or '无'} 单位{unit_name}
【时间范围】{time_label}，按流水创建时间，含 {start}，不含 {end}
【汇总】入库合计 {normalize_stock_quantity(in_total)}{unit_name}，出库合计 {normalize_stock_quantity(out_total)}{unit_name}，共 {len(txns)} 笔
【最近明细】
{chr(10).join(detail_lines) if detail_lines else '（无流水记录）'}

要求：说明按流水创建时间统计，给出入库/出库合计和笔数；如有明细列举最近 3-5 笔；无记录就明确说没有；100 字以内。"""
    llm_reply = complete(prompt)
    if llm_reply:
        reply_text = llm_reply.strip()
    else:
        if not txns:
            reply_text = f'{time_label}{scope_label}没有出入库记录。'
        else:
            parts = [f'{time_label}「{scope_label}」入库合计 {normalize_stock_quantity(in_total)}{unit_name}，'
                     f'出库合计 {normalize_stock_quantity(out_total)}{unit_name}，共 {len(txns)} 笔。',
                     '最近明细：']
            parts.extend(f'  {line}' for line in detail_lines[:5])
            reply_text = '\n'.join(parts)

        reply_text = '按流水创建时间统计，' + reply_text
    return reply_text


def stock_reply(message, candidates, warehouse, quantities, *, build_prompt, complete):
    """基于同一分仓快照生成库存与安全线答复，模型无结果时回退到原有规则。"""
    material = candidates[0]
    current_stock = normalize_stock_quantity(quantities.get(material.id, 0))
    unit_name = material.unit.name if material.unit else ''

    # 准备 LLM 上下文：物料档案 + 库存数据
    material_info = {
        'code': material.code or '',
        'name': material.name or '',
        'spec': material.spec or '',
        'unit': unit_name,
        'current_stock': current_stock,
        'warehouse': warehouse.name or '',
        'category': material.category.name if material.category else '',
        'supplier': material.supplier.name if material.supplier else '',
        'min_stock': normalize_stock_quantity(material.min_stock) if material.min_stock else None,
        # FIX-2026-10-10：safety_stock 不是列（约定见 models/master_data.py 头注释），
        # 原写法 material.safety_stock 会 AttributeError 导致查库存 500。改用约定计算值。
        'safety_stock': normalize_stock_quantity(max(material.reorder_point or 0, material.min_stock or 0)) if (material.reorder_point or material.min_stock) else None,
    }

    # 如果有多个候选，也列出来供 LLM 参考
    other_candidates = []
    if len(candidates) > 1:
        for m in candidates[1:3]:
            other_qty = normalize_stock_quantity(quantities.get(m.id, 0))
            other_candidates.append({
                'code': m.code or '',
                'name': m.name or '',
                'spec': m.spec or '',
                'stock': other_qty,
            })

    # 构建 LLM prompt
    prompt = build_prompt(message, material_info, other_candidates)

    # 调用 LLM 生成自然语言回复
    llm_reply = complete(prompt)

    if llm_reply:
        # LLM 成功生成回复
        reply_text = llm_reply.strip()
        return reply_text

    # LLM 失败回退到机械式回复
    reply_parts = [f'物料「{material.code} {material.name}」']
    if material.spec:
        reply_parts.append(f'规格：{material.spec}')
    reply_parts.append(f'当前库存：{current_stock}{unit_name}')
    # FIX-2026-10-10-F1：机械回退也给出"够不够"结论
    safety_stock = max(material.reorder_point or 0, material.min_stock or 0)
    if safety_stock:
        if current_stock <= safety_stock:
            label = inventory_alert_status_label('danger', current_stock, None, safety_stock)
            reply_parts.append(f'⚠️ {label}（{normalize_stock_quantity(safety_stock)}{unit_name}），建议补货。')
        else:
            reply_parts.append(f'高于安全库存（{normalize_stock_quantity(safety_stock)}{unit_name}），按安全线判断库存充足；本次需求数量未提供，不能据此判断够领。')
    # FIX-2026-10-10：多候选时列出全部库存数字（原只列名字，用户看不到其他物料库存）
    if len(candidates) > 1:
        other_lines = []
        for m in candidates[1:5]:
            m_unit = m.unit.name if m.unit else ''
            m_qty = normalize_stock_quantity(quantities.get(m.id, 0))
            other_lines.append(f'{m.name}：{m_qty}{m_unit}')
        reply_parts.append('\n其他相似物料：')
        reply_parts.extend(f'  {line}' for line in other_lines)

    return '\n'.join(reply_parts)


def _build_stock_query_llm_prompt(user_message, material_info, other_candidates=None):
    """构建库存查询的 LLM prompt，让 AI 基于实时数据生成自然语言回复。"""
    lines = [
        '你是一个仓库管理助手。用户询问库存信息，请根据以下实时数据生成简洁、自然、友好的回复。',
        '',
        '【系统数据说明】',
        get_schema_meta('stock'),
        '',
        '【用户问题】',
        user_message,
        '',
        '【物料档案】',
        f'物料编码：{material_info["code"]}',
        f'物料名称：{material_info["name"]}',
        f'规格型号：{material_info["spec"]}',
        f'计量单位：{material_info["unit"]}',
        f'所属类别：{material_info["category"]}',
        f'默认供应商：{material_info["supplier"]}',
        '',
        '【库存数据】',
        f'当前仓库：{material_info["warehouse"]}',
        f'当前库存：{material_info["current_stock"]} {material_info["unit"]}',
    ]

    if material_info.get('min_stock') is not None:
        lines.append(f'最低库存：{material_info["min_stock"]} {material_info["unit"]}')
    if material_info.get('safety_stock') is not None:
        lines.append(f'安全库存：{material_info["safety_stock"]} {material_info["unit"]}')

    # 库存状态提示
    stock = material_info['current_stock']
    min_stock = material_info.get('min_stock')
    safety_stock = material_info.get('safety_stock')
    if min_stock is not None and stock <= min_stock:
        label = inventory_alert_status_label('low', stock, min_stock, safety_stock)
        lines.append(f'⚠️ 库存{label}，需要补货')
    elif safety_stock is not None and stock <= safety_stock:
        label = inventory_alert_status_label('danger', stock, min_stock, safety_stock)
        lines.append(f'⚠️ 库存{label}（{safety_stock}{material_info["unit"]}），建议关注')

    if other_candidates:
        lines.extend(['', '【其他相似物料】'])
        for i, m in enumerate(other_candidates, 1):
            lines.append(f'{i}. {m["code"]} {m["name"]} 规格{m["spec"]} 库存{m["stock"]}')

    lines.extend([
        '',
        '【回复要求】',
        '1. 直接回答用户问题，不要绕弯',
        '2. 包含关键信息：物料名称、规格、当前库存、单位',
        '3. 如果用户问"够不够/还能用吗"，结合当前库存与最低/安全库存给出明确判断（够/不够）',
        '4. 如果库存达到或低于最低/安全库存线，按库存状态提示提醒补货',
        '5. 如果有多个相似物料，简要提及（避免混淆）',
        '6. 语气自然友好，像仓库管理员一样专业',
        '7. 回复长度控制在 100 字以内',
        '8. 不要使用 markdown 格式，纯文本即可',
        '',
        '请直接输出回复内容：',
    ])

    return '\n'.join(lines)
