# -*- coding: utf-8 -*-
"""电脑端「品牌条码管理」模块路由（基础资料下统一入口）。"""
from __future__ import annotations

import json
import math
from datetime import datetime
from typing import Literal

from flask import jsonify, render_template, request, send_file
from flask_login import current_user, login_required
from pydantic import BaseModel, ConfigDict, Field

from core.audit import log_operation
from core.responses import api_json_error
from db import db
from models import (
    BrandBarcodeConflict, BrandCatalogImportLog, BrandMaster, BrandProductCatalog,
    ManufacturerBarcode, ManufacturerReference, Material, MaterialBarcodeBinding,
)
from services.brand_catalog_service import import_brand_catalog_rows, parse_catalog_file
from services.brand_history_audit import (
    analyze_all_materials_readonly, batch_apply_history_confirmations,
    build_history_analysis_excel,
)
from services.brand_registry import (
    ensure_default_brands, list_brands, resolve_brand, serialize_brand,
)
from services.scan_identity import _catalog
from utils import require_role


class BrandSaveInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    id: int | None = Field(None, gt=0)
    code: str = Field(min_length=2, max_length=64, pattern=r'^[a-z0-9_]+$')
    name: str = Field(min_length=1, max_length=80)
    english_name: str = Field('', max_length=120)
    category_group: str = Field('扩展品牌', max_length=40)
    aliases: list[str] = Field(default_factory=list, max_length=60)
    ambiguous_aliases: list[str] = Field(default_factory=list, max_length=20)
    match_strategy: Literal['order_code', 'order_code_or_model', 'model_with_params', 'model'] = 'order_code_or_model'
    case_sensitive: bool = False
    required_params: list[str] = Field(default_factory=list, max_length=20)
    extract_regex: str = Field('', max_length=200)
    priority: int = Field(100, ge=1, le=9999)
    is_active: bool = True
    remark: str = Field('', max_length=300)


class CatalogItemInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    brand_code: str = Field(min_length=1, max_length=80)
    order_code: str = Field('', max_length=100)
    model: str = Field('', max_length=160)
    product_name: str = Field('', max_length=160)
    series: str = Field('', max_length=80)
    barcode: str = Field('', max_length=64)
    outer_barcode: str = Field('', max_length=64)
    package_type: str = Field('单品', max_length=32)
    package_qty: int | None = Field(None, gt=0, le=1000000)
    category_hint: str = Field('', max_length=80)
    unit_hint: str = Field('', max_length=30)
    data_source: str = Field('手工维护', max_length=64)
    source_version: str = Field('', max_length=64)
    remark: str = Field('', max_length=300)


class UnbindBarcodeInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    barcode: str = Field(min_length=4, max_length=128)
    material_id: int | None = Field(None, gt=0)


class BatchBackfillItem(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    material_id: int = Field(gt=0)
    brand_code: str = Field(min_length=1, max_length=64)
    reference: str = Field(min_length=1, max_length=160)
    barcodes: list[str] = Field(default_factory=list, max_length=20)


class BatchBackfillInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    selections: list[BatchBackfillItem] = Field(min_length=1, max_length=300)


class ResolveConflictInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    id: int = Field(gt=0)
    status: Literal['resolved', 'ignored']
    resolution_note: str = Field('', max_length=300)


def _page_args():
    try:
        page = max(1, int(request.args.get('page', 1)))
        page_size = min(200, max(10, int(request.args.get('page_size', 50))))
    except ValueError:
        page, page_size = 1, 50
    return page, page_size


def _register_brand_and_catalog_routes(app):
    @app.route('/brand_barcodes')
    @login_required
    def brand_barcode_page():
        can_manage = current_user.role in ('admin', 'warehouse')
        can_rules = current_user.role == 'admin'
        return render_template('brand_barcodes.html', can_manage=can_manage, can_rules=can_rules)

    @app.route('/api/brand_barcodes/brands', methods=['GET'])
    @login_required
    def brand_barcode_list_brands():
        ensure_default_brands(commit=True)
        brands = list_brands(active_only=False)
        cat_counts = dict(db.session.query(
            BrandProductCatalog.brand_id, db.func.count(BrandProductCatalog.id)
        ).group_by(BrandProductCatalog.brand_id).all())
        bind_counts = dict(db.session.query(
            MaterialBarcodeBinding.brand_id, db.func.count(MaterialBarcodeBinding.id)
        ).group_by(MaterialBarcodeBinding.brand_id).all())
        schneider_entries, _ = _catalog()
        schneider_valid = sum(1 for v in schneider_entries.values() if v)
        legacy_schneider_binds = ManufacturerBarcode.query.count()
        rows = []
        for b in brands:
            item = serialize_brand(b)
            item['catalog_count'] = cat_counts.get(b.id, 0) + (schneider_valid if b.code == 'schneider' else 0)
            item['binding_count'] = bind_counts.get(b.id, 0) + (legacy_schneider_binds if b.code == 'schneider' else 0)
            rows.append(item)
        return jsonify(status='success', success=True, data=dict(
            rows=rows, total=len(rows), schneider_builtin_catalog=schneider_valid,
            can_manage=current_user.role in ('admin', 'warehouse'),
            can_rules=current_user.role == 'admin',
        ))

    @app.route('/api/brand_barcodes/brands', methods=['POST'])
    @login_required
    @require_role('admin', 'warehouse')
    def brand_barcode_save_brand():
        from pydantic import ValidationError
        ensure_default_brands(commit=False)
        try:
            payload = BrandSaveInput.model_validate(request.get_json(silent=True) or {})
        except ValidationError:
            return api_json_error('品牌参数校验失败：请检查编码（小写字母/数字/下划线）及必填项', 400)
        if payload.extract_regex:
            import re
            try:
                re.compile(payload.extract_regex)
            except re.error:
                return api_json_error('订货号提取正则表达式语法无效', 400)
        brand = db.session.get(BrandMaster, payload.id) if payload.id else None
        if payload.id and not brand:
            return api_json_error('品牌记录不存在', 404)
        if not brand:
            if BrandMaster.query.filter(db.or_(BrandMaster.code == payload.code, BrandMaster.name == payload.name)).first():
                return api_json_error('品牌编码或标准名称已存在', 409)
            brand = BrandMaster(code=payload.code, is_builtin=False)
            db.session.add(brand)
        elif BrandMaster.query.filter(BrandMaster.id != brand.id, BrandMaster.name == payload.name).first():
            return api_json_error('标准品牌名称已被其他品牌使用', 409)
        brand.name = payload.name
        brand.english_name = payload.english_name
        brand.category_group = payload.category_group
        brand.aliases_json = json.dumps(list(dict.fromkeys(a for a in payload.aliases if a)), ensure_ascii=False)
        brand.ambiguous_aliases_json = json.dumps(list(dict.fromkeys(a for a in payload.ambiguous_aliases if a)), ensure_ascii=False)
        brand.match_strategy = payload.match_strategy
        brand.case_sensitive = payload.case_sensitive
        brand.required_params_json = json.dumps(payload.required_params, ensure_ascii=False)
        brand.extract_regex = payload.extract_regex
        brand.priority = payload.priority
        brand.is_active = payload.is_active
        brand.remark = payload.remark
        brand.updated_at = datetime.now()
        db.session.flush()
        db.session.add(BrandCatalogImportLog(
            brand_id=brand.id, action='update_rule', source_name=brand.name,
            total_rows=1, updated_rows=1,
            report_json=json.dumps({'strategy': brand.match_strategy, 'aliases': payload.aliases}, ensure_ascii=False),
            actor_id=current_user.id,
        ))
        log_operation('维护品牌与识别规则', f'{brand.name} ({brand.code}) · {brand.match_strategy}', 'brand_master', brand.id, commit=False)
        db.session.commit()
        return jsonify(status='success', success=True, data=serialize_brand(brand))


def _serialize_catalog_row(r: BrandProductCatalog) -> dict:
    try:
        meta = json.loads(r.specs_json or '{}')
    except Exception:
        meta = {}
    return dict(
        id=r.id, brand_id=r.brand_id, brand_code=r.brand.code if r.brand else '',
        brand_name=r.brand.name if r.brand else '', order_code=r.order_code,
        material_number=str(meta.get('material_number') or ''),
        gc_code=str(meta.get('gc_code') or ''),
        model_trust_grade=str(meta.get('model_trust_grade') or ''),
        barcode_trust_grade=str(meta.get('barcode_trust_grade') or ''),
        barcode_verified_status=str(meta.get('barcode_verified_status') or ''),
        model=r.model, product_name=r.product_name, series=r.series,
        barcode=r.barcode, outer_barcode=r.outer_barcode, barcode_type=r.barcode_type,
        package_type=r.package_type, package_qty=r.package_qty,
        category_hint=r.category_hint, unit_hint=r.unit_hint, data_source=r.data_source,
        source_version=r.source_version, status=r.status, updated_at=r.updated_at.strftime('%Y-%m-%d %H:%M'),
    )


def _register_catalog_io_routes(app):
    @app.route('/api/brand_barcodes/catalog', methods=['GET'])
    @login_required
    def brand_barcode_catalog_list():
        ensure_default_brands(commit=False)
        page, page_size = _page_args()
        kw = (request.args.get('kw') or '').strip()
        brand_code = (request.args.get('brand') or '').strip()
        status = (request.args.get('status') or '').strip()
        query = BrandProductCatalog.query
        if brand_code:
            b, _ = resolve_brand(brand_code)
            if b and getattr(b, 'id', None):
                query = query.filter(BrandProductCatalog.brand_id == b.id)
        if status:
            query = query.filter(BrandProductCatalog.status == status)
        if kw:
            like = f'%{kw}%'
            query = query.filter(db.or_(
                BrandProductCatalog.order_code.like(like), BrandProductCatalog.model.like(like),
                BrandProductCatalog.product_name.like(like), BrandProductCatalog.barcode.like(like),
                BrandProductCatalog.outer_barcode.like(like), BrandProductCatalog.series.like(like),
                BrandProductCatalog.specs_json.like(like),
            ))
        total = query.count()
        items = query.order_by(BrandProductCatalog.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
        rows = [_serialize_catalog_row(r) for r in items]
        return jsonify(status='success', success=True, data=dict(
            rows=rows, total=total, page=page, page_size=page_size, total_pages=max(1, math.ceil(total / page_size)),
        ))

    @app.route('/api/brand_barcodes/catalog/item', methods=['POST'])
    @login_required
    @require_role('admin', 'warehouse')
    def brand_barcode_catalog_add_item():
        from pydantic import ValidationError
        try:
            payload = CatalogItemInput.model_validate(request.get_json(silent=True) or {})
        except ValidationError:
            return api_json_error('产品目录条目参数无效', 400)
        row = dict(
            brand=payload.brand_code, order_code=payload.order_code, model=payload.model,
            product_name=payload.product_name, series=payload.series, barcode=payload.barcode,
            outer_barcode=payload.outer_barcode, package_type=payload.package_type,
            package_qty=str(payload.package_qty) if payload.package_qty else '',
            category_hint=payload.category_hint, unit_hint=payload.unit_hint, remark=payload.remark,
        )
        result = import_brand_catalog_rows(
            [row], default_brand_code=payload.brand_code, data_source=payload.data_source,
            source_name='电脑端单条维护', source_version=payload.source_version,
            actor_id=current_user.id, preview_only=False,
        )
        if result['stats']['error'] or result['stats']['conflict']:
            reason = result['anomalies'][0]['reason'] if result['anomalies'] else '目录条目校验未通过'
            return api_json_error(reason, 409)
        return jsonify(status='success', success=True, data=result)

    @app.route('/api/brand_barcodes/catalog/import', methods=['POST'])
    @login_required
    @require_role('admin', 'warehouse')
    def brand_barcode_catalog_import():
        from pydantic import ValidationError

        class CatalogImportForm(BaseModel):
            model_config = ConfigDict(extra='ignore')
            brand_code: str = Field(default='', max_length=64)
            data_source: str = Field(default='官方目录导入', max_length=64)
            source_version: str = Field(default='', max_length=64)
            preview: str = Field(default='0', max_length=16)

        upload = request.files.get('file')
        if not upload or not upload.filename:
            return api_json_error('请选择要导入的产品目录文件', 400)
        limit = 20 * 1024 * 1024
        raw = upload.read(limit + 1)
        if not raw or len(raw) > limit:
            return api_json_error('目录文件大小需在 20 MB 以内', 400)
        try:
            form_req = CatalogImportForm.model_validate(dict(request.form))
        except ValidationError:
            return api_json_error('导入参数格式不正确', 400)
        default_brand = (form_req.brand_code or '').strip()
        data_source = (form_req.data_source or '官方目录导入').strip()[:64]
        source_version = (form_req.source_version or '').strip()[:64]
        preview_only = (form_req.preview or '0').strip().lower() in ('1', 'true', 'yes')
        try:
            rows = parse_catalog_file(upload.filename, raw)
            if not rows:
                return api_json_error('文件中未解析到有效产品行，请检查表头字段', 400)
            result = import_brand_catalog_rows(
                rows, default_brand_code=default_brand, data_source=data_source,
                source_name=upload.filename, source_version=source_version,
                actor_id=current_user.id, preview_only=preview_only,
            )
        except ValueError as exc:
            db.session.rollback()
            return api_json_error(str(exc), 400)
        return jsonify(status='success', success=True, data=result)


def _register_binding_and_history_routes(app):
    @app.route('/api/brand_barcodes/bindings', methods=['GET'])
    @login_required
    def brand_barcode_bindings_list():
        page, page_size = _page_args()
        kw = (request.args.get('kw') or '').strip()
        brand_code = (request.args.get('brand') or '').strip()
        rows_all, seen_barcodes = [], set()
        for b in MaterialBarcodeBinding.query.order_by(MaterialBarcodeBinding.id.desc()).all():
            m = b.material
            rows_all.append(dict(
                id=b.id, barcode=b.barcode, barcode_type=b.barcode_type,
                brand_code=b.brand.code if b.brand else '',
                brand_name=b.brand.name if b.brand else (m.brand if m else ''),
                material_id=b.material_id, material_code=m.code if m else '',
                material_name=m.name if m else '', order_code=b.order_code, full_model=b.full_model,
                package_type=b.package_type, package_qty=b.package_qty, catalog_source=b.catalog_source,
                recognition_source=b.recognition_source, confirm_status=b.confirm_status,
                created_at=b.created_at.strftime('%Y-%m-%d %H:%M'), legacy=False,
            ))
            seen_barcodes.add(b.barcode)
        ref_map = {r.reference: r.material_id for r in ManufacturerReference.query.all()}
        for lb in ManufacturerBarcode.query.order_by(ManufacturerBarcode.created_at.desc()).all():
            if lb.gtin in seen_barcodes:
                continue
            mid = ref_map.get(lb.reference)
            m = db.session.get(Material, mid) if mid else None
            rows_all.append(dict(
                id=0, barcode=lb.gtin, barcode_type='GTIN-14', brand_code='schneider',
                brand_name='施耐德', material_id=mid, material_code=m.code if m else '',
                material_name=m.name if m else '', order_code=lb.reference, full_model=m.spec if m else '',
                package_type=lb.package, package_qty=lb.quantity, catalog_source='已有施耐德绑定',
                recognition_source=lb.source, confirm_status='confirmed',
                created_at=lb.created_at.strftime('%Y-%m-%d %H:%M'), legacy=True,
            ))
        if brand_code:
            bobj, _ = resolve_brand(brand_code)
            target_code = bobj.code if bobj else brand_code
            rows_all = [r for r in rows_all if r['brand_code'] == target_code or r['brand_name'] == brand_code]
        if kw:
            low = kw.lower()
            rows_all = [r for r in rows_all if any(low in str(r.get(k) or '').lower() for k in (
                'barcode', 'material_code', 'material_name', 'order_code', 'full_model', 'brand_name',
            ))]
        total = len(rows_all)
        return jsonify(status='success', success=True, data=dict(
            rows=rows_all[(page - 1) * page_size: page * page_size],
            total=total, page=page, page_size=page_size, total_pages=max(1, math.ceil(total / page_size)),
        ))

    @app.route('/api/brand_barcodes/bindings/unbind', methods=['POST'])
    @login_required
    @require_role('admin', 'warehouse')
    def brand_barcode_unbind():
        from pydantic import ValidationError
        try:
            payload = UnbindBarcodeInput.model_validate(request.get_json(silent=True) or {})
        except ValidationError:
            return api_json_error('条码参数无效', 400)
        removed = False
        mb = MaterialBarcodeBinding.query.filter_by(barcode=payload.barcode).first()
        if mb:
            db.session.add(BrandCatalogImportLog(
                brand_id=mb.brand_id, action='unbind_barcode', source_name=mb.barcode,
                total_rows=1, updated_rows=1,
                report_json=json.dumps({'material_id': mb.material_id, 'barcode': mb.barcode}, ensure_ascii=False),
                actor_id=current_user.id,
            ))
            db.session.delete(mb)
            removed = True
        lb = db.session.get(ManufacturerBarcode, payload.barcode)
        if lb:
            db.session.delete(lb)
            removed = True
        if not removed:
            return api_json_error('未找到对应原厂条码绑定记录', 404)
        log_operation('解绑原厂条码', payload.barcode, 'material', payload.material_id, commit=False)
        db.session.commit()
        return jsonify(status='success', success=True, data=dict(message='已解除条码绑定'))

    @app.route('/api/brand_barcodes/history_analysis', methods=['GET'])
    @login_required
    def brand_barcode_history_analysis():
        brand_filter = (request.args.get('brand') or '').strip()
        state_filter = (request.args.get('state') or '').strip()
        page, page_size = _page_args()
        analysis = analyze_all_materials_readonly(brand_filter=brand_filter)
        filtered = analysis['rows']
        if state_filter == 'can_bind':
            filtered = [r for r in filtered if r['state'] == 'unique' and r['pending_codes']]
        elif state_filter:
            filtered = [r for r in filtered if r['state'] == state_filter]
        total = len(filtered)
        return jsonify(status='success', success=True, data=dict(
            summary=analysis['summary'], totals=analysis['totals'],
            rows=filtered[(page - 1) * page_size: page * page_size],
            total=total, page=page, page_size=page_size, total_pages=max(1, math.ceil(total / page_size)),
        ))

    @app.route('/api/brand_barcodes/history_analysis/export', methods=['GET'])
    @login_required
    def brand_barcode_history_export():
        brand_filter = (request.args.get('brand') or '').strip()
        stream = build_history_analysis_excel(analyze_all_materials_readonly(brand_filter=brand_filter))
        filename = f'WMS历史物料全品牌查重分析_{datetime.now().strftime("%Y%m%d_%H%M")}.xlsx'
        return send_file(stream, as_attachment=True, download_name=filename,
                         mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

    @app.route('/api/brand_barcodes/history_analysis/apply', methods=['POST'])
    @login_required
    @require_role('admin', 'warehouse')
    def brand_barcode_history_apply():
        from pydantic import ValidationError
        try:
            payload = BatchBackfillInput.model_validate(request.get_json(silent=True) or {})
            result = batch_apply_history_confirmations(
                [item.model_dump() for item in payload.selections], actor_id=current_user.id,
            )
        except ValidationError:
            return api_json_error('批量补充参数无效', 400)
        except ValueError as exc:
            db.session.rollback()
            return api_json_error(str(exc), 409)
        return jsonify(status='success', success=True, data=result)


def _register_conflict_and_log_routes(app):
    @app.route('/api/brand_barcodes/conflicts', methods=['GET'])
    @login_required
    def brand_barcode_conflicts_list():
        page, page_size = _page_args()
        status = (request.args.get('status') or 'open').strip()
        ctype = (request.args.get('type') or '').strip()
        query = BrandBarcodeConflict.query
        if status and status != 'all':
            query = query.filter(BrandBarcodeConflict.status == status)
        if ctype:
            query = query.filter(BrandBarcodeConflict.conflict_type == ctype)
        total = query.count()
        items = query.order_by(BrandBarcodeConflict.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
        rows = [dict(
            id=r.id, conflict_type=r.conflict_type, brand_name=r.brand.name if r.brand else '',
            barcode=r.barcode, order_code=r.order_code, full_model=r.full_model,
            payload=json.loads(r.payload_json or '{}'), status=r.status,
            resolution_note=r.resolution_note, created_at=r.created_at.strftime('%Y-%m-%d %H:%M'),
        ) for r in items]
        return jsonify(status='success', success=True, data=dict(
            rows=rows, total=total, page=page, page_size=page_size, total_pages=max(1, math.ceil(total / page_size)),
        ))

    @app.route('/api/brand_barcodes/conflicts/resolve', methods=['POST'])
    @login_required
    @require_role('admin', 'warehouse')
    def brand_barcode_conflicts_resolve():
        from pydantic import ValidationError
        try:
            payload = ResolveConflictInput.model_validate(request.get_json(silent=True) or {})
        except ValidationError:
            return api_json_error('冲突处理参数无效', 400)
        row = db.session.get(BrandBarcodeConflict, payload.id)
        if not row:
            return api_json_error('冲突记录不存在', 404)
        row.status = payload.status
        row.resolution_note = payload.resolution_note
        row.resolved_by = current_user.id
        row.resolved_at = datetime.now()
        db.session.add(BrandCatalogImportLog(
            brand_id=row.brand_id, action='resolve_conflict', source_name=row.barcode or row.order_code or row.full_model,
            total_rows=1, updated_rows=1,
            report_json=json.dumps({'conflict_id': row.id, 'status': row.status, 'note': row.resolution_note}, ensure_ascii=False),
            actor_id=current_user.id,
        ))
        log_operation('处理条码冲突', f'#{row.id} -> {row.status}', 'brand_barcode_conflict', row.id, commit=False)
        db.session.commit()
        return jsonify(status='success', success=True, data=dict(message='已更新冲突处理状态'))

    @app.route('/api/brand_barcodes/logs', methods=['GET'])
    @login_required
    def brand_barcode_logs_list():
        page, page_size = _page_args()
        action = (request.args.get('action') or '').strip()
        query = BrandCatalogImportLog.query
        if action:
            query = query.filter(BrandCatalogImportLog.action == action)
        total = query.count()
        items = query.order_by(BrandCatalogImportLog.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
        rows = [dict(
            id=r.id, action=r.action, brand_name=r.brand.name if r.brand else '',
            source_name=r.source_name, source_version=r.source_version,
            total_rows=r.total_rows, inserted_rows=r.inserted_rows, updated_rows=r.updated_rows,
            duplicate_rows=r.duplicate_rows, conflict_rows=r.conflict_rows, error_rows=r.error_rows,
            created_at=r.created_at.strftime('%Y-%m-%d %H:%M'),
        ) for r in items]
        return jsonify(status='success', success=True, data=dict(
            rows=rows, total=total, page=page, page_size=page_size, total_pages=max(1, math.ceil(total / page_size)),
        ))


# no-test:reason=路由注册装配入口，全部端点已由 test_multibrand_barcode_enrollment.py 覆盖
def register_brand_barcodes(app):
    """注册电脑端品牌条码管理页面与 API。"""
    _register_brand_and_catalog_routes(app)
    _register_catalog_io_routes(app)
    _register_binding_and_history_routes(app)
    _register_conflict_and_log_routes(app)


register_brand_barcode_routes = register_brand_barcodes
