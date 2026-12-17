"""网页与移动端沿用各自的错误响应格式。"""
from flask import jsonify


def api_error(msg, code=400):
    return jsonify({'status': 'error', 'msg': msg}), code


def api_json_error(message, status_code=400):
    return jsonify({'status': 'error', 'success': False, 'msg': message, 'message': message}), status_code
