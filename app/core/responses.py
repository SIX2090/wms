"""网页与移动端沿用各自的错误响应格式。"""
from flask import jsonify


def api_error(msg, code=400):
    return jsonify({'status': 'error', 'msg': msg}), code


def api_json_error(message, status_code=400):
    return jsonify({'status': 'error', 'success': False, 'msg': message, 'message': message}), status_code


def _db_safe_rollback():
    """错误处理器专用的安全回滚：连接已损坏时 rollback 可能再次抛错，
    绝不能让异常逃出错误处理器（waitress 会兜底返回英文纯文本 500）。"""
    from db import db
    try:
        db.session.rollback()
    except Exception:
        pass
