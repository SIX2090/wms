"""识别字段级反馈和质量统计。主程序仅注入尚未下沉到服务层的依赖。"""

from flask import jsonify, request
from flask_login import current_user, login_required

from db import db
from models.ai import AIDocumentFieldConfirmation, AIDocumentJob


def register_ai_field_feedback_routes(app, *,
        _ai_ff_query_feedback_records, _ai_ff_save_feedback_record, _ai_llm_configured,
        _ai_llm_model, _clean_int,
):
    @app.route('/api/ai/document_feedback', methods=['POST'])
    @login_required
    def api_ai_document_feedback():
        """AI-R09 字段级反馈记录端点 + AI-R08-F01 字段确认记录。

    前端在文档确认台用户修正字段后调用，传入 evidence_fields + corrections +
    model/prompt_hash/schema_version/source + document_job_id，后端：
    1. 调用 build_field_correction_records 持久化到 AIFieldFeedback 表（AI-R09）
    2. 同时写入 AIDocumentFieldConfirmation 表（AI-R08-F01），供门禁校验使用

    验收：记录字段名/原值/新值/修正原因/是否采纳/模型/提示词/Schema 版本；
    不保存不必要的敏感原文（脱敏后存储）。
    """
        if current_user.role not in ('admin', 'warehouse', 'purchase'):
            return jsonify({'status': 'error', 'msg': '无权限'}), 403
        from pydantic import ValidationError
        from request_input import json_object_body
        from services.route_inputs import FieldFeedbackInput
        try:
            payload = FieldFeedbackInput.model_validate(json_object_body()).model_dump(exclude_unset=True)
        except ValidationError as exc:
            field = exc.errors(include_input=False)[0]['loc'][0]
            message = {'evidence_fields': 'evidence_fields 不能为空', 'corrections': 'corrections 必须是字典',
                       'document_job_id': 'document_job_id 无效'}.get(field, '反馈参数无效')
            return jsonify({'status': 'error', 'msg': message}), 400
        except ValueError:
            return jsonify({'status': 'error', 'msg': '反馈参数无效'}), 400
        try:
            evidence_fields = payload.get('evidence_fields') or []
            corrections = payload.get('corrections') or {}
            document_job_id = payload.get('document_job_id')
            model = str(payload.get('model') or (_ai_llm_model() if _ai_llm_configured() else 'local-rules'))[:100]
            prompt_hash = str(payload.get('prompt_hash') or '')[:20]
            schema_version = str(payload.get('schema_version') or 'document-extraction-v1')[:40]
            source = str(payload.get('source') or 'ocr_upload')[:30]

            if not isinstance(evidence_fields, list) or not evidence_fields:
                return jsonify({'status': 'error', 'msg': 'evidence_fields 不能为空'}), 400
            if not isinstance(corrections, dict):
                return jsonify({'status': 'error', 'msg': 'corrections 必须是字典'}), 400

            parsed_job_id = None
            if document_job_id not in (None, ''):
                parsed_job_id = _clean_int(document_job_id)
                if not parsed_job_id or parsed_job_id <= 0:
                    return jsonify({'status': 'error', 'msg': 'document_job_id 无效'}), 400
                job = db.session.get(AIDocumentJob, parsed_job_id)
                if job is None:
                    return jsonify({'status': 'error', 'msg': '文档任务不存在'}), 404
                if current_user.role != 'admin' and job.user_id != current_user.id:
                    return jsonify({'status': 'error', 'msg': '无权操作他人的文档任务'}), 403

            # AI-R09: 保存到 AIFieldFeedback 表
            from ai.documents.field_feedback import (
                build_field_correction_records as _ff_build,
            )
            records = _ff_build(
                evidence_fields=evidence_fields,
                corrections=corrections,
                model=model,
                prompt_hash=prompt_hash,
                schema_version=schema_version,
                source=source,
                save_feedback_record=_ai_ff_save_feedback_record,
            )

            # AI-R08-F01: 同时写入 AIDocumentFieldConfirmation 表（供门禁校验）
            confirmation_records_saved = 0
            if parsed_job_id:
                from datetime import datetime
                from ai.documents.document_confirmation_status import (
                    STATUS_CORRECTED,
                    STATUS_CONFIRMED_ORIGINAL,
                )

                user_id = current_user.id if current_user.is_authenticated else None
                now = datetime.now()

                # 遍历 corrections，为每个修正字段创建确认记录
                for field_key, correction_data in corrections.items():
                    if not isinstance(correction_data, dict):
                        continue

                    original_value = correction_data.get('original_value', '')
                    confirmed_value = correction_data.get('confirmed_value', '')
                    correction_reason = correction_data.get('reason', '')
                    line_id = correction_data.get('line_id')  # 表头字段为 None

                    # 判断确认状态
                    if confirmed_value and confirmed_value != original_value:
                        confirmation_status = STATUS_CORRECTED
                    else:
                        confirmation_status = STATUS_CONFIRMED_ORIGINAL

                    # 创建确认记录
                    confirmation_record = AIDocumentFieldConfirmation(
                        job_id=parsed_job_id,
                        item_id=None,  # 行级字段用 field_name 区分
                        field_name=field_key,
                        confirmation_status=confirmation_status,
                        original_value=str(original_value)[:500],
                        confirmed_value=str(confirmed_value)[:500],
                        correction_reason=(correction_reason or '')[:500],
                        evidence_source=source,
                        model=model,
                        prompt_version=prompt_hash,
                        schema_version=schema_version,
                        confirmed_by=user_id,
                        confirmed_at=now,
                    )
                    db.session.add(confirmation_record)
                    confirmation_records_saved += 1

                if confirmation_records_saved > 0:
                    db.session.commit()
                    app.logger.info(f'文档任务 {parsed_job_id} 保存了 {confirmation_records_saved} 条字段确认记录')

            return jsonify({
                'status': 'success',
                'recorded_count': len(records),
                'confirmation_records_saved': confirmation_records_saved,
                'records': [r.to_dict() for r in records],
            })
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'字段反馈记录失败: {e}')
            return jsonify({'status': 'error', 'msg': f'记录失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/document_quality')
    @login_required
    def api_ai_document_quality():
        """AI-R09 文档质量指标聚合端点。

    查询 AIFieldFeedback 表，按来源/模型/Schema版本/字段名聚合准确率和修正率，
    检测质量下降。验收：可定位质量下降的字段和版本。
    支持查询参数：source/model/schema_version/field_name/baseline_schema_version。
    """
        if current_user.role not in ('admin', 'warehouse', 'purchase'):
            return jsonify({'status': 'error', 'msg': '无权限'}), 403
        try:
            source = str(request.args.get('source') or '')
            model = str(request.args.get('model') or '')
            schema_version = str(request.args.get('schema_version') or '')
            field_name = str(request.args.get('field_name') or '')
            baseline_schema_version = str(request.args.get('baseline_schema_version') or '')

            # 查当前版本记录
            current_dicts = _ai_ff_query_feedback_records(
                source=source, model=model, schema_version=schema_version,
                field_name=field_name, limit=2000,
            )
            baseline_dicts: list[dict] = []
            if baseline_schema_version:
                baseline_dicts = _ai_ff_query_feedback_records(
                    source=source, model=model, schema_version=baseline_schema_version,
                    field_name=field_name, limit=2000,
                )

            from ai.documents.field_feedback import (
                FieldCorrectionRecord,
                aggregate_quality_metrics as _ff_aggregate,
            )
            current_records = [
                FieldCorrectionRecord(
                    field_name=d.get('field_name', ''),
                    line_index=int(d.get('line_index') or -1),
                    original_value=d.get('original_value', ''),
                    corrected_value=d.get('corrected_value', ''),
                    correction_reason=d.get('correction_reason', ''),
                    adopted=bool(d.get('adopted')),
                    model=d.get('model', ''),
                    prompt_hash=d.get('prompt_hash', ''),
                    schema_version=d.get('schema_version', ''),
                    source=d.get('source', ''),
                    created_at=d.get('created_at', ''),
                )
                for d in current_dicts
            ]
            baseline_records = [
                FieldCorrectionRecord(
                    field_name=d.get('field_name', ''),
                    line_index=int(d.get('line_index') or -1),
                    original_value=d.get('original_value', ''),
                    corrected_value=d.get('corrected_value', ''),
                    correction_reason=d.get('correction_reason', ''),
                    adopted=bool(d.get('adopted')),
                    model=d.get('model', ''),
                    prompt_hash=d.get('prompt_hash', ''),
                    schema_version=d.get('schema_version', ''),
                    source=d.get('source', ''),
                    created_at=d.get('created_at', ''),
                )
                for d in baseline_dicts
            ] if baseline_dicts else None

            snapshot = _ff_aggregate(
                current_records,
                baseline_records=baseline_records,
            )
            return jsonify({
                'status': 'success',
                'snapshot': snapshot.to_dict(),
                'filters': {
                    'source': source, 'model': model,
                    'schema_version': schema_version,
                    'field_name': field_name,
                    'baseline_schema_version': baseline_schema_version,
                },
            })
        except Exception as e:
            app.logger.error(f'文档质量指标聚合失败: {e}')
            return jsonify({'status': 'error', 'msg': f'聚合失败，请稍后重试或联系管理员'}), 500
