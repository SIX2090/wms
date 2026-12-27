"""HTTP request policy and cache headers, registered by the application in order."""
from flask import current_app, flash, jsonify, redirect, request, session, url_for
from flask_login import current_user

from core.auth import _resolve_bearer_user_silent, wants_json_error_response
from core.responses import api_error
from utils import (
    READ_ONLY_ALLOWED_POST_ENDPOINTS, READ_ONLY_ALWAYS_ALLOWED_ENDPOINTS,
    READ_ONLY_DENY_MSG, WRITE_RESTRICTED_ROLES, WRITE_RESTRICTED_SELF_GATED_ENDPOINTS,
    is_read_only_role, read_only_path_denied,
)


def apply_security_headers(response):
    for header, value in current_app.config.get('SECURITY_HEADERS', {}).items():
        response.headers.setdefault(header, value)
    from services.material_form_policy import apply_material_script_policy
    apply_material_script_policy(response)

    if request.path.startswith('/static/'):
        response.headers['Cache-Control'] = 'public, max-age=31536000'
        response.headers.pop('Pragma', None)
        response.headers.pop('Expires', None)
        return response

    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    return response


def block_location_modules_when_disabled():
    """Keep core transfer/adjustment available when location control is off.

    Location management controls location-level validation only; it must not
    disable warehouse-level transfer or inventory adjustment workflows.
    """
    return None


def refresh_session_lifetime():
    """滑动会话过期时间：每次业务请求刷新会话，公开静态资源跳过避免触发数据库 load_user。"""
    if request.endpoint == 'static' and not (request.path or '').startswith('/static/uploads/print_templates/'):
        return None
    if current_user.is_authenticated and session.permanent:
        session.permanent = True  # 触发 Flask 重新计算过期时间


def enforce_initial_password_change():
    # AUD-022：收窄强制改密豁免名单，移除 17 个业务打印路由，
    # 仅保留登录/退出/改密/CSRF 刷新/静态资源，避免未改初始弱口令时泄露单据与单价。
    EXEMPT_ENDPOINTS = {
        'static', 'login', 'change_own_password', 'logout', 'api_csrf_refresh',
    }
    if request.endpoint in EXEMPT_ENDPOINTS:
        return None
    if current_user.is_authenticated and getattr(current_user, 'must_change_password', False):
        if request.path.startswith('/api/') or request.is_json:
            return jsonify({'status': 'error', 'msg': '请先修改初始密码', 'redirect': url_for('change_own_password')}), 403
        return redirect(url_for('change_own_password'))
    return None

# BUG-2026-07-29-007: URL 查询参数长度限制
# 防止超长查询串（>2KB）被静默接受。Werkzeug 默认 8KB 限制太宽松，
# 业务侧 2KB 已经足够任何合理条件组合。返回 414 URI Too Long。
QUERY_STRING_MAX_LENGTH = 2048


def limit_query_string_length():
    if len(request.query_string) > QUERY_STRING_MAX_LENGTH:
        return api_error(f'查询参数过长（{len(request.query_string)} > {QUERY_STRING_MAX_LENGTH} 字节）', code=414)
    return None


# AUD-010：低权限（user/viewer）允许访问的公共/非商业只读路径前缀与端点（其余商业单据/报表/导出/打印/录入页统一拒绝）
_LOW_PRIV_ALLOWED_ENDPOINTS = frozenset({
    'static', 'login', 'logout', 'change_own_password', 'edit_my_profile',
    'api_csrf_refresh', 'index', 'favicon', 'health', 'health_check',
    'print_templates', 'download_builtin_print_template', 'create_blank_print_template',
    'upload_print_template', 'download_print_template', 'print_template_name_action',
    'in_order_print_template_list', 'add_in_order_print_template',
    'out_order_print_template_list', 'add_out_order_print_template',
    'global_print_template_editor_page', 'global_print_template_grid_read',
    'global_print_template_grid_write', 'global_print_template_preview_data',
    'in_order_print_template_editor_page', 'in_order_print_template_grid_read',
    'in_order_print_template_grid_write', 'in_order_print_template_preview_data',
    'out_order_print_template_editor_page', 'out_order_print_template_grid_read',
    'out_order_print_template_grid_write', 'out_order_print_template_preview_data',
    'doc_print_templates_json',
})

# AUD-010：低权限（user/viewer）严禁访问的商业数据批量导出与移动端商业单据拉库接口
_LOW_PRIV_FORBIDDEN_EXPORT_PATHS = (
    '/customer/export', '/supplier/export', '/employee/export',
    '/sales/export', '/purchase_order/export', '/in_order/export',
    '/out_order/export', '/subcontract/export',
    '/subcontract/issue/export', '/subcontract_issue/export',
    '/subcontract/receive/export', '/subcontract_receive/export',
    '/adjustment/export', '/check/export', '/requisition/export',
    '/transfer/export', '/opening_stock/export', '/opening_stock/progress/export',
    '/contract/export', '/material/export',
    '/api/share_pdf/', '/api/share_image/',
    '/api/mobile/in_order/', '/api/mobile/out_order/',
    '/api/mobile/purchase_order/', '/api/mobile/sales/', '/api/mobile/subcontract/',
)

# 带单据 ID 的单张导出路径（同样禁止 user/viewer 拉取完整商业/库存明细）
import re as _re
_LOW_PRIV_FORBIDDEN_EXPORT_REGEX = _re.compile(
    r'^/(?:purchase_order|check|requisition|transfer|sales|sales/quotes|subcontract|subcontract/issue|subcontract/receive)/\d+/export$'
    r'|^/contract/\d+/project-bom/export$'
)

# user（普通最低权限）额外禁访商业单价/月结财务成本报表
_USER_FORBIDDEN_REPORT_PREFIXES = (
    '/sales/price_analysis', '/report/view/warehouse_monthly',
    '/report/api/warehouse_monthly', '/report/view/purchase_',
    '/report/api/purchase_',
)

# 跨岗商业导出与采购/销售合同主路径隔离（不误伤既有只读追踪视图与下拉联想 API）
_ROLE_FORBIDDEN_EXPORT_PREFIXES = {
    'sales': ('/purchase_order/export', '/supplier/export', '/purchase_order'),
    'purchase': ('/sales/export', '/customer/export'),
    'production': ('/sales/export', '/customer/export', '/purchase_order/export', '/supplier/export'),
}


def enforce_read_only_role():
    """AI-WMS-FINANCE-ROLE / AUD-010 / AUD-022：只读角色写总闸 + Bearer 只读总闸 + 商业敏感域读隔离。"""
    if request.endpoint == 'static' and not (request.path or '').startswith('/static/uploads/print_templates/'):
        return None
    from flask import g
    try:
        is_web_auth = bool(current_user and current_user.is_authenticated)
        actor = current_user if is_web_auth else _resolve_bearer_user_silent()
    except Exception:
        # 兼容测试环境中 db.session.remove() 后残留的脱管 _login_user
        if hasattr(g, '_login_user'):
            delattr(g, '_login_user')
        actor = _resolve_bearer_user_silent()
    if actor is None:
        return None
    try:
        if not getattr(actor, 'is_authenticated', True):
            return None
        role = getattr(actor, 'role', None)
    except Exception:
        role = getattr(actor, '__dict__', {}).get('role')
    if role == 'admin':
        return None
    endpoint = request.endpoint or ''
    path = request.path or ''

    # 1. 登录/退出/改密/模板在线编辑等公共端点放行（注意：模板设默认与删除已移出此白名单）
    if endpoint in READ_ONLY_ALWAYS_ALLOWED_ENDPOINTS:
        return None

    # 2. AUD-010：商业导出、敏感报表、分享与移动端商业单据隔离
    def _deny_response(msg):
        if wants_json_error_response() or path.startswith(('/api/', '/mobile/api/', '/report/api/')):
            return jsonify({'status': 'error', 'msg': msg}), 403
        flash(msg, 'danger')
        return redirect(url_for('index'))

    is_ro = is_read_only_role(role)
    is_write_restricted = role in WRITE_RESTRICTED_ROLES

    if is_write_restricted and not is_ro and request.method in ('GET', 'HEAD', 'OPTIONS'):
        # 普通业务请求按原角色和端点授权，不得因附带 ptoken 查询参数放宽读/导出隔离；
        # 匿名合法打印代理在上方 actor is None 处交由 utils.print_token_or_login_required 专用验签绑定。
        if endpoint not in _LOW_PRIV_ALLOWED_ENDPOINTS:
            if (
                any(
                    path == p or path.startswith(p if p.endswith('/') else p + '/') or path.startswith(p + '_')
                    for p in _LOW_PRIV_FORBIDDEN_EXPORT_PATHS
                )
                or _LOW_PRIV_FORBIDDEN_EXPORT_REGEX.match(path)
            ):
                return _deny_response('当前账号没有权限访问该业务数据')
            if role == 'user' and any(path == p or path.startswith(p) for p in _USER_FORBIDDEN_REPORT_PREFIXES):
                return _deny_response('当前账号没有权限查看商业财务报表')

    if role in _ROLE_FORBIDDEN_EXPORT_PREFIXES and request.method in ('GET', 'HEAD', 'OPTIONS'):
        if not path.startswith('/api/'):
            for forbidden in _ROLE_FORBIDDEN_EXPORT_PREFIXES[role]:
                if path == forbidden or path.startswith(forbidden + '/') or path.startswith(forbidden + '_'):
                    if not path.endswith('/api/search'):
                        return _deny_response('当前岗位没有权限访问该业务模块')

    if not is_ro and not is_write_restricted:
        return None

    # 财务只读角色的管理类页面拒绝
    if is_ro and read_only_path_denied():
        return _deny_response('当前账号没有权限访问该页面')
    # GET/HEAD/OPTIONS 不改数据，放行
    if request.method in ('GET', 'HEAD', 'OPTIONS'):
        return None
    # 改自己的密码、退出登录，以及"查询/导出"这类不落库的 POST 仍然放通
    if endpoint in READ_ONLY_ALLOWED_POST_ENDPOINTS:
        return None
    # viewer/user 在自带角色/能力/灰度审计门禁或非计费辅助的 AI/媒体端点交由路由自身校验与审计
    if is_write_restricted and not is_ro and endpoint in WRITE_RESTRICTED_SELF_GATED_ENDPOINTS:
        return None
    if wants_json_error_response():
        return jsonify({'status': 'error', 'msg': READ_ONLY_DENY_MSG}), 403
    flash(READ_ONLY_DENY_MSG, 'danger')
    return redirect(request.referrer or url_for('index'))
