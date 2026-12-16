# -*- coding: utf-8 -*-
"""采购/入库 Excel 导入未知物料编码预检与防误建档辅助服务（D-07）。

背景：
- 系统保留合法导入建档能力，但输错一个物料编码时，旧逻辑直接静默新建
  「名称=编码、无单位、单价=0」的垃圾物料并建单。
- 本模块在真正落库前以纯只读方式逐行扫描未知编码，明确标出缺失名称/单位等
  风险，默认拦截并输出逐行预览清单供操作人纠正编码或显式确认后再建档。
"""
from __future__ import annotations


def inspect_import_unknown_materials(rows_meta):
    """纯只读扫描待导入行的物料编码，识别未知编码与可复用已有物料。

    参数 ``rows_meta``：可迭代的 dict，每项包含：
      ``row_no``、``order_no``、``material_code``、``material_name``、
      ``spec``、``unit``。
    返回 dict：
      - ``unknown_materials``：逐行未知编码清单（按原行序）；
      - ``reusable_materials``：编码未命中但按名称+规格可复用已有启用物料的行；
      - ``unknown_count``：未知编码行数；
      - ``incomplete_count``：无独立物料名称（名称为空或名称等于编码）的未知行数。
    """
    from models import Material
    from services.material_lookup import find_material_by_name_spec_brand

    normalized_rows = []
    codes = set()
    for meta in rows_meta or []:
        code = str(meta.get('material_code') or '').strip()
        if not code:
            continue
        item = {
            'row_no': int(meta.get('row_no') or 0),
            'order_no': str(meta.get('order_no') or '').strip(),
            'material_code': code,
            'material_name': str(meta.get('material_name') or '').strip(),
            'spec': str(meta.get('spec') or '').strip(),
            'unit': str(meta.get('unit') or '').strip(),
        }
        normalized_rows.append(item)
        codes.add(code)

    existing_by_code = {}
    if codes:
        for mat in Material.query.filter(Material.code.in_(list(codes))).all():
            existing_by_code[mat.code] = mat

    unknown_materials = []
    reusable_materials = []
    for item in normalized_rows:
        code = item['material_code']
        if code in existing_by_code:
            continue
        reusable = None
        if item['material_name']:
            reusable = find_material_by_name_spec_brand(
                item['material_name'], item['spec'], active_only=True
            )
        if reusable is not None:
            reusable_materials.append({
                'row_no': item['row_no'],
                'order_no': item['order_no'],
                'material_code': code,
                'reused_code': reusable.code,
                'reused_name': reusable.name,
            })
            continue
        missing_name = not item['material_name']
        name_equals_code = bool(item['material_name']) and item['material_name'] == code
        missing_unit = not item['unit']
        incomplete = missing_name or name_equals_code
        issues = []
        if missing_name:
            issues.append('缺少物料名称（若继续将用编码充当名称）')
        elif name_equals_code:
            issues.append('物料名称与编码相同')
        if missing_unit:
            issues.append('缺少单位')
        if not issues:
            issues.append('系统中不存在该物料编码')
        unknown_materials.append({
            'row_no': item['row_no'],
            'order_no': item['order_no'],
            'material_code': code,
            'material_name': item['material_name'],
            'spec': item['spec'],
            'unit': item['unit'],
            'missing_name': missing_name or name_equals_code,
            'missing_unit': missing_unit,
            'incomplete': incomplete,
            'issues': issues,
            'reason': '；'.join(issues),
        })

    return {
        'unknown_materials': unknown_materials,
        'reusable_materials': reusable_materials,
        'unknown_count': len(unknown_materials),
        'incomplete_count': sum(1 for row in unknown_materials if row['incomplete']),
    }


def build_unknown_materials_confirm_response(summary, doc_label, preview_only=False, total_rows=0):
    """构造统一的未知物料编码预览/拦截确认 JSON 响应与 HTTP 状态码。"""
    unknowns = list((summary or {}).get('unknown_materials') or [])
    reusables = list((summary or {}).get('reusable_materials') or [])
    unknown_count = len(unknowns)
    incomplete_count = int((summary or {}).get('incomplete_count') or 0)
    if preview_only:
        if unknown_count:
            msg = (
                f'预检发现 {unknown_count} 行未知物料编码，默认建议先核对并修正编码；'
                f'如确需自动建档，请确认后再提交导入。'
            )
        else:
            msg = f'预检通过，共 {total_rows} 行数据，未发现未知物料编码。'
        return {
            'status': 'success',
            'preview': True,
            'doc_label': doc_label,
            'total_rows': int(total_rows or 0),
            'has_unknown_materials': bool(unknown_count),
            'unknown_count': unknown_count,
            'incomplete_count': incomplete_count,
            'unknown_materials': unknowns,
            'reusable_materials': reusables,
            'msg': msg,
        }, 200

    sample_parts = []
    for row in unknowns[:3]:
        sample_parts.append(f'第{row["row_no"]}行 {row["material_code"]}（{row["reason"]}）')
    suffix = f' 等共 {unknown_count} 行' if unknown_count > 3 else ''
    msg = (
        f'{doc_label}导入已暂停：检测到 {unknown_count} 行系统不存在的物料编码'
        f'（{"；".join(sample_parts)}{suffix}），未自动创建物料且未生成单据。'
        f'请先核对并修正编码（或先到「物料管理」建档）；如确认无误需自动建档，请明确确认后再导入。'
    )
    return {
        'status': 'error',
        'code': 'UNKNOWN_MATERIALS_REQUIRE_CONFIRM',
        'requires_confirm': True,
        'doc_label': doc_label,
        'total_rows': int(total_rows or 0),
        'unknown_count': unknown_count,
        'incomplete_count': incomplete_count,
        'unknown_materials': unknowns,
        'reusable_materials': reusables,
        'msg': msg,
    }, 400
