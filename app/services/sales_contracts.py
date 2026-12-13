"""Resolve every sales line to one canonical contract before saving its draft."""


def _contract_fields(record):
    return {key: getattr(record, key, None) for key in ('contract_id', 'contract_no', 'project_name')}


def _sales_contract(data, label):
    cid = str(data.get('contract_id') if data.get('contract_id') is not None else '').strip()
    number = str(data.get('contract_no') or '').strip()
    project = str(data.get('project_name') or '').strip()
    if not (cid or number or project):
        return None, None, None
    if cid and (not cid.isdecimal() or len(cid) > 18):
        raise ValueError(f'{label}合同档案标识无效，请重新选择合同')
    if not cid and not number:
        raise ValueError(f'{label}请填写合同编号，不能仅凭工程名称关联合同')
    from models import Contract
    archive = (Contract.query.filter_by(id=int(cid)).first() if cid
               else Contract.query.filter_by(contract_no=number).first())
    if not archive or archive.status != 'active':
        raise ValueError(f'{label}合同 {number or cid} 不存在或已停用，请核对合同档案')
    if ((number and number != archive.contract_no) or (project and project != archive.project_name)):
        raise ValueError(f'{label}合同档案、编号与工程名称不一致，请核对原单并重新选择合同')
    return archive.id, archive.contract_no, archive.project_name


def _common_sales_contract(terms):
    return terms[0] if terms and len(set(terms)) == 1 else (None, None, None)


def _sales_contract_plan(payload, items, order=None, previous=None):
    """An omitted line retains its identity. An explicit blank clears it."""
    header = _contract_fields(order)
    supplied = any(key in payload for key in header)
    if supplied:
        header = payload
    terms = []
    for index, data in enumerate(items):
        if not any(key in data for key in ('contract_id', 'contract_no', 'project_name')):
            prior = _contract_fields(previous[index]) if previous else {}
            data = prior if not supplied and any(prior.values()) else header
        terms.append(_sales_contract(data, f'第 {index + 1} 条明细：'))
    common = _common_sales_contract(terms)
    if supplied:
        requested = _sales_contract(header, '订单：')
        if any(requested) and requested != common:
            raise ValueError('单头合同与明细不一致，请按明细选择合同，多合同订单请留空单头合同')
    return common, terms
