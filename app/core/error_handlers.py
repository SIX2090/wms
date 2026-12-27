"""Error negotiation and login redirects. No route registration on import."""
from flask import current_app, flash, jsonify, redirect, render_template, request, url_for
from werkzeug.exceptions import HTTPException

from core.auth import get_next_target, wants_json_error_response
from core.responses import _db_safe_rollback, api_error
from services.warehouse_identity import WarehouseIdentityError


def not_found(e):
    """404错误处理"""
    if wants_json_error_response():
        return jsonify({'status': 'error', 'msg': '请求的资源不存在'}), 404
    return render_template('404.html'), 404


def method_not_allowed(e):
    """405错误处理"""
    if wants_json_error_response():
        return jsonify({'status': 'error', 'msg': '请求方式不被允许'}), 405
    return render_template('405.html'), 405


def handle_csrf_error(e):
    """CSRF 错误处理

    WMS-BUG-2026-07-30-003：用户停留超过 30 分钟后点登录或提交表单，
    旧版本直接渲染 csrf_error.html 并显示"5 秒后自动刷新"，但 5 秒倒计时结束后
    浏览器会携带**同一个已过期的 csrftoken cookie**重新发起请求，循环失败，
    用户无法继续操作。
    修复：根据请求路径和 referrer 智能重定向，让浏览器拿到新 csrftoken 再操作。
    """
    _db_safe_rollback()
    msg = '请求已过期或缺少安全令牌，请刷新页面后重试'
    if wants_json_error_response():
        return jsonify({'status': 'error', 'msg': msg}), 400

    # 业务路径智能跳转
    try:
        target = None
        if request.method == 'POST':
            path = (request.path or '').rstrip('/')
            # 1) 登录页 POST 失败：直接重定向到 GET /login，让浏览器重新拿到 csrftoken
            if path == '/login' or path.endswith('/login'):
                target = url_for('login')
            # 2) 修改密码页 POST 失败：跳到 change_own_password（保持 next）
            elif path.endswith('/user/change_password'):
                target = url_for('change_own_password')
            # 3) 其他业务 POST：回首页（清掉旧 token，让下一个 GET 拿新 token）
            else:
                target = url_for('index')
        if target:
            # 用 redirect 而不是 render，避免浏览器在原 POST URL 上再次提交
            resp = redirect(target)
            # 强制覆盖 csrftoken cookie，使下一次 GET 拿到新 token
            resp.set_cookie('csrf_token', '', expires=0, path='/')
            return resp, 302
    except Exception:
        current_app.logger.exception('handle_csrf_error 智能重定向失败，回退到错误页')

    try:
        return render_template('csrf_error.html'), 400
    except Exception:
        return msg, 400


def internal_error(e):
    """500错误处理"""
    current_app.logger.error(f"500 Error: {str(e)}")
    # BUG-2026-08-05-005: 连接已损坏时 rollback 可能再次抛错，异常会逃出 Flask，
    # waitress 直接返回纯文本 "Internal Server Error"，前端 r.json() 解析失败。
    _db_safe_rollback()
    if wants_json_error_response():
        return jsonify({'status': 'error', 'msg': '服务器内部错误'}), 500
    return '服务器内部错误，请稍后重试', 500


def handle_exception(e):
    """全局异常处理"""
    if isinstance(e, WarehouseIdentityError):
        _db_safe_rollback()
        return api_error(str(e))
    if isinstance(e, HTTPException):
        if wants_json_error_response():
            return jsonify({'status': 'error', 'msg': e.description or e.name}), e.code
        return e

    import traceback
    error_trace = traceback.format_exc()
    current_app.logger.error(f"Exception: {str(e)}\n{error_trace}")
    # BUG-2026-08-05-005: rollback 失败不得逃出错误处理器，否则 waitress 兜底
    # 返回英文纯文本，前端完全看不到真实错误。
    _db_safe_rollback()
    if wants_json_error_response():
        resp = {'status': 'error', 'msg': '服务器内部错误，请稍后重试'}
        if current_app.config.get('DEBUG'):
            resp['trace'] = error_trace
        return jsonify(resp), 500
    # BUG-2026-08-05-005: 原先 DEBUG/非 DEBUG 两个分支都返回英文
    # "Internal Server Error" 纯文本，AJAX 调用方 r.json() 直接解析失败。
    # 与 internal_error 对齐，非 JSON 场景返回可读的中文提示。
    if current_app.config.get('DEBUG'):
        return f"服务器内部错误，请稍后重试\n{error_trace}", 500
    return '服务器内部错误，请稍后重试', 500


def unauthorized():
    if wants_json_error_response():
        return jsonify({'status': 'error', 'msg': '未登录或登录已过期'}), 401
    # 首页是正常登录入口，多余的警告会让桌面登录页跳过开场动画。
    if request.path != '/':
        flash('请先登录后再继续', 'warning')
    next_target = get_next_target()
    return redirect(url_for('login', next=next_target))
