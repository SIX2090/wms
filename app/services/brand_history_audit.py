# -*- coding: utf-8 -*-
"""全系统历史物料只读分析、多品牌重复档案检测、Excel 报告导出及受控批量补充。"""
from __future__ import annotations

import io
import json
from collections import defaultdict

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from core.audit import log_operation
from db import db
from models import (
    BrandCatalogImportLog, BrandProductCatalog, ManufacturerBarcode, ManufacturerReference,
    Material, MaterialBarcodeBinding, MaterialBrandIdentity,
)
from services.brand_registry import ensure_default_brands, list_brands, resolve_brand
from services.brand_rules import extract_brand_identity, normalize_brand_token
from services.scan_identity import _catalog


def _infer_brand_from_material(material: Material):
    """先按品牌列解析，品牌为空时仅作保守识别提示（不擅自改写原品牌）。"""
    raw_brand = (material.brand or '').strip()
    if raw_brand:
        return resolve_brand(raw_brand)
    cat_name = material.category.name if material.category else ''
    for text in (cat_name, material.name or ''):
        if not text:
            continue
        for brand in list_brands(active_only=False):
            if brand.name in text:
                return brand, 'inferred'
    return None, 'none'


def analyze_all_materials_readonly(brand_filter: str = '') -> dict:
    """只读分析全系统全部物料档案（含启用与停用），返回品牌统计汇总和逐条明细。"""
    ensure_default_brands(commit=False)
    schneider_catalog, schneider_reverse = _catalog()
    schneider_refs = set(schneider_reverse.keys())

    # 预加载已绑定的原厂标识与条码
    legacy_refs = {r.material_id: r.reference for r in ManufacturerReference.query.all()}
    legacy_gtins = {b.gtin for b in ManufacturerBarcode.query.all()}
    bound_barcodes_by_mid: dict[int, set[str]] = defaultdict(set)
    for b in MaterialBarcodeBinding.query.all():
        bound_barcodes_by_mid[b.material_id].add(b.barcode)
    existing_bindings = {b.barcode for b in MaterialBarcodeBinding.query.all()} | legacy_gtins

    identities_by_mid: dict[int, list[MaterialBrandIdentity]] = defaultdict(list)
    for ident in MaterialBrandIdentity.query.all():
        identities_by_mid[ident.material_id].append(ident)

    # 预加载本地多品牌目录索引
    catalog_codes_by_key: dict[tuple[int, str], list[str]] = defaultdict(list)
    for item in BrandProductCatalog.query.filter_by(status='active').all():
        codes = [c for c in (item.barcode, item.outer_barcode) if c]
        if not codes:
            continue
        if item.normalized_order_code:
            catalog_codes_by_key[(item.brand_id, item.normalized_order_code)].extend(codes)
        if item.normalized_model:
            catalog_codes_by_key[(item.brand_id, item.normalized_model)].extend(codes)

    materials = Material.query.order_by(Material.code.asc()).all()
    analyzed = []
    identity_groups: dict[tuple[str, str], list[int]] = defaultdict(list)

    for m in materials:
        brand, match_kind = _infer_brand_from_material(m)
        brand_code = brand.code if brand else 'other'
        brand_name = brand.name if brand else ((m.brand or '').strip() or '未填品牌')
        if brand_filter and brand_code != brand_filter and brand_name != brand_filter:
            continue

        explicit_ident = identities_by_mid.get(m.id, [])
        explicit_oc = legacy_refs.get(m.id, '')
        if explicit_ident:
            first_id = explicit_ident[0]
            order_code = first_id.order_code or (first_id.identity_value if first_id.identity_type == 'order_code' else '')
            norm_key = first_id.normalized_value
            id_type = first_id.identity_type
            complete = True
            missing_params = []
            reason = ''
        elif brand is not None:
            ev = extract_brand_identity(
                brand, order_code=explicit_oc, spec=m.spec or '', name=m.name or '',
                known_schneider_refs=schneider_refs,
            )
            order_code = ev.order_code
            norm_key = ev.normalized_value
            id_type = ev.identity_type
            complete = ev.complete
            missing_params = ev.missing_params
            reason = ev.reason
        else:
            order_code = ''
            norm_key = ''
            id_type = ''
            complete = False
            missing_params = []
            reason = '未归属标准品牌'

        if brand is not None and complete and norm_key:
            identity_groups[(brand.code, norm_key)].append(m.id)

        available_codes = []
        if brand is not None and norm_key:
            if brand.code == 'schneider':
                available_codes.extend(schneider_reverse.get(norm_key, []))
            if getattr(brand, 'id', None):
                available_codes.extend(catalog_codes_by_key.get((brand.id, norm_key), []))
        available_codes = list(dict.fromkeys(available_codes))
        pending_codes = [c for c in available_codes if c not in existing_bindings]

        analyzed.append(dict(
            id=m.id,
            code=m.code,
            name=m.name,
            raw_brand=(m.brand or '').strip(),
            brand_id=getattr(brand, 'id', None),
            brand_code=brand_code,
            brand_name=brand_name,
            brand_match_kind=match_kind,
            spec=m.spec or '',
            status=m.status or 'active',
            identity_type=id_type,
            reference=order_code or norm_key,
            normalized_key=norm_key,
            complete=complete,
            missing_params=missing_params,
            reason=reason,
            catalog_codes=available_codes,
            pending_codes=pending_codes,
            bound_codes=sorted(bound_barcodes_by_mid.get(m.id, set())),
        ))

    # 判定最终分类状态并按品牌统计
    summary_map: dict[str, dict] = {}
    for row in analyzed:
        bname = row['brand_name']
        bcode = row['brand_code']
        key = (bcode, row['normalized_key'])
        dup_ids = identity_groups.get(key, []) if row['normalized_key'] else []

        if len(dup_ids) > 1:
            state = 'duplicate'
            row['duplicate_ids'] = dup_ids
        elif row['brand_match_kind'] in ('ambiguous', 'inferred'):
            state = 'review'
            row['reason'] = row['reason'] or ('品牌简称存在歧义，需人工核对' if row['brand_match_kind'] == 'ambiguous' else '原品牌为空，待人工确认归属')
        elif not row['complete'] or not row['normalized_key']:
            state = 'unknown' if bcode == 'other' or not row['raw_brand'] else 'review'
        elif row['status'] != 'active':
            state = 'review'
            row['reason'] = '物料已停用，仅核对保留'
        else:
            state = 'unique'
        row['state'] = state

        bucket = summary_map.setdefault(bname, dict(
            brand_code=bcode, brand_name=bname, total=0, unique=0,
            duplicate=0, can_bind_barcode=0, review=0, unknown=0,
        ))
        bucket['total'] += 1
        bucket[state] += 1
        if state == 'unique' and row['pending_codes']:
            bucket['can_bind_barcode'] += 1

    summary_rows = sorted(summary_map.values(), key=lambda item: (-item['total'], item['brand_name']))
    totals = dict(
        total=sum(r['total'] for r in summary_rows),
        unique=sum(r['unique'] for r in summary_rows),
        duplicate=sum(r['duplicate'] for r in summary_rows),
        can_bind_barcode=sum(r['can_bind_barcode'] for r in summary_rows),
        review=sum(r['review'] for r in summary_rows),
        unknown=sum(r['unknown'] for r in summary_rows),
    )
    return dict(summary=summary_rows, totals=totals, rows=analyzed)


def build_history_analysis_excel(analysis: dict) -> io.BytesIO:
    """生成可下载的全系统历史物料多品牌查重与条码补充 Excel 报告。"""
    wb = Workbook()
    header_font = Font(bold=True, color='FFFFFF')
    header_fill = PatternFill(start_color='125BC1', end_color='125BC1', fill_type='solid')

    # Sheet 1: 品牌统计总览
    ws1 = wb.active
    ws1.title = '品牌统计汇总'
    headers1 = ['品牌', '物料总数', '唯一匹配', '重复档案', '可补充条码', '待确认', '无法识别']
    ws1.append(headers1)
    for cell in ws1[1]:
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal='center')
    for row in analysis['summary']:
        ws1.append([
            row['brand_name'], row['total'], row['unique'], row['duplicate'],
            row['can_bind_barcode'], row['review'], row['unknown'],
        ])
    t = analysis['totals']
    ws1.append(['合计', t['total'], t['unique'], t['duplicate'], t['can_bind_barcode'], t['review'], t['unknown']])
    for cell in ws1[ws1.max_row]:
        cell.font = Font(bold=True)

    # Sheet 2: 重复档案清单
    ws2 = wb.create_sheet('重复档案清单')
    headers2 = ['品牌', '识别标识', '物料编码', '物料名称', '原始规格型号', '状态', '同组物料ID']
    ws2.append(headers2)
    for cell in ws2[1]:
        cell.font = header_font
        cell.fill = header_fill
    for r in analysis['rows']:
        if r['state'] == 'duplicate':
            ws2.append([
                r['brand_name'], r['reference'], r['code'], r['name'], r['spec'],
                '启用' if r['status'] == 'active' else '停用',
                ','.join(str(x) for x in r.get('duplicate_ids', [])),
            ])

    # Sheet 3: 可补充条码明细
    ws3 = wb.create_sheet('可补充条码')
    headers3 = ['品牌', '物料编码', '物料名称', '原始规格型号', '识别标识', '待补充条码']
    ws3.append(headers3)
    for cell in ws3[1]:
        cell.font = header_font
        cell.fill = header_fill
    for r in analysis['rows']:
        if r['state'] == 'unique' and r['pending_codes']:
            ws3.append([
                r['brand_name'], r['code'], r['name'], r['spec'], r['reference'],
                ', '.join(r['pending_codes']),
            ])

    # Sheet 4: 全部物料核查明细
    ws4 = wb.create_sheet('全部物料明细')
    state_cn = {'unique': '唯一匹配', 'duplicate': '重复档案', 'review': '待确认', 'unknown': '无法识别'}
    headers4 = ['物料编码', '物料名称', '原品牌', '归属标准品牌', '原始规格型号', '识别标识', '核查结论', '待补条码数', '说明']
    ws4.append(headers4)
    for cell in ws4[1]:
        cell.font = header_font
        cell.fill = header_fill
    for r in analysis['rows']:
        ws4.append([
            r['code'], r['name'], r['raw_brand'], r['brand_name'], r['spec'],
            r['reference'], state_cn.get(r['state'], r['state']), len(r['pending_codes']), r['reason'],
        ])

    for ws in (ws1, ws2, ws3, ws4):
        for col in ws.columns:
            max_len = max(len(str(c.value or '')) for c in col[:200])
            ws.column_dimensions[col[0].column_letter].width = min(max(max_len + 4, 12), 48)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return output


def batch_apply_history_confirmations(selections: list[dict], actor_id: int) -> dict:
    """人工确认后批量补充标准品牌身份与原厂商品条码，严禁修改原物料编码/名称/规格/库存。"""
    ensure_default_brands(commit=False)
    if not selections:
        raise ValueError('请先勾选需要确认补充的记录')
    analysis = analyze_all_materials_readonly()
    row_by_id = {r['id']: r for r in analysis['rows']}
    bound_count = 0
    identity_count = 0

    for sel in selections:
        mid = int(sel.get('material_id') or 0)
        row = row_by_id.get(mid)
        if not row or row['status'] != 'active' or row['state'] == 'duplicate':
            raise ValueError(f'物料 #{mid} 状态已变化或存在重复档案，拒绝批量补充')
        brand, kind = resolve_brand(sel.get('brand_code') or row['brand_code'])
        if not brand or not getattr(brand, 'id', None):
            raise ValueError(f'物料 {row["code"]} 未指定有效标准品牌')
        ref = normalize_brand_token(sel.get('reference') or row['reference'], case_sensitive=bool(brand.case_sensitive))
        if not ref:
            raise ValueError(f'物料 {row["code"]} 缺少可确认的订货号或型号')

        id_type = row['identity_type'] or ('order_code' if brand.match_strategy == 'order_code' else 'full_model')
        ident = MaterialBrandIdentity.query.filter_by(
            brand_id=brand.id, identity_type=id_type, normalized_value=ref
        ).first()
        if ident and ident.material_id != mid:
            raise ValueError(f'标识 {brand.name} · {ref} 已被其他物料占用')
        if not ident:
            ident = MaterialBrandIdentity(
                material_id=mid, brand_id=brand.id, identity_type=id_type,
                identity_value=ref, normalized_value=ref,
                order_code=ref if id_type == 'order_code' else '',
                full_model=row['spec'] or ref,
                recognition_source='历史确认', confirm_status='confirmed', created_by=actor_id,
            )
            db.session.add(ident)
            db.session.flush()
            identity_count += 1

        # 施耐德兼容写入旧表
        if brand.code == 'schneider' and id_type == 'order_code':
            legacy_ref = db.session.get(ManufacturerReference, ref)
            if not legacy_ref:
                db.session.add(ManufacturerReference(reference=ref, material_id=mid, source='历史确认', created_by=actor_id))
                db.session.flush()

        for raw_code in sel.get('barcodes') or []:
            code = str(raw_code or '').strip()
            if not code:
                continue
            if MaterialBarcodeBinding.query.filter_by(barcode=code).first():
                continue
            db.session.add(MaterialBarcodeBinding(
                barcode=code, raw_barcode=code, barcode_type='GTIN-14' if code.isdigit() else 'VendorCustom',
                brand_id=brand.id, material_id=mid, identity_id=ident.id,
                order_code=ident.order_code, full_model=ident.full_model,
                package_type='商品码', catalog_source='历史确认', recognition_source='人工',
                confirm_status='confirmed', created_by=actor_id,
            ))
            if brand.code == 'schneider' and code.isdigit() and len(code) == 14 and not db.session.get(ManufacturerBarcode, code):
                db.session.add(ManufacturerBarcode(
                    gtin=code, reference=ref, package='商品码', source='历史确认', created_by=actor_id,
                ))
            bound_count += 1

    db.session.add(BrandCatalogImportLog(
        action='batch_backfill',
        source_name='历史物料批量确认补充',
        total_rows=len(selections),
        inserted_rows=bound_count,
        updated_rows=identity_count,
        report_json=json.dumps({'identities': identity_count, 'barcodes': bound_count}, ensure_ascii=False),
        actor_id=actor_id,
    ))
    log_operation('批量补充品牌条码', f'确认身份 {identity_count} 项，绑定条码 {bound_count} 个', 'material', None, commit=False)
    db.session.commit()
    return dict(message=f'已确认 {identity_count} 项原厂标识并绑定 {bound_count} 个条码',
                identities=identity_count, barcodes=bound_count)
