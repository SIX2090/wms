# -*- coding: utf-8 -*-
"""按物料编码批量导入更新存放库位（Material.storage_location）的解析、预检与落库服务。

设计约束：
- 仅更新存量物料的 ``storage_location``（选填常规存放位置），不新增物料、不改动库存或出入库流程。
- 支持 2 列 Excel（物料编码、库位），表头顺序不限，自动忽略无关列。
- 支持两段式（dry_run 预检 → 确认导入），默认空库位单元格跳过不清空原值，避免半成品表格误擦库位。
"""
from __future__ import annotations

import io
import unicodedata
from zipfile import BadZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from db import db

PREVIEW_LIMIT = 500
_QUERY_BATCH_SIZE = 500

_HEADER_ALIASES = {
    'code': (
        '物料编码', '物料代码', '存货编码', '商品编码', '材料编码',
        '编码', '代码', 'code', 'material_code',
    ),
    'storage_location': (
        '库位', '存放库位', '货位', '存放位置', '默认库位',
        'storage_location', 'location',
    ),
}
_LABEL_TO_FIELD = {
    label.lower(): field
    for field, labels in _HEADER_ALIASES.items()
    for label in labels
}


def build_material_location_template_stream():
    """生成 2 列库位导入标准 .xlsx 模板流。"""
    wb = Workbook()
    ws = wb.active
    ws.title = '库位导入模板'
    ws.append(['物料编码', '库位'])
    ws.append(['MAT-001', 'A1'])
    ws.column_dimensions['A'].width = 20
    ws.column_dimensions['B'].width = 18
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return output


def _cell_text(row, idx):
    if idx >= len(row):
        return ''
    value = row[idx]
    if value is None:
        return ''
    return str(value).strip()


def _load_materials_by_codes(codes):
    from models import Material

    found = {}
    unique_codes = list(dict.fromkeys(codes))
    for offset in range(0, len(unique_codes), _QUERY_BATCH_SIZE):
        chunk = unique_codes[offset:offset + _QUERY_BATCH_SIZE]
        for mat in Material.query.filter(Material.code.in_(chunk)).all():
            found[mat.code] = mat
    return found


def parse_and_plan_material_location_import(file_stream, *, max_rows, allow_clear=False):
    """解析上传的 .xlsx 并生成预检/落库计划（只读，不修改数据库）。

    返回 (plan, error_msg)：失败时 plan 为 None，error_msg 为中文原因。
    """
    from utils import sanitize_text_input

    try:
        wb = load_workbook(file_stream, read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, KeyError, ValueError):
        return None, '文件不是有效的 .xlsx 表格；旧版 .xls 请用 Excel 另存为 .xlsx 后重新导入'

    try:
        ws = wb.active
        rows_iter = ws.iter_rows(values_only=True)
        try:
            raw_header = next(rows_iter)
        except StopIteration:
            return None, 'Excel 文件为空，请使用库位导入模板填写物料编码和库位'

        header_row = [str(cell).strip() if cell is not None else '' for cell in raw_header]
        col_map = {}
        for idx, label in enumerate(header_row):
            field = _LABEL_TO_FIELD.get(label.lower())
            if not field:
                continue
            if field in col_map:
                return None, f'重复表头：{label} 与 {header_row[col_map[field]]} 映射到同一字段'
            col_map[field] = idx

        missing = []
        if 'code' not in col_map:
            missing.append('物料编码')
        if 'storage_location' not in col_map:
            missing.append('库位')
        if missing:
            detected = ', '.join(h for h in header_row if h) or '（空）'
            return None, f'Excel 表头缺少必要列（{"、".join(missing)}）。检测到的表头：{detected}'

        code_idx = col_map['code']
        loc_idx = col_map['storage_location']

        parsed_rows = []
        data_row_count = 0
        for row_idx, row in enumerate(rows_iter, start=2):
            raw_code = _cell_text(row, code_idx)
            raw_loc = _cell_text(row, loc_idx)
            if not raw_code and not raw_loc:
                continue
            data_row_count += 1
            if data_row_count > max_rows:
                return None, f'本次导入超过系统参数设置的导入上限 {max_rows} 行，请拆分文件后再导入'
            parsed_rows.append((row_idx, raw_code, raw_loc))
    finally:
        wb.close()

    normalized_codes = []
    preliminary = []
    seen_codes = {}
    duplicate_count = 0

    for row_idx, raw_code, raw_loc in parsed_rows:
        norm_code = unicodedata.normalize('NFKC', raw_code).strip()
        if not norm_code:
            preliminary.append({
                'row_no': row_idx,
                'code': '',
                'raw_loc': raw_loc,
                'error': '物料编码为空',
            })
            continue
        if len(norm_code) > 50:
            preliminary.append({
                'row_no': row_idx,
                'code': norm_code[:50],
                'raw_loc': raw_loc,
                'error': '物料编码不能超过 50 个字符',
            })
            continue
        clean_code = sanitize_text_input(norm_code, max_len=50)
        if not clean_code:
            preliminary.append({
                'row_no': row_idx,
                'code': norm_code,
                'raw_loc': raw_loc,
                'error': '物料编码包含非法字符',
            })
            continue
        if len(raw_loc) > 100:
            preliminary.append({
                'row_no': row_idx,
                'code': clean_code,
                'raw_loc': raw_loc[:100],
                'error': f'库位不能超过 100 个字符（当前 {len(raw_loc)}）',
            })
            continue
        if clean_code in seen_codes:
            duplicate_count += 1
            preliminary.append({
                'row_no': row_idx,
                'code': clean_code,
                'raw_loc': raw_loc,
                'error': f'表内重复编码（与第 {seen_codes[clean_code]} 行重复，请合并后重试）',
            })
            continue
        seen_codes[clean_code] = row_idx
        clean_loc = sanitize_text_input(raw_loc, max_len=100)
        normalized_codes.append(clean_code)
        preliminary.append({
            'row_no': row_idx,
            'code': clean_code,
            'new_loc': clean_loc,
            'error': '',
        })

    materials_by_code = _load_materials_by_codes(normalized_codes) if normalized_codes else {}

    preview_rows = []
    updates = []
    skip_details = []
    assign_count = 0
    change_count = 0
    clear_count = 0
    unchanged_count = 0
    skipped_count = 0

    for item in preliminary:
        row_no = item['row_no']
        code = item['code']
        if item['error']:
            skipped_count += 1
            reason = item['error']
            skip_details.append(f'第{row_no}行（{code or "空编码"}）：{reason}')
            if len(preview_rows) < PREVIEW_LIMIT:
                preview_rows.append({
                    'row_no': row_no,
                    'material_code': code,
                    'material_name': '',
                    'old_location': '',
                    'new_location': item.get('raw_loc', ''),
                    'action': 'skip',
                    'change_type': 'skip',
                    'reason': reason,
                })
            continue

        mat = materials_by_code.get(code)
        if mat is None:
            skipped_count += 1
            reason = '物料编码不存在'
            skip_details.append(f'第{row_no}行（{code}）：{reason}')
            if len(preview_rows) < PREVIEW_LIMIT:
                preview_rows.append({
                    'row_no': row_no,
                    'material_code': code,
                    'material_name': '',
                    'old_location': '',
                    'new_location': item['new_loc'],
                    'action': 'skip',
                    'change_type': 'skip',
                    'reason': reason,
                })
            continue

        old_loc = (mat.storage_location or '').strip()
        new_loc = item['new_loc']

        if not new_loc and not allow_clear:
            skipped_count += 1
            reason = '库位为空（默认跳过不清空；如需清空请勾选“允许空值清空库位”）'
            skip_details.append(f'第{row_no}行（{code}）：库位为空已跳过')
            if len(preview_rows) < PREVIEW_LIMIT:
                preview_rows.append({
                    'row_no': row_no,
                    'material_code': code,
                    'material_name': mat.name or '',
                    'old_location': old_loc,
                    'new_location': '',
                    'action': 'skip',
                    'change_type': 'skip',
                    'reason': reason,
                })
            continue

        if new_loc == old_loc:
            unchanged_count += 1
            if len(preview_rows) < PREVIEW_LIMIT:
                preview_rows.append({
                    'row_no': row_no,
                    'material_code': code,
                    'material_name': mat.name or '',
                    'old_location': old_loc,
                    'new_location': new_loc,
                    'action': 'unchanged',
                    'change_type': 'unchanged',
                    'reason': '库位未变化',
                })
            continue

        if not old_loc and new_loc:
            change_type = 'assign'
            assign_count += 1
        elif old_loc and not new_loc:
            change_type = 'clear'
            clear_count += 1
        else:
            change_type = 'change'
            change_count += 1

        updates.append({
            'row_no': row_no,
            'material_id': mat.id,
            'code': mat.code,
            'name': mat.name or '',
            'old_location': old_loc,
            'new_location': new_loc,
            'change_type': change_type,
        })
        if len(preview_rows) < PREVIEW_LIMIT:
            preview_rows.append({
                'row_no': row_no,
                'material_code': mat.code,
                'material_name': mat.name or '',
                'old_location': old_loc,
                'new_location': new_loc,
                'action': 'update',
                'change_type': change_type,
                'reason': '',
            })

    total_rows = len(preliminary)
    plan = {
        'total_rows': total_rows,
        'updatable_count': len(updates),
        'assign_count': assign_count,
        'change_count': change_count,
        'clear_count': clear_count,
        'unchanged_count': unchanged_count,
        'skipped_count': skipped_count,
        'duplicate_count': duplicate_count,
        'truncated': total_rows > PREVIEW_LIMIT,
        'rows': preview_rows,
        'updates': updates,
        'skip_details': skip_details,
    }
    return plan, None


def apply_material_location_import_plan(plan):
    """在单事务内把预检通过的库位变更批量写入 Material.storage_location。"""
    from models import Material

    updates = plan.get('updates') or []
    if not updates:
        return {
            'updated_count': 0,
            'assign_count': 0,
            'change_count': 0,
            'clear_count': 0,
            'old_snapshots': [],
            'new_snapshots': [],
        }

    ids = [entry['material_id'] for entry in updates]
    by_id = {}
    for offset in range(0, len(ids), _QUERY_BATCH_SIZE):
        chunk = ids[offset:offset + _QUERY_BATCH_SIZE]
        for mat in Material.query.filter(Material.id.in_(chunk)).all():
            by_id[mat.id] = mat

    old_snapshots = []
    new_snapshots = []
    updated_count = 0
    for entry in updates:
        mat = by_id.get(entry['material_id'])
        if mat is None:
            continue
        old_val = mat.storage_location or ''
        new_val = entry['new_location'] or ''
        mat.storage_location = new_val or None
        old_snapshots.append({'id': mat.id, 'code': mat.code, 'storage_location': old_val})
        new_snapshots.append({'id': mat.id, 'code': mat.code, 'storage_location': new_val})
        updated_count += 1

    db.session.commit()
    return {
        'updated_count': updated_count,
        'assign_count': plan.get('assign_count', 0),
        'change_count': plan.get('change_count', 0),
        'clear_count': plan.get('clear_count', 0),
        'old_snapshots': old_snapshots,
        'new_snapshots': new_snapshots,
    }
