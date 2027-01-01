# -*- coding: utf-8 -*-
"""多品牌产品目录管理、多格式批量导入与分级目录查询服务。

产品目录严格独立于正式物料档案（Material）：导入十万条厂家目录绝不自动新增物料。
"""
from __future__ import annotations

import csv
import io
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime

import requests
from openpyxl import load_workbook
from pypdf import PdfReader

from core.audit import log_operation
from core.settings import get_system_setting
from db import db
from models import (
    BrandBarcodeConflict, BrandCatalogImportLog, BrandMaster, BrandProductCatalog,
)
from services.barcode_parser import parse_barcode_payload, validate_gtin_any
from services.brand_registry import ensure_default_brands, resolve_brand
from services.brand_rules import extract_brand_identity, normalize_brand_token, normalize_text_nfkc

_COLUMN_ALIASES = {
    'brand': ('brand', '品牌', '品牌名称', '标准品牌', 'manufacturer', 'supplier_name', 'mfr'),
    'order_code': ('order_code', 'reference', 'ref', 'mlfb', 'mpn', 'material', 'article_no', 'supplier_aid', '原厂订货号', '订货号', '订货代码', '厂家编码'),
    'model': ('model', 'spec', 'type', 'product_model', '型号', '规格型号', '产品型号', '完整型号'),
    'product_name': ('product_name', 'name', 'description', 'description_short', '品名', '产品名称', '物料名称', '名称'),
    'series': ('series', '系列', '产品系列'),
    'barcode': ('barcode', 'gtin', 'ean', 'ean13', 'upc', 'ean/upc', '商品条码', '原厂条码', '单品条码', '条码'),
    'outer_barcode': ('outer_barcode', 'box_barcode', 'gtin14', 'itf14', '外箱条码', '整箱条码', '箱码'),
    'package_type': ('package_type', 'package', '包装类型', '包装级别'),
    'package_qty': ('package_qty', 'quantity', 'qty', '包装数量', '装箱数'),
    'category_hint': ('category_hint', 'category', '物料分类', '分类', '产品类别'),
    'unit_hint': ('unit_hint', 'unit', '计量单位', '单位'),
    'remark': ('remark', '备注', '说明'),
}


def _canonical_header(raw_header: str) -> str:
    key = normalize_text_nfkc(raw_header).lower().replace(' ', '_')
    for field_name, aliases in _COLUMN_ALIASES.items():
        if key in aliases or normalize_text_nfkc(raw_header).lower() in aliases:
            return field_name
    return ''


def _map_row_dict(raw_dict: dict) -> dict:
    mapped = {}
    for k, v in (raw_dict or {}).items():
        field_name = _canonical_header(str(k or ''))
        if field_name and v is not None and str(v).strip() != '':
            mapped[field_name] = str(v).strip()
    return mapped


def _parse_excel_rows(raw_bytes: bytes) -> list[dict]:
    book = load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True, keep_links=False, keep_vba=False)
    try:
        sheet = book.active
        iterator = sheet.iter_rows(values_only=True)
        header_row = next(iterator, None)
        if not header_row:
            return []
        headers = [_canonical_header(str(cell or '')) for cell in header_row]
        rows = []
        for values in iterator:
            item = {}
            for idx, field_name in enumerate(headers):
                if field_name and idx < len(values) and values[idx] is not None:
                    val = str(values[idx]).strip()
                    if val != '':
                        item[field_name] = val
            if item:
                rows.append(item)
        return rows
    finally:
        book.close()


def _parse_csv_rows(raw_bytes: bytes) -> list[dict]:
    text = raw_bytes.decode('utf-8-sig', errors='replace')
    reader = csv.DictReader(io.StringIO(text))
    return [mapped for row in reader if (mapped := _map_row_dict(row))]


def _parse_json_rows(raw_bytes: bytes) -> list[dict]:
    payload = json.loads(raw_bytes.decode('utf-8-sig'))
    if isinstance(payload, dict):
        payload = payload.get('items') or payload.get('rows') or payload.get('products') or []
    if not isinstance(payload, list):
        raise ValueError('JSON 目录格式无效，需要对象数组或包含 items/rows/products 的对象')
    return [mapped for row in payload if isinstance(row, dict) and (mapped := _map_row_dict(row))]


def _parse_xml_rows(raw_bytes: bytes) -> list[dict]:
    """支持通用产品 XML 与标准 BMEcat 2005 XML（ARTICLE / PRODUCT 节点）。"""
    root = ET.fromstring(raw_bytes)
    strip_ns = lambda tag: tag.split('}')[-1].upper()
    rows = []
    for elem in root.iter():
        tag = strip_ns(elem.tag)
        if tag not in ('ARTICLE', 'PRODUCT', 'ITEM', 'ROW'):
            continue
        item = {}
        for child in elem.iter():
            ctag = strip_ns(child.tag)
            text = (child.text or '').strip()
            if not text:
                continue
            if ctag in ('SUPPLIER_AID', 'SUPPLIER_PID', 'ORDER_CODE', 'REFERENCE', 'MLFB'):
                item.setdefault('order_code', text)
            elif ctag in ('MANUFACTURER_NAME', 'BRAND'):
                item.setdefault('brand', text)
            elif ctag in ('MANUFACTURER_TYPE_DESCR', 'MODEL', 'SPEC'):
                item.setdefault('model', text)
            elif ctag in ('DESCRIPTION_SHORT', 'PRODUCT_NAME', 'NAME'):
                item.setdefault('product_name', text)
            elif ctag in ('EAN', 'GTIN', 'INTERNATIONAL_PID', 'BARCODE'):
                item.setdefault('barcode', text)
            elif ctag in ('OUTER_BARCODE', 'GTIN14'):
                item.setdefault('outer_barcode', text)
            elif ctag in ('ORDER_UNIT', 'UNIT'):
                item.setdefault('unit_hint', text)
            elif ctag in ('CONTENT_UNIT_PER_ORDER_UNIT', 'PACKAGE_QTY', 'QUANTITY'):
                item.setdefault('package_qty', text)
        if item.get('order_code') or item.get('model') or item.get('barcode'):
            rows.append(item)
    return rows


def _parse_pdf_rows(raw_bytes: bytes) -> list[dict]:
    """从官方 PDF 产品目录提取结构化表格行（基于 pypdf 文本行拆分）。"""
    reader = PdfReader(io.BytesIO(raw_bytes))
    rows = []
    for page in reader.pages[:200]:
        text = page.extract_text() or ''
        for line in text.splitlines():
            clean = normalize_text_nfkc(line)
            if not clean:
                continue
            # 匹配常见「订货号 / 型号 / EAN条码 / 名称」制表符或多空格列
            parts = [p.strip() for p in re.split(r'\t|\s{2,}|\|', clean) if p.strip()]
            gtin_hits = [p for p in parts if validate_gtin_any(p)[0]]
            if len(parts) >= 2 and gtin_hits:
                barcode = gtin_hits[0]
                others = [p for p in parts if p != barcode]
                rows.append(dict(
                    order_code=others[0] if others else '',
                    model=others[1] if len(others) >= 2 else '',
                    product_name=others[2] if len(others) >= 3 else '',
                    barcode=barcode,
                ))
    return rows


def parse_catalog_file(filename: str, raw_bytes: bytes) -> list[dict]:
    """按文件扩展名解析多格式厂家产品目录（Excel/CSV/JSON/XML/PDF）。"""
    lower = (filename or '').lower()
    if lower.endswith(('.xlsx', '.xlsm')):
        return _parse_excel_rows(raw_bytes)
    if lower.endswith('.csv'):
        return _parse_csv_rows(raw_bytes)
    if lower.endswith('.json'):
        return _parse_json_rows(raw_bytes)
    if lower.endswith('.xml'):
        return _parse_xml_rows(raw_bytes)
    if lower.endswith('.pdf'):
        return _parse_pdf_rows(raw_bytes)
    raise ValueError('仅支持 Excel(.xlsx)、CSV(.csv)、JSON(.json)、XML/BMEcat(.xml)、PDF(.pdf) 目录文件')


def _normalize_catalog_barcode(raw_value: str) -> tuple[str, str, str]:
    if not raw_value:
        return '', '', ''
    parsed = parse_barcode_payload(raw_value)
    if parsed.gtin14:
        return parsed.gtin14, parsed.barcode_type, ''
    if parsed.usable_for_enrollment and parsed.barcode_key:
        return parsed.barcode_key, parsed.barcode_type, ''
    return '', '', parsed.message or '条码格式或校验位无效'


def import_brand_catalog_rows(
    rows: list[dict], *, default_brand_code: str = '', data_source: str = '人工导入',
    source_name: str = '', source_version: str = '', actor_id: int | None = None,
    preview_only: bool = False,
) -> dict:
    """校验、预览或增量导入多品牌产品目录（严禁创建任何 Material 正式物料）。"""
    ensure_default_brands(commit=False)
    stats = dict(total=len(rows), inserted=0, updated=0, duplicate=0, conflict=0, error=0)
    anomalies: list[dict] = []
    preview_rows: list[dict] = []
    seen_barcodes: dict[str, tuple[int, str, str]] = {}

    for idx, raw in enumerate(rows, start=1):
        brand_input = raw.get('brand') or default_brand_code
        brand, match_kind = resolve_brand(brand_input)
        if not brand or not getattr(brand, 'id', None):
            stats['error'] += 1
            anomalies.append(dict(row=idx, type='error', reason=f'未识别标准品牌：{brand_input or "空"}'))
            continue

        oc_raw = raw.get('order_code', '')
        model_raw = raw.get('model', '')
        name_raw = normalize_text_nfkc(raw.get('product_name', ''))[:160]
        series_raw = normalize_text_nfkc(raw.get('series', ''))[:80]
        ev = extract_brand_identity(brand, order_code=oc_raw, spec=model_raw, name=name_raw)
        norm_oc = normalize_brand_token(oc_raw, case_sensitive=bool(brand.case_sensitive))[:100]
        norm_model = normalize_brand_token(model_raw, case_sensitive=bool(brand.case_sensitive))[:160]

        bc, btype, bc_err = _normalize_catalog_barcode(raw.get('barcode', ''))
        outer_bc, _, outer_err = _normalize_catalog_barcode(raw.get('outer_barcode', ''))
        if raw.get('barcode') and bc_err:
            stats['error'] += 1
            anomalies.append(dict(row=idx, type='error', reason=f'商品条码无效({raw.get("barcode")})：{bc_err}'))
            continue
        if raw.get('outer_barcode') and outer_err:
            stats['error'] += 1
            anomalies.append(dict(row=idx, type='error', reason=f'外箱条码无效({raw.get("outer_barcode")})：{outer_err}'))
            continue
        if not (norm_oc or norm_model or bc or outer_bc):
            stats['error'] += 1
            anomalies.append(dict(row=idx, type='error', reason='订货号、型号与条码不能同时为空'))
            continue

        qty_val = None
        if raw.get('package_qty'):
            try:
                qty_val = int(float(raw['package_qty']))
                if qty_val <= 0:
                    qty_val = None
            except ValueError:
                qty_val = None

        identity_sig = (brand.id, norm_oc, norm_model)
        # 批内同码冲突检测
        conflict_hit = False
        for code_val in (c for c in (bc, outer_bc) if c):
            prev = seen_barcodes.get(code_val)
            if prev and prev != identity_sig:
                conflict_hit = True
                stats['conflict'] += 1
                anomalies.append(dict(row=idx, type='conflict', barcode=code_val, reason='同批次条码对应不同产品'))
                if not preview_only:
                    db.session.add(BrandBarcodeConflict(
                        conflict_type='same_barcode_diff_product', brand_id=brand.id, barcode=code_val,
                        order_code=norm_oc, full_model=norm_model,
                        payload_json=json.dumps({'row': idx, 'source': source_name, 'raw': raw}, ensure_ascii=False),
                        created_by=actor_id,
                    ))
                break
            seen_barcodes[code_val] = identity_sig
        if conflict_hit:
            continue

        # 库内同码冲突检测
        existing = None
        if bc:
            hit = BrandProductCatalog.query.filter(
                db.or_(BrandProductCatalog.barcode == bc, BrandProductCatalog.outer_barcode == bc)
            ).first()
            if hit:
                if hit.brand_id != brand.id or (norm_oc and hit.normalized_order_code and hit.normalized_order_code != norm_oc):
                    stats['conflict'] += 1
                    anomalies.append(dict(row=idx, type='conflict', barcode=bc,
                                          reason=f'条码 {bc} 与已有目录条目 #{hit.id} 冲突'))
                    if not preview_only:
                        hit.status = 'conflict'
                        db.session.add(BrandBarcodeConflict(
                            conflict_type='same_barcode_diff_product', brand_id=brand.id, barcode=bc,
                            order_code=norm_oc, full_model=norm_model,
                            payload_json=json.dumps({'existing_id': hit.id, 'existing_order_code': hit.order_code,
                                                     'incoming_order_code': norm_oc, 'incoming_model': norm_model}, ensure_ascii=False),
                            created_by=actor_id,
                        ))
                    continue
                existing = hit

        if existing is None and norm_oc:
            existing = BrandProductCatalog.query.filter_by(
                brand_id=brand.id, normalized_order_code=norm_oc
            ).first()
        if existing is None and norm_model:
            existing = BrandProductCatalog.query.filter_by(
                brand_id=brand.id, normalized_model=norm_model
            ).first()

        action_label = 'insert'
        if existing:
            changed = (
                (bc and existing.barcode != bc) or (outer_bc and existing.outer_barcode != outer_bc)
                or (name_raw and existing.product_name != name_raw)
                or (norm_model and existing.normalized_model != norm_model)
                or (norm_oc and existing.normalized_order_code != norm_oc)
            )
            if not changed:
                stats['duplicate'] += 1
                action_label = 'duplicate'
            else:
                stats['updated'] += 1
                action_label = 'update'
                if not preview_only:
                    if oc_raw:
                        existing.order_code = oc_raw[:100]
                        existing.normalized_order_code = norm_oc
                    if model_raw:
                        existing.model = model_raw[:160]
                        existing.normalized_model = norm_model
                    if name_raw:
                        existing.product_name = name_raw
                    if series_raw or ev.series:
                        existing.series = (series_raw or ev.series)[:80]
                    if bc:
                        existing.barcode = bc
                        existing.barcode_type = btype or existing.barcode_type
                    if outer_bc:
                        existing.outer_barcode = outer_bc
                    if raw.get('package_type'):
                        existing.package_type = raw['package_type'][:32]
                    if qty_val:
                        existing.package_qty = qty_val
                    if raw.get('category_hint'):
                        existing.category_hint = raw['category_hint'][:80]
                    if raw.get('unit_hint'):
                        existing.unit_hint = raw['unit_hint'][:30]
                    existing.data_source = data_source[:64]
                    existing.source_version = source_version[:64]
                    existing.updated_at = datetime.now()
        else:
            stats['inserted'] += 1
            if not preview_only:
                db.session.add(BrandProductCatalog(
                    brand_id=brand.id,
                    order_code=oc_raw[:100],
                    normalized_order_code=norm_oc,
                    model=model_raw[:160],
                    normalized_model=norm_model,
                    product_name=name_raw,
                    series=(series_raw or ev.series)[:80],
                    specs_json=json.dumps(ev.extracted_params, ensure_ascii=False),
                    category_hint=(raw.get('category_hint') or '')[:80],
                    unit_hint=(raw.get('unit_hint') or '')[:30],
                    barcode=bc,
                    outer_barcode=outer_bc,
                    barcode_type=btype or 'GTIN-14',
                    package_type=(raw.get('package_type') or ('整箱' if outer_bc and not bc else '单品'))[:32],
                    package_qty=qty_val,
                    data_source=data_source[:64],
                    source_version=source_version[:64],
                    status='pending' if not ev.complete and brand.match_strategy == 'model_with_params' else 'active',
                    remark=(raw.get('remark') or '')[:300],
                ))

        if len(preview_rows) < 50:
            preview_rows.append(dict(
                row=idx, brand=brand.name, order_code=norm_oc, model=norm_model,
                product_name=name_raw, barcode=bc, outer_barcode=outer_bc,
                action=action_label, ambiguous_brand=(match_kind == 'ambiguous'),
            ))

    if not preview_only:
        log = BrandCatalogImportLog(
            brand_id=resolve_brand(default_brand_code)[0].id if default_brand_code and resolve_brand(default_brand_code)[0] else None,
            action='import_catalog',
            source_name=(source_name or data_source)[:200],
            source_version=source_version[:64],
            total_rows=stats['total'],
            inserted_rows=stats['inserted'],
            updated_rows=stats['updated'],
            duplicate_rows=stats['duplicate'],
            conflict_rows=stats['conflict'],
            error_rows=stats['error'],
            report_json=json.dumps(anomalies[:200], ensure_ascii=False),
            actor_id=actor_id,
        )
        db.session.add(log)
        log_operation(
            '导入品牌产品目录',
            f'{source_name or data_source} 共{stats["total"]}行，新增{stats["inserted"]}，更新{stats["updated"]}，冲突{stats["conflict"]}',
            'brand_catalog', None, commit=False,
        )
        db.session.commit()

    return dict(stats=stats, preview=preview_rows, anomalies=anomalies[:100], preview_only=preview_only)


def lookup_local_catalog(barcode_key: str = '', brand=None, order_code: str = '', model: str = '') -> dict | None:
    """在本地多品牌产品目录（brand_product_catalog）中只读检索，严格精确匹配，不猜测。"""
    if barcode_key:
        hits = BrandProductCatalog.query.filter(
            db.or_(BrandProductCatalog.barcode == barcode_key, BrandProductCatalog.outer_barcode == barcode_key)
        ).all()
        if len(hits) > 1 or any(h.status == 'conflict' for h in hits):
            return dict(conflict=True, message='本地产品目录中该条码存在冲突，请先在数据冲突管理中核对')
        if len(hits) == 1:
            row = hits[0]
            pkg = '整箱' if (row.outer_barcode == barcode_key and row.barcode != barcode_key) else (row.package_type or '单品')
            return _catalog_row_payload(row, pkg, barcode_key)

    if brand is not None and getattr(brand, 'id', None):
        if order_code:
            norm_oc = normalize_brand_token(order_code, case_sensitive=bool(brand.case_sensitive))
            row = BrandProductCatalog.query.filter_by(
                brand_id=brand.id, normalized_order_code=norm_oc, status='active'
            ).first()
            if row:
                return _catalog_row_payload(row, row.package_type or '单品', row.barcode or '')
        if model:
            norm_m = normalize_brand_token(model, case_sensitive=bool(brand.case_sensitive))
            row = BrandProductCatalog.query.filter_by(
                brand_id=brand.id, normalized_model=norm_m, status='active'
            ).first()
            if row:
                return _catalog_row_payload(row, row.package_type or '单品', row.barcode or '')
    return None


def _catalog_row_payload(row: BrandProductCatalog, package_type: str, matched_code: str) -> dict:
    brand = row.brand
    ident_type = 'order_code' if row.normalized_order_code else 'full_model'
    return dict(
        catalog_id=row.id,
        brand_id=brand.id if brand else row.brand_id,
        brand_code=brand.code if brand else '',
        brand_name=brand.name if brand else '',
        identity_type=ident_type,
        reference=row.normalized_order_code or row.normalized_model or '',
        order_code=row.order_code or row.normalized_order_code or '',
        model=row.model or row.normalized_model or '',
        product_name=row.product_name or '',
        series=row.series or '',
        category_hint=row.category_hint or '',
        unit_hint=row.unit_hint or '',
        package=package_type,
        quantity=row.package_qty,
        code=matched_code,
        barcode_type=row.barcode_type or 'GTIN-14',
        catalog_source=row.data_source or '本地目录',
        source='本地目录',
    )


def lookup_cloud_barcode_api(gtin14: str) -> dict | None:
    """第四优先级：查询经管理员配置且授权的云端商品条码接口。仅发送条码，绝不上传任何内部经营数据。"""
    if not gtin14:
        return None
    endpoint = (get_system_setting('barcode_cloud_api_url', '') or '').strip()
    if not endpoint or not endpoint.startswith('https://'):
        return None
    api_key = (get_system_setting('barcode_cloud_api_key', '') or '').strip()
    headers = {'Accept': 'application/json'}
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'
    try:
        resp = requests.get(endpoint, params={'gtin': gtin14}, headers=headers, timeout=4, allow_redirects=False)
        if resp.status_code != 200:
            return None
        data = resp.json() if resp.content else {}
        if not isinstance(data, dict):
            return None
        payload = data.get('data') if isinstance(data.get('data'), dict) else data
        brand_raw = str(payload.get('brand') or '').strip()
        order_code = str(payload.get('order_code') or payload.get('mpn') or payload.get('reference') or '').strip()
        model = str(payload.get('model') or payload.get('spec') or '').strip()
        name = str(payload.get('name') or payload.get('product_name') or '').strip()
        if not (brand_raw and (order_code or model)):
            return None
        brand, kind = resolve_brand(brand_raw)
        if not brand or kind == 'none':
            return None
        return dict(
            brand_id=brand.id, brand_code=brand.code, brand_name=brand.name,
            reference=normalize_brand_token(order_code), order_code=order_code,
            model=model, product_name=name[:100],
            package=str(payload.get('package') or '单品')[:24],
            quantity=payload.get('quantity') if isinstance(payload.get('quantity'), int) else None,
            code=gtin14, catalog_source='云端条码接口', source='云端接口',
            ambiguous_brand=(kind == 'ambiguous'),
        )
    except (requests.RequestException, ValueError):
        return None
