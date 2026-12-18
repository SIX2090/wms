"""单据图片识别与人工降级。主程序仅注入尚未下沉到服务层的依赖。"""

import json, uuid

from flask import g, jsonify, render_template, request, session
from flask_login import current_user, login_required

from db import db
from models.ai import AIManualFallbackTask
from utils import require_role


def register_ai_document_ocr_routes(app, *,
        _ai_call_llm_vision, _ai_confirmation_action, _ai_dc_query_existing_drafts,
        _ai_force_fallback, _ai_llm_configured, _ai_llm_model, _ai_llm_vision_enabled,
        _ai_match_extracted_items, _ai_material_query, _ai_mg_query_aliases,
        _ai_mg_query_materials_by_codes, _ai_mg_query_materials_by_name,
        _ai_query_open_purchase_orders_for_delivery, _ai_query_purchase_order_by_no,
        _ai_record_document_job, csrf, web_or_api_role_required,
):
    @app.route('/ai/document_ocr')
    @login_required
    @require_role('warehouse', 'purchase')
    def document_ocr_page():
        """单据OCR识别页面"""
        return render_template('document_ocr.html')

    @app.route('/api/ai/document_ocr', methods=['POST'])
    @csrf.exempt
    @web_or_api_role_required('warehouse', 'purchase')
    def api_document_ocr():
        """单据OCR识别API：上传图片，AI识别单据内容并生成入库草稿。"""
        from services.mobile_ai_access import _media_access_error, _media_vision_attempt
        denied = _media_access_error('document_recognition')
        if denied is not None:
            return denied
        if not _ai_llm_configured() or not _ai_llm_vision_enabled():
            return jsonify({'status': 'error', 'msg': '请先在系统设置中启用大模型和图片识别'}), 400

        if 'image' not in request.files:
            return jsonify({'status': 'error', 'msg': '请上传图片'}), 400

        from pydantic import ValidationError
        from services.route_inputs import OcrFormInput
        try:
            if len(request.files.getlist('image')) != 1:
                raise ValueError('expected one image')
            params = OcrFormInput.model_validate({**request.form.to_dict(), 'image': request.files['image']})
        except (ValidationError, ValueError):
            return jsonify({'status': 'error', 'msg': '请一次上传一张图片'}), 400
        file = params.image
        if not file.filename:
            return jsonify({'status': 'error', 'msg': '请选择图片文件'}), 400

        allowed_ext = {'png', 'jpg', 'jpeg', 'gif', 'bmp', 'webp'}
        ext = file.filename.rsplit('.', 1)[-1].lower() if '.' in file.filename else ''
        if ext not in allowed_ext:
            return jsonify({'status': 'error', 'msg': '不支持的图片格式'}), 400

        file.seek(0, 2)
        file_size = file.tell()
        file.seek(0)
        if file_size > 10 * 1024 * 1024:
            return jsonify({'status': 'error', 'msg': '图片大小不能超过10MB'}), 400

        # AI_TASK: AI-R17-F01 Provider 紧急回滚：降级为人工流程，保留文件证据不丢失
        if _ai_force_fallback():
            task_id = f'r17f01-fb-{uuid.uuid4().hex[:16]}'
            preserved_files = [{
                'filename': file.filename,
                'size': file_size,
                'ext': ext,
                'document_type': params.document_type,
                'remarks': (params.remarks or '')[:200],
            }]
            fallback_task = AIManualFallbackTask(
                task_id=task_id,
                original_run_id=getattr(g, 'ai_run_id', None),
                reason='provider_fault',  # 紧急回滚统一归因为 provider_fault（人工处理）
                preserved_files=json.dumps(preserved_files, ensure_ascii=False),
                preserved_drafts='[]',
                status='pending',
            )
            db.session.add(fallback_task)
            try:
                db.session.commit()
            except Exception as exc:  # noqa: BLE001
                db.session.rollback()
                app.logger.warning(f'AI-R17-F01 写人工降级任务失败: {exc}')
            return jsonify({
                'status': 'fallback',
                'msg': 'AI 视觉识别已紧急回滚，已保留上传文件证据，请转人工处理',
                'fallback_task_id': task_id,
                'preserved_files': preserved_files,
            }), 200

        try:
            import base64
            # AI_TASK: AI-R04
            # 上传后先走图片预处理与质量门禁
            # 不可用图片提前给出中文提示，不破坏原文件（处理在副本上）
            original_bytes = file.read()
            try:
                from ai.documents.image_preprocessing import preprocess_image
                preprocess_result = preprocess_image(original_bytes, filename=file.filename)
            except Exception as preprocess_exc:  # noqa: BLE001 - 预处理失败降级走原图
                app.logger.warning(f'图片预处理异常，降级使用原图: {preprocess_exc}')
                preprocess_result = None

            if preprocess_result is not None and not preprocess_result.is_usable:
                # 致命质量问题：提前返回中文提示，不调用视觉模型
                return jsonify({
                    'status': 'error',
                    'msg': preprocess_result.blocked_reason or '图片质量不满足识别要求',
                    'quality_issues': preprocess_result.errors,
                }), 400

            if preprocess_result is not None and preprocess_result.is_usable and preprocess_result.processed_bytes:
                # 使用处理后的图片（已校正方向/裁剪/压缩）
                img_data = base64.b64encode(preprocess_result.processed_bytes).decode('ascii')
                ext_normalized = preprocess_result.processed_mime.split('/')[-1]
                if ext_normalized == 'jpeg':
                    ext_normalized = 'jpg'
                data_url = f'data:{preprocess_result.processed_mime};base64,{img_data}'
                # 保存预处理证据到 g 上下文，供审计追溯（不阻塞主流程）
                try:
                    from flask import g as _g
                    _g.ai_image_preprocess_evidence = preprocess_result.to_evidence_dict()
                    if preprocess_result.warnings:
                        _g.ai_image_preprocess_warnings = list(preprocess_result.warnings)
                except Exception:  # noqa: BLE001
                    pass
            else:
                # 降级：使用原图
                img_data = base64.b64encode(original_bytes).decode('ascii')
                data_url = f'data:image/{ext};base64,{img_data}'

            # 获取用户指定的单据类型和备注
            doc_type_hint = params.document_type
            remarks = params.remarks.strip()

            # 构建识别提示
            prompt = '''请仔细识别这张单据图片的内容。这可能是一张送货单、入库单、出库单、领料单、微信聊天截图或手写单据。

请提取以下信息：
1. 单据类型（入库/出库/调拨/盘点/微信通知）
2. 供应商/客户名称（如有）
3. 单据编号（如有）
4. 物料明细：编码、名称、规格、数量、单价、金额
5. 日期（如有）
6. 备注信息

请在回答末尾追加一个JSON代码块，格式如下：
```json
{
  "document_type": "in_order",
  "supplier": "供应商名称",
  "order_no": "单据编号",
  "date": "2024-01-15",
  "items": [
    {"code": "A001", "name": "物料名称", "spec": "规格", "quantity": 100, "price": 10.5}
  ],
  "remarks": "备注"
}
```
document_type可选：in_order（入库/送货）、out_order（出库/领料）、transfer（调拨）、check（盘点）、wechat（微信通知）。
无法识别的字段留空或省略。'''

            if doc_type_hint != 'auto':
                type_labels = {
                    'in_order': '这是一张入库单/送货单',
                    'out_order': '这是一张出库单/领料单',
                    'wechat': '这是微信聊天截图，可能包含送货通知'
                }
                prompt = f'提示：{type_labels.get(doc_type_hint, "")}\n\n' + prompt

            if remarks:
                prompt += f'\n\n用户备注：{remarks}'

            # AI_TASK: AI-R09
            # 保存提取提示词到flask.g，供后续计算prompt_hash使用
            from flask import g as _g_prompt
            _g_prompt.ai_extraction_prompt = prompt

            # AI_TASK: AI-R05
            # 路由决策：可解释、可配置、可回滚
            try:
                from ai.documents.provider_router import route_document, call_with_evidence
                from flask import g as _g_router
                _blur_score = preprocess_result.metrics.blur_score if (preprocess_result and preprocess_result.metrics) else None
                _aspect = preprocess_result.metrics.aspect_ratio if (preprocess_result and preprocess_result.metrics) else None
                _routing_decision = route_document(
                    source_type='image',
                    has_image=True,
                    image_blur_score=_blur_score,
                    image_aspect_ratio=_aspect,
                    vision_available=_ai_llm_configured() and _ai_llm_vision_enabled(),
                )
                _g_router.ai_routing_decision = _routing_decision.to_dict()
            except Exception as _route_exc:  # noqa: BLE001 - 路由决策失败不阻塞主流程
                app.logger.warning(f'路由决策异常，降级走默认视觉通道: {_route_exc}')
                _routing_decision = None

            # 每次实际尝试（包括重试/证据包装回退）都复核当前权限。
            denied_responses = []
            def _call_authorized_vision():
                return _media_vision_attempt(
                    'document_recognition', denied_responses, prompt, [{'data_url': data_url}],
                    call_vision=_ai_call_llm_vision)

            # 调用视觉模型
            # AI_TASK: AI-R05
            # 重试证据保留：超时/错误JSON/不可用时可重试，即使全失败也不丢证据
            try:
                reply, extracted, error, _call_evidence = call_with_evidence(
                    _call_authorized_vision,
                    max_retries=1,
                )
                try:
                    from flask import g as _g_ev
                    _g_ev.ai_vision_call_evidence = _call_evidence.to_dict()
                except Exception:  # noqa: BLE001
                    pass
            except Exception as _ev_exc:  # noqa: BLE001 - 证据包裹异常降级直接调用
                app.logger.warning(f'证据包裹异常，降级直接调用: {_ev_exc}')
                reply, extracted, error = _call_authorized_vision()
                _call_evidence = None

            if denied_responses:
                return denied_responses[-1]
            if error:
                # 不丢证据：返回降级提示 + 路由决策 + 调用证据
                _err_resp = {
                    'status': 'error',
                    'msg': f'视觉模型调用失败：{error}',
                }
                if _routing_decision is not None:
                    _err_resp['routing_decision'] = _routing_decision.to_dict()
                if _call_evidence is not None:
                    from services.document_ocr_feedback import public_ocr_call_evidence
                    _err_resp['call_evidence'] = public_ocr_call_evidence(_call_evidence)
                return jsonify(_err_resp), 500

            # Normalize finite quantities once before matching and any review writes.
            from services.document_ocr_numbers import InvalidOCRNumber, normalize_document_quantities
            try:
                extracted = normalize_document_quantities(extracted)
            except InvalidOCRNumber:
                return jsonify({'status': 'error', 'msg': '识别数量无效或无法按两位小数安全表示，请重新识别或人工录入'}), 422

            # 尝试创建草稿
            draft_info = None
            items_info = []
            delivery_match_info = None
            material_governance_info = None
            document_confirmation_info = None
            confirmation_action = None
            _ff_prompt_hash = ''
            _ff_schema_version = 'document-extraction-v1'

            if extracted and isinstance(extracted, dict):
                items_raw = extracted.get('items', [])

                # 匹配物料并构建items_info
                for item in items_raw:
                    if not isinstance(item, dict):
                        continue
                    code = str(item.get('code') or '').strip()
                    name = str(item.get('name') or '').strip()
                    spec = str(item.get('spec') or '').strip()
                    qty = item.get('quantity')
                    try:
                        qty = float(qty) if qty is not None else None
                    except (ValueError, TypeError):
                        qty = None

                    # 尝试匹配物料
                    matched = False
                    if code or name:
                        material = _ai_material_query(code or name, limit=1)
                        if material and qty and qty > 0:
                            items_info.append({
                                'code': code,
                                'name': name,
                                'spec': spec,
                                'quantity': qty,
                                'matched': True
                            })
                            matched = True

                    if not matched:
                        items_info.append({
                            'code': code,
                            'name': name,
                            'spec': spec,
                            'quantity': qty,
                            'matched': False
                        })

                # 尝试创建入库草稿
                doc_type = str(extracted.get('document_type') or '').strip().lower()
                if doc_type in ('in_order', 'wechat') and items_info:
                    matched_items = [i for i in items_info if i['matched']]
                    unmatched_items = [i for i in items_info if not i['matched']]

                    # AI_TASK: AI-R06
                    # 送货通知与采购订单联合匹配：误建采购申请防护、低置信度不自动选单、
                    # 匹配依据和数量差异可见
                    try:
                        from ai.documents.delivery_matcher import (
                            DeliveryMatchInput,
                            DeliveryMaterialLine,
                            match_delivery,
                        )
                        from flask import g as _g_dm
                        _dm_lines = tuple(
                            DeliveryMaterialLine(
                                code=str(i.get('code') or ''),
                                name=str(i.get('name') or ''),
                                spec=str(i.get('spec') or ''),
                                quantity=float(i.get('quantity') or 0),
                            )
                            for i in items_info
                        )
                        _dm_input = DeliveryMatchInput(
                            supplier_name=str(extracted.get('supplier') or ''),
                            purchase_order_no=str(extracted.get('order_no') or extracted.get('purchase_order_no') or ''),
                            expected_date=str(extracted.get('date') or ''),
                            lines=_dm_lines,
                            source_text=reply or '',
                            is_delivery_notice=(doc_type == 'wechat' or '送货' in (reply or '') or '发货' in (reply or '')),
                        )
                        _dm_result = match_delivery(
                            _dm_input,
                            query_open_purchase_orders=_ai_query_open_purchase_orders_for_delivery,
                            query_purchase_order_by_no=_ai_query_purchase_order_by_no,
                        )
                        _g_dm.ai_delivery_match = _dm_result.to_dict()
                        delivery_match_info = _dm_result.to_dict()
                    except Exception as _dm_exc:  # noqa: BLE001 - 联合匹配失败不阻塞草稿创建
                        app.logger.warning(f'送货通知联合匹配异常，降级走原草稿流程: {_dm_exc}')
                        delivery_match_info = None

                    # AI_TASK: AI-R07
                    # 物料歧义/别名/单位换算/高风险规则旁路调用：
                    # 对每条 OCR 提取的 item 执行加权评分匹配，结果存 flask.g 供
                    # 前端展示候选清单和证据；不破坏现有 _ai_material_match_one 草稿路径。
                    # 验收：歧义行 100% 人工确认；高风险物料错误自动确认数为 0；
                    # 换算依据可追溯。
                    material_governance_info = None
                    try:
                        from ai.documents.material_governance import (
                            match_material_governance as _mg_match,
                        )
                        from flask import g as _g_mg
                        _mg_results = []
                        for _mg_item in items_info:
                            _mg_code = str(_mg_item.get('code') or '')
                            _mg_name = str(_mg_item.get('name') or '')
                            _mg_spec = str(_mg_item.get('spec') or '')
                            _mg_qty = float(_mg_item.get('quantity') or 0)
                            _mg_unit = str(_mg_item.get('unit') or '')
                            _mg_result = _mg_match(
                                _mg_code, _mg_name, _mg_spec,
                                query_materials_by_codes=_ai_mg_query_materials_by_codes,
                                query_materials_by_name=_ai_mg_query_materials_by_name,
                                query_aliases=_ai_mg_query_aliases,
                            )
                            _mg_dict = _mg_result.to_dict()
                            _mg_dict['input'] = {
                                'code': _mg_code, 'name': _mg_name,
                                'spec': _mg_spec, 'quantity': _mg_qty, 'unit': _mg_unit,
                            }
                            _mg_results.append(_mg_dict)
                        _g_mg.ai_material_governance = _mg_results
                        material_governance_info = _mg_results
                    except Exception as _mg_exc:  # noqa: BLE001 - 物料治理失败不阻塞草稿创建
                        app.logger.warning(f'物料治理匹配异常，降级走原匹配: {_mg_exc}')
                        material_governance_info = None

                    # AI_TASK: AI-R08
                    # 文档确认台字段证据与重复风险聚合：
                    # 汇总 OCR extracted/items + AI-R06 delivery_match + AI-R07
                    # material_governance + AI-R01 idempotency 三方证据，产出统一的
                    # DocumentConfirmationEvidence 结构供确认台前端渲染。
                    # 验收：低置信度字段不能静默通过；重复风险可阻止建单；
                    # 仓库人员可在浏览器完成整个流程。
                    document_confirmation_info = None
                    try:
                        from ai.documents.document_confirmation import (
                            build_confirmation_evidence as _dc_build,
                        )
                        from ai.draft_idempotency import compute_draft_idempotency_key
                        from flask import g as _g_dc

                        # 计算 source_hash 和 business_key（用于查 AIDraftIdempotency 重复草稿）
                        _dc_user_id = current_user.id if current_user.is_authenticated else 0
                        _dc_capability = 'in_order_draft'  # OCR 默认入库草稿能力
                        _dc_source = 'ocr_upload'
                        _dc_business = {
                            'supplier': str(extracted.get('supplier') or ''),
                            'order_no': str(extracted.get('order_no') or ''),
                            'items': [
                                {
                                    'code': str(i.get('code') or ''),
                                    'name': str(i.get('name') or ''),
                                    'quantity': float(i.get('quantity') or 0),
                                }
                                for i in items_info
                            ],
                        }
                        _dc_idempotency_key = compute_draft_idempotency_key(
                            _dc_user_id, _dc_capability, _dc_source, _dc_business,
                        )
                        # source_hash 用 idempotency_key 衍生（前 32 位），business_key 用完整 key
                        _dc_source_hash = _dc_idempotency_key[:32]
                        _dc_business_key = _dc_idempotency_key

                        _dc_evidence = _dc_build(
                            extracted=extracted,
                            items=items_info,
                            delivery_match=delivery_match_info,
                            material_governance=material_governance_info,
                            query_existing_drafts=_ai_dc_query_existing_drafts,
                            source_hash=_dc_source_hash,
                            business_key=_dc_business_key,
                        )
                        _g_dc.ai_document_confirmation = _dc_evidence.to_dict()
                        document_confirmation_info = _dc_evidence.to_dict()
                    except Exception as _dc_exc:  # noqa: BLE001 - 证据聚合失败不阻塞草稿创建
                        app.logger.warning(f'文档确认台证据聚合异常，降级走原草稿流程: {_dc_exc}')
                        document_confirmation_info = None

                    # AI_TASK: AI-R09
                    # 计算字段反馈元数据（模型/提示词/Schema 版本），供前端提交反馈时回传。
                    # 不在此处记录反馈（反馈在确认台用户修正后由 /api/ai/document_feedback 记录）。
                    _ff_prompt_hash = ''
                    _ff_schema_version = 'document-extraction-v1'
                    try:
                        from ai.documents.provider_evaluation import (
                            compute_prompt_hash as _ff_compute_ph,
                            compute_schema_version as _ff_compute_sv,
                            SCHEMA_VERSION as _ff_sv_const,
                        )
                        _ff_schema_version = _ff_compute_sv() or _ff_sv_const
                        # 提示词指纹：用当前文档提取提示词（若有），否则用空串占位
                        _ff_prompt_hash = _ff_compute_ph(getattr(_g_dc, 'ai_extraction_prompt', '') or '')
                    except Exception:
                        pass

                if extracted.get('document_type') == 'wechat':
                    extracted['document_type'] = 'in_order'
                matched_rows, unmatched_rows = _ai_match_extracted_items(extracted.get('items') or [])
                # AI_TASK: AI-R08-F02 拍照 OCR 统一进入确认台（pending_confirmation + 确认页跳转）
                job_status = 'pending_confirmation'
                pending_was_present = '_ai_document_confirmations' in session
                pending_before = dict(session.get('_ai_document_confirmations') or {})
                try:
                    document_job = _ai_record_document_job(
                        extracted, 'ocr_upload', job_status,
                        matched=matched_rows, unmatched=unmatched_rows, commit_now=False,
                    )
                    # The confirmation-token update commits the whole pending job.
                    confirmation_action = _ai_confirmation_action(
                        extracted, document_job_id=document_job.id if document_job else None,
                    )
                except Exception:
                    db.session.rollback()
                    if pending_was_present:
                        session['_ai_document_confirmations'] = pending_before
                    else:
                        session.pop('_ai_document_confirmations', None)
                    raise

            return jsonify({
                'status': 'success',
                'reply': reply,
                'extracted': extracted,
                'items': items_info,
                'draft': draft_info,
                'confirmation': confirmation_action,
                'image_warnings': preprocess_result.warnings if preprocess_result else [],
                'delivery_match': delivery_match_info,
                'material_governance': material_governance_info,
                'document_confirmation': document_confirmation_info,
                'field_feedback_meta': {
                    'model': _ai_llm_model(purpose='vision')[:100] if _ai_llm_configured() else 'local-rules',
                    'prompt_hash': _ff_prompt_hash,
                    'schema_version': _ff_schema_version,
                    'source': 'ocr_upload',
                    'feedback_url': '/api/ai/document_feedback',
                },
            })

        except Exception as e:
            app.logger.error(f'单据OCR识别失败: {e}')
            return jsonify({'status': 'error', 'msg': f'识别失败，请稍后重试或联系管理员'}), 500
