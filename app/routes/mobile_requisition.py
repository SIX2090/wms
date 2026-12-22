#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 手机端工单领料扫码入口（页面 + 双通道 JSON API：Session / Bearer Token 通用）。
# 注意：本文件顶部不用多行 docstring 作为模块说明，以免影响 lint 注释解析。
from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from flask import abort, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from pydantic import BaseModel, Field, ValidationError

from db import db
from services.mobile_requisition_service import (
    parse_mobile_requisition_scan_code,
    validate_mobile_requisition_overrides,
)
from services.web_document_idempotency import mobile_document_idempotent, stage_document_response
from utils import require_role

from core.audit import log_operation
from core.auth import get_bearer_user
from core.settings import location_management_enabled
from models import (
    LocationInventory, Material, ProductionRequisition, ProductionRequisitionItem, Warehouse,
    WorkOrder, WorkOrderMaterial,
)
from services.order_numbering import generate_order_no
from services.stock_primitives import (
    _acquire_order_write_lock, get_active_warehouses, get_warehouse_stock_quantities,
)
from services.warehouse_validation import validate_inventory_warehouse
from utils import round_to_2_decimals


class MobileRequisitionPushItem(BaseModel):
    material_id: int = Field(gt=0)
    quantity: float = Field(gt=0, allow_inf_nan=False)


class MobileRequisitionCompleteItemOverride(BaseModel):
    item_id: int = Field(gt=0)
    quantity: float = Field(gt=0, allow_inf_nan=False)


def _current_actor():
    if current_user.is_authenticated:
        return current_user
    return get_bearer_user()


def mobile_pushable_lines(lines, drafts):
    """Contract totals already include all pending drafts. Count each hold only once."""
    from services.work_order_service import compute_work_order_pushable_issue_lines
    held = {}
    for draft in drafts:
        for item in draft.items:
            mid = item.material_id
            held[mid] = held.get(mid, 0) + float(item.quantity or 0)
    for line in lines:
        if 'pending_issue' in line:
            held[line['material_id']] = line['pending_issue']
    return compute_work_order_pushable_issue_lines(lines, held, supplement=True)


def _serialize_requisition_summary(req, *, actor_id):
    wo = req.work_order if getattr(req, 'work_order_id', None) else None
    fg = wo.material if wo and getattr(wo, 'material_id', None) else None
    items = list(req.items or ())
    total_qty = round(sum(float(it.quantity or 0) for it in items), 2)
    preview_parts = []
    for it in items[:3]:
        mat = it.material
        code = mat.code if mat else ''
        name = mat.name if mat else ''
        unit_name = (it.unit.name if it.unit else (mat.unit.name if mat and mat.unit else ''))
        qty_str = f'{float(it.quantity or 0):g}{unit_name}'
        preview_parts.append(f'{code} {name} × {qty_str}'.strip())
    if len(items) > 3:
        preview_parts.append(f'等 {len(items)} 项')

    from services.document_edit_guard import document_row_revision
    revision = document_row_revision('requisition', req, user_id=actor_id)
    return {
        'id': req.id,
        'req_no': req.req_no,
        'date': req.date.strftime('%Y-%m-%d') if req.date else '',
        'status': req.status,
        'warehouse': (req.warehouse or '').strip(),
        'location': (req.location or '').strip(),
        'requisition_kind': (req.requisition_kind or 'standard'),
        'over_issue_reason': (req.over_issue_reason or '').strip(),
        'picker': (req.picker or '').strip(),
        'production_order': (req.production_order or '').strip(),
        'work_order_id': req.work_order_id,
        'work_order_no': wo.work_order_no if wo else (req.production_order or '').strip(),
        'finished_material_code': fg.code if fg else '',
        'finished_material_name': fg.name if fg else '',
        'item_count': len(items),
        'total_quantity': total_qty,
        'summary_text': '；'.join(p for p in preview_parts if p),
        'revision': revision,
    }


def _build_requisition_detail_payload(req):
    from sqlalchemy.orm import selectinload
    from services.document_edit_guard import document_row_revision

    actor = _current_actor()
    wh_name = (req.warehouse or '').strip()
    wh_obj = validate_inventory_warehouse(wh_name)[0] if wh_name else None
    wh_stock = get_warehouse_stock_quantities(wh_obj) if wh_obj else {}

    wo_plan_map = {}
    other_pending_map = {}
    wo = None
    if getattr(req, 'work_order_id', None):
        wo = WorkOrder.query.options(
            selectinload(WorkOrder.materials),
            selectinload(WorkOrder.material),
            selectinload(WorkOrder.issue_warehouse),
        ).get(req.work_order_id)
        if wo:
            for line in (wo.materials or ()):
                wo_plan_map[line.material_id] = {
                    'planned_qty': float(line.planned_qty or 0),
                    'issued_qty': float(line.issued_qty or 0),
                    'returned_qty': float(line.returned_qty or 0),
                }
            other_pending = ProductionRequisition.query.options(
                selectinload(ProductionRequisition.items)
            ).filter(
                ProductionRequisition.work_order_id == wo.id,
                ProductionRequisition.status == 'pending',
                ProductionRequisition.id != req.id,
            ).all()
            for pr in other_pending:
                for it in (pr.items or ()):
                    if it.material_id:
                        other_pending_map[it.material_id] = round(
                            other_pending_map.get(it.material_id, 0.0) + float(it.quantity or 0),
                            4,
                        )

    items_out = []
    for it in (req.items or ()):
        mat = it.material
        unit_name = (it.unit.name if it.unit else (mat.unit.name if mat and mat.unit else ''))
        plan_info = wo_plan_map.get(it.material_id, {})
        planned_qty = float(plan_info.get('planned_qty', 0.0))
        issued_qty = float(plan_info.get('issued_qty', 0.0))
        returned_qty = float(plan_info.get('returned_qty', 0.0))
        other_pending_qty = float(other_pending_map.get(it.material_id, 0.0))
        in_bom = it.material_id in wo_plan_map if wo else False
        remaining_quota = max(0.0, round(planned_qty - issued_qty + returned_qty - other_pending_qty, 4)) if in_bom else 0.0
        items_out.append({
            'id': it.id,
            'material_id': it.material_id,
            'material_code': mat.code if mat else '',
            'material_name': mat.name if mat else '',
            'material_spec': (mat.spec or '') if mat else '',
            'material_brand': (mat.brand or '') if mat else '',
            'unit_id': it.unit_id,
            'unit_name': unit_name,
            'quantity': round(float(it.quantity or 0), 2),
            'issued_quantity': round(float(it.issued_quantity or 0), 2),
            'scanned_qty': 0.0,
            'warehouse_stock': round(float(wh_stock.get(it.material_id, 0.0) if wh_obj else 0.0), 2),
            'in_bom': in_bom,
            'wo_planned_qty': round(planned_qty, 2),
            'wo_remaining_quota': round(remaining_quota, 2),
            'remark': (it.remark or '').strip(),
        })

    loc_choices = []
    loc_enabled = bool(location_management_enabled())
    if loc_enabled and wh_obj:
        loc_rows = db.session.query(LocationInventory.location).filter(
            LocationInventory.warehouse_id == wh_obj.id,
            LocationInventory.location.isnot(None),
        ).distinct().all()
        loc_choices = sorted({(r[0] or '').strip() for r in loc_rows if (r[0] or '').strip()})

    fg = wo.material if wo and getattr(wo, 'material_id', None) else None
    revision = document_row_revision('requisition', req, user_id=getattr(actor, 'id', None))
    return {
        'id': req.id,
        'req_no': req.req_no,
        'date': req.date.strftime('%Y-%m-%d') if req.date else '',
        'status': req.status,
        'warehouse': wh_name,
        'warehouse_id': wh_obj.id if wh_obj else None,
        'location': (req.location or '').strip(),
        'location_enabled': loc_enabled,
        'warehouse_locations': loc_choices,
        'requisition_kind': (req.requisition_kind or 'standard'),
        'over_issue_reason': (req.over_issue_reason or '').strip(),
        'purpose': (req.purpose or '').strip(),
        'picker': (req.picker or '').strip(),
        'production_order': (req.production_order or '').strip(),
        'remark': (req.remark or '').strip(),
        'work_order_id': req.work_order_id,
        'work_order_no': wo.work_order_no if wo else (req.production_order or '').strip(),
        'work_order_status': wo.status if wo else '',
        'finished_material_code': fg.code if fg else '',
        'finished_material_name': fg.name if fg else '',
        'revision': revision,
        'items': items_out,
    }


def _create_requisition_from_work_order_tx(wo_id: int, req_payload, *, actor, lock_mode: bool = True):
    from sqlalchemy.orm import selectinload
    from services.work_order_service import (
        compute_work_order_pushable_issue_lines,
        validate_work_order_issue_request,
    )

    wo = WorkOrder.query.options(
        selectinload(WorkOrder.materials),
        selectinload(WorkOrder.issue_warehouse),
    ).get(wo_id)
    if wo is None:
        return False, {}, '生产工单不存在', 404
    if wo.status not in ('released', 'in_progress'):
        return False, {}, '仅已下达或生产中的工单允许下推工单领料', 400
    if lock_mode:
        wo, locked = _acquire_order_write_lock(
            WorkOrder,
            wo_id,
            ('released', 'in_progress'),
            [selectinload(WorkOrder.materials), selectinload(WorkOrder.issue_warehouse)],
        )
        if not locked or wo is None:
            return False, {}, '工单状态已变化或正在被并发处理，请刷新后重试', 409
    if not wo.issue_warehouse or wo.issue_warehouse.status != 'active':
        db.session.rollback()
        return False, {}, '工单发料仓库不存在或已停用，无法生成领料草稿', 400

    from services.project_bom_supply import _has_engineering_plan
    from services.project_bom_supply import project_work_order_contract

    contract_id = project_work_order_contract(wo)
    if _has_engineering_plan(contract_id):
        db.session.rollback()
        return False, {}, '此工单请从工程 BOM / 缺料页面按最新版生成领料，再扫码核料', 409

    req_kind = (req_payload.requisition_kind or 'standard').strip().lower()
    if req_kind not in ('standard', 'supplement'):
        db.session.rollback()
        return False, {}, '不支持的领料类别', 400

    pending_reqs = ProductionRequisition.query.options(
        selectinload(ProductionRequisition.items),
    ).filter(
        ProductionRequisition.work_order_id == wo.id,
        ProductionRequisition.status == 'pending',
    ).populate_existing().all()
    pending_req_qty_by_mat = {}
    for pr in pending_reqs:
        for it in (pr.items or ()):
            if it.material_id:
                pending_req_qty_by_mat[it.material_id] = round(
                    pending_req_qty_by_mat.get(it.material_id, 0.0) + float(it.quantity or 0),
                    4,
                )

    material_map = {
        line.material_id: {
            'material_id': line.material_id,
            'planned_qty': float(line.planned_qty or 0),
            'issued_qty': float(line.issued_qty or 0),
            'returned_qty': float(line.returned_qty or 0),
        }
        for line in (wo.materials or ())
    }

    if req_payload.items:
        from services.device_quantities import check_device_quantity
        requested_items = []
        materials = {mat.id: mat for mat in Material.query.filter(
            Material.id.in_([it.material_id for it in req_payload.items])).all()}
        for it in req_payload.items:
            try:
                check_device_quantity(materials.get(it.material_id), it.quantity)
            except ValueError as error:
                db.session.rollback()
                return False, {}, str(error), 400
            qty = round_to_2_decimals(it.quantity)
            if qty <= 0:
                db.session.rollback()
                return False, {}, '数量四舍五入后必须大于零', 400
            requested_items.append({'material_id': it.material_id, 'quantity': qty})
        from services.entry_precision import review_mobile_decimals
        review = review_mobile_decimals(
            '工单领料',
            [(it.material_id, it.quantity) for it in req_payload.items],
            {'quantity': 1},
            action='提交',
        )
        if review is not None:
            db.session.rollback()
            return False, {'_decimal_review_response': review}, '', 409
    else:
        pushable = compute_work_order_pushable_issue_lines(
            list(material_map.values()),
            pending_req_qty_by_mat,
            supplement=False,
        )
        requested_items = [
            {'material_id': row['material_id'], 'quantity': round_to_2_decimals(row['remaining_to_issue'])}
            for row in pushable
            if round_to_2_decimals(row['remaining_to_issue']) > 0
        ]
        if not requested_items:
            db.session.rollback()
            return False, {}, '当前工单无待领计划用料（如需超领请切换到超领补料并填写原因）', 400

    ok, is_over_issue, err_msg = validate_work_order_issue_request(
        requested_items,
        material_map,
        pending_req_qty_by_mat,
        requisition_kind=req_kind,
        over_issue_reason=req_payload.over_issue_reason,
    )
    if not ok:
        db.session.rollback()
        return False, {}, err_msg, 400

    merged_lines = {}
    for row in requested_items:
        mid = row['material_id']
        qty = round_to_2_decimals(row['quantity'])
        if qty <= 0:
            db.session.rollback()
            return False, {}, '领料数量必须大于 0', 400
        merged_lines[mid] = round_to_2_decimals(merged_lines.get(mid, 0.0) + qty)

    mat_objs = {}
    for mid in merged_lines:
        mat = db.session.get(Material, mid)
        if not mat:
            db.session.rollback()
            return False, {}, f'物料 {mid} 不存在', 400
        if mat.status != 'active':
            db.session.rollback()
            return False, {}, f'物料 {mat.code} 已停用，不能新建领料单', 400
        mat_objs[mid] = mat

    final_kind = 'supplement' if (is_over_issue or req_kind == 'supplement') else 'standard'
    reason_text = (req_payload.over_issue_reason or '').strip()[:200]
    purpose_text = f'工单超领：{wo.work_order_no}' if final_kind == 'supplement' else f'工单领料：{wo.work_order_no}'
    remark_parts = [f'手机来源工单 {wo.work_order_no}']
    if reason_text:
        remark_parts.append(f'超领原因：{reason_text}')
    if (req_payload.remark or '').strip():
        remark_parts.append(req_payload.remark.strip())
    remark_text = '；'.join(remark_parts)[:500]
    init_loc = (getattr(req_payload, 'location', '') or '').strip()[:50]

    req_no = generate_order_no('REQ')
    req_doc = ProductionRequisition(
        req_no=req_no,
        date=date.today(),
        bom_id=wo.bom_id,
        work_order_id=wo.id,
        production_order=wo.work_order_no,
        requisition_kind=final_kind,
        over_issue_reason=reason_text or None,
        purpose=purpose_text[:200],
        picker=((req_payload.picker or '').strip() or getattr(actor, 'username', ''))[:50] or None,
        warehouse=wo.issue_warehouse.name,
        location=init_loc,
        operator_id=getattr(actor, 'id', None),
        status='pending',
        remark=remark_text,
    )
    db.session.add(req_doc)
    db.session.flush()
    for mid, qty in merged_lines.items():
        mat = mat_objs[mid]
        db.session.add(ProductionRequisitionItem(
            requisition_id=req_doc.id,
            material_id=mid,
            quantity=qty,
            issued_quantity=0.0,
            unit_id=mat.unit_id,
            remark=reason_text if final_kind == 'supplement' else f'工单 {wo.work_order_no}',
        ))
    db.session.flush()
    log_msg = f'工单 {wo.work_order_no} 生成{("超领补料" if final_kind == "supplement" else "标准领料")}草稿 {req_no}'
    return True, {'req_doc': req_doc, 'wo': wo, 'final_kind': final_kind, 'log_msg': log_msg}, '', 200


# no-test:reason=路由注册辅助函数，能力由 mobile_requisition_* 各路由测试覆盖
def register_mobile_requisition_routes(app, *, _web_or_api_role_required, find_mobile_material):

    @app.route('/mobile/requisition')
    @login_required
    @require_role('warehouse', 'production')
    def mobile_requisition_page():
        if current_user.role not in ('admin', 'warehouse', 'production'):
            abort(403)
        if request.args.get('mobile') != '1' and request.args.get('embedded') != '1':
            forwarded = {k: v for k, v in request.args.items() if k != 'mobile'}
            forwarded['mobile'] = '1'
            return redirect(url_for('mobile_requisition_page', **forwarded))
        return render_template(
            'mobile_requisition.html',
            location_enabled=bool(location_management_enabled()),
            active_warehouses=[wh.name for wh in get_active_warehouses()],
            initial_req_no=(request.args.get('req_no') or '').strip(),
            initial_wo_no=(request.args.get('work_order_no') or '').strip(),
            initial_req_id=request.args.get('req_id', type=int) or 0,
            initial_wo_id=request.args.get('work_order_id', type=int) or 0,
            initial_tab=(request.args.get('tab') or 'pending').strip(),
        )

    @app.route('/mobile/api/requisition/tasks', methods=['GET'])
    @_web_or_api_role_required('warehouse', 'production')
    def mobile_api_requisition_tasks():
        from sqlalchemy.orm import joinedload, selectinload
        from services.work_order_service import compute_work_order_progress, work_order_status_label

        q = (request.args.get('q') or '').strip()
        warehouse_filter = (request.args.get('warehouse') or '').strip()

        req_query = ProductionRequisition.query.options(
            joinedload(ProductionRequisition.work_order).joinedload(WorkOrder.material),
            selectinload(ProductionRequisition.items).options(
                joinedload(ProductionRequisitionItem.material).joinedload(Material.unit),
                joinedload(ProductionRequisitionItem.unit),
            ),
        ).filter(ProductionRequisition.status == 'pending')
        if warehouse_filter:
            from services.warehouse_identity import resolve_warehouse_text, warehouse_aliases
            selected = resolve_warehouse_text(warehouse_filter)
            if selected is None or selected.status != 'active':
                return jsonify(status='error', success=False, msg='请选择有效且唯一的领料仓库'), 400
            req_query = req_query.filter(db.func.trim(ProductionRequisition.warehouse).in_(warehouse_aliases(selected)))
        req_query = req_query.order_by(
            ProductionRequisition.date.desc(),
            ProductionRequisition.id.desc(),
        )
        # 旧客户端一次取全。搜索时分批装入明细，仍按原拼接文本匹配所有批次。
        if q:
            q_lower = q.lower()
            filtered_reqs = []
            for req in req_query.yield_per(100):
                haystack = ' '.join([
                    req.req_no or '',
                    req.production_order or '',
                    req.warehouse or '',
                    req.picker or '',
                    req.work_order.work_order_no if getattr(req, 'work_order', None) else '',
                    req.work_order.material.code if getattr(req, 'work_order', None) and req.work_order.material else '',
                    req.work_order.material.name if getattr(req, 'work_order', None) and req.work_order.material else '',
                    ' '.join(
                        f'{it.material.code} {it.material.name}'
                        for it in (req.items or ())
                        if it.material
                    ),
                ]).lower()
                if q_lower in haystack:
                    filtered_reqs.append(req)
            pending_reqs = filtered_reqs
        else:
            pending_reqs = req_query.all()

        wo_query = WorkOrder.query.options(
            joinedload(WorkOrder.material),
            joinedload(WorkOrder.issue_warehouse),
            joinedload(WorkOrder.receipt_warehouse),
            selectinload(WorkOrder.materials).joinedload(WorkOrderMaterial.material),
        ).filter(WorkOrder.status.in_(('released', 'in_progress')))
        if warehouse_filter:
            wo_query = wo_query.filter(WorkOrder.issue_warehouse_id == selected.id)
        work_orders = wo_query.order_by(
            WorkOrder.planned_start_date.asc(),
            WorkOrder.id.desc(),
        ).all()

        if q:
            work_orders = [wo for wo in work_orders if q_lower in ' '.join([
                wo.work_order_no or '',
                wo.material.code if wo.material else '',
                wo.material.name if wo.material else '',
                wo.issue_warehouse.name if wo.issue_warehouse else '',
            ]).lower()]

        # 仅查当前工单的占用。草稿不按搜索词或领料仓二次筛选，跨仓与旧空仓都要抵扣。
        wo_pending_items = {}
        ids = [wo.id for wo in work_orders]
        for start in range(0, len(ids), 500):
            drafts = ProductionRequisition.query.options(selectinload(ProductionRequisition.items)).filter(
                ProductionRequisition.work_order_id.in_(ids[start:start + 500]),
                ProductionRequisition.status == 'pending',
            ).order_by(ProductionRequisition.id).all()
            for draft in drafts:
                wo_pending_items.setdefault(draft.work_order_id, []).append(draft)

        wo_rows = []
        for wo in work_orders:
            wh_name = wo.issue_warehouse.name if wo.issue_warehouse else ''
            fg = wo.material
            raw_lines = [
                {
                    'material_id': line.material_id,
                    'material_code': line.material.code if line.material else '',
                    'material_name': line.material.name if line.material else '',
                    'planned_qty': float(line.planned_qty or 0),
                    'issued_qty': float(line.issued_qty or 0),
                    'returned_qty': float(line.returned_qty or 0),
                }
                for line in (wo.materials or ())
            ]
            from services.project_bom_supply import _contract_material_lines
            raw_lines = _contract_material_lines(wo, raw_lines)
            prog = compute_work_order_progress(
                wo.planned_quantity,
                wo.completed_quantity,
                raw_lines,
                status=wo.status,
            )
            rem_lines = sum(
                1 for ln in mobile_pushable_lines(raw_lines, wo_pending_items.get(wo.id, []))
                if ln['remaining_to_issue'] > 1e-6
            )
            nos = [draft.req_no for draft in wo_pending_items.get(wo.id, [])]
            wo_rows.append({
                'id': wo.id,
                'work_order_no': wo.work_order_no,
                'status': wo.status,
                'status_label': work_order_status_label(wo.status),
                'issue_warehouse': wh_name,
                'receipt_warehouse': wo.receipt_warehouse.name if wo.receipt_warehouse else '',
                'material_code': fg.code if fg else '',
                'material_name': fg.name if fg else '',
                'planned_quantity': round(float(wo.planned_quantity or 0), 2),
                'completed_quantity': round(float(wo.completed_quantity or 0), 2),
                'material_issue_rate': prog.get('kit_rate') or 0,
                'contract_bom': bool(raw_lines and raw_lines[0].get('project_version')),
                'remaining_line_count': rem_lines,
                'has_bom_lines': bool(raw_lines),
                'pending_req_count': len(nos),
                'pending_req_nos': nos,
            })

        # Resolve the signing identity once per response. Each document still gets its own revision.
        actor_id = getattr(_current_actor(), 'id', None) if pending_reqs else None
        return jsonify({
            'status': 'success',
            'success': True,
            'data': {
                'pending_requisitions': [_serialize_requisition_summary(r, actor_id=actor_id) for r in pending_reqs],
                'work_orders': wo_rows,
                'warehouses': [wh.name for wh in get_active_warehouses()],
                'location_enabled': bool(location_management_enabled()),
            },
        })

    @app.route('/mobile/api/requisition/<int:req_id>', methods=['GET'])
    @_web_or_api_role_required('warehouse', 'production')
    def mobile_api_requisition_detail(req_id):
        from sqlalchemy.orm import joinedload, selectinload

        req = ProductionRequisition.query.options(
            joinedload(ProductionRequisition.work_order).joinedload(WorkOrder.material),
            selectinload(ProductionRequisition.items).options(
                joinedload(ProductionRequisitionItem.material).joinedload(Material.unit),
                joinedload(ProductionRequisitionItem.unit),
            ),
        ).get(req_id)
        if req is None:
            return jsonify({'status': 'error', 'success': False, 'msg': '工单领料单不存在'}), 404
        return jsonify({
            'status': 'success',
            'success': True,
            'data': _build_requisition_detail_payload(req),
        })

    @app.route('/mobile/api/requisition/resolve_scan', methods=['POST'])
    @_web_or_api_role_required('warehouse', 'production')
    def mobile_api_requisition_resolve_scan():
        class ResolveScanRequest(BaseModel):
            code: str = Field(min_length=1, max_length=200)
            current_req_id: Optional[int] = Field(default=None, gt=0)

        from sqlalchemy.orm import joinedload, selectinload

        raw_payload = request.get_json(silent=True) or {}
        try:
            scan_req = ResolveScanRequest.model_validate(raw_payload)
        except ValidationError as exc:
            return jsonify({'status': 'error', 'success': False, 'msg': f'参数校验失败：{exc.errors()[0].get("msg", "无效参数")}'}), 400

        parsed = parse_mobile_requisition_scan_code(scan_req.code)
        if parsed['kind'] == 'empty':
            return jsonify({'status': 'error', 'success': False, 'msg': '请输入或扫描条码'}), 400

        if parsed['kind'] == 'requisition':
            req = ProductionRequisition.query.options(
                joinedload(ProductionRequisition.work_order).joinedload(WorkOrder.material),
                selectinload(ProductionRequisition.items).options(
                    joinedload(ProductionRequisitionItem.material).joinedload(Material.unit),
                    joinedload(ProductionRequisitionItem.unit),
                ),
            ).filter_by(req_no=parsed['value']).first()
            if req is None:
                return jsonify({'status': 'error', 'success': False, 'msg': f'未找到工单领料单 {parsed["value"]}'}), 404
            return jsonify({
                'status': 'success',
                'success': True,
                'kind': 'requisition',
                'data': _build_requisition_detail_payload(req),
            })

        if parsed['kind'] == 'work_order':
            wo = WorkOrder.query.options(
                joinedload(WorkOrder.material).joinedload(Material.unit),
                joinedload(WorkOrder.issue_warehouse),
                selectinload(WorkOrder.materials).joinedload(WorkOrderMaterial.material).joinedload(Material.unit),
            ).filter_by(work_order_no=parsed['value']).first()
            if wo is None:
                return jsonify({'status': 'error', 'success': False, 'msg': f'未找到生产工单 {parsed["value"]}'}), 404
            pending_reqs = ProductionRequisition.query.options(selectinload(ProductionRequisition.items)).filter_by(
                work_order_id=wo.id,
                status='pending',
            ).order_by(ProductionRequisition.id.desc()).all()
            wh_obj = wo.issue_warehouse
            wh_stock = get_warehouse_stock_quantities(wh_obj) if wh_obj else {}
            from services.work_order_service import compute_work_order_progress, work_order_status_label
            raw_lines = [
                {
                    'material_id': line.material_id,
                    'material_code': line.material.code if line.material else '',
                    'material_name': line.material.name if line.material else '',
                    'spec': line.material.spec if line.material else '',
                    'unit': line.material.unit.name if line.material and line.material.unit else '',
                    'planned_qty': float(line.planned_qty or 0),
                    'issued_qty': float(line.issued_qty or 0),
                    'returned_qty': float(line.returned_qty or 0),
                }
                for line in (wo.materials or ())
            ]
            from services.project_bom_supply import _contract_material_lines
            raw_lines = _contract_material_lines(wo, raw_lines)
            prog = compute_work_order_progress(
                wo.planned_quantity,
                wo.completed_quantity,
                raw_lines,
                status=wo.status,
            )
            lines_out = []
            for ln in mobile_pushable_lines(raw_lines, pending_reqs):
                mid = ln['material_id']
                lines_out.append({
                    'material_id': mid,
                    'material_code': ln.get('material_code', ''),
                    'material_name': ln.get('material_name', ''),
                    'spec': ln.get('spec', ''),
                    'unit': ln.get('unit', ''),
                    'planned_qty': round(float(ln.get('planned_qty') or 0), 2),
                    'issued_qty': round(float(ln.get('issued_qty') or 0), 2),
                    'returned_qty': round(float(ln.get('returned_qty') or 0), 2),
                    'pending_req_qty': ln['pending_req_qty'],
                    'remaining_to_issue': round(float(ln.get('remaining_to_issue') or 0), 2),
                    'warehouse_stock': round(float(wh_stock.get(mid, 0.0)), 2),
                })
            return jsonify({
                'status': 'success',
                'success': True,
                'kind': 'work_order',
                'data': {
                    'id': wo.id,
                    'work_order_no': wo.work_order_no,
                    'status': wo.status,
                    'status_label': work_order_status_label(wo.status),
                    'issue_warehouse': wh_obj.name if wh_obj else '',
                    'material_code': wo.material.code if wo.material else '',
                    'material_name': wo.material.name if wo.material else '',
                    'planned_quantity': round(float(wo.planned_quantity or 0), 2),
                    'completed_quantity': round(float(wo.completed_quantity or 0), 2),
                    'pending_requisitions': [
                        {'id': pr.id, 'req_no': pr.req_no, 'date': pr.date.strftime('%Y-%m-%d') if pr.date else ''}
                        for pr in pending_reqs
                    ],
                    'lines': lines_out,
                },
            })

        # 物料扫码（核料或通用查料）
        exact_mat, matches = find_mobile_material(parsed['value'])
        wh_obj = None
        current_req = None
        if scan_req.current_req_id:
            current_req = db.session.get(ProductionRequisition, scan_req.current_req_id)
            if current_req and (current_req.warehouse or '').strip():
                wh_obj = validate_inventory_warehouse(current_req.warehouse)[0]
        wh_stock = get_warehouse_stock_quantities(wh_obj) if wh_obj else {}

        def _mat_brief(mat):
            return {
                'id': mat.id,
                'code': mat.code,
                'name': mat.name,
                'spec': (mat.spec or ''),
                'unit': mat.unit.name if mat.unit else '',
                'warehouse_stock': round(float(wh_stock.get(mat.id, 0.0)), 2) if wh_obj else None,
            }

        if exact_mat is None and not matches:
            return jsonify({'status': 'error', 'success': False, 'msg': f'未找到与「{parsed["value"]}」匹配的物料或单据'}), 404

        in_order_ids = {it.material_id for it in (current_req.items or ())} if current_req else set()
        if exact_mat is not None:
            return jsonify({
                'status': 'success',
                'success': True,
                'kind': 'material',
                'data': {
                    'exact': _mat_brief(exact_mat),
                    'in_order': exact_mat.id in in_order_ids if current_req else False,
                    'matches': [],
                },
            })

        return jsonify({
            'status': 'success',
            'success': True,
            'kind': 'material',
            'data': {
                'exact': None,
                'in_order': False,
                'matches': [dict(_mat_brief(m), in_order=(m.id in in_order_ids)) for m in matches],
            },
        })

    @app.route('/mobile/api/requisition/from_work_order/<int:wo_id>', methods=['POST'])
    @_web_or_api_role_required('warehouse', 'production')
    @mobile_document_idempotent
    def mobile_api_requisition_from_work_order(wo_id):
        class FromWorkOrderRequest(BaseModel):
            requisition_kind: Literal['standard', 'supplement'] = 'standard'
            over_issue_reason: str = Field(default='', max_length=200)
            picker: str = Field(default='', max_length=50)
            remark: str = Field(default='', max_length=500)
            items: list[MobileRequisitionPushItem] = Field(default_factory=list)

        raw_payload = request.get_json(silent=True) or {}
        try:
            req_payload = FromWorkOrderRequest.model_validate(raw_payload)
        except ValidationError as exc:
            return jsonify({'status': 'error', 'success': False, 'msg': f'参数校验失败：{exc.errors()[0].get("msg", "参数无效")}'}), 400

        actor = _current_actor()
        try:
            ok, res_data, err_msg, status_code = _create_requisition_from_work_order_tx(wo_id, req_payload, actor=actor, lock_mode=True)
            if not ok:
                if '_decimal_review_response' in res_data:
                    return res_data['_decimal_review_response']
                return jsonify({'status': 'error', 'success': False, 'msg': err_msg}), status_code
            req_doc = res_data['req_doc']
            response = {
                'status': 'success',
                'success': True,
                'msg': f'已生成工单领料草稿 {req_doc.req_no}',
                'data': {
                    'id': req_doc.id,
                    'req_no': req_doc.req_no,
                    'work_order_id': wo_id,
                    'requisition_kind': req_doc.requisition_kind,
                },
            }
            stage_document_response(response)
            db.session.commit()
            log_operation('手机工单下推领料单', res_data['log_msg'], 'requisition', req_doc.id)
            return jsonify(response)
        except Exception as exc:
            db.session.rollback()
            app.logger.error(f'手机端工单下推领料单失败: {exc}')
            return jsonify({'status': 'error', 'success': False, 'msg': '下推领料单失败，请稍后重试'}), 400

    @app.route('/mobile/api/requisition/<int:req_id>/complete', methods=['POST'])
    @_web_or_api_role_required('warehouse', 'production')
    @mobile_document_idempotent
    def mobile_api_requisition_complete(req_id):
        class CompleteRequest(BaseModel):
            revision: Optional[str] = Field(default=None, max_length=200)
            location: Optional[str] = Field(default=None, max_length=50)
            over_issue_reason: Optional[str] = Field(default=None, max_length=200)
            items: Optional[list[MobileRequisitionCompleteItemOverride]] = None
            confirm_unscanned: bool = False
            unscanned_count: int = Field(default=0, ge=0)

        from sqlalchemy.orm import selectinload
        from services.document_edit_guard import HEADER as DOC_REV_HEADER
        from services.requisition_completion import complete_requisition_in_tx

        raw_payload = request.get_json(silent=True) or {}
        try:
            c_req = CompleteRequest.model_validate(raw_payload)
        except ValidationError as exc:
            return jsonify({'status': 'error', 'success': False, 'msg': f'参数校验失败：{exc.errors()[0].get("msg", "参数无效")}'}), 400

        req_doc = ProductionRequisition.query.options(selectinload(ProductionRequisition.items)).get(req_id)
        if req_doc is None:
            return jsonify({'status': 'error', 'success': False, 'msg': '工单领料单不存在'}), 404

        actor = _current_actor()
        rev_token = c_req.revision if c_req.revision is not None else request.headers.get(DOC_REV_HEADER)
        from services.device_quantities import check_device_quantity
        from services.entry_precision import review_mobile_decimals
        originals = {it.id: it for it in req_doc.items}
        changed_decimal_rows = []
        for line in c_req.items or ():
            if line.item_id in originals:
                try:
                    check_device_quantity(originals[line.item_id].material, line.quantity)
                except ValueError as error:
                    return jsonify(status='error', success=False, msg=str(error)), 400
                orig_qty = float(originals[line.item_id].quantity or 0)
                if float(line.quantity) != orig_qty:
                    changed_decimal_rows.append((line.item_id, line.quantity))
        if changed_decimal_rows:
            review = review_mobile_decimals('工单领料实发', changed_decimal_rows, {'quantity': 1}, action='确认')
            if review is not None:
                return review
        items_override_dicts = (
            [{'item_id': it.item_id, 'quantity': it.quantity} for it in c_req.items]
            if c_req.items is not None
            else None
        )
        existing_map = {
            it.id: {'material_id': it.material_id, 'quantity': float(it.quantity or 0)}
            for it in (req_doc.items or ())
        }
        valid_ok, valid_data, valid_err = validate_mobile_requisition_overrides(
            items_override_dicts,
            existing_map,
            unconfirmed_unscanned_count=c_req.unscanned_count,
            confirm_unscanned=c_req.confirm_unscanned,
        )
        if not valid_ok:
            if valid_data.get('requires_confirm'):
                return jsonify({
                    'status': 'error',
                    'success': False,
                    'code': 'UNSCANNED_CONFIRM_REQUIRED',
                    'msg': valid_err,
                    'data': valid_data,
                }), 409
            return jsonify({'status': 'error', 'success': False, 'msg': valid_err}), 400

        ok, comp_data, err_msg, status_code = complete_requisition_in_tx(
            req_id,
            actor=actor,
            location=c_req.location,
            over_issue_reason=c_req.over_issue_reason,
            items_override=items_override_dicts,
            revision_token=rev_token,
            commit=False,
            reason='手机扫码完成工单领料',
            log_action='手机工单领料完成',
        )
        if not ok:
            err_body = {'status': 'error', 'success': False, 'msg': err_msg}
            if isinstance(comp_data, dict) and comp_data.get('code'):
                err_body['code'] = comp_data['code']
                err_body['data'] = comp_data
            return jsonify(err_body), status_code

        response = {
            'status': 'success',
            'success': True,
            'msg': f'领料过账成功：{comp_data["req_no"]}',
            'data': comp_data,
        }
        stage_document_response(response)
        db.session.commit()
        log_operation('手机工单领料完成', f'工单领料单：{comp_data["req_no"]}', 'requisition', req_id)
        return jsonify(response)

    @app.route('/mobile/api/requisition/quick_pick', methods=['POST'])
    @_web_or_api_role_required('warehouse', 'production')
    @mobile_document_idempotent
    def mobile_api_requisition_quick_pick():
        class QuickPickRequest(BaseModel):
            work_order_id: int = Field(gt=0)
            requisition_kind: Literal['standard', 'supplement'] = 'standard'
            over_issue_reason: str = Field(default='', max_length=200)
            picker: str = Field(default='', max_length=50)
            remark: str = Field(default='', max_length=500)
            location: str = Field(default='', max_length=50)
            auto_complete: bool = True
            items: list[MobileRequisitionPushItem] = Field(default_factory=list)

        from services.requisition_completion import complete_requisition_in_tx

        raw_payload = request.get_json(silent=True) or {}
        try:
            q_req = QuickPickRequest.model_validate(raw_payload)
        except ValidationError as exc:
            return jsonify({'status': 'error', 'success': False, 'msg': f'参数校验失败：{exc.errors()[0].get("msg", "参数无效")}'}), 400

        actor = _current_actor()
        try:
            ok, res_data, err_msg, status_code = _create_requisition_from_work_order_tx(
                q_req.work_order_id,
                q_req,
                actor=actor,
                lock_mode=True,
            )
            if not ok:
                if '_decimal_review_response' in res_data:
                    return res_data['_decimal_review_response']
                return jsonify({'status': 'error', 'success': False, 'msg': err_msg}), status_code
            req_doc = res_data['req_doc']
            db.session.flush()
            req_id = req_doc.id
            req_no = req_doc.req_no
            if q_req.auto_complete:
                comp_ok, comp_data, comp_err, comp_status = complete_requisition_in_tx(
                    req_id,
                    actor=actor,
                    location=q_req.location,
                    over_issue_reason=q_req.over_issue_reason,
                    commit=False,
                    already_locked=True,
                    reason='手机按工单快捷领料过账',
                    log_action='手机工单快捷领料完成',
                )
                if not comp_ok:
                    return jsonify({'status': 'error', 'success': False, 'msg': comp_err}), comp_status
                response = {
                    'status': 'success',
                    'success': True,
                    'msg': f'已按工单完成领料过账：{req_no}',
                    'data': comp_data,
                }
            else:
                response = {
                    'status': 'success',
                    'success': True,
                    'msg': f'已生成工单领料草稿：{req_no}',
                    'data': {
                        'id': req_id,
                        'req_no': req_no,
                        'status': 'pending',
                        'work_order_id': q_req.work_order_id,
                    },
                }
            stage_document_response(response)
            db.session.commit()
            log_operation('手机工单下推领料单', res_data['log_msg'], 'requisition', req_id)
            if q_req.auto_complete:
                log_operation('手机工单快捷领料完成', f'工单领料单：{req_no}', 'requisition', req_id)
            return jsonify(response)
        except Exception as exc:
            db.session.rollback()
            app.logger.error(f'手机端按工单快捷领料失败: {exc}')
            return jsonify({'status': 'error', 'success': False, 'msg': '快捷领料失败，请稍后重试'}), 400

    csrf = app.extensions['csrf']
    for _endpoint in (
        'mobile_api_requisition_resolve_scan',
        'mobile_api_requisition_from_work_order',
        'mobile_api_requisition_complete',
        'mobile_api_requisition_quick_pick',
    ):
        csrf.exempt(app.view_functions[_endpoint])
