"""AI-C14 业务使用说明、库存不足及物料查找提示。"""
from ai.material_lookup import _ai_find_materials_from_message
from ai.reply_cards import _ai_json_response, _ai_material_payload
from core.settings import inventory_alert_enabled
from flask import url_for
from models import Material
from services.stock_predicates import _material_low_stock_filter
from services.stock_primitives import _material_alert_status_values
from sqlalchemy.orm import joinedload
from utils import inventory_alert_status_label, normalize_stock_quantity
from ai.knowledge import is_knowledge_question, search_knowledge_entries
from ai.read_answers import can_query as _ai_capability_allowed
from ai.reply_cards import _ai_data_source_footer, _ai_permission_denied_response


def _ai_usage_help_response(message):
    compact = (message or '').strip().replace(' ', '')
    if not compact:
        return None

    asks_help = any(word in compact for word in ('怎么', '如何', '不会用', '使用', '操作', '流程', '教程', '教我', '怎么做', '帮我'))
    if not asks_help:
        return None

    general_help = any(word in compact for word in ('不会用', '怎么用', '如何用', '使用系统', '用这个系统', '用这个软件', '管理软件', '教我'))

    stock_shortage_help = _ai_stock_shortage_help_response(message)
    if stock_shortage_help:
        return stock_shortage_help

    # AI_FIX_TASK: AI-C02-FIX-DOCUMENT-LINKS-20261129-001
    document_help = (
        (('销售退货入库',), '销售退货入库', '/in_order/add?type=sales_return', '/in_order?type=sales_return'),
        (('产品入库',), '产品入库', '/in_order/add?type=product', '/in_order?type=product_in'),
        (('其他入库',), '其他入库', '/other_in_order/add', '/other_in_order'),
        (('采购退货出库', '采购退货'), '采购退货出库', '/out_order/add?type=purchase_return', '/out_order?type=purchase_return'),
        (('销售出库', '销售发货'), '销售出库', '/out_order/add?type=sale', '/out_order?type=sale'),
        (('其他出库',), '其他出库', '/other_out_order/add', '/other_out_order'),
    )
    for keywords, label, add_url, list_url in document_help:
        if any(keyword in compact for keyword in keywords):
            return _ai_json_response(
                f'打开{label}入口，选择仓库，核对单据明细后按页面提示办理。',
                actions=[
                    {'label': f'新建{label}单', 'url': add_url},
                    {'label': f'打开{label}列表', 'url': list_url},
                ],
            )

    if any(word in compact for word in ('入库', '到货', '收货', '来料')):
        list_url = '/in_order?type=purchase_in' if '采购入库' in compact else '/in_order'
        return _ai_json_response(
            '入库常用流程：1. 先维护物料和供应商；2. 采购入库可以手工新增，也可从采购订单下推草稿；3. 录入并核对来源、明细、数量和仓库，启用库位时选库位；4. 有权限的经办人电脑端保存整单即办理入库。AI 生成的草稿不增加库存。',
            actions=[
                {'label': '新建入库单', 'url': '/in_order/add'},
                {'label': '打开入库列表', 'url': list_url},
                {'label': '打开采购订单', 'url': url_for('purchase_order_list')},
            ],
        )

    if any(word in compact for word in ('领料', '出库', '发料', '销售发货')):
        # AI_FIX_TASK: AI-C02-FIX-REQUISITION-HELP-20261129-001
        return _ai_json_response(
            '领料/出库流程：1. 打开新建领料单；2. 选择领用部门、用途和仓库；3. 添加物料编码和数量并核对。'
            '电脑端普通领料点击“保存”会继续执行完成，完成成功后立即扣减所选仓库的库存。'
            '也可以直接说“生成领料单 A001 20”，我会先生成草稿。',
            actions=[
                {'label': '新建领料单', 'url': '/out_order/add'},
                {'label': '打开领料列表', 'url': '/out_order'},
                {'label': '查询库存', 'url': url_for('stock_query')},
            ],
        )

    if any(word in compact for word in ('采购', '采购申请', '采购单', '采购订单')):
        return _ai_json_response(
            '采购流程：1. 先做采购申请；2. 审核后生成采购订单；3. 供应商到货后从采购订单下推入库；4. 入库完成后库存增加。这样可以追踪申请、订单、入库之间的来源关系。',
            actions=[
                {'label': '采购申请', 'url': url_for('purchase_request_list')},
                {'label': '新建采购申请', 'url': url_for('purchase_request_add_page')},
                {'label': '采购订单', 'url': url_for('purchase_order_list')},
            ],
        )

    if any(word in compact for word in ('扫码', '手机', 'app', 'APP', '条码')):
        return _ai_json_response(
            '手机扫码流程：1. 先下载手机扫码 APP；2. 手机和电脑/服务器在同一网络；3. 在 APP 里配置服务器地址；4. 选择入库、出库、盘点或查询模式；5. 扫码后核对数量再提交。',
            actions=[
                {'label': '下载扫码APP', 'url': url_for('mobile_app_download')},
                {'label': '手工入库', 'url': url_for('mobile_scan', mode='in')},
                {'label': '手工出库', 'url': url_for('mobile_scan', mode='out')},
                {'label': '库存查询', 'url': url_for('mobile_scan', mode='query')},
            ],
        )

    if any(word in compact for word in ('盘点', '盘库')):
        return _ai_json_response(
            '盘点流程：1. 新建盘点单；2. 添加需要盘点的物料；3. 填写实盘数量；4. 核对账面数和差异；5. 未盘不得填零，盘点可分次保存。电脑端完成盘点时关联调整自动过账。盘点前建议先导出当前库存备查。',
            actions=[
                {'label': '盘点列表', 'url': url_for('check_list')},
                {'label': '新建盘点单', 'url': url_for('check_legacy_page')},
                {'label': '查询库存', 'url': url_for('stock_query')},
            ],
        )

    if general_help and not any(word in compact for word in ('入库', '到货', '收货', '来料', '领料', '出库', '发料', '采购', '扫码', '手机', 'app', 'APP', '条码', '盘点', '盘库', '物料', '基础资料', '供应商', '客户')):
        return _ai_json_response(
            '这个系统可以按“先建资料、再做单据、最后查报表”的顺序用：1. 先维护仓库、物料、供应商/客户；2. 采购先做采购申请和采购订单；3. 到货后做入库单；4. 生产或销售领用时做领料单；5. 每天看首页待处理、库存异常和库存查询。',
            actions=[
                {'label': '物料档案', 'url': url_for('material_list')},
                {'label': '采购申请', 'url': url_for('purchase_request_list')},
                {'label': '新建入库单', 'url': '/in_order/add'},
                {'label': '新建领料单', 'url': '/out_order/add'},
                {'label': '待处理中心', 'url': url_for('pending_documents')},
            ],
        )

    if any(word in compact for word in ('物料', '基础资料', '供应商', '客户', '仓库')):
        return _ai_json_response(
            '基础资料建议先按这个顺序维护：1. 仓库；2. 物料分类和单位；3. 供应商/客户；4. 物料档案。物料编码建议保持唯一、稳定，后续出入库和扫码都依赖它。',
            actions=[
                {'label': '物料档案', 'url': url_for('material_list')},
                {'label': '仓库资料', 'url': url_for('warehouse_list')},
                {'label': '供应商', 'url': url_for('supplier_list')},
                {'label': '客户', 'url': url_for('customer_list')},
            ],
        )

    return _ai_json_response(
        '你可以先按这条主线使用：先维护基础资料，再做采购申请和采购订单，到货后入库；生产或销售领用时做领料单；每天看首页待处理和库存异常。你也可以直接问我“怎么入库”“怎么领料”“怎么采购”“怎么扫码”。',
        actions=[
            {'label': '物料档案', 'url': url_for('material_list')},
            {'label': '采购申请', 'url': url_for('purchase_request_list')},
            {'label': '入库列表', 'url': '/in_order'},
            {'label': '领料列表', 'url': '/out_order'},
            {'label': '待处理中心', 'url': url_for('pending_documents')},
        ],
    )


def _ai_stock_shortage_help_response(message):
    compact = (message or '').strip().replace(' ', '')
    shortage_words = (
        '库存不足', '库存不够', '不够库存', '低库存', '负库存', '缺料', '缺货',
        '欠料', '没库存', '没有库存', '库存没了', '库存不够用', '不够用了',
        '没有了', '没了', '没货', '无货', '断货', '用完了', '没有料',
    )
    if not compact or not any(word in compact for word in shortage_words):
        return None

    mentioned_materials = _ai_find_materials_from_message(message, limit=5)
    negative_query = Material.query.options(joinedload(Material.unit)).filter(Material.stock < 0)
    low_query = Material.query.options(joinedload(Material.unit)).filter(_material_low_stock_filter())
    negatives = negative_query.order_by(Material.stock.asc()).limit(8).all()
    lows = low_query.order_by(Material.stock.asc()).limit(8).all() if inventory_alert_enabled() else []

    cards = []
    seen_ids = set()
    for material in mentioned_materials + negatives + lows:
        if material.id in seen_ids:
            continue
        seen_ids.add(material.id)
        cards.append(_ai_material_payload(material))
        if len(cards) >= 8:
            break

    if mentioned_materials:
        first = mentioned_materials[0]
        stock, min_stock, safety_stock, alert_status = _material_alert_status_values(first)
        label = inventory_alert_status_label(alert_status, stock, min_stock, safety_stock)
        unit = first.unit.name if first.unit else ''
        reply = (
            f'已识别到物料 {first.code or ""} {first.name or ""} {first.spec or ""}，当前库存 {normalize_stock_quantity(stock)}{unit}，库存状态：{label}。'
            '这种情况不要只问“怎么办”，按缺料处理：'
            '1. 先点库存查询确认该物料是否在其他仓库/库位还有可用库存；'
            '2. 查该物料流水，看是否有未完成入库、误出库或盘点差异；'
            '3. 如果只是实物已到但没入账，补做入库或盘点调整；'
            '4. 如果确实没有货，立即发起采购申请，并把物料编码、规格和需求数量写清楚；'
            '5. 采购到货后从采购订单下推入库，再安排领料。'
        )
    else:
        # AI_FIX_TASK: AI-C01-FIX-ABILITY-20270101
        negative_count = negative_query.count()
        alert_status = (
            f'当前系统发现负库存 {negative_count} 项、低库存 {low_query.count()} 项。'
            if inventory_alert_enabled()
            else f'当前系统发现负库存 {negative_count} 项；库存预警未启用，低库存按最低库存规则暂不统计。'
        )
        reply = (
            f'{alert_status}库存不足不要直接强行出库，建议按顺序处理：'
            '1. 先查库存确认物料编码、仓库/库位和实际可用数；'
            '2. 查最近入库、出库、盘点流水，排除单据未完成或账实差异；'
            '3. 有实物没入账就补做入库或盘点调整；'
            '4. 确实缺料就发起采购申请或采购订单，到货后再入库；'
            '5. 已经负库存的物料优先处理，避免继续领料扩大差异。'
        )

    material_search = (mentioned_materials[0].code or mentioned_materials[0].name or '') if mentioned_materials else ''
    stock_query_url = url_for('stock_query', search=material_search) if material_search else url_for('stock_query')
    material_list_url = url_for('material_list', search=material_search) if material_search else url_for('material_list', stock_filter='low')
    return _ai_json_response(
        reply,
        cards,
        [
            {'label': '库存查询', 'url': stock_query_url},
            {'label': '物料档案', 'url': material_list_url},
            {'label': '采购申请', 'url': url_for('purchase_request_add_page')},
            {'label': '新建入库单', 'url': '/in_order/add'},
        ],
    )


def _ai_material_not_found_response(message, parsed_intent=None):
    """查库存明确提到物料但档案未命中时的友好提示（FIX-2026-10-10）。"""
    # 从意图或原文提取物料名提示
    hint_name = None
    if parsed_intent and parsed_intent.get('name'):
        hint_name = parsed_intent['name']
    if not hint_name:
        # 回退：取消息里最长的中文词
        import re as _re
        tokens = _re.findall(r'[\u4e00-\u9fff]{2,4}', message or '')
        hint_name = max(tokens, key=len) if tokens else None

    parts = ['在物料档案中没有找到']
    if hint_name:
        # 相近候选（放宽一层：名称任一字段模糊）
        from sqlalchemy import or_
        nearby = (Material.query.filter(or_(
            Material.name.ilike(f'%{hint_name[:2]}%'),
            Material.remark.ilike(f'%{hint_name}%'),
        )).order_by(Material.code.asc()).limit(3).all())
        if nearby:
            names = '、'.join(f'{m.name}（{m.spec or "无规格"}）' for m in nearby)
            parts.append(f'与「{hint_name}」相近的物料：{names}。')
        else:
            parts.append(f'与「{hint_name}」相近的物料。')
    parts.append('请确认物料名称，或到「物料管理」中新建该物料档案。')
    actions = [{'label': '物料管理', 'url': url_for('material_list')}]
    return _ai_json_response(''.join(parts), actions=actions)


def _ai_knowledge_response(message, context=None, force=False):
    if not force and not is_knowledge_question(message):
        return None
    if not _ai_capability_allowed('knowledge_base'):
        return _ai_permission_denied_response('knowledge_base')
    entries = search_knowledge_entries(message, limit=4)
    if not entries:
        return None

    lines = ['**WMS知识库命中**']
    cards = []
    actions = []
    seen_endpoints = set()
    for index, entry in enumerate(entries, 1):
        try:
            page_url = url_for(entry.page_endpoint)
        except Exception:
            page_url = ''
        lines.extend([
            f'{index}. **{entry.title}**',
            f'- 操作说明：{entry.summary}',
            f'- 业务规则：{entry.rule}',
            f'- 页面入口：{entry.page_label}',
            f'- 边界：{entry.data_boundary}',
        ])
        cards.append({
            'title': entry.title,
            'meta': f'{entry.page_label}；{entry.rule}',
            'url': page_url,
        })
        if page_url and entry.page_endpoint not in seen_endpoints:
            actions.append({'label': entry.page_label, 'url': page_url})
            seen_endpoints.add(entry.page_endpoint)

    lines.append(_ai_data_source_footer(
        'AI知识库',
        '页面操作、状态规则、SOP和报表口径；不包含实时库存数量或单据余额',
        ['ai.knowledge.AI_KNOWLEDGE_BASE'],
    ))
    return _ai_json_response('\n'.join(lines), cards, actions[:4])
