#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 生产工单（WorkOrder / MO）域路由。
#
# 采用 register_work_order_routes(app) 注册模式，模块级仅导入稳定基础依赖。
# 注意：本文件顶部不使用多行 """docstring"""，以免影响 lint_wms_rules 行号检测。
from __future__ import annotations

import io
import math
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
    collect_child_work_order_candidates,
    compute_sales_order_pushable_wo_lines,
    compute_work_order_progress,
    compute_work_order_pushable_issue_lines,
    compute_work_order_pushable_return_lines,
    can_transition_work_order,
    validate_work_order_draft_input,
    validate_work_order_issue_request,
    work_order_status_label,
)
from utils import require_role
from services.web_document_idempotency import (
    stage_document_response,
    web_document_command_idempotent,
    web_document_idempotent,
)


class WorkOrderSaveRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    material_id: PositiveInt
    bom_id: PositiveInt | None = None
    parent_work_order_id: PositiveInt | None = None
    planned_quantity: float = Field(gt=0)
    issue_warehouse_id: PositiveInt
    receipt_warehouse_id: PositiveInt
    department_id: PositiveInt | None = None
    planned_start_date: str | None = None
    planned_end_date: str | None = None
    remark: str | None = Field(default=None, max_length=500)


class WorkOrderChildLine(BaseModel):
    model_config = ConfigDict(extra='ignore')
    material_id: PositiveInt
    quantity: float = Field(gt=0)
    bom_id: PositiveInt | None = None


class WorkOrderCreateChildRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    issue_warehouse_id: PositiveInt | None = None
    receipt_warehouse_id: PositiveInt | None = None
    remark: str = Field(default='', max_length=500)
    items: list[WorkOrderChildLine] = Field(default_factory=list)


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


class WorkOrderMaterialPushLine(BaseModel):
    model_config = ConfigDict(extra='ignore')
    material_id: PositiveInt
    quantity: float = Field(gt=0)


class WorkOrderPushRequisitionRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    requisition_kind: str = Field(default='standard', max_length=20)
    over_issue_reason: str = Field(default='', max_length=200)
    picker: str = Field(default='', max_length=50)
    remark: str = Field(default='', max_length=500)
    items: list[WorkOrderMaterialPushLine] = Field(default_factory=list)


class WorkOrderPushReturnRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    remark: str = Field(default='', max_length=200)
    items: list[WorkOrderMaterialPushLine] = Field(default_factory=list)


class WorkOrderPushFinishedInRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    quantity: float | None = Field(default=None, gt=0)
    price: float | None = Field(default=None, ge=0)
    remark: str = Field(default='', max_length=200)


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
        if pcode:
            info = active_bom_by_code.setdefault(pcode, {'options': []})
            info['options'].append({'id': b.id, 'bom_no': b.bom_no, 'version': b.version})
            info['id'] = b.id if len(info['options']) == 1 else None
            info['bom_no'] = b.bom_no if info['id'] else None
        if b.parent_bom_id and pcode:
            pair = (b.parent_bom_id, pcode)
            children_by_parent_code[pair] = None if pair in children_by_parent_code else b.id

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
    from app import InOrder, ProductionRequisition, WorkOrder
    return (
        ProductionRequisition.query.filter_by(work_order_id=wo_id).first() is not None
        or InOrder.query.filter_by(source_work_order_id=wo_id).first() is not None
        or WorkOrder.query.filter_by(parent_work_order_id=wo_id).first() is not None
    )


class _SlicePagination:
    """轻量列表分页适配器，兼容 _list_macros.pager 宏。"""

    def __init__(self, page, per_page, total):
        self.total = int(total or 0)
        self.per_page = int(per_page or 20)
        self.pages = max(1, int(math.ceil(self.total / self.per_page))) if self.total > 0 else 1
        self.page = max(1, min(int(page or 1), self.pages))
        self.has_prev = self.page > 1
        self.has_next = self.page < self.pages
        self.prev_num = self.page - 1 if self.has_prev else None
        self.next_num = self.page + 1 if self.has_next else None

    # no-test:reason=轻量分页适配器内部方法，能力由 work_order_list 分页测试覆盖
    def iter_pages(self, left_edge=1, right_edge=1, left_current=2, right_current=2):
        last = 0
        for num in range(1, self.pages + 1):
            if (
                num <= left_edge
                or (self.page - left_current <= num <= self.page + right_current)
                or num > self.pages - right_edge
            ):
                if last + 1 != num:
                    yield None
                yield num
                last = num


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
        joinedload(WorkOrder.parent_work_order),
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
                    SalesOrder.contract_no.like(like_pat),
                    SalesOrder.project_name.like(like_pat),
                )
            )
        )

    orders = query.order_by(WorkOrder.id.desc()).all()
    today = date.today()
    from services.project_bom_supply import _contract_material_lines
    contract_lines = {}
    rows = []
    for wo in orders:
        if args.get('zero_issue') == '1':
            from services.work_order_sync import work_order_net_materials

            if not (wo.completed_quantity or wo.status == 'completed'):
                continue
            if any(value > 1e-6 for value in work_order_net_materials(wo.id).values()):
                continue
        mat_lines = [
            {
                'material_id': line.material_id,
                'unit_id': line.unit_id,
                'planned_qty': line.planned_qty,
                'issued_qty': line.issued_qty,
                'returned_qty': line.returned_qty,
            }
            for line in (wo.materials or ())
        ]
        prog = compute_work_order_progress(
            wo.planned_quantity,
            wo.completed_quantity,
            _contract_material_lines(wo, mat_lines, contract_lines),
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
        'zero_issue': '1' if args.get('zero_issue') == '1' else '',
    }


# no-test:reason=路由注册辅助函数，能力由 work_order_* 各路由测试覆盖
def register_work_order_routes(app):
    @app.route('/work_order')
    @require_role('warehouse', 'production', 'finance', 'sales')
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
        page = max(1, request.args.get('page', 1, type=int))
        per_page = request.args.get('per_page', 20, type=int)
        if per_page not in (20, 50, 100, 200):
            per_page = 20
        pagination = _SlicePagination(page, per_page, len(rows))
        start_idx = (pagination.page - 1) * pagination.per_page
        paged_rows = rows[start_idx:start_idx + pagination.per_page]
        return render_template(
            'work_order_list.html',
            rows=paged_rows,
            pagination=pagination,
            per_page=per_page,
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
        from services.document_contracts import document_terms
        ws.append([
            '工单号', '来源类型', '来源销售订单', '母工单号', '物料编码', '物料名称', '规格型号',
            '单位', 'BOM编号', '计划数量', '已完工数量', '待完工数量', '完工率(%)',
            '发料齐套率(%)', '发料仓库', '入库仓库', '生产部门',
            '计划开工日期', '计划完工日期', '是否逾期', '状态', '备注', '合同编号', '工程名称',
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
                _excel_safe_text(wo.parent_work_order.work_order_no if wo.parent_work_order else ''),
                _excel_safe_text(mat.code if mat else ''),
                _excel_safe_text(mat.name if mat else ''),
                _excel_safe_text(mat.spec if mat else ''),
                _excel_safe_text(unit_name),
                _excel_safe_text(wo.bom.bom_no if wo.bom else ''),
                prog['planned_quantity'],
                prog['completed_quantity'],
                prog['remaining_quantity'],
                prog['completion_rate'],
                prog['kit_rate'],
                _excel_safe_text(wo.issue_warehouse.name if wo.issue_warehouse else ''),
                _excel_safe_text(wo.receipt_warehouse.name if wo.receipt_warehouse else ''),
                _excel_safe_text(wo.department.name if wo.department else ''),
                wo.planned_start_date.strftime('%Y-%m-%d') if wo.planned_start_date else '',
                wo.planned_end_date.strftime('%Y-%m-%d') if wo.planned_end_date else '',
                '是' if prog['is_overdue'] else '否',
                work_order_status_label(wo.status),
                _excel_safe_text(wo.remark or ''), *map(_excel_safe_text, document_terms(wo)),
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
        from app import BOM, Department, get_active_warehouses, get_default_warehouse

        boms = BOM.query.filter(BOM.status == 'active').order_by(BOM.bom_no.asc()).all()
        warehouses = get_active_warehouses()
        default_wh = get_default_warehouse()
        departments = Department.query.filter(Department.status == 'active').order_by(Department.name.asc()).all()
        return render_template(
            'work_order_add.html',
            boms=boms,
            warehouses=warehouses,
            default_warehouse=default_wh,
            departments=departments,
        )

    @app.route('/work_order/add', methods=['POST'])
    @require_role('warehouse', 'production')
    @login_required
    @web_document_idempotent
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
            if (bom.product_code or '').strip() != (material.code or '').strip():
                return api_error('所选 BOM 的成品编码与工单成品物料不一致，请重新选择', 400)

        if req.department_id is not None:
            dept = db.session.get(Department, req.department_id)
            if not dept or dept.status != 'active':
                return api_error('所选生产部门不存在或已停用', 400)

        parent_wo = None
        if req.parent_work_order_id is not None:
            parent_wo = db.session.get(WorkOrder, req.parent_work_order_id)
            if not parent_wo:
                return api_error('指定的母工单不存在', 400)

        try:
            wo_no = generate_order_no('WO')
            from services.device_quantities import check_device_quantity
            try:
                check_device_quantity(material, req.planned_quantity)
            except ValueError as error:
                db.session.rollback()
                return api_error(str(error), 400)
            wo = WorkOrder(
                work_order_no=wo_no,
                source_type='parent_wo' if parent_wo else 'manual',
                parent_work_order_id=parent_wo.id if parent_wo else None,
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
            log_operation('新建生产工单', f'新建工单 {wo_no}（{material.code} × {wo.planned_quantity}）', 'work_order', wo.id, commit=False)
            log_audit(
                'create', 'work_order', wo.id, target_name=wo_no,
                new_data={'work_order_no': wo_no, 'material_id': material.id, 'planned_quantity': wo.planned_quantity},
                commit=False,
            )
            resp_payload = {
                'status': 'success',
                'msg': f'已创建生产工单草稿 {wo_no}',
                'id': wo.id,
                'work_order_no': wo_no,
                'redirect_url': url_for('work_order_detail', id=wo.id),
            }
            stage_document_response(resp_payload)
            db.session.commit()
            return jsonify(resp_payload)
        except Exception as exc:
            db.session.rollback()
            return api_error(f'保存生产工单失败: {exc}', 500)

    @app.route('/work_order/<int:id>')
    @require_role('warehouse', 'production', 'finance', 'sales')
    @login_required
    def work_order_detail(id):
        from sqlalchemy.orm import joinedload, selectinload
        from app import (BOM, Department, InOrder, Material, ProductionRequisition,
                         Warehouse, WorkOrder, WorkOrderMaterial, get_active_warehouses)

        wo = WorkOrder.query.options(
            joinedload(WorkOrder.material).joinedload(Material.unit),
            joinedload(WorkOrder.bom),
            joinedload(WorkOrder.source_sales_order),
            joinedload(WorkOrder.parent_work_order),
            selectinload(WorkOrder.child_work_orders).joinedload(WorkOrder.material).joinedload(Material.unit),
            joinedload(WorkOrder.issue_warehouse),
            joinedload(WorkOrder.receipt_warehouse),
            joinedload(WorkOrder.department),
            joinedload(WorkOrder.operator),
            joinedload(WorkOrder.materials).joinedload(WorkOrderMaterial.material).joinedload(Material.unit),
            joinedload(WorkOrder.materials).joinedload(WorkOrderMaterial.unit),
        ).get_or_404(id)

        bom_nodes = None
        bom_warning = ''
        if wo.status == 'draft':
            preview_lines = []
            if wo.bom_id:
                bom_nodes, _ = _load_active_bom_nodes()
                snap = build_work_order_material_snapshot(wo.bom_id, bom_nodes, wo.planned_quantity)
                if snap.get('ambiguous_codes'):
                    bom_warning = '下列子件有多份启用 BOM，请在基础资料中明确对应关系：' + '、'.join(snap['ambiguous_codes'])
                elif snap['cycle_detected']:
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

        from services.project_bom_supply import _contract_material_lines
        raw_lines = _contract_material_lines(wo, raw_lines)
        progress = compute_work_order_progress(
            wo.planned_quantity,
            wo.completed_quantity,
            raw_lines,
            planned_end_date=wo.planned_end_date,
            today=date.today(),
            status=wo.status,
        )
        from models.documents import ProjectBOMRevision
        from services.project_bom_supply import _contract_revision, _project_issue_source, project_work_order_contract

        project = _contract_revision(wo)
        requisitions = ProductionRequisition.query
        if project:
            requisitions = requisitions.outerjoin(
                ProjectBOMRevision, ProductionRequisition.project_bom_revision_id == ProjectBOMRevision.id,
            ).filter(_project_issue_source(project.contract_id, wo.id))
        else:
            requisitions = requisitions.filter_by(work_order_id=wo.id)
        linked_requisitions = requisitions.order_by(ProductionRequisition.id.desc()).all()
        linked_in_orders = InOrder.query.filter_by(
            source_work_order_id=wo.id
        ).order_by(InOrder.id.desc()).all()
        pending_req_qty_by_mat = {}
        pending_req_count = 0
        for req_doc in linked_requisitions:
            if req_doc.status != 'pending':
                continue
            pending_req_count += 1
            for req_it in (req_doc.items or ()):
                if req_it.material_id:
                    pending_req_qty_by_mat[req_it.material_id] = round(
                        pending_req_qty_by_mat.get(req_it.material_id, 0.0) + float(req_it.quantity or 0),
                        4,
                    )
        pending_return_qty_by_mat = {}
        pending_fg_qty = 0.0
        for indoc in linked_in_orders:
            if indoc.status != 'pending':
                continue
            kind = (indoc.work_order_in_kind or '').strip()
            if kind == 'production_return':
                for in_it in (indoc.items or ()):
                    if in_it.material_id:
                        pending_return_qty_by_mat[in_it.material_id] = round(
                            pending_return_qty_by_mat.get(in_it.material_id, 0.0) + float(in_it.quantity or 0),
                            4,
                        )
            elif kind == 'finished_goods' or (not kind and indoc.business_type == '产品入库'):
                for in_it in (indoc.items or ()):
                    if in_it.material_id == wo.material_id:
                        pending_fg_qty = round(pending_fg_qty + float(in_it.quantity or 0), 4)

        pushable_issue_lines = compute_work_order_pushable_issue_lines(
            progress['lines'], pending_req_qty_by_mat, supplement=False,
        )
        supplement_issue_lines = compute_work_order_pushable_issue_lines(
            progress['lines'], pending_req_qty_by_mat, supplement=True,
        )
        pushable_return_lines = compute_work_order_pushable_return_lines(
            progress['lines'], pending_return_qty_by_mat,
        )
        default_finished_qty = round(max(0.0, float(wo.planned_quantity or 0) - float(wo.completed_quantity or 0) - pending_fg_qty), 4)

        wo_mat_code = (wo.material.code or '').strip() if wo.material else ''
        if wo_mat_code:
            boms = (
                BOM.query.filter(
                    db.or_(
                        db.and_(BOM.status == 'active', BOM.product_code == wo_mat_code),
                        BOM.id == wo.bom_id,
                    )
                )
                .order_by(BOM.bom_no.asc())
                .all()
            )
        else:
            boms = BOM.query.filter(BOM.status == 'active').order_by(BOM.bom_no.asc()).all()
        warehouses = get_active_warehouses()
        departments = Department.query.filter(Department.status == 'active').order_by(Department.name.asc()).all()
        child_work_orders = sorted(list(wo.child_work_orders or ()), key=lambda c: c.id, reverse=True)
        has_linked = bool(linked_requisitions or linked_in_orders or child_work_orders)

        child_wo_candidates = []
        if wo.status in ('released', 'in_progress') and wo.bom_id:
            if bom_nodes is None:
                bom_nodes, _ = _load_active_bom_nodes()
            existing_child_qty = {}
            for cw in child_work_orders:
                qty_used = float(cw.completed_quantity or 0) if cw.status == 'closed' else float(cw.planned_quantity or 0)
                existing_child_qty[cw.material_id] = existing_child_qty.get(cw.material_id, 0.0) + qty_used
            child_wo_candidates = collect_child_work_order_candidates(
                wo.bom_id,
                bom_nodes,
                wo.planned_quantity,
                existing_child_qty,
            )

        return render_template(
            'work_order_detail.html',
            order=wo,
            project_contract_id=project.contract_id if project else None,
            bom_contract_id=project_work_order_contract(wo),
            progress=progress,
            material_lines=progress['lines'],
            bom_warning=bom_warning,
            linked_requisitions=linked_requisitions,
            linked_in_orders=linked_in_orders,
            child_work_orders=child_work_orders,
            child_wo_candidates=child_wo_candidates,
            has_linked_docs=has_linked,
            pushable_issue_lines=pushable_issue_lines,
            supplement_issue_lines=supplement_issue_lines,
            pushable_return_lines=pushable_return_lines,
            pending_req_count=pending_req_count,
            pending_fg_qty=pending_fg_qty,
            default_finished_qty=default_finished_qty,
            boms=boms,
            warehouses=warehouses,
            departments=departments,
            status_label=work_order_status_label,
            source_label=WORK_ORDER_SOURCE_LABELS.get(wo.source_type or 'manual', wo.source_type or ''),
        )

    @app.route('/work_order/<int:id>/print')
    @require_role('warehouse', 'production', 'finance', 'sales')
    @login_required
    def work_order_print(id):
        from sqlalchemy.orm import joinedload
        from app import (
            Material,
            WorkOrder,
            WorkOrderMaterial,
            _fmt_date,
            _render_generic_document_print,
        )

        wo = WorkOrder.query.options(
            joinedload(WorkOrder.material).joinedload(Material.unit),
            joinedload(WorkOrder.bom),
            joinedload(WorkOrder.source_sales_order),
            joinedload(WorkOrder.parent_work_order),
            joinedload(WorkOrder.issue_warehouse),
            joinedload(WorkOrder.receipt_warehouse),
            joinedload(WorkOrder.department),
            joinedload(WorkOrder.operator),
            joinedload(WorkOrder.materials).joinedload(WorkOrderMaterial.material).joinedload(Material.unit),
            joinedload(WorkOrder.materials).joinedload(WorkOrderMaterial.unit),
        ).get_or_404(id)

        if wo.status == 'draft' and wo.bom_id:
            bom_nodes, _ = _load_active_bom_nodes()
            snap = build_work_order_material_snapshot(wo.bom_id, bom_nodes, wo.planned_quantity)
            raw_lines = [
                {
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
        else:
            raw_lines = []
            for line in (wo.materials or ()):
                mat = line.material
                unit_name = line.unit.name if line.unit else (mat.unit.name if mat and mat.unit else '')
                raw_lines.append({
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

        from services.project_bom_supply import _contract_material_lines
        raw_lines = _contract_material_lines(wo, raw_lines)
        progress = compute_work_order_progress(
            wo.planned_quantity,
            wo.completed_quantity,
            raw_lines,
            planned_end_date=wo.planned_end_date,
            today=date.today(),
            status=wo.status,
        )
        print_rows = []
        distinct_units = set()
        for ln in progress['lines']:
            unit_txt = (ln.get('unit') or '').strip()
            if unit_txt:
                distinct_units.add(unit_txt)
            pending_or_over = (
                f'超领 {ln["over_issued_qty"]:.2f}' if ln['over_issued_qty'] > 0
                else f'{ln["remaining_to_issue"]:.2f}'
            )
            print_rows.append({
                'code': ln.get('material_code', ''),
                'name': ln.get('material_name', ''),
                'spec': ln.get('spec', ''),
                'unit': unit_txt,
                'per_unit_qty': ln.get('per_unit_qty') if not ln.get('project_version') else '工单总量',
                'scrap_pct': f"{(ln.get('scrap_rate', 0) or 0) * 100:.1f}%",
                'quantity': ln.get('planned_qty', 0),
                'issued_qty': ln.get('issued_qty', 0),
                'returned_qty': ln.get('returned_qty', 0),
                'net_issued_qty': ln.get('net_issued_qty', 0),
                'pending_or_over': pending_or_over,
            })

        source_text = WORK_ORDER_SOURCE_LABELS.get(wo.source_type or 'manual', wo.source_type or '')
        if wo.source_sales_order:
            source_text = f'{source_text}（{wo.source_sales_order.order_no}）'
        elif wo.parent_work_order:
            source_text = f'{source_text}（{wo.parent_work_order.work_order_no}）'

        remark_parts = [r for r in [(wo.remark or '').strip()] if r]
        if len(distinct_units) > 1:
            remark_parts.append('提示：用料明细含多种计量单位，数量合计仅作行参考，请按行核对。')

        fg = wo.material
        fg_unit = fg.unit.name if fg and fg.unit else ''
        fg_label = f'{fg.code if fg else "-"} {fg.name if fg else ""}'.strip()
        if fg and fg.spec:
            fg_label = f'{fg_label}（{fg.spec}）'

        from services.document_contracts import document_terms
        terms = document_terms(wo)
        return _render_generic_document_print({
            'title': '生产工单 / 领料对照单',
            'subtitle': 'MANUFACTURING WORK ORDER',
            'number_label': '工单号',
            'number': wo.work_order_no,
            'show_qrcode': True,
            'date_label': '计划完工',
            'date': _fmt_date(wo.planned_end_date) or _fmt_date(wo.created_at),
            'status': wo.status,
            'status_label': work_order_status_label(wo.status),
            'info': [
                ('合同编号', terms[0]), ('工程名称', terms[1]),
                ('生产成品', fg_label),
                ('计划/已完/待完', f'{progress["planned_quantity"]:g} / {progress["completed_quantity"]:g} / {progress["remaining_quantity"]:g} {fg_unit}'.strip()),
                ('来源', source_text),
                ('采用 BOM', wo.bom.bom_no if wo.bom else '未绑定 BOM'),
                ('发料仓 → 入库仓', f'{wo.issue_warehouse.name if wo.issue_warehouse else "-"} → {wo.receipt_warehouse.name if wo.receipt_warehouse else "-"}'),
                ('生产部门', wo.department.name if wo.department else '未指定'),
                ('计划开工', _fmt_date(wo.planned_start_date) or '-'),
                ('完工/齐套率', f'{progress["completion_rate"]}% / ' + (
                    f'{progress["kit_rate"]}%' if progress['kit_rate'] is not None else '未确定')),
                ('制单人', wo.operator.username if wo.operator else '-'),
            ],
            'remark': '；'.join(remark_parts),
            'columns': [
                ('code', '子件编码', ''),
                ('name', '子件名称', ''),
                ('spec', '规格', ''),
                ('unit', '单位', 'center'),
                ('per_unit_qty', '单套', 'right'),
                ('scrap_pct', '损耗', 'center'),
                ('quantity', '计划应领', 'right'),
                ('issued_qty', '已领', 'right'),
                ('returned_qty', '退料', 'right'),
                ('net_issued_qty', '净领', 'right'),
                ('pending_or_over', '待领/超领', 'right'),
            ],
            'rows': print_rows,
            'total_amount': None,
            'signatures': ['计划/制单', '生产领料', '仓库发料', '完工质检'],
        })

    @app.route('/work_order/<int:id>/create_child_work_order', methods=['POST'])
    @require_role('warehouse', 'production')
    @login_required
    @web_document_command_idempotent
    def create_child_work_order(id):
        from pydantic import ValidationError
        from sqlalchemy.orm import selectinload
        from app import (
            BOM,
            Material,
            Warehouse,
            WorkOrder,
            _acquire_order_write_lock,
            api_error,
            generate_order_no,
            log_audit,
            log_operation,
        )

        try:
            req_payload = WorkOrderCreateChildRequest.model_validate(request.get_json(silent=True) or {})
        except ValidationError as exc:
            return api_error(f'参数校验失败: {exc.errors()[0].get("msg", "参数无效")}', 400)

        wo = WorkOrder.query.options(
            selectinload(WorkOrder.child_work_orders),
        ).get_or_404(id)
        if wo.status not in ('released', 'in_progress'):
            return api_error('仅已下达或生产中的母工单允许下推半成品子工单', 400)
        if not wo.bom_id:
            return api_error('当前母工单未绑定 BOM，无可展开半成品子工单', 400)

        wo, locked = _acquire_order_write_lock(
            WorkOrder,
            id,
            ('released', 'in_progress'),
            [selectinload(WorkOrder.child_work_orders)],
        )
        if not locked:
            return api_error('工单状态已变化或正在被并发处理，请刷新后重试', 409)

        issue_wh = db.session.get(Warehouse, req_payload.issue_warehouse_id or wo.issue_warehouse_id)
        receipt_wh = db.session.get(Warehouse, req_payload.receipt_warehouse_id or wo.issue_warehouse_id)
        if not issue_wh or issue_wh.status != 'active' or not receipt_wh or receipt_wh.status != 'active':
            db.session.rollback()
            return api_error('子工单发料或入库仓库不存在或已停用', 400)

        bom_nodes, _ = _load_active_bom_nodes()
        existing_child_qty = {}
        for cw in (wo.child_work_orders or ()):
            qty_used = float(cw.completed_quantity or 0) if cw.status == 'closed' else float(cw.planned_quantity or 0)
            existing_child_qty[cw.material_id] = existing_child_qty.get(cw.material_id, 0.0) + qty_used

        candidates = collect_child_work_order_candidates(
            wo.bom_id,
            bom_nodes,
            wo.planned_quantity,
            existing_child_qty,
        )
        cand_map = {c['material_id']: c for c in candidates}
        if not cand_map:
            db.session.rollback()
            return api_error('母工单当前 BOM 一阶子件中不包含含子 BOM 的半成品', 400)

        to_create = []
        if req_payload.items:
            merged = {}
            bom_override = {}
            for row in req_payload.items:
                if row.material_id not in cand_map:
                    db.session.rollback()
                    return api_error('所选物料不属于当前母工单半成品候选列表', 400)
                merged[row.material_id] = round(merged.get(row.material_id, 0.0) + float(row.quantity), 4)
                if row.bom_id is not None:
                    bom_override[row.material_id] = row.bom_id
            for mid, qty in merged.items():
                cand = cand_map[mid]
                if qty > cand['pushable_qty'] + 1e-6:
                    db.session.rollback()
                    return api_error(
                        f"半成品 {cand['material_code']} 下推数量({qty:g})超过剩余可建子工单量({cand['pushable_qty']:g})",
                        400,
                    )
                to_create.append((mid, qty, bom_override.get(mid, cand['child_bom_id'])))
        else:
            for cand in candidates:
                if cand['pushable_qty'] > 1e-6:
                    to_create.append((cand['material_id'], cand['pushable_qty'], cand['child_bom_id']))
            if not to_create:
                db.session.rollback()
                return api_error('母工单半成品已全部生成子工单，无剩余可下推数量', 400)

        created = []
        try:
            for mid, qty, child_bom_id in to_create:
                mat = db.session.get(Material, mid)
                ok_in, msg_in = validate_work_order_draft_input(
                    mat.status if mat else 'inactive',
                    qty,
                    True,
                    True,
                    planned_start_date=wo.planned_start_date,
                    planned_end_date=wo.planned_end_date,
                )
                if not ok_in:
                    db.session.rollback()
                    return api_error(f"半成品 {mat.code if mat else mid}: {msg_in}", 400)
                if child_bom_id is not None:
                    cbom = db.session.get(BOM, child_bom_id)
                    if not cbom or cbom.status != 'active' or (mat and (cbom.product_code or '').strip() != (mat.code or '').strip()):
                        db.session.rollback()
                        return api_error('半成品关联 BOM 已停用或成品编码不匹配', 400)
                cwo_no = generate_order_no('WO')
                cwo = WorkOrder(
                    work_order_no=cwo_no,
                    source_type='parent_wo',
                    parent_work_order_id=wo.id,
                    material_id=mat.id,
                    bom_id=child_bom_id,
                    planned_quantity=round(float(qty), 4),
                    issue_warehouse_id=issue_wh.id,
                    receipt_warehouse_id=receipt_wh.id,
                    department_id=wo.department_id,
                    planned_start_date=wo.planned_start_date,
                    planned_end_date=wo.planned_end_date,
                    status='draft',
                    operator_id=current_user.id,
                    remark=((req_payload.remark or '').strip() or f'来源于母工单 {wo.work_order_no} 半成品子件')[:500],
                )
                db.session.add(cwo)
                db.session.flush()
                created.append({
                    'id': cwo.id,
                    'work_order_no': cwo_no,
                    'material_code': mat.code,
                    'quantity': cwo.planned_quantity,
                    'detail_url': url_for('work_order_detail', id=cwo.id),
                })

            log_operation(
                '母工单下推子工单',
                f'母工单 {wo.work_order_no} 生成 {len(created)} 张半成品子工单草稿',
                'work_order',
                wo.id,
                commit=False,
            )
            log_audit(
                'create_child_work_order',
                'work_order',
                wo.id,
                target_name=wo.work_order_no,
                new_data={'child_work_orders': [c['work_order_no'] for c in created]},
                commit=False,
            )
            resp_payload = {
                'status': 'success',
                'msg': f'已生成 {len(created)} 张半成品子工单草稿（{", ".join(c["work_order_no"] for c in created)}）',
                'child_work_orders': created,
            }
            stage_document_response(resp_payload)
            db.session.commit()
            return jsonify(resp_payload)
        except Exception as exc:
            db.session.rollback()
            return api_error(f'生成半成品子工单失败: {exc}', 500)

    @app.route('/work_order/<int:id>/update', methods=['POST'])
    @require_role('warehouse', 'production')
    @login_required
    def work_order_update(id):
        from pydantic import ValidationError
        from sqlalchemy.orm import joinedload
        from app import BOM, Department, SalesOrderItem, Warehouse, WorkOrder, _acquire_order_write_lock, api_error, log_audit, log_operation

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

        wo, locked = _acquire_order_write_lock(
            WorkOrder,
            id,
            'draft',
            [joinedload(WorkOrder.material)],
        )
        if not locked:
            return api_error('工单状态已变化或正在被并发处理，请刷新后重试', 409)

        issue_wh = db.session.get(Warehouse, req.issue_warehouse_id)
        receipt_wh = db.session.get(Warehouse, req.receipt_warehouse_id)
        try:
            start_d = _parse_optional_date(req.planned_start_date, '计划开工日期')
            end_d = _parse_optional_date(req.planned_end_date, '计划完工日期')
        except ValueError as exc:
            db.session.rollback()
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
            db.session.rollback()
            return api_error(msg, 400)

        if req.bom_id is not None:
            bom = db.session.get(BOM, req.bom_id)
            if not bom or bom.status != 'active':
                db.session.rollback()
                return api_error('所选 BOM 不存在或已停用', 400)
            wo_mat_code = (wo.material.code or '').strip() if wo.material else ''
            if wo_mat_code and (bom.product_code or '').strip() != wo_mat_code:
                db.session.rollback()
                return api_error('所选 BOM 的成品编码与工单成品物料不一致，请重新选择', 400)
        if req.department_id is not None:
            dept = db.session.get(Department, req.department_id)
            if not dept or dept.status != 'active':
                db.session.rollback()
                return api_error('所选生产部门不存在或已停用', 400)

        if getattr(wo, 'source_sales_order_item_id', None):
            so_item = db.session.get(SalesOrderItem, wo.source_sales_order_item_id)
            if so_item is not None:
                unshipped = max(0.0, float(so_item.quantity or 0) - float(so_item.shipped_quantity or 0))
                other_wos = WorkOrder.query.filter(
                    WorkOrder.source_sales_order_item_id == wo.source_sales_order_item_id,
                    WorkOrder.id != wo.id,
                ).all()
                other_used = sum(
                    float(w.completed_quantity or 0) if w.status == 'closed' else float(w.planned_quantity or 0)
                    for w in other_wos
                )
                max_pushable = round(max(0.0, unshipped - other_used), 4)
                if float(req.planned_quantity) > max_pushable + 1e-6:
                    db.session.rollback()
                    return api_error(
                        f'计划数量({req.planned_quantity})超过来源销售订单行剩余可下推量({max_pushable})',
                        400,
                    )

        old_data = {
            'planned_quantity': wo.planned_quantity,
            'bom_id': wo.bom_id,
            'issue_warehouse_id': wo.issue_warehouse_id,
            'receipt_warehouse_id': wo.receipt_warehouse_id,
        }
        wo.bom_id = req.bom_id
        from services.device_quantities import check_device_quantity
        try:
            check_device_quantity(wo.material, req.planned_quantity)
        except ValueError as error:
            db.session.rollback()
            return api_error(str(error), 400)
        wo.planned_quantity = round(float(req.planned_quantity), 4)
        wo.issue_warehouse_id = issue_wh.id
        wo.receipt_warehouse_id = receipt_wh.id
        wo.department_id = req.department_id
        wo.planned_start_date = start_d
        wo.planned_end_date = end_d
        wo.remark = (req.remark or '').strip()[:500] or None

        if wo.source_type == 'mrp':
            from services.mrp_reservations import _resize_push
            from decimal import Decimal
            try:
                _resize_push('work_order', wo.id, wo.work_order_no, {wo.material_id: Decimal(str(wo.planned_quantity))})
            except ValueError as exc:
                db.session.rollback()
                return api_error(str(exc))
        log_operation('修改生产工单', f'修改工单 {wo.work_order_no}', 'work_order', wo.id, commit=False)
        log_audit(
            'update', 'work_order', wo.id, target_name=wo.work_order_no,
            old_data=old_data,
            new_data={
                'planned_quantity': wo.planned_quantity,
                'bom_id': wo.bom_id,
                'issue_warehouse_id': wo.issue_warehouse_id,
                'receipt_warehouse_id': wo.receipt_warehouse_id,
            },
            commit=False,
        )
        db.session.commit()
        return jsonify({'status': 'success', 'msg': f'已保存生产工单 {wo.work_order_no}'})

    @app.route('/work_order/<int:id>/release', methods=['POST'])
    @require_role('warehouse', 'production')
    @login_required
    def work_order_release(id):
        from pydantic import ValidationError
        from sqlalchemy.orm import joinedload, selectinload
        from app import WorkOrder, WorkOrderMaterial, _acquire_order_write_lock, api_error, log_audit, log_operation

        try:
            WorkOrderActionRequest.model_validate(request.get_json(silent=True) or {})
        except ValidationError as exc:
            return api_error(f'参数无效: {exc.errors()[0].get("msg", "")}', 400)

        wo = WorkOrder.query.get_or_404(id)
        ok, next_status, msg = can_transition_work_order(wo.status, 'release')
        if not ok:
            return api_error(msg, 400)

        wo, locked = _acquire_order_write_lock(
            WorkOrder,
            id,
            'draft',
            [
                joinedload(WorkOrder.material),
                joinedload(WorkOrder.bom),
                joinedload(WorkOrder.issue_warehouse),
                joinedload(WorkOrder.receipt_warehouse),
                selectinload(WorkOrder.materials),
            ],
        )
        if not locked:
            return api_error('工单状态已变化或正在被并发下达，请刷新后重试', 409)

        if wo.source_sales_order_item_id:
            from app import SalesOrder, SalesOrderItem
            sale, linked = _acquire_order_write_lock(SalesOrder, wo.source_sales_order_id, 'confirmed')
            line = db.session.get(SalesOrderItem, wo.source_sales_order_item_id, populate_existing=True)
            if (not linked or not line or sale.shipment_status in ('shipped', 'closed')
                    or line.sales_order_id != sale.id or line.material_id != wo.material_id):
                db.session.rollback()
                return api_error('来源销售单已变化，不能下达，请核对来源行', 409)
            assigned = sum((x.completed_quantity if x.status == 'closed' else x.planned_quantity) or 0
                           for x in WorkOrder.query.filter_by(source_sales_order_item_id=line.id))
            if assigned > line.quantity + 1e-6:
                db.session.rollback()
                return api_error('来源行已有工单总量超过订单量，请核对重复草稿后再下达', 409)

        ok_input, msg_input = validate_work_order_draft_input(
            wo.material.status if wo.material else 'inactive',
            wo.planned_quantity,
            bool(wo.issue_warehouse and wo.issue_warehouse.status == 'active'),
            bool(wo.receipt_warehouse and wo.receipt_warehouse.status == 'active'),
            planned_start_date=wo.planned_start_date,
            planned_end_date=wo.planned_end_date,
        )
        if not ok_input:
            db.session.rollback()
            return api_error(msg_input, 400)

        snapshot_rows = []
        if wo.bom_id:
            if not wo.bom or wo.bom.status != 'active':
                db.session.rollback()
                return api_error('所选 BOM 已停用，请先更换有效 BOM 后下达', 400)
            bom_nodes, _ = _load_active_bom_nodes()
            snap = build_work_order_material_snapshot(wo.bom_id, bom_nodes, wo.planned_quantity)
            if snap.get('ambiguous_codes'):
                db.session.rollback()
                return api_error('子件有多份启用 BOM，请先明确对应关系：' + '、'.join(snap['ambiguous_codes']), 400)
            if snap['max_depth_reached']:
                db.session.rollback()
                return api_error('BOM 展开超过层级限制，不能按不完整清单下达工单', 400)
            if snap['cycle_detected']:
                db.session.rollback()
                return api_error('所选 BOM 存在循环依赖，禁止下达工单', 400)
            snapshot_rows = snap['lines']

        from services.project_bom_supply import _contract_revision
        project = _contract_revision(wo)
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
        log_operation('下达生产工单', f'下达工单 {wo.work_order_no}（冻结用料 {len(wo.materials)} 行）', 'work_order', wo.id, commit=False)
        log_audit(
            'release', 'work_order', wo.id, target_name=wo.work_order_no,
            old_data={'status': 'draft'}, new_data={'status': 'released', 'material_rows': len(wo.materials)},
            commit=False,
        )
        db.session.commit()
        note = (f'按工单总 BOM V{project.number} 计划 {len(project.items)} 项用料' if project
                else f'共锁定 {len(wo.materials)} 项用料需求')
        return jsonify({'status': 'success', 'msg': f'工单 {wo.work_order_no} 已下达，{note}'})

    @app.route('/work_order/<int:id>/unrelease', methods=['POST'])
    @require_role('warehouse', 'production')
    @login_required
    def work_order_unrelease(id):
        from pydantic import ValidationError
        from sqlalchemy.orm import selectinload
        from app import WorkOrder, _acquire_order_write_lock, api_error, log_audit, log_operation

        try:
            WorkOrderActionRequest.model_validate(request.get_json(silent=True) or {})
        except ValidationError as exc:
            return api_error(f'参数无效: {exc.errors()[0].get("msg", "")}', 400)

        wo = WorkOrder.query.get_or_404(id)
        if wo.status != 'released':
            return api_error('仅已下达状态允许撤回为草稿', 400)
        wo, locked = _acquire_order_write_lock(WorkOrder, id, 'released', [selectinload(WorkOrder.materials)])
        if not locked:
            return api_error('工单状态已变化或正在被并发处理，请刷新后重试', 409)
        has_linked = _work_order_has_linked_docs(wo.id)
        ok, next_status, msg = can_transition_work_order(wo.status, 'unrelease', has_linked_docs=has_linked)
        if not ok:
            db.session.rollback()
            return api_error(msg, 400)

        wo.materials.clear()
        wo.status = next_status
        log_operation('反下达生产工单', f'撤回下达 {wo.work_order_no}', 'work_order', wo.id, commit=False)
        log_audit('unrelease', 'work_order', wo.id, target_name=wo.work_order_no, old_data={'status': 'released'}, new_data={'status': 'draft'}, commit=False)
        db.session.commit()
        return jsonify({'status': 'success', 'msg': f'工单 {wo.work_order_no} 已撤回至草稿'})

    @app.route('/work_order/<int:id>/close', methods=['POST'])
    @require_role('warehouse', 'production')
    @login_required
    def work_order_close(id):
        from pydantic import ValidationError
        from app import WorkOrder, _acquire_order_write_lock, api_error, log_audit, log_operation

        try:
            req = WorkOrderActionRequest.model_validate(request.get_json(silent=True) or request.form.to_dict() or {})
        except ValidationError as exc:
            return api_error(f'参数无效: {exc.errors()[0].get("msg", "")}', 400)

        wo = WorkOrder.query.get_or_404(id)
        if wo.status not in ('released', 'in_progress', 'completed'):
            return api_error('仅已下达、生产中或已完工工单允许结案', 400)
        wo, locked = _acquire_order_write_lock(WorkOrder, id, ('released', 'in_progress', 'completed'))
        if not locked:
            return api_error('工单状态已变化或正在被并发处理，请刷新后重试', 409)
        old_status = wo.status
        ok, next_status, msg = can_transition_work_order(
            wo.status,
            'close',
            completed_qty=wo.completed_quantity or 0.0,
            planned_qty=wo.planned_quantity or 0.0,
            close_reason=req.reason,
        )
        if not ok:
            db.session.rollback()
            return api_error(msg, 400)

        from app import InOrder, ProductionRequisition
        pending = ProductionRequisition.query.filter_by(work_order_id=wo.id, status='pending').first()
        if pending:
            number = pending.req_no
            db.session.rollback()
            return api_error(f'领料单 {number} 尚待办理，不能结案', 409)
        receipt = InOrder.query.filter_by(source_work_order_id=wo.id, status='pending').first()
        if receipt:
            number = receipt.order_no
            db.session.rollback()
            return api_error(f'入库单 {number} 尚待办理，不能结案', 409)
        child = WorkOrder.query.filter(WorkOrder.parent_work_order_id == wo.id,
                                       WorkOrder.status.notin_(('completed', 'closed'))).first()
        if child:
            number = child.work_order_no
            db.session.rollback()
            return api_error(f'子工单 {number} 尚未完工，不能结案', 409)
        wo.status = next_status
        wo.close_reason = req.reason.strip() or None
        wo.actual_end_date = date.today()
        log_operation('结案生产工单', f'结案工单 {wo.work_order_no}', 'work_order', wo.id, commit=False)
        log_audit(
            'close', 'work_order', wo.id, target_name=wo.work_order_no,
            old_data={'status': old_status}, new_data={'status': 'closed', 'close_reason': wo.close_reason},
            reason=wo.close_reason,
            commit=False,
        )
        db.session.commit()
        return jsonify({'status': 'success', 'msg': f'工单 {wo.work_order_no} 已结案'})

    @app.route('/work_order/<int:id>/reopen', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def work_order_reopen(id):
        from pydantic import ValidationError
        from app import WorkOrder, _acquire_order_write_lock, api_error, log_audit, log_operation

        try:
            WorkOrderActionRequest.model_validate(request.get_json(silent=True) or {})
        except ValidationError as exc:
            return api_error(f'参数无效: {exc.errors()[0].get("msg", "")}', 400)

        wo = WorkOrder.query.get_or_404(id)
        if wo.status != 'closed':
            return api_error('仅已结案工单允许反结案', 400)
        wo, locked = _acquire_order_write_lock(WorkOrder, id, 'closed')
        if not locked:
            return api_error('工单状态已变化或正在被并发处理，请刷新后重试', 409)
        has_linked = _work_order_has_linked_docs(wo.id)
        ok, next_status, msg = can_transition_work_order(
            wo.status,
            'reopen',
            has_linked_docs=has_linked,
            completed_qty=wo.completed_quantity or 0.0,
            planned_qty=wo.planned_quantity or 0.0,
        )
        if not ok:
            db.session.rollback()
            return api_error(msg, 400)

        if next_status != 'completed' and (wo.source_sales_order_id or wo.source_sales_order_item_id):
            from app import SalesOrderItem
            from services.sales_fulfillment import sales_production_dependencies
            source = db.session.get(SalesOrderItem, wo.source_sales_order_item_id) if wo.source_sales_order_item_id else None
            if (not source or not source.sales_order or source.sales_order.status != 'confirmed'
                    or (wo.source_sales_order_id and wo.source_sales_order_id != source.sales_order_id)):
                db.session.rollback()
                return api_error('原销售订单已关闭或来源不明确，请先核对原订单', 409)
            _, held = sales_production_dependencies(source.sales_order)
            required = held.get(source.id, 0) + (wo.planned_quantity or 0) - (wo.completed_quantity or 0)
            if required + (source.shipped_quantity or 0) > source.quantity + 1e-6:
                db.session.rollback()
                return api_error('原销售订单余量不足，不能重复排产', 409)
        wo.status = next_status
        wo.close_reason = None
        if next_status != 'completed':
            wo.actual_end_date = None
        log_operation('反结案生产工单', f'反结案工单 {wo.work_order_no} -> {next_status}', 'work_order', wo.id, commit=False)
        log_audit('reopen', 'work_order', wo.id, target_name=wo.work_order_no, old_data={'status': 'closed'}, new_data={'status': next_status}, commit=False)
        db.session.commit()
        return jsonify({'status': 'success', 'msg': f'工单 {wo.work_order_no} 已反结案'})

    @app.route('/work_order/<int:id>/delete', methods=['POST'])
    @require_role('warehouse', 'production')
    @login_required
    def work_order_delete(id):
        from pydantic import ValidationError
        from app import WorkOrder, _acquire_order_write_lock, api_error, log_audit, log_operation

        try:
            WorkOrderActionRequest.model_validate(request.get_json(silent=True) or {})
        except ValidationError as exc:
            return api_error(f'参数无效: {exc.errors()[0].get("msg", "")}', 400)

        wo = WorkOrder.query.get_or_404(id)
        if wo.status != 'draft':
            return api_error('仅草稿状态的生产工单允许删除', 400)
        wo, locked = _acquire_order_write_lock(WorkOrder, id, 'draft')
        if not locked:
            return api_error('工单状态已变化或正在被并发处理，请刷新后重试', 409)
        from models.documents import ProjectBOMRevision, ProjectBOMSheet
        if (ProjectBOMRevision.query.filter_by(work_order_id=wo.id).first()
                or ProjectBOMSheet.query.filter(ProjectBOMSheet.key.like(f'draft:%:wo:{wo.id}')).first()):
            db.session.rollback()
            return api_error('工单已有用料总表或个人草稿，不能删除', 409)
        has_linked = _work_order_has_linked_docs(wo.id)
        ok, _, msg = can_transition_work_order(wo.status, 'delete', has_linked_docs=has_linked)
        if not ok:
            db.session.rollback()
            return api_error(msg, 400)

        wo_no = wo.work_order_no
        log_operation('删除生产工单草稿', f'删除工单草稿 {wo_no}', 'work_order', wo.id, commit=False)
        log_audit('delete', 'work_order', wo.id, target_name=wo_no, old_data={'status': 'draft'}, commit=False)
        if wo.source_type == 'mrp':
            from services.mrp_reservations import _resize_push
            _resize_push('work_order', wo.id, wo.work_order_no)
        db.session.delete(wo)
        db.session.commit()
        return jsonify({'status': 'success', 'msg': f'已删除生产工单草稿 {wo_no}'})

    @app.route('/sales/<int:id>/create_work_order', methods=['POST'])
    @require_role('warehouse', 'production', 'sales')
    @login_required
    @web_document_command_idempotent
    def create_work_order_from_sales(id):
        from pydantic import ValidationError
        from sqlalchemy.orm import joinedload
        from app import (BOM, Department, Material, SalesOrder, SalesOrderItem, Warehouse,
                         WorkOrder, _acquire_order_write_lock, api_error, generate_order_no,
                         get_default_warehouse, log_audit, log_operation)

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

        order, locked = _acquire_order_write_lock(
            SalesOrder,
            id,
            'confirmed',
            [joinedload(SalesOrder.items).joinedload(SalesOrderItem.material).joinedload(Material.unit)],
        )
        if not locked or order.shipment_status in ('shipped', 'closed'):
            db.session.rollback()
            return api_error('销售订单状态已变化或正在被并发处理，请刷新后重试', 409)

        # 解析默认发料/入库仓（优先请求参数 → 销售订单仓库 → 系统默认启用仓）
        fallback_wh = get_default_warehouse()
        order_wh = db.session.get(Warehouse, order.warehouse_id) if order.warehouse_id else None
        if order_wh and order_wh.status != 'active':
            order_wh = None
        if not req.issue_warehouse_id and Warehouse.query.filter_by(status='active').limit(2).count() > 1:
            return api_error('多个仓库可用，请明确选择发料仓及成品入库仓', 400)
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

        from services.work_order_service import sales_work_reservations
        existing_wos = WorkOrder.query.filter(
            WorkOrder.source_sales_order_item_id.in_([line.id for line in order.items]),
        ).all()
        existing_by_item = sales_work_reservations(order.items, existing_wos)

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
                choices = active_bom_by_code.get((mat.code or '').strip(), {}) if mat else {}
                if bom_id is None and len(choices.get('options', [])) > 1:
                    db.session.rollback()
                    return api_error(f'物料 {mat.code} 有多份启用 BOM，请明确选择一份', 400)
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
                        db.session.rollback()
                        return api_error('所选 BOM 不存在或已停用', 400)
                    if mat and (bom.product_code or '').strip() != (mat.code or '').strip():
                        db.session.rollback()
                        return api_error('所选 BOM 的成品编码与工单成品物料不一致，请重新选择', 400)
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
                    commit=False,
                )

            log_operation(
                '销售下推生产工单',
                f'销售订单 {order.order_no} 下推 {len(created)} 张生产工单草稿',
                'sales_order',
                order.id,
                commit=False,
            )
            resp_payload = {
                'status': 'success',
                'msg': f'已生成 {len(created)} 张生产工单草稿',
                'work_orders': created,
                'redirect_url': url_for('work_order_detail', id=created[0]['id']) if len(created) == 1 else url_for('work_order_list', search=order.order_no),
            }
            stage_document_response(resp_payload)
            db.session.commit()
            return jsonify(resp_payload)
        except Exception as exc:
            db.session.rollback()
            return api_error(f'下推生产工单失败: {exc}', 500)

    @app.route('/work_order/<int:id>/create_requisition', methods=['POST'])
    @require_role('warehouse', 'production')
    @login_required
    @web_document_command_idempotent
    def create_requisition_from_work_order(id):
        from pydantic import ValidationError
        from sqlalchemy.orm import selectinload
        from app import (
            Material,
            ProductionRequisition,
            ProductionRequisitionItem,
            WorkOrder,
            _acquire_order_write_lock,
            api_error,
            generate_order_no,
            log_audit,
            log_operation,
            round_to_2_decimals,
        )

        try:
            req_payload = WorkOrderPushRequisitionRequest.model_validate(request.get_json(silent=True) or {})
        except ValidationError as exc:
            return api_error(f'参数校验失败: {exc.errors()[0].get("msg", "参数无效")}', 400)

        wo = WorkOrder.query.options(
            selectinload(WorkOrder.materials),
            selectinload(WorkOrder.issue_warehouse),
        ).get_or_404(id)
        if wo.status not in ('released', 'in_progress'):
            return api_error('仅已下达或生产中的工单允许下推工单领料', 400)
        wo, locked = _acquire_order_write_lock(
            WorkOrder,
            id,
            ('released', 'in_progress'),
            [selectinload(WorkOrder.materials), selectinload(WorkOrder.issue_warehouse)],
        )
        if not locked:
            return api_error('工单状态已变化或正在被并发处理，请刷新后重试', 409)
        if not wo.issue_warehouse or wo.issue_warehouse.status != 'active':
            db.session.rollback()
            return api_error('工单发料仓库不存在或已停用，无法生成领料草稿', 400)

        from services.project_bom_supply import _has_engineering_plan
        from services.project_bom_supply import project_work_order_contract

        contract_id = project_work_order_contract(wo)
        if _has_engineering_plan(contract_id):
            db.session.rollback()
            return api_error('此工单请从工程 BOM / 缺料页面按最新版生成领料', 409)

        req_kind = (req_payload.requisition_kind or 'standard').strip().lower()
        if req_kind not in ('standard', 'supplement'):
            db.session.rollback()
            return api_error('不支持的领料类别', 400)

        # 统计该工单既有待处理领料单占用，避免重复下推标准领料
        pending_reqs = ProductionRequisition.query.options(
            selectinload(ProductionRequisition.items),
        ).filter(
            ProductionRequisition.work_order_id == wo.id,
            ProductionRequisition.status == 'pending',
        ).populate_existing().all()
        pending_req_qty_by_mat = {}
        for pr in pending_reqs:
            for item in (pr.items or ()):
                if item.material_id:
                    pending_req_qty_by_mat[item.material_id] = round(
                        pending_req_qty_by_mat.get(item.material_id, 0.0) + float(item.quantity or 0),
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
            requested_items = [
                {'material_id': it.material_id, 'quantity': round_to_2_decimals(it.quantity)}
                for it in req_payload.items
            ]
        else:
            pushable = compute_work_order_pushable_issue_lines(
                list(material_map.values()), pending_req_qty_by_mat, supplement=False,
            )
            requested_items = [
                {'material_id': row['material_id'], 'quantity': round_to_2_decimals(row['remaining_to_issue'])}
                for row in pushable
                if round_to_2_decimals(row['remaining_to_issue']) > 0
            ]
            if not requested_items:
                db.session.rollback()
                return api_error('当前工单无待领计划用料（如需超领请使用超领补料并填写原因）', 400)

        ok, is_over_issue, err_msg = validate_work_order_issue_request(
            requested_items,
            material_map,
            pending_req_qty_by_mat,
            requisition_kind=req_kind,
            over_issue_reason=req_payload.over_issue_reason,
        )
        if not ok:
            db.session.rollback()
            return api_error(err_msg, 400)

        merged_lines = {}
        for row in requested_items:
            mid = row['material_id']
            qty = round_to_2_decimals(row['quantity'])
            if qty <= 0:
                db.session.rollback()
                return api_error('领料数量必须大于 0', 400)
            merged_lines[mid] = round_to_2_decimals(merged_lines.get(mid, 0.0) + qty)

        mat_objs = {}
        for mid in merged_lines:
            mat = db.session.get(Material, mid)
            if not mat:
                db.session.rollback()
                return api_error(f'物料 {mid} 不存在', 400)
            if mat.status != 'active':
                db.session.rollback()
                return api_error(f'物料 {mat.code} 已停用，不能新建领料单', 400)
            mat_objs[mid] = mat

        final_kind = 'supplement' if (is_over_issue or req_kind == 'supplement') else 'standard'
        reason_text = (req_payload.over_issue_reason or '').strip()[:200]
        purpose_text = f'工单超领：{wo.work_order_no}' if final_kind == 'supplement' else f'工单领料：{wo.work_order_no}'
        remark_parts = [f'来源生产工单 {wo.work_order_no}']
        if reason_text:
            remark_parts.append(f'超领原因：{reason_text}')
        if (req_payload.remark or '').strip():
            remark_parts.append(req_payload.remark.strip())
        remark_text = '；'.join(remark_parts)[:500]

        try:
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
                picker=(req_payload.picker or '').strip()[:50] or None,
                warehouse=wo.issue_warehouse.name,
                location='',
                operator_id=current_user.id,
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
            log_operation(
                '工单下推领料单',
                f'工单 {wo.work_order_no} 生成{("超领补料" if final_kind == "supplement" else "标准领料")}草稿 {req_no}',
                'requisition',
                req_doc.id,
                commit=False,
            )
            log_audit(
                'push_requisition',
                'work_order',
                wo.id,
                target_name=wo.work_order_no,
                new_data={'req_no': req_no, 'requisition_kind': final_kind, 'over_issue_reason': reason_text},
                reason=reason_text or None,
                commit=False,
            )
            resp_payload = {
                'status': 'success',
                'msg': f'已生成工单领料草稿 {req_no}，请核对仓库实发后完成过账',
                'id': req_doc.id,
                'req_no': req_no,
                'requisition_kind': final_kind,
                'redirect_url': url_for('requisition_detail', id=req_doc.id),
            }
            stage_document_response(resp_payload)
            db.session.commit()
            return jsonify(resp_payload)
        except Exception as exc:
            db.session.rollback()
            return api_error(f'下推工单领料失败: {exc}', 500)

    @app.route('/work_order/<int:id>/create_return_in', methods=['POST'])
    @require_role('warehouse', 'production')
    @login_required
    @web_document_command_idempotent
    def create_return_in_from_work_order(id):
        from pydantic import ValidationError
        from sqlalchemy.orm import selectinload
        from app import (
            InOrder,
            InOrderItem,
            Material,
            WorkOrder,
            _acquire_order_write_lock,
            api_error,
            generate_order_no,
            log_audit,
            log_operation,
            round_to_2_decimals,
        )

        try:
            req_payload = WorkOrderPushReturnRequest.model_validate(request.get_json(silent=True) or {})
        except ValidationError as exc:
            return api_error(f'参数校验失败: {exc.errors()[0].get("msg", "参数无效")}', 400)

        wo = WorkOrder.query.options(
            selectinload(WorkOrder.materials),
            selectinload(WorkOrder.issue_warehouse),
        ).get_or_404(id)
        if wo.status not in ('in_progress', 'completed'):
            return api_error('仅生产中或已完工的生产工单允许下推生产退料', 400)
        wo, locked = _acquire_order_write_lock(
            WorkOrder,
            id,
            ('in_progress', 'completed'),
            [selectinload(WorkOrder.materials), selectinload(WorkOrder.issue_warehouse)],
        )
        if not locked:
            return api_error('工单状态已变化或正在被并发处理，请刷新后重试', 409)
        if not wo.issue_warehouse or wo.issue_warehouse.status != 'active':
            db.session.rollback()
            return api_error('工单发料仓库不存在或已停用，无法生成退料草稿', 400)

        from models.documents import ProductionRequisition

        if ProductionRequisition.query.filter(
            ProductionRequisition.work_order_id == id,
            ProductionRequisition.status == 'completed',
            ProductionRequisition.project_bom_revision_id.isnot(None),
        ).first():
            db.session.rollback()
            return api_error('请从原工单领料单生成退料草稿，以便核对工程 BOM 及原仓库', 409)

        pending_returns = InOrder.query.options(
            selectinload(InOrder.items),
        ).filter(
            InOrder.source_work_order_id == wo.id,
            InOrder.work_order_in_kind == 'production_return',
            InOrder.status == 'pending',
        ).populate_existing().all()
        pending_return_qty_by_mat = {}
        for indoc in pending_returns:
            for item in (indoc.items or ()):
                if item.material_id:
                    pending_return_qty_by_mat[item.material_id] = round(
                        pending_return_qty_by_mat.get(item.material_id, 0.0) + float(item.quantity or 0),
                        4,
                    )

        mat_lines = [
            {
                'material_id': line.material_id,
                'issued_qty': float(line.issued_qty or 0),
                'returned_qty': float(line.returned_qty or 0),
            }
            for line in (wo.materials or ())
        ]
        returnable_rows = compute_work_order_pushable_return_lines(mat_lines, pending_return_qty_by_mat)
        returnable_map = {r['material_id']: r['returnable_qty'] for r in returnable_rows}
        if not returnable_map:
            db.session.rollback()
            return api_error('当前工单无可退领用余量（或退料数量已在待处理草稿中）', 400)

        draft_lines = {}
        if req_payload.items:
            for row in req_payload.items:
                qty = round_to_2_decimals(row.quantity)
                if qty <= 0:
                    db.session.rollback()
                    return api_error('退料数量必须大于 0', 400)
                draft_lines[row.material_id] = round_to_2_decimals(draft_lines.get(row.material_id, 0.0) + qty)
            for mid, qty in draft_lines.items():
                max_ret = returnable_map.get(mid, 0.0)
                if qty > max_ret + 1e-6:
                    mat = db.session.get(Material, mid)
                    code = mat.code if mat else str(mid)
                    db.session.rollback()
                    return api_error(f'物料 {code} 退料数量 {qty:.2f} 超过剩余可退数量 {max_ret:.2f}', 400)
        else:
            for r in returnable_rows:
                q = round_to_2_decimals(r['returnable_qty'])
                if q > 0:
                    draft_lines[r['material_id']] = q
            if not draft_lines:
                db.session.rollback()
                return api_error('当前工单无可退领用余量', 400)

        try:
            order_no = generate_order_no('OI')
            in_order = InOrder(
                order_no=order_no,
                date=date.today(),
                business_type='其他入库',
                warehouse=wo.issue_warehouse.name,
                location='',
                source_work_order_id=wo.id,
                work_order_in_kind='production_return',
                purpose=f'生产退料：工单 {wo.work_order_no}',
                remark=((req_payload.remark or '').strip() or f'来源工单 {wo.work_order_no}，请核对实退数量后人工完成入库')[:200],
                status='pending',
                operator_id=current_user.id,
                total_amount=0.0,
            )
            db.session.add(in_order)
            db.session.flush()
            total_amount = 0.0
            for mid, qty in draft_lines.items():
                mat = db.session.get(Material, mid)
                if not mat:
                    db.session.rollback()
                    return api_error(f'物料 {mid} 不存在', 400)
                price = round_to_2_decimals(float(getattr(mat, 'price', 0) or 0))
                amount = round_to_2_decimals(qty * price)
                total_amount = round_to_2_decimals(total_amount + amount)
                db.session.add(InOrderItem(
                    in_order_id=in_order.id,
                    material_id=mid,
                    quantity=qty,
                    price=price,
                    amount=amount,
                    remark=f'工单退料 {wo.work_order_no}',
                ))
            in_order.total_amount = total_amount
            log_operation('工单下推生产退料', f'工单 {wo.work_order_no} 生成退料入库草稿 {order_no}', 'in_order', in_order.id, commit=False)
            log_audit(
                'push_return_in',
                'work_order',
                wo.id,
                target_name=wo.work_order_no,
                new_data={'order_no': order_no, 'line_count': len(draft_lines)},
                commit=False,
            )
            resp_payload = {
                'status': 'success',
                'msg': f'已生成生产退料入库草稿 {order_no}，请核对实退数量后人工完成入库',
                'id': in_order.id,
                'order_no': order_no,
                'redirect_url': f'/in_order/add?order_id={in_order.id}&type=other_in',
            }
            stage_document_response(resp_payload)
            db.session.commit()
            return jsonify(resp_payload)
        except Exception as exc:
            db.session.rollback()
            return api_error(f'下推生产退料失败: {exc}', 500)

    @app.route('/work_order/<int:id>/create_finished_in', methods=['POST'])
    @require_role('warehouse', 'production')
    @login_required
    @web_document_command_idempotent
    def create_finished_in_from_work_order(id):
        from pydantic import ValidationError
        from sqlalchemy.orm import selectinload
        from app import (
            InOrder,
            InOrderItem,
            WorkOrder,
            _acquire_order_write_lock,
            api_error,
            generate_order_no,
            log_audit,
            log_operation,
            round_money_product,
            round_to_2_decimals,
        )

        try:
            req_payload = WorkOrderPushFinishedInRequest.model_validate(request.get_json(silent=True) or {})
        except ValidationError as exc:
            return api_error(f'参数校验失败: {exc.errors()[0].get("msg", "参数无效")}', 400)

        wo = WorkOrder.query.options(
            selectinload(WorkOrder.material),
            selectinload(WorkOrder.receipt_warehouse),
        ).get_or_404(id)
        if wo.status not in ('released', 'in_progress', 'completed'):
            return api_error('仅已下达、生产中或已完工工单允许生成完工产品入库草稿', 400)
        wo, locked = _acquire_order_write_lock(
            WorkOrder,
            id,
            ('released', 'in_progress', 'completed'),
            [selectinload(WorkOrder.material), selectinload(WorkOrder.receipt_warehouse)],
        )
        if not locked:
            return api_error('工单状态已变化或正在被并发处理，请刷新后重试', 409)
        if not wo.material or wo.material.status != 'active':
            db.session.rollback()
            return api_error('成品物料不存在或已停用，不能生成产品入库草稿', 400)
        if not wo.receipt_warehouse or wo.receipt_warehouse.status != 'active':
            db.session.rollback()
            return api_error('工单入库仓库不存在或已停用，不能生成产品入库草稿', 400)

        from decimal import Decimal, ROUND_DOWN
        from services.work_order_sync import work_order_finished_receipt_remaining

        remaining = work_order_finished_receipt_remaining(wo)
        qty = req_payload.quantity
        from services.device_quantities import check_device_quantity
        try:
            check_device_quantity(wo.material, remaining if qty is None else qty)
        except ValueError as error:
            db.session.rollback()
            return api_error(str(error), 400)
        if qty is None:
            qty = float(Decimal(str(remaining)).quantize(Decimal('0.01'), rounding=ROUND_DOWN))
            if qty <= 0:
                db.session.rollback()
                return api_error('当前工单无待完工入库余量（或已全部包含在待入库草稿中）', 400)
        else:
            qty = round_to_2_decimals(qty)
            if qty <= 0:
                db.session.rollback()
                return api_error('完工入库数量必须大于 0', 400)
        if qty - remaining > 1e-6:
            db.session.rollback()
            return api_error(f'本次完工入库 {qty:g} 超过工单剩余可入库量 {remaining:g}', 400)

        from services.work_order_sync import _finish_material_error

        error = _finish_material_error(wo, qty, include_pending=True)
        if error:
            db.session.rollback()
            return api_error(error, 400)

        price_val = req_payload.price if req_payload.price is not None else float(getattr(wo.material, 'price', 0) or 0)
        price = round_to_2_decimals(max(0.0, price_val))
        try:
            amount = round_money_product(qty, price)
        except ValueError:
            amount = round_to_2_decimals(qty * price)

        sales_line = wo.source_sales_order_item
        sales_order = sales_line.sales_order if sales_line else None
        contract_fields = {}
        if sales_line and sales_order and sales_line.material_id == wo.material_id:
            source = sales_line if sales_line.contract_id or sales_line.contract_no else sales_order
            contract_fields = dict(contract_id=source.contract_id, contract_no=source.contract_no,
                                   project_name=source.project_name)
        try:
            order_no = generate_order_no('PI')
            in_order = InOrder(
                order_no=order_no,
                date=date.today(),
                business_type='产品入库',
                warehouse=wo.receipt_warehouse.name,
                location='',
                source_work_order_id=wo.id,
                work_order_in_kind='finished_goods',
                customer_id=sales_order.customer_id if contract_fields else None,
                **contract_fields,
                purpose=f'工单完工入库 {wo.work_order_no}',
                remark=((req_payload.remark or '').strip() or f'来源生产工单 {wo.work_order_no}')[:200],
                status='pending',
                operator_id=current_user.id,
                total_amount=amount,
            )
            db.session.add(in_order)
            db.session.flush()
            db.session.add(InOrderItem(
                in_order_id=in_order.id,
                material_id=wo.material_id,
                quantity=qty,
                price=price,
                amount=amount,
                remark=f'工单 {wo.work_order_no} 完工入库',
                **contract_fields,
            ))
            log_operation('工单下推完工入库', f'工单 {wo.work_order_no} 生成产品入库草稿 {order_no}（×{qty}）', 'in_order', in_order.id, commit=False)
            log_audit(
                'push_finished_in',
                'work_order',
                wo.id,
                target_name=wo.work_order_no,
                new_data={'order_no': order_no, 'quantity': qty},
                commit=False,
            )
            resp_payload = {
                'status': 'success',
                'msg': f'已生成完工产品入库草稿 {order_no}，请核对库位/实物后完成入库',
                'id': in_order.id,
                'order_no': order_no,
                'redirect_url': f'/in_order/add?order_id={in_order.id}&type=product',
            }
            stage_document_response(resp_payload)
            db.session.commit()
            return jsonify(resp_payload)
        except Exception as exc:
            db.session.rollback()
            return api_error(f'下推完工入库失败: {exc}', 500)
