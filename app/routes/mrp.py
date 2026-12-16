#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 轻 MRP（LRP）物料需求计划域路由。
#
# 采用 register_mrp_routes(app) 注册模式，模块级仅导入稳定基础依赖。
# 注意：本文件顶部不使用多行 """docstring"""，以免影响 lint_wms_rules 行号检测。
from __future__ import annotations

import io
import json
from datetime import date, datetime

from flask import flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from openpyxl import Workbook
from pydantic import BaseModel, ConfigDict, Field, PositiveInt

from db import db
from services.mrp_engine import (
    allocate_mrp_work_order_push,
    MRP_PUSH_DOC_LABELS,
    MRP_SCOPE_LABELS,
    MRP_STATUS_LABELS,
    MRP_SUPPLY_TYPE_LABELS,
    append_mrp_push_history,
    can_override_mrp_item_supply_type,
    compute_mrp_run_status,
    extract_mrp_item_push_history,
    run_mrp_calculation,
    validate_mrp_push_items,
)
from utils import require_role
from services.work_order_service import work_order_status_label
from services.web_document_idempotency import (
    stage_document_response,
    web_document_command_idempotent,
)


class MrpManualDemandItem(BaseModel):
    model_config = ConfigDict(extra='ignore')
    material_id: PositiveInt
    quantity: float = Field(gt=0)
    required_date: str | None = None


class MrpRunCreateRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    scope_type: str = Field(default='sales_order', max_length=20)
    sales_order_ids: list[PositiveInt] = Field(default_factory=list)
    work_order_ids: list[PositiveInt] = Field(default_factory=list)
    manual_items: list[MrpManualDemandItem] = Field(default_factory=list)
    bom_choices: dict[str, PositiveInt] = Field(default_factory=dict)
    supply_dates: dict[str, date] = Field(default_factory=dict)
    warehouse_id: PositiveInt | None = None
    include_in_transit: bool = True
    include_safety_stock: bool = False
    include_allocations: bool = True
    remark: str | None = Field(default=None, max_length=500)


class MrpPushLine(BaseModel):
    model_config = ConfigDict(extra='ignore')
    item_id: PositiveInt
    quantity: float = Field(gt=0)


class MrpPushPurchaseRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    applicant: str = Field(default='', max_length=50)
    department: str = Field(default='', max_length=50)
    urgency: str = Field(default='normal', max_length=20)
    expected_date: str | None = None
    reason: str = Field(default='', max_length=200)
    items: list[MrpPushLine] = Field(default_factory=list)


class MrpPushWorkOrderRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    issue_warehouse_id: PositiveInt
    receipt_warehouse_id: PositiveInt
    department_id: PositiveInt | None = None
    remark: str = Field(default='', max_length=500)
    items: list[MrpPushLine] = Field(default_factory=list)


class MrpPushSubcontractRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    supplier_id: PositiveInt
    warehouse_id: PositiveInt
    deadline: str | None = None
    remark: str = Field(default='', max_length=500)
    items: list[MrpPushLine] = Field(default_factory=list)


class MrpActionRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    reason: str = Field(default='', max_length=200)


class MrpOverrideSupplyRequest(BaseModel):
    model_config = ConfigDict(extra='ignore')
    supply_type: str = Field(min_length=1, max_length=20)
    reason: str = Field(default='', max_length=200)


def _excel_safe_text(value):
    text = '' if value is None else str(value)
    if text and text[0] in ('=', '+', '-', '@'):
        return "'" + text
    return text


def _parse_optional_date(raw_value, field_label='日期'):
    text = (raw_value or '').strip() if isinstance(raw_value, str) else ''
    if not text:
        return None
    try:
        return datetime.strptime(text[:10], '%Y-%m-%d').date()
    except ValueError as exc:
        raise ValueError(f'{field_label}格式无效（应为 YYYY-MM-DD）') from exc


def _load_active_bom_nodes():
    """加载启用 BOM 与子阶索引，供轻 MRP 逐阶展开。"""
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
    default_bom_by_code = {}
    for b in boms:
        pcode = (b.product_code or '').strip()
        if pcode:
            default_bom_by_code[pcode] = None if pcode in default_bom_by_code else b.id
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
            'version': b.version,
            'product_code': (b.product_code or '').strip(),
            'items': node_items,
        }
    return bom_nodes, default_bom_by_code


def _build_material_profiles(default_bom_by_code):
    from sqlalchemy.orm import joinedload
    from app import Material

    materials = Material.query.options(joinedload(Material.unit)).all()
    profiles = {}
    mat_by_id = {}
    for m in materials:
        mat_by_id[m.id] = m
        safety_stock = max(float(m.reorder_point or 0), float(m.min_stock or 0))
        profiles[m.id] = {
            'id': m.id,
            'code': (m.code or '').strip(),
            'name': (m.name or '').strip(),
            'spec': (m.spec or '').strip(),
            'unit_id': m.unit_id,
            'unit': (m.unit.name if m.unit else '') or '',
            'status': m.status or 'active',
            'price': float(m.price or 0),
            'supply_type': getattr(m, 'supply_type', None),
            'lead_time_days': int(getattr(m, 'lead_time_days', 0) or 0),
            'safety_stock': safety_stock,
            'default_bom_id': default_bom_by_code.get((m.code or '').strip()),
        }
    return profiles, mat_by_id


def _mrp_item_to_dict(item):
    mat = item.material
    return {
        'item_id': item.id,
        'material_id': item.material_id,
        'material_code': mat.code if mat else '',
        'material_status': (mat.status or 'active') if mat else 'inactive',
        'supply_type': item.supply_type,
        'suggested_qty': float(item.suggested_qty or 0),
        'pushed_qty': float(item.pushed_qty or 0),
        'required_date': item.required_date,
        'suggested_order_date': item.suggested_order_date,
    }


def _sales_order_matches_warehouse(so, target_wh):
    if target_wh is None:
        return True
    if so.warehouse_id is not None:
        return so.warehouse_id == target_wh.id
    return (so.warehouse or '').strip() == target_wh.name


def _candidate_page(kind, page=1, keyword='', warehouse=None):
    """只加载一页候选，与历史运算分页分开。提交时仍由算料逻辑重新验单。"""
    from sqlalchemy import func, or_
    from sqlalchemy.orm import joinedload, selectinload
    from models import Customer, Material, SalesOrder, WorkOrder

    if kind == 'sales_order':
        query = SalesOrder.query.options(
            joinedload(SalesOrder.customer), selectinload(SalesOrder.items)
        ).filter(SalesOrder.status == 'confirmed', SalesOrder.shipment_status != 'shipped')
        if warehouse:
            query = query.filter(or_(
                SalesOrder.warehouse_id == warehouse.id,
                db.and_(SalesOrder.warehouse_id.is_(None), func.trim(SalesOrder.warehouse) == warehouse.name),
            ))
        if keyword:
            query = query.filter(or_(
                SalesOrder.order_no.contains(keyword, autoescape=True),
                SalesOrder.customer.has(Customer.name.contains(keyword, autoescape=True)),
                SalesOrder.warehouse.contains(keyword, autoescape=True),
                db.cast(SalesOrder.delivery_date, db.String).contains(keyword, autoescape=True),
            ))
        query = query.order_by(SalesOrder.delivery_date.asc(), SalesOrder.id.desc())
    else:
        query = WorkOrder.query.options(
            joinedload(WorkOrder.material), joinedload(WorkOrder.issue_warehouse)
        ).filter(WorkOrder.status.in_(['draft', 'released', 'in_progress']))
        if warehouse:
            query = query.filter(WorkOrder.issue_warehouse_id == warehouse.id)
        if keyword:
            from models import Warehouse
            query = query.filter(or_(
                WorkOrder.work_order_no.contains(keyword, autoescape=True),
                WorkOrder.material.has(or_(Material.code.contains(keyword, autoescape=True),
                                           Material.name.contains(keyword, autoescape=True))),
                WorkOrder.issue_warehouse.has(Warehouse.name.contains(keyword, autoescape=True)),
                db.cast(WorkOrder.planned_end_date, db.String).contains(keyword, autoescape=True),
                WorkOrder.status.in_([status for status in ('draft', 'released', 'in_progress')
                                      if keyword in work_order_status_label(status)]),
            ))
        query = query.order_by(WorkOrder.planned_end_date.asc(), WorkOrder.id.desc())
    return query.paginate(page=page, per_page=50, error_out=False)


# no-test:reason=路由注册辅助函数，能力由 mrp_* 各路由测试覆盖
def register_mrp_routes(app):
    @app.route('/mrp')
    @require_role('admin', 'warehouse', 'production', 'purchase', 'finance')
    @login_required
    def mrp_workbench():
        from sqlalchemy.orm import joinedload
        from app import MrpRun, WorkOrder, get_active_warehouses
        from models import Warehouse

        if 'candidate_kind' in request.args:
            if current_user.role not in ('admin', 'warehouse', 'production'):
                return jsonify(status='error', msg='没有算料来源查询权限'), 403
            kind = request.args['candidate_kind']
            page = request.args.get('candidate_page', 1, type=int)
            if kind not in ('work_order', 'sales_order') or not 1 <= page <= 2147483647:
                return jsonify(status='error', msg='请选择有效的来源和页码'), 400
            warehouse = None
            if request.args.get('warehouse_id'):
                wid = request.args.get('warehouse_id', type=int)
                warehouse = db.session.get(Warehouse, wid) if wid and 0 < wid < 2**63 else None
                if not warehouse or warehouse.status != 'active':
                    return jsonify(status='error', msg='请选择有效仓库'), 400
            result = _candidate_page(kind, page, request.args.get('q', '').strip(), warehouse)
            html = render_template('_mrp_candidates.html', kind=kind, candidates=result.items,
                                   work_order_status_label=work_order_status_label)
            return jsonify(status='success', page=result.page, page_size=result.per_page,
                           total=result.total, total_pages=result.pages, html=html)

        page = max(1, request.args.get('page', 1, type=int))
        runs_page = (
            MrpRun.query.options(
                joinedload(MrpRun.warehouse),
                joinedload(MrpRun.operator),
            )
            .order_by(MrpRun.id.desc())
            .paginate(page=page, per_page=15, error_out=False)
        )

        sales_page = _candidate_page('sales_order')
        work_page = _candidate_page('work_order')
        warehouses = get_active_warehouses()
        from app import BOM, SubcontractOrder
        receipts = [
            (f'wo:{wo.id}', '在制', wo.work_order_no, wo.material.code if wo.material else '')
            for wo in WorkOrder.query.options(joinedload(WorkOrder.material)).filter(
                WorkOrder.status.in_(['released', 'in_progress'])).order_by(WorkOrder.id).all()
            if (wo.planned_quantity or 0) > (wo.completed_quantity or 0)
        ]
        receipts.extend((f'sc:{sc.id}', '委外', sc.order_no, sc.warehouse or '')
                        for sc in SubcontractOrder.query.filter(
                            SubcontractOrder.status.in_(['pending', 'processing'])).order_by(SubcontractOrder.id).all())
        choices = {}
        for bom in BOM.query.filter_by(status='active').order_by(BOM.bom_no).all():
            choices.setdefault((bom.product_code or '').strip(), []).append(bom)
        return render_template(
            'mrp_workbench.html', supply_options=receipts, bom_choices={code: rows for code, rows in choices.items()
                                              if code and len(rows) > 1},
            runs_page=runs_page,
            sales_page=sales_page,
            work_page=work_page,
            work_order_status_label=work_order_status_label,
            warehouses=warehouses,
            scope_labels=MRP_SCOPE_LABELS,
            status_labels=MRP_STATUS_LABELS,
        )

    @app.route('/mrp/run', methods=['POST'])
    @require_role('admin', 'warehouse', 'production')
    @login_required
    def mrp_run_create():
        from pydantic import ValidationError
        from sqlalchemy.orm import joinedload, selectinload
        from app import (
            Material,
            MrpRun,
            MrpRunItem,
            SalesOrder,
            SalesOrderItem,
            SubcontractOrder,
            Warehouse,
            WorkOrder,
            WorkOrderMaterial,
            api_error,
            generate_order_no,
            get_warehouse_stock_quantities,
            log_audit,
            log_operation,
        )
        from services.purchase_followup import purchase_followup_supply
        from services.subcontract_receipts import subcontract_receipt_balances

        raw_payload = request.get_json(silent=True) or {}
        try:
            req = MrpRunCreateRequest.model_validate(raw_payload)
        except ValidationError as exc:
            return api_error(f'参数校验失败: {exc.errors()[0].get("msg", "参数无效")}', 400)

        scope_type = (req.scope_type or 'sales_order').strip()
        if scope_type not in MRP_SCOPE_LABELS:
            return api_error('不支持的算料需求范围类型', 400)

        target_wh = None
        if req.warehouse_id is not None:
            target_wh = db.session.get(Warehouse, req.warehouse_id)
            if not target_wh or target_wh.status != 'active':
                return api_error('所选仓库不存在或已停用', 400)

        bom_nodes, default_bom_by_code = _load_active_bom_nodes()
        for code, selected in req.bom_choices.items():
            if selected not in bom_nodes or bom_nodes[selected]['product_code'] != code:
                return api_error(f'物料 {code} 的 BOM 已变化或不匹配，请重新选择', 400)
            default_bom_by_code[code] = selected
            bom_nodes[selected]['selected'] = True
        material_profiles, mat_by_id = _build_material_profiles(default_bom_by_code)

        all_confirmed_sos = (
            SalesOrder.query.options(
                selectinload(SalesOrder.items).joinedload(SalesOrderItem.material),
            )
            .filter(
                SalesOrder.status == 'confirmed',
                SalesOrder.shipment_status != 'shipped',
            )
            .all()
        )
        so_by_id = {so.id: so for so in all_confirmed_sos}

        all_open_wos = (
            WorkOrder.query.options(
                selectinload(WorkOrder.materials),
                joinedload(WorkOrder.issue_warehouse),
                joinedload(WorkOrder.receipt_warehouse),
            )
            .filter(WorkOrder.status.in_(['draft', 'released', 'in_progress']))
            .all()
        )
        wo_by_id = {wo.id: wo for wo in all_open_wos}

        demands = []
        demand_so_ids = set()
        demand_wo_ids = set()
        reserved_wo_ids = set()
        source_meta = {'scope_type': scope_type, 'bom_choices': req.bom_choices}

        if scope_type == 'sales_order':
            selected_ids = sorted(set(req.sales_order_ids))
            if not selected_ids:
                return api_error('请至少选择一张已确认的销售订单', 400)
            # 已建单的未完部分已分配，不能再作为同一需求的在途抵扣。
            reserved = {}
            for wo in all_open_wos:
                if wo.source_sales_order_id in selected_ids and wo.source_sales_order_item_id:
                    key = wo.source_sales_order_item_id
                    reserved[key] = reserved.get(key, 0) + max(0, wo.planned_quantity - (wo.completed_quantity or 0))
                    reserved_wo_ids.add(wo.id)
            for so_id in selected_ids:
                so = so_by_id.get(so_id)
                if not so:
                    other = db.session.get(SalesOrder, so_id)
                    if not other:
                        return api_error(f'销售订单 {so_id} 不存在', 400)
                    return api_error(f'销售订单 {other.order_no} 非已确认待发状态，不能算料', 400)
                if not _sales_order_matches_warehouse(so, target_wh):
                    return api_error(f'销售订单 {so.order_no} 的发货仓与算料仓不一致，请选择对应仓库或全部仓库', 400)
                demand_so_ids.add(so.id)
                for it in (so.items or ()):
                    rem = round(max(0.0, float(it.quantity or 0) - float(it.shipped_quantity or 0) - reserved.get(it.id, 0)), 4)
                    if rem <= 1e-6:
                        continue
                    demands.append({
                        'material_id': it.material_id,
                        'quantity': rem,
                        'required_date': so.delivery_date,
                        'source_type': 'sales_order',
                        'source_id': so.id,
                        'sales_line_id': it.id,
                        'contract_no': it.contract_no or so.contract_no or '',
                        'project_name': it.project_name if it.contract_no else so.project_name or '',
                        'source_no': so.order_no,
                        'explode_bom': True,
                    })
            source_meta['sales_order_ids'] = selected_ids

        elif scope_type == 'work_order':
            selected_ids = sorted(set(req.work_order_ids))
            if not selected_ids:
                return api_error('请至少选择一张未结案的生产工单', 400)
            for wo_id in selected_ids:
                wo = wo_by_id.get(wo_id)
                if not wo:
                    other = db.session.get(WorkOrder, wo_id)
                    if not other:
                        return api_error(f'生产工单 {wo_id} 不存在', 400)
                    return api_error(f'生产工单 {other.work_order_no} 已完工或已结案，无需再算料', 400)
                if target_wh and wo.issue_warehouse_id != target_wh.id:
                    return api_error(f'工单 {wo.work_order_no} 发料仓与算料仓不一致，请选择对应仓库或全部仓库', 400)
                demand_wo_ids.add(wo.id)
                if wo.materials:
                    for line in wo.materials:
                        net_iss = max(0.0, float(line.issued_qty or 0) - float(line.returned_qty or 0))
                        rem = round(max(0.0, float(line.planned_qty or 0) - net_iss), 4)
                        if rem <= 1e-6:
                            continue
                        demands.append({
                            'material_id': line.material_id,
                            'quantity': rem,
                            'required_date': wo.planned_start_date or wo.planned_end_date,
                            'source_type': 'work_order',
                            'source_id': wo.id,
                            'source_no': wo.work_order_no,
                            'explode_bom': False,
                        })
                else:
                    rem_fg = round(max(0.0, float(wo.planned_quantity or 0) - float(wo.completed_quantity or 0)), 4)
                    if rem_fg > 1e-6:
                        demands.append({
                            'material_id': wo.material_id,
                            'quantity': rem_fg,
                            'required_date': wo.planned_end_date,
                            'source_type': 'work_order',
                            'source_id': wo.id,
                            'source_no': wo.work_order_no,
                            'bom_id': wo.bom_id,
                            'explode_bom': True,
                        })
            source_meta['work_order_ids'] = selected_ids

        elif scope_type == 'mixed':
            # 防重复算料与 R2 跨仓隔离：
            # 1) 销售订单未发需求由「入库仓==target_wh」的已关联工单（source_sales_order_item_id）以及无来源关联的在制 MRP 工单按成品逐阶抵扣；
            # 2) MRP 下推后尚处于 draft 的草稿工单尚未下达冻结，不与源销售单重复计入需求；
            # 3) 工单子件领料需求在指定单仓时严格按 issue_warehouse_id == target_wh.id 归属。
            wo_cover_by_so_item = {}
            mrp_wo_cover_by_mat = {}
            for wo in all_open_wos:
                if target_wh is not None and wo.receipt_warehouse_id != target_wh.id:
                    continue
                rem_fg = max(0.0, float(wo.planned_quantity or 0) - float(wo.completed_quantity or 0))
                if rem_fg <= 1e-6:
                    continue
                # 混合算料不展开 MRP 草稿工单，须保留对应销售行的子件需求。
                # 草稿仍占排产额度，生成工单时按来源行加锁复核。
                if wo.source_type == 'mrp' and wo.status == 'draft':
                    continue
                if wo.source_sales_order_item_id:
                    wo_cover_by_so_item[wo.source_sales_order_item_id] = (
                        wo_cover_by_so_item.get(wo.source_sales_order_item_id, 0.0) + rem_fg
                    )
                elif wo.source_type == 'mrp' and wo.status in ('released', 'in_progress'):
                    mrp_wo_cover_by_mat[wo.material_id] = mrp_wo_cover_by_mat.get(wo.material_id, 0.0) + rem_fg

            for so in all_confirmed_sos:
                if not _sales_order_matches_warehouse(so, target_wh):
                    continue
                demand_so_ids.add(so.id)
                for it in (so.items or ()):
                    unshipped = max(0.0, float(it.quantity or 0) - float(it.shipped_quantity or 0))
                    covered_by_wo = wo_cover_by_so_item.get(it.id, 0.0)
                    rem = round(max(0.0, unshipped - covered_by_wo), 4)
                    if rem > 1e-6 and mrp_wo_cover_by_mat.get(it.material_id, 0.0) > 1e-6:
                        avail_mrp_cover = mrp_wo_cover_by_mat[it.material_id]
                        deduct = min(rem, avail_mrp_cover)
                        rem = round(max(0.0, rem - deduct), 4)
                        mrp_wo_cover_by_mat[it.material_id] = round(max(0.0, avail_mrp_cover - deduct), 4)
                    if rem <= 1e-6:
                        continue
                    demands.append({
                        'material_id': it.material_id,
                        'quantity': rem,
                        'required_date': so.delivery_date,
                        'source_type': 'sales_order',
                        'source_id': so.id,
                        'sales_line_id': it.id,
                        'contract_no': it.contract_no or so.contract_no or '',
                        'project_name': it.project_name if it.contract_no else so.project_name or '',
                        'source_no': so.order_no,
                        'explode_bom': True,
                    })

            for wo in all_open_wos:
                if wo.status == 'draft' and wo.source_type == 'mrp':
                    continue
                if target_wh is not None and wo.issue_warehouse_id != target_wh.id:
                    continue
                demand_wo_ids.add(wo.id)
                if wo.materials:
                    for line in wo.materials:
                        net_iss = max(0.0, float(line.issued_qty or 0) - float(line.returned_qty or 0))
                        rem = round(max(0.0, float(line.planned_qty or 0) - net_iss), 4)
                        if rem <= 1e-6:
                            continue
                        demands.append({
                            'material_id': line.material_id,
                            'quantity': rem,
                            'required_date': wo.planned_start_date or wo.planned_end_date,
                            'source_type': 'work_order',
                            'source_id': wo.id,
                            'source_no': wo.work_order_no,
                            'explode_bom': False,
                        })
                else:
                    rem_fg = round(max(0.0, float(wo.planned_quantity or 0) - float(wo.completed_quantity or 0)), 4)
                    if rem_fg > 1e-6:
                        demands.append({
                            'material_id': wo.material_id,
                            'quantity': rem_fg,
                            'required_date': wo.planned_end_date,
                            'source_type': 'work_order',
                            'source_id': wo.id,
                            'source_no': wo.work_order_no,
                            'bom_id': wo.bom_id,
                            'explode_bom': True,
                        })
            source_meta['sales_order_ids'] = sorted(demand_so_ids)
            source_meta['work_order_ids'] = sorted(demand_wo_ids)

        elif scope_type == 'manual':
            if not req.manual_items:
                return api_error('手工试算模式请至少添加一条需求物料', 400)
            serialized_manual = []
            for idx, m_item in enumerate(req.manual_items, start=1):
                mat = mat_by_id.get(m_item.material_id)
                if not mat or mat.status != 'active':
                    return api_error(f'第 {idx} 行物料不存在或已停用', 400)
                try:
                    req_d = _parse_optional_date(m_item.required_date, f'第 {idx} 行需求日期')
                except ValueError as exc:
                    return api_error(str(exc), 400)
                demands.append({
                    'material_id': mat.id,
                    'quantity': round(float(m_item.quantity), 4),
                    'required_date': req_d,
                    'source_type': 'manual',
                    'source_id': None,
                    'source_no': '手工试算',
                    'explode_bom': True,
                })
                serialized_manual.append({
                    'material_id': mat.id,
                    'quantity': round(float(m_item.quantity), 4),
                    'required_date': req_d.isoformat() if req_d else None,
                })
            source_meta['manual_items'] = serialized_manual

        if not demands:
            return api_error('当前所选范围内无有效未满足需求数量，无需生成算料批次', 400)

        from services.project_bom_supply import project_mrp_scope

        scope = project_mrp_scope(source_meta.get('sales_order_ids', []), source_meta.get('work_order_ids', []))
        if scope:
            return jsonify(status='error', msg='此范围包含工程 BOM，请从合同工程 BOM 统一核算缺料',
                           url=url_for('project_bom_page', id=scope.contract_id)), 409

        # 1. 现存数量：指定仓库走多仓精准统计，全仓用 Material.stock
        if target_wh is not None:
            stock_map = {int(k): float(v or 0) for k, v in get_warehouse_stock_quantities(target_wh).items()}
        else:
            stock_map = {mid: float(m.stock or 0) for mid, m in mat_by_id.items()}

        # 仅本次明确确认的在制、委外到货日参加按期分配。预计完工日不等同于到仓承诺。
        in_transit_map = {}
        purchase_plans = []
        pending_plans = {}
        production_plans = {}

        def record_supply(key, kind, number, mid, quantity):
            confirmed = req.supply_dates.get(key)
            plan = dict(material_id=mid, item_id=-(len(production_plans) + 1),
                        order_no=number, supply_kind=kind, quantity=quantity, receipt_date=confirmed)
            production_plans.setdefault(mid, []).append(plan)
            if confirmed:
                purchase_plans.append(plan)

        if req.include_in_transit:
            source_meta['supply_dates'] = {key: value.isoformat() for key, value in req.supply_dates.items()}
            purchase_plans, pending_plans = purchase_followup_supply(mat_by_id.keys(), target_wh)
            for wo in all_open_wos:
                if wo.id in demand_wo_ids or wo.id in reserved_wo_ids or wo.status not in ('released', 'in_progress'):
                    continue
                if target_wh is not None and wo.receipt_warehouse_id != target_wh.id:
                    continue
                rem_fg = max(0.0, float(wo.planned_quantity or 0) - float(wo.completed_quantity or 0))
                if rem_fg > 1e-6:
                    record_supply(f'wo:{wo.id}', '在制', wo.work_order_no, wo.material_id, rem_fg)
            open_scs = (
                SubcontractOrder.query.options(
                    selectinload(SubcontractOrder.items),
                    selectinload(SubcontractOrder.receive_orders),
                )
                .filter(SubcontractOrder.status.in_(['pending', 'processing']))
                .all()
            )
            for sc in open_scs:
                if target_wh is not None and (sc.warehouse or '').strip() != target_wh.name:
                    continue
                for mid, (planned, received) in subcontract_receipt_balances(sc).items():
                    rem_sc = max(0.0, float(planned - received))
                    if rem_sc > 1e-6:
                        record_supply(f'sc:{sc.id}', '委外', sc.order_no, int(mid), rem_sc)

        # 3. 已分配占用：未纳入本次需求源的其他已确认销售单 + 其他已下达/生产中工单冻结待领料
        allocation_map = {}
        if req.include_allocations:
            for so in all_confirmed_sos:
                if so.id in demand_so_ids:
                    continue
                if not _sales_order_matches_warehouse(so, target_wh):
                    continue
                for it in (so.items or ()):
                    rem = max(0.0, float(it.quantity or 0) - float(it.shipped_quantity or 0))
                    if rem > 1e-6:
                        allocation_map[it.material_id] = allocation_map.get(it.material_id, 0.0) + rem
            for wo in all_open_wos:
                if wo.id in demand_wo_ids or wo.status not in ('released', 'in_progress'):
                    continue
                if target_wh is not None and wo.issue_warehouse_id != target_wh.id:
                    continue
                for line in (wo.materials or ()):
                    net_iss = max(0.0, float(line.issued_qty or 0) - float(line.returned_qty or 0))
                    rem = max(0.0, float(line.planned_qty or 0) - net_iss)
                    if rem > 1e-6:
                        allocation_map[line.material_id] = allocation_map.get(line.material_id, 0.0) + rem

        try:
            calc = run_mrp_calculation(
                demands=demands,
                bom_nodes=bom_nodes,
                material_profiles=material_profiles,
                stock_map=stock_map,
                in_transit_map=in_transit_map,
                allocation_map=allocation_map,
                include_in_transit=req.include_in_transit,
                include_safety_stock=req.include_safety_stock,
                include_allocations=req.include_allocations,
                today=date.today(),
                confirmed_purchase_plans=purchase_plans, unconfirmed_purchase_plans=pending_plans,
            )
        except ValueError as exc:
            return api_error(str(exc), 400)

        try:
            run_no = generate_order_no('MRP')
            run = MrpRun(
                run_no=run_no,
                scope_type=scope_type,
                source_ids_json=json.dumps(source_meta, ensure_ascii=False),
                warehouse_id=target_wh.id if target_wh else None,
                include_in_transit=bool(req.include_in_transit),
                include_safety_stock=bool(req.include_safety_stock),
                include_allocations=bool(req.include_allocations),
                status='computed',
                total_material_count=int(calc['summary']['total_material_count']),
                shortage_count=int(calc['summary']['shortage_count']),
                cycle_warning=bool(calc['cycle_warning']),
                operator_id=current_user.id,
                remark=(req.remark or '').strip()[:500] or None,
            )
            db.session.add(run)
            db.session.flush()

            for row in calc['items']:
                for plan in production_plans.get(row['material_id'], ()):
                    first = row['source_breakdown'][0]
                    used = sum(arrival['quantity'] for source in row['source_breakdown']
                               for arrival in source.get('arrivals', ())
                               if arrival.get('supply_kind') == plan['supply_kind'] and arrival['order_no'] == plan['order_no'])
                    confirmed = plan['receipt_date']
                    label = confirmed.isoformat() if confirmed else '未确认'
                    text = (f"{plan['supply_kind']} {plan['order_no']} 余 {plan['quantity']:g}，"
                            f"到仓日{label}，抵扣 {used:g}")
                    first.setdefault('production_supply', []).append(text)
                    row['remark'] = '；'.join(filter(None, (row.get('remark'), text)))
                db.session.add(MrpRunItem(
                    mrp_run_id=run.id,
                    material_id=row['material_id'],
                    unit_id=row.get('unit_id'),
                    bom_level=int(row['bom_level']),
                    supply_type=row['supply_type'],
                    gross_requirement=row['gross_requirement'],
                    on_hand_qty=row['on_hand_qty'],
                    allocated_qty=row['allocated_qty'],
                    in_transit_qty=row['in_transit_qty'],
                    safety_stock_qty=row['safety_stock_qty'],
                    net_requirement=row['net_requirement'],
                    suggested_qty=row['suggested_qty'],
                    required_date=row.get('required_date'),
                    suggested_order_date=row.get('suggested_order_date'),
                    pushed_qty=0.0,
                    source_breakdown_json=json.dumps(row['source_breakdown'], ensure_ascii=False),
                    remark=(row.get('remark') or '')[:200] or None,
                ))

            log_operation(
                '运行轻MRP算料',
                f'算料批次 {run_no}（范围：{MRP_SCOPE_LABELS.get(scope_type, scope_type)}，'
                f'共 {run.total_material_count} 项，缺料 {run.shortage_count} 项）',
                'mrp_run',
                run.id,
                commit=False,
            )
            log_audit(
                'create', 'mrp_run', run.id, target_name=run_no,
                new_data={'scope_type': scope_type, 'total': run.total_material_count, 'shortage': run.shortage_count},
                commit=False,
            )
            db.session.commit()
            return jsonify({
                'status': 'success',
                'msg': f'算料批次 {run_no} 计算完成，共分析 {run.total_material_count} 种物料，其中 {run.shortage_count} 项存在净缺口',
                'id': run.id,
                'run_no': run_no,
                'detail_url': url_for('mrp_detail', id=run.id),
            })
        except Exception as exc:
            db.session.rollback()
            return api_error(f'保存轻 MRP 算料结果失败: {exc}', 500)

    @app.route('/mrp/<int:id>')
    @require_role('admin', 'warehouse', 'production', 'purchase', 'finance')
    @login_required
    def mrp_detail(id):
        from sqlalchemy.orm import joinedload
        from app import (
            Department,
            Material,
            MrpRun,
            MrpRunItem,
            Supplier,
            get_active_warehouses,
            price_dimension_enabled,
        )

        run = MrpRun.query.options(
            joinedload(MrpRun.warehouse),
            joinedload(MrpRun.operator),
            joinedload(MrpRun.items).joinedload(MrpRunItem.material).joinedload(Material.unit),
            joinedload(MrpRun.items).joinedload(MrpRunItem.material).joinedload(Material.supplier),
            joinedload(MrpRun.items).joinedload(MrpRunItem.unit),
        ).get_or_404(id)

        only_shortage = (request.args.get('only_shortage', '1') or '1').strip() == '1'
        supply_filter = (request.args.get('supply_type') or '').strip()
        search = (request.args.get('search') or '').strip().lower()
        today = date.today()
        show_price = bool(price_dimension_enabled())

        all_items = list(run.items or ())
        display_rows = []
        summary = {
            'total_count': len(all_items),
            'shortage_count': 0,
            'purchase_shortage': 0,
            'manufacture_shortage': 0,
            'subcontract_shortage': 0,
            'urgent_count': 0,
        }

        for it in all_items:
            net_qty = float(it.net_requirement or 0)
            sug_qty = float(it.suggested_qty or 0)
            pushed = float(it.pushed_qty or 0)
            rem_push = round(max(0.0, sug_qty - pushed), 4)
            is_shortage = net_qty > 1e-6
            is_urgent = bool(is_shortage and rem_push > 1e-6 and it.suggested_order_date and it.suggested_order_date < today)
            if is_shortage:
                summary['shortage_count'] += 1
                if it.supply_type == 'purchase':
                    summary['purchase_shortage'] += 1
                elif it.supply_type == 'manufacture':
                    summary['manufacture_shortage'] += 1
                elif it.supply_type == 'subcontract':
                    summary['subcontract_shortage'] += 1
                if is_urgent:
                    summary['urgent_count'] += 1

            if only_shortage and not is_shortage:
                continue
            if supply_filter in MRP_SUPPLY_TYPE_LABELS and it.supply_type != supply_filter:
                continue
            mat = it.material
            code = (mat.code if mat else '') or ''
            name = (mat.name if mat else '') or ''
            spec = (mat.spec if mat else '') or ''
            if search and search not in code.lower() and search not in name.lower() and search not in spec.lower():
                continue

            try:
                sources = json.loads(it.source_breakdown_json or '[]')
            except Exception:
                sources = []

            ref_price = round(float(mat.price or 0), 2) if (show_price and mat) else None
            est_amount = round(rem_push * ref_price, 2) if ref_price is not None else None
            push_history = extract_mrp_item_push_history(
                run.source_ids_json,
                it.id,
                fallback_doc_type=it.pushed_doc_type,
                fallback_doc_id=it.pushed_doc_id,
                fallback_doc_no=it.pushed_doc_no,
                fallback_qty=pushed,
            )

            display_rows.append({
                'item': it,
                'remaining_pushable': rem_push,
                'is_shortage': is_shortage,
                'is_urgent': is_urgent,
                'sources': sources,
                'push_history': push_history,
                'ref_price': ref_price,
                'est_amount': est_amount,
            })

        return render_template(
            'mrp_detail.html',
            run=run,
            rows=display_rows,
            summary=summary,
            only_shortage=only_shortage,
            supply_filter=supply_filter,
            search=request.args.get('search', ''),
            warehouses=get_active_warehouses(),
            suppliers=Supplier.query.order_by(Supplier.name.asc()).all(),
            departments=Department.query.filter(Department.status == 'active').order_by(Department.name.asc()).all(),
            scope_labels=MRP_SCOPE_LABELS,
            status_labels=MRP_STATUS_LABELS,
            supply_labels=MRP_SUPPLY_TYPE_LABELS,
            push_doc_labels=MRP_PUSH_DOC_LABELS,
            show_price=show_price,
        )

    @app.route('/mrp/<int:id>/push_purchase_request', methods=['POST'])
    @require_role('admin', 'warehouse', 'production', 'purchase')
    @login_required
    @web_document_command_idempotent
    def mrp_push_purchase_request(id):
        from pydantic import ValidationError
        from sqlalchemy.orm import joinedload
        from app import (
            Material,
            MrpRun,
            MrpRunItem,
            PurchaseRequest,
            PurchaseRequestItem,
            _acquire_order_write_lock,
            api_error,
            generate_order_no,
            log_audit,
            log_operation,
            round_money_product,
            round_to_2_decimals,
        )

        run = MrpRun.query.options(
            joinedload(MrpRun.items).joinedload(MrpRunItem.material).joinedload(Material.unit),
            joinedload(MrpRun.items).joinedload(MrpRunItem.material).joinedload(Material.supplier),
        ).get_or_404(id)

        try:
            req = MrpPushPurchaseRequest.model_validate(request.get_json(silent=True) or {})
        except ValidationError as exc:
            return api_error(f'参数校验失败: {exc.errors()[0].get("msg", "参数无效")}', 400)

        try:
            expected_d = _parse_optional_date(req.expected_date, '期望到货日期')
        except ValueError as exc:
            return api_error(str(exc), 400)

        if run.status not in ('computed', 'partial_pushed'):
            return api_error('该算料批次已全部下推或状态不可下推', 400)

        run, locked = _acquire_order_write_lock(
            MrpRun,
            id,
            ('computed', 'partial_pushed'),
            [joinedload(MrpRun.items).joinedload(MrpRunItem.material).joinedload(Material.unit),
             joinedload(MrpRun.items).joinedload(MrpRunItem.material).joinedload(Material.supplier)],
        )
        if not locked:
            return api_error('算料批次状态已变化或正在被并发下推，请刷新后重试', 409)

        from services.project_bom_supply import project_mrp_scope

        try:
            source = json.loads(run.source_ids_json or '{}')
        except (TypeError, ValueError):
            source = {}
        if not isinstance(source, dict):
            source = {}
        scope = project_mrp_scope(source.get('sales_order_ids', []), source.get('work_order_ids', []))
        if scope:
            db.session.rollback()
            return jsonify(status='error', msg='该工程已使用工程 BOM，请按当前工程缺口生成请购',
                           url=url_for('project_bom_page', id=scope.contract_id)), 409

        urgency = (req.urgency or 'normal').strip() or 'normal'
        if urgency not in {'normal', 'urgent', 'emergency'}:
            urgency = 'normal'

        items_map = {it.id: it for it in (run.items or ())}
        items_dict_map = {iid: _mrp_item_to_dict(it) for iid, it in items_map.items()}
        ok, normalized, msg = validate_mrp_push_items(
            items_dict_map,
            [{'item_id': r.item_id, 'quantity': r.quantity} for r in req.items],
            'purchase_request',
        )
        if not ok:
            db.session.rollback()
            return api_error(msg, 400)

        if expected_d is None:
            dated = [r['required_date'] for r in normalized if r.get('required_date') is not None]
            expected_d = min(dated) if dated else None

        try:
            req_no = generate_order_no('PR')
            pr = PurchaseRequest(
                request_no=req_no,
                date=date.today(),
                applicant=(req.applicant or current_user.username or '')[:50],
                department=(req.department or '')[:50],
                urgency=urgency,
                expected_date=expected_d,
                reason=((req.reason or '').strip() or f'轻MRP算料下推（{run.run_no}）')[:200],
                remark=f'来源于轻MRP算料批次 {run.run_no}',
                status='pending',
                operator_id=current_user.id,
                total_amount=0.0,
            )
            db.session.add(pr)
            db.session.flush()

            total_amount = 0.0
            meta_obj = run.source_ids_json
            for row in normalized:
                mrp_it = items_map[row['item_id']]
                mat = mrp_it.material
                # validate_mrp_push_items 已按四位校验、合并，申请数量应与下推历史一致。
                qty = row['quantity']
                est_price = round_to_2_decimals(max(0.0, float(getattr(mat, 'price', 0) or 0)))
                try:
                    est_amount = round_money_product(qty, est_price)
                except ValueError:
                    est_amount = round_to_2_decimals(qty * est_price)
                total_amount = round_to_2_decimals(total_amount + est_amount)
                sup = mat.supplier if mat else None
                sources = json.loads(mrp_it.source_breakdown_json or '[]')
                terms = {(src.get('contract_no'), src.get('project_name')) for src in sources
                         if src.get('net_qty', src.get('qty', 0)) > 0}
                number, project = next(iter(terms)) if len(terms) == 1 else (None, None)
                db.session.add(PurchaseRequestItem(
                    contract_no=number or None, project_name=project if number else None,
                    purchase_request_id=pr.id,
                    material_id=mat.id,
                    material_code=mat.code,
                    material_name=mat.name,
                    spec=mat.spec or '',
                    quantity=qty,
                    unit_id=mat.unit_id,
                    estimated_price=est_price,
                    estimated_amount=est_amount,
                    supplier_id=sup.id if sup else None,
                    supplier_name=sup.name if sup else '',
                    remark=(f'MRP {run.run_no}，需料日 {mrp_it.required_date.isoformat()}'
                            if mrp_it.required_date else f'MRP {run.run_no}'),
                ))
                mrp_it.pushed_qty = round(float(mrp_it.pushed_qty or 0) + float(row['quantity']), 4)
                mrp_it.pushed_doc_type = 'purchase_request'
                mrp_it.pushed_doc_id = pr.id
                mrp_it.pushed_doc_no = req_no
                meta_obj = append_mrp_push_history(
                    meta_obj,
                    mrp_it.id,
                    doc_type='purchase_request',
                    doc_id=pr.id,
                    doc_no=req_no,
                    qty=float(row['quantity']),
                    supply_type=mrp_it.supply_type,
                )

            run.source_ids_json = json.dumps(meta_obj, ensure_ascii=False)
            pr.total_amount = total_amount
            run.status = compute_mrp_run_status(
                [{'suggested_qty': it.suggested_qty, 'pushed_qty': it.pushed_qty} for it in items_map.values()]
            )
            log_operation(
                'MRP下推采购申请',
                f'算料批次 {run.run_no} 生成待审采购申请 {req_no}（{len(normalized)} 项）',
                'purchase_request',
                pr.id,
                commit=False,
            )
            log_audit(
                'push_purchase_request', 'mrp_run', run.id, target_name=run.run_no,
                new_data={'request_no': req_no, 'line_count': len(normalized)},
                commit=False,
            )
            resp_payload = {
                'status': 'success',
                'msg': f'已生成待审采购申请草稿 {req_no}（共 {len(normalized)} 项物料）',
                'request_id': pr.id,
                'request_no': req_no,
                'detail_url': url_for('purchase_request_detail', id=pr.id),
            }
            stage_document_response(resp_payload)
            db.session.commit()
            return jsonify(resp_payload)
        except Exception as exc:
            db.session.rollback()
            return api_error(f'下推采购申请失败: {exc}', 500)

    @app.route('/mrp/<int:id>/push_work_order', methods=['POST'])
    @require_role('admin', 'warehouse', 'production')
    @login_required
    @web_document_command_idempotent
    def mrp_push_work_order(id):
        from pydantic import ValidationError
        from sqlalchemy.orm import joinedload
        from app import (
            Department,
            Material,
            MrpRun,
            MrpRunItem,
            Warehouse,
            WorkOrder,
            _acquire_order_write_lock,
            api_error,
            generate_order_no,
            log_audit,
            log_operation,
        )

        run = MrpRun.query.options(
            joinedload(MrpRun.items).joinedload(MrpRunItem.material).joinedload(Material.unit),
        ).get_or_404(id)

        try:
            req = MrpPushWorkOrderRequest.model_validate(request.get_json(silent=True) or {})
        except ValidationError as exc:
            return api_error(f'参数校验失败: {exc.errors()[0].get("msg", "参数无效")}', 400)

        if run.status not in ('computed', 'partial_pushed'):
            return api_error('该算料批次已全部下推或状态不可下推', 400)

        run, locked = _acquire_order_write_lock(
            MrpRun,
            id,
            ('computed', 'partial_pushed'),
            [joinedload(MrpRun.items).joinedload(MrpRunItem.material).joinedload(Material.unit)],
        )
        if not locked:
            return api_error('算料批次状态已变化或正在被并发下推，请刷新后重试', 409)

        issue_wh = db.session.get(Warehouse, req.issue_warehouse_id)
        receipt_wh = db.session.get(Warehouse, req.receipt_warehouse_id)
        if not issue_wh or issue_wh.status != 'active':
            db.session.rollback()
            return api_error('发料仓库不存在或已停用', 400)
        if not receipt_wh or receipt_wh.status != 'active':
            db.session.rollback()
            return api_error('入库仓库不存在或已停用', 400)
        if req.department_id is not None:
            dept = db.session.get(Department, req.department_id)
            if not dept or dept.status != 'active':
                db.session.rollback()
                return api_error('生产部门不存在或已停用', 400)

        items_map = {it.id: it for it in (run.items or ())}
        items_dict_map = {iid: _mrp_item_to_dict(it) for iid, it in items_map.items()}
        ok, normalized, msg = validate_mrp_push_items(
            items_dict_map,
            [{'item_id': r.item_id, 'quantity': r.quantity} for r in req.items],
            'work_order',
        )
        if not ok:
            db.session.rollback()
            return api_error(msg, 400)

        bom_nodes, default_bom_by_code = _load_active_bom_nodes()
        created = []
        meta_obj = run.source_ids_json
        try:
            for row in normalized:
                mrp_it = items_map[row['item_id']]
                mat = mrp_it.material
                plans = allocate_mrp_work_order_push(
                    mrp_it.source_breakdown_json, float(mrp_it.pushed_qty or 0), float(row['quantity']),
                    default_bom_by_code.get((mat.code or '').strip()), by_sales_line=True,
                )
                for (bom_id, sales_id, sales_line_id), quantity in plans:
                    if sales_line_id:
                        from app import SalesOrder, SalesOrderItem
                        sale, locked = _acquire_order_write_lock(SalesOrder, sales_id, 'confirmed')
                        if not locked or sale.shipment_status in ('shipped', 'closed'):
                            raise ValueError('来源销售订单已变化，请重新核对')
                        line = db.session.get(SalesOrderItem, sales_line_id, populate_existing=True)
                        if not line or line.sales_order_id != sales_id or line.material_id != mat.id:
                            raise ValueError('来源销售行已变化，请重新算料')
                        from services.work_order_service import sales_work_reservations
                        jobs = WorkOrder.query.filter_by(source_sales_order_item_id=line.id)
                        used = sales_work_reservations([line], jobs).get(line.id, 0)
                        available = max(0, round(line.quantity - (line.shipped_quantity or 0) - used, 4))
                        if quantity > available + 1e-6:
                            raise ValueError(f'{sale.order_no} 第 {line.id} 行最多可排 {available:g}，请核对已有工单')
                    if bom_id is not None and bom_id not in bom_nodes:
                        raise ValueError('本批算料的 BOM 已停用，请重新算料后下推')
                    wo_no = generate_order_no('WO')
                    wo = WorkOrder(
                        work_order_no=wo_no,
                        source_type='mrp',
                        source_sales_order_id=sales_id,
                        source_sales_order_item_id=sales_line_id,
                        material_id=mat.id,
                        bom_id=bom_id,
                        planned_quantity=quantity,
                        issue_warehouse_id=issue_wh.id,
                        receipt_warehouse_id=receipt_wh.id,
                        department_id=req.department_id,
                        planned_start_date=mrp_it.suggested_order_date,
                        planned_end_date=mrp_it.required_date,
                        status='draft',
                        operator_id=current_user.id,
                        remark=((req.remark or '').strip() or f'来源于轻MRP算料批次 {run.run_no}')[:500],
                    )
                    db.session.add(wo)
                    db.session.flush()

                    mrp_it.pushed_doc_type = 'work_order'
                    mrp_it.pushed_doc_id = wo.id
                    mrp_it.pushed_doc_no = wo_no
                    meta_obj = append_mrp_push_history(
                        meta_obj,
                        mrp_it.id,
                        doc_type='work_order',
                        doc_id=wo.id,
                        doc_no=wo_no,
                        qty=quantity,
                        supply_type=mrp_it.supply_type,
                    )
                    created.append({
                        'id': wo.id,
                        'work_order_no': wo_no,
                        'material_code': mat.code,
                        'quantity': wo.planned_quantity,
                        'detail_url': url_for('work_order_detail', id=wo.id),
                    })

                mrp_it.pushed_qty = round(float(mrp_it.pushed_qty or 0) + float(row['quantity']), 4)

            run.source_ids_json = json.dumps(meta_obj, ensure_ascii=False)
            run.status = compute_mrp_run_status(
                [{'suggested_qty': it.suggested_qty, 'pushed_qty': it.pushed_qty} for it in items_map.values()]
            )
            log_operation(
                'MRP下推生产工单',
                f'算料批次 {run.run_no} 生成 {len(created)} 张生产工单草稿',
                'mrp_run',
                run.id,
                commit=False,
            )
            log_audit(
                'push_work_order', 'mrp_run', run.id, target_name=run.run_no,
                new_data={'work_orders': [c['work_order_no'] for c in created]},
                commit=False,
            )
            resp_payload = {
                'status': 'success',
                'msg': f'已生成 {len(created)} 张生产工单草稿（{", ".join(c["work_order_no"] for c in created)}）',
                'created': created,
            }
            stage_document_response(resp_payload)
            db.session.commit()
            return jsonify(resp_payload)
        except ValueError as exc:
            db.session.rollback()
            return api_error(str(exc), 400)
        except Exception as exc:
            db.session.rollback()
            return api_error(f'下推生产工单失败: {exc}', 500)

    @app.route('/mrp/<int:id>/push_subcontract', methods=['POST'])
    @require_role('admin', 'warehouse', 'production')
    @login_required
    @web_document_command_idempotent
    def mrp_push_subcontract(id):
        from pydantic import ValidationError
        from sqlalchemy.orm import joinedload
        from app import (
            Material,
            MrpRun,
            MrpRunItem,
            SubcontractItem,
            SubcontractOrder,
            Supplier,
            Warehouse,
            _acquire_order_write_lock,
            api_error,
            generate_order_no,
            log_audit,
            log_operation,
        )

        run = MrpRun.query.options(
            joinedload(MrpRun.items).joinedload(MrpRunItem.material).joinedload(Material.unit),
        ).get_or_404(id)

        try:
            req = MrpPushSubcontractRequest.model_validate(request.get_json(silent=True) or {})
        except ValidationError as exc:
            return api_error(f'参数校验失败: {exc.errors()[0].get("msg", "参数无效")}', 400)

        if run.status not in ('computed', 'partial_pushed'):
            return api_error('该算料批次已全部下推或状态不可下推', 400)

        run, locked = _acquire_order_write_lock(
            MrpRun,
            id,
            ('computed', 'partial_pushed'),
            [joinedload(MrpRun.items).joinedload(MrpRunItem.material).joinedload(Material.unit)],
        )
        if not locked:
            return api_error('算料批次状态已变化或正在被并发下推，请刷新后重试', 409)

        supplier = db.session.get(Supplier, req.supplier_id)
        if not supplier:
            db.session.rollback()
            return api_error('所选委外供应商不存在', 400)
        wh = db.session.get(Warehouse, req.warehouse_id)
        if not wh or wh.status != 'active':
            db.session.rollback()
            return api_error('所选仓库不存在或已停用', 400)
        try:
            deadline_d = _parse_optional_date(req.deadline, '要求交期')
        except ValueError as exc:
            db.session.rollback()
            return api_error(str(exc), 400)

        items_map = {it.id: it for it in (run.items or ())}
        items_dict_map = {iid: _mrp_item_to_dict(it) for iid, it in items_map.items()}
        ok, normalized, msg = validate_mrp_push_items(
            items_dict_map,
            [{'item_id': r.item_id, 'quantity': r.quantity} for r in req.items],
            'subcontract_order',
        )
        if not ok:
            db.session.rollback()
            return api_error(msg, 400)

        if deadline_d is None:
            dated = [r['required_date'] for r in normalized if r.get('required_date') is not None]
            deadline_d = min(dated) if dated else None

        try:
            sc_no = generate_order_no('SC')
            sc = SubcontractOrder(
                order_no=sc_no,
                date=date.today(),
                supplier_id=supplier.id,
                contact=supplier.contact or '',
                phone=supplier.phone or '',
                deadline=deadline_d,
                operator_id=current_user.id,
                status='pending',
                total_amount=0.0,
                warehouse=wh.name,
                remark=((req.remark or '').strip() or f'来源于轻MRP算料批次 {run.run_no}')[:500],
            )
            db.session.add(sc)
            db.session.flush()

            meta_obj = run.source_ids_json
            for row in normalized:
                mrp_it = items_map[row['item_id']]
                mat = mrp_it.material
                db.session.add(SubcontractItem(
                    subcontract_order_id=sc.id,
                    material_id=mat.id,
                    unit_id=mat.unit_id,
                    quantity=round(float(row['quantity']), 4),
                ))
                mrp_it.pushed_qty = round(float(mrp_it.pushed_qty or 0) + float(row['quantity']), 4)
                mrp_it.pushed_doc_type = 'subcontract_order'
                mrp_it.pushed_doc_id = sc.id
                mrp_it.pushed_doc_no = sc_no
                meta_obj = append_mrp_push_history(
                    meta_obj,
                    mrp_it.id,
                    doc_type='subcontract_order',
                    doc_id=sc.id,
                    doc_no=sc_no,
                    qty=float(row['quantity']),
                    supply_type=mrp_it.supply_type,
                )

            run.source_ids_json = json.dumps(meta_obj, ensure_ascii=False)
            run.status = compute_mrp_run_status(
                [{'suggested_qty': it.suggested_qty, 'pushed_qty': it.pushed_qty} for it in items_map.values()]
            )
            log_operation(
                'MRP下推委外订单',
                f'算料批次 {run.run_no} 生成委外订单草稿 {sc_no}（{len(normalized)} 项）',
                'subcontract',
                sc.id,
                commit=False,
            )
            log_audit(
                'push_subcontract', 'mrp_run', run.id, target_name=run.run_no,
                new_data={'order_no': sc_no, 'line_count': len(normalized)},
                commit=False,
            )
            resp_payload = {
                'status': 'success',
                'msg': f'已生成委外加工订单草稿 {sc_no}（共 {len(normalized)} 项）',
                'order_id': sc.id,
                'order_no': sc_no,
                'detail_url': url_for('subcontract_detail', id=sc.id),
            }
            stage_document_response(resp_payload)
            db.session.commit()
            return jsonify(resp_payload)
        except Exception as exc:
            db.session.rollback()
            return api_error(f'下推委外订单失败: {exc}', 500)

    @app.route('/mrp/<int:id>/export')
    @require_role('admin', 'warehouse', 'production', 'purchase', 'finance')
    @login_required
    def mrp_export(id):
        from sqlalchemy.orm import joinedload
        from app import Material, MrpRun, MrpRunItem, price_dimension_enabled

        run = MrpRun.query.options(
            joinedload(MrpRun.warehouse),
            joinedload(MrpRun.items).joinedload(MrpRunItem.material).joinedload(Material.unit),
            joinedload(MrpRun.items).joinedload(MrpRunItem.unit),
        ).get_or_404(id)

        show_price = bool(price_dimension_enabled())
        only_shortage = (request.args.get('only_shortage', '1') or '1').strip() == '1'
        supply_filter = (request.args.get('supply_type') or '').strip()
        search = (request.args.get('search') or '').strip().lower()
        wb = Workbook()
        ws = wb.active
        ws.title = '轻MRP物料需求计划'
        headers = [
            '批次号', '仓库范围', '阶层', '物料编码', '物料名称', '规格型号', '单位',
            '供应属性', '毛需求', '现存量', '已分配占用', '在途数量', '安全库存',
            '净缺口', '建议补货量', '已下推量', '待下推量', '最早需求日期', '建议下单/开工日', '关联下推单号',
        ]
        if show_price:
            headers.extend(['参考单价', '预计缺口金额'])
        headers.append('备注')
        ws.append(headers)

        wh_label = run.warehouse.name if run.warehouse else '全部仓库'
        for it in (run.items or ()):
            net_q = float(it.net_requirement or 0)
            if only_shortage and net_q <= 1e-6:
                continue
            if supply_filter in MRP_SUPPLY_TYPE_LABELS and it.supply_type != supply_filter:
                continue
            mat = it.material
            if search:
                code_l = ((mat.code if mat else '') or '').lower()
                name_l = ((mat.name if mat else '') or '').lower()
                spec_l = ((mat.spec if mat else '') or '').lower()
                if search not in code_l and search not in name_l and search not in spec_l:
                    continue
            unit_name = it.unit.name if it.unit else (mat.unit.name if mat and mat.unit else '')
            sug_q = float(it.suggested_qty or 0)
            pushed_q = float(it.pushed_qty or 0)
            rem_q = round(max(0.0, sug_q - pushed_q), 4)
            hist_list = extract_mrp_item_push_history(
                run.source_ids_json,
                it.id,
                fallback_doc_type=it.pushed_doc_type,
                fallback_doc_id=it.pushed_doc_id,
                fallback_doc_no=it.pushed_doc_no,
                fallback_qty=pushed_q,
            )
            doc_nos_seen = []
            for h in hist_list:
                no = (h.get('doc_no') or '').strip()
                if no and no not in doc_nos_seen:
                    doc_nos_seen.append(no)
            joined_doc_nos = '、'.join(doc_nos_seen) if doc_nos_seen else (it.pushed_doc_no or '')
            row = [
                _excel_safe_text(run.run_no),
                _excel_safe_text(wh_label),
                f'L{it.bom_level}',
                _excel_safe_text(mat.code if mat else ''),
                _excel_safe_text(mat.name if mat else ''),
                _excel_safe_text(mat.spec if mat else ''),
                _excel_safe_text(unit_name),
                MRP_SUPPLY_TYPE_LABELS.get(it.supply_type, it.supply_type or ''),
                float(it.gross_requirement or 0),
                float(it.on_hand_qty or 0),
                float(it.allocated_qty or 0),
                float(it.in_transit_qty or 0),
                float(it.safety_stock_qty or 0),
                net_q,
                sug_q,
                pushed_q,
                rem_q,
                it.required_date.strftime('%Y-%m-%d') if it.required_date else '',
                it.suggested_order_date.strftime('%Y-%m-%d') if it.suggested_order_date else '',
                _excel_safe_text(joined_doc_nos),
            ]
            if show_price:
                p = round(float(mat.price or 0), 2) if mat else 0.0
                row.extend([p, round(rem_q * p, 2)])
            row.append(_excel_safe_text(it.remark or ''))
            ws.append(row)

        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return send_file(
            buf,
            as_attachment=True,
            download_name=f'{run.run_no}_物料需求计划_{date.today().strftime("%Y%m%d")}.xlsx',
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )

    @app.route('/mrp/<int:id>/delete', methods=['POST'])
    @require_role('admin', 'warehouse', 'production')
    @login_required
    def mrp_delete(id):
        from pydantic import ValidationError
        from sqlalchemy.orm import joinedload
        from app import MrpRun, _acquire_order_write_lock, api_error, log_audit, log_operation

        try:
            MrpActionRequest.model_validate(request.get_json(silent=True) or {})
        except ValidationError as exc:
            return api_error(f'参数校验失败: {exc.errors()[0].get("msg", "参数无效")}', 400)

        run = MrpRun.query.options(joinedload(MrpRun.items)).get_or_404(id)
        if any(float(it.pushed_qty or 0) > 1e-6 or it.pushed_doc_id for it in (run.items or ())):
            return api_error('该算料批次已下推生成关联单据，禁止删除', 400)

        run, locked = _acquire_order_write_lock(MrpRun, id, 'computed', [joinedload(MrpRun.items)])
        if not locked or any(float(it.pushed_qty or 0) > 1e-6 or it.pushed_doc_id for it in (run.items or ())):
            db.session.rollback()
            return api_error('该算料批次已下推或正在被并发处理，禁止删除', 409)

        run_no = run.run_no
        try:
            db.session.delete(run)
            log_operation('删除轻MRP批次', f'删除未下推的算料批次 {run_no}', 'mrp_run', id, commit=False)
            log_audit('delete', 'mrp_run', id, target_name=run_no, commit=False)
            db.session.commit()
            return jsonify({'status': 'success', 'msg': f'算料批次 {run_no} 已删除'})
        except Exception as exc:
            db.session.rollback()
            return api_error(f'删除算料批次失败: {exc}', 500)

    @app.route('/mrp/<int:id>/item/<int:item_id>/supply_type', methods=['POST'])
    @require_role('admin', 'warehouse', 'production')
    @login_required
    def mrp_override_item_supply_type(id, item_id):
        from pydantic import ValidationError
        from sqlalchemy.orm import joinedload
        from app import (
            Material,
            MrpRun,
            MrpRunItem,
            _acquire_order_write_lock,
            api_error,
            log_audit,
            log_operation,
        )

        try:
            req = MrpOverrideSupplyRequest.model_validate(request.get_json(silent=True) or {})
        except ValidationError as exc:
            return api_error(f'参数校验失败: {exc.errors()[0].get("msg", "参数无效")}', 400)

        run = MrpRun.query.get_or_404(id)
        if run.status not in ('computed', 'partial_pushed'):
            return api_error('仅未全部下推的算料批次允许临时调整供应属性', 400)

        run, locked = _acquire_order_write_lock(
            MrpRun,
            id,
            ('computed', 'partial_pushed'),
            [joinedload(MrpRun.items).joinedload(MrpRunItem.material)],
        )
        if not locked:
            return api_error('算料批次状态已变化或正在被并发处理，请刷新后重试', 409)

        target_item = next((it for it in (run.items or ()) if it.id == item_id), None)
        if target_item is None:
            db.session.rollback()
            return api_error('算料明细行不存在或不属于当前算料批次', 404)

        rem = round(max(0.0, float(target_item.suggested_qty or 0) - float(target_item.pushed_qty or 0)), 4)
        new_supply = (req.supply_type or '').strip().lower()
        ok, msg = can_override_mrp_item_supply_type(target_item.supply_type, new_supply, rem)
        if not ok:
            db.session.rollback()
            return api_error(msg, 400)

        old_supply = target_item.supply_type
        old_label = MRP_SUPPLY_TYPE_LABELS.get(old_supply, old_supply)
        new_label = MRP_SUPPLY_TYPE_LABELS.get(new_supply, new_supply)
        mat_code = target_item.material.code if target_item.material else str(target_item.material_id)
        reason_txt = (req.reason or '').strip()

        note = f'临时改属性:{old_label}→{new_label}' + (f'({reason_txt})' if reason_txt else '')
        prev_remark = (target_item.remark or '').strip()
        target_item.remark = (f'{prev_remark}；{note}' if prev_remark else note)[:200]
        target_item.supply_type = new_supply

        log_operation(
            'MRP临时调供应属性',
            f'批次 {run.run_no} 物料 {mat_code} 供应属性 {old_label} → {new_label}',
            'mrp_run',
            run.id,
            commit=False,
        )
        log_audit(
            'override_supply_type',
            'mrp_run',
            run.id,
            target_name=f'{run.run_no}:{mat_code}',
            old_data={'item_id': item_id, 'supply_type': old_supply},
            new_data={'item_id': item_id, 'supply_type': new_supply},
            reason=reason_txt or None,
            commit=False,
        )
        db.session.commit()
        return jsonify({
            'status': 'success',
            'msg': f'已将 {mat_code} 本批剩余需求临时调整为「{new_label}」（未修改物料主档案）',
            'supply_type': new_supply,
            'supply_label': new_label,
        })
