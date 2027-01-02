"""发料仓逐单分配。每次只读重算，工程发布预览仅替换目标工单的计划量。"""
from collections import defaultdict
from datetime import date

from sqlalchemy.orm import joinedload, selectinload

from db import db
from models import (
    InOrder, Material, ProductionRequisition, ProjectBOMItem, ProjectBOMRevision,
    SalesOrder, SalesOrderItem, StockTransaction, Unit, WorkOrder,
)
from models.documents import ProjectFollowUp
from services.document_contracts import line_terms
from services.stock_primitives import get_committed_quantities, get_warehouse_stock_quantities_for_materials
from services.warehouse_identity import warehouse_id_or_legacy_text
from services.work_order_demand_supply import _demand_supplies

_OPEN = ('draft', 'released', 'in_progress')


def _work_sources(warehouse_ids):
    """按真实销售行、合同和发料仓查来源，同时保留本仓待入库的在制单。"""
    works = WorkOrder.query.options(
        joinedload(WorkOrder.source_sales_order).joinedload(SalesOrder.contract),
        joinedload(WorkOrder.source_sales_order_item).joinedload(SalesOrderItem.contract),
        joinedload(WorkOrder.source_sales_order_item).joinedload(
            SalesOrderItem.sales_order).joinedload(SalesOrder.contract),
        selectinload(WorkOrder.materials),
    ).filter(WorkOrder.status.in_(_OPEN), db.or_(WorkOrder.issue_warehouse_id.in_(warehouse_ids),
                                               WorkOrder.receipt_warehouse_id.in_(warehouse_ids)))
    results = {}
    for work in works.order_by(WorkOrder.id):
        line = work.source_sales_order_item
        order = work.source_sales_order or (line.sales_order if line else None)
        if (work.source_sales_order_id and not work.source_sales_order
                or work.source_sales_order_item_id and not line
                or line and (not order or line.sales_order_id != order.id or line.material_id != work.material_id)
                or order and order.status != 'confirmed'):
            continue
        cid, number, _ = line_terms(line, order)
        if cid:
            contract = line.contract if line and line.contract_id else order.contract
            if not contract or contract.status != 'active' or contract.contract_no != number:
                continue
        delivery = (line and line.delivery_date) or (order and order.delivery_date) or work.planned_end_date
        results[work.id] = dict(work=work, cid=cid, contract_no=number, delivery=delivery)
    return results


def _versions(sources):
    """未写工单的旧总表，只在合同全部历史工单中能唯一确定归属时读取。"""
    cids = {s['cid'] for s in sources.values() if s['cid']}
    latest, owners = {}, {}
    if not cids:
        return latest, owners
    cid = db.func.coalesce(SalesOrderItem.contract_id, SalesOrder.contract_id)
    unique = dict(db.session.query(cid, db.func.min(WorkOrder.id)).select_from(WorkOrder).outerjoin(
        SalesOrderItem, WorkOrder.source_sales_order_item_id == SalesOrderItem.id).outerjoin(
        SalesOrder, SalesOrder.id == db.func.coalesce(SalesOrderItem.sales_order_id, WorkOrder.source_sales_order_id)
    ).filter(cid.in_(cids)).group_by(cid).having(db.func.count(WorkOrder.id) == 1).all())
    rev = ProjectBOMRevision
    for version in db.session.query(rev.id, rev.number, rev.contract_id, rev.work_order_id).filter(
            rev.contract_id.in_(cids)).order_by(rev.number):
        wid = version.work_order_id or unique.get(version.contract_id)
        if wid in sources and sources[wid]['cid'] == version.contract_id:
            owners[version.id] = wid
            latest[wid] = version
    seen = set()
    for event in ProjectFollowUp.query.filter(ProjectFollowUp.stage == '备料',
            ProjectFollowUp.contract_id.in_(cids)).order_by(ProjectFollowUp.id.desc()):
        if event.contract_id in seen:
            continue
        seen.add(event.contract_id)
        if event.state != '完成':
            for wid in latest:
                source = sources[wid]
                if source['cid'] == event.contract_id and source['work'].issue_warehouse_id == event.issue_warehouse_id:
                    source['due'] = event.due
    return latest, owners


def _project_net(work_ids, owners):
    """与工程领退同口径，按工单和原版本批量读取过账事实。"""
    net = defaultdict(float)
    if not work_ids:
        return net
    tx, req = StockTransaction, ProductionRequisition
    wid, rev = req.work_order_id, req.project_bom_revision_id
    issued = db.session.query(wid, rev, tx.material_id, db.func.sum(tx.quantity)).select_from(tx).join(
        req, req.id == tx.reference_id).filter(
        tx.reference_type == 'requisition', req.status == 'completed', wid.in_(work_ids))
    for work_id, revision, mid, qty in issued.group_by(wid, rev, tx.material_id):
        if not revision or owners.get(revision) == work_id:
            net[work_id, mid] -= qty
    returned_to = db.func.coalesce(wid, InOrder.source_work_order_id)
    returns = db.session.query(returned_to, rev, tx.material_id, db.func.sum(tx.quantity)).select_from(tx).join(
        InOrder, InOrder.id == tx.reference_id).outerjoin(req, req.id == InOrder.source_project_requisition_id
    ).filter(tx.reference_type == 'in_order', InOrder.status == 'completed',
             db.or_(wid.in_(work_ids), db.and_(InOrder.source_project_requisition_id.is_(None),
                   InOrder.work_order_in_kind == 'production_return', InOrder.source_work_order_id.in_(work_ids))))
    for work_id, revision, mid, qty in returns.group_by(returned_to, rev, tx.material_id):
        if not revision or owners.get(revision) == work_id:
            net[work_id, mid] -= qty
    from services.alternative_basis import _adjust
    grouped = defaultdict(dict)
    for (wid, mid), value in net.items():
        grouped[wid][mid] = value
    _adjust(work_ids, net=grouped)
    return defaultdict(float, { (w, m): v for w, rows in grouped.items() for m, v in rows.items() })


def _frozen_sources(work):
    """承接取消和重开会重建执行行。只有冻结来源与执行行一一对应时才展示原 BOM 行。"""
    branches = list((work.bom_snapshot or {}).get('branches', ()))
    originals = defaultdict(list)
    while branches:
        branch = branches.pop()
        originals[branch['material_id']].append(branch.get('bom_item_id'))
        branches.extend(branch.get('children', ()))
    current = defaultdict(int)
    for line in work.materials:
        current[line.material_id] += 1
    return {mid: ids[0] for mid, ids in originals.items() if len(ids) == 1 and ids[0] and current[mid] == 1}


def _requirements(sources, warehouse_ids, preview):
    latest, owners = _versions(sources)
    plans = defaultdict(list)
    focus, candidate = preview or (None, {})
    project_lines = defaultdict(list)
    if latest:
        for line in ProjectBOMItem.query.filter(ProjectBOMItem.revision_id.in_([v.id for v in latest.values()])):
            project_lines[owners[line.revision_id]].append(line)
    actual = _project_net(set(latest) | ({focus} if focus else set()), owners)
    for wid, source in sources.items():
        work = source['work']
        if work.issue_warehouse_id not in warehouse_ids:
            continue
        version = latest.get(wid)
        if wid == focus:
            for mid, qty in candidate.items():
                plans[wid].append((mid, 0, None, float(qty), actual[wid, mid]))
        elif version:
            for line in project_lines[wid]:
                plans[wid].append((line.material_id, line.id, line.unit_id, line.quantity, actual[wid, line.material_id]))
        else:
            # 下达/承接/释放时已按冻结分支调整执行行。这里不再展开当前产品 BOM。
            for line in work.materials:
                net = (line.issued_qty or 0) - (line.returned_qty or 0)
                plans[wid].append((line.material_id, line.id, line.unit_id, line.planned_qty, net))

    mids = {line[0] for lines in plans.values() for line in lines}
    materials = {m.id: m for m in Material.query.options(joinedload(Material.unit)).filter(Material.id.in_(mids))}
    unit_ids = {line[2] for lines in plans.values() for line in lines if line[2]}
    units = dict(db.session.query(Unit.id, Unit.name).filter(Unit.id.in_(unit_ids)).all()) if unit_ids else {}
    rows = []
    for wid, lines in plans.items():
        source = sources[wid]
        work = source['work']
        project = wid == focus or wid in latest
        frozen = {} if project else _frozen_sources(work)
        due = source.get('due') or work.planned_start_date
        root = (work.bom_snapshot or {}).get('root') or [wid, work.work_order_no]
        for mid, line_id, unit_id, qty, net in lines:
            if qty <= 0 and wid != focus:
                continue
            mat = materials.get(mid)
            mismatch = not mat or (unit_id is not None and unit_id != mat.unit_id)
            origin = '工程总表' if project else '普通工单·冻结BOM' if mid in frozen else '普通工单·执行行'
            rows.append(dict(warehouse_id=work.issue_warehouse_id, material_id=mid, line_id=frozen.get(mid, line_id),
                             execution_line_id=None if project else line_id,
                             work_order_id=wid, work_order_no=work.work_order_no, project=project,
                             version=latest[wid].number if wid in latest else None,
                             contract_no=source['contract_no'], source=origin,
                             required_date=str(due or ''), delivery_date=str(source['delivery'] or ''),
                             code=mat.code if mat else str(mid), name=mat.name if mat else '原物料待核',
                             unit=(units.get(unit_id, '待核') if mismatch else mat.unit.name if mat.unit else ''),
                             unit_mismatch=mismatch,
                             planned=round(qty, 4), net=round(net, 4),
                             remaining=max(0, round(qty - net, 4)), root=(*root, work.issue_warehouse_id)))
    rows.sort(key=lambda row: (row['required_date'] or '9999', row['delivery_date'] or '9999',
                                row['contract_no'], row['work_order_id'], row['line_id'], row['material_id']))
    return rows, owners, materials


def _sales_reserved(warehouse, sources, mids):
    """只扣销售行未发且尚未由同仓工单承接的份额，保留其他销售行的独立占用。"""
    committed = get_committed_quantities(warehouse.id)
    scheduled = defaultdict(float)
    for source in sources.values():
        work = source['work']
        if (work.receipt_warehouse_id == warehouse.id and work.source_sales_order_item_id
                and work.status != 'draft' and work.material_id in mids):
            scheduled[work.source_sales_order_item_id] += max(0, work.planned_quantity - (work.completed_quantity or 0))
    if not scheduled:
        return committed
    for line in SalesOrderItem.query.join(SalesOrder).filter(
            SalesOrderItem.id.in_(scheduled), SalesOrder.status == 'confirmed',
            SalesOrder.shipment_status.notin_(('shipped', 'closed')), warehouse_id_or_legacy_text(SalesOrder, warehouse)):
        remaining = max(0, line.quantity - (line.shipped_quantity or 0))
        mid = line.material_id
        committed[mid] = max(0, round(committed.get(mid, 0) - min(remaining, scheduled[line.id]), 4))
    return committed


def _balances(stores, rows, sources):
    stocks = {}
    for wh in stores:
        mids = {r['material_id'] for r in rows if r['warehouse_id'] == wh.id}
        if not mids:
            continue
        stock = get_warehouse_stock_quantities_for_materials(wh, material_ids=mids)
        sales = _sales_reserved(wh, sources, mids)
        for mid in sorted(mids):
            quantity = round(stock.get(mid, 0), 4)
            committed = sales.get(mid, 0)
            stocks[wh.id, mid] = dict(warehouse_id=wh.id, warehouse=wh.name, material_id=mid,
                                      on_hand=quantity, committed=committed,
                                      available=max(0, round(quantity - committed, 4)), allocated=0, uses=[])
    return stocks


def _reason(plan, row, today):
    if plan['invalid']:
        return plan['invalid']
    if plan['kind'] == '在制' and plan['document_id'] == row['work_order_id']:
        return '本单产出不能自用'
    if plan['owner_id'] and plan['owner_id'] != row['work_order_id']:
        return '其他工单专属'
    if plan['warehouse_id'] and plan['warehouse_id'] != row['warehouse_id']:
        return '其他仓供应'
    if plan['kind'] == '请购':
        return '未转请购，跟进原申请'
    if plan['replacement'] and not plan['confirmed']:
        return '退货待补，未确认到仓'
    if not plan['confirmed'] or not plan['date'] or not plan['warehouse_id']:
        return plan['kind'] + '未确认到仓'
    if plan['date'] < today:
        return '承诺已逾期未收'
    if not row['required_date']:
        return '需料日待核'
    if plan['date'] > row['required_date']:
        return '预计迟到'
    return ''


def _consume(plans, row, quantity):
    for plan in plans:
        if quantity <= 0:
            break
        amount = min(quantity, round(plan['quantity'] - plan['allocated'], 4))
        if amount > 0:
            plan['allocated'] = round(plan['allocated'] + amount, 4)
            plan['uses'].append(dict(number=row['work_order_no'], quantity=amount))
            quantity = round(quantity - amount, 4)
    return quantity


def _allocate(row, stock, plans, today):
    remaining = row['remaining']
    reasons = []
    if not row['required_date']:
        reasons.append('需料日待核')
    if row['unit_mismatch']:
        reasons.append('物料或基础单位待核')
    private, public = [], []
    unordered = 0
    for plan in plans:
        if (plan['kind'] == '请购' and plan['owner_id'] == row['work_order_id']
                and plan['warehouse_id'] == row['warehouse_id'] and not plan['invalid']):
            unordered += plan['quantity']
        reason = _reason(plan, row, today)
        if reason:
            reasons.append(reason)
        elif not row['unit_mismatch']:
            if plan['allocated'] == plan['quantity']:
                reasons.append('按期供应已分给前序工单')
            (private if plan['owner_id'] else public).append(plan)

    # 专属承诺仅供原单，余量依需料顺序先分现货，再分已确认公共供应。
    after_private = _consume(private, row, remaining)
    prior = stock['allocated']
    used = 0 if row['unit_mismatch'] else min(after_private, round(stock['available'] - prior, 4))
    if used:
        stock['uses'].append(dict(number=row['work_order_no'], quantity=used))
        stock['allocated'] = round(prior + used, 4)
    physical = round(remaining - used, 4)
    shortage = _consume(public, row, round(after_private - used, 4))
    if physical and prior:
        reasons.append(f'前序已分现货 {prior:g}')
    if physical and stock['committed']:
        reasons.append(f"销售占用 {stock['committed']:g}")
    if shortage and not reasons:
        reasons.append('本仓可用供应不足')
    row.update(warehouse=stock['warehouse'], on_hand=stock['on_hand'], committed=stock['committed'],
               prior=prior, stock_used=used, arrival_quantity=round(physical - shortage, 4), unordered=round(unordered, 4),
               physical_shortage=physical, shortage=shortage, requestable=shortage,
               reason='；'.join(dict.fromkeys(reasons)))


def _avoid_reorder(rows, supply):
    # 等所有按期承诺分完，再在未抵扣的余额中核对已有采购、申请和安排的生产，避免重复扣。
    for row in rows:
        if row['unit_mismatch']:
            row['requestable'] = 0
            continue
        for plan in supply[row['material_id']]:
            if not row['requestable']:
                break
            if (plan['invalid'] or plan['warehouse_id'] != row['warehouse_id']
                    or plan['owner_id'] and plan['owner_id'] != row['work_order_id']):
                continue
            if plan['kind'] in ('在制', '委外') and not plan['owner_id']:
                continue
            left = round(plan['quantity'] - plan['allocated'] - plan['held'], 4)
            if plan['roots']:
                left = min(left, plan['roots'].get(row['root'], 0))
            used = min(left, row['requestable'])
            if used > 0:
                plan['held'] = round(plan['held'] + used, 4)
                if plan['roots']:
                    plan['roots'][row['root']] = round(plan['roots'][row['root']] - used, 4)
                row['requestable'] = round(row['requestable'] - used, 4)


def work_order_demand(stores, *, preview=None, supply_dates=None):
    """按完整竞争范围先计算，调用方只可在返回结果上做权限裁剪、筛选和翻页。"""
    store_ids = {w.id for w in stores}
    sources = _work_sources(store_ids)
    rows, owners, materials = _requirements(sources, store_ids, preview)
    stocks = _balances(stores, rows, sources)
    supply = _demand_supplies(materials, sources, owners, supply_dates or {})
    today = date.today().isoformat()
    for row in rows:
        stock = stocks[row['warehouse_id'], row['material_id']]
        material = materials.get(row['material_id'])
        stock.update(code=row['code'], unit=material.unit.name if material and material.unit else '')
        _allocate(row, stock, supply[row['material_id']], today)
    _avoid_reorder(rows, supply)
    for row in rows:
        row.pop('root')
    return rows, list(stocks.values()), [plan for plans in supply.values() for plan in plans]


def project_demand_preview(work_id, quantities):
    """只给出本单的候选结果，不改动已发布版本或向预览方返回其他工单。"""
    work = db.session.get(WorkOrder, work_id)
    if not work or work.status not in _OPEN or not work.issue_warehouse or work.issue_warehouse.status != 'active':
        return {}
    rows, _, _ = work_order_demand([work.issue_warehouse], preview=(work_id, quantities))
    fields = ('on_hand', 'committed', 'stock_used', 'arrival_quantity', 'physical_shortage',
              'shortage', 'requestable', 'required_date')
    return {r['material_id']: {k: r[k] for k in fields} for r in rows if r['work_order_id'] == work_id}
