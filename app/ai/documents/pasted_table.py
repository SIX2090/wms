"""AI-C07 剪贴板表格解析。保留原始数量和缺单据类型的提示标记。"""
import re

from ai.documents.constants import _recognized_adjustment_type
from ai.documents.message_extraction import _ai_guess_doc_type_from_text
from ai.documents.ocr_fields import _ai_extract_customer_from_text, _ai_ocr_number


def _ai_is_excel_table_document_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    return any(word in compact for word in (
        'excel转单据', 'Excel转单据', '表格转单据', '表格生成单据', '复制表格生成',
        'excel生成领料', 'excel生成入库', 'excel生成出库', 'excel生成采购入库',
        '表格生成领料', '表格生成入库', '表格生成出库', '粘贴表格',
        '剪贴板表格', 'excel表格',
    ))


def _ai_table_columns(line):
    line = (line or '').strip()
    if not line:
        return []
    if '\t' in line:
        return [part.strip() for part in line.split('\t')]
    if '|' in line:
        return [part.strip() for part in line.strip('|').split('|')]
    if ',' in line:
        return [part.strip() for part in line.split(',')]
    return [part.strip() for part in re.split(r'\s{2,}', line) if part.strip()]


def _ai_header_index(headers, aliases):
    lowered = [str(header or '').strip().lower() for header in headers]
    for alias in aliases:
        alias_key = alias.lower()
        for idx, header in enumerate(lowered):
            if header == alias_key or alias_key in header:
                return idx
    return None


def _ai_table_header_score(cols):
    if not cols:
        return 0
    score = 0
    if _ai_header_index(cols, ('物料编码', '编码', '料号', '品号', '货号', 'sku', 'code', 'material code')) is not None:
        score += 3
    if _ai_header_index(cols, ('物料名称', '品名', '名称', '产品名称', '商品名称', 'name', 'material name')) is not None:
        score += 2
    if _ai_header_index(cols, ('数量', '出库数量', '入库数量', '实发数量', '实收数量', '采购数量', 'qty', 'quantity')) is not None:
        score += 3
    if _ai_header_index(cols, ('单位', 'unit', 'uom')) is not None:
        score += 1
    return score


def _ai_table_header_value(text, aliases):
    text = (text or '').strip()
    if not text:
        return ''
    alias_keys = [str(alias or '').strip().lower() for alias in aliases if str(alias or '').strip()]
    for line in text.splitlines():
        raw_line = (line or '').strip()
        if not raw_line:
            continue
        normalized = raw_line.lower()
        for alias in alias_keys:
            if not normalized.startswith(alias):
                continue
            rest = raw_line[len(alias):].strip()
            if rest.startswith((':', '：', '=', '-')):
                rest = rest[1:].strip()
            if not rest:
                continue
            value = re.split(r'[，,；;|]', rest, maxsplit=1)[0].strip()
            if value:
                return value[:100]
    return ''


def _ai_extract_document_table_from_text(message):
    text = (message or '').strip()
    if not text:
        return None
    lines_raw = [line.strip() for line in text.splitlines() if line.strip()]
    table_rows = []
    for line in lines_raw:
        cols = _ai_table_columns(line)
        if len(cols) >= 2:
            table_rows.append(cols)
    if len(table_rows) < 2:
        return None

    doc_type = _ai_guess_doc_type_from_text(text)
    header_values = {
        'customer': _ai_table_header_value(text, ('客户', '客户名称', '收货客户', 'customer')),
        'supplier': _ai_table_header_value(text, ('供应商', '供应商名称', '供方', 'supplier')),
        'warehouse': _ai_table_header_value(text, ('仓库', '入库仓库', '出库仓库', '库位', 'warehouse')),
        'from_location': _ai_table_header_value(text, ('调出仓库', '调出库位', '源仓库', 'from', 'from warehouse')),
        'to_location': _ai_table_header_value(text, ('调入仓库', '调入库位', '目标仓库', 'to', 'to warehouse')),
        'remarks': _ai_table_header_value(text, ('备注', '说明', 'remark', 'remarks')),
    }
    header_idx = 0
    best_score = -1
    for idx, cols in enumerate(table_rows[:8]):
        score = _ai_table_header_score(cols)
        if score > best_score:
            best_score = score
            header_idx = idx
    header = table_rows[header_idx]
    code_idx = _ai_header_index(header, ('物料编码', '编码', '料号', '品号', '货号', 'sku', 'code', 'material code'))
    name_idx = _ai_header_index(header, ('物料名称', '品名', '名称', '产品名称', '商品名称', 'name', 'material name'))
    spec_idx = _ai_header_index(header, ('规格', '规格型号', '型号', 'spec', 'model'))
    qty_idx = _ai_header_index(header, ('数量', '出库数量', '入库数量', '实发数量', '实收数量', '采购数量', 'qty', 'quantity'))
    unit_idx = _ai_header_index(header, ('单位', 'unit', 'uom'))
    remark_idx = _ai_header_index(header, ('备注', '说明', 'remark', 'note'))

    data_rows = table_rows[header_idx + 1:]
    if qty_idx is None:
        # No clear header: treat the first row as data when it looks like code/name/qty.
        data_rows = table_rows
        code_idx, name_idx, spec_idx, qty_idx, unit_idx, remark_idx = 0, None, None, 1, None, None
        if len(data_rows[0]) >= 3 and not _ai_ocr_number(data_rows[0][1], 0):
            name_idx, qty_idx = 1, 2

    items = []
    for cols in data_rows[:100]:
        def col(idx):
            return cols[idx].strip() if idx is not None and idx < len(cols) else ''

        code = col(code_idx)
        name = col(name_idx)
        spec = col(spec_idx)
        quantity = _ai_ocr_number(col(qty_idx), 0)
        unit = col(unit_idx)
        remark = col(remark_idx)
        if not code and not name:
            continue
        if quantity <= 0:
            continue
        items.append({
            'code': code,
            'name': name,
            'spec': spec,
            'quantity': quantity,
            'unit': unit,
            'remark': remark,
            'raw_quantity': col(qty_idx),
            'raw_text': ' | '.join(cols)[:200],
            'confidence': 0.92,
        })

    if not items:
        return None
    if not doc_type:
        return {
            'needs_doc_type': True,
            'items': items,
            'source_text': text,
            **header_values,
        }
    source_parts = [text]
    if header_values.get('customer'):
        source_parts.append(f'客户：{header_values["customer"]}')
    if header_values.get('supplier'):
        source_parts.append(f'供应商：{header_values["supplier"]}')
    if header_values.get('warehouse'):
        source_parts.append(f'仓库：{header_values["warehouse"]}')
    if header_values.get('from_location') or header_values.get('to_location'):
        source_parts.append(f'从{header_values.get("from_location") or ""}转到{header_values.get("to_location") or ""}')
    extracted = {
        'document_type': doc_type,
        'items': items,
        'source_text': '\n'.join(part for part in source_parts if part),
        **header_values,
    }
    if doc_type == 'adjustment':
        extracted['adjustment_type'] = _recognized_adjustment_type(text)
    if doc_type in ('sales_out_order', 'out_order'):
        extracted['customer'] = header_values.get('customer') or _ai_extract_customer_from_text(text)
    return extracted
