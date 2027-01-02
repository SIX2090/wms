"""工程总表候选版本与执行凭证的只读核对。发布时在原合同锁内重算。"""
from collections import defaultdict
from datetime import date
import hashlib
import json
from types import SimpleNamespace

from flask import url_for

from db import db
from models.documents import (
    InOrder, InOrderItem, OutOrder, OutOrderItem, ProductionRequisition, ProductionRequisitionItem,
    ProjectBOMRevision, ProjectBOMSheet, SalesOrder, SalesOrderItem,
)
from models.master_data import Material, Warehouse
from services.document_result_links import _related_marker
from services.project_bom import _original_rows, project_sales_quantities
from services.project_bom_supply import (
    _issue_balance, _project_issue_source, _project_purchase_facts, project_issue_quantities,
)
from services.purchase_order_access import can_read_purchase_order


def _source_changes(current, content, candidate):
    if content is None:
        return [], ''
    prior = db.session.get(ProjectBOMSheet, f'version:{current.id}') if current else None
    previous = prior.content if prior else {}
    before = {row['id']: {key: value for key, value in row.items() if key != 'page'}
              for row in previous.get('rows', [])}
    after = {row['id']: row for row in content['rows']}
    old_ids = {item.code: item.material_id for item in current.items} if current else {}
    new_ids = {item['code']: mid for mid, item in candidate.items()}
    changes = []
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key), after.get(key)
        if old == new:
            continue
        if not old or not new:
            kind = '新增来源' if new else '删除来源'
        elif old_ids.get(old['code']) != new_ids.get(new['code']):
            kind = '换料'
        elif old['unit'] != new['unit']:
            kind = '单位变化'
        else:
            kind = '来源调整'
        changes.append(dict(id=key, kind=kind, before=old, after=new))
    return changes, previous.get('scope', '')


def _document(kind, endpoint, doc, item, number, *, warehouse=None, version=None, due=None):
    return dict(kind=kind, number=number, line_id=item.id, quantity=item.quantity,
                status=doc.status, warehouse=warehouse or getattr(doc, 'warehouse', '') or '',
                date=str(doc.date or ''), due=str(due or ''), version=version,
                url=url_for(endpoint, id=doc.id, from_result=_related_marker(doc)) if doc.created_at else '')


def _issue_documents(cid, wid, documents):
    # 与 _net_issued 同一归属条件。凭证逐行展示，数量以带符号流水计算，避免多次办理重复相加。
    issues = db.session.query(ProductionRequisition, ProductionRequisitionItem, ProjectBOMRevision.number).join(
        ProductionRequisitionItem, ProductionRequisitionItem.requisition_id == ProductionRequisition.id,
    ).outerjoin(ProjectBOMRevision, ProductionRequisition.project_bom_revision_id == ProjectBOMRevision.id).filter(
        _project_issue_source(cid, wid), ProductionRequisition.status.in_(('completed', 'pending')),
    ).order_by(ProductionRequisitionItem.id)
    alternatives = {}
    for doc, item, version in issues:
        kind = '领料' if doc.status == 'completed' else '待领草稿'
        if item.substitution:
            alternatives[doc.id] = item.substitution['original']
            kind += ' · 实发 ' + item.substitution['code']
        documents[alternatives.get(doc.id, item.material_id)].append(_document(kind, 'requisition_detail', doc, item, doc.req_no, version=version))
    returns = db.session.query(InOrder, InOrderItem, ProjectBOMRevision.number).join(
        InOrderItem, InOrderItem.in_order_id == InOrder.id,
    ).outerjoin(ProductionRequisition, ProductionRequisition.id == InOrder.source_project_requisition_id).outerjoin(
        ProjectBOMRevision, ProjectBOMRevision.id == ProductionRequisition.project_bom_revision_id,
    ).filter(InOrder.status.in_(('completed', 'pending')), db.or_(
        _project_issue_source(cid, wid),
        db.and_(wid is not None, InOrder.source_project_requisition_id.is_(None),
                InOrder.source_work_order_id == wid, InOrder.work_order_in_kind == 'production_return')
    )).order_by(InOrderItem.id)
    for doc, item, version in returns:
        kind = '退料' if doc.status == 'completed' else '退料草稿'
        documents[alternatives.get(doc.source_project_requisition_id, item.material_id)].append(_document(kind, 'in_order_detail', doc, item, doc.order_no, version=version))


def _purchase_documents(line_ids, documents):
    receipts = db.session.query(InOrder, InOrderItem).join(InOrderItem).filter(
        InOrderItem.source_purchase_order_item_id.in_(line_ids), InOrder.status == 'completed',
    ).order_by(InOrderItem.id)
    items = []
    for doc, item in receipts:
        items.append(item.id)
        documents[item.material_id].append(_document('采购入库', 'in_order_detail', doc, item, doc.order_no))
    if items:
        returns = db.session.query(OutOrder, OutOrderItem).join(OutOrderItem).filter(
            OutOrderItem.source_in_order_item_id.in_(items), OutOrder.status == 'completed',
            OutOrder.business_type == '采购退货出库',
        ).order_by(OutOrderItem.id)
        for doc, item in returns:
            documents[item.material_id].append(_document('采购退货', 'out_order_detail', doc, item, doc.order_no))


def _procurement(current, warehouse_id, due, documents, user):
    totals = defaultdict(lambda: dict(unordered=0, outstanding=0, inbound=0, late=0,
                                      received=0, purchase_returned=0, terminated=0))
    if not current:
        return totals
    requests, facts = _project_purchase_facts(current)
    if not requests:
        return totals
    can_open = can_read_purchase_order(user)
    names = dict(db.session.query(Warehouse.id, Warehouse.name).all())
    versions = dict(db.session.query(ProjectBOMRevision.id, ProjectBOMRevision.number).filter(
        ProjectBOMRevision.id.in_([line.project_bom_revision_id for line in requests.values()])).all())
    converted = defaultdict(float)
    today = date.today()
    for line, order, posted, ended, returned, outstanding, split in facts:
        request = requests[line.purchase_request_item_id]
        # 关闭的采购行只保留已收部分的申请占用，与采购执行表一致。
        converted[request.id] += posted + returned if order.status == 'closed' else line.quantity
        row = totals[line.material_id]
        row['received'] += posted + returned
        row['purchase_returned'] += returned
        row['terminated'] += ended
        row['outstanding'] += outstanding
        arrival, promised = split['confirmed_due'], split['promised_quantity']
        if (due and arrival and today <= arrival <= due and order.supplier_id and warehouse_id
                and line.confirmed_warehouse_id == warehouse_id):
            row['inbound'] += promised
        if due:
            if arrival and arrival > due:
                row['late'] += promised
            if order.expected_date and order.expected_date > due:
                row['late'] += split['unconfirmed_remaining']
        if can_open:
            ref = _document('采购', 'purchase_order_detail', order, line, order.order_no,
                            warehouse=names.get(line.confirmed_warehouse_id), due=arrival or order.expected_date,
                            version=versions.get(request.project_bom_revision_id))
            ref.update(outstanding=outstanding, promised=promised, expected=str(order.expected_date or ''))
            documents[line.material_id].append(ref)
    for line in requests.values():
        doc = line.purchase_request
        if doc.status in ('pending', 'approved'):
            totals[line.material_id]['unordered'] += max(0, round(line.quantity - converted[line.id], 4))
        documents[line.material_id].append(_document(
            '请购', 'purchase_request_detail', doc, line, doc.request_no, warehouse=names.get(line.project_warehouse_id),
            version=versions.get(line.project_bom_revision_id), due=doc.expected_date))
    if facts and can_open:
        _purchase_documents([item[0].id for item in facts], documents)
    return totals


def _finish(work, rows):
    def _ready(field):
        required = [row for row in rows if row[field]]
        return bool(required) and all(not row['unit_pending'] and row['net'] >= row[field] for row in required)

    result = dict(ready_before=_ready('before'), ready_after=_ready('after'), documents=[])
    if not work:
        return dict(result, message='暂未关联工单，待核对发料仓、需料日及完工条件。')
    receipts = db.session.query(InOrder, InOrderItem).join(InOrderItem).filter(
        InOrder.source_work_order_id == work.id, InOrder.status.in_(('completed', 'pending')),
        InOrderItem.material_id == work.material_id,
        db.or_(InOrder.work_order_in_kind == 'finished_goods',
               db.and_(db.func.coalesce(InOrder.work_order_in_kind, '') == '', InOrder.business_type == '产品入库')),
    ).order_by(InOrderItem.id)
    pending = completed = 0
    for doc, item in receipts:
        if doc.status == 'pending':
            pending += item.quantity
        else:
            completed += item.quantity
        result['documents'].append(_document('完工入库', 'in_order_detail', doc, item, doc.order_no))
    messages = []
    if completed or work.completed_quantity or work.status == 'completed':
        messages.append('已完工记录保持原样，请核对修订后的用料。')
    if abs(completed - (work.completed_quantity or 0)) > 1e-6:
        messages.append(f'工单记录完工 {work.completed_quantity or 0:g}，与入库凭证不一致，请核对。')
    if pending:
        messages.append('待入库草稿占用计划余量，办理时需再核对。')
    if not any(row['after'] and row['net'] > 0 for row in rows):
        messages.append('本单新计划无有效净领，不能办理完工入库。')
    elif not result['ready_after']:
        messages.append('最后一批入库前须按本单有效总表逐项领齐。')
    if work.status in ('closed', 'draft'):
        messages.append('工单已结案。' if work.status == 'closed' else '工单尚未下达。')
    return dict(result, planned=work.planned_quantity, status=work.status,
                completed=round(completed, 4), pending=round(pending, 4),
                remaining_plan=max(0, round(work.planned_quantity - completed, 4)),
                remaining=max(0, round(work.planned_quantity - completed - pending, 4)),
                message=''.join(messages))


def _sales_changes(before, after):
    changed = sorted(key for key in before.keys() | after.keys() if before.get(key) != after.get(key))
    if not changed:
        return []
    # 不将已失效的销售行号链接到后来复用同一主键的单据。
    rows = db.session.query(SalesOrder, SalesOrderItem).join(SalesOrderItem).filter(
        SalesOrderItem.id.in_([int(key) for key in changed if key in after]))
    documents = {str(item.id): _document('销售', 'sales_order_detail', doc, item, doc.order_no)
                 for doc, item in rows}
    return [dict(line_id=key, before=before.get(key), after=after.get(key), document=documents.get(key))
            for key in changed]


def _advice(row):
    advice = []
    if row['unit_pending']:
        advice.append('库存单位变化，缺少可靠换算依据，请核对原单位和执行凭证。')
    if row['surplus']:
        advice.append('已超计划，请核实实际用量和可退料数量。')
    if row['draft_excess']:
        advice.append('待领草稿超过新版余额，请调整原草稿。')
    if row['outstanding'] or row['unordered']:
        advice.append('请核对未结请购和采购订单，按需联系采购经办人。')
    if row['shortage']:
        advice.append('按期仍有缺口，请核对到货日和备料安排。')
    return advice


def project_bom_impact(contract, work, current, candidate, user, *, content=None):
    """只替换试算输入。有效总表、草稿及任何执行凭证均不变。"""
    from services.work_order_demand import project_demand_preview

    cid, wid = contract.id, work.id if work else None
    before = _original_rows(current)
    mids = before.keys() | candidate.keys()
    quantities = {mid: candidate[mid]['quantity'] if mid in candidate else 0 for mid in mids}
    line_ids = {item.material_id: item.id for item in current.items} if current else {}
    units = dict(db.session.query(Material.id, Material.unit_id).filter(Material.id.in_(mids)).all())
    # Excel 局部更新会保留未提交行的旧单位。不能把这些数量当作当前基础单位参与分配。
    unresolved = {mid for mid in mids if not units.get(mid) or any(
        item and item['unit_id'] != units[mid] for item in (before.get(mid), candidate.get(mid)))}
    preview = {mid: 0 if mid in unresolved else qty for mid, qty in quantities.items()}
    allocations = project_demand_preview(wid, preview) if work else {}
    issue_basis = current or SimpleNamespace(contract_id=cid, work_order_id=wid, items=[])
    balances = project_issue_quantities(issue_basis)
    warehouse = work.issue_warehouse if work else None
    due = next((date.fromisoformat(a['required_date']) for a in allocations.values()
                if a.get('required_date')), None)
    documents = defaultdict(list)
    _issue_documents(cid, wid, documents)
    purchases = _procurement(current, warehouse.id if warehouse else None, due, documents, user)
    rows = []
    for mid in sorted(mids, key=lambda key: (candidate.get(key) or before[key])['code']):
        old, new = before.get(mid), candidate.get(mid)
        material = new or old
        original, total = old['quantity'] if old else 0, quantities[mid]
        unit_pending = mid in unresolved
        usage = balances.get(mid, {})
        balance = _issue_balance(total, usage.get('issued', 0), usage.get('returned', 0), usage.get('pending_issue', 0))
        allocation = allocations.get(mid, {})
        row = dict(material_id=mid, name=material['name'], code=material['code'], unit=material['unit_name'],
                   old_line_id=line_ids.get(mid), old_unit=old['unit_name'] if old else '', unit_pending=unit_pending,
                   before=original, after=total, change=None if unit_pending else round(total - original, 2),
                   draft_excess=max(0, round(balance['pending_issue'] - balance['still_needed'], 2)),
                   documents=documents[mid], **balance, **{k: round(v, 4) for k, v in purchases[mid].items()})
        for key in ('stock_used', 'arrival_quantity', 'physical_shortage', 'shortage', 'requestable'):
            row[key] = allocation.get(key) if total else 0
        if unit_pending:
            for key in ('still_needed', 'available_to_issue', 'surplus', 'draft_excess', 'stock_used',
                        'arrival_quantity', 'physical_shortage', 'shortage', 'requestable'):
                row[key] = None
        row['advice'] = _advice(row)
        rows.append(row)
    sources, old_scope = _source_changes(current, content, candidate)
    sales = project_sales_quantities(cid, wid)
    result = dict(contract_id=cid, contract_no=contract.contract_no, work_order_id=wid,
                  work_order_no=work.work_order_no if work else '',
                  work_url=url_for('work_order_detail', id=wid, from_result=_related_marker(work)) if work else '',
                  revision_id=current.id if current else None, version=current.number if current else None,
                  warehouse=warehouse.name if warehouse else '', required_date=str(due or ''), rows=rows,
                  sources=sources, old_scope=old_scope, scope=content['scope'] if content else '',
                  sales=_sales_changes(current.sales_quantities or {}, sales) if current else [],
                  finish=_finish(work, rows))
    snapshot = json.dumps([user.id, candidate, content, sales, result], sort_keys=True, ensure_ascii=False)
    result['token'] = hashlib.sha256(snapshot.encode()).hexdigest()
    return result
