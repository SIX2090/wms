"""AI-C04 网页拒绝响应与 AI-R17-F01 灰度配置快照适配。"""
from core.responses import api_error
from flask import flash, redirect, request, url_for


def _ai_page_capability_denied_response(label):
    msg = f'当前账号没有访问{label}的权限。'
    if (
        request.is_json
        or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        or (
            request.accept_mimetypes.best_match(['application/json', 'text/html']) == 'application/json'
            and request.accept_mimetypes['application/json'] >= request.accept_mimetypes['text/html']
        )
    ):
        return api_error(msg, 403)
    flash(msg, 'danger')
    return redirect(url_for('index'))


def _bind_rollout_snapshot(take_snapshot, *, mode, allowed_users, enabled, fallback):
    """沿用路由层的快照实现，运行时读取各开关。"""
    def _ai_r17f01_take_snapshot():
        return take_snapshot(
            get_rollout_mode=mode,
            get_allowed_user_ids=allowed_users,
            get_global_enabled=enabled,
            get_force_fallback=fallback,
        )

    return _ai_r17f01_take_snapshot
