"""AI-C14 产品改进建议和能力路线图，AI-C15 管理任务摘要。"""
from ai.analysis.task_list import _build_task_list
from ai.help_intents import (
    _ai_is_ai_benchmark_roadmap_question, _ai_is_product_suggestion_question,
    _ai_is_task_list_question,
)
from ai.read_answers import can_query as _ai_capability_allowed
from ai.reply_cards import _ai_json_response, _ai_permission_denied_response
from core.settings import inventory_alert_enabled, location_management_enabled
from ai.ops.assistant_status import _status
from flask import url_for
from models import Customer, Material, Supplier
from services.document_watch import PENDING_DOCUMENT_MODULES
from services.purchase_monitor import build_purchase_order_todo_summary
from services.report_catalog import REPORT_DEFINITIONS
from services.stock_predicates import _material_low_stock_filter


def _ai_product_suggestion_response(message, context=None, force=False):
    if not force and not _ai_is_product_suggestion_question(message):
        return None

    material_count = Material.query.count()
    supplier_count = Supplier.query.count()
    customer_count = Customer.query.count()
    low_count = Material.query.filter(_material_low_stock_filter()).count() if inventory_alert_enabled() else 0
    negative_count = Material.query.filter(Material.stock < 0).count()
    pending_count = sum(
        config['model'].query.filter(config['model'].status.in_(config['status'])).count()
        for config in (PENDING_DOCUMENT_MODULES or [])
    )
    report_count = len(REPORT_DEFINITIONS or {})
    ai_ready = _status().configured()
    vision_ready = ai_ready and _status().vision_enabled()
    purchase_summary = build_purchase_order_todo_summary()
    backup_files = _status().backups()

    suggestions = []

    def add_suggestion(priority, module, title, reason, action):
        suggestions.append({
            'priority': priority,
            'module': module,
            'title': title,
            'reason': reason,
            'action': action,
        })

    if material_count == 0 or supplier_count == 0:
        add_suggestion(5, '基础资料', '做基础资料初始化向导', '物料或供应商数据偏少，新用户需要按单位、分类、供应商、物料顺序导入。', '提供导入步骤、模板入口、导入后体检。')
    if low_count or negative_count:
        add_suggestion(5, '库存执行', '强化库存异常闭环', f'当前低库存 {low_count} 项、负库存 {negative_count} 项。', '增加异常原因、责任人、处理状态和关闭记录。')
    if purchase_summary.get('overdue_count', 0):
        add_suggestion(5, '采购', '增加采购交期跟踪看板', f'当前逾期采购 {purchase_summary.get("overdue_count", 0)} 张。', '按供应商、采购员、预计到货日跟踪催交和延期原因。')
    if not vision_ready:
        add_suggestion(4, 'AI识图', '完善图片识别配置和样例库', '送货单/标签识别依赖视觉模型，当前图片识别未完全就绪。', '提供测试样张、字段映射、低置信度确认页。')
    if pending_count:
        add_suggestion(4, '待办中心', '增强待处理中心优先级', f'当前待处理单据 {pending_count} 张。', '增加超期、金额、库存影响、来源单据的综合排序。')
    if report_count < 8:
        add_suggestion(3, '报表', '补齐经营分析报表', f'当前报表定义 {report_count} 个。', '核对当前角色的经营分析报表权限与数据完整性。')
    if not backup_files:
        add_suggestion(4, '系统管理', '增加备份提醒和升级前检查', '未发现数据库备份文件。', '在导入、升级、批量删除前提示先备份。')
    if location_management_enabled():
        add_suggestion(3, '仓库执行', '增强库位作业体验', '系统已启用库位管理。', '增加库位推荐、库位库存差异、扫码上架/拣货路线。')
    else:
        add_suggestion(2, '仓库执行', '评估是否启用库位管理', '当前未启用库位管理。', '如果仓库有多货架/多库区，应启用库位并做库位库存控制。')

    add_suggestion(4, '移动端/PDA', '增强扫码闭环', '仓库高频作业依赖扫码效率。', '完善扫码入库、扫码出库、盘点、调拨、条码打印和异常提示。')
    add_suggestion(3, '权限审计', '用操作审计页面复核风险', '系统已提供操作审计筛选页，可按用户、动作、对象、时间、IP定位。', '定期筛选删除、反审、恢复、备份等风险操作并留痕。')
    add_suggestion(3, 'AI助手', '增加“建议转任务”能力', 'AI建议目前是文本和卡片。', '后续可把建议生成待办草稿，由管理员确认后进入任务清单。')

    suggestions.sort(key=lambda row: row['priority'], reverse=True)
    cards = []
    for item in suggestions[:12]:
        if item['module'] == '基础资料':
            url = url_for('material_list')
        elif item['module'] == '采购':
            url = url_for('purchase_order_list')
        elif item['module'] == '报表':
            url = url_for('report_dashboard')
        elif item['module'] == '系统管理':
            url = url_for('system_settings_page')
        elif item['module'] == '权限审计':
            url = url_for('operation_audit_page')
        else:
            url = url_for('index')
        cards.append({
            'title': f'{item["module"]}：{item["title"]}',
            'meta': f'优先级 {item["priority"]}；{item["reason"]}',
            'url': url,
            'prompt': '操作日志审计' if item['module'] == '权限审计' else None,
        })

    lines = [
        '**仓库管理软件改进建议**',
        f'- 当前数据：物料 {material_count} 个，供应商 {supplier_count} 个，客户 {customer_count} 个；待处理单据 {pending_count} 张。',
        f'- 库存状态：低库存 {low_count} 项，负库存 {negative_count} 项；采购逾期 {purchase_summary.get("overdue_count", 0)} 张。',
        f'- 系统能力：报表 {report_count} 个；AI大模型 {"已配置" if ai_ready else "未配置"}；图片识别 {"已就绪" if vision_ready else "未就绪"}。',
        '',
        '| 优先级 | 模块 | 建议功能 | 原因 |',
        '|---:|---|---|---|',
    ]
    for item in suggestions[:10]:
        lines.append(f'| {item["priority"]} | {item["module"]} | {item["title"]} | {item["reason"]} |')
    lines.extend([
        '',
        '建议开发顺序：先补数据质量和异常闭环，再做采购交期、扫码作业、审计报表，最后把AI建议转成可确认的任务清单。',
        'AI只提出软件改进建议，不自动改代码、不自动改配置。',
    ])
    return _ai_json_response(
        '\n'.join(lines),
        cards,
        [
            {'label': '基础资料体检', 'url': '#', 'prompt': '基础资料AI体检'},
            {'label': '采购工作台', 'url': '#', 'prompt': '采购工作台'},
            {'label': '系统体检', 'url': '#', 'prompt': '系统管理AI体检'},
            {'label': '操作审计', 'url': url_for('operation_audit_page')},
            {'label': '日志审计AI', 'url': '#', 'prompt': '操作日志审计'},
        ],
    )


def _ai_benchmark_roadmap_response(message, context=None, force=False):
    if not force and not _ai_is_ai_benchmark_roadmap_question(message):
        return None

    ai_ready = _status().configured()
    vision_ready = ai_ready and _status().vision_enabled()
    low_count = Material.query.filter(_material_low_stock_filter()).count() if inventory_alert_enabled() else 0
    purchase_summary = build_purchase_order_todo_summary()
    report_count = len(REPORT_DEFINITIONS or {})
    skill_titles = [skill.get('title') for skill in _status().skills() if skill.get('title')]
    has_agent = any('Agent' in title or '巡检' in title for title in skill_titles)
    has_purchase_ai = any('采购' in title for title in skill_titles)
    has_system_ai = any('系统' in title or '权限' in title or '日志' in title for title in skill_titles)

    roadmap = [
        {
            'benchmark': 'Microsoft Copilot',
            'target': '自然语言操作、Excel/微信/图片转单据',
            'current': '已支持文本/微信生成草稿、送货单图片识别、识图自检' if vision_ready else '已支持文本/微信生成草稿；图片识别需配置视觉模型',
            'gap': 'Excel整表解析、跨页复制粘贴、从邮件/聊天自动抽取上下文还可增强',
            'next': '开发Excel/剪贴板表格识别，统一进入草稿确认页',
            'priority': 5,
        },
        {
            'benchmark': 'SAP Joule',
            'target': '流程建议、异常解释、采购/库存闭环',
            'current': f'已有异常工作台、采购工作台、低库存请购草稿；低库存 {low_count} 项，采购逾期 {purchase_summary.get("overdue_count", 0)} 张',
            'gap': '异常处理状态、责任人、关闭记录还不完整',
            'next': '开发库存异常闭环表：原因、责任人、处理动作、关闭状态',
            'priority': 5,
        },
        {
            'benchmark': 'Oracle AI Agent',
            'target': '采购Agent、仓库Agent、系统管理Agent等角色型智能体',
            'current': f'已具备{"Agent巡检、" if has_agent else ""}采购、系统管理、权限、日志、基础资料等AI技能',
            'gap': 'Agent还主要是即时问答，缺少定时巡检、任务派发和执行记录',
            'next': '开发AI任务中心：建议转任务、定时巡检、人工确认后关闭',
            'priority': 4,
        },
        {
            'benchmark': '金蝶/用友',
            'target': '中国ERP单据、审核、下推、反审、报表、基础资料习惯',
            'current': f'已有采购申请下推采购订单、采购订单下推入库、待办中心、报表 {report_count} 个、基础资料体检',
            'gap': '部分列表缺少下一动作/阻塞原因，审计导出和字段级自定义还可增强',
            'next': '补齐单据列表“下一动作”和“阻塞原因”，完善操作审计导出和追踪',
            'priority': 4,
        },
    ]

    cards = []
    for item in roadmap:
        if item['benchmark'] == 'Microsoft Copilot':
            prompt = '识别送货单图片并生成采购入库单草稿'
            url = '#'
        elif item['benchmark'] == 'SAP Joule':
            prompt = '仓库异常工作台'
            url = '#'
        elif item['benchmark'] == 'Oracle AI Agent':
            prompt = 'Agent巡检仓库'
            url = '#'
        else:
            prompt = '基础资料AI体检'
            url = '#'
        cards.append({
            'title': f'{item["benchmark"]}：{item["target"]}',
            'meta': f'优先级 {item["priority"]}；下一步：{item["next"]}',
            'url': url,
            'prompt': prompt,
        })

    lines = [
        '**AI能力对标路线图**',
        f'- 当前AI状态：大模型 {"已配置" if ai_ready else "未配置"}；图片识别 {"已就绪" if vision_ready else "未就绪"}；本地AI技能 {len(_status().skills())} 个。',
        f'- 采购AI：{"已具备" if has_purchase_ai else "待增强"}；系统管理AI：{"已具备" if has_system_ai else "待增强"}；角色Agent：{"已具备" if has_agent else "待增强"}。',
        '',
        '| 标杆 | 学什么 | 当前已有 | 缺口 | 下一步 |',
        '|---|---|---|---|---|',
    ]
    for item in roadmap:
        lines.append(f'| {item["benchmark"]} | {item["target"]} | {item["current"]} | {item["gap"]} | {item["next"]} |')
    lines.extend([
        '',
        '建议优先级：1. Excel/剪贴板转单据；2. 库存异常闭环；3. AI任务中心；4. 单据下一动作和审计页面。',
        'AI路线图只做规划和对标，不自动修改系统配置或业务数据。',
    ])
    return _ai_json_response(
        '\n'.join(lines),
        cards,
        [
            {'label': '软件建议', 'url': '#', 'prompt': '仓库管理软件改进建议'},
            {'label': '异常工作台', 'url': '#', 'prompt': '仓库异常工作台'},
            {'label': '采购工作台', 'url': '#', 'prompt': '采购工作台'},
            {'label': '系统体检', 'url': '#', 'prompt': '系统管理AI体检'},
        ],
    )


def _ai_task_list_response(message, context=None, force=False):
    if not force and not _ai_is_task_list_question(message):
        return None
    if not _ai_capability_allowed('admin_insights'):
        return _ai_permission_denied_response('admin_insights')

    return _build_task_list(
        llm_configured=_status().configured, vision_enabled=_status().vision_enabled,
        registered_backups=_status().backups,
    )
