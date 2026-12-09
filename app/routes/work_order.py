#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 生产工单（WorkOrder / MO）域路由。
#
# 采用 register_work_order_routes(app) 注册模式，模块级仅导入稳定基础依赖。
# 注意：本文件顶部不使用多行 """docstring"""，以免影响 lint_wms_rules 行号检测。
from __future__ import annotations

import io
from datetime import date, datetime

from flask import flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from openpyxl import Workbook
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, ValidationError

from db import db
from services.work_order_service import (
    WORK_ORDER_SOURCE_LABELS,
    WORK_ORDER_STATUS_LABELS,
    build_work_order_material_snapshot,
    compute_sales_order_pushable_wo_lines,
    compute_work_order_progress,
    can_transition_work_order,
    validate_work_order_draft_input,
    work_order_status_label,
)
from utils import require_role


class WorkOrderSaveRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    material_id: PositiveInt
    bom_id: PositiveInt | None = None
    planned_quantity: float = Field(gt=0)
    issue_warehouse_id: PositiveInt
    receipt_warehouse_id: PositiveInt
    department_id: PositiveInt | None = None
    planned_start_date: str | None = None
    planned_end_date: str | None = None
    remark: str | None = Field(default=None, max_length=500)


class WorkOrderActionRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    reason: str = Field(default='', max_length=200)


class SalesCreateWorkOrderItem(BaseModel):
    model_config = ConfigDict(extra='ignore')
    sales_order_item_id: PositiveInt
    quantity: float = Field(gt=0)
    bom_id: PositiveInt | None = None


class SalesCreateWorkOrderRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    issue_warehouse_id: PositiveInt | None = None
    receipt_warehouse_id: PositiveInt | None = None
    department_id: PositiveInt | None = None
    planned_start_date: str | None = None
    planned_end_date: str | None = None
    remark: str | None = Field(default=None, max_length=500)
    items: list[SalesCreateWorkOrderItem] = Field(default_factory=list)


def _parse_optional_date(raw_value, field_label='日期'):
    text = (raw_value or '').strip() if isinstance(raw_value, str) else ''
    if not text:
        return None
    try:
        return datetime.strptime(text[:10], '%Y-%m-%d').date()
    except ValueError as exc:
        raise ValueError(f'{field_label}格式无效（应为 YYYY-MM-DD）') from exc


def _load_active_bom_nodes():
    """加载启用 BOM 与子阶索引，供多级展开和默认匹配使用。"""
    from sqlalchemy.orm import joinedload
    from app import BOM, BOMItem, Material

    boms = (
        BOM.query.options(
            joinedload(BOM.items).joinedload(BOMItem.material).joinedload(Material.unit),
            joinedload(BOM.items).joinedload(BOMItem.unit),
        )
        .filter(BOM.status == 'active')
        .order_by(BOM.id.asc())
        .all()
    )
    children_by_parent_code = {}
    active_bom_by_code = {}
    for b in boms:
        pcode = (b.product_code or '').strip()
        if pcode and pcode not in active_bom_by_code:
            active_bom_by_code[pcode] = {'id': b.id, 'bom_no': b.bom_no}
        if b.parent_bom_id and pcode:
            children_by_parent_code[(b.parent_bom_id, pcode)] = b.id

    bom_nodes = {}
    for b in boms:
        node_items = []
        for it in (b.items or ()):
            mat = it.material
            mcode = (mat.code if mat else '') or ''
            unit_name = (it.unit.name if it.unit else (mat.unit.name if mat and mat.unit else '')) or ''
            node_items.append({
                'material_id': it.material_id,
                'material_code': mcode,
                'material_name': (mat.name if mat else '') or '',
                'spec': (mat.spec if mat else '') or '',
                'unit_id': it.unit_id or (mat.unit_id if mat else None),
                'unit': unit_name,
                'quantity': float(it.quantity or 0),
                'scrap_rate': float(getattr(it, 'scrap_rate', 0) or 0),
                'child_bom_id': children_by_parent_code.get((b.id, mcode)),
            })
        bom_nodes[b.id] = {
            'id': b.id,
            'bom_no': b.bom_no,
            'product_code': (b.product_code or '').strip(),
            'items': node_items,
        }
    return bom_nodes, active_bom_by_code


def _work_order_has_linked_docs(wo_id):
    from app import InOrder, ProductionRequisition
    return (
        ProductionRequisition.query.filter_by(work_order_id=wo_id).first() is not None
        or InOrder.query.filter_by(source_work_order_id=wo_id).first() is not None
    )


def _excel_safe_text(value):
    text = '' if value is None else str(value)
    if text and text[0] in ('=', '+', '-', '@'):
        return "'" + text
    return text


def _build_filtered_work_orders(args):
    from sqlalchemy.orm import joinedload
    from app import Material, SalesOrder, WorkOrder

    search = (args.get('search') or '').strip()
    status = (args.get('status') or '').strip()
    warehouse_id = args.get('warehouse_id', type=int)
    overdue_only = (args.get('overdue') or '').strip() == '1'

    query = WorkOrder.query.options(
        joinedload(WorkOrder.material).joinedload(Material.unit),
        joinedload(WorkOrder.bom),
        joinedload(WorkOrder.source_sales_order),
        joinedload(WorkOrder.issue_warehouse),
        joinedload(WorkOrder.receipt_warehouse),
        joinedload(WorkOrder.department),
        joinedload(WorkOrder.materials),
    )
    if status in WORK_ORDER_STATUS_LABELS:
        query = query.filter(WorkOrder.status == status)
    if warehouse_id:
        query = query.filter(
            db.or_(
                WorkOrder.issue_warehouse_id == warehouse_id,
                WorkOrder.receipt_warehouse_id == warehouse_id,
            )
        )
    if overdue_only:
        today = date.today()
        query = query.filter(
            WorkOrder.status.notin_(['completed', 'closed']),
            WorkOrder.planned_end_date.isnot(None),
            WorkOrder.planned_end_date < today,
        )
    if search:
        like_pat = f'%{search}%'
        query = (
            query.outerjoin(Material, WorkOrder.material_id == Material.id)
            .outerjoin(SalesOrder, WorkOrder.source_sales_order_id == SalesOrder.id)
            .filter(
                db.or_(
                    WorkOrder.work_order_no.like(like_pat),
                    Material.code.like(like_pat),
                    Material.name.like(like_pat),
                    SalesOrder.order_no.like(like_pat),
                )
            )
        )

    orders = query.order_by(WorkOrder.id.desc()).all()
    today = date.today()
    rows = []
    for wo in orders:
        mat_lines = [
            {
                'material_id': line.material_id,
                'planned_qty': line.planned_qty,
                'issued_qty': line.issued_qty,
                'returned_qty': line.returned_qty,
            }
            for line in (wo.materials or ())
        ]
        prog = compute_work_order_progress(
            wo.planned_quantity,
            wo.completed_quantity,
            mat_lines,
            planned_end_date=wo.planned_end_date,
            today=today,
            status=wo.status,
        )
        rows.append({'order': wo, 'progress': prog})
    return rows, {
        'search': search,
        'status': status,
        'warehouse_id': warehouse_id,
        'overdue': '1' if overdue_only else '',
    }


# no-test:reason=路由注册辅助函数，能力由 work_order_* 各路由测试覆盖
def register_work_order_routes(app):
    @app.route('/work_order')
    @require_role('warehouse', 'production', 'finance')
    @login_required
    def work_order_list():
        from app import get_active_warehouses

        rows, filters = _build_filtered_work_orders(request.args)
        summary = {
            'total': len(rows),
            'draft': sum(1 for r in rows if r['order'].status == 'draft'),
            'active': sum(1 for r in rows if r['order'].status in ('released', 'in_progress')),
            'completed': sum(1 for r in rows if r['order'].status in ('completed', 'closed')),
            'overdue': sum(1 for r in rows if r['progress']['is_overdue']),
        }
        return render_template(
            'work_order_list.html',
            rows=rows,
            filters=filters,
            summary=summary,
            warehouses=get_active_warehouses(),
            status_labels=WORK_ORDER_STATUS_LABELS,
            source_labels=WORK_ORDER_SOURCE_LABELS,
            status_label=work_order_status_label,
        )

    @app.route('/work_order/export')
    @require_role('warehouse', 'production', 'finance')
    @login_required
    def work_order_export():
        rows, _ = _build_filtered_work_orders(request.args)
        wb = Workbook()
        ws = wb.active
        ws.title = '生产工单'
        ws.append([
            '工单号', '来源类型', '来源销售订单', '物料编码', '物料名称', '规格型号',
            '单位', 'BOM编号', '计划数量', '已完工数量', '待完工数量', '完工率(%)',
            '发料齐套率(%)', '发料仓库', '入库仓库', '生产部门',
            '计划开工日期', '计划完工日期', '是否逾期', '状态', '备注',
        ])
        for row in rows:
            wo = row['order']
            prog = row['progress']
            mat = wo.material
            unit_name = mat.unit.name if mat and mat.unit else ''
            ws.append([
                _excel_safe_text(wo.work_order_no),
                WORK_ORDER_SOURCE_LABELS.get(wo.source_type or 'manual', wo.source_type or ''),
                _excel_safe_text(wo.source_sales_order.order_no if wo.source_sales_order else ''),
                _excel_safe_text(mat.code if mat else ''),
                _excel_safe_text(mat.name if mat else ''),
                _excel_safe_text(mat.spec if mat else ''),
                _excel_safe_text(unit_name),
                _excel_safe_text(wo.bom.bom_no if wo.bom else ''),
                prog['planned_quantity'],
                prog['completed_quantity'],
                prog['remaining_quantity'],
                prog['completion_rate'],
                prog['material_issue_rate'],
                _excel_safe_text(wo.issue_warehouse.name if wo.issue_warehouse else ''),
                _excel_safe_text(wo.receipt_warehouse.name if wo.receipt_warehouse else ''),
                _excel_safe_text(wo.department.name if wo.department else ''),
                wo.planned_start_date.strftime('%Y-%m-%d') if wo.planned_start_date else '',
                wo.planned_end_date.strftime('%Y-%m-%d') if wo.planned_end_date else '',
                '是' if prog['is_overdue'] else '否',
                work_order_status_label(wo.status),
                _excel_safe_text(wo.remark or ''),
            ])
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return send_file(
            buf,
            as_attachment=True,
            download_name=f'生产工单列表_{date.today().strftime("%Y%m%d")}.xlsx',
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )

    @app.route('/work_order/add', methods=['GET'])
    @require_role('warehouse', 'production')
    @login_required
    def work_order_add_page():
        from sqlalchemy.orm import joinedload
        from app import (BOM, Department, Material, get_active_warehouses,
                         get_default_warehouse, material_selectable_filter)

        materials = (
            Material.query.options(joinedload(Material.unit))
            .filter(material_selectable_filter(False))
            .order_by(Material.code.asc())
            .limit(800)
            .all()
        )
        boms = BOM.query.filter(BOM.status == 'active').order_by(BOM.bom_no.asc()).all()
        warehouses = get_active_warehouses()
        default_wh = get_default_warehouse()
        departments = Department.query.filter(Department.status == 'active').order_by(Department.name.asc()).all()
        return render_template(
            'work_order_add.html',
            materials=materials,
            boms=boms,
            warehouses=warehouses,
            default_warehouse=default_wh,
            departments=departments,
        )

    @app.route('/work_order/add', methods=['POST'])
    @require_role('warehouse', 'production')
    @login_required
    def work_order_add():
        from pydantic import ValidationError
        from app import (BOM, Department, Material, Warehouse, WorkOrder, api_error,
                         generate_order_no, log_audit, log_operation)

        raw_payload = request.get_json(silent=True)
        if raw_payload is None:
            raw_payload = request.form.to_dict()
        try:
            req = WorkOrderSaveRequest.model_validate(raw_payload)
        except ValidationError as exc:
            return api_error(f'参数校验失败: {exc.errors()[0].get("msg", "参数无效")}', 400)

        material = db.session.get(Material, req.material_id)
        if not material:
            return api_error('成品物料不存在', 404)
        issue_wh = db.session.get(Warehouse, req.issue_warehouse_id)
        receipt_wh = db.session.get(Warehouse, req.receipt_warehouse_id)
        try:
            start_d = _parse_optional_date(req.planned_start_date, '计划开工日期')
            end_d = _parse_optional_date(req.planned_end_date, '计划完工日期')
        except ValueError as exc:
            return api_error(str(exc), 400)

        ok, msg = validate_work_order_draft_input(
            material.status,
            req.planned_quantity,
            bool(issue_wh and issue_wh.status == 'active'),
            bool(receipt_wh and receipt_wh.status == 'active'),
            planned_start_date=start_d,
            planned_end_date=end_d,
        )
        if not ok:
            return api_error(msg, 400)

        bom = None
        if req.bom_id is not None:
            bom = db.session.get(BOM, req.bom_id)
            if not bom or bom.status != 'active':
                return api_error('所选 BOM 不存在或已停用', 400)

        if req.department_id is not None:
            dept = db.session.get(Department, req.department_id)
            if not dept or dept.status != 'active':
                return api_error('所选生产部门不存在或已停用', 400)

        try:
            wo_no = generate_order_no('WO')
            wo = WorkOrder(
                work_order_no=wo_no,
                source_type='manual',
                material_id=material.id,
                bom_id=bom.id if bom else None,
                planned_quantity=round(float(req.planned_quantity), 4),
                issue_warehouse_id=issue_wh.id,
                receipt_warehouse_id=receipt_wh.id,
                department_id=req.department_id,
                planned_start_date=start_d,
                planned_end_date=end_d,
                status='draft',
                operator_id=current_user.id,
                remark=(req.remark or '').strip()[:500] or None,
            )
            db.session.add(wo)
            db.session.flush()
            log_operation('新建生产工单', f'新建工单 {wo_no}（{material.code} × {wo.planned_quantity}）', 'work_order', wo.id)
            log_audit(
                'create', 'work_order', wo.id, target_name=wo_no,
                new_data={'work_order_no': wo_no, 'material_id': material.id, 'planned_quantity': wo.planned_quantity},
            )
            db.session.commit()
            return jsonify({
                'status': 'success',
                'msg': f'已创建生产工单草稿 {wo_no}',
                'id': wo.id,
                'work_order_no': wo_no,
                'redirect_url': url_for('work_order_detail', id=wo.id),
            })
        except Exception as exc:
            db.session.rollback()
            return api_error(f'保存生产工单失败: {exc}', 500)

    @app.route('/work_order/<int:id>')
    @require_role('warehouse', 'production', 'finance')
    @login_required
    def work_order_detail(id):
        from sqlalchemy.orm import joinedload
        from app import (BOM, Department, InOrder, Material, ProductionRequisition,
                         Warehouse, WorkOrder, WorkOrderMaterial, get_active_warehouses)

        wo = WorkOrder.query.options(
            joinedload(WorkOrder.material).joinedload(Material.unit),
            joinedload(WorkOrder.bom),
            joinedload(WorkOrder.source_sales_order),
            joinedload(WorkOrder.issue_warehouse),
            joinedload(WorkOrder.receipt_warehouse),
            joinedload(WorkOrder.department),
            joinedload(WorkOrder.operator),
            joinedload(WorkOrder.materials).joinedload(WorkOrderMaterial.material).joinedload(Material.unit),
            joinedload(WorkOrder.materials).joinedload(WorkOrderMaterial.unit),
        ).get_or_404(id)

        bom_warning = ''
        if wo.status == 'draft':
            preview_lines = []
            if wo.bom_id:
                bom_nodes, _ = _load_active_bom_nodes()
                snap = build_work_order_material_snapshot(wo.bom_id, bom_nodes, wo.planned_quantity)
                if snap['cycle_detected']:
                    bom_warning = '当前关联 BOM 存在循环依赖，下达前请先修正 BOM 结构。'
                elif snap['max_depth_reached']:
                    bom_warning = 'BOM 展开已达到最大层级（8 层），请核对深层子件结构。'
                preview_lines = [
                    {
                        'material_id': r['material_id'],
                        'material_code': r['material_code'],
                        'material_name': r['material_name'],
                        'spec': r['spec'],
                        'unit': r['unit'],
                        'per_unit_qty': r['per_unit_qty'],
                        'scrap_rate': r['scrap_rate'],
                        'planned_qty': r['planned_qty'],
                        'issued_qty': 0.0,
                        'returned_qty': 0.0,
                    }
                    for r in snap['lines']
                ]
            raw_lines = preview_lines
        else:
            raw_lines = []
            for line in (wo.materials or ()):
                mat = line.material
                unit_name = line.unit.name if line.unit else (mat.unit.name if mat and mat.unit else '')
                raw_lines.append({
                    'id': line.id,
                    'material_id': line.material_id,
                    'material_code': mat.code if mat else '',
                    'material_name': mat.name if mat else '',
                    'spec': mat.spec if mat else '',
                    'unit': unit_name,
                    'per_unit_qty': float(line.per_unit_qty or 0),
                    'scrap_rate': float(line.scrap_rate or 0),
                    'planned_qty': float(line.planned_qty or 0),
                    'issued_qty': float(line.issued_qty or 0),
                    'returned_qty': float(line.returned_qty or 0),
                })

        progress = compute_work_order_progress(
            wo.planned_quantity,
            wo.completed_quantity,
            raw_lines,
            planned_end_date=wo.planned_end_date,
            today=date.today(),
            status=wo.status,
        )
        linked_requisitions = ProductionRequisition.query.filter_by(
            work_order_id=wo.id
        ).order_by(ProductionRequisition.id.desc()).all()
        linked_in_orders = InOrder.query.filter_by(
            source_work_order_id=wo.id
        ).order_by(InOrder.id.desc()).all()
        boms = BOM.query.filter(BOM.status == 'active').order_by(BOM.bom_no.asc()).all()
        warehouses = get_active_warehouses()
        departments = Department.query.filter(Department.status == 'active').order_by(Department.name.asc()).all()
        has_linked = bool(linked_requisitions or linked_in_orders)

        return render_template(
            'work_order_detail.html',
            order=wo,
            progress=progress,
            material_lines=progress['lines'],
            bom_warning=bom_warning,
            linked_requisitions=linked_requisitions,
            linked_in_orders=linked_in_orders,
            has_linked_docs=has_linked,
            boms=boms,
            warehouses=warehouses,
            departments=departments,
            status_label=work_order_status_label,
            source_label=WORK_ORDER_SOURCE_LABELS.get(wo.source_type or 'manual', wo.source_type or ''),
        )

    @app.route('/work_order/<int:id>/update', methods=['POST'])
    @require_role('warehouse', 'production')
    @login_required
    def work_order_update(id):
        from pydantic import ValidationError
        from app import BOM, Department, Warehouse, WorkOrder, api_error, log_audit, log_operation

        wo = WorkOrder.query.get_or_404(id)
        if wo.status != 'draft':
            return api_error('仅草稿状态的生产工单允许修改', 400)

        raw_payload = request.get_json(silent=True)
        if raw_payload is None:
            raw_payload = request.form.to_dict()
        raw_payload = {**raw_payload, 'material_id': wo.material_id}
        try:
            req = WorkOrderSaveRequest.model_validate(raw_payload)
        except ValidationError as exc:
            return api_error(f'参数校验失败: {exc.errors()[0].get("msg", "参数无效")}', 400)

        issue_wh = db.session.get(Warehouse, req.issue_warehouse_id)
        receipt_wh = db.session.get(Warehouse, req.receipt_warehouse_id)
        try:
            start_d = _parse_optional_date(req.planned_start_date, '计划开工日期')
            end_d = _parse_optional_date(req.planned_end_date, '计划完工日期')
        except ValueError as exc:
            return api_error(str(exc), 400)

        ok, msg = validate_work_order_draft_input(
            wo.material.status if wo.material else 'inactive',
            req.planned_quantity,
            bool(issue_wh and issue_wh.status == 'active'),
            bool(receipt_wh and receipt_wh.status == 'active'),
            planned_start_date=start_d,
            planned_end_date=end_d,
        )
        if not ok:
            return api_error(msg, 400)

        if req.bom_id is not None:
            bom = db.session.get(BOM, req.bom_id)
            if not bom or bom.status != 'active':
                return api_error('所选 BOM 不存在或已停用', 400)
        if req.department_id is not None:
            dept = db.session.get(Department, req.department_id)
            if not dept or dept.status != 'active':
                return api_error('所选生产部门不存在或已停用', 400)

        old_data = {
            'planned_quantity': wo.planned_quantity,
            'bom_id': wo.bom_id,
            'issue_warehouse_id': wo.issue_warehouse_id,
            'receipt_warehouse_id': wo.receipt_warehouse_id,
        }
        wo.bom_id = req.bom_id
        wo.planned_quantity = round(float(req.planned_quantity), 4)
        wo.issue_warehouse_id = issue_wh.id
        wo.receipt_warehouse_id = receipt_wh.id
        wo.department_id = req.department_id
        wo.planned_start_date = start_d
        wo.planned_end_date = end_d
        wo.remark = (req.remark or '').strip()[:500] or None

        log_operation('修改生产工单', f'修改工单 {wo.work_order_no}', 'work_order', wo.id)
        log_audit(
            'update', 'work_order', wo.id, target_name=wo.work_order_no,
            old_data=old_data,
            new_data={
                'planned_quantity': wo.planned_quantity,
                'bom_id': wo.bom_id,
                'issue_warehouse_id': wo.issue_warehouse_id,
                'receipt_warehouse_id': wo.receipt_warehouse_id,
            },
        )
        db.session.commit()
        return jsonify({'status': 'success', 'msg': f'已保存生产工单 {wo.work_order_no}'})

    @app.route('/work_order/<int:id>/release', methods=['POST'])
    @require_role('warehouse', 'production')
    @login_required
    def work_order_release(id):
        from pydantic import ValidationError
        from app import WorkOrder, WorkOrderMaterial, api_error, log_audit, log_operation

        try:
            WorkOrderActionRequest.model_validate(request.get_json(silent=True) or {})
        except ValidationError as exc:
            return api_error(f'参数无效: {exc.errors()[0].get("msg", "")}', 400)

        wo = WorkOrder.query.get_or_404(id)
        ok, next_status, msg = can_transition_work_order(wo.status, 'release')
        if not ok:
            return api_error(msg, 400)

        ok_input, msg_input = validate_work_order_draft_input(
            wo.material.status if wo.material else 'inactive',
            wo.planned_quantity,
            bool(wo.issue_warehouse and wo.issue_warehouse.status == 'active'),
            bool(wo.receipt_warehouse and wo.receipt_warehouse.status == 'active'),
            planned_start_date=wo.planned_start_date,
            planned_end_date=wo.planned_end_date,
        )
        if not ok_input:
            return api_error(msg_input, 400)

        snapshot_rows = []
        if wo.bom_id:
            if not wo.bom or wo.bom.status != 'active':
                return api_error('所选 BOM 已停用，请先更换有效 BOM 后下达', 400)
            bom_nodes, _ = _load_active_bom_nodes()
            snap = build_work_order_material_snapshot(wo.bom_id, bom_nodes, wo.planned_quantity)
            if snap['cycle_detected']:
                return api_error('所选 BOM 存在循环依赖，禁止下达工单', 400)
            snapshot_rows = snap['lines']

        wo.materials.clear()
        for row in snapshot_rows:
            if not row.get('material_id'):
                continue
            wo.materials.append(WorkOrderMaterial(
                material_id=row['material_id'],
                unit_id=row.get('unit_id'),
                per_unit_qty=row['per_unit_qty'],
                scrap_rate=row['scrap_rate'],
                planned_qty=row['planned_qty'],
                issued_qty=0.0,
                returned_qty=0.0,
            ))
        wo.status = next_status
        log_operation('下达生产工单', f'下达工单 {wo.work_order_no}（冻结用料 {len(wo.materials)} 行）', 'work_order', wo.id)
        log_audit(
            'release', 'work_order', wo.id, target_name=wo.work_order_no,
            old_data={'status': 'draft'}, new_data={'status': 'released', 'material_rows': len(wo.materials)},
        )
        db.session.commit()
        return jsonify({'status': 'success', 'msg': f'工单 {wo.work_order_no} 已下达，共锁定 {len(wo.materials)} 项用料需求'})

    @app.route('/work_order/<int:id>/unrelease', methods=['POST'])
    @require_role('warehouse', 'production')
    @login_required
    def work_order_unrelease(id):
        from pydantic import ValidationError
        from app import WorkOrder, api_error, log_audit, log_operation

        try:
            WorkOrderActionRequest.model_validate(request.get_json(silent=True) or {})
        except ValidationError as exc:
            return api_error(f'参数无效: {exc.errors()[0].get("msg", "")}', 400)

        wo = WorkOrder.query.get_or_404(id)
        has_linked = _work_order_has_linked_docs(wo.id)
        ok, next_status, msg = can_transition_work_order(wo.status, 'unrelease', has_linked_docs=has_linked)
        if not ok:
            return api_error(msg, 400)

        wo.materials.clear()
        wo.status = next_status
        log_operation('反下达生产工单', f'撤回下达 {wo.work_order_no}', 'work_order', wo.id)
        log_audit('unrelease', 'work_order', wo.id, target_name=wo.work_order_no, old_data={'status': 'released'}, new_data={'status': 'draft'})
        db.session.commit()
        return jsonify({'status': 'success', 'msg': f'工单 {wo.work_order_no} 已撤回至草稿'})

    @app.route('/work_order/<int:id>/close', methods=['POST'])
    @require_role('warehouse', 'production')
    @login_required
    def work_order_close(id):
        from pydantic import ValidationError
        from app import WorkOrder, api_error, log_audit, log_operation

        try:
            req = WorkOrderActionRequest.model_validate(request.get_json(silent=True) or request.form.to_dict() or {})
        except ValidationError as exc:
            return api_error(f'参数无效: {exc.errors()[0].get("msg", "")}', 400)

        wo = WorkOrder.query.get_or_404(id)
        old_status = wo.status
        ok, next_status, msg = can_transition_work_order(
            wo.status,
            'close',
            completed_qty=wo.completed_quantity or 0.0,
            planned_qty=wo.planned_quantity or 0.0,
            close_reason=req.reason,
        )
        if not ok:
            return api_error(msg, 400)

        wo.status = next_status
        wo.close_reason = req.reason.strip() or None
        wo.actual_end_date = date.today()
        log_operation('结案生产工单', f'结案工单 {wo.work_order_no}', 'work_order', wo.id)
        log_audit(
            'close', 'work_order', wo.id, target_name=wo.work_order_no,
            old_data={'status': old_status}, new_data={'status': 'closed', 'close_reason': wo.close_reason},
            reason=wo.close_reason,
        )
        db.session.commit()
        return jsonify({'status': 'success', 'msg': f'工单 {wo.work_order_no} 已结案'})

    @app.route('/work_order/<int:id>/reopen', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def work_order_reopen(id):
        from pydantic import ValidationError
        from app import WorkOrder, api_error, log_audit, log_operation

        try:
            WorkOrderActionRequest.model_validate(request.get_json(silent=True) or {})
        except ValidationError as exc:
            return api_error(f'参数无效: {exc.errors()[0].get("msg", "")}', 400)

        wo = WorkOrder.query.get_or_404(id)
        has_linked = _work_order_has_linked_docs(wo.id)
        ok, next_status, msg = can_transition_work_order(
            wo.status,
            'reopen',
            has_linked_docs=has_linked,
            completed_qty=wo.completed_quantity or 0.0,
            planned_qty=wo.planned_quantity or 0.0,
        )
        if not ok:
            return api_error(msg, 400)

        wo.status = next_status
        wo.close_reason = None
        if next_status != 'completed':
            wo.actual_end_date = None
        log_operation('反结案生产工单', f'反结案工单 {wo.work_order_no} -> {next_status}', 'work_order', wo.id)
        log_audit('reopen', 'work_order', wo.id, target_name=wo.work_order_no, old_data={'status': 'closed'}, new_data={'status': next_status})
        db.session.commit()
        return jsonify({'status': 'success', 'msg': f'工单 {wo.work_order_no} 已反结案'})

    @app.route('/work_order/<int:id>/delete', methods=['POST'])
    @require_role('warehouse', 'production')
    @login_required
    def work_order_delete(id):
        from pydantic import ValidationError
        from app import WorkOrder, api_error, log_audit, log_operation

        try:
            WorkOrderActionRequest.model_validate(request.get_json(silent=True) or {})
        except ValidationError as exc:
            return api_error(f'参数无效: {exc.errors()[0].get("msg", "")}', 400)

        wo = WorkOrder.query.get_or_404(id)
        has_linked = _work_order_has_linked_docs(wo.id)
        ok, _, msg = can_transition_work_order(wo.status, 'delete', has_linked_docs=has_linked)
        if not ok:
            return api_error(msg, 400)

        wo_no = wo.work_order_no
        log_operation('删除生产工单草稿', f'删除工单草稿 {wo_no}', 'work_order', wo.id)
        log_audit('delete', 'work_order', wo.id, target_name=wo_no, old_data={'status': 'draft'})
        db.session.delete(wo)
        db.session.commit()
        return jsonify({'status': 'success', 'msg': f'已删除生产工单草稿 {wo_no}'})

    @app.route('/sales/<int:id>/create_work_order', methods=['POST'])
    @require_role('warehouse', 'production', 'sales')
    @login_required
    def create_work_order_from_sales(id):
        from pydantic import ValidationError
        from sqlalchemy.orm import joinedload
        from app import (BOM, Department, Material, SalesOrder, SalesOrderItem, Warehouse,
                         WorkOrder, api_error, generate_order_no, get_default_warehouse,
                         log_audit, log_operation)

        raw_payload = request.get_json(silent=True) or {}
        try:
            req = SalesCreateWorkOrderRequest.model_validate(raw_payload)
        except ValidationError as exc:
            return api_error(f'参数校验失败: {exc.errors()[0].get("msg", "参数无效")}', 400)

        order = SalesOrder.query.options(
            joinedload(SalesOrder.items).joinedload(SalesOrderItem.material).joinedload(Material.unit),
        ).get_or_404(id)
        if order.status != 'confirmed' or order.shipment_status in ('shipped', 'closed'):
            return api_error('仅已确认且尚有未发货余量的销售订单可下推生产工单', 400)

        # 解析默认发料/入库仓（优先请求参数 → 销售订单仓库 → 系统默认启用仓）
        fallback_wh = get_default_warehouse()
        order_wh = db.session.get(Warehouse, order.warehouse_id) if order.warehouse_id else None
        if order_wh and order_wh.status != 'active':
            order_wh = None
        issue_wh = db.session.get(Warehouse, req.issue_warehouse_id) if req.issue_warehouse_id else (order_wh or fallback_wh)
        receipt_wh = db.session.get(Warehouse, req.receipt_warehouse_id) if req.receipt_warehouse_id else (order_wh or fallback_wh)
        if not issue_wh or issue_wh.status != 'active' or not receipt_wh or receipt_wh.status != 'active':
            return api_error('请先选择有效且启用的发料仓与入库仓', 400)

        try:
            start_d = _parse_optional_date(req.planned_start_date, '计划开工日期')
            end_d = _parse_optional_date(req.planned_end_date, '计划完工日期') or order.delivery_date
        except ValueError as exc:
            return api_error(str(exc), 400)

        if req.department_id is not None:
            dept = db.session.get(Department, req.department_id)
            if not dept or dept.status != 'active':
                return api_error('所选生产部门不存在或已停用', 400)

        # 汇总该销售订单已生成但未删除的生产工单数量（排除已按短缺结案的余差可只算 planned_quantity，防止超推）
        existing_wos = WorkOrder.query.filter(
            WorkOrder.source_sales_order_id == order.id,
            WorkOrder.source_sales_order_item_id.isnot(None),
        ).all()
        existing_by_item = {}
        for wo in existing_wos:
            effective_qty = float(wo.completed_quantity or 0) if wo.status == 'closed' else float(wo.planned_quantity or 0)
            existing_by_item[wo.source_sales_order_item_id] = existing_by_item.get(wo.source_sales_order_item_id, 0.0) + effective_qty

        _, active_bom_by_code = _load_active_bom_nodes()
        line_dicts = [
            {
                'id': item.id,
                'material_id': item.material_id,
                'material_code': item.material.code if item.material else '',
                'material_name': item.material.name if item.material else '',
                'spec': item.material.spec if item.material else '',
                'unit': item.material.unit.name if item.material and item.material.unit else '',
                'quantity': float(item.quantity or 0),
                'shipped_quantity': float(item.shipped_quantity or 0),
            }
            for item in (order.items or ())
        ]
        pushable_rows = compute_sales_order_pushable_wo_lines(line_dicts, existing_by_item, active_bom_by_code)
        pushable_map = {r['sales_order_item_id']: r for r in pushable_rows}
        so_item_map = {it.id: it for it in (order.items or ())}

        to_create = []
        if req.items:
            seen_ids = set()
            for req_it in req.items:
                if req_it.sales_order_item_id in seen_ids:
                    return api_error('存在重复的销售订单明细行', 400)
                seen_ids.add(req_it.sales_order_item_id)
                info = pushable_map.get(req_it.sales_order_item_id)
                if not info:
                    return api_error('指定的销售订单明细行不存在', 400)
                if req_it.quantity > info['pushable_quantity'] + 1e-6:
                    return api_error(
                        f"物料 {info['material_code']} 下推数量({req_it.quantity})超过剩余可下推量({info['pushable_quantity']})",
                        400,
                    )
                bom_id = req_it.bom_id if req_it.bom_id is not None else info['default_bom_id']
                to_create.append((so_item_map[req_it.sales_order_item_id], req_it.quantity, bom_id))
        else:
            for info in pushable_rows:
                if info['pushable_quantity'] > 1e-6:
                    to_create.append((so_item_map[info['sales_order_item_id']], info['pushable_quantity'], info['default_bom_id']))
            if not to_create:
                return api_error('当前销售订单无可下推生产工单的剩余数量', 400)

        created = []
        try:
            for so_item, qty, bom_id in to_create:
                mat = so_item.material
                ok_in, msg_in = validate_work_order_draft_input(
                    mat.status if mat else 'inactive',
                    qty,
                    True,
                    True,
                    planned_start_date=start_d,
                    planned_end_date=end_d,
                )
                if not ok_in:
                    return api_error(f"物料 {mat.code if mat else ''}: {msg_in}", 400)
                if bom_id is not None:
                    bom = db.session.get(BOM, bom_id)
                    if not bom or bom.status != 'active':
                        return api_error('所选 BOM 不存在或已停用', 400)
                wo_no = generate_order_no('WO')
                wo = WorkOrder(
                    work_order_no=wo_no,
                    source_type='sales_order',
                    source_sales_order_id=order.id,
                    source_sales_order_item_id=so_item.id,
                    material_id=so_item.material_id,
                    bom_id=bom_id,
                    planned_quantity=round(float(qty), 4),
                    issue_warehouse_id=issue_wh.id,
                    receipt_warehouse_id=receipt_wh.id,
                    department_id=req.department_id,
                    planned_start_date=start_d,
                    planned_end_date=end_d,
                    status='draft',
                    operator_id=current_user.id,
                    remark=(req.remark or f'来源销售订单 {order.order_no}')[:500],
                )
                db.session.add(wo)
                db.session.flush()
                created.append({'id': wo.id, 'work_order_no': wo_no, 'quantity': wo.planned_quantity})
                log_audit(
                    'push_work_order', 'work_order', wo.id, target_name=wo_no,
                    new_data={'source_sales_order_id': order.id, 'planned_quantity': wo.planned_quantity},
                )

            log_operation(
                '销售下推生产工单',
                f'销售订单 {order.order_no} 下推 {len(created)} 张生产工单草稿',
                'sales_order',
                order.id,
            )
            db.session.commit()
            return jsonify({
                'status': 'success',
                'msg': f'已生成 {len(created)} 张生产工单草稿',
                'work_orders': created,
                'redirect_url': url_for('work_order_detail', id=created[0]['id']) if len(created) == 1 else url_for('work_order_list', search=order.order_no),
            })
        except Exception as exc:
            db.session.rollback()
            return api_error(f'下推生产工单失败: {exc}', 500)
