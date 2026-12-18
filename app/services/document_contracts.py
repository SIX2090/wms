"""Read-only contract labels shared by document views, prints and exports."""


def production_terms(order):
    """Resolve an issue or return through its original work order or project revision."""
    source = getattr(order, 'source_project_requisition_id', None)
    req = order
    if source:
        from db import db
        from models.documents import ProductionRequisition
        req = db.session.get(ProductionRequisition, source)
    if source and (not req or (order.source_work_order_id and req.work_order_id != order.source_work_order_id)):
        return None, '', ''
    work = getattr(req, 'work_order', None) or getattr(order, 'source_work_order', None)
    if getattr(order, 'work_order_no', None):
        work = order
    row = getattr(work, 'source_sales_order_item', None)
    head = getattr(work, 'source_sales_order', None)
    if getattr(work, 'source_sales_order_item_id', None) and not row:
        return None, '', ''
    if row and head and row.sales_order_id != head.id:
        return None, '', ''
    terms = line_terms(row, head)
    revision_id = getattr(req, 'project_bom_revision_id', None)
    if revision_id:
        from db import db
        from models import Contract
        from models.documents import ProjectBOMRevision
        revision = db.session.get(ProjectBOMRevision, revision_id)
        contract = db.session.get(Contract, revision.contract_id) if revision else None
        if not contract or (terms[0] and terms[0] != contract.id) or (terms[1] and terms[1] != contract.contract_no):
            return None, '', ''
        return contract.id, terms[1] or contract.contract_no, terms[2] or contract.project_name
    return terms


def line_terms(line, header):
    """Never combine a number from one project with another project's name."""
    line_id = getattr(line, 'contract_id', None)
    header_id = getattr(header, 'contract_id', None)
    number = getattr(line, 'contract_no', None)
    name = getattr(line, 'project_name', None)
    if not (line_id or number or name):
        number, name = getattr(header, 'contract_no', None), getattr(header, 'project_name', None)
        line_id = header_id
    if not (line_id or number or name) and (getattr(header, 'source_project_requisition_id', None)
                                           or getattr(header, 'source_work_order_id', None)):
        return production_terms(header)
    if line_id and (not number or not name):
        contract = getattr(line if getattr(line, 'contract_id', None) else header, 'contract', None)
        if contract and contract.id == line_id and (not number or number == contract.contract_no):
            number = number or contract.contract_no
            name = name or contract.project_name
    return line_id, number or '', name or ''


def document_terms(order):
    if getattr(order, 'work_order_no', None) or getattr(order, 'req_no', None):
        _, number, name = production_terms(order)
        return number or '待核对', name or '待核对'

    terms = [line_terms(line, order) for line in order.items] or [line_terms(None, order)]
    ids = {key for key, _, _ in terms if key}
    numbers = {number for _, number, _ in terms if number}
    names = {name for _, _, name in terms if name}
    if len(ids) > 1 or len(numbers) > 1:
        return '多合同，查看明细', '见明细'
    # 其他入库允许独立填写合同号或工程名。明细不一致时不能把某一行当成整单。
    if getattr(order, 'business_type', None) == '其他入库' and len(names) <= 1:
        pairs = {(number, name) for _, number, name in terms}
        if len(pairs) == 1:
            return terms[0][1], terms[0][2]
        return ('见明细' if numbers else ''), ('见明细' if names else '')
    if any(not number for _, number, _ in terms) or len(names) > 1:
        return '待核对', '待核对'
    return terms[0][1], next(iter(names), '待核对')
