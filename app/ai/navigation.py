"""助手业务入口索引及页面检索。"""
# AI_TASK: AI-C01
from ai.help_intents import _ai_is_page_navigation_question
from ai.reply_cards import _ai_json_response
from flask import current_app as app, url_for


def _ai_safe_url_for(endpoint, **values):
    """安全生成 URL；endpoint 不存在或生成失败返回空串。

    BUG-2026-09-28-001：本函数曾在 app.py 中被定义两次（此处与历史 31900 行），
    后者签名 `(endpoint: str) -> str` 不支持 **values，覆盖前者后导致
    `_ai_page_navigation_catalog` 中带 routing values 的 3 个条目
    （采购入库列表 / 销售出库 / 风险操作审计）在 url_for 处抛 TypeError，
    被静默吞成空串后从 AI 导航目录消失。现合并为单一定义：
    保留 **values 能力，同时保持「失败返回空串」的调用方契约（caller 用
    `if not url: continue` 判断），失败路径补日志以满足 A12（失败可见）。
    """
    if not endpoint or endpoint not in app.view_functions:
        return ''
    try:
        return url_for(endpoint, **values)
    except Exception as exc:  # noqa: BLE001 - 单个页面失败不应影响整个目录
        app.logger.warning('AI 导航 URL 生成失败: endpoint=%s values=%s err=%s',
                           endpoint, values, exc)
        return ''


def _ai_page_navigation_catalog():
    pages = [
        ('首页', '工作台', 'index', {}, ('首页', '仪表盘', '工作台', '主页')),
        ('采购申请列表', '采购', 'purchase_request_list', {}, ('采购申请', '请购', '请购单', '采购需求')),
        ('新建采购申请', '采购', 'purchase_request_add_page', {}, ('新建采购申请', '新增采购申请', '创建请购', '补货请购')),
        ('采购订单列表', '采购', 'purchase_order_list', {}, ('采购订单', '采购单', '采购列表', '订单采购')),
        ('新建采购订单', '采购', 'purchase_order_add_page', {}, ('新建采购订单', '新增采购订单', '创建采购订单')),
        ('采购入库列表', '采购/库存', 'in_order_list', {'business_type': '采购入库'}, ('采购入库', '采购收货', '到货入库')),
        ('新建入库单', '库存', 'in_order_add_page', {}, ('新建入库', '新增入库', '入库单', '采购入库单')),
        ('入库明细', '库存', 'in_order_list', {}, ('入库明细', '入库列表', '入库查询')),
        ('领料/出库列表', '库存', 'out_order_list', {}, ('出库', '领料', '领料单', '出库明细', '出库列表')),
        ('新建领料单', '库存', 'out_order_add_page', {}, ('新建领料', '新增领料', '创建领料', '领料开单')),
        ('销售出库', '销售/库存', 'out_order_add_page', {'type': 'sale'}, ('销售出库', '销售单', '客户发货', '销售开单')),
        ('库存盘点', '库存', 'check_list', {}, ('盘点', '盘点单', '库存盘点')),
        ('库存调拨', '库存', 'transfer_list', {}, ('调拨', '调拨单', '库存调拨')),
        ('库存调整', '库存', 'adjustment_list', {}, ('调整单', '库存调整', '库存修正')),
        ('BOM管理', '生产', 'bom_list', {}, ('bom', 'BOM', '物料清单')),
        ('工单领料', '生产', 'requisition_list', {}, ('工单领料', '工单', '生产领料')),
        ('委外管理', '生产', 'subcontract_list', {}, ('委外', '外协', '委外加工')),
        ('物料管理', '基础资料', 'material_list', {}, ('物料', '物料档案', '物料管理', '商品档案')),
        ('供应商管理', '基础资料', 'supplier_list', {}, ('供应商', '供方', '供应商档案')),
        ('客户管理', '基础资料', 'customer_list', {}, ('客户', '客户档案')),
        ('仓库档案', '基础资料', 'warehouse_list', {}, ('仓库', '库房', '仓库档案')),
        ('计量单位', '基础资料', 'unit.unit_list', {}, ('单位', '计量单位')),
        ('物料分类', '基础资料', 'category_list', {}, ('分类', '物料分类')),
        ('部门档案', '基础资料', 'department_list', {}, ('部门', '部门档案')),
        ('员工管理', '基础资料', 'employee_list', {}, ('员工', '员工档案')),
        ('期初库存', '基础资料', 'opening_stock_list', {}, ('期初', '期初库存', '初始库存')),
        ('报表中心', '报表', 'report_list', {}, ('报表', '报表中心')),
        ('数据仪表盘', '报表', 'report_dashboard', {}, ('数据仪表盘', '经营看板', '库存看板')),
        ('系统设置', '系统管理', 'system_settings_page', {}, ('系统设置', 'AI参数', 'AI助手参数', '配置')),
        ('用户管理', '系统管理', 'user_list', {}, ('用户', '账号', '权限', '用户管理')),
        ('审批中心', '系统管理', 'approval_list', {}, ('审批', '审批中心', '待审批')),
        ('操作审计', '系统管理', 'operation_audit_page', {}, ('操作审计', '日志审计', '操作日志', '审计', '日志')),
        ('风险操作审计', '系统管理', 'operation_audit_page', {'risk': '1'}, ('风险日志', '风险操作', '删除记录', '反审记录')),
        ('数据备份', '系统管理', 'backup_page', {}, ('备份', '数据库备份', '数据备份')),
        ('微信分享', '系统管理', 'wechat_share_page', {}, ('微信', '微信分享')),
        ('扫码页面', '移动作业', 'mobile_scan', {}, ('扫码', '手机扫码', 'pda', 'PDA')),
        ('AI物料别名', 'AI助手', 'ai_material_alias_list', {}, ('物料别名', 'AI别名', '识别别名')),
    ]
    catalog = []
    for title, module, endpoint, values, keywords in pages:
        url = _ai_safe_url_for(endpoint, **values)
        if not url:
            continue
        catalog.append({
            'title': title,
            'module': module,
            'endpoint': endpoint,
            'url': url,
            'keywords': keywords,
        })
    return catalog


def _ai_page_navigation_response(message, context=None, force=False):
    if not force and not _ai_is_page_navigation_question(message):
        return None

    compact = (message or '').replace(' ', '').lower()
    catalog = _ai_page_navigation_catalog()
    matches = []
    for page in catalog:
        score = 0
        # AI_FIX_TASK: AI-C01-FIX-ABILITY-20270101
        # “加工单”包含“工单”二字，不能把外协导航排到生产工单后面。
        domain_text = compact
        if page['title'] == '工单领料' and ('外协' in compact or '委外' in compact):
            domain_text = compact.replace('加工单', '')
        for keyword in page['keywords']:
            key = str(keyword or '').replace(' ', '').lower()
            if not key:
                continue
            if key == compact:
                score += 20
            elif key in domain_text:
                score += 8 + min(len(key), 8)
        if page['title'].replace(' ', '').lower() in compact:
            score += 12
        if page['module'].replace(' ', '').lower() in compact:
            score += 3
        if score:
            matches.append((score, page))

    matches.sort(key=lambda item: item[0], reverse=True)
    selected = [page for _, page in matches[:8]]
    if not selected:
        selected = [
            page for page in catalog
            if page['title'] in ('首页', '采购订单列表', '物料管理', '操作审计', '报表中心', '系统设置')
        ][:8]

    cards = [
        {
            'title': f'{page["module"]}：{page["title"]}',
            'meta': '点击打开页面；AI只负责导航，不自动提交、审核或修改数据。',
            'url': page['url'],
        }
        for page in selected
    ]
    lines = [
        '**自然语言打开功能**',
        f'- 已匹配到 {len(selected)} 个页面入口。',
        '- 你可以继续说“打开采购订单”“进入操作审计”“去物料管理”“打开系统设置”。',
        '',
        '| 模块 | 页面 |',
        '|---|---|',
    ]
    for page in selected[:6]:
        lines.append(f'| {page["module"]} | {page["title"]} |')
    lines.append('')
    lines.append('AI只做页面导航，不自动保存、审核、反审、删除或修改业务数据。')
    return _ai_json_response(
        '\n'.join(lines),
        cards,
        [{'label': page['title'], 'url': page['url']} for page in selected[:4]],
    )
