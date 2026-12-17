"""合同引用、删除拦截与项目名联动。"""

from db import db
from models import (
    AfterSaleOutOrderItem, InOrder, InOrderItem, OutOrder, OutOrderItem, PurchaseOrder,
    PurchaseOrderItem, PurchaseRequestItem, SalesOrder, SalesOrderItem,
)


_CONTRACT_DOCUMENT_REFERENCES = (
    (PurchaseRequestItem, '采购申请单（明细）'),
    (InOrder, '入库单（表头）'),
    (InOrderItem, '入库单（明细）'),
    (OutOrder, '出库单（表头）'),
    (OutOrderItem, '出库单（明细）'),
    (PurchaseOrder, '采购订单（表头）'),
    (PurchaseOrderItem, '采购订单（明细）'),
    (SalesOrder, '销售订单（表头）'),
    (SalesOrderItem, '销售订单（明细）'),
    (AfterSaleOutOrderItem, '售后出库单（明细）'),
)


def _contract_delete_blockers(contract):
    """同时检查外键和历史纯编号引用，包括只填在表头的合同。"""
    refs = []
    for model, label in _CONTRACT_DOCUMENT_REFERENCES:
        clauses = []
        if hasattr(model, 'contract_id'):
            clauses.append(model.contract_id == contract.id)
        if contract.contract_no:
            clauses.append(model.contract_no == contract.contract_no)
        if clauses and model.query.with_entities(model.id).filter(db.or_(*clauses)).first():
            refs.append(label)
    return ['已被' + '、'.join(refs) + '引用'] if refs else []


def sync_contract_project_name(contract_id, old_contract_no, new_contract_no,
                               new_project_name):
    """合同/工程档案改名（或改号）后，同步全部冗余存储的单据头与明细行
    （BUG-2026-09-17-001）。

    历史包袱：单据表同时冗余 contract_no/project_name 文本，原设计注释为
    「合同变更后历史单据保留原始值」——用户拍板改为**跟随同步**（2026-09-17：
    「更改工程名称之前单据上的工程名称没有同步更改」）。

    冗余字段消费点全量收口（R6 同类点不留遗漏）：InOrder / InOrderItem /
    OutOrder / OutOrderItem / AfterSaleOutOrderItem / PurchaseOrder /
    PurchaseOrderItem / SalesOrder / SalesOrderItem / PurchaseRequestItem 共 10 张表。

    匹配口径（与 _contract_delete_blockers 一致，两种引用方式都要命中）：
    - `contract_id == contract_id`（外键引用）；
    - 或 `contract_no == old_contract_no`（纯字符串引用，含历史未挂 FK 的行）。

    工程名称只改不写死：project_name 恒更新为新名；contract_no 仅在改号时
    （new != old）同步改写，未改号不动（保持单据号引用稳定）。
    返回 {表名: 更新行数}（仅含实际有改动的表），调用方在同一事务内提交。
    """
    result = {}
    if not old_contract_no and not contract_id:
        return result
    for model, _label in _CONTRACT_DOCUMENT_REFERENCES:
        clauses = []
        if contract_id and hasattr(model, 'contract_id'):
            clauses.append(model.contract_id == contract_id)
        if old_contract_no:
            clauses.append(model.contract_no == old_contract_no)
        if not clauses:
            continue
        updates = {'project_name': new_project_name}
        if new_contract_no and new_contract_no != old_contract_no:
            updates['contract_no'] = new_contract_no
        count = (model.query.filter(db.or_(*clauses))
                 .update(updates, synchronize_session=False))
        if count:
            result[model.__tablename__] = count
    return result
