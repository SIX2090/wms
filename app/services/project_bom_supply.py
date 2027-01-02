"""Live procurement and warehouse quantities for a contract project."""
from collections import defaultdict
from datetime import date

from sqlalchemy.orm import joinedload

from db import db
from models.documents import (
    InOrder, ProductionRequisition, ProductionRequisitionItem, PurchaseOrder,
    PurchaseOrderItem, PurchaseRequest, PurchaseRequestItem, SalesOrder, SalesOrderItem, WorkOrder,
)
from models.inventory import StockTransaction
from models.master_data import Contract, Material
from models.documents import ProjectBOMRevision
from services.project_bom import _bom_works, _work_versions, latest_project_bom, project_work_order_contract
from services.purchase_fulfillment import (
    _purchase_commitment_posted, purchase_delivery_split, purchase_return_disposition_totals,
)


def _has_engineering_plan(contract_id):
    return bool(contract_id and ProjectBOMRevision.query.filter_by(contract_id=contract_id).first())


def project_mrp_scope(sales_ids, work_ids):
    """Find an engineering demand already covered by the project BOM entry."""
    if not sales_ids and not work_ids:
        return None
    contract_ids = {order.contract_id for order in SalesOrder.query.filter(SalesOrder.id.in_(sales_ids)).all()
                    if order.contract_id}
    contract_ids.update(row.contract_id for row in SalesOrderItem.query.filter(
        SalesOrderItem.sales_order_id.in_(sales_ids), SalesOrderItem.contract_id.isnot(None),
    ).all())
    contract_ids.update(contract_id for work_order in WorkOrder.query.filter(WorkOrder.id.in_(work_ids)).all()
                        if (contract_id := project_work_order_contract(work_order)))
    if contract_ids:
        return db.session.query(ProjectBOMRevision.contract_id).filter(
            ProjectBOMRevision.contract_id.in_(contract_ids),
        ).order_by(ProjectBOMRevision.contract_id).first()


def _revision_work_id(revision):
    if revision.work_order_id:
        return revision.work_order_id
    works = _bom_works(revision.contract_id)
    return works[0].id if len(works) == 1 else None


def _project_issue_source(contract_id, wid):
    version = db.and_(ProjectBOMRevision.contract_id == contract_id,
                      db.or_(ProjectBOMRevision.work_order_id == wid,
                             ProjectBOMRevision.work_order_id.is_(None)))
    if wid is None:
        return db.and_(ProductionRequisition.work_order_id.is_(None), version)
    return db.and_(ProductionRequisition.work_order_id == wid,
                   db.or_(ProductionRequisition.project_bom_revision_id.is_(None), version))


def _net_issued(revision, *, excluding=None, changing_return=None):
    wid = _revision_work_id(revision)
    contract_id = revision.contract_id
    issued = db.session.query(StockTransaction.material_id, db.func.sum(StockTransaction.quantity)).join(
        ProductionRequisition, ProductionRequisition.id == StockTransaction.reference_id,
    ).outerjoin(ProjectBOMRevision, ProductionRequisition.project_bom_revision_id == ProjectBOMRevision.id).filter(
        _project_issue_source(contract_id, wid), StockTransaction.reference_type == 'requisition',
        ProductionRequisition.status == 'completed', ProductionRequisition.id != (excluding or 0),
    ).group_by(StockTransaction.material_id).all()
    returned = db.session.query(StockTransaction.material_id, db.func.sum(StockTransaction.quantity)).join(
        InOrder, InOrder.id == StockTransaction.reference_id,
    ).outerjoin(ProductionRequisition, ProductionRequisition.id == InOrder.source_project_requisition_id).outerjoin(
        ProjectBOMRevision, ProductionRequisition.project_bom_revision_id == ProjectBOMRevision.id,
    ).filter(
        StockTransaction.reference_type == 'in_order', InOrder.status == 'completed',
        InOrder.id != (changing_return or 0),
        db.or_(_project_issue_source(contract_id, wid),
               db.and_(wid is not None, InOrder.source_project_requisition_id.is_(None),
                       InOrder.work_order_in_kind == 'production_return',
                       InOrder.source_work_order_id == wid)),
    ).group_by(StockTransaction.material_id).all()
    from services.alternative_basis import _adjust
    sent, back = {mid: round(-qty, 2) for mid, qty in issued}, dict(returned)
    _adjust([wid] if wid else [], issued=sent, returned=back, excluding=excluding, changing_return=changing_return)
    return sent, back


def _contract_revision(work):
    contract_id = project_work_order_contract(work) if work else None
    return latest_project_bom(contract_id, work.id) if contract_id else None


def _contract_net(revision, **exclude):
    issued, returned = _net_issued(revision, **exclude)
    return {mid: round(value - returned.get(mid, 0), 2) for mid, value in issued.items()}


def _contract_material_lines(work, fallback, cache=None):
    """Display only the selected work order’s current plan and actual movements."""
    cid = project_work_order_contract(work)
    if not cid:
        return fallback
    if cache is not None and work.id in cache:
        return cache[work.id] if cache[work.id] is not None else fallback
    revision = latest_project_bom(cid, work.id)
    result = None
    if revision:
        balances = project_issue_quantities(revision)
        lines = {item.material_id: item for item in revision.items}
        result = []
        for mid, balance in sorted(balances.items()):
            item = lines.get(mid)
            if not item and not (balance['issued'] or balance['returned']):
                continue
            removed = None if item else db.session.get(Material, mid)
            source = item or removed
            result.append(dict(material_id=mid, material_code=source.code if source else str(mid),
                               material_name=source.name if source else '原物料', spec=source.spec if source else '',
                               unit=item.unit_name if item else '', unit_id=source.unit_id if source else None,
                               per_unit_qty=None, scrap_rate=None, planned_qty=balance['total'],
                               issued_qty=balance['issued'], returned_qty=balance['returned'],
                               project_version=revision.number, pending_issue=balance['pending_issue']))
    if cache is not None:
        cache[work.id] = result
    return result if result is not None else fallback


def _pending_issues(revision, exclude_id):
    contract_id, wid = revision.contract_id, _revision_work_id(revision)
    return dict(db.session.query(
        ProductionRequisitionItem.material_id, db.func.sum(ProductionRequisitionItem.quantity),
    ).join(ProductionRequisition).outerjoin(
        ProjectBOMRevision, ProductionRequisition.project_bom_revision_id == ProjectBOMRevision.id,
    ).filter(
        _project_issue_source(contract_id, wid), ProductionRequisition.status == 'pending',
        ProductionRequisition.id != (exclude_id or 0),
    ).group_by(ProductionRequisitionItem.material_id).all())


def project_issue_quantities(revision, *, exclude_id=None):
    issued, returned = _net_issued(revision)
    pending = _pending_issues(revision, exclude_id)
    from services.alternative_basis import _adjust
    wid = _revision_work_id(revision)
    _adjust([wid] if wid else [], pending=pending, excluding=exclude_id)
    desired = {row.material_id: row.quantity for row in revision.items}
    return {mid: _issue_balance(desired.get(mid, 0), issued.get(mid, 0), returned.get(mid, 0), pending.get(mid, 0))
            for mid in desired.keys() | issued.keys() | returned.keys() | pending.keys()}


def _issue_balance(total, issued, returned, pending):
    net = round(issued - returned, 2)
    return dict(total=total, issued=issued, returned=returned, net=net, pending_issue=pending,
                still_needed=max(0, round(total - net, 2)),
                available_to_issue=max(0, round(total - net - pending, 2)),
                surplus=max(0, round(net - total, 2)))


def _project_request_lines(contract_id):
    return PurchaseRequestItem.query.join(PurchaseRequest).join(
        ProjectBOMRevision, PurchaseRequestItem.project_bom_revision_id == ProjectBOMRevision.id,
    ).filter(ProjectBOMRevision.contract_id == contract_id)


def _project_purchase_facts(revision):
    """按原工单版本链一次取齐采购、实收退和确认到仓基数。"""
    from services.purchase_execution import _purchase_completed_receipts_subquery

    versions = _work_versions(revision.contract_id, _revision_work_id(revision)).with_entities(ProjectBOMRevision.id)
    lines_query = _project_request_lines(revision.contract_id).filter(
        PurchaseRequestItem.project_bom_revision_id.in_(versions))
    requests = {line.id: line for line in lines_query.options(
        joinedload(PurchaseRequestItem.purchase_request)).order_by(PurchaseRequestItem.id)}
    if not requests:
        return {}, []
    lines = db.session.query(PurchaseOrderItem, PurchaseOrder).join(PurchaseOrder).options(
        joinedload(PurchaseOrder.supplier),
    ).filter(
        PurchaseOrderItem.purchase_request_item_id.in_(requests),
        PurchaseOrder.status.in_(('pending', 'partial', 'completed', 'closed')),
    ).order_by(PurchaseOrderItem.id).all()
    order_ids = {order.id for _, order in lines}
    received = {}
    if order_ids:
        receipts = _purchase_completed_receipts_subquery(order_ids=order_ids, deduct_returns=True)
        received = {row.item_id: row for row in db.session.query(receipts)}
    promises = _purchase_commitment_posted()
    destination_posted = dict(db.session.query(promises.c.item_id, promises.c.posted).filter(
        promises.c.item_id.in_([line.id for line, _ in lines if line.confirmed_receipt_date]),
    ).all())
    today = date.today()
    facts = []
    for line, order in lines:
        receipt = received.get(line.id)
        posted = receipt.received_quantity if receipt else 0
        ended = (receipt.terminated_quantity or 0) if receipt else 0
        returned = (receipt.returned_quantity or 0) if receipt else 0
        outstanding = max(0, round(line.quantity - posted - ended, 4)) if order.status in ('pending', 'partial') else 0
        split = purchase_delivery_split(line, order.expected_date, outstanding, destination_posted.get(line.id, 0), today)
        facts.append((line, order, posted, ended, returned, outstanding, split))
    return requests, facts


def _purchase_coverage(revision, warehouse, required_date):
    requests, facts = _project_purchase_facts(revision)
    if not requests:
        return {}
    warehouse_id = warehouse.id
    today = date.today()
    replacements = purchase_return_disposition_totals([entry[0].id for entry in facts], 'replace') if facts else {}
    converted = defaultdict(float)
    coverage = defaultdict(_empty_supply)
    for line, order, posted, ended, _, outstanding, split in facts:
        request = requests[line.purchase_request_item_id]
        converted[request.id] += line.quantity
        covered = coverage[line.material_id]
        covered['received'] += posted
        covered['ordered'] += line.quantity
        covered['terminated'] += ended
        if order.status not in ('pending', 'partial'):
            continue
        arrival_date = split['confirmed_due']
        eligible = (line.confirmed_warehouse_id == warehouse_id and order.supplier_id
                    and arrival_date and today <= arrival_date <= required_date)
        promised = split['promised_quantity']
        confirmed = promised if eligible else 0
        due = split['expected_date']
        covered['unconfirmed'] += split['unconfirmed_remaining']
        covered['overdue'] += split['overdue_quantity']
        covered['replacement'] += min(outstanding, replacements.get(line.id, 0))
        if outstanding:
            covered['open_orders'].append(dict(
                id=order.id, number=order.order_no, vendor=order.supplier.name if order.supplier else '待核对',
                ordered=line.quantity, remaining=outstanding, due=due.isoformat() if due else '未确定',
                eligible=confirmed, confirmed=promised, warehouse_id=line.confirmed_warehouse_id,
            ))
        covered['inbound'] += confirmed
        covered['other_supply'] += outstanding - confirmed
    for request in requests.values():
        if request.purchase_request.status not in ('pending', 'approved'):
            continue
        remaining = max(0, round(request.quantity - converted[request.id], 2))
        if request.project_warehouse_id == warehouse_id:
            coverage[request.material_id]['unordered'] += remaining
        else:
            coverage[request.material_id]['other_supply'] += remaining
    return coverage


def _empty_supply():
    return dict(unordered=0, inbound=0, other_supply=0, received=0, ordered=0, terminated=0,
                replacement=0, unconfirmed=0, overdue=0, open_orders=[])


def _single_project(revision, warehouse, required_date):
    from services.stock_primitives import get_committed_quantities, get_warehouse_stock_quantities_for_materials

    balances = project_issue_quantities(revision)
    coverage = _purchase_coverage(revision, warehouse, required_date)
    material_ids = balances.keys() | coverage.keys()
    stock = get_warehouse_stock_quantities_for_materials(warehouse, material_ids=material_ids)
    committed = get_committed_quantities(warehouse.id)
    result = {}
    for material_id in material_ids:
        usage = balances.get(material_id) or _issue_balance(0, 0, 0, 0)
        supply = coverage.get(material_id) or _empty_supply()
        available = max(0, round(stock.get(material_id, 0) - committed.get(material_id, 0), 2))
        result[material_id] = {**usage, **supply, 'on_hand': stock.get(material_id, 0),
                               **_project_purchase_balance(usage, supply, available)}
    return result


def shared_project_balances(projects):
    """Allocate only the current simulation. Never reserve stock or share project orders."""
    used = defaultdict(float)
    for project in sorted(projects, key=lambda p: (p['due'] or date.max, p['delivery'] or date.max, p['number'], p.get('wid') or 0)):
        for mid, row in project['rows'].items():
            available = max(0, round(row['stock'] - used[mid], 2))
            need = max(0, round(row['total'] - row['net'] - row['unordered'] - row['inbound'], 2))
            allocated = min(available, need)
            gap = round(need - allocated, 2)
            row.update(single_shortage=row['shortage'], prior=used[mid], allocated=allocated,
                       shortage=gap, requestable=gap, required_date=str(project['due'] or ''),
                       delivery_date=str(project['delivery'] or ''))
            used[mid] = round(used[mid] + allocated, 2)


def _active_projects(warehouse_id):
    """Do not assign an unscheduled project to an arbitrary warehouse."""
    from services.document_contracts import line_terms

    from models.documents import ProjectFollowUp

    projects = {}
    for work in WorkOrder.query.filter(WorkOrder.status.in_(('draft', 'released', 'in_progress')),
                                       WorkOrder.issue_warehouse_id == warehouse_id):
        line = work.source_sales_order_item
        order = work.source_sales_order or (line.sales_order if line else None)
        if not order or order.status != 'confirmed' or (line and line.sales_order_id != order.id):
            continue
        cid, number, _ = line_terms(line, order)
        if not cid:
            continue
        contract = db.session.get(Contract, cid)
        if not contract or contract.status != 'active' or (number and contract.contract_no != number):
            continue
        projects[(cid, work.id)] = dict(number=contract.contract_no, wid=work.id,
                                        due=work.planned_start_date, delivery=(line and line.delivery_date) or order.delivery_date)
    # An explicit pre-production material date is local to the chosen issue warehouse.
    seen = set()
    for entry in ProjectFollowUp.query.filter_by(stage='备料').order_by(ProjectFollowUp.id.desc()):
        cid = entry.contract_id
        if cid in seen:
            continue
        seen.add(cid)
        if entry.state == '完成' or entry.issue_warehouse_id != warehouse_id:
            continue
        contract = db.session.get(Contract, cid)
        if not contract or contract.status != 'active':
            continue
        active = [plan for (key, _), plan in projects.items() if key == cid]
        if active:
            for plan in active:
                plan['due'] = entry.due
        elif not _bom_works(cid):
            due = db.func.coalesce(SalesOrderItem.delivery_date, SalesOrder.delivery_date)
            delivery = (db.session.query(db.func.min(due))
                        .select_from(SalesOrder)
                        .join(SalesOrderItem, SalesOrderItem.sales_order_id == SalesOrder.id)
                        .filter(SalesOrder.status == 'confirmed',
                                db.func.coalesce(SalesOrderItem.contract_id, SalesOrder.contract_id) == cid)
                        .scalar())
            projects[(cid, None)] = dict(number=contract.contract_no, delivery=delivery, due=entry.due)
    return projects


def _warehouse_projects(warehouse, *, focus=None, required_date=None):
    projects = _active_projects(warehouse.id)
    focus_key = (focus.contract_id, _revision_work_id(focus)) if focus else None
    if focus and focus_key not in projects:
        contract = db.session.get(Contract, focus.contract_id)
        projects[focus_key] = dict(number=contract.contract_no, due=None, delivery=None, wid=focus_key[1])
    for (cid, wid), project in projects.items():
        selected = (cid, wid) == focus_key
        revision = focus if selected else latest_project_bom(cid, wid)
        project['revision'] = revision
        # A what-if receipt cutoff must not reorder two projects between page views.
        cutoff = project['due'] or project['delivery'] or (required_date if selected else None) or date.today()
        project['rows'] = _single_project(revision, warehouse, cutoff) if revision else {}
    shared_project_balances(projects.values())
    _apply_mixed_demand(projects, warehouse)
    return projects


def _apply_mixed_demand(projects, warehouse):
    """普通执行行也在争料时，工程进度、请购预检和锁内复核使用相同的分配结果。"""
    from models import WorkOrderMaterial
    from services.work_order_demand import work_order_demand

    active = {p['wid']: p for p in projects.values() if p.get('wid') and p['rows']}
    if not active:
        return
    mids = {mid for project in active.values() for mid in project['rows']}
    other_work = db.session.query(WorkOrderMaterial.id).join(WorkOrder).filter(
        WorkOrder.issue_warehouse_id == warehouse.id, WorkOrder.id.notin_(active),
        WorkOrder.status.in_(('draft', 'released', 'in_progress')), WorkOrderMaterial.material_id.in_(mids),
    ).first()
    if not other_work:
        return
    demands, _, _ = work_order_demand([warehouse])
    common = {r['material_id'] for r in demands if not r['project'] and r['remaining']}
    for demand in demands:
        project = active.get(demand['work_order_id'])
        mid = demand['material_id']
        if (not project or not demand['project'] or mid not in common or mid not in project['rows']
                or demand['version'] != project['revision'].number or demand['unit_mismatch']):
            continue
        row = project['rows'][mid]
        # 工程旧入口的“缺口”仍是允许申请量。其他采购继续要求人工核对，保留审核和追加逻辑。
        requestable = max(0, round(demand['shortage'] - demand['unordered'], 2))
        row.update(stock=max(0, round(demand['on_hand'] - demand['committed'], 4)),
                   prior=demand['prior'], allocated=demand['stock_used'], unordered=demand['unordered'],
                   shortage=requestable, requestable=requestable)


def _next_material_step(row):
    """Only explain the existing simulation. A draft is neither stock nor an issue."""
    if row['surplus']:
        return '存在超领，请核对领退记录'
    if not row['still_needed']:
        return '已领齐' if row['total'] else '请核对原用料版本'
    notes = []
    if row['pending_issue']:
        notes.append('先核对已有领料草稿，勿重复开单')
    if row['requestable']:
        notes.append('尚需请购，请核对需求')
    elif row['allocated'] >= row['still_needed']:
        notes.append('本仓试算充足，无需新增采购')
    if row['stock'] < row['still_needed']:
        notes.append('本仓可用不足')
    if row['unordered']:
        notes.append('跟进申请转单')
    if row['inbound']:
        notes.append('跟进订单到货')
    if row['available_to_issue'] and row['allocated'] > 0:
        notes.append('核对后按本工单领料')
    return '；'.join(notes) or '请核对供给和领料记录'


def calculate_project_shortages(revision, warehouse, required_date):
    key = (revision.contract_id, _revision_work_id(revision))
    rows = _warehouse_projects(warehouse, focus=revision, required_date=required_date)[key]['rows']
    for row in rows.values():
        row['next_step'] = _next_material_step(row)
    return rows


def _project_purchase_balance(usage, supply, available):
    need = max(0, round(usage['total'] - usage['net'], 2))
    shortage = max(0, round(need - available - supply['unordered'] - supply['inbound'], 2))
    # Other purchase commitments remain visible but do not cover this warehouse and date.
    return dict(stock=available, shortage=shortage, requestable=shortage)


def project_requested_quantities(items, balances, *, field):
    requested = {}
    for item in items:
        from services.alternative_basis import _logical
        material_id, quantity = _logical(item)
        quantity = round(quantity, 2)
        if material_id in requested:
            raise ValueError('同一物料只填写一行')
        maximum = balances.get(material_id, {}).get(field, 0)
        if quantity <= 0 or quantity > maximum:
            raise ValueError(f'物料明细（ID {material_id}）可办理量为 {maximum:g}，请按最新余量调整')
        requested[material_id] = quantity
    return requested


def resolve_project_requisition(requisition):
    revision_id = getattr(requisition, 'project_bom_revision_id', None)
    saved = db.session.get(ProjectBOMRevision, revision_id) if revision_id else None
    work_order = getattr(requisition, 'work_order', None)
    work_contract_id = project_work_order_contract(work_order) if work_order else None
    return saved, work_contract_id or (saved.contract_id if saved else None)


def validate_project_requisition(requisition):
    saved, contract_id = resolve_project_requisition(requisition)
    if getattr(requisition, 'project_bom_revision_id', None) and saved is None:
        return '工程 BOM 版本不存在'
    if saved is None and not _has_engineering_plan(contract_id):
        return ''
    if saved is None:
        return '关联工单已有工程 BOM，请在领料详情核对当前版本后再完成'
    if not requisition.work_order_id and not saved.work_order_id:
        current = latest_project_bom(contract_id)
        if current and saved.id != current.id:
            return '工程 BOM 已更新，请先核对新版和对应工单'
    if not requisition.work_order_id or _revision_work_id(saved) != requisition.work_order_id:
        return '工程领料须与总表所属工单一致，请核对工单和版本'
    if saved.contract_id != contract_id:
        return '工程 BOM 与工单所属合同不一致'
    work_order = getattr(requisition, 'work_order', None)
    if requisition.work_order_id and (not work_order or project_work_order_contract(work_order) != saved.contract_id):
        return '来源工单与工程 BOM 合同不一致'
    if work_order and work_order.status not in ('released', 'in_progress'):
        return '来源工单未下达或已完工，请核对领料归属'
    if work_order and (not work_order.issue_warehouse
                       or work_order.issue_warehouse.name != requisition.warehouse):
        return '领料仓与工单发料仓不一致'
    contract = Contract.query.filter_by(id=contract_id).with_for_update().first()
    if not contract or contract.status != 'active':
        return '合同工程未启用'
    latest = latest_project_bom(contract.id, requisition.work_order_id)
    if latest is None or latest.id != saved.id:
        return '工程 BOM 已更新，请在领料详情核对新版后再完成'
    expected_units = {line.material_id: line.unit_id for line in latest.items}
    for item in requisition.items:
        if item.material_id in expected_units and (item.unit_id or item.material.unit_id) != expected_units[item.material_id]:
            return '领料单位与工程 BOM 不一致，请核对物料单位'
    balances = project_issue_quantities(latest, exclude_id=requisition.id)
    try:
        project_requested_quantities(requisition.items, balances, field='available_to_issue')
    except ValueError as error:
        return str(error)
    return ''
