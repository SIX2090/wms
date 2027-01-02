"""车间、供应商去向核对。读单据，追加盘点快照，绝不调整库存。"""
from collections import Counter, defaultdict
from datetime import date

from db import db
from models import MaterialCheck, InOrder, Material, StockTransaction
from services.packing import _number
from services.production_reconciliation import build_subcontract_reconciliation
from services.work_alternative import _equiv, _options


def _work_rows(wo):
    info = _options(wo)
    reqs = sorted((r for r in wo.requisitions if r.status == 'completed'), key=lambda x: x.id)
    sources = [r.id for r in reqs]
    returns = InOrder.query.filter(InOrder.status == 'completed', db.or_(
        InOrder.source_project_requisition_id.in_(sources),
        db.and_(InOrder.source_work_order_id == wo.id, InOrder.work_order_in_kind == 'production_return')
    )).order_by(InOrder.id).all()
    returned, unknown = defaultdict(list), set()
    for doc in returns:
        for row in doc.items:
            if doc.source_project_requisition_id not in sources:
                unknown.add(row.material_id)
            else:
                returned[doc.source_project_requisition_id, row.material_id].append([doc.id, row.id, row.quantity])
    events = db.session.query(db.func.max(StockTransaction.id)).filter(db.or_(
        db.and_(StockTransaction.reference_type == 'requisition', StockTransaction.reference_id.in_(sources)),
        db.and_(StockTransaction.reference_type == 'in_order',
                StockTransaction.reference_id.in_([r.id for r in returns])))).scalar()
    plan = {r.material_id: (r.id, r.planned_qty) for r in wo.materials}
    rows = []
    for req in reqs:
        counts = Counter(r.material_id for r in req.items)
        basis = plan
        if req.project_bom_revision_id:
            from models.documents import ProjectBOMRevision
            rev = db.session.get(ProjectBOMRevision, req.project_bom_revision_id)
            basis = {r.material_id: (r.id, r.quantity) for r in rev.items} if rev else {}
        for item in sorted(req.items, key=lambda x: x.id):
            mid, sub = item.material_id, item.substitution
            links = returned[req.id, mid]
            ambiguous = mid in unknown or (bool(links) and counts[mid] > 1)
            back = round(sum(r[2] for r in links), 4)
            net = round(item.quantity - back, 4)
            original = sub['original'] if sub else mid
            line, planned = basis.get(original, (None, None))
            rows.append(dict(line=item.id, material=mid, code=item.material.code, warehouse=req.warehouse,
                             unit=item.unit.name if item.unit else '', issued=item.quantity, source=req.req_no,
                             demand_line=line, planned=planned, revision=req.project_bom_revision_id,
                             original=original, equivalent=_equiv(net, sub) if sub else None,
                             returned=None if ambiguous else back, net=None if ambiguous else net, links=links))
    return dict(info, rows=rows, basis=[wo.status, info['version'], wo.completed_quantity, events, sources])


def _movement_totals(kind, ids):
    if not ids:
        return {}, None
    rows = db.session.query(StockTransaction.material_id, db.func.sum(StockTransaction.quantity),
                            db.func.max(StockTransaction.id)).filter(StockTransaction.reference_type == kind,
                            StockTransaction.reference_id.in_(ids)).group_by(StockTransaction.material_id).all()
    return {mid: round(qty, 4) for mid, qty, _ in rows}, max((n for _, _, n in rows), default=None)


def _vendor_rows(order):
    from models import DocumentPushLine
    from services.subcontract_returns import _links
    report = build_subcontract_reconciliation(order)
    sent_ids = [o.id for o in order.issue_orders if o.status == 'completed']
    returned_ids = [o.id for o in report['related_return_orders'] if o.status == 'completed']
    sent, sent_event = _movement_totals('subcontract_issue', sent_ids)
    returned, return_event = _movement_totals('in_order', returned_ids)
    _, receive_event = _movement_totals('subcontract_receive', [o.id for o in order.receive_orders])
    allocations = defaultdict(list)
    unidentified = set(returned_ids)
    for link in _links().filter(
            DocumentPushLine.target_document_id.in_(returned_ids)).order_by(
            DocumentPushLine.id):
        unidentified.discard(link.target_document_id)
        allocations[link.source_item_id].append([link.target_document_id, link.target_item_id, link.pushed_quantity])
    uncertain = {i.material_id for doc in report['related_return_orders'] if doc.id in unidentified for i in doc.items}
    sources = defaultdict(list)
    for doc in sorted(order.issue_orders, key=lambda x: x.id):
        if doc.status == 'completed':
            for item in sorted(doc.items, key=lambda x: x.id):
                sources[item.material_id].append([doc.issue_no, item.id, doc.warehouse, item.quantity])
    rows = []
    for source in report['materials']:
        mid = source['material_id']
        verified = source['vendor_remaining_verified'] and source['theoretical_consumed_qty'] is not None
        products = [[item.id, item.material_id] for item in order.items
                    if any(x['material_id'] == mid for x in (order.bom_snapshot or {}).get(
                        str(item.material_id), {}).get('lines', []))]
        evidence = [[x[1], allocations[x[1]]] for x in sources[mid] if allocations[x[1]]]
        consistent = (mid not in uncertain and source['issued_qty'] == -sent.get(mid, 0)
                      and source['returned_qty'] == returned.get(mid, 0))
        mat = db.session.get(Material, mid)
        verified = (verified and consistent and products and mat and mat.unit_id
                    and all(line.get('unit_id') == mat.unit_id for bom in (order.bom_snapshot or {}).values()
                            for line in bom['lines'] if line['material_id'] == mid))
        rows.append(dict(line=mid, material=mid, code=source['code'], unit=source['unit'],
                         allocations=evidence, warning='' if verified else '冻结用量、单位或领退流水待核',
                         source=order.order_no, links=sources[mid], products=products,
                         issued=source['issued_qty'], returned=source['returned_qty'],
                         theoretical=source['theoretical_consumed_qty'] if verified else None,
                         net=source['vendor_remaining_qty'] if verified else None))
    receipts = [[r.id, r.receive_no, r.status] for r in order.receive_orders]
    returns = [[r.id, r.order_no, r.status] for r in report['related_return_orders']]
    return dict(rows=rows, basis=[order.status, order.supplier_id, receipts, returns,
                                  sent_event, return_event, receive_event])


def _identity(doc):
    return doc.work_order_no if hasattr(doc, 'work_order_no') else doc.order_no


def _gap(row, vendor):
    if row['net'] is None or row['balance'] is None:
        return None
    keys = ('balance', 'transit') if vendor else ('consumed', 'balance', 'recover', 'scrap')
    return round(row['net'] - sum(row[k] for k in keys), 4)


def _facts(row):
    return {k: row.get(k) for k in ('line', 'source', 'material', 'warehouse', 'links', 'products', 'issued',
                                    'returned', 'net', 'revision', 'demand_line', 'theoretical', 'allocations')}


def _checks(doc, scope):
    vendor = scope == 'vendor'
    data = _vendor_rows(doc) if vendor else _work_rows(doc)
    history = MaterialCheck.query.filter_by(scope=scope, order_id=doc.id, order_no=_identity(doc)).order_by(
        MaterialCheck.id.desc()).all()
    latest, data['history'] = {}, []
    for entry in history:
        saved = entry.snapshot
        latest.setdefault(entry.line_id, saved)
        data['history'].append(dict(id=entry.id, operator=entry.operator_id, time=str(entry.created_at), **saved))
    for row in data['rows']:
        old = latest.get(row['line'], {})
        row.update(consumed=0, balance=None if vendor else 0, recover=0, scrap=0, transit=0, reason='', proof='')
        if old and old['facts']['source'] == row['source'] and old['facts']['material'] == row['material']:
            row.update(old['values'])
            delta = max(0, round((row['returned'] or 0) - (old['facts']['returned'] or 0), 4))
            for field in (('transit',) if vendor else ('recover', 'balance')):
                offset = min(row[field], delta)
                row[field] = round(row[field] - offset, 4)
                delta = round(delta - offset, 4)
        if vendor:
            row['actual_gap'] = (round(row['issued'] - row['returned'] - row['balance'] - row['transit']
                                       - row['vendor_used'] - row['vendor_loss'] - row['vendor_wip'], 4)
                                 if row.get('vendor_used') is not None and row['balance'] is not None else None)
        row['gap'] = _gap(row, vendor)
        row['stale'] = bool(old and (old['facts'] != _facts(row) or old['basis'] != data['basis']))
        row['checked'] = bool(old.get('checked') and not row['stale'] and row['gap'] == 0)
    return data


def _record(doc, scope, data, cmd, user):
    vendor = scope == 'vendor'
    key = cmd.material if vendor else cmd.line
    row = next((r for r in data['rows'] if r['line'] == key), None)
    if not row or (not vendor and row['net'] is None):
        raise ValueError('无法唯一识别来源行，请核实领退料')
    if cmd.as_of and cmd.as_of != date.today():
        raise ValueError('仅允许按当前事实核对当日，历史请查看原快照')
    previous = next((r for r in data['history'] if r['facts']['line'] == key), None)
    if (previous or cmd.action == 'withdraw') and not cmd.reason.strip():
        raise ValueError('更正、复核或撤回请填写原因')
    values = dict(reason=cmd.reason.strip(), proof=cmd.proof.strip())
    if cmd.action == 'withdraw':
        if not previous:
            raise ValueError('尚无核对记录')
        values.update(balance=None if vendor else 0, consumed=0, recover=0, scrap=0, transit=0)
    else:
        if vendor and cmd.balance in (None, ''):
            raise ValueError('请明确填写实存，未报数不能按零计算')
        for name in (('balance', 'transit') if vendor else ('consumed', 'balance', 'recover', 'scrap')):
            qty = float(_number(getattr(cmd, name) or 0))
            if cmd.increment and name in ('consumed', 'scrap'):
                qty = round(qty + row[name], 2)
            from services.device_quantities import check_device_quantity
            check_device_quantity(db.session.get(Material, row['material']), qty)
            values[name] = qty
        actual = ('vendor_used', 'vendor_loss', 'vendor_wip')
        if vendor and any(getattr(cmd, k) not in (None, '') for k in actual):
            if not all(getattr(cmd, k) not in (None, '') for k in actual) or not values['proof']:
                raise ValueError('实际耗用、损耗、在制须有凭证，已核实为零请填零')
            for name in actual:
                values[name] = float(_number(getattr(cmd, name)))
        if vendor and values['transit'] and not values['proof']:
            raise ValueError('退回在途必须提供发运凭据')
        if values.get('scrap') and not values['reason']:
            raise ValueError('请说明报废原因')
    row.update(values)
    gap = _gap(row, vendor)
    if not vendor and gap < 0 and not cmd.draft:
        raise ValueError('确认数量超过净领，请核实或暂存')
    actual_gap = (round(row['issued'] - row['returned'] - values['balance'] - values['transit']
                        - values['vendor_used'] - values['vendor_loss'] - values['vendor_wip'], 4)
                  if 'vendor_used' in values else None)
    checked = gap == 0 and actual_gap in (None, 0) and not cmd.draft and cmd.action != 'withdraw'
    if not checked and not cmd.draft and not values['reason']:
        raise ValueError('未核清请填写差异原因或暂存')
    snapshot = dict(facts=_facts(row), basis=data['basis'], values=values, gap=gap,
                    actual_gap=actual_gap, checked=checked,
                    action=cmd.action, as_of=str(date.today()), increment=cmd.increment)
    db.session.add(MaterialCheck(order_id=doc.id, order_no=_identity(doc), operator_id=user.id,
                                 scope=scope, line_id=key, snapshot=snapshot))
