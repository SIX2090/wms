# -*- coding: utf-8 -*-
"""工单领料单过账共享事务内核（PC 端与移动端共走同一三账与工单门禁链路）。"""
from __future__ import annotations

from datetime import date as _today_date

from db import db
from services.mobile_requisition_service import validate_mobile_requisition_overrides


def complete_requisition_in_tx(
    requisition_id: int,
    *,
    actor=None,
    location: str | None = None,
    over_issue_reason: str | None = None,
    items_override: list[dict] | None = None,
    revision_token: str | None = None,
    commit: bool = True,
    already_locked: bool = False,
    reason: str = '完成工单领料',
    log_action: str = '工单领料完成',
) -> tuple[bool, dict, str, int]:
    """在单事务内完成工单领料单：写锁、修订号、工单超领/结案校验、三账扣减、工单回写与审计落库。"""
    from flask import current_app
    from sqlalchemy.orm import selectinload

    from core.audit import log_operation
    from core.settings import location_management_enabled
    from models import ProductionRequisition
    from services.stock_primitives import (
        ORDER_NOT_LOCKED,
        _acquire_order_write_lock,
        assert_warehouse_active,
        get_default_warehouse,
    )
    from services.document_edit_guard import document_row_revision, verify_document_revision
    from services.document_stock_audit import (
        stage_stock_document_snapshot,
        stock_document_audit_checkpoint,
    )
    from services.stock_unit_guard import require_stock_unit
    from services.warehouse_stock_service import apply_stock_delta

    actor_id = getattr(actor, 'id', None)
    requisition = db.session.get(ProductionRequisition, int(requisition_id))
    if requisition is None:
        return False, {}, '工单领料单不存在', 404
    if requisition.status != 'pending':
        return False, {}, '当前工单领料单状态不可完结', 400

    try:
        if already_locked:
            locked = db.session.get(
                ProductionRequisition,
                int(requisition_id),
                options=[selectinload(ProductionRequisition.items)],
                populate_existing=True,
            )
            ok = locked is not None and locked.status == 'pending'
        else:
            locked, ok = _acquire_order_write_lock(
                ProductionRequisition,
                int(requisition_id),
                'pending',
                selectinload(ProductionRequisition.items),
            )
        if not ok or locked is None:
            return False, {}, ORDER_NOT_LOCKED if locked is None else '当前工单领料单状态不可完结', 400
        requisition = locked

        if revision_token:
            rev_ok, rev_err = verify_document_revision(
                'requisition',
                requisition,
                revision_token,
                user_id=actor_id,
            )
            if not rev_ok:
                latest_rev = document_row_revision('requisition', requisition, user_id=actor_id)
                db.session.rollback()
                return (
                    False,
                    {'code': 'DOCUMENT_EDIT_CONFLICT', 'current_revision': latest_rev},
                    rev_err,
                    409,
                )

        if location is not None:
            loc_clean = str(location).strip()[:50]
            if loc_clean:
                requisition.location = loc_clean

        if over_issue_reason is not None:
            reason_clean = str(over_issue_reason).strip()[:200]
            if reason_clean:
                requisition.over_issue_reason = reason_clean

        if items_override is not None:
            existing_map = {
                item.id: {
                    'material_id': item.material_id,
                    'quantity': float(item.quantity or 0),
                }
                for item in (requisition.items or ())
            }
            valid_ok, valid_data, valid_err = validate_mobile_requisition_overrides(
                items_override,
                existing_map,
                unconfirmed_unscanned_count=0,
                confirm_unscanned=True,
            )
            if not valid_ok:
                db.session.rollback()
                return False, {}, valid_err, 400
            updates = valid_data.get('updates') or {}
            if updates:
                for item in (requisition.items or ()):
                    if item.id in updates:
                        item.quantity = updates[item.id]
                db.session.flush()

        from services.work_alternative import _guard
        try:
            _guard(requisition)
        except ValueError as exc:
            db.session.rollback()
            return False, {}, str(exc), 409
        project_revision_id = getattr(requisition, 'project_bom_revision_id', None)
        if project_revision_id or getattr(requisition, 'work_order_id', None):
            from services.project_bom_supply import validate_project_requisition

            project_error = validate_project_requisition(requisition)
            if project_error:
                db.session.rollback()
                return False, {}, project_error, 409

        if getattr(requisition, 'work_order_id', None):
            from services.work_order_sync import (
                check_work_order_allows_execution_change,
                check_work_order_requisition_over_issue,
            )

            wo_ok, wo_msg = check_work_order_allows_execution_change(
                requisition.work_order_id,
                action_label='完成领料',
            )
            if not wo_ok:
                db.session.rollback()
                return False, {}, wo_msg, 400

            over_ok, is_over, over_msg = (True, False, '') if project_revision_id else (
                check_work_order_requisition_over_issue(requisition)
            )
            if not over_ok:
                db.session.rollback()
                return False, {}, over_msg, 400
            if is_over:
                requisition.requisition_kind = 'supplement'

        if requisition.date and requisition.date > _today_date.today():
            db.session.rollback()
            return False, {}, '领料日期不能晚于今天', 400

        if not (requisition.warehouse or '').strip():
            default_wh = get_default_warehouse()
            if default_wh:
                requisition.warehouse = default_wh.name
        if not (requisition.warehouse or '').strip():
            db.session.rollback()
            return False, {}, '请选择仓库', 400

        warehouse_ok, warehouse_message = assert_warehouse_active(requisition.warehouse, allow_empty=False)
        if not warehouse_ok:
            db.session.rollback()
            return False, {}, warehouse_message, 400

        if location_management_enabled() and not (requisition.location or '').strip():
            db.session.rollback()
            return False, {}, '库位管理已启用，请选择库位', 400

        if not requisition.items:
            db.session.rollback()
            return False, {}, '请至少添加一条工单领料明细后再完成', 400

        from services.device_quantities import check_device_quantity
        for item in requisition.items:
            if item.material:
                try:
                    item.unit_id = require_stock_unit(item.material, item.unit_id)
                    check_device_quantity(item.material, item.quantity)
                except ValueError as error:
                    db.session.rollback()
                    return False, {}, str(error), 400

        audit_checkpoint = stock_document_audit_checkpoint(requisition, reference_type='requisition')
        for item in requisition.items:
            qty = item.quantity or 0
            if item.material and qty <= 0:
                db.session.rollback()
                return False, {}, '扣减数量必须大于 0', 400
            delta_ok, error_msg = apply_stock_delta(
                item.material,
                -qty,
                transaction_type='requisition',
                reference_type='requisition',
                reference_id=requisition.id, line=item,
                warehouse=requisition.warehouse,
                location=requisition.location,
                operator_id=actor_id,
            )
            if not delta_ok:
                db.session.rollback()
                code = item.material.code if item.material else ''
                return False, {}, error_msg or f'物料 {code} 库存不足', 400

        requisition.status = 'completed'
        for item in requisition.items:
            item.issued_quantity = float(item.quantity or 0)

        if getattr(requisition, 'work_order_id', None):
            from services.work_order_sync import sync_work_order_execution_from_db

            sync_work_order_execution_from_db(requisition.work_order_id)

        try:
            stage_stock_document_snapshot(
                requisition,
                deleting=False,
                actor=actor,
                operation='complete_requisition',
                checkpoint=audit_checkpoint,
                reference_type='requisition',
                target_name=requisition.req_no,
                reason=reason,
            )
            if commit:
                db.session.commit()
            else:
                db.session.flush()
        except Exception as exc:
            db.session.rollback()
            current_app.logger.error(f'数据库操作失败: {exc}')
            return False, {}, '提交失败，请稍后重试', 400
    except Exception as exc:
        db.session.rollback()
        current_app.logger.error(f'工单领料完成失败: {exc}')
        return False, {}, '提交失败，请稍后重试', 400

    if commit:
        log_operation(log_action, f'工单领料单：{requisition.req_no}', 'requisition', requisition.id)
    return (
        True,
        {
            'id': requisition.id,
            'req_no': requisition.req_no,
            'status': requisition.status,
            'work_order_id': requisition.work_order_id,
            'requisition_kind': requisition.requisition_kind,
        },
        '',
        200,
    )
