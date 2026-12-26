"""AI-C14 系统接口目录的路由识别和分组，不读取应用实例或授权数据。"""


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
