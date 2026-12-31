"""工单领退料与 BOM 用量差异查询。按来源行归集实际领用和退料。"""
from sqlalchemy.orm import joinedload, selectinload

from db import db
from models import (
    BOM, BOMItem, Contract, InOrder, InOrderItem, Material, ProductionRequisition,
    ProductionRequisitionItem, WorkOrder, WorkOrderMaterial,
)
from services.report_filters import _document_warehouse_scope, _keyword_tokens, _safe_float, _statement_scope_ready


def _requisition_no_from_return_purpose(purpose):
    prefix = '生产退料：原领料单 '
    text = (purpose or '').strip()
    rest = text[len(prefix):].strip() if text.startswith(prefix) else ''
    return rest.split()[0].split('/')[0].strip() if rest else ''


def _requisition_return_map(req_nos, filters, kw_clause=None, *, scopes=None, scoped_returns=None):
    """按精确领料单号前缀匹配汇总已完成「生产退料」入库数量（防 REQ-1 误吞 REQ-10）。"""
    clean_nos = {no.strip() for no in (req_nos or ()) if no and no.strip()}
    if not clean_nos:
        return {}, {}
    query = (
        InOrderItem.query
        .join(InOrder, InOrderItem.in_order_id == InOrder.id)
        .join(Material, InOrderItem.material_id == Material.id)
        .filter(
            InOrder.business_type == '其他入库',
            InOrder.status == 'completed',
            InOrder.purpose.like('生产退料：原领料单 %'),
        )
    )
    if not filters.get('all_warehouses'):
        wh_clause = _document_warehouse_scope(InOrder, filters)
        if wh_clause is not None:
            query = query.filter(wh_clause)
    if filters.get('start_date'):
        query = query.filter(InOrder.date >= filters['start_date'])
    if filters.get('end_date'):
        query = query.filter(InOrder.date <= filters['end_date'])
    if filters.get('material_id'):
        query = query.filter(InOrderItem.material_id == filters['material_id'])
    if kw_clause is not None:
        query = query.filter(kw_clause)
    items = query.options(
        joinedload(InOrderItem.in_order),
        joinedload(InOrderItem.material).joinedload(Material.unit),
    ).all()

    by_req_no = {}
    by_material = {}
    for item in items:
        matched_no = _requisition_no_from_return_purpose(item.in_order.purpose)
        if matched_no not in clean_nos:
            continue
        qty = _safe_float(item.quantity)
        by_req_no[matched_no] = round(by_req_no.get(matched_no, 0.0) + qty, 4)
        mat = item.material
        if mat is not None:
            if scoped_returns is not None:
                key = scopes.get(matched_no), mat.id
                scoped_returns[key] = scoped_returns.get(key, 0.0) + qty
            m_entry = by_material.setdefault(mat.id, {
                'material_code': mat.code or '',
                'material_name': mat.name or '',
                'spec': mat.spec or '',
                'unit': mat.unit.name if mat.unit else '',
                'returned_qty': 0.0,
            })
            m_entry['returned_qty'] = round(m_entry['returned_qty'] + qty, 4)
    return by_req_no, by_material


def _collect_work_order_return_map(work_order_ids, filters, kw_clause=None, *, scopes=None, scoped_returns=None):
    """按关联生产工单 ID 汇总已完成「生产退料」入库（避免与按原领料单匹配重复累加）。"""
    clean_ids = {int(wid) for wid in (work_order_ids or ()) if wid}
    if not clean_ids:
        return {}
    query = (
        InOrderItem.query
        .join(InOrder, InOrderItem.in_order_id == InOrder.id)
        .join(Material, InOrderItem.material_id == Material.id)
        .filter(
            InOrder.status == 'completed',
            InOrder.source_work_order_id.in_(clean_ids),
            InOrder.work_order_in_kind == 'production_return',
            ~InOrder.purpose.like('生产退料：原领料单 %'),
        )
    )
    if not filters.get('all_warehouses'):
        wh_clause = _document_warehouse_scope(InOrder, filters)
        if wh_clause is not None:
            query = query.filter(wh_clause)
    if filters.get('start_date'):
        query = query.filter(InOrder.date >= filters['start_date'])
    if filters.get('end_date'):
        query = query.filter(InOrder.date <= filters['end_date'])
    if filters.get('material_id'):
        query = query.filter(InOrderItem.material_id == filters['material_id'])
    if kw_clause is not None:
        query = query.filter(kw_clause)
    items = query.options(
        joinedload(InOrderItem.material).joinedload(Material.unit),
        joinedload(InOrderItem.in_order),
    ).all()
    by_material = {}
    for item in items:
        mat = item.material
        if mat is None:
            continue
        qty = _safe_float(item.quantity)
        if scoped_returns is not None:
            key = scopes.get(item.in_order.source_work_order_id), mat.id
            scoped_returns[key] = scoped_returns.get(key, 0.0) + qty
        m_entry = by_material.setdefault(mat.id, {
            'material_code': mat.code or '',
            'material_name': mat.name or '',
            'spec': mat.spec or '',
            'unit': mat.unit.name if mat.unit else '',
            'returned_qty': 0.0,
        })
        m_entry['returned_qty'] = round(m_entry['returned_qty'] + qty, 4)
    return by_material


def _build_requisition_variance_report(filters):
    """《工单领退料与BOM超领分析》：对比多级 BOM 计划用量 vs 工单实际净领用。"""
    from models.documents import ProjectBOMRevision
    from services.operations_reports import (
        compute_requisition_variance, expand_bom_requirements, requisition_variance_columns,
    )
    columns = requisition_variance_columns()
    if not _statement_scope_ready(filters):
        return columns, [], {'count': 0, 'quantity': 0, 'amount': 0}

    kw = (filters.get('material_code') or '').strip()
    po_kw = (filters.get('production_order') or '').strip()

    req_query = ProductionRequisition.query.filter(ProductionRequisition.status == 'completed')
    if not filters.get('all_warehouses'):
        wh_clause = _document_warehouse_scope(ProductionRequisition, filters)
        if wh_clause is not None:
            req_query = req_query.filter(wh_clause)
    start_date = filters.get('start_date')
    if start_date:
        return_headers = db.session.query(InOrder.purpose, InOrder.source_work_order_id).filter(
            InOrder.status == 'completed', InOrder.date >= start_date,
            db.or_(InOrder.purpose.like('生产退料：原领料单 %'),
                   InOrder.work_order_in_kind == 'production_return'),
        )
        if filters.get('end_date'):
            return_headers = return_headers.filter(InOrder.date <= filters['end_date'])
        if not filters.get('all_warehouses'):
            return_warehouse = _document_warehouse_scope(InOrder, filters)
            if return_warehouse is not None:
                return_headers = return_headers.filter(return_warehouse)
        origin_numbers = set()
        origin_work_ids = set()
        for purpose, source_work_id in return_headers:
            req_no = _requisition_no_from_return_purpose(purpose)
            if req_no:
                origin_numbers.add(req_no)
            elif source_work_id:
                origin_work_ids.add(source_work_id)
        req_query = req_query.filter(db.or_(
            ProductionRequisition.date >= start_date,
            ProductionRequisition.req_no.in_(origin_numbers),
            ProductionRequisition.work_order_id.in_(origin_work_ids),
        ))
    if filters.get('end_date'):
        req_query = req_query.filter(ProductionRequisition.date <= filters['end_date'])
    if po_kw:
        project_revisions = db.session.query(ProjectBOMRevision.id).join(
            Contract, Contract.id == ProjectBOMRevision.contract_id,
        ).filter(db.or_(Contract.contract_no.icontains(po_kw, autoescape=True),
                        Contract.project_name.icontains(po_kw, autoescape=True)))
        req_query = req_query.filter(db.or_(
            ProductionRequisition.production_order.icontains(po_kw, autoescape=True),
            ProductionRequisition.project_bom_revision_id.in_(project_revisions),
        ))
    reqs = req_query.options(
        joinedload(ProductionRequisition.work_order).selectinload(WorkOrder.materials).joinedload(WorkOrderMaterial.material).joinedload(Material.unit),
        joinedload(ProductionRequisition.work_order).selectinload(WorkOrder.materials).joinedload(WorkOrderMaterial.unit),
        selectinload(ProductionRequisition.items).joinedload(ProductionRequisitionItem.material).joinedload(Material.unit),
        selectinload(ProductionRequisition.items).joinedload(ProductionRequisitionItem.unit),
    ).all()
    if not reqs:
        return columns, [], {'count': 0, 'quantity': 0, 'amount': 0}

    project_revision_ids = {req.project_bom_revision_id for req in reqs if req.project_bom_revision_id}
    revisions = {
        revision.id: revision for revision in ProjectBOMRevision.query.options(selectinload(ProjectBOMRevision.items))
        .filter(ProjectBOMRevision.id.in_(project_revision_ids)).all()
    } if project_revision_ids else {}
    # 期前领料仅供本期退料追溯，不能把当时整张用料表算作本期计划。
    period_revision_ids = {
        req.project_bom_revision_id for req in reqs
        if req.project_bom_revision_id and (not start_date or not req.date or req.date >= start_date)
    }
    project_plans = {}
    for revision in revisions.values():
        if revision.id not in period_revision_ids:
            continue
        key = (revision.contract_id, revision.work_order_id)
        current = project_plans.get(key)
        if current is None or revision.number > current.number:
            project_plans[key] = revision

    # 构建只读多级 BOM 树，绝不改写任何物料成本
    bom_nodes = {}
    for bom in BOM.query.filter(BOM.status == 'active').options(
        selectinload(BOM.items).joinedload(BOMItem.material).joinedload(Material.unit),
        selectinload(BOM.items).joinedload(BOMItem.unit),
    ).all():
        bom_nodes[bom.id] = {
            'bom_no': bom.bom_no or '',
            'product_code': bom.product_code or '',
            'items': [
                {
                    'material_id': bi.material_id,
                    'material_code': bi.material.code if bi.material else '',
                    'material_name': bi.material.name if bi.material else '',
                    'spec': bi.material.spec if bi.material else '',
                    'unit': (bi.unit.name if bi.unit else '') or (bi.material.unit.name if bi.material and bi.material.unit else ''),
                    'quantity': _safe_float(bi.quantity),
                }
                for bi in (bom.items or ())
            ],
        }
    for bom in BOM.query.filter(BOM.status == 'active', BOM.parent_bom_id.isnot(None)).all():
        parent_node = bom_nodes.get(bom.parent_bom_id)
        if parent_node is not None:
            for item_node in parent_node['items']:
                if item_node['material_code'] and item_node['material_code'] == (bom.product_code or ''):
                    item_node['child_bom_id'] = bom.id

    planned_map = {}
    issued_map = {}
    project_material_versions = {}
    scoped_plans = {}
    scoped_issues = {}
    scoped_returns = {}
    scopes_by_req = {}
    scopes_by_work = {}
    contract_numbers = dict(db.session.query(Contract.id, Contract.contract_no).filter(
        Contract.id.in_({cid for cid, _ in project_plans})).all()) if project_plans else {}
    source_labels = {}
    for revision in project_plans.values():
        source_scope = ('project', revision.contract_id, revision.work_order_id)
        source_labels[source_scope] = contract_numbers.get(revision.contract_id, '')
        for item in revision.items:
            if filters.get('material_id') and item.material_id != filters['material_id']:
                continue
            entry = planned_map.setdefault(item.material_id, {
                'material_code': item.code, 'material_name': item.name, 'spec': item.spec,
                'unit': item.unit_name, 'planned_qty': 0.0,
            })
            entry['planned_qty'] = round(entry['planned_qty'] + _safe_float(item.quantity), 4)
            project_material_versions.setdefault(item.code, set()).add(revision.number)
            scoped_plans[source_scope, item.material_id] = _safe_float(item.quantity)
    seen_work_orders = set()
    seen_mo_ids = set()
    req_nos = []
    for req in reqs:
        req_nos.append(req.req_no)
        project_revision = revisions.get(req.project_bom_revision_id)
        if project_revision:
            source_scope = ('project', project_revision.contract_id, project_revision.work_order_id)
            if project_revision.work_order_id and req.work_order:
                source_labels[source_scope] = req.work_order.work_order_no
        elif req.work_order_id:
            source_scope = ('mo', req.work_order_id)
            source_labels[source_scope] = req.work_order.work_order_no if req.work_order else req.req_no
        else:
            source_scope = ('legacy', req.production_order or req.req_no, req.bom_id)
            source_labels[source_scope] = req.production_order or req.req_no
        scopes_by_req[req.req_no] = source_scope
        if req.work_order_id:
            scopes_by_work[req.work_order_id] = source_scope
        # 优先采用生产工单冻结的 BOM 用料快照（含工单计划套数与损耗率），同一工单多次领料仅计一次
        if req.work_order_id:
            seen_mo_ids.add(req.work_order_id)
        if start_date and req.date and req.date < start_date:
            continue
        if not req.project_bom_revision_id and req.work_order_id and req.work_order:
            mo_key = ('mo', req.work_order_id)
            if mo_key not in seen_work_orders:
                seen_work_orders.add(mo_key)
                for wm in (req.work_order.materials or ()):
                    if filters.get('material_id') and wm.material_id != filters['material_id']:
                        continue
                    wmat = wm.material
                    w_unit = (wm.unit.name if wm.unit else '') or (wmat.unit.name if wmat and wmat.unit else '')
                    entry = planned_map.setdefault(wm.material_id, {
                        'material_code': wmat.code if wmat else '',
                        'material_name': wmat.name if wmat else '',
                        'spec': wmat.spec if wmat else '',
                        'unit': w_unit,
                        'planned_qty': 0.0,
                    })
                    quantity = _safe_float(wm.planned_qty)
                    entry['planned_qty'] = round(entry['planned_qty'] + quantity, 4)
                    scoped_plans[source_scope, wm.material_id] = quantity
        elif not req.project_bom_revision_id and req.bom_id and req.bom_id in bom_nodes:
            wo_key = ((req.production_order or '').strip() or f'__req__{req.id}', req.bom_id)
            if wo_key not in seen_work_orders:
                seen_work_orders.add(wo_key)
                expanded = expand_bom_requirements(req.bom_id, bom_nodes, sets=1.0)
                for mid, info in expanded['items'].items():
                    if filters.get('material_id') and mid != filters['material_id']:
                        continue
                    entry = planned_map.setdefault(mid, {
                        'material_code': info['material_code'],
                        'material_name': info['material_name'],
                        'spec': info['spec'],
                        'unit': info['unit'],
                        'planned_qty': 0.0,
                    })
                    entry['planned_qty'] = round(entry['planned_qty'] + info['planned_qty'], 4)
                    scoped_plans[source_scope, mid] = info['planned_qty']
        for item in (req.items or ()):
            mat = item.material
            if mat is None:
                continue
            if filters.get('material_id') and mat.id != filters['material_id']:
                continue
            entry = issued_map.setdefault(mat.id, {
                'material_code': mat.code or '',
                'material_name': mat.name or '',
                'spec': mat.spec or '',
                'unit': (item.unit.name if item.unit else '') or (mat.unit.name if mat.unit else ''),
                'issued_qty': 0.0,
            })
            quantity = _safe_float(item.quantity)
            entry['issued_qty'] = round(entry['issued_qty'] + quantity, 4)
            key = source_scope, mat.id
            scoped_issues[key] = scoped_issues.get(key, 0.0) + quantity

    _, returned_map = _requisition_return_map(req_nos, filters, scopes=scopes_by_req, scoped_returns=scoped_returns)
    wo_returned = _collect_work_order_return_map(seen_mo_ids, filters, scopes=scopes_by_work, scoped_returns=scoped_returns)
    for mid, wrow in wo_returned.items():
        if mid in returned_map:
            returned_map[mid]['returned_qty'] = round(returned_map[mid]['returned_qty'] + wrow['returned_qty'], 4)
        else:
            returned_map[mid] = wrow
    if filters.get('material_id'):
        returned_map = {k: v for k, v in returned_map.items() if k == filters['material_id']}
    if kw:
        tokens = [t.lower() for t in _keyword_tokens(kw)]
        def _match_kw(row_dict):
            blob = f"{row_dict.get('material_code', '')} {row_dict.get('material_name', '')} {row_dict.get('spec', '')}".lower()
            return all(tok in blob for tok in tokens)
        planned_map = {k: v for k, v in planned_map.items() if _match_kw(v)}
        issued_map = {k: v for k, v in issued_map.items() if _match_kw(v)}
        returned_map = {k: v for k, v in returned_map.items() if _match_kw(v)}

    rows, summary = compute_requisition_variance(planned_map, issued_map, returned_map)
    source_overruns = {}
    for (scope, mid), issued_qty in scoped_issues.items():
        difference = round(issued_qty - scoped_returns.get((scope, mid), 0) - scoped_plans.get((scope, mid), 0), 4)
        if difference > 0 and scope in source_labels and mid in issued_map:
            code = issued_map[mid]['material_code']
            source_overruns.setdefault(code, []).append(f'{source_labels[scope]} +{difference:g}')
    for row in rows:
        overruns = source_overruns.get(row['material_code'])
        if overruns:
            row['remark'] = '；'.join(filter(None, (row['remark'], '超领来源 ' + '、'.join(sorted(overruns)))))
        versions = project_material_versions.get(row['material_code'])
        if versions:
            versions_text = '、'.join(str(number) for number in sorted(versions))
            note = f'工程计划按本次关联版本 {versions_text} 的工程总量计，实绩按所选期间和仓库'
            row['remark'] = '；'.join(filter(None, (row['remark'], note)))
            if row['variance_status'] == '节料':
                row['variance_status'] = '低于计划'
    if project_material_versions:
        summary['breakdown_text'] = summary['breakdown_text'].replace('节料 ', '低于计划 ')
    summary['amount'] = summary['over_count']
    return columns, rows, summary
