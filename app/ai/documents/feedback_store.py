"""AI-R09 分离脱敏字段反馈记录的读写"""
import logging
from db import db
from flask_login import current_user
from models.ai import AIFieldFeedback

_logger = logging.getLogger('app')


def _ai_ff_save_feedback_record(record):
    """AI-R09 字段反馈注入回调：持久化单条 FieldCorrectionRecord 到 AIFieldFeedback 表。

    用于按来源与版本聚合准确率和修正率，定位质量下降的字段和版本。
    敏感原文已在 build_field_correction_records 中脱敏，此处直接存储。
    """
    try:
        from flask import g as _g_ff
        _ff_user_id = current_user.id if current_user.is_authenticated else None
        _ff_run_id = getattr(_g_ff, 'ai_run_id', None)
        row = AIFieldFeedback(
            user_id=_ff_user_id,
            ai_run_id=_ff_run_id,
            field_name=(record.field_name or '')[:40],
            line_index=int(record.line_index or -1),
            original_value=(record.original_value or '')[:500],
            corrected_value=(record.corrected_value or '')[:500],
            correction_reason=(record.correction_reason or '')[:60],
            adopted=bool(record.adopted),
            model=(record.model or '')[:100],
            prompt_hash=(record.prompt_hash or '')[:20],
            schema_version=(record.schema_version or '')[:40],
            source=(record.source or 'ocr_upload')[:30],
        )
        db.session.add(row)
        db.session.commit()
    except Exception as exc:  # noqa: BLE001 - 反馈记录持久化失败不阻塞业务
        db.session.rollback()
        _logger.warning(f'字段反馈记录持久化异常: {exc}')


def _ai_ff_query_feedback_records(source='', model='', schema_version='', field_name='', limit=500):
    """AI-R09 查询字段反馈记录（供聚合质量指标用）。"""
    try:
        query = AIFieldFeedback.query
        if source:
            query = query.filter_by(source=source)
        if model:
            query = query.filter_by(model=model)
        if schema_version:
            query = query.filter_by(schema_version=schema_version)
        if field_name:
            query = query.filter_by(field_name=field_name)
        records = query.order_by(AIFieldFeedback.created_at.desc()).limit(limit).all()
        result = []
        for r in records:
            result.append({
                'field_name': r.field_name or '',
                'line_index': int(r.line_index or -1),
                'original_value': r.original_value or '',
                'corrected_value': r.corrected_value or '',
                'correction_reason': r.correction_reason or '',
                'adopted': bool(r.adopted),
                'model': r.model or '',
                'prompt_hash': r.prompt_hash or '',
                'schema_version': r.schema_version or '',
                'source': r.source or '',
                'created_at': r.created_at.isoformat() if r.created_at else '',
            })
        return result
    except Exception as exc:  # noqa: BLE001
        _logger.warning(f'查询字段反馈记录异常: {exc}')
        return []
