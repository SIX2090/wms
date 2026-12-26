"""AI-C14 系统接口目录的路由识别、分组及管理员查询。"""
from ai.help_intents import _ai_is_system_api_question
from ai.reply_cards import _ai_json_response
from flask import current_app as app
from flask_login import current_user


def _ai_is_api_route(rule):
    route = (rule.rule or '').lower()
    if rule.endpoint == 'static':
        return False
    return route.startswith('/api/') or '/api/' in route


def _ai_api_route_group(route):
    route = route.lower()
    if route.startswith('/api/ai/'):
        return 'AI助手'
    if route in ('/api/login', '/api/inbound', '/api/outbound', '/api/stocktake'):
        return '原生接口'
    if route.startswith('/mobile/api/'):
        return '移动扫码'
    if route.startswith('/api/material') or route.startswith('/material/api/'):
        return '物料'
    if any(route.startswith(prefix) for prefix in (
        '/api/categories', '/api/units', '/api/suppliers', '/api/customers',
        '/warehouse/api/', '/department/api/',
    )):
        return '基础资料'
    if route.startswith('/api/purchase_order/'):
        return '采购'
    if route.startswith('/api/subcontract/'):
        return '委外'
    if route.startswith('/report/api/') or route.startswith('/api/query/') or route.startswith('/api/document_navigation/'):
        return '查询报表'
    if route.startswith('/api/share_'):
        return '打印分享'
    if route.startswith('/api/field_config/'):
        return '字段配置'
    if route.startswith('/label_template/api/') or route.startswith('/api/barcode/') or route.startswith('/api/qrcode/'):
        return '标签条码'
    if route.startswith('/api/wechat_helper/'):
        return '微信助手'
    return '其他'


AI_SYSTEM_API_GROUP_ORDER = [
    'AI助手',
    '原生接口',
    '移动扫码',
    '物料',
    '基础资料',
    '采购',
    '委外',
    '查询报表',
    '打印分享',
    '字段配置',
    '标签条码',
    '微信助手',
    '其他',
]


def _ai_system_api_catalog():
    if getattr(current_user, 'role', None) != 'admin':
        return []
    routes = []
    for rule in app.url_map.iter_rules():
        if not _ai_is_api_route(rule):
            continue
        methods = sorted(method for method in rule.methods if method not in {'HEAD', 'OPTIONS'})
        if not methods:
            continue
        route = rule.rule
        routes.append({
            'route': route,
            'methods': methods,
            'endpoint': rule.endpoint,
            'module': _ai_api_route_group(route),
        })

    order_index = {name: index for index, name in enumerate(AI_SYSTEM_API_GROUP_ORDER)}
    return sorted(routes, key=lambda item: (order_index.get(item['module'], 999), item['route']))


def _ai_system_api_catalog_response(message):
    if not _ai_is_system_api_question(message):
        return None

    if getattr(current_user, 'role', None) != 'admin':
        return _ai_json_response('仅管理员可查看接口目录。')
    routes = _ai_system_api_catalog()
    group_counts = []
    for group in AI_SYSTEM_API_GROUP_ORDER:
        count = sum(1 for item in routes if item['module'] == group)
        if count:
            group_counts.append(f'{group}{count}个')

    cards = []
    for item in routes:
        methods = ','.join(item['methods'])
        cards.append({
            'title': f'{methods} {item["route"]}',
            'meta': f'{item["module"]}；endpoint：{item["endpoint"]}',
        })

    reply = (
        f'能识别。下面是当前 C:\\wms 仓库管理系统运行时代码里已注册的 Flask API/接口路由，共 {len(routes)} 个。'
        f'按模块统计：{"、".join(group_counts)}。'
        '这些接口来自本机 app.url_map，不是大模型猜出来的。调用时注意：页面内接口通常需要先登录；'
        '原生入库、出库、盘点接口一般要先 POST /api/login 获取令牌；带 <id>、<code>、<path:data> 的路由要替换成真实参数。'
    )
    return _ai_json_response(reply, cards)
