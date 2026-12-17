"""操作审计和关联单据历史。"""

import json

from flask import current_app, request
from flask_login import current_user
from sqlalchemy.orm import joinedload

from core.audit import get_request_ip
from db import db
from models import OperationAudit, OperationLog


def log_audit(operation, target_type, target_id, target_name=None, old_data=None, new_data=None, status='success', reason=None, *, commit=True):
    """Write an operation audit record."""
    try:
        audit = OperationAudit(
            user_id=current_user.id if current_user.is_authenticated else None,
            username=current_user.username if current_user.is_authenticated else 'anonymous',
            operation=operation,
            target_type=target_type,
            target_id=target_id,
            target_name=target_name,
            old_data=json.dumps(old_data, ensure_ascii=False) if old_data else None,
            new_data=json.dumps(new_data, ensure_ascii=False) if new_data else None,
            # BUG-2026-08-16-019：复用 get_request_ip 信任代理逻辑，避免 XFF 可被客户端伪造
            ip_address=get_request_ip(),
            user_agent=request.headers.get('User-Agent', '')[:500],
            status=status,
            reason=reason
        )
        db.session.add(audit)
        if not commit:
            return
        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f'数据库操作失败: {e}')
    except Exception as e:
        if not commit:
            raise
        # Best-effort logging; do not fail the main operation if audit logging fails.
        current_app.logger.error("Audit log failed")
        db.session.rollback()


def get_recent_operation_logs(target_type, target_id, limit=10, *, document_created_at=None):
    """IO-AUDIT-FIX-2026-07-27 m-07: 只读查询某单据最近 N 条操作日志.

    失败时返回空列表，确保不影响详情页主流程渲染。
    """
    try:
        if not target_type or not target_id:
            return []
        query = OperationLog.query.options(joinedload(OperationLog.user)).filter(
            OperationLog.target_type == target_type,
            OperationLog.target_id == target_id,
        )
        if document_created_at is not None:
            # SQLite can reuse the id of a physically deleted draft.
            query = query.filter(OperationLog.created_at >= document_created_at)
        return query.order_by(OperationLog.created_at.desc(), OperationLog.id.desc()).limit(limit).all()
    except Exception as e:
        current_app.logger.warning(f'get_recent_operation_logs failed: {e}')
        return []
