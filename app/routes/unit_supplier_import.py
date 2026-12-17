#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 单位/供应商的模板下载、导出、导入（unit_supplier_import）域路由。
#
# 批量拆分模式：为避免 endpoint 前缀化导致大量 url_for 引用改动，
# 采用「register_unit_supplier_import_routes(app)」直接在 app 上注册路由，
# endpoint 名保持不变，与 app.py 内原有 url_for 引用完全兼容。
#
# - 模型和公共规则直接从所属模块导入，避免依赖主应用的初始化顺序。
# - 日志统一使用 current_app.logger 替代 app.logger。
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明，会触发 lint 脚本
# strip_py_comments 把多行字符串折叠成一行、导致行号偏移、豁免注释检测失效。
from __future__ import annotations

import io

from master_import import MasterImportError, master_import_rows

from flask import flash, jsonify, redirect, request, send_file, url_for
from flask_login import login_required

from core.responses import api_error
from db import db
from models import Supplier, Unit
from services.master_filters import (
    _apply_master_advanced_filters, _apply_master_order, _apply_simple_search,
    _get_master_list_filters,
)
from utils import require_role, validate_excel_extension, validate_excel_size


# no-test:reason=路由注册辅助函数，能力由 unit_supplier_import_* 各路由测试覆盖
def register_unit_supplier_import_routes(app):
    @app.route('/unit/download_template')
    @login_required
    def download_unit_template():
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.title = '计量单位导入模板'
        ws.append(['单位编号', '单位名称'])
        ws.append(['U-001', '个'])
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        return send_file(output, download_name='unit_template.xlsx', as_attachment=True)

    @app.route('/unit/export')
    @login_required
    def export_unit():
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.title = '计量单位数据'
        ws.append(['单位编号', '单位名称'])
        search, status_filter, sort_by, sort_order = _get_master_list_filters('code')
        query = _apply_simple_search(Unit.query, Unit, search, ['code', 'name'])
        query, _ = _apply_master_order(query, Unit, sort_by, sort_order, {'id', 'code', 'name', 'created_at'}, 'code')
        from utils import _sanitize_excel_cell
        for u in query.all():
            ws.append([_sanitize_excel_cell(v) for v in [u.code, u.name]])
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        return send_file(output, download_name='units.xlsx', as_attachment=True)

    @app.route('/unit/import', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def import_unit():
        from pydantic import ValidationError
        from services.route_inputs import read_upload_input
        try:
            upload = read_upload_input()
        except (ValidationError, ValueError):
            return api_error('请一次上传一个 Excel 文件', 400)
        file = upload.file
        if not file:
            return api_error('请选择要导入的单位文件')
        _ext_ok, _ext_msg = validate_excel_extension(file.filename)
        if not _ext_ok:
            return api_error(_ext_msg)
        # m-03：限制 Excel 上传 ≤ 5MB，避免大文件读入内存导致 OOM/超时
        _size_ok, _size_msg = validate_excel_size(file)
        if not _size_ok:
            return api_error(_size_msg)
        try:
            from openpyxl import load_workbook
            wb = load_workbook(file, read_only=True, data_only=True)
            ws = wb.active
            count = 0
            skip = 0
            for row in master_import_rows(ws, ('单位编号', '单位名称')):
                code = row['单位编号']
                name = row['单位名称']
                if not code or not name:
                    skip += 1
                    continue
                if Unit.query.filter_by(code=code).first() or Unit.query.filter_by(name=name).first():
                    skip += 1
                    continue
                unit = Unit(code=code, name=name)
                db.session.add(unit)
                count += 1
            try:
                db.session.commit()
            except Exception:
                db.session.rollback()
                return jsonify({'status': 'error', 'msg': '操作失败'}), 500
            msg = f'单位导入成功，共导入 {count} 条'
            if skip:
                msg += f'，跳过 {skip} 条（重复或格式错误）'
            return jsonify({'status': 'success', 'msg': msg})
        except MasterImportError as exc:
            db.session.rollback()
            return api_error(str(exc))
        except Exception:
            db.session.rollback()
            return api_error('导入失败，请稍后重试')

    @app.route('/supplier/download_template')
    @login_required
    def download_supplier_template():
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.title = '供应商导入模板'
        ws.append(['供应商编号', '供应商名称', '联系人', '电话', '地址'])
        ws.append(['SUP-001', '示例供应商', '张三', '13800138000', '广州市天河区'])
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        return send_file(output, download_name='supplier_template.xlsx', as_attachment=True)

    @app.route('/supplier/export')
    @login_required
    def export_supplier():
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.title = '供应商数据'
        ws.append(['供应商编号', '供应商名称', '联系人', '电话', '地址'])
        search, status_filter, sort_by, sort_order = _get_master_list_filters('code')
        # AI-WMS-FILTER-003：与列表页共用同一筛选入口，避免「页面筛了、导出没筛」
        _biz_parts = []
        for _rel in ('in_orders', 'purchase_orders', 'subcontract_orders'):
            _r = getattr(Supplier, _rel, None)
            if _r is not None and hasattr(_r, 'any'):
                _biz_parts.append(_r.any())
        query, _adv = _apply_master_advanced_filters(
            Supplier.query, Supplier, ['code', 'name', 'contact', 'phone', 'address'],
            business_expr=db.or_(*_biz_parts) if _biz_parts else None)
        query, _ = _apply_master_order(query, Supplier, sort_by, sort_order, {'id', 'code', 'name', 'contact', 'phone', 'created_at'}, 'code')
        from utils import _sanitize_excel_cell
        for s in query.all():
            ws.append([_sanitize_excel_cell(v) for v in [s.code, s.name, s.contact or '', s.phone or '', s.address or '']])
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        return send_file(output, download_name='suppliers.xlsx', as_attachment=True)

    @app.route('/supplier/import', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def import_supplier():
        from pydantic import ValidationError
        from services.route_inputs import read_upload_input
        try:
            upload = read_upload_input()
        except (ValidationError, ValueError):
            return api_error('请一次上传一个 Excel 文件', 400)
        file = upload.file
        if not file:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return api_error('请选择要导入的供应商文件')
            flash('请选择要导入的供应商文件', 'danger')
            return redirect(url_for('supplier_list'))
        _ext_ok, _ext_msg = validate_excel_extension(file.filename)
        if not _ext_ok:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return api_error(_ext_msg)
            flash(_ext_msg, 'danger')
            return redirect(url_for('supplier_list'))
        # m-03：限制 Excel 上传 ≤ 5MB
        _size_ok, _size_msg = validate_excel_size(file)
        if not _size_ok:
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return api_error(_size_msg)
            flash(_size_msg, 'danger')
            return redirect(url_for('supplier_list'))
        try:
            from openpyxl import load_workbook
            wb = load_workbook(file, read_only=True, data_only=True)
            ws = wb.active
            count = 0
            skip = 0
            for row in master_import_rows(ws, ('供应商编号', '供应商名称')):
                code = row['供应商编号']
                name = row['供应商名称']
                if not code or not name:
                    skip += 1
                    continue
                if Supplier.query.filter_by(code=code).first() or Supplier.query.filter_by(name=name).first():
                    skip += 1
                    continue
                sup = Supplier(
                    code=code,
                    name=name,
                    contact=row.get('联系人', ''),
                    phone=row.get('电话', ''),
                    address=row.get('地址', '')
                )
                db.session.add(sup)
                count += 1
            try:
                db.session.commit()
            except Exception:
                db.session.rollback()
                if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                    return api_error('导入失败')
                flash('导入失败，请稍后重试', 'danger')
                return redirect(url_for('supplier_list'))
            msg = f'供应商导入成功，共导入 {count} 条'
            if skip:
                msg += f'，跳过 {skip} 条（重复或格式错误）'
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return jsonify({'status': 'success', 'msg': msg, 'count': count})
            flash(msg, 'success')
        except MasterImportError as exc:
            db.session.rollback()
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return api_error(str(exc))
            flash(str(exc), 'danger')
        except Exception:
            db.session.rollback()
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                return api_error('供应商导入失败')
            flash('供应商导入失败，请稍后重试', 'danger')
        return redirect(url_for('supplier_list'))