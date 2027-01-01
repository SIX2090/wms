"""调拨、盘点与调整 AI 草稿。沿用逐仓数量及库位校验。"""
# AI_TASK: AI-R01
# AI_FIX_TASK: AI-C10-FIX-TRANSFER-20261230-001
from ai.documents.draft_commit import _ai_commit_draft_with_idempotency, _ai_replay_draft
from ai.documents.draft_keys import _ai_draft_business_key_from_items, _ai_draft_identity_extra
from ai.documents.draft_review import _adjustment_kind
from ai.documents.field_confirmations import _ai_check_draft_creation_gate
from ai.documents.message_extraction import _ai_parse_material_lines
from ai.documents.warehouse_match import (
    _ai_extract_transfer_locations,
    _ai_match_transfer_warehouse,
    _ai_resolve_draft_warehouse,
    _ai_warehouse_error,
)
from ai.draft_idempotency import get_ai_draft_idempotency_service as _ai_draft_idempotency
from ai.material_lookup import _ai_find_materials_from_message
from core.audit import log_operation
from core.settings import allow_negative_stock, location_management_enabled
from datetime import date, datetime
from db import db
from flask import current_app as app, url_for
from flask_login import current_user
from models import (
    AdjustmentOrder,
    AdjustmentOrderItem,
    InventoryCheck,
    InventoryCheckItem,
    TransferOrder,
    TransferOrderItem,
    Warehouse,
)
from services.warehouse_identity import WarehouseIdentityError, lock_warehouse_namespace
from services.order_numbering import generate_order_no
from services.stock_primitives import get_warehouse_stock_quantities
from utils import is_stock_sufficient, normalize_stock_quantity, round_money_product, round_to_2_decimals


def _bind_stock_drafts(*,
        _ai_draft_execution_allowed):
    def _ai_create_transfer_draft(message, manual_confirmation=False, confirmation_token=None,
                                  document_job_id=None, source='text', resolved_items=None,
                                  warehouse_text=None):
        """AI 助手生成库存调拨单草稿。
        示例：从A仓库转到B仓库 M001 100 M002 20
        """
        allowed, error = _ai_draft_execution_allowed('transfer_draft', manual_confirmation)
        if not allowed:
            return None, error
        # AI_TASK: AI-R08-F01 服务端门禁校验
        gate_allowed, gate_reasons = _ai_check_draft_creation_gate(document_job_id)
        if not gate_allowed:
            error_msg = '门禁校验失败，禁止创建草稿：' + '; '.join(gate_reasons)
            app.logger.warning(f'文档任务 {document_job_id} 门禁校验失败: {gate_reasons}')
            return None, error_msg

        from_loc, to_loc = _ai_extract_transfer_locations(message if warehouse_text is None else warehouse_text)
        if not from_loc or not to_loc:
            return None, '没有识别到调出/调入仓库。可以这样说：从项目仓转到库存仓 M001 100 M002 20'

        def resolve_ends():
            warehouses = Warehouse.query.populate_existing().all()
            origin = _ai_match_transfer_warehouse(from_loc, warehouses)
            destination = _ai_match_transfer_warehouse(to_loc, warehouses)
            if origin.id == destination.id:
                raise WarehouseIdentityError('调出仓库与调入仓库不能相同')
            return origin, destination

        try:
            origin, destination = resolve_ends()
            confirmed_ids = (origin.id, destination.id)
        except WarehouseIdentityError as exc:
            return None, str(exc)

        items = list(resolved_items) if resolved_items is not None else _ai_parse_material_lines(message)
        if not items:
            return None, '没有识别到物料和数量。可以这样说：从A仓库转到B仓库 M001 100 M002 20'

        business_key = _ai_draft_business_key_from_items(
            items,
            extra=_ai_draft_identity_extra(
                extra={'from': from_loc, 'to': to_loc, 'message': (message or '')[:200]},
                document_job_id=document_job_id,
                confirmation_token=confirmation_token,
            ),
        )
        slot = _ai_draft_idempotency().acquire(
            capability='transfer_draft',
            source=source,
            business_fields=business_key,
            draft_type='transfer',
            request_snapshot={'message': (message or '')[:500]},
            confirmation_token=confirmation_token,
            document_job_id=document_job_id,
        )
        if slot.is_replay:
            return _ai_replay_draft(slot.record)
        if not slot.acquired:
            return None, slot.conflict_reason

        # 幂等登记可能已提交事务，在建稿事务内锁定仓库档案并再次核对两个 ID。
        try:
            lock_warehouse_namespace(db.session)
            from_warehouse, to_warehouse = resolve_ends()
            if (from_warehouse.id, to_warehouse.id) != confirmed_ids:
                raise WarehouseIdentityError('仓库资料已变更，请重新确认调出和调入仓库。')
        except WarehouseIdentityError as exc:
            db.session.rollback()
            _ai_draft_idempotency().fail(slot.record, str(exc), expected_updated_at=slot.claim_stamp)
            return None, str(exc)

        # PC-P1-16：关闭库位管理时不把仓库名误填进 from_location/to_location
        use_location = location_management_enabled()
        order = TransferOrder(
            transfer_no=generate_order_no('TF'),
            date=date.today(),
            from_warehouse=from_warehouse.name,
            to_warehouse=to_warehouse.name,
            from_location=(from_warehouse.name if use_location else ''),
            to_location=(to_warehouse.name if use_location else ''),
            remark=(message or '')[:200],
            status='pending',
            operator_id=current_user.id,
        )
        db.session.add(order)
        db.session.flush()
        for material, quantity in items:
            price = round_to_2_decimals(material.price or 0)
            db.session.add(TransferOrderItem(
                transfer_order_id=order.id,
                material_id=material.id,
                quantity=quantity,
                unit_id=material.unit_id,
                price=price,
                amount=round_money_product(quantity, price),
            ))
        response = {
            'order_no': order.transfer_no,
            'url': url_for('transfer_detail', id=order.id),
            'items': [{'code': m.code, 'name': m.name, 'quantity': q} for m, q in items],
            'from_location': from_warehouse.name,
            'to_location': to_warehouse.name,
        }
        try:
            committed_resp, commit_err = _ai_commit_draft_with_idempotency(
                slot,
                draft_type='transfer',
                draft_id=order.id,
                draft_no=order.transfer_no,
                response=response,
            )
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'AI生成调拨单草稿失败: {e}')
            _ai_draft_idempotency().fail(slot.record, f'创建调拨单草稿失败: {e}', expected_updated_at=slot.claim_stamp)
            return None, '创建调拨单草稿失败，请稍后重试'
        if commit_err:
            return None, commit_err
        if committed_resp is response:
            log_operation('AI生成调拨单草稿', f'调拨单：{order.transfer_no}', 'transfer', order.id)
        return committed_resp, None


    def _ai_create_check_draft(message, manual_confirmation=False, confirmation_token=None, document_job_id=None, source='text', resolved_items=None):
        """AI 助手生成盘点单草稿。
        示例：盘点 M001 M002 M003  /  生成盘点单 A001 A002
        物料行的 system_stock 自动填入当前库存，actual_stock 等待用户盘点录入。
        """
        allowed, error = _ai_draft_execution_allowed('check_draft', manual_confirmation)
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
        warehouse_stock = get_warehouse_stock_quantities(warehouse)
        if resolved_items is not None:
            items = list(resolved_items)
        else:
            items = _ai_parse_material_lines(message)
            # 盘点单允许只指定物料不指定数量（数量用于辅助识别，实际以仓库级账面为准）
            if not items:
                # 尝试仅按物料名称/编码匹配（不要求带数量）
                candidates = _ai_find_materials_from_message(message, limit=20)
                items = [(m, normalize_stock_quantity(warehouse_stock.get(m.id, 0))) for m in candidates]
        if not items:
            return None, '没有识别到要盘点的物料。可以这样说：盘点 M001 M002 M003'
        for material, _ in items:
            if getattr(material, 'status', None) == 'inactive':
                return None, f'物料 {material.code} 已停用，不能加入盘点单草稿'

        business_key = _ai_draft_business_key_from_items(
            items,
            extra=_ai_draft_identity_extra(
                extra={'message': (message or '')[:200]},
                document_job_id=document_job_id,
                confirmation_token=confirmation_token,
            ),
        )
        slot = _ai_draft_idempotency().acquire(
            capability='check_draft',
            source=source,
            business_fields=business_key,
            draft_type='check',
            request_snapshot={'message': (message or '')[:500]},
            confirmation_token=confirmation_token,
            document_job_id=document_job_id,
        )
        if slot.is_replay:
            return _ai_replay_draft(slot.record)
        if not slot.acquired:
            return None, slot.conflict_reason

        order = InventoryCheck(
            check_no=generate_order_no('CK'),
            date=date.today(),
            warehouse=warehouse.name,
            remark=(message or '')[:200],
            status='pending',
            frozen_at=datetime.now(),
            operator_id=current_user.id,
        )
        db.session.add(order)
        db.session.flush()
        for material, _ in items:
            sys_stock = normalize_stock_quantity(warehouse_stock.get(material.id, 0))
            db.session.add(InventoryCheckItem(
                inventory_check_id=order.id,
                material_id=material.id,
                system_stock=sys_stock,
                actual_stock=sys_stock,  # 默认等于系统库存，用户盘点时修改
                difference=0,
            ))
        response = {
            'order_no': order.check_no,
            'url': url_for('check_detail', id=order.id),
            'items': [{'code': m.code, 'name': m.name, 'system_stock': normalize_stock_quantity(warehouse_stock.get(m.id, 0))} for m, _ in items],
        }
        try:
            committed_resp, commit_err = _ai_commit_draft_with_idempotency(
                slot,
                draft_type='check',
                draft_id=order.id,
                draft_no=order.check_no,
                response=response,
            )
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'AI生成盘点单草稿失败: {e}')
            _ai_draft_idempotency().fail(slot.record, f'创建盘点单草稿失败: {e}', expected_updated_at=slot.claim_stamp)
            return None, '创建盘点单草稿失败，请稍后重试'
        if commit_err:
            return None, commit_err
        if committed_resp is response:
            log_operation('AI生成盘点单草稿', f'盘点单：{order.check_no}', 'check', order.id)
        return committed_resp, None


    def _ai_create_adjustment_draft(message, manual_confirmation=False, confirmation_token=None, document_job_id=None, source='text', resolved_items=None, adjustment_type_override=None):
        """AI 助手生成库存调整单草稿。
        示例：报废 M001 5  /  盘亏 A002 3  /  盘盈 B001 10
        调整类型识别：
          loss（盘亏）：报废、损坏、盘亏、损耗、丢失、少了
          surplus（盘盈）：盘盈、多出、溢余、多了
        """
        allowed, error = _ai_draft_execution_allowed('adjustment_draft', manual_confirmation)
        if not allowed:
            return None, error
        # AI_TASK: AI-R08-F01 服务端门禁校验
        gate_allowed, gate_reasons = _ai_check_draft_creation_gate(document_job_id)
        if not gate_allowed:
            error_msg = '门禁校验失败，禁止创建草稿：' + '; '.join(gate_reasons)
            app.logger.warning(f'文档任务 {document_job_id} 门禁校验失败: {gate_reasons}')
            return None, error_msg

        adjustment_type, type_label = _adjustment_kind(message, adjustment_type_override)
        if not type_label:
            return None, '请明确调整方向为盘盈或盘亏。'
        warehouse = _ai_resolve_draft_warehouse(message)
        if warehouse is None:
            return None, _ai_warehouse_error()
        raw_items = list(resolved_items) if resolved_items is not None else _ai_parse_material_lines(message)
        if not raw_items:
            return None, '没有识别到物料和数量。可以这样说：报废 项目仓 M001 5  /  盘盈 库存仓 A002 10'

        items = []
        loss_totals = {}
        loss_materials = {}
        for material, quantity in raw_items:
            if getattr(material, 'status', None) == 'inactive':
                return None, f'物料 {material.code} 已停用，不能加入库存调整草稿'
            qty = round_to_2_decimals(abs(float(quantity or 0)))
            if qty <= 0 or qty > 999999:
                return None, f'物料 {material.code} 调整数量必须在 0 到 999999 之间'
            items.append((material, qty))
            if adjustment_type == 'loss':
                loss_totals[material.id] = round_to_2_decimals(loss_totals.get(material.id, 0) + qty)
                loss_materials[material.id] = material

        item_location = ''
        if location_management_enabled():
            return None, '库位管理已启用，AI 文本草稿暂不支持自动分配库位，请在电脑端库存调整页指定库位后保存'

        if adjustment_type == 'loss' and not allow_negative_stock():
            wh_stock = get_warehouse_stock_quantities(warehouse)
            for mat_id, total_loss in loss_totals.items():
                current_stock = normalize_stock_quantity(wh_stock.get(mat_id, 0))
                if not is_stock_sufficient(current_stock, total_loss):
                    mat = loss_materials[mat_id]
                    return None, f'物料 {mat.code} 库存不足，仓库 {warehouse.name} 当前库存 {current_stock:.2f}，待盘亏 {total_loss:.2f}'

        business_key = _ai_draft_business_key_from_items(
            items,
            extra=_ai_draft_identity_extra(
                extra={'adjustment_type': adjustment_type, 'message': (message or '')[:200]},
                document_job_id=document_job_id,
                confirmation_token=confirmation_token,
            ),
        )
        slot = _ai_draft_idempotency().acquire(
            capability='adjustment_draft',
            source=source,
            business_fields=business_key,
            draft_type='adjustment',
            request_snapshot={'message': (message or '')[:500], 'adjustment_type': adjustment_type},
            confirmation_token=confirmation_token,
            document_job_id=document_job_id,
        )
        if slot.is_replay:
            return _ai_replay_draft(slot.record)
        if not slot.acquired:
            return None, slot.conflict_reason

        order = AdjustmentOrder(
            adjustment_no=generate_order_no('ADJ'),
            date=date.today(),
            adjustment_type=adjustment_type,
            source_type='manual',
            warehouse=warehouse.name,
            remark=(message or '')[:200],
            status='pending',
            operator_id=current_user.id,
        )
        db.session.add(order)
        db.session.flush()
        for material, quantity in items:
            # 盘亏数量为负，盘盈为正
            signed_qty = -abs(quantity) if adjustment_type == 'loss' else abs(quantity)
            db.session.add(AdjustmentOrderItem(
                adjustment_order_id=order.id,
                material_id=material.id,
                location=item_location,
                quantity=signed_qty,
                unit_id=material.unit_id,
                reason=(message or '')[:200],
            ))
        response = {
            'order_no': order.adjustment_no,
            'url': url_for('adjustment_detail', id=order.id),
            'items': [{'code': m.code, 'name': m.name, 'quantity': q} for m, q in items],
            'adjustment_type': type_label,
        }
        try:
            committed_resp, commit_err = _ai_commit_draft_with_idempotency(
                slot,
                draft_type='adjustment',
                draft_id=order.id,
                draft_no=order.adjustment_no,
                response=response,
            )
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'AI生成调整单草稿失败: {e}')
            _ai_draft_idempotency().fail(slot.record, f'创建调整单草稿失败: {e}', expected_updated_at=slot.claim_stamp)
            return None, '创建调整单草稿失败，请稍后重试'
        if commit_err:
            return None, commit_err
        if committed_resp is response:
            log_operation('AI生成调整单草稿', f'调整单：{order.adjustment_no}（{type_label}）', 'adjustment', order.id)
        return committed_resp, None

    return _ai_create_transfer_draft, _ai_create_check_draft, _ai_create_adjustment_draft
