# -*- coding: utf-8 -*-
"""生产工单与关联领料/退料/完工产品入库单据的事务内同步与闸门守卫。"""
from __future__ import annotations

from datetime import date

from db import db
from services.work_order_service import recompute_work_order_state

_QTY_EPS = 1e-6


def check_work_order_allows_execution_change(work_order_id, *, action_label='完成/反提交单据'):
    """校验关联工单状态是否允许执行过账/反提交/修改已完成单据；返回 (ok, msg)。"""
    if not work_order_id:
        return True, ''
    from models import WorkOrder

    wo = db.session.get(WorkOrder, int(work_order_id))
    if wo is None:
        return True, ''
    if wo.status == 'draft':
        return False, f'关联生产工单 {wo.work_order_no} 尚未下达，请先下达工单'
    if wo.status == 'closed':
        return False, f'关联生产工单 {wo.work_order_no} 已结案，请先由管理员/仓管反结案后再{action_label}'
    return True, ''


def sync_work_order_execution_from_db(work_order_id):
    """在当前事务内从已完成关联单据重新聚合工单用料实绩、完工量及状态（只 flush 不 commit）。"""
    if not work_order_id:
        return None
    from sqlalchemy.orm import selectinload
    from models import (
        InOrder,
        InOrderItem,
        ProductionRequisition,
        ProductionRequisitionItem,
        WorkOrder,
        WorkOrderMaterial,
    )

    wo = WorkOrder.query.options(selectinload(WorkOrder.materials)).filter_by(id=int(work_order_id)).first()
    if wo is None or wo.status == 'draft':
        return wo

    # 1. 聚合全部已关联领料单（已完成记实 issued_quantity，未完成归 0）
    requisitions = (
        ProductionRequisition.query.options(selectinload(ProductionRequisition.items))
        .filter_by(work_order_id=wo.id)
        .all()
    )
    issued_by_mat = {}
    has_completed_req = False
    for req in requisitions:
        is_completed = req.status == 'completed'
        if is_completed:
            has_completed_req = True
        for item in (req.items or ()):
            qty = max(0.0, float(item.quantity or 0))
            if is_completed:
                item.issued_quantity = round(qty, 4)
                if item.material_id and qty > 0:
                    issued_by_mat[item.material_id] = round(issued_by_mat.get(item.material_id, 0.0) + qty, 4)
            else:
                item.issued_quantity = 0.0

    # 2. 聚合已完成「生产退料」与「完工产品入库」
    in_orders = (
        InOrder.query.options(selectinload(InOrder.items))
        .filter(
            InOrder.source_work_order_id == wo.id,
            InOrder.status == 'completed',
        )
        .all()
    )
    returned_by_mat = {}
    completed_qty = 0.0
    has_completed_in = False
    for indoc in in_orders:
        kind = (indoc.work_order_in_kind or '').strip()
        if kind == 'production_return':
            has_completed_in = True
            for item in (indoc.items or ()):
                qty = max(0.0, float(item.quantity or 0))
                if item.material_id and qty > 0:
                    returned_by_mat[item.material_id] = round(returned_by_mat.get(item.material_id, 0.0) + qty, 4)
        elif kind == 'finished_goods' or (not kind and indoc.business_type == '产品入库'):
            has_completed_in = True
            for item in (indoc.items or ()):
                if item.material_id == wo.material_id:
                    completed_qty = round(completed_qty + max(0.0, float(item.quantity or 0)), 4)

    # 3. 同步更新 WorkOrderMaterial 行（计划外超领自动补行；反提交清空计划外行）
    line_by_mat = {}
    for line in list(wo.materials or ()):
        mid = line.material_id
        line_by_mat[mid] = line
        new_issued = round(issued_by_mat.get(mid, 0.0), 4)
        new_returned = round(returned_by_mat.get(mid, 0.0), 4)
        line.issued_qty = new_issued
        line.returned_qty = new_returned
        if float(line.planned_qty or 0) <= _QTY_EPS and new_issued <= _QTY_EPS and new_returned <= _QTY_EPS:
            wo.materials.remove(line)
            db.session.delete(line)

    extra_mids = (set(issued_by_mat) | set(returned_by_mat)) - set(line_by_mat)
    for mid in sorted(extra_mids):
        new_issued = round(issued_by_mat.get(mid, 0.0), 4)
        new_returned = round(returned_by_mat.get(mid, 0.0), 4)
        if new_issued <= _QTY_EPS and new_returned <= _QTY_EPS:
            continue
        from models import Material

        mat = db.session.get(Material, mid)
        wo.materials.append(WorkOrderMaterial(
            material_id=mid,
            unit_id=mat.unit_id if mat else None,
            per_unit_qty=0.0,
            scrap_rate=0.0,
            planned_qty=0.0,
            issued_qty=new_issued,
            returned_qty=new_returned,
            remark='计划外超领',
        ))

    total_net_issued = sum(
        max(0.0, issued_by_mat.get(mid, 0.0) - returned_by_mat.get(mid, 0.0))
        for mid in (set(issued_by_mat) | set(returned_by_mat))
    )
    wo.completed_quantity = round(completed_qty, 4)

    next_status = recompute_work_order_state(
        wo.status,
        wo.planned_quantity,
        wo.completed_quantity,
        total_net_issued,
        has_completed_req or has_completed_in,
    )
    wo.status = next_status
    if wo.status != 'closed':
        if next_status in ('in_progress', 'completed'):
            if wo.actual_start_date is None:
                wo.actual_start_date = date.today()
        else:
            wo.actual_start_date = None
        if next_status == 'completed':
            if wo.actual_end_date is None:
                wo.actual_end_date = date.today()
        else:
            wo.actual_end_date = None

    db.session.flush()
    return wo
