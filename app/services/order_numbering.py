"""单据编号：复用原调用事务和序列服务，不新建会话。"""

import re
from datetime import datetime

from db import db
from models import (
    AdjustmentOrder, AfterSaleOutOrder, BOM, InOrder, InventoryCheck, InventoryCheckScan, MrpRun,
    OpeningStockDoc, OutOrder, ProductionRequisition, PurchaseOrder, PurchaseRequest, SalesOrder,
    SubcontractIssue, SubcontractOrder, SubcontractReceive, TransferOrder, WorkOrder,
)
from services.import_rows import _get_excel_cell


def generate_order_no(prefix='NO'):
    """Generate order number with database lock to prevent duplicates in concurrent environment."""
    if prefix == 'OUT':
        prefix = 'OU'

    # The sequence is protected by the caller's database transaction. A Python
    # mutex here can deadlock a writer needing a second number against a waiter
    # holding the mutex while blocked on that writer's database transaction.
    from services.native_request_idempotency import activate_native_business_transaction
    activate_native_business_transaction()

    return _generate_order_no_locked(prefix)


def _numbering_existing_max(model, field_name, base):
    """Read complete historical suffixes while the sequence write lock is held."""
    column = getattr(model, field_name)
    maximum = 0
    # Locking a document here could invert the lock order of a concurrent edit
    # or delete. The persistent sequence owns allocation and survives deletion.
    query = model.query
    numbers = [number for (number,) in query.with_entities(column).filter(column.like(base + '%')).all()]
    # Respect a caller's no_autoflush block while accounting for unflushed
    # imported numbers and edits in this same transaction.
    numbers.extend(getattr(row, field_name) for row in query.session.new.union(query.session.dirty)
                   if isinstance(row, model))
    for number in numbers:
        suffix = number[len(base):] if isinstance(number, str) and number.startswith(base) else ''
        if not re.fullmatch(r'[0-9]+', suffix):
            continue
        sequence = int(suffix)  # Excessive values must fail, never fall back to 0001.
        if sequence > maximum:
            maximum = sequence
    return maximum


def _generate_order_no_locked(prefix):
    from flask import has_request_context, request
    from services.document_numbering import preview_document_number, reserve_document_number
    base = prefix + datetime.now().strftime('%y%m')
    families = {
        'IN': ((InOrder, 'order_no'),), 'PI': ((InOrder, 'order_no'),),
        'OI': ((InOrder, 'order_no'),), 'OU': ((OutOrder, 'order_no'),),
        'SO': ((OutOrder, 'order_no'), (SalesOrder, 'order_no')),
        'OO': ((OutOrder, 'order_no'),), 'CK': ((InventoryCheck, 'check_no'),),
        'CS': ((InventoryCheckScan, 'check_no'),),
        'SC': ((SubcontractOrder, 'order_no'),), 'SUB': ((SubcontractOrder, 'order_no'),),
        'WW': ((SubcontractOrder, 'order_no'),),  # Existing legacy subcontract prefix.
        'SF': ((SubcontractIssue, 'issue_no'),),
        'SR': ((SubcontractReceive, 'receive_no'), (InOrder, 'order_no')),
        'PR': ((PurchaseRequest, 'request_no'), (OutOrder, 'order_no')),
        'PO': ((PurchaseOrder, 'order_no'),), 'ASO': ((AfterSaleOutOrder, 'order_no'),),
        'BOM': ((BOM, 'bom_no'),), 'REQ': ((ProductionRequisition, 'req_no'),),
        'WO': ((WorkOrder, 'work_order_no'),),
        'MRP': ((MrpRun, 'run_no'),),
        'TF': ((TransferOrder, 'transfer_no'),), 'ADJ': ((AdjustmentOrder, 'adjustment_no'),),
        'QS': ((OpeningStockDoc, 'doc_no'),),
    }
    if prefix == 'SQ':
        from models import SalesQuotation
        families[prefix] = ((SalesQuotation, 'quote_no'),)
    if prefix not in families:
        raise ValueError('不支持的单据编号前缀')

    def existing_maximum():
        maximum = max((_numbering_existing_max(model, field, base)
                       for model, field in families[prefix]), default=0)
        return maximum

    allocate = (preview_document_number if has_request_context() and
                request.method in ('GET', 'HEAD') else reserve_document_number)
    return allocate(db.session, base, existing_maximum)


def _order_no_from_row(row, col_map, key, prefix):
    return _get_excel_cell(row, col_map, key) or generate_order_no(prefix)


def generate_sales_order_no():
    return generate_order_no('SO')
