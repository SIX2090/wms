"""识别单据的人工确认与草稿创建。主程序仅注入尚未下沉到服务层的依赖。"""
# AI_FIX_TASK: AI-R08-F02-FIX-ABILITY-20270101

import re

from flask import flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required

from ai.documents.confirmed_draft import _inbound_draft_allowed
from ai.documents.draft_references import _AI_REVIEW_DRAFT, _ai_job_draft
from ai.documents.matching import _ai_unit_review
from db import db
from models import Material, MaterialCategory, Unit
from models.ai import AIDocumentJob
from services.material_lookup import find_material_by_name_spec_brand
from utils import parse_float_value, require_role, round_to_2_decimals


def register_ai_document_confirmation_routes(app, *,
        _ai_confirmation_material_candidates, _ai_create_confirmed_document_draft,
        _ai_document_confirm_allowed, _ai_draft_idempotency, _ai_receipt_result,
        _ai_find_same_content_draft, _ai_mark_document_job_draft_created,
        _ai_prepare_new_material_suggestions, _ai_save_field_confirmations_from_form,
        _ai_update_document_job, _clean_int,
):
    @app.route('/ai/document_confirm/<token>', methods=['GET', 'POST'])
    @require_role('warehouse', 'purchase', 'production')
    @login_required
    def ai_document_confirm(token):
        from pydantic import ValidationError
        from services.route_inputs import DocumentConfirmationInput

        pending = session.get('_ai_document_confirmations') or {}
        payload = pending.get(token)
        if not payload:
            existing_rec = _ai_draft_idempotency().find_by_confirmation(token)
            if existing_rec and existing_rec.user_id == current_user.id and existing_rec.status == 'completed':
                result = _ai_receipt_result(existing_rec)
                if result:
                    flash(f'该确认已生成草稿 {result["order_no"]}，已为您打开原草稿。', 'info')
                    return redirect(result['url'])
                flash(_AI_REVIEW_DRAFT, 'warning')
                return redirect(url_for('index'))
            flash('AI识别结果已过期，请重新识别。', 'warning')
            return redirect(url_for('index'))

        units = _ai_prepare_new_material_suggestions(payload)
        materials = _ai_confirmation_material_candidates(payload)
        material_count = Material.query.count()
        categories = MaterialCategory.query.order_by(MaterialCategory.code.asc(), MaterialCategory.id.asc()).all()
        document_job_id = payload.get('document_job_id')
        external_message_id = (payload.get('external_message_id') or '').strip() or None
        same_content_draft = None
        if not external_message_id:
            same_content_draft = _ai_find_same_content_draft(
                current_user.id,
                payload.get('document_type'),
                payload.get('source_text') or '',
                exclude_document_job_id=document_job_id,
            )

        def _render_confirm():
            by_id = {m.id: m.unit for m in materials}
            reviews = [_ai_unit_review(row, by_id.get(_clean_int(row.get('material_id'))))
                       for row in payload.get('rows') or []]
            return render_template(
                'ai_document_confirm.html',
                token=token,
                payload=payload,
                materials=materials,
                material_count=material_count,
                unit_reviews=reviews,
                unit_codes={u.id: u.code.strip() for u in units if u.code and u.name and u.name.strip()},
                units=units,
                categories=categories,
                same_content_draft=same_content_draft,
                can_other_in=payload.get('document_type') == 'in_order' and _inbound_draft_allowed('other_in'),
            )

        if request.method == 'POST':
            if not _ai_document_confirm_allowed(payload.get('document_type')):
                flash('当前账号没有权限生成该类型单据草稿。', 'danger')
                return redirect(url_for('index'))

            # 同一个 document_job_id 重试或隔天重开提交：若已生成草稿直接复用原草稿，绝不新建第二张
            if document_job_id:
                job = db.session.get(AIDocumentJob, int(document_job_id))
                if not job or (job.user_id != current_user.id and current_user.role != 'admin'):
                    flash(_AI_REVIEW_DRAFT, 'warning')
                    return redirect(url_for('index'))
                earlier = _ai_job_draft(job)
                if earlier is not None:
                    pending.pop(token, None)
                    session['_ai_document_confirmations'] = pending
                    session.modified = True
                    number, url = earlier
                    if url:
                        flash(f'该任务此前已生成草稿 {number}，已为您打开原草稿。', 'info')
                        return redirect(url)
                    flash(_AI_REVIEW_DRAFT, 'warning')
                    return redirect(url_for('ai_document_job_detail', id=document_job_id))

            try:
                form = DocumentConfirmationInput.model_validate(request.form.to_dict())
            except ValidationError:
                flash('单据确认参数无效，请核对明细。', 'danger')
                return _render_confirm(), 400
            if form.row_count != len(payload.get('rows') or []):
                flash('确认行数与识别明细不一致，请刷新后重试。', 'danger')
                return _render_confirm(), 400
            inbound_kind = (form.inbound_business_type or 'other_in').strip()
            if payload.get('document_type') == 'in_order' and not _inbound_draft_allowed(inbound_kind):
                flash('当前账号没有权限生成该入库类型的草稿。', 'danger')
                return _render_confirm(), 403
            direction = request.form.get('adjustment_type', payload.get('adjustment_type'))
            if payload.get('document_type') == 'adjustment' and direction not in ('surplus', 'loss'):
                flash('请明确调整方向为盘盈或盘亏。', 'danger')
                return _render_confirm(), 400

            # 纯粘贴文字（无可靠来源消息 ID）命中历史相同内容草稿时，要求经办人明确选择查看原草稿或作为新到货建稿
            if same_content_draft and request.form.get('confirm_new_arrival') != '1':
                flash(
                    f'检测到已有相同内容草稿 {same_content_draft["order_no"]}。'
                    '如属同一条通知补传请点击“查看原草稿”；如确为新的独立到货请勾选“确认本次为新的独立到货”后再提交。',
                    'warning',
                )
                return _render_confirm()

            # 以单据原文和当前档案为准，在保存字段确认及创建物料之前拦下错误换算。
            selected = {idx: _clean_int(request.form.get(f'material_id_{idx}'))
                        for idx in range(form.row_count) if request.form.get(f'use_row_{idx}') == '1'}
            if not selected:
                flash('请至少勾选一行明细。', 'danger')
                return _render_confirm(), 400
            ids = {mid for mid in selected.values() if mid}
            unit_map = dict(db.session.query(Material.id, Unit).join(Unit, Material.unit_id == Unit.id)
                            .filter(Material.id.in_(ids)).all()) if ids else {}
            for idx, mid in selected.items():
                if mid:
                    unit = unit_map.get(mid)
                elif request.form.get(f'create_material_{idx}') == '1':
                    uid = _clean_int(request.form.get(f'new_material_unit_id_{idx}'))
                    unit = db.session.get(Unit, uid) if uid else None
                else:
                    flash(f'第 {idx + 1} 行请选择物料或取消勾选。', 'danger')
                    return _render_confirm(), 400
                review = _ai_unit_review(payload['rows'][idx], unit)
                qty = round_to_2_decimals(parse_float_value(request.form.get(f'quantity_{idx}'), 0))
                if review['different'] and (not unit or qty <= 0 or
                                            request.form.get(f'unit_review_{idx}') != f'{mid or 0}:{unit.id}'):
                    flash(f'第 {idx + 1} 行单位不同，请核对包装换算，按库存单位填写数量并确认。', 'danger')
                    return _render_confirm(), 400
                if qty <= 0:
                    flash(f'第 {idx + 1} 行数量必须大于零，请核对或取消勾选。', 'danger')
                    return _render_confirm(), 400

            # AI_TASK: AI-R08-F01 保存字段确认状态并执行门禁校验
            if document_job_id:
                field_confirmation_saved = _ai_save_field_confirmations_from_form(
                    document_job_id=document_job_id,
                    payload=payload,
                    form=request.form,
                )
                if not field_confirmation_saved:
                    app.logger.warning(f'文档任务 {document_job_id} 字段确认状态保存失败')
                    flash('未能保存核对结果，请刷新后重试。', 'danger')
                    return _render_confirm(), 400

            row_count = form.row_count
            rows = []
            for idx in range(row_count):
                if request.form.get(f'use_row_{idx}') != '1':
                    continue
                original_row = (payload.get('rows') or [{}])[idx] if idx < len(payload.get('rows') or []) else {}
                material_id = _clean_int(request.form.get(f'material_id_{idx}'))
                # AI_TASK: AI-R08-F02 未匹配物料人工确认建档（含可编辑编号、查重守卫）
                if not material_id and request.form.get(f'create_material_{idx}') == '1':
                    code = (request.form.get(f'new_material_code_{idx}') or '').strip().upper()
                    name = (request.form.get(f'new_material_name_{idx}') or '').strip()
                    spec = (request.form.get(f'new_material_spec_{idx}') or '').strip()
                    unit_id = _clean_int(request.form.get(f'new_material_unit_id_{idx}'))
                    if not code or not re.fullmatch(r'[A-Z0-9._-]{2,50}', code):
                        flash(f'第 {idx + 1} 行新物料编号只能使用字母、数字、点、横线或下划线。', 'danger')
                        return _render_confirm()
                    if not name:
                        flash(f'第 {idx + 1} 行新物料名称不能为空。', 'danger')
                        return _render_confirm()
                    if not unit_id or not db.session.get(Unit, unit_id):
                        flash(f'第 {idx + 1} 行请选择新物料单位。', 'danger')
                        return _render_confirm()
                    if Material.query.filter_by(code=code).first():
                        flash(f'第 {idx + 1} 行物料编号 {code} 已存在，请直接选择已有物料。', 'danger')
                        return _render_confirm()
                    # 2026-09-25：改用唯一判重实现（去空格 + 不分大小写 + 带品牌）。
                    # 原判据区分大小写且不带品牌，'25KA' / '25kA' 这类变体挡不住。
                    same_material = find_material_by_name_spec_brand(name, spec)
                    if same_material:
                        flash(f'第 {idx + 1} 行已有同名同规格物料 {same_material.code}，请直接选择，避免重复建档。', 'danger')
                        return _render_confirm()
                    category_id = _clean_int(request.form.get(f'new_material_category_id_{idx}'))
                    if category_id and not db.session.get(MaterialCategory, category_id):
                        flash(f'第 {idx + 1} 行所选物料分类不存在。', 'danger')
                        return _render_confirm()
                    material = Material(
                        code=code, name=name[:100], spec=spec[:100] or None,
                        category_id=category_id or None,
                        unit_id=unit_id, stock=0, price=0,
                        remark=f'AI单据识别后由 {current_user.username} 人工确认创建',
                    )
                    db.session.add(material)
                    db.session.flush()
                    material_id = material.id
                rows.append({
                    'material_id': material_id,
                    'quantity': request.form.get(f'quantity_{idx}'),
                    'raw': original_row.get('raw') or original_row.get('code') or '',
                })
            draft, error = _ai_create_confirmed_document_draft(
                payload.get('document_type'),
                rows,
                source_text=payload.get('source_text') or '',
                adjustment_type=direction or '',
                customer=(request.form.get('customer') or payload.get('customer') or '').strip(),
                source_purchase_order_id=payload.get('source_purchase_order_id'),
                header={key: (request.form.get('header_' + key, payload.get(key)) or '').strip()
                        for key in ('supplier', 'date', 'order_no')},
                confirmation_token=token,
                document_job_id=document_job_id,
                inbound_business_type=inbound_kind,
                external_message_id=external_message_id,
            )
            if error:
                db.session.rollback()
                _ai_update_document_job(document_job_id, 'failed', error_message=error)
                flash(error, 'danger')
                return _render_confirm()
            pending.pop(token, None)
            session['_ai_document_confirmations'] = pending
            session.modified = True
            _ai_mark_document_job_draft_created(
                document_job_id,
                payload.get('document_type'),
                draft,
            )
            flash(f'已生成草稿 {draft["order_no"]}，请核对后再提交。', 'success')
            return redirect(draft['url'])

        return _render_confirm()
