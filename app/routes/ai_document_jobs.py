"""AI 文档任务和反馈。主程序仅注入尚未下沉到服务层的依赖。"""
# AI_FIX_TASK: AI-R08-F02-FIX-ABILITY-20270101

import secrets

from flask import flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required
from sqlalchemy.orm import joinedload, selectinload

from ai.documents.draft_references import _AI_REVIEW_DRAFT, _ai_job_draft
from db import db
from models import Material
from models.ai import AIDocumentFeedback, AIDocumentItem, AIDocumentJob


def _has_truncated_summary(job):
    return any(f.field_name == 'source_text_sha256' for f in job.field_confirmations)


def register_ai_document_jobs_routes(app, *,
        _ai_call_llm_document_extract, _ai_create_draft_from_extracted,
        _ai_document_confirm_allowed, _ai_document_job_confirmation_payload, _ai_document_job_url,
        _ai_extract_document_from_text, _ai_llm_configured, _ai_match_extracted_items,
        _ai_record_document_attempt, _ai_update_document_job,
):
    def _open_earlier_job_result(job, url):
        if url:
            flash('已生成草稿，已为您打开原单。', 'info')
            return redirect(url)
        flash(_AI_REVIEW_DRAFT, 'warning')
        return redirect(url_for('ai_document_job_detail', id=job.id))

    @app.route('/ai/document_jobs')
    @login_required
    def ai_document_job_list():
        status = (request.args.get('status') or '').strip()
        base_query = AIDocumentJob.query
        if current_user.role != 'admin':
            base_query = base_query.filter_by(user_id=current_user.id)
        stats = {
            key: base_query.filter_by(status=key).count()
            for key in ('recognized', 'pending_confirmation', 'draft_created', 'failed')
        }
        stats['total'] = base_query.count()

        query = base_query.options(
            joinedload(AIDocumentJob.user),
            joinedload(AIDocumentJob.source_purchase_order),
        )
        if status:
            query = query.filter_by(status=status)
        jobs = query.order_by(AIDocumentJob.created_at.desc(), AIDocumentJob.id.desc()).limit(200).all()
        return render_template(
            'ai_document_jobs.html',
            jobs=jobs,
            status=status,
            job_url=_ai_document_job_url,
            stats=stats,
        )

    @app.route('/ai/document_jobs/<int:id>')
    @login_required
    def ai_document_job_detail(id):
        query = AIDocumentJob.query.options(
            joinedload(AIDocumentJob.user),
            joinedload(AIDocumentJob.source_purchase_order),
            selectinload(AIDocumentJob.items).joinedload(AIDocumentItem.material).joinedload(Material.unit),
        )
        if current_user.role != 'admin':
            query = query.filter_by(user_id=current_user.id)
        job = query.filter(AIDocumentJob.id == id).first_or_404()
        items = sorted(job.items or [], key=lambda item: (item.line_no or 0, item.id or 0))
        return render_template(
            'ai_document_job_detail.html',
            job=job,
            items=items,
            result_url=_ai_document_job_url(job),
            summary_truncated=_has_truncated_summary(job),
        )

    @app.route('/ai/document_jobs/<int:id>/confirm', methods=['POST'])
    @login_required
    def ai_document_job_reopen_confirmation(id):
        from pydantic import ValidationError
        from services.route_inputs import validate_command_body
        try:
            validate_command_body()
        except (ValidationError, ValueError):
            flash('此操作不接受额外参数。', 'danger')
            return redirect(url_for('ai_document_job_list'))
        query = AIDocumentJob.query.options(
            joinedload(AIDocumentJob.source_purchase_order),
            selectinload(AIDocumentJob.items).joinedload(AIDocumentItem.material).joinedload(Material.unit),
        )
        if current_user.role != 'admin':
            query = query.filter_by(user_id=current_user.id)
        job = query.filter(AIDocumentJob.id == id).first_or_404()
        if not _ai_document_confirm_allowed(job.document_type):
            flash('当前账号没有权限生成该类型单据草稿。', 'danger')
            return redirect(url_for('ai_document_job_detail', id=job.id))
        earlier = _ai_job_draft(job)
        if earlier is not None:
            return _open_earlier_job_result(job, earlier[1])
        if not job.items:
            flash('该任务没有可确认的识别明细，无法重新打开确认页。', 'warning')
            return redirect(url_for('ai_document_job_detail', id=job.id))
        token = secrets.token_urlsafe(12)
        payload = _ai_document_job_confirmation_payload(job)
        pending = session.get('_ai_document_confirmations') or {}
        pending[token] = payload
        for key in list(pending.keys())[:-8]:
            pending.pop(key, None)
        session['_ai_document_confirmations'] = pending
        session.modified = True
        _ai_update_document_job(job.id, 'pending_confirmation', confirmation_token=token, error_message='')
        return redirect(url_for('ai_document_confirm', token=token))

    @app.route('/ai/document_jobs/<int:id>/retry', methods=['POST'])
    @login_required
    def ai_document_job_retry(id):
        from pydantic import ValidationError
        from services.route_inputs import validate_command_body
        try:
            validate_command_body()
        except (ValidationError, ValueError):
            flash('此操作不接受额外参数。', 'danger')
            return redirect(url_for('ai_document_job_list'))
        from services.mobile_ai_access import _media_access_error
        denied = _media_access_error('document_retry')
        if denied is not None:
            return denied
        query = AIDocumentJob.query.options(
            selectinload(AIDocumentJob.attempts),
        )
        if current_user.role != 'admin':
            query = query.filter_by(user_id=current_user.id)
        job = query.filter(AIDocumentJob.id == id).first_or_404()
        earlier = _ai_job_draft(job)
        if earlier is not None:
            return _open_earlier_job_result(job, earlier[1])
        text = (job.source_text_summary or '').strip()
        if _has_truncated_summary(job):
            return redirect(url_for('ai_document_job_detail', id=job.id))
        if not text:
            _ai_record_document_attempt(job, 'retry', 'failed', error_message='no retryable text')
            _ai_update_document_job(job.id, 'failed', error_message='该任务没有保存可重试的OCR/文本摘要，请重新上传图片识别。')
            flash('该任务没有保存可重试的OCR/文本摘要，请重新上传图片识别。', 'warning')
            return redirect(url_for('ai_document_job_detail', id=job.id))

        if _ai_llm_configured():
            denied = _media_access_error('document_retry', provider=True)
            if denied is not None:
                return denied
            extracted = _ai_call_llm_document_extract(text)
        else:
            extracted = _ai_extract_document_from_text(text)
        if not extracted:
            _ai_record_document_attempt(job, 'retry', 'failed', error_message='document extraction returned no usable result')
            _ai_update_document_job(job.id, 'failed', error_message='重试识别未得到可用单据结果。')
            flash('重试识别未得到可用单据结果。', 'danger')
            return redirect(url_for('ai_document_job_detail', id=job.id))

        matched, unmatched = _ai_match_extracted_items(extracted.get('items') or [], purchase_order_id=job.source_purchase_order_id)
        status = 'pending_confirmation' if unmatched or not matched else 'recognized'
        _ai_record_document_attempt(job, 'retry', status, matched=matched, unmatched=unmatched)
        response = _ai_create_draft_from_extracted(extracted, source='retry', context={'page_url': f'/purchase_order/{job.source_purchase_order_id}' if job.source_purchase_order_id else ''})
        flash('已发起重试识别；新的识别结果已按当前规则处理。', 'success')
        if response is not None:
            return response
        _ai_update_document_job(job.id, 'failed', error_message='重试识别结果无法生成草稿或确认页。')
        return redirect(url_for('ai_document_job_detail', id=job.id))

    @app.route('/ai/document_jobs/<int:id>/feedback', methods=['POST'])
    @login_required
    def ai_document_job_feedback(id):
        query = AIDocumentJob.query
        if current_user.role != 'admin':
            query = query.filter_by(user_id=current_user.id)
        job = query.filter(AIDocumentJob.id == id).first_or_404()
        from pydantic import ValidationError
        from services.route_inputs import DocumentJobFeedbackInput
        try:
            form = DocumentJobFeedbackInput.model_validate(request.form.to_dict())
        except ValidationError:
            flash('反馈选项无效。', 'danger')
            return redirect(url_for('ai_document_job_detail', id=job.id))
        rating, error_type, note = form.rating.strip(), form.error_type.strip(), form.note.strip()
        allowed_ratings = {'helpful', 'not_helpful'}
        allowed_errors = {'', 'ocr_error', 'material_match_error', 'quantity_error', 'purchase_order_error', 'draft_error', 'other'}
        if rating not in allowed_ratings or error_type not in allowed_errors:
            flash('反馈选项无效。', 'danger')
            return redirect(url_for('ai_document_job_detail', id=job.id))
        db.session.add(AIDocumentFeedback(
            job_id=job.id,
            user_id=current_user.id,
            rating=rating,
            error_type=error_type or None,
            note=note[:500],
        ))
        db.session.commit()
        flash('AI文档反馈已记录。', 'success')
        return redirect(url_for('ai_document_job_detail', id=job.id))
