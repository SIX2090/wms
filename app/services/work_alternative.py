"""替代只改变原需求的履行量。实物与流水始终归实际领料行。"""
from datetime import date
from decimal import Decimal

from db import db
from models import Material, WorkAlternative, ProductionRequisition as Req, ProductionRequisitionItem as Line
from services.alternative_basis import _rules, _logical, _equiv
from services.device_quantities import check_device_quantity
from services.order_numbering import generate_order_no
from services.packing import _number
from services.stock_primitives import get_warehouse_stock_quantities_for_materials


def _define(wo, cmd, user):
    if wo.status not in ('draft', 'released', 'in_progress'):
        raise ValueError('工单已结束')
    editable = _rules(wo).filter_by(line_id=None)
    if cmd.action == 'disable':
        rule = editable.filter_by(id=cmd.rule).first()
        if not rule:
            raise ValueError('只能停用本工单待发布的规则')
        rule.enabled = False
        return
    orig = (Material.query.filter_by(id=cmd.material) if cmd.material else
            Material.query.filter_by(code=cmd.original_code.strip())).filter_by(status='active').first()
    actual = Material.query.filter_by(code=cmd.code.strip(), status='active').first()
    if not orig or not actual or orig == actual or not orig.unit_id or not actual.unit_id:
        raise ValueError('请选择不同且基本单位明确的有效物料')
    if actual.id == wo.material_id or (cmd.begin and cmd.end and cmd.begin > cmd.end):
        raise ValueError('替代物料或有效期错误')
    for row in editable:
        if row.original_id == actual.id or row.actual_id == orig.id:
            raise ValueError('不允许反向或连环替代')
        if row.original_id == orig.id and row.actual_id == actual.id:
            raise ValueError('此替代关系已存在')
    ratio = _number(cmd.ratio, positive=True, digits=6)
    db.session.add(WorkAlternative(work_id=wo.id, work_no=wo.work_order_no, operator_id=user.id,
                   original_id=orig.id, actual_id=actual.id, ratio=format(ratio.normalize(), 'f'),
                   original_unit=orig.unit_id, actual_unit=actual.unit_id, begin=cmd.begin, end=cmd.end))


def _remaining(wo, revision, excluding=None):
    from services.project_bom_supply import project_issue_quantities
    if revision:
        return {k: v['available_to_issue'] for k, v in project_issue_quantities(revision, exclude_id=excluding).items()}
    available = {r.material_id: round(r.planned_qty - (r.issued_qty or 0) + (r.returned_qty or 0), 2)
                 for r in wo.materials}
    for doc in wo.requisitions:
        if doc.status == 'pending' and doc.id != excluding:
            for row in doc.items:
                mid, qty = _logical(row)
                available[mid] = round(available.get(mid, 0) - qty, 2)
    return available


def _options(wo, excluding=None):
    from services.project_bom_supply import _contract_revision
    revision = _contract_revision(wo)
    keys = {r.id: r.material_id for r in (revision.items if revision else wo.materials)}
    options, templates = [], []
    remaining = None
    rules = _rules(wo).order_by(WorkAlternative.id).all()
    for r in rules:
        orig, actual = (db.session.get(Material, x) for x in (r.original_id, r.actual_id))
        if not orig or not actual:
            continue
        option = dict(id=r.id, original=orig.id, actual=actual.id, ratio=r.ratio, line=r.line_id,
                      version=r.revision_id, code=actual.code, original_code=orig.code,
                      begin=str(r.begin or ''), end=str(r.end or ''))
        if not r.line_id:
            templates.append(option)
        elif (keys.get(r.line_id) == orig.id and r.revision_id == (revision.id if revision else None)
              and wo.status in ('released', 'in_progress') and wo.issue_warehouse
              and wo.issue_warehouse.status == 'active' and orig.status == actual.status == 'active'
              and orig.unit_id == r.original_unit and actual.unit_id == r.actual_unit
              and (not r.begin or r.begin <= date.today()) and (not r.end or r.end >= date.today())):
            if remaining is None:
                remaining = _remaining(wo, revision, excluding)
                stock = get_warehouse_stock_quantities_for_materials(wo.issue_warehouse, {x.actual_id for x in rules})
            options.append(dict(option, remaining=remaining.get(orig.id, 0), stock=stock.get(actual.id, 0)))
    return dict(options=options, rules=templates, version=revision.id if revision else None)


def _validate(wo, key, quantity, excluding=None):
    option = next((r for r in _options(wo, excluding)['options'] if r['id'] == key), None)
    if not option:
        raise ValueError('工单、替代行、仓库、有效期或版本已变化')
    qty = _number(quantity, positive=True)
    check_device_quantity(db.session.get(Material, option['actual']), float(qty))
    equivalent = _equiv(qty, option)
    if (not equivalent or Decimal(str(equivalent)) * Decimal(option['ratio']) != qty
            or equivalent > option['remaining'] or float(qty) > option['stock']):
        raise ValueError('替代量不能准确折算、超过原行可领量或本仓库存不足')
    check_device_quantity(db.session.get(Material, option['original']), equivalent)
    return dict(option, equivalent=equivalent, quantity=float(qty))


def _guard(req):
    for row in req.items:
        sub = row.substitution
        if sub:
            wo = req.work_order
            if (not wo or len(req.items) != 1 or not wo.issue_warehouse or req.warehouse != wo.issue_warehouse.name
                    or row.material_id != sub['actual'] or row.quantity != sub['quantity']
                    or req.project_bom_revision_id != sub['version'] or row.unit_id != row.material.unit_id):
                raise ValueError('替代领料来源已变化，请重新下推')
            option = _validate(wo, sub['id'], row.quantity, req.id)
            if any(option[k] != sub[k] for k in ('original', 'actual', 'line', 'version', 'ratio')):
                raise ValueError('替代依据已变化')


def _issue(wo, cmd, user):
    if not cmd.reason.strip():
        raise ValueError('请填写替代原因')
    from core.settings import location_management_enabled
    if location_management_enabled() and not cmd.location.strip():
        raise ValueError('请选择发料库位')
    sub = _validate(wo, cmd.rule, cmd.quantity)
    mat = db.session.get(Material, sub['actual'])
    req = Req(req_no=generate_order_no('REQ'), date=date.today(), bom_id=wo.bom_id, work_order_id=wo.id,
              production_order=wo.work_order_no, project_bom_revision_id=sub['version'], requisition_kind='standard',
              purpose=f"替代 {sub['original_code']}，{cmd.reason}"[:200], warehouse=wo.issue_warehouse.name,
              operator_id=user.id, status='pending', location=cmd.location)
    db.session.add(req)
    db.session.flush()
    db.session.add(Line(requisition_id=req.id, material_id=mat.id, quantity=sub['quantity'], issued_quantity=0,
                        unit_id=mat.unit_id, substitution=sub, remark=cmd.reason[:180]))
    db.session.flush()
    return req.id
