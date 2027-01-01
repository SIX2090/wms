"""AI-R08-F01 保存人工修订记录并在建稿前重新检查风险字段。"""
# AI_FIX_TASK: AI-R08-F02-FIX-ABILITY-20270101
import logging
from db import db
from flask_login import current_user
from models.ai import AIDocumentFieldConfirmation, AIDocumentJob
from services.document_line_values import _clean_int
from utils import parse_float_value
from datetime import datetime


def _ai_save_field_confirmations_from_form(document_job_id, payload, form):
    """AI-R08-F01 从确认台表单保存字段确认状态。

    遍历表单中的每一行，根据用户是否选择该行以及是否修改了物料/数量，
    构造 FieldConfirmationRecord 并持久化到 AIDocumentFieldConfirmation 表。
    表头字段（supplier/order_no/date）也保存确认状态。

    Args:
        document_job_id: 文档任务 ID。
        payload: 确认台 payload（含 rows 等）。
        form: Flask request.form。

    Returns:
        bool: 是否成功保存。
    """
    try:
        from ai.documents.document_confirmation_status import (
            STATUS_CONFIRMED_ORIGINAL,
            STATUS_CORRECTED,
            STATUS_PENDING,
            build_field_confirmation_record,
        )
        from datetime import datetime

        job = AIDocumentJob.query.get(document_job_id)
        if not job:
            return False

        user_id = current_user.id if current_user.is_authenticated else None
        if not user_id:
            return False

        now = datetime.now()
        records = []
        for field in job.field_confirmations:
            if field.field_name not in ('adjustment_type', 'source_text_sha256'):
                continue
            value = field.original_value
            if field.field_name == 'adjustment_type':
                value = form.get('adjustment_type', payload.get('adjustment_type'))
                if value not in ('loss', 'surplus'):
                    return False
            changed = value != field.original_value
            field.confirmed_value = value
            field.confirmation_status = STATUS_CORRECTED if changed else STATUS_CONFIRMED_ORIGINAL
            field.correction_reason = '用户确认调整方向' if changed else None
            field.confirmed_by = user_id
            field.confirmed_at = now

        # 表头字段：supplier/order_no/date 默认 confirmed_original（用户未修改则视为确认原值）
        header_fields = [
            ('supplier', job.supplier or ''),
            ('order_no', job.order_no or ''),
            ('date', ''),
        ]
        for field_name, original_value in header_fields:
            form_value = form.get(f'header_{field_name}')
            if form_value is not None and form_value != original_value:
                status = STATUS_CORRECTED
                confirmed_value = form_value
                correction_reason = f'用户修正：{original_value} -> {form_value}'
            else:
                status = STATUS_CONFIRMED_ORIGINAL
                confirmed_value = original_value
                correction_reason = None
            record = build_field_confirmation_record(
                field_id=0,  # 表头字段无 field_id，用 0 占位
                task_id=document_job_id,
                line_id=None,
                field_name=field_name,
                confirmation_status=status,
                original_value=original_value,
                confirmed_value=confirmed_value,
                correction_reason=correction_reason,
                evidence_source='ocr',
                model='local-rules',
                prompt_version='',
                schema_version='document-extraction-v1',
                confirmed_by=user_id,
                confirmed_at=now,
            )
            records.append(record)

        # 行级字段：每一行的 material_id/quantity
        payload_rows = payload.get('rows') or []
        row_count = _clean_int(form.get('row_count')) or 0
        for idx in range(row_count):
            use_row = form.get(f'use_row_{idx}') == '1'
            if not use_row:
                continue
            original_row = payload_rows[idx] if idx < len(payload_rows) else {}
            material_id = _clean_int(form.get(f'material_id_{idx}'))
            quantity = parse_float_value(form.get(f'quantity_{idx}'), 0)
            original_material_id = original_row.get('material_id')
            original_quantity = original_row.get('quantity') or 0

            # 物料字段确认
            if material_id and material_id != original_material_id:
                mat_status = STATUS_CORRECTED
                mat_confirmed = material_id
                mat_reason = f'用户修正物料：{original_material_id} -> {material_id}'
            else:
                mat_status = STATUS_CONFIRMED_ORIGINAL
                mat_confirmed = material_id or original_material_id
                mat_reason = None
            mat_record = build_field_confirmation_record(
                field_id=0,
                task_id=document_job_id,
                line_id=idx,
                field_name='material_id',
                confirmation_status=mat_status,
                original_value=original_material_id,
                confirmed_value=mat_confirmed,
                correction_reason=mat_reason,
                evidence_source='ocr',
                model='local-rules',
                prompt_version='',
                schema_version='document-extraction-v1',
                confirmed_by=user_id,
                confirmed_at=now,
            )
            records.append(mat_record)

            # 数量字段确认
            if quantity and quantity != original_quantity:
                qty_status = STATUS_CORRECTED
                qty_confirmed = quantity
                qty_reason = f'用户修正数量：{original_quantity} -> {quantity}'
            else:
                qty_status = STATUS_CONFIRMED_ORIGINAL
                qty_confirmed = quantity or original_quantity
                qty_reason = None
            qty_record = build_field_confirmation_record(
                field_id=0,
                task_id=document_job_id,
                line_id=idx,
                field_name='quantity',
                confirmation_status=qty_status,
                original_value=original_quantity,
                confirmed_value=qty_confirmed,
                correction_reason=qty_reason,
                evidence_source='ocr',
                model='local-rules',
                prompt_version='',
                schema_version='document-extraction-v1',
                confirmed_by=user_id,
                confirmed_at=now,
            )
            records.append(qty_record)

        # 持久化到 AIDocumentFieldConfirmation 表
        for record in records:
            db_row = AIDocumentFieldConfirmation(
                job_id=document_job_id,
                item_id=None,  # 行级字段用 line_id 映射，不直接关联 AIDocumentItem.id
                field_name=record.field_name,
                confirmation_status=record.confirmation_status,
                original_value=str(record.original_value or '')[:500],
                confirmed_value=str(record.confirmed_value or '')[:500],
                correction_reason=(record.correction_reason or '')[:500],
                evidence_source=record.evidence_source,
                model=record.model[:100] if record.model else '',
                prompt_version=record.prompt_version[:50] if record.prompt_version else '',
                schema_version=record.schema_version[:50] if record.schema_version else '',
                confirmed_by=record.confirmed_by,
                confirmed_at=record.confirmed_at,
            )
            db.session.add(db_row)

        # 更新 job 的确认状态
        job.confirmation_status = 'confirmed'
        job.confirmed_by = user_id
        job.confirmed_at = now

        db.session.commit()
        return True
    except Exception as e:
        db.session.rollback()
        logging.getLogger('app').error(f'保存字段确认状态失败: {e}')
        return False


def _ai_check_draft_creation_gate(document_job_id):
    """AI-R08-F01 服务端门禁校验。

    在创建草稿前调用，查询 AIDocumentFieldConfirmation 表，
    构造 FieldConfirmationRecord 列表，调用 validate_draft_creation_allowed
    校验是否允许创建草稿。

    Args:
        document_job_id: 文档任务 ID。

    Returns:
        (is_allowed, reasons): 是否允许创建草稿，以及拒绝原因列表。
    """
    try:
        from ai.documents.document_confirmation_status import (
            FieldConfirmationRecord,
            validate_draft_creation_allowed,
        )

        if not document_job_id:
            return True, []

        # BUG-2026-10-17-011-F05：先读 job 风险标记再判断"有无确认记录"。
        # 旧实现遇到没有确认记录就直接放行，导致低置信度草稿可绕过人工确认。
        job = AIDocumentJob.query.get(document_job_id)
        if not job:
            return False, ['文档任务不存在，禁止创建草稿']

        import json as _json
        duplicate_risk = bool(getattr(job, 'duplicate_risk', False))
        low_confidence_fields_raw = getattr(job, 'low_confidence_fields', None) or '[]'
        try:
            low_confidence_fields = _json.loads(low_confidence_fields_raw) if isinstance(low_confidence_fields_raw, str) else []
        except Exception:
            low_confidence_fields = []
        material_ambiguity = bool(getattr(job, 'material_ambiguity', False))
        specification_conflict = bool(getattr(job, 'specification_conflict', False))
        high_risk_material = bool(getattr(job, 'high_risk_material', False))

        # 查询该 job 的所有字段确认记录
        confirmations = AIDocumentFieldConfirmation.query.filter_by(
            job_id=document_job_id
        ).all()

        # 构造 FieldConfirmationRecord 列表
        field_records = []
        for conf in confirmations:
            record = FieldConfirmationRecord(
                field_id=conf.id,
                task_id=conf.job_id,
                line_id=None,  # 行级字段用 field_name 区分
                field_name=conf.field_name,
                confirmation_status=conf.confirmation_status,
                original_value=conf.original_value,
                confirmed_value=conf.confirmed_value,
                correction_reason=conf.correction_reason,
                evidence_source=conf.evidence_source,
                model=conf.model or '',
                prompt_version=conf.prompt_version or '',
                schema_version=conf.schema_version or '',
                confirmed_by=conf.confirmed_by or 0,
                confirmed_at=conf.confirmed_at,
                created_at=conf.created_at,
            )
            field_records.append(record)

        # 调用纯逻辑校验
        is_allowed, reasons = validate_draft_creation_allowed(
            field_records=field_records,
            duplicate_risk=duplicate_risk,
            low_confidence_fields=low_confidence_fields,
            material_ambiguity=material_ambiguity,
            specification_conflict=specification_conflict,
            high_risk_material=high_risk_material,
        )
        return is_allowed, reasons
    except Exception as e:
        # BUG-2026-10-17-011-F05：门禁必须 fail-closed——校验自身异常时拒绝建单，
        # 而不是把"无法判定"当成"允许"。
        logging.getLogger('app').error(f'门禁校验失败（已拒绝建单）: {e}')
        return False, ['门禁校验异常，请重试或联系管理员']


def _ai_update_document_job(job_id, status, **values):
    if not job_id:
        return
    job = db.session.get(AIDocumentJob, job_id)
    if not job:
        return
    job.status = (status or job.status)[:30]
    job.updated_at = datetime.now()
    if status in ('draft_created', 'failed', 'cancelled'):
        job.completed_at = datetime.now()
    for field in (
        'confirmation_token',
        'generated_document_type',
        'generated_document_id',
        'generated_document_no',
        'error_message',
    ):
        if field in values:
            value = values.get(field)
            if isinstance(value, str):
                value = value[:500] if field == 'error_message' else value[:100]
            setattr(job, field, value)
    db.session.commit()
