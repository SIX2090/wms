"""确认台逐单种派发，外部依赖仅限已绑定的草稿写入器。"""
# AI_TASK: AI-R08-F02
# AI_FIX_TASK: AI-C10-FIX-TRANSFER-20261230-001
# AI_FIX_TASK: AI-R08-F02-FIX-ABILITY-20270101
from ai.documents.constants import AI_DOC_TYPE_LABELS
from ai.documents.draft_commit import _ai_commit_draft_with_idempotency, _ai_replay_draft
from ai.documents.draft_keys import _ai_draft_identity_extra
from ai.documents.field_confirmations import _ai_check_draft_creation_gate
from ai.documents.matching import (
    _ai_confirmation_key_items,
    _ai_draft_message_from_matches,
    _confirmed_material_rows,
)
from ai.documents.purchase_match_drafts import (
    _ai_try_create_in_order_from_context_purchase_order,
    _ai_try_create_in_order_from_purchase_order_matches,
)
from ai.documents.warehouse_match import _ai_resolve_draft_warehouse, _ai_warehouse_error
from ai.draft_idempotency import get_ai_draft_idempotency_service as _ai_draft_idempotency
from ai.read_answers import can_query
from core.audit import log_operation
from core.settings import location_management_enabled, purchase_in_order_requires_order
from datetime import date, timedelta
from db import db
from flask import current_app as app, url_for
from flask_login import current_user
from models import InOrder, InOrderItem, PurchaseRequest, PurchaseRequestItem, Supplier
from services.order_numbering import generate_order_no
from utils import round_money_product, round_to_2_decimals


def _inbound_draft_allowed(kind):
    # 采购订单收货和直接登记其他入库的经办权限不同。无来源采购仍由入库写入器复核权限。
    capability = {'purchase_in': 'purchase_receive_draft', 'other_in': 'in_order_draft'}.get(kind)
    return bool(capability and can_query(capability))


def _bind_confirmed_draft(*,
        _ai_create_out_order_draft,
        _ai_create_in_order_draft,
        _ai_create_transfer_draft,
        _ai_create_check_draft,
        _ai_create_adjustment_draft):
    def _ai_create_confirmed_document_draft(doc_type, rows, source_text='', adjustment_type='', customer='', source_purchase_order_id=None, confirmation_token=None, document_job_id=None, inbound_business_type='other_in', external_message_id=None, header=None):
        doc_type = (doc_type or '').strip()
        if doc_type == 'sales_out':
            doc_type = 'sales_out_order'
        if doc_type not in AI_DOC_TYPE_LABELS:
            return None, '单据类型无效'
        # AI_TASK: AI-R08-F01 服务端门禁校验；AI_TASK: AI-R08-F02-FIX-WAREHOUSE-001 仓库修复归属
        gate_allowed, gate_reasons = _ai_check_draft_creation_gate(document_job_id)
        if not gate_allowed:
            error_msg = '门禁校验失败，禁止创建草稿：' + '; '.join(gate_reasons)
            app.logger.warning(f'文档任务 {document_job_id} 门禁校验失败: {gate_reasons}')
            return None, error_msg

        if doc_type == 'in_order' and not _inbound_draft_allowed(inbound_business_type):
            return None, '当前账号没有权限生成该入库类型的草稿。'
        if doc_type == 'adjustment' and adjustment_type not in ('surplus', 'loss'):
            return None, '请明确调整方向为盘盈或盘亏。'
        matched, error = _confirmed_material_rows(rows)
        if error:
            return None, error
        draft_message = _ai_draft_message_from_matches(matched)
        if doc_type == 'purchase_request':
            business_items = _ai_confirmation_key_items(matched)
            business_key = _ai_draft_identity_extra(
                extra={'items': business_items},
                external_message_id=external_message_id,
                document_job_id=document_job_id,
                confirmation_token=confirmation_token,
            )
            slot = _ai_draft_idempotency().acquire(
                capability='purchase_request_draft',
                source='confirmation',
                business_fields=business_key,
                draft_type='purchase_request',
                request_snapshot={'source_text': (source_text or '')[:200], 'rows': len(matched)},
                confirmation_token=confirmation_token,
                document_job_id=document_job_id,
            )
            if slot.is_replay:
                return _ai_replay_draft(slot.record)
            if not slot.acquired:
                return None, slot.conflict_reason
            try:
                request_order = PurchaseRequest(
                    request_no=generate_order_no('PR'),
                    date=date.today(),
                    applicant=current_user.username if current_user.is_authenticated else '',
                    department='采购',
                    urgency='urgent' if len(matched) >= 5 else 'normal',
                    expected_date=date.today() + timedelta(days=7),
                    reason='AI 建议经人工确认后生成采购申请草稿',
                    remark=(source_text or 'AI 仅生成草稿，供应商、数量和价格需采购人员复核。')[:500],
                    status='pending',
                    operator_id=current_user.id if current_user.is_authenticated else None,
                    total_amount=0,
                )
                db.session.add(request_order)
                db.session.flush()
                total_amount = 0
                for row in matched:
                    material = row['material']
                    quantity = row['quantity']
                    estimated_price = round_to_2_decimals(material.price or 0)
                    estimated_amount = round_money_product(quantity, estimated_price)
                    total_amount += estimated_amount
                    db.session.add(PurchaseRequestItem(
                        purchase_request_id=request_order.id,
                        material_id=material.id,
                        material_name=material.name,
                        material_code=material.code,
                        spec=material.spec or '',
                        quantity=quantity,
                        unit_id=material.unit_id,
                        estimated_price=estimated_price,
                        estimated_amount=estimated_amount,
                        supplier_id=material.supplier_id,
                        supplier_name=material.supplier.name if material.supplier else None,
                        remark='AI 补货建议，已由当前登录人员在确认页确认。',
                    ))
                request_order.total_amount = round_to_2_decimals(total_amount)
                response = {
                    'order_no': request_order.request_no,
                    'url': url_for('purchase_request_detail', id=request_order.id),
                    'items': [
                        {'code': row['material'].code, 'name': row['material'].name, 'quantity': row['quantity']}
                        for row in matched
                    ],
                }
                committed_resp, commit_err = _ai_commit_draft_with_idempotency(
                    slot,
                    draft_type='purchase_request',
                    draft_id=request_order.id,
                    draft_no=request_order.request_no,
                    response=response,
                )
                if commit_err:
                    return None, commit_err
                if committed_resp is response:
                    log_operation(
                        'AI人工确认生成采购申请草稿',
                        f'采购申请单：{request_order.request_no}',
                        'purchase_request',
                        request_order.id,
                    )
                return committed_resp, None
            except Exception as exc:
                db.session.rollback()
                _ai_draft_idempotency().fail(slot.record, str(exc), expected_updated_at=slot.claim_stamp)
                raise
        if doc_type == 'in_order':
            header = header or {}
            supplier_id = None
            supplier_text = header.get('supplier')
            if supplier_text:
                suppliers = Supplier.query.filter(db.or_(Supplier.name == supplier_text,
                                                         Supplier.code == supplier_text)).limit(2).all()
                if len(suppliers) != 1:
                    return None, '供应商不存在或不唯一，请核对档案全名或编码。'
                supplier_id = suppliers[0].id
            try:
                receipt_date = date.fromisoformat(header['date']) if header.get('date') else date.today()
            except (TypeError, ValueError):
                return None, '入库日期格式有误，请重新选择。'
            if receipt_date > date.today():
                return None, '入库日期不能晚于今天。'
            reference = header.get('order_no')
            receipt_note = ((f'外部单号 {reference[:100]} ' if reference else '') + (source_text or ''))[:200]
            if inbound_business_type == 'other_in':
                warehouse = _ai_resolve_draft_warehouse(source_text)
                if warehouse is None:
                    return None, _ai_warehouse_error()
                if location_management_enabled():
                    return None, '库位管理已启用，AI 确认草稿暂不支持自动分配库位，请在电脑端入库页指定库位后保存'
                business_items = _ai_confirmation_key_items(matched)
                business_key = _ai_draft_identity_extra(
                    extra={
                        'inbound_business_type': inbound_business_type or 'other_in',
                        'warehouse': warehouse.name,
                        'items': business_items,
                    },
                    external_message_id=external_message_id,
                    document_job_id=document_job_id,
                    confirmation_token=confirmation_token,
                )
                slot = _ai_draft_idempotency().acquire(
                    capability='in_order_draft',
                    source='confirmation',
                    business_fields=business_key,
                    draft_type='in_order',
                    request_snapshot={'source_text': (source_text or '')[:200], 'rows': len(matched)},
                    confirmation_token=confirmation_token,
                    document_job_id=document_job_id,
                )
                if slot.is_replay:
                    return _ai_replay_draft(slot.record)
                if not slot.acquired:
                    return None, slot.conflict_reason
                try:
                    order = InOrder(
                        order_no=generate_order_no('IN'), date=receipt_date, supplier_id=supplier_id,
                        business_type='其他入库', purpose='AI拍照识别入库', warehouse=warehouse.name,
                        status='pending', operator_id=current_user.id,
                        remark=receipt_note or 'AI拍照识别，经人工确认生成草稿',
                    )
                    db.session.add(order)
                    db.session.flush()
                    total_amount = 0
                    for row in matched:
                        material = row['material']
                        quantity = row['quantity']
                        price = round_to_2_decimals(material.price or 0)
                        amount = round_money_product(quantity, price)
                        total_amount += amount
                        db.session.add(InOrderItem(
                            in_order_id=order.id, material_id=material.id,
                            quantity=quantity, price=price, amount=amount,
                            remark='AI拍照识别，经人工确认',
                        ))
                    order.total_amount = round_to_2_decimals(total_amount)
                    response = {
                        'order_no': order.order_no,
                        'url': url_for('in_order_detail', id=order.id),
                        'items': [
                            {'code': row['material'].code, 'name': row['material'].name, 'quantity': row['quantity']}
                            for row in matched
                        ],
                    }
                    committed_resp, commit_err = _ai_commit_draft_with_idempotency(
                        slot,
                        draft_type='in_order',
                        draft_id=order.id,
                        draft_no=order.order_no,
                        response=response,
                    )
                    if commit_err:
                        return None, commit_err
                    if committed_resp is response:
                        log_operation('AI人工确认生成其他入库草稿', f'入库单：{order.order_no}', 'in_order', order.id)
                    return committed_resp, None
                except Exception as exc:
                    db.session.rollback()
                    _ai_draft_idempotency().fail(slot.record, str(exc), expected_updated_at=slot.claim_stamp)
                    app.logger.exception('AI confirmed other inbound draft failed: %s', exc)
                    return None, '其他入库草稿创建失败，请稍后重试。'
            if source_purchase_order_id:
                context_po_result = _ai_try_create_in_order_from_context_purchase_order(
                    matched,
                    {'page_url': f'/purchase_order/{source_purchase_order_id}'},
                    receipt_note or 'AI识别结果确认',
                    confirmed_supplier_id=supplier_id, confirmed_date=receipt_date,
                    confirmation_token=confirmation_token,
                    document_job_id=document_job_id,
                    external_message_id=external_message_id,
                )
                if context_po_result:
                    return context_po_result
                return None, '来源采购订单无效，请重新选择。'
            po_result = _ai_try_create_in_order_from_purchase_order_matches(
                matched,
                receipt_note or 'AI识别结果确认',
                confirmed_supplier_id=supplier_id, confirmed_date=receipt_date,
                confirmation_token=confirmation_token,
                document_job_id=document_job_id,
                external_message_id=external_message_id,
            )
            if po_result:
                return po_result
            if purchase_in_order_requires_order():
                return None, '采购入库要求关联采购订单。没有找到可下推的采购订单，请先维护或选择采购订单后再入库。'
            draft, error = _ai_create_in_order_draft(
                ((source_text or '') + ' ' + draft_message).strip(),
                manual_confirmation=True,
                confirmation_token=confirmation_token,
                document_job_id=document_job_id,
                source='confirmation',
                resolved_items=[(row['material'], row['quantity']) for row in matched],
                business_type='采购入库',
                remark=receipt_note,
                confirmed_supplier_id=supplier_id, confirmed_date=receipt_date,
                external_message_id=external_message_id,
            )
        elif doc_type in ('out_order', 'sales_out_order'):
            draft, error = _ai_create_out_order_draft(
                ((source_text or '') + ' ' + draft_message).strip(),
                manual_confirmation=True,
                confirmation_token=confirmation_token,
                document_job_id=document_job_id,
                source='confirmation',
                resolved_items=[(row['material'], row['quantity']) for row in matched],
                business_type='销售出库' if doc_type == 'sales_out_order' else '领料单',
                customer=customer,
                remark=(source_text or '')[:200],
                external_message_id=external_message_id,
            )
        elif doc_type == 'transfer':
            draft, error = _ai_create_transfer_draft(
                (source_text or '') + ' ' + draft_message,
                # 物料摘要可能紧跟最后一栏，解析仓名只使用原文，原幂等消息不变。
                warehouse_text=source_text or '',
                manual_confirmation=True,
                confirmation_token=confirmation_token,
                document_job_id=document_job_id,
                source='confirmation',
                resolved_items=[(row['material'], row['quantity']) for row in matched],
            )
        elif doc_type == 'adjustment':
            prefix = '盘盈 ' if adjustment_type == 'surplus' else '盘亏 '
            draft, error = _ai_create_adjustment_draft(
                prefix + ((source_text or '') + ' ' + draft_message).strip(),
                manual_confirmation=True,
                confirmation_token=confirmation_token,
                document_job_id=document_job_id,
                source='confirmation',
                resolved_items=[(row['material'], row['quantity']) for row in matched],
                adjustment_type_override=adjustment_type,
            )
        else:
            draft, error = _ai_create_check_draft(
                ((source_text or '') + ' ' + draft_message).strip(),
                manual_confirmation=True,
                confirmation_token=confirmation_token,
                document_job_id=document_job_id,
                source='confirmation',
                resolved_items=[(row['material'], row['quantity']) for row in matched],
            )
        if error:
            return None, error
        return draft, None

    return _ai_create_confirmed_document_draft
