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


def work_order_finished_receipt_remaining(work_order, *, exclude_id=None, include_pending=True):
    from models import InOrder, InOrderItem

    states = ('pending', 'completed') if include_pending else ('completed',)
    receipts = db.session.query(db.func.coalesce(db.func.sum(InOrderItem.quantity), 0)).join(InOrder).filter(
        InOrder.source_work_order_id == work_order.id,
        InOrder.status.in_(states),
        InOrderItem.material_id == work_order.material_id,
        db.or_(InOrder.work_order_in_kind == 'finished_goods',
               db.and_(db.func.coalesce(InOrder.work_order_in_kind, '') == '',
                       InOrder.business_type == '产品入库')),
    )
    if exclude_id is not None:
        receipts = receipts.filter(InOrder.id != exclude_id)
    return max(0, round(float(work_order.planned_quantity or 0) - float(receipts.scalar() or 0), 4))


def work_order_net_materials(work_order_id, *, excluding=None, changing_return=None):
    """Use only this work order’s posted movements. Drafts never qualify."""
    from models import InOrder, InOrderItem, ProductionRequisition, StockTransaction

    from models import WorkOrder
    from services.project_bom_supply import _contract_net, _contract_revision

    revision = _contract_revision(db.session.get(WorkOrder, work_order_id))
    if revision:
        return _contract_net(revision, excluding=excluding, changing_return=changing_return)
    movements = db.session.query(StockTransaction.material_id, db.func.sum(StockTransaction.quantity)).join(
        ProductionRequisition, ProductionRequisition.id == StockTransaction.reference_id,
    ).filter(
        StockTransaction.reference_type == 'requisition', ProductionRequisition.status == 'completed',
        ProductionRequisition.work_order_id == work_order_id, ProductionRequisition.id != (excluding or 0),
    ).group_by(StockTransaction.material_id)
    net = {mid: -quantity for mid, quantity in movements}
    returned = db.session.query(InOrderItem.material_id, db.func.sum(InOrderItem.quantity)).join(InOrder).filter(
        InOrder.source_work_order_id == work_order_id, InOrder.work_order_in_kind == 'production_return',
        InOrder.status == 'completed', InOrder.id != (changing_return or 0),
    ).group_by(InOrderItem.material_id)
    for mid, quantity in returned:
        net[mid] = round(net.get(mid, 0) - quantity, 4)
    from services.alternative_basis import _adjust
    _adjust([work_order_id], net={work_order_id: net}, excluding=excluding, changing_return=changing_return)
    return net


def _has_project_issue(current, net):
    return any(net.get(item.material_id, 0) > _QTY_EPS for item in current.items)


def _contract_finish_error(revision, *, work=None, quantity=0, exclude_receipt=None,
                           include_pending=False, excluding=None, changing_return=None, returns=None):
    """Block the last receipt on this work order, independent of sibling work orders."""
    from models import WorkOrder
    from models.master_data import Contract
    from services.project_bom import latest_project_bom
    from services.project_bom_supply import _contract_net, _revision_work_id

    cid = revision.contract_id
    db.session.get(Contract, cid, with_for_update=True)
    wid = _revision_work_id(revision)
    if not wid or (work and work.id != wid):
        return '工程领料的工单归属不明，请核对原单'
    row = db.session.get(WorkOrder, wid, with_for_update=True)
    if not row:
        return '来源工单不存在'
    current = latest_project_bom(cid, wid)
    if work is None and not (row.completed_quantity or row.status == 'completed'):
        return ''
    net = _contract_net(current, excluding=excluding, changing_return=changing_return)
    for mid, returned in (returns or {}).items():
        net[mid] = round(net.get(mid, 0) - returned, 4)
    if not _has_project_issue(current, net):
        return '本工单没有实际净领料，禁止完工入库，已有完工时也不能将净领料归零'
    remaining = work_order_finished_receipt_remaining(
        row, exclude_id=exclude_receipt, include_pending=include_pending)
    if remaining > quantity + _QTY_EPS:
        return ''
    missing = [f'{item.code} {item.name} 缺 {gap:g} {item.unit_name}'
               for item, gap in _missing_materials(current, net)]
    if missing:
        return '本工单最后一批完工须按本单总 BOM 逐项领齐，已全部完工也须保持领齐。' + '，'.join(missing)
    return ''


def _missing_materials(current, net):
    for item in current.items:
        gap = round(item.quantity - net.get(item.material_id, 0), 4)
        if gap > _QTY_EPS:
            yield item, gap


def _finish_material_error(work, quantity, *, exclude_id=None, include_pending=False):
    from services.project_bom_supply import _contract_revision

    revision = _contract_revision(work)
    if revision:
        return _contract_finish_error(revision, work=work, quantity=quantity,
                                      exclude_receipt=exclude_id, include_pending=include_pending)
    from services.project_bom_supply import project_work_order_contract
    from models.documents import ProjectBOMRevision
    cid = project_work_order_contract(work)
    if cid and ProjectBOMRevision.query.filter_by(contract_id=cid).first():
        return '本工单尚无明确归属的 BOM 总表，请先核对本单用料和领料'
    if not any(qty > _QTY_EPS for qty in work_order_net_materials(work.id).values()):
        return '本工单没有实际净领料，禁止完工入库。请先完成关联领料单'
    return ''


def _finish_guide(work, revision, remaining):
    """Read-only preview. Do not acquire the posting locks or reserve materials on GET."""
    from services.project_bom_supply import _contract_net, calculate_project_shortages

    if work.status == 'draft':
        return '请先核对计划并下达工单。', []
    if work.status == 'closed':
        return '工单已结案，不能再办理完工入库。', []
    if work.status not in ('released', 'in_progress', 'completed'):
        return '当前状态不能生成产品入库草稿。', []
    if not remaining:
        return '没有可新增的完工数量，请核对入库记录。', []
    if not work.material or work.material.status != 'active':
        return '成品不存在或已停用，请核对物料档案。', []
    if not work.receipt_warehouse or work.receipt_warehouse.status != 'active':
        return '入库仓不存在或已停用，请核对仓库档案。', []
    if not revision:
        return _finish_material_error(work, remaining, include_pending=True), []

    net = _contract_net(revision)
    gaps = list(_missing_materials(revision, net))
    if not _has_project_issue(revision, net):
        reason = '本工单没有实际净领料，暂不能完工。请先办理领料，草稿或已全部退回的领料不算实领。'
    elif gaps:
        unit = work.material.unit.name if work.material.unit else ''
        reason = f'暂不能办理最后 {remaining:g}{unit}完工入库。分批办理时，最后一批前须逐项领齐。'
    else:
        return '', []
    warehouse = work.issue_warehouse
    if not warehouse or warehouse.status != 'active':
        return reason + ' 发料仓无效，请先核对仓库。', []
    rows = calculate_project_shortages(revision, warehouse, work.planned_start_date or date.today())
    return reason, [(item, gap, rows[item.material_id]) for item, gap in gaps]


def _protect_finished_work(work_order_id, *, excluding=None, changing_return=None, quantities=None):
    from models import WorkOrder

    work = db.session.get(WorkOrder, work_order_id, with_for_update=True, populate_existing=True)
    from services.project_bom_supply import _contract_revision

    revision = _contract_revision(work)
    if revision:
        error = _contract_finish_error(revision, excluding=excluding, changing_return=changing_return,
                                       returns=quantities)
        return not error, error
    if not work or not (work.completed_quantity or work.status == 'completed'):
        return True, ''
    net = work_order_net_materials(work_order_id, excluding=excluding, changing_return=changing_return)
    if not any(qty - (quantities or {}).get(mid, 0) > _QTY_EPS for mid, qty in net.items()):
        return False, '工单已有完工入库，不能使净领料归零。请先核对并反提交相关完工入库单'
    return True, ''


def check_work_order_finished_receipt(order, *, include_pending=False):
    """Check a linked receipt inside the caller's locked transaction."""
    work_order_id = getattr(order, 'source_work_order_id', None)
    kind = getattr(order, 'work_order_in_kind', None)
    if not work_order_id or (kind != 'finished_goods' and (kind or order.business_type != '产品入库')):
        return ''
    from models import WorkOrder

    work_order = db.session.get(WorkOrder, work_order_id, with_for_update=True, populate_existing=True)
    if work_order is None:
        return '来源生产工单不存在'
    if order.business_type != '产品入库' or any(item.material_id != work_order.material_id for item in order.items):
        return '工单完工入库只允许登记该工单的成品物料'
    remaining = work_order_finished_receipt_remaining(
        work_order, exclude_id=order.id, include_pending=include_pending,
    )
    quantity = sum(float(item.quantity or 0) for item in order.items)
    if quantity - remaining > _QTY_EPS:
        return f'本次完工入库 {quantity:g} 超过工单剩余可入库量 {remaining:g}'
    if include_pending:
        # Legacy standalone draft edits validate capacity. Posting and creation always check net issues.
        from services.project_bom_supply import _contract_revision
        if not _contract_revision(work_order):
            return ''
    return _finish_material_error(work_order, quantity, exclude_id=order.id, include_pending=include_pending)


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

    db.session.flush()
    wo = (
        WorkOrder.query.options(selectinload(WorkOrder.materials))
        .filter_by(id=int(work_order_id))
        .populate_existing()
        .first()
    )
    if wo is None or wo.status == 'draft':
        return wo

    # 1. 聚合全部已关联领料单（已完成记实 issued_quantity，未完成归 0）
    requisitions = (
        ProductionRequisition.query.options(selectinload(ProductionRequisition.items))
        .filter_by(work_order_id=wo.id)
        .populate_existing()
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
        .populate_existing()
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

    from services.alternative_basis import _adjust
    _adjust([wo.id], issued=issued_by_mat, returned=returned_by_mat)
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
            remark='工单总 BOM 领料' if any(
                req.project_bom_revision_id and req.status == 'completed'
                and any(item.material_id == mid for item in req.items) for req in requisitions
            ) else '计划外超领',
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


def check_work_order_requisition_over_issue(requisition, candidate_items=None, *, over_issue_reason=None):
    """工单关联领料单保存/过账真闸：超计划或计划外领料必须填写超领原因，返回 (ok, is_over_issue, msg)。"""
    if getattr(requisition, 'project_bom_revision_id', None):
        from services.project_bom_supply import validate_project_requisition
        error = validate_project_requisition(requisition)
        return not error, False, error
    work_order_id = getattr(requisition, 'work_order_id', None) if requisition is not None else None
    if not work_order_id:
        return True, False, ''

    ok_status, status_msg = check_work_order_allows_execution_change(work_order_id, action_label='保存或完成领料')
    if not ok_status:
        return False, False, status_msg

    from sqlalchemy.orm import selectinload
    from models import Material, ProductionRequisition, WorkOrder
    from services.work_order_service import validate_work_order_issue_request

    db.session.flush()
    wo = (
        WorkOrder.query.options(selectinload(WorkOrder.materials))
        .filter_by(id=int(work_order_id))
        .populate_existing()
        .first()
    )
    if wo is None:
        return True, False, ''

    from services.alternative_basis import _logical, _adjust
    if candidate_items is None:
        req_items = [
            dict(zip(('material_id', 'quantity'), _logical(item)))
            for item in (getattr(requisition, 'items', None) or ())
            if getattr(item, 'material_id', None)
        ]
    else:
        req_items = [
            {'material_id': row.get('material_id'), 'quantity': float(row.get('quantity') or 0)}
            for row in candidate_items
            if row.get('material_id')
        ]

    # 聚合工单最新已完成实领/实退（兼容单据增删行后实绩口径）
    completed_reqs = (
        ProductionRequisition.query.options(selectinload(ProductionRequisition.items))
        .filter(
            ProductionRequisition.work_order_id == wo.id,
            ProductionRequisition.status == 'completed',
            ProductionRequisition.id != getattr(requisition, 'id', 0),
        )
        .populate_existing()
        .all()
    )
    issued_by_mat = {}
    for pr in completed_reqs:
        for item in (pr.items or ()):
            if item.material_id and float(item.quantity or 0) > 0:
                issued_by_mat[item.material_id] = issued_by_mat.get(item.material_id, 0.0) + float(item.quantity or 0)

    pending_reqs = (
        ProductionRequisition.query.options(selectinload(ProductionRequisition.items))
        .filter(
            ProductionRequisition.work_order_id == wo.id,
            ProductionRequisition.status == 'pending',
            ProductionRequisition.id != getattr(requisition, 'id', 0),
        )
        .populate_existing()
        .all()
    )
    pending_by_mat = {}
    for pr in pending_reqs:
        for item in (pr.items or ()):
            if item.material_id and float(item.quantity or 0) > 0:
                pending_by_mat[item.material_id] = pending_by_mat.get(item.material_id, 0.0) + float(item.quantity or 0)

    _adjust([wo.id], issued=issued_by_mat, pending=pending_by_mat, excluding=getattr(requisition, 'id', None))
    material_map = {
        line.material_id: {
            'material_id': line.material_id,
            'planned_qty': float(line.planned_qty or 0),
            'issued_qty': issued_by_mat.get(line.material_id, float(line.issued_qty or 0)),
            'returned_qty': float(line.returned_qty or 0),
        }
        for line in (wo.materials or ())
    }
    reason_val = over_issue_reason if over_issue_reason is not None else getattr(requisition, 'over_issue_reason', '')
    ok, is_over_issue, msg = validate_work_order_issue_request(
        req_items,
        material_map,
        pending_by_mat,
        requisition_kind=getattr(requisition, 'requisition_kind', 'standard') or 'standard',
        over_issue_reason=reason_val or '',
    )
    if not ok:
        # 把物料编码拼进报错便于人工定位
        for row in req_items:
            mid = row.get('material_id')
            line = material_map.get(mid)
            if line is None or (
                max(0.0, line['issued_qty'] - line['returned_qty'])
                + pending_by_mat.get(mid, 0.0)
                + sum(r['quantity'] for r in req_items if r['material_id'] == mid)
                > line['planned_qty'] + _QTY_EPS
            ):
                mat = db.session.get(Material, mid) if mid else None
                code = mat.code if mat else str(mid)
                return False, is_over_issue, f'物料 {code} 触发超领或计划外领料：{msg}'
        return False, is_over_issue, msg
    return True, is_over_issue, ''


def _direct_return_filter(requisition):
    """Prefer the receipt FK. Reserve old unlinked documents only for their exact source boundary."""
    from sqlalchemy import and_, or_
    from models import InOrder
    prefix = f'生产退料：原领料单 {requisition.req_no}'
    return or_(
        InOrder.source_project_requisition_id == requisition.id,
        and_(InOrder.source_project_requisition_id.is_(None),
             or_(InOrder.purpose == prefix, InOrder.purpose.startswith(prefix + ' /', autoescape=True))),
    )


def check_work_order_return_remaining(in_order):
    """生产退料防超退真闸：关联工单退料与领料单直推退料均不得超过已实领净余量，返回 (ok, msg)。"""
    if in_order is None:
        return True, ''
    from sqlalchemy.orm import selectinload
    from models import InOrder, Material, ProductionRequisition

    wo_id = getattr(in_order, 'source_work_order_id', None)
    kind = (getattr(in_order, 'work_order_in_kind', None) or '').strip()
    purpose = (getattr(in_order, 'purpose', None) or '').strip()
    project_request_id = getattr(in_order, 'source_project_requisition_id', None)

    db.session.flush()
    current_by_mat = {}
    for item in (getattr(in_order, 'items', None) or ()):
        qty = float(getattr(item, 'quantity', 0) or 0)
        mid = getattr(item, 'material_id', None)
        if mid and qty > 0:
            current_by_mat[mid] = round(current_by_mat.get(mid, 0.0) + qty, 4)
    if not current_by_mat:
        return True, ''

    logical_return = current_by_mat
    if project_request_id:
        source = db.session.get(ProductionRequisition, project_request_id)
        if not source or source.status != 'completed' or source.work_order_id != wo_id:
            return False, '来源领料单已变化，请核对'
        if in_order.business_type != '其他入库' or (wo_id and kind != 'production_return'):
            return False, '领料退回必须保留原退料类型及工单'
        from services.alternative_basis import _returned
        logical_return = _returned(source, current_by_mat)
        if source.project_bom_revision_id:
            from models.documents import ProjectBOMRevision
            revision = db.session.get(ProjectBOMRevision, source.project_bom_revision_id)
            if not revision:
                return False, '来源工程领料已变化，请刷新'
            error = _contract_finish_error(revision, changing_return=in_order.id, returns=logical_return)
            if error:
                return False, error
    if wo_id and kind == 'production_return' and not (project_request_id and source.project_bom_revision_id):
        allowed, reason = _protect_finished_work(wo_id, changing_return=in_order.id, quantities=logical_return)
        if not allowed:
            return False, reason

    # 分支 1：关联生产工单的退料入库（work_order_in_kind == 'production_return'）
    if wo_id and kind == 'production_return':
        issued_by_mat = {}
        completed_reqs = (
            ProductionRequisition.query.options(selectinload(ProductionRequisition.items))
            .filter(
                ProductionRequisition.work_order_id == int(wo_id),
                ProductionRequisition.status == 'completed',
            )
            .populate_existing()
            .all()
        )
        for pr in completed_reqs:
            for item in (pr.items or ()):
                if not project_request_id and item.substitution and item.material_id in current_by_mat:
                    return False, '替代料请从原领料单明细退回'
                qty = float(item.quantity or 0)
                if item.material_id and qty > 0:
                    issued_by_mat[item.material_id] = round(issued_by_mat.get(item.material_id, 0.0) + qty, 4)

        other_returned = {}
        other_returns = (
            InOrder.query.options(selectinload(InOrder.items))
            .filter(
                InOrder.source_work_order_id == int(wo_id),
                InOrder.work_order_in_kind == 'production_return',
                InOrder.status == 'completed',
                InOrder.id != getattr(in_order, 'id', 0),
            )
            .populate_existing()
            .all()
        )
        for doc in other_returns:
            for item in (doc.items or ()):
                qty = float(item.quantity or 0)
                if item.material_id and qty > 0:
                    other_returned[item.material_id] = round(other_returned.get(item.material_id, 0.0) + qty, 4)

        for mid, req_qty in current_by_mat.items():
            remain = max(0.0, round(issued_by_mat.get(mid, 0.0) - other_returned.get(mid, 0.0), 4))
            if req_qty > remain + _QTY_EPS:
                mat = db.session.get(Material, mid)
                code = mat.code if mat else str(mid)
                return False, f'物料 {code} 退料数量({req_qty:g})超过关联工单剩余可退数量({remain:g})'

    # 新退料即使修改用途，也按原领料单单独限量。历史无关联草稿不得从文字推断归属。
    if project_request_id:
        orig_req = source
        orig_req_no = source.req_no
        if (source.warehouse != in_order.warehouse or
                (source.location or '') != (in_order.location or '')):
            return False, '退料必须使用原领料单的仓库及库位'
        orig_issued = {}
        for item in (orig_req.items or ()):
            qty = float(item.quantity or 0)
            if item.material_id and qty > 0:
                orig_issued[item.material_id] = round(orig_issued.get(item.material_id, 0.0) + qty, 4)
        other_returned = {}
        other_returns = (
            InOrder.query.options(selectinload(InOrder.items))
            .filter(
                _direct_return_filter(orig_req),
                InOrder.status.in_(('pending', 'completed')),
                InOrder.id != getattr(in_order, 'id', 0),
            )
            .populate_existing()
            .all()
        )
        for doc in other_returns:
            for item in (doc.items or ()):
                qty = float(item.quantity or 0)
                if item.material_id and qty > 0:
                    other_returned[item.material_id] = round(other_returned.get(item.material_id, 0.0) + qty, 4)
        for mid, req_qty in current_by_mat.items():
            remain = max(0.0, round(orig_issued.get(mid, 0.0) - other_returned.get(mid, 0.0), 4))
            if req_qty > remain + _QTY_EPS:
                mat = db.session.get(Material, mid)
                code = mat.code if mat else str(mid)
                return False, f'物料 {code} 退料数量({req_qty:g})超过原领料单 {orig_req_no} 剩余可退数量({remain:g})'

    elif purpose.startswith('生产退料：原领料单 '):
        return False, '历史退料缺少原领料单关联，请按原凭证核对'

    return True, ''


def check_work_order_requisition_revert_allowed(requisition):
    """反提交领料单对称防呆：扣除本单实领后不得低于关联工单或原领料单已完成退料量，返回 (ok, msg)。"""
    if requisition is None:
        return True, ''
    from sqlalchemy.orm import selectinload
    from models import InOrder, Material, ProductionRequisition

    db.session.flush()
    if getattr(requisition, 'project_bom_revision_id', None):
        from models.documents import ProjectBOMRevision
        revision = db.session.get(ProjectBOMRevision, requisition.project_bom_revision_id)
        if not revision:
            return False, '工程 BOM 版本不存在，请核对'
        error = _contract_finish_error(revision, excluding=requisition.id)
        if error:
            return False, error
    this_by_mat = {}
    for item in (getattr(requisition, 'items', None) or ()):
        qty = float(getattr(item, 'quantity', 0) or 0)
        mid = getattr(item, 'material_id', None)
        if mid and qty > 0:
            this_by_mat[mid] = round(this_by_mat.get(mid, 0.0) + qty, 4)
    if not this_by_mat:
        return True, ''

    if InOrder.query.filter(_direct_return_filter(requisition),
                            InOrder.status.in_(('pending', 'completed'))).first():
        return False, f'领料单 {requisition.req_no} 存在关联退料，请先处理退料单后再反提交领料'

    # 2) 若关联生产工单，确保扣除本单实领后 剩余实领 >= 累计已完成退料
    wo_id = getattr(requisition, 'work_order_id', None)
    if wo_id:
        other_issued = {}
        other_reqs = (
            ProductionRequisition.query.options(selectinload(ProductionRequisition.items))
            .filter(
                ProductionRequisition.work_order_id == int(wo_id),
                ProductionRequisition.status == 'completed',
                ProductionRequisition.id != getattr(requisition, 'id', 0),
            )
            .populate_existing()
            .all()
        )
        for pr in other_reqs:
            for item in (pr.items or ()):
                qty = float(item.quantity or 0)
                if item.material_id and qty > 0:
                    other_issued[item.material_id] = round(other_issued.get(item.material_id, 0.0) + qty, 4)

        wo_returned = {}
        wo_ret_docs = (
            InOrder.query.options(selectinload(InOrder.items))
            .filter(
                InOrder.source_work_order_id == int(wo_id),
                InOrder.work_order_in_kind == 'production_return',
                InOrder.status == 'completed',
            )
            .populate_existing()
            .all()
        )
        for doc in wo_ret_docs:
            for item in (doc.items or ()):
                qty = float(item.quantity or 0)
                if item.material_id and qty > 0:
                    wo_returned[item.material_id] = round(wo_returned.get(item.material_id, 0.0) + qty, 4)

        for mid, ret_qty in wo_returned.items():
            if ret_qty > other_issued.get(mid, 0.0) + _QTY_EPS:
                mat = db.session.get(Material, mid)
                code = mat.code if mat else str(mid)
                return False, f'物料 {code} 已退料 {ret_qty:g}，反提交本领料单后将导致剩余实领({other_issued.get(mid, 0.0):g})小于已退料，请先反提交对应退料单'
        return _protect_finished_work(wo_id, excluding=requisition.id)
    return True, ''
