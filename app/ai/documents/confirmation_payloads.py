"""AI-R08-F02 将识别结果或历史任务映射到人工核对表单，不保管会话或提交单据。"""
# AI_FIX_TASK: AI-R08-F02-FIX-ABILITY-20270101
import re
from ai.contracts import _ai_extract_external_message_id
from ai.documents.constants import _recognized_adjustment_type
from ai.documents.matching import _ai_match_extracted_items
from db import db
from models import PurchaseOrder


AI_MATCH_TYPE_LABELS = {
    'exact_code': '精确编码',
    'exact_name': '精确名称',
    'learned_alias': '别名匹配',
    'single_fuzzy': '模糊匹配',
    'multiple': '多个候选',
    'none': '未找到',
}


def _ai_context_purchase_order_id(context=None):
    page_url = (context or {}).get('page_url') or ''
    po_match = re.search(r'/purchase_order/(\d+)(?:\D|$)', page_url)
    if not po_match:
        return None
    try:
        return int(po_match.group(1))
    except ValueError:
        return None


def _ai_confirmation_payload(extracted, context=None, document_job_id=None):
    doc_type = str((extracted or {}).get('document_type') or '').strip().lower()
    if doc_type == 'sales_out':
        doc_type = 'sales_out_order'
    rows = []
    po_id = _ai_context_purchase_order_id(context)
    matched, unmatched = _ai_match_extracted_items((extracted or {}).get('items') or [], purchase_order_id=po_id)
    for row in matched:
        material = row['material']
        item = row.get('item') or {}
        match_type = row.get('match_type') or ''
        rows.append({
            'raw': row.get('raw') or material.code or material.name or '',
            'code': material.code or '',
            'name': material.name or '',
            'spec': item.get('spec') or row.get('spec') or material.spec or '',
            'unit': item.get('unit') or (material.unit.name if material.unit else ''),
            'raw_text': item.get('raw_text') or row.get('raw') or '',
            'batch_no': item.get('batch_no') or '',
            'barcode': item.get('barcode') or '',
            'box_count': item.get('box_count') or '',
            'pcs_per_box': item.get('pcs_per_box') or '',
            'confidence': item.get('confidence') or '',
            'remark': item.get('remark') or '',
            'quantity': row.get('quantity') or 0,
            'material_id': material.id,
            'match_status': 'matched',
            'match_type': match_type,
            'match_type_label': AI_MATCH_TYPE_LABELS.get(match_type, match_type),
        })
    for row in unmatched:
        item = row.get('item') or {}
        rows.append({
            'raw': row.get('title') or '',
            'code': item.get('code') or row.get('title') or '',
            'name': item.get('name') or '',
            'spec': item.get('spec') or row.get('spec') or '',
            'unit': item.get('unit') or '',
            'raw_text': item.get('raw_text') or row.get('title') or '',
            'batch_no': item.get('batch_no') or '',
            'barcode': item.get('barcode') or '',
            'box_count': item.get('box_count') or '',
            'pcs_per_box': item.get('pcs_per_box') or '',
            'confidence': item.get('confidence') or '',
            'remark': item.get('remark') or '',
            'quantity': row.get('quantity') or 0,
            'material_id': None,
            'match_status': 'unmatched',
            'reason': row.get('meta') or '',
        })
    source_purchase_order_id = _ai_context_purchase_order_id(context)
    source_purchase_order_no = ''
    if source_purchase_order_id:
        source_po = db.session.get(PurchaseOrder, source_purchase_order_id)
        source_purchase_order_no = source_po.order_no if source_po else ''
    direction = (extracted or {}).get('adjustment_type') or ''
    if doc_type == 'adjustment':
        direction = _recognized_adjustment_type(extracted.get('source_text') or extracted.get('ocr_text'), direction)
    return {
        'document_type': doc_type,
        'source_text': (extracted or {}).get('source_text') or '',
        'customer': (extracted or {}).get('customer') or '',
        'adjustment_type': direction,
        'source_purchase_order_id': source_purchase_order_id,
        'supplier': (extracted or {}).get('supplier') or '',
        'date': (extracted or {}).get('date') or '',
        'order_no': (extracted or {}).get('order_no') or '',
        'source_purchase_order_no': source_purchase_order_no,
        'document_job_id': document_job_id,
        'external_message_id': _ai_extract_external_message_id(context) or (extracted or {}).get('external_message_id') or '',
        'rows': rows,
    }


def _ai_document_job_confirmation_payload(job):
    rows = []
    direction = ''
    if job.document_type == 'adjustment':
        field = next((f for f in job.field_confirmations if f.field_name == 'adjustment_type'), None)
        direction = (field.confirmed_value or field.original_value) if field else _recognized_adjustment_type(job.source_text_summary)
    for item in sorted(job.items or [], key=lambda row: (row.line_no or 0, row.id or 0)):
        match_type = item.match_reason or ''
        rows.append({
            'raw': item.raw_text or item.code or item.name or '',
            'code': item.code or '',
            'name': item.name or '',
            'spec': item.spec or '',
            'unit': item.unit or (item.material.unit.name if item.material and item.material.unit else ''),
            'raw_text': item.raw_text or '',
            'batch_no': '',
            'barcode': '',
            'box_count': '',
            'pcs_per_box': '',
            'confidence': item.confidence if item.confidence is not None else '',
            'remark': item.match_reason or '',
            'quantity': item.quantity or 0,
            'material_id': item.material_id,
            'match_status': item.match_status or 'unmatched',
            'reason': item.match_reason or '',
            'match_type': match_type,
            'match_type_label': AI_MATCH_TYPE_LABELS.get(match_type, match_type) if match_type else '',
        })
    return {
        'document_type': job.document_type,
        'source_text': job.source_text_summary or '',
        'customer': job.customer or '',
        'supplier': job.supplier or '',
        'order_no': job.order_no or '',
        'adjustment_type': direction,
        'source_purchase_order_id': job.source_purchase_order_id,
        'source_purchase_order_no': job.source_purchase_order.order_no if job.source_purchase_order else '',
        'document_job_id': job.id,
        'rows': rows,
    }
