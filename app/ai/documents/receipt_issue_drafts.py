"""出入库 AI 草稿。先检查人工确认、当前用户及单据门禁。"""
# AI_TASK: AI-R01
from ai.documents.draft_commit import _ai_commit_draft_with_idempotency, _ai_replay_draft
from ai.documents.draft_keys import _ai_draft_business_key_from_items, _ai_draft_identity_extra
from ai.documents.field_confirmations import _ai_check_draft_creation_gate
from ai.documents.message_extraction import _ai_parse_material_lines
from ai.documents.warehouse_match import _ai_resolve_draft_warehouse, _ai_warehouse_error
from ai.draft_idempotency import get_ai_draft_idempotency_service as _ai_draft_idempotency
from core.audit import log_operation
from core.settings import purchase_in_order_requires_order
from datetime import date
from db import db
from flask import current_app as app, url_for
from flask_login import current_user
from models import InOrder, InOrderItem, OutOrder, OutOrderItem
from services.order_numbering import generate_order_no
from utils import recalculate_order_total, round_money_product, round_to_2_decimals


def _bind_receipt_issue_drafts(*,
        _ai_draft_execution_allowed):
    def _ai_create_out_order_draft(message, manual_confirmation=False, confirmation_token=None, document_job_id=None, source='text', resolved_items=None, business_type='领料单', customer=None, remark=None, external_message_id=None):
        allowed, error = _ai_draft_execution_allowed('out_order_draft', manual_confirmation)
        if not allowed:
            return None, error
        # AI_TASK: AI-R08-F01 服务端门禁校验
        gate_allowed, gate_reasons = _ai_check_draft_creation_gate(document_job_id)
        if not gate_allowed:
            error_msg = '门禁校验失败，禁止创建草稿：' + '; '.join(gate_reasons)
            app.logger.warning(f'文档任务 {document_job_id} 门禁校验失败: {gate_reasons}')
            return None, error_msg
        warehouse = _ai_resolve_draft_warehouse(message)
        if warehouse is None:
            return None, _ai_warehouse_error()
        items = list(resolved_items) if resolved_items is not None else _ai_parse_material_lines(message)
        if not items:
            return None, '没有识别到物料和数量。可以这样说：生成领料单 A001 20 B002 5'
        business_key = _ai_draft_business_key_from_items(
            items,
            extra=_ai_draft_identity_extra(
                extra={'message': (message or '')[:200]},
                external_message_id=external_message_id,
                document_job_id=document_job_id,
                confirmation_token=confirmation_token,
            ),
        )
        slot = _ai_draft_idempotency().acquire(
            capability='out_order_draft',
            source=source,
            business_fields=business_key,
            draft_type='out_order',
            request_snapshot={'message': (message or '')[:500]},
            confirmation_token=confirmation_token,
            document_job_id=document_job_id,
        )
        if slot.is_replay:
            return _ai_replay_draft(slot.record)
        if not slot.acquired:
            return None, slot.conflict_reason
        try:
            order = OutOrder(
                order_no=generate_order_no('OU'),
                date=date.today(),
                business_type=business_type or '领料单',
                purpose='AI助手生成草稿',
                warehouse=warehouse.name,
                customer=(customer or '')[:100] or None,
                remark=(remark if remark is not None else (message or ''))[:200],
                status='pending',
                operator_id=current_user.id,
            )
            db.session.add(order)
            db.session.flush()
            for material, quantity in items:
                price = round_to_2_decimals(material.price or 0)
                db.session.add(OutOrderItem(
                    out_order_id=order.id,
                    material_id=material.id,
                    quantity=quantity,
                    price=price,
                    amount=round_money_product(quantity, price),
                ))
            recalculate_order_total(order)
            response = {
                'order_no': order.order_no,
                'url': url_for('out_order_detail', id=order.id),
                'items': [{'code': material.code, 'name': material.name, 'quantity': quantity} for material, quantity in items],
            }
            committed_resp, commit_err = _ai_commit_draft_with_idempotency(
                slot,
                draft_type='out_order',
                draft_id=order.id,
                draft_no=order.order_no,
                response=response,
            )
            if commit_err:
                return None, commit_err
            if committed_resp is response:
                log_operation('AI生成领料单草稿', f'领料单：{order.order_no}', 'out_order', order.id)
            return committed_resp, None
        except Exception as exc:
            db.session.rollback()
            _ai_draft_idempotency().fail(slot.record, str(exc), expected_updated_at=slot.claim_stamp)
            raise


    def _ai_create_in_order_draft(message, manual_confirmation=False, confirmation_token=None, document_job_id=None, source='text', resolved_items=None, business_type='产品入库', remark=None, external_message_id=None, confirmed_supplier_id=None, confirmed_date=None):
        allowed, error = _ai_draft_execution_allowed('in_order_draft', manual_confirmation)
        if not allowed:
            return None, error
        # AI_TASK: AI-R08-F01 服务端门禁校验
        gate_allowed, gate_reasons = _ai_check_draft_creation_gate(document_job_id)
        if not gate_allowed:
            error_msg = '门禁校验失败，禁止创建草稿：' + '; '.join(gate_reasons)
            app.logger.warning(f'文档任务 {document_job_id} 门禁校验失败: {gate_reasons}')
            return None, error_msg
        if '采购' in (message or '') and purchase_in_order_requires_order():
            return None, '采购入库必须关联采购订单，请从采购订单下推或选单生成。AI 可以先帮你查采购订单。'
        warehouse = _ai_resolve_draft_warehouse(message)
        if warehouse is None:
            return None, _ai_warehouse_error()
        items = list(resolved_items) if resolved_items is not None else _ai_parse_material_lines(message)
        if not items:
            return None, '没有识别到物料和数量。可以这样说：生成产品入库单 A001 20 B002 5'
        business_key = _ai_draft_business_key_from_items(
            items,
            extra=_ai_draft_identity_extra(
                extra={'message': (message or '')[:200]},
                external_message_id=external_message_id,
                document_job_id=document_job_id,
                confirmation_token=confirmation_token,
            ),
        )
        slot = _ai_draft_idempotency().acquire(
            capability='in_order_draft',
            source=source,
            business_fields=business_key,
            draft_type='in_order',
            request_snapshot={'message': (message or '')[:500]},
            confirmation_token=confirmation_token,
            document_job_id=document_job_id,
        )
        if slot.is_replay:
            return _ai_replay_draft(slot.record)
        if not slot.acquired:
            return None, slot.conflict_reason
        try:
            order = InOrder(
                order_no=generate_order_no('PI'),
                date=confirmed_date or date.today(),
                supplier_id=confirmed_supplier_id,
                business_type=business_type or '产品入库',
                purpose='AI助手生成草稿',
                warehouse=warehouse.name,
                remark=(remark if remark is not None else (message or ''))[:200],
                status='pending',
                operator_id=current_user.id,
            )
            db.session.add(order)
            db.session.flush()
            for material, quantity in items:
                price = round_to_2_decimals(material.price or 0)
                db.session.add(InOrderItem(
                    in_order_id=order.id,
                    material_id=material.id,
                    quantity=quantity,
                    price=price,
                    amount=round_money_product(quantity, price),
                ))
            recalculate_order_total(order)
            response = {
                'order_no': order.order_no,
                'url': url_for('in_order_detail', id=order.id),
                'items': [{'code': material.code, 'name': material.name, 'quantity': quantity} for material, quantity in items],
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
                log_operation('AI生成入库单草稿', f'入库单：{order.order_no}', 'in_order', order.id)
            return committed_resp, None
        except Exception as exc:
            db.session.rollback()
            _ai_draft_idempotency().fail(slot.record, str(exc), expected_updated_at=slot.claim_stamp)
            raise

    return _ai_create_out_order_draft, _ai_create_in_order_draft
