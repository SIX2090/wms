"""Project progress assembled from source lines. No pricing or stock writes."""
from datetime import date, timedelta

from db import db
from models.documents import (
    InOrder, InOrderItem, ProductionRequisition, ProjectBOMRevision, ProjectFollowUp,
    PurchaseOrder, PurchaseOrderItem, PurchaseRequestItem, SalesOrder, SalesOrderItem, WorkOrder,
)
from models.master_data import Contract, Material, Warehouse
from services.document_contracts import line_terms
from services.project_bom import _bom_works, latest_project_bom, project_sales_quantities
from services.project_bom_supply import _warehouse_projects, _project_request_lines, project_issue_quantities
from services.sales_fulfillment import contract_fulfillment_rows, sales_dispatch_snapshot
from services.subcontract_receipts import subcontract_receipt_balances
from services.work_order_sync import work_order_net_materials


def _sales(groups):
    from services.warehouse_identity import warehouse_id_or_legacy_text

    sources = {}
    for wh in Warehouse.query.all():
        orders = SalesOrder.query.filter(SalesOrder.status.in_(('confirmed', 'closed')),
                                         warehouse_id_or_legacy_text(SalesOrder, wh))
        if not orders.first():
            continue
        _, available, _ = sales_dispatch_snapshot(wh)
        for row in contract_fulfillment_rows(orders, wh):
            line = db.session.get(SalesOrderItem, row['line_id'])
            cid, number, _ = line_terms(line, line.sales_order)
            key = row['order_id'], line.material_id
            free = min(row['pending'], max(0, available.get(key, 0)))
            available[key] = available.get(key, 0) - free
            if cid not in groups or (number and groups[cid]['contract'].contract_no != number):
                continue
            g = groups[cid]
            sources[line.id] = g
            g['sales'].append(row)
            g['customers'].add(row['customer'])
            g['pending'] |= row['pending'] > 0
            if row['review']:
                g['issues'].add(row['review'])
            if row['pending'] and row['delivery_date']:
                g['dates'].append(row['delivery_date'])
            text = (f"{row['customer']} · 接单 {row['date']} · 交期 {row['delivery_date'] or '未定'} · "
                    f"{row['material']}（{row['unit'] or '单位待核'}）订 {row['ordered']:g}，"
                    f"实发 {row['shipped']:g}，待发 {row['pending']:g}，草稿 {row['held']:g}，"
                    f"结案余量 {row['closed_balance']:g}，退 {row['returned']:g}，补 {row['replacement']:g}，"
                    f"{wh.name} 可发 {free:g}（含本单草稿）")
            g['details'].append(('接单与交付', row['order_no'], '/sales/' + str(row['order_id']), text))
            for kind, refs in row['references'].items():
                target = 'in_order' if 'return' in kind else 'after_sale_out' if kind == 'replacement' else 'out_order'
                for doc_id, no, warehouse in sorted(refs):
                    label = {'shipped': '已发货', 'returned': '退货', 'replacement': '售后补发',
                             'held': '待发草稿'}.get(kind, '来源待核')
                    g['details'].append((label, no, f'/{target}/{doc_id}', f"{warehouse} · {row['order_no']}"))
    return sources


def _work(groups, sources, role):
    work_map = {}
    for wo in WorkOrder.query.order_by(WorkOrder.id):
        g = sources.get(wo.source_sales_order_item_id)
        if not g and not wo.source_sales_order_item_id and wo.parent_work_order_id:
            g = work_map.get(wo.parent_work_order_id)
        if not g or (wo.source_sales_order_item and wo.source_sales_order_id and
                     wo.source_sales_order_item.sales_order_id != wo.source_sales_order_id):
            continue
        work_map[wo.id] = g
        if role == 'purchase':
            continue
        g['works'].append(wo)
        net = work_order_net_materials(wo.id)
        if (wo.completed_quantity or wo.status == 'completed') and not any(qty > 0 for qty in net.values()):
            g['issues'].add(f'{wo.work_order_no} 已完工未领料')
        if wo.status in ('released', 'in_progress', 'draft'):
            g['pending'] = True
        remaining = max(0, wo.planned_quantity - (wo.completed_quantity or 0))
        status = dict(draft='待下达', released='已排产', in_progress='生产中', closed='结案',
                      completed='已完工').get(wo.status, wo.status)
        g['details'].append(('生产', wo.work_order_no, f'/work_order/{wo.id}',
                             f'{wo.material.code} · {status} · 计划 {wo.planned_quantity:g}，'
                             f'完工入库 {wo.completed_quantity or 0:g}，待入库 {remaining if wo.status != "closed" else 0:g}'
                             f' · 计划完工 {wo.planned_end_date or "未定"}'))
        for doc in InOrder.query.filter_by(source_work_order_id=wo.id):
            kind = '生产退料' if doc.work_order_in_kind == 'production_return' else '完工入库'
            g['details'].append((kind, doc.order_no, f'/in_order/{doc.id}', _quantities(doc)))
    if role == 'purchase':
        return
    for doc in ProductionRequisition.query.filter(db.or_(ProductionRequisition.work_order_id.in_(work_map),
                                                        ProductionRequisition.project_bom_revision_id.isnot(None))):
        rev = db.session.get(ProjectBOMRevision, doc.project_bom_revision_id) if doc.project_bom_revision_id else None
        g = work_map.get(doc.work_order_id) if doc.work_order_id else groups.get(rev.contract_id) if rev else None
        if not g or (rev and g['contract'].id != rev.contract_id):
            continue
        current = latest_project_bom(rev.contract_id, doc.work_order_id) if rev else None
        if rev and not doc.work_order_id:
            g['issues'].add(f'{doc.req_no} 未标明工单，须核对原始领料凭证')
        if doc.status == 'pending' and rev and (not current or rev.id != current.id):
            g['issues'].add(f'{doc.req_no} 领料草稿仍用旧版 BOM')
        kind = '补料' if doc.requisition_kind == 'supplement' else '领料'
        g['details'].append((kind, doc.req_no, f'/requisition/{doc.id}', _quantities(doc)))


def _quantities(doc):
    status = '已完成' if doc.status == 'completed' else '草稿'
    return f'{status} · {doc.warehouse} · ' + '，'.join(
        f'{item.material.code} × {item.quantity:g}' for item in doc.items if item.material)


def _purchase_status(value):
    return {'pending': '待处理', 'draft': '草稿', 'approved': '已审批', 'rejected': '已驳回',
            'ordered': '已下单', 'confirmed': '已确认', 'partial': '部分到货', 'closed': '已结案',
            'completed': '已完成', 'cancelled': '已取消'}.get(value, '状态待核')


def _procurement(g, role):
    requests = _project_request_lines(g['contract'].id).all()
    for line in requests:
        doc = line.purchase_request
        g['details'].append(('请购', doc.request_no, f'/purchase_request/{doc.id}',
                             f'{line.material_code} × {line.quantity:g} · 需求 {doc.expected_date or "未定"} · {_purchase_status(doc.status)}'))
    if not requests or role not in ('admin', 'warehouse', 'purchase', 'production'):
        return
    lines = PurchaseOrderItem.query.filter(PurchaseOrderItem.purchase_request_item_id.in_([r.id for r in requests]))
    for line in lines:
        po = db.session.get(PurchaseOrder, line.purchase_order_id)
        code = db.session.get(Material, line.material_id).code
        receipts = InOrderItem.query.filter_by(source_purchase_order_item_id=line.id).all()
        posted = sum(item.quantity for item in receipts if item.in_order.status == 'completed')
        need = line.purchase_request_item_id
        due = next(r.purchase_request.expected_date for r in requests if r.id == need)
        from services.purchase_fulfillment import remaining_confirmed_receipt
        pending = max(0, line.quantity - posted)
        confirmed = remaining_confirmed_receipt(line, posted, pending)
        if pending and po.status not in ('completed', 'closed', 'cancelled'):
            if not due:
                g['issues'].add(f'{code} 需料日未定')
            if confirmed < pending or not line.confirmed_receipt_date:
                g['issues'].add(f'{code} 有待确认到货数量')
            if due and line.confirmed_receipt_date and line.confirmed_receipt_date > due and confirmed:
                g['issues'].add(f'{code} 供应商确认交期晚于需料日')
        if role == 'production':
            g['details'].append(('到料', code, '', f'实收 {posted:g} · 待收 {pending:g} · 已确认待收 {confirmed:g} · '
                                 f'预计 {po.expected_date or "未定"} · 供应商确认 {line.confirmed_receipt_date or "未定"}'))
            continue
        vendor = po.supplier.name if po.supplier else '供应商待核'
        text = (f'{vendor} · {code} × {line.quantity:g} · 预计 {po.expected_date or "未定"} · '
                f'确认 {line.confirmed_receipt_date or "未定"} · {_purchase_status(po.status)}')
        g['details'].append(('采购', po.order_no, f'/purchase_order/{po.id}', text))
        for item in receipts:
            doc = db.session.get(InOrder, item.in_order_id)
            g['details'].append(('采购入库', doc.order_no, f'/in_order/{doc.id}',
                                 f'{doc.warehouse} · {code} × {item.quantity:g} · {doc.date} · {_purchase_status(doc.status)}'))


def _materials(g, plan, role, work=None):
    cid = g['contract'].id
    wid = work.id if work else None
    prefix = f'{work.work_order_no} ' if work else ''
    revision = plan.get('revision') or latest_project_bom(cid, wid)
    if not revision:
        g['issues'].add(prefix + '未确认工程 BOM')
        g['missing_bom'] = True
        return
    g['version'] = f"{g['version']}、V{revision.number}" if g['version'] else revision.number
    if revision.sales_quantities != project_sales_quantities(cid, wid):
        g['issues'].add('销售需求已变更，请复核 BOM')
    url = f'/contract/{cid}/project-bom'
    if work:
        url += f'?work_order={wid}'
    link = f'{prefix}V{revision.number}'
    g['details'].append(('工程 BOM', link, url, f'确认于 {revision.created_at:%Y-%m-%d} · {revision.note}'))
    if plan:
        g['details'].append(('试算顺序', link, url,
                             f"需料日 {plan['due'] or '未定'} · 交期 {plan['delivery'] or '未定'}"))
    balances = plan.get('rows') or project_issue_quantities(revision)
    if not plan and work and work.status in ('draft', 'released', 'in_progress'):
        g['issues'].add('本仓无在执行的排产，未分配库存')
    for mid, row in balances.items():
        mat = db.session.get(Material, mid)
        name = f'{prefix}{mat.code} {mat.name}（{mat.unit.name if mat.unit else "单位待核"}）' if mat else f'物料 ID {mid}'
        text = (f"{name} 需 {row['total']:g}，实领 {row['issued']:g}，退 {row['returned']:g}，"
                f"净领 {row['net']:g}，待领 {row['still_needed']:g}，"
                f"草稿占用 {row['pending_issue']:g}，可新增 {row['available_to_issue']:g}")
        if row['surplus'] or row['pending_issue'] + row['net'] > row['total']:
            g['issues'].add(f'{name} 超计划领料或重复占用')
        if row['still_needed'] and work and work.status == 'completed':
            g['issues'].add(f'{name} 已有完工仍待领，请核对用量')
        if (row['still_needed'] and work and work.status == 'completed'
                and work.source_sales_order_item and work.source_sales_order_item.shipped_quantity):
            g['issues'].add(f'{name} 已有发货仍待领料，请核对')
        if 'shortage' in row:
            if row['shortage']:
                g['issues'].add(f"{name} 缺 {row['shortage']:g}")
                g['short'] = True
            if row['overdue']:
                g['issues'].add(f"{name} 逾期未到 {row['overdue']:g}")
            text += (f" · 可用 {row['stock']:g}，前序占用 {row['prior']:g}，分配 {row['allocated']:g}，"
                     f"单独缺 {row['single_shortage']:g}，合并缺 {row['shortage']:g} · 未转单 {row['unordered']:g}，"
                     f"已购 {row['ordered']:g}，净收 {row['received']:g}，有效在途 {row['inbound']:g}，"
                     f"未确认 {row['unconfirmed']:g}，逾期 {row['overdue']:g}，"
                     f"退货待补 {row['replacement']:g}，终止 {row['terminated']:g}")
        g['details'].append(('物料', link, url, text))


def _history(g):
    latest = set()
    for item in ProjectFollowUp.query.filter_by(contract_id=g['contract'].id).order_by(ProjectFollowUp.id.desc()):
        g['revision'] = max(item.id, g['revision'])
        if item.subcontract:
            doc = item.subcontract
            link = f'/subcontract/{doc.id}'
            g['details'].append(('委外订单', doc.order_no, link, f'{doc.warehouse} · 交期 {doc.deadline or "未定"}'))
            for move in doc.issue_orders + doc.receive_orders:
                kind = '委外发料' if hasattr(move, 'issue_no') else '委外收回'
                g['details'].append((kind, doc.order_no, link, _quantities(move)))
            for mid, (planned, received) in subcontract_receipt_balances(doc).items():
                code = db.session.get(Material, mid).code
                text = (f'{code} 委外 {planned:g}，已收 {received:g}，'
                        f'差额 {max(0, planned - received):g} · {doc.status}')
                g['details'].append(('委外', doc.order_no, link, text))
            for record in doc.progress_records:
                if record.process_type == 'short_close':
                    g['details'].append(('短收结案', doc.order_no, link, record.remark))
            if doc.status != 'completed':
                g['pending'] = True
        if item.stage not in latest and item.stage != '委外':
            if item.state != '完成':
                g['pending'] = True
                if item.due:
                    g['dates'].append(item.due)
                if item.stage == '异常' or item.state == '受阻':
                    g['issues'].add(f'{item.note} · {item.owner} · {item.due or "待定"}')
            latest.add(item.stage)
        g['details'].append((item.stage, item.state, '',
                             f'{item.note} · {item.owner} · 预计 {item.due or "待定"} · '
                             f'{item.operator.username} 录于 {item.created_at:%m-%d %H:%M}'))


def project_progress_rows(warehouse, role, search='', view=''):
    groups = {c.id: dict(contract=c, customers=set(), sales=[], works=[], dates=[], details=[], pending=False,
                         issues=set(), revision=0, version=None, short=False)
              for c in Contract.query.order_by(Contract.contract_no)}
    sources = _sales(groups)
    _work(groups, sources, role)
    plans = _warehouse_projects(warehouse) if warehouse else {}
    today = date.today()
    result = []
    for cid, g in groups.items():
        c = g['contract']
        fields = [c.contract_no, c.project_name, *g['customers'], *(r['order_no'] for r in g['sales'])]
        if not any(search.casefold() in field.casefold() for field in fields):
            continue
        _history(g)
        works = _bom_works(cid)
        g['missing_bom'] = False
        for work in works or [None]:
            _materials(g, plans.get((cid, work.id if work else None), {}), role, work)
        if len(works) > 1 and latest_project_bom(cid):
            g['issues'].add('历史总表未标明工单，未自动分配，请核对')
        _procurement(g, role)
        g['due'] = min(g['dates'], default=None)
        g['overdue'] = bool(g['due'] and g['due'] < today)
        g['soon'] = bool(g['due'] and today <= g['due'] <= today + timedelta(days=7))
        g['pending'] |= not g['sales']
        g['customers'] = sorted(g['customers'])
        g['issues'] = sorted(g['issues'])
        if not view or g[view]:
            result.append(g)
    return result
