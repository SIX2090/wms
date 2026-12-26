"""只清理本次请求用户的会话。"""
# AI_TASK: AI-C01
from ai.history import clear_history
from flask import jsonify
from flask_login import current_user


def _ai_handle_chat_clear_request():
    """清空当前用户的对话历史"""
    user_id = current_user.id if current_user.is_authenticated else 0
    clear_history(user_id)
    return jsonify({'status': 'success', 'msg': '已清空对话历史'})
