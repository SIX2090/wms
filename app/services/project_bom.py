"""Project material totals and immutable version snapshots."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from sqlalchemy.orm import joinedload

from db import db
from models.documents import ProjectBOMItem, ProjectBOMRevision, SalesOrder, SalesOrderItem, WorkOrder
from models.master_data import Contract, Material


def project_work_order_contract(work_order):
    line = getattr(work_order, 'source_sales_order_item', None)
    order = getattr(work_order, 'source_sales_order', None) or (line.sales_order if line else None)
    if line and order and getattr(line, 'sales_order_id', None) and line.sales_order_id != order.id:
        return None
    from services.document_contracts import line_terms

    cid, number, _ = line_terms(line, order)
    if cid and number:
        contract = db.session.get(Contract, cid)
        if not contract or contract.contract_no != number:
            return None
    return cid


def _legacy_project_work_order_ids(contract_id):
    return db.session.query(WorkOrder.id).outerjoin(
        SalesOrderItem, WorkOrder.source_sales_order_item_id == SalesOrderItem.id,
    ).outerjoin(
        SalesOrder, SalesOrder.id == db.func.coalesce(SalesOrderItem.sales_order_id, WorkOrder.source_sales_order_id),
    ).filter(db.func.coalesce(SalesOrderItem.contract_id, SalesOrder.contract_id) == contract_id)


def _bom_works(contract_id):
    orders = WorkOrder.query.filter(WorkOrder.id.in_(_legacy_project_work_order_ids(contract_id)))
    return [work for work in orders.order_by(WorkOrder.id) if project_work_order_contract(work) == contract_id]


def _select_work(contract_id, requested=None):
    works = _bom_works(contract_id)
    if requested is not None:
        for work in works:
            if str(work.id) == str(requested):
                return work
        raise ValueError('工单不属于此合同工程')
    if len(works) > 1:
        raise ValueError('该合同有多张工单，请先选择对应工单的 BOM 总表')
    return works[0] if works else None


def _work_versions(contract_id, work_order_id):
    query = ProjectBOMRevision.query.filter_by(contract_id=contract_id)
    if work_order_id:
        works = _bom_works(contract_id)
        # Only a single, unambiguous work order may consult a pre-planning sheet.
        if len(works) == 1 and works[0].id == work_order_id:
            return query.filter(db.or_(ProjectBOMRevision.work_order_id == work_order_id,
                                       ProjectBOMRevision.work_order_id.is_(None)))
    return query.filter_by(work_order_id=work_order_id)


def latest_project_bom(contract_id, work_order_id=None):
    return _work_versions(contract_id, work_order_id).order_by(ProjectBOMRevision.number.desc()).first()


def project_sales_quantities(contract_id, work_order_id=None):
    """Snapshots support technical review after a sales amendment."""
    rows = db.session.query(SalesOrderItem.id, SalesOrderItem.quantity).join(SalesOrder).filter(
        db.or_(SalesOrderItem.contract_id == contract_id,
               db.and_(SalesOrderItem.contract_id.is_(None), SalesOrder.contract_id == contract_id)),
        SalesOrder.status.in_(('confirmed', 'closed')),
    ).all()
    if work_order_id:
        work = db.session.get(WorkOrder, work_order_id)
        if work and work.source_sales_order_item_id:
            rows = [row for row in rows if row.id == work.source_sales_order_item_id]
    return {str(row.id): row.quantity for row in rows}


def _quantity(value):
    try:
        quantity = Decimal(str(value))
        if quantity.is_finite() and 0 < quantity <= 999999999:
            quantity = quantity.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            if quantity > 0:
                return float(quantity)
    except (InvalidOperation, ValueError):
        pass
    raise ValueError('用量须为大于零且最多两位小数的有效数量')


def _original_rows(revision):
    if revision is None:
        return {}
    return {row.material_id: _project_bom_row(row) for row in revision.items}


def _project_bom_row(item):
    return {
        'material_id': item.material_id, 'code': item.code, 'name': item.name, 'spec': item.spec,
        'unit_id': item.unit_id, 'unit_name': item.unit_name, 'quantity': item.quantity,
    }


def prepare_project_bom_rows(revision, submitted, *, replace):
    """Validate an absolute replacement or the explicitly edited rows."""
    before = _original_rows(revision)
    after = {} if replace else before.copy()
    seen = set()
    codes = {str(row.code or '').strip() for row in submitted}
    materials = {
        row.code: row for row in Material.query.options(joinedload(Material.unit), joinedload(Material.category))
        .filter(Material.code.in_(codes - {''})).all()
    }
    previous_codes = {row['code']: mid for mid, row in before.items()}
    for index, row in enumerate(submitted, 1):
        code = str(row.code or '').strip()
        index = getattr(row, 'excel_row', None) or index
        label = f'第 {index} 行（{code or "无编码"}）'
        if not code:
            raise ValueError(f'{label} 请填写物料编码')
        if row.remove:
            mid = previous_codes.get(code)
            if mid is None:
                raise ValueError(f'{label} 当前总表没有此物料')
        else:
            material = materials.get(code)
            if material is None or material.status != 'active':
                raise ValueError(f'{label} 物料不存在或已停用')
            if not material.unit or (row.unit and row.unit.strip() not in
                                     (material.unit.name, material.unit.code)):
                raise ValueError(f'{label} 请使用该物料的库存单位')
            mid = material.id
        if mid in seen:
            raise ValueError(f'{label} 物料重复，请合并后录入')
        seen.add(mid)
        if row.remove:
            after.pop(mid, None)
            continue
        try:
            from services.device_quantities import check_device_quantity
            check_device_quantity(material, row.quantity)
            quantity = _quantity(row.quantity)
        except ValueError as error:
            raise ValueError(f'{label} {error}') from error
        after[mid] = {
            'material_id': mid, 'code': material.code, 'name': material.name, 'spec': material.spec or '',
            'unit_id': material.unit_id, 'unit_name': material.unit.name, 'quantity': quantity,
        }
    return after


def project_bom_difference(revision, candidate):
    before = _original_rows(revision)
    changes = []
    for material_id in sorted(before.keys() | candidate.keys(),
                              key=lambda mid: (candidate.get(mid) or before[mid])['code']):
        old, new = before.get(material_id), candidate.get(material_id)
        old_quantity = old['quantity'] if old else 0
        new_quantity = new['quantity'] if new else 0
        if old_quantity != new_quantity or (old and new and old['unit_id'] != new['unit_id']):
            changes.append({
                'code': (new or old)['code'], 'name': (new or old)['name'],
                'spec': (new or old)['spec'], 'unit': (new or old)['unit_name'],
                'before': old_quantity, 'after': new_quantity,
                'change': None if old and new and old['unit_id'] != new['unit_id'] else round(new_quantity - old_quantity, 2),
                'old_unit': old['unit_name'] if old else '',
            })
    return changes


def save_project_bom_revision(contract, current, candidate, *, operator_id, source_name, note, work_order_id=None):
    last = db.session.query(db.func.max(ProjectBOMRevision.number)).filter_by(contract_id=contract.id).scalar()
    revision = ProjectBOMRevision(
        contract_id=contract.id, number=(last or 0) + 1, work_order_id=work_order_id,
        operator_id=operator_id, source_name=source_name, note=note,
        sales_quantities=project_sales_quantities(contract.id, work_order_id),
    )
    db.session.add(revision)
    db.session.flush()
    db.session.add_all(ProjectBOMItem(revision_id=revision.id, **row) for row in candidate.values())
    from services.alternative_basis import _freeze
    _freeze(work_order_id, revision)
    return revision
