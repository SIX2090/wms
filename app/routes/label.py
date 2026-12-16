#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 标签打印（label）域路由。
#
# 批量拆分模式：为避免 endpoint 前缀化导致大量 url_for 引用改动，
# 采用「register_label_routes(app)」直接在 app 上注册路由，endpoint 名保持不变
# （如 print_batch_labels），与 app.py 内原有 url_for 引用完全兼容。
#
# - 模块级只导入稳定依赖（flask / flask_login），不导入 app，避免循环导入。
# - app.py 内部定义（模型 Material 等）在各路由函数内延迟导入（请求期才执行），
#   避免 app.py 模块加载期触发循环导入。
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明，会触发 lint 脚本
# strip_py_comments 把多行字符串折叠成一行、导致行号偏移、豁免注释检测失效。
from __future__ import annotations

from flask import abort, jsonify, render_template, request
from flask_login import login_required

from utils import format_quantity, print_token_or_login_required


def _label_stock_context(materials, *, source_items=None):
    """首屏、预览和下载只接受可复核的仓库或入库行，库存始终重新计算。"""
    from flask_login import current_user
    from models import InOrderItem, Warehouse
    from sqlalchemy.orm import joinedload
    from db import db
    from services.material_label import resolve_label_material_stocks
    from services.warehouse_identity import WarehouseIdentityError, resolve_warehouse_text

    keys = ('warehouse_id', 'warehouse', 'warehouse_text', 'in_item_ids')
    inputs = [(key, value.strip()) for key in keys for value in request.args.getlist(key)]
    if inputs and not current_user.is_authenticated:
        abort(403, description='签名标签不允许另选仓库或来源单')
    if len(inputs) > 1 or (inputs and source_items is not None):
        abort(400, description='请只指定一个标签库存来源')
    key, value = inputs[0] if inputs else (None, '')
    if key in ('warehouse_id', 'warehouse', 'warehouse_text'):
        # 单据仓名可能全为数字。旧链接兼容数字 ID，但指向两仓时必须拒绝。
        wh = None
        if key != 'warehouse_text' and value.isascii() and value.isdecimal() and len(value) <= 18:
            wh = db.session.get(Warehouse, int(value))
        if key != 'warehouse_id':
            try:
                named = resolve_warehouse_text(value, strict=True)
            except WarehouseIdentityError:
                abort(400, description='仓库名称或编码有歧义，请按仓库 ID 选择')
            if named and wh and named.id != wh.id:
                abort(400, description='仓库名称与编号指向不同仓库，请重新选择')
            wh = named or wh
        if wh is None or wh.status != 'active':
            abort(400, description='请选择有效且唯一的启用仓库')
        return resolve_label_material_stocks(materials, warehouse=wh), {'warehouse_id': wh.id}
    if key == 'in_item_ids':
        raw = value.split(',')
        if len(raw) > 500 or not all(v.isascii() and v.isdecimal() and len(v) <= 18 for v in raw):
            abort(400, description='入库明细编号无效')
        ids = {int(v) for v in raw}
        source_items = InOrderItem.query.options(joinedload(InOrderItem.in_order)).filter(
            InOrderItem.id.in_(ids)).all()
        if len(source_items) != len(ids):
            abort(400, description='找不到原入库明细')
    if not source_items:
        return resolve_label_material_stocks(materials), {}
    if not {m.id for m in materials}.issubset({i.material_id for i in source_items}):
        abort(400, description='标签物料与入库明细不匹配')
    sources = {}
    for item in source_items:
        name = (item.in_order.warehouse or '').strip() if item.in_order else ''
        if sources.setdefault(item.material_id, name) != name:
            abort(400, description='同一物料来自不同仓库，请分仓打印')
    # 历史空仓或无法匹配仓库的单据仍可打印物料信息，但不显示全仓库存。
    warehouses = {name: resolve_warehouse_text(name) for name in set(sources.values())}
    by_material = {mid: warehouses[name] for mid, name in sources.items()}
    known = [m for m in materials if by_material.get(m.id)]
    stocks = resolve_label_material_stocks(known, warehouse_by_material=by_material)
    return stocks, {'in_item_ids': ','.join(str(i.id) for i in source_items)}


def label_copy_rows(materials, ids, raw):
    """按请求中的物料顺序展开，不以库存数量推断标签数。"""
    unique = list(dict.fromkeys(ids))
    by_id = {m.id: m for m in materials}
    if not unique or len(unique) > 500 or len(by_id) != len(unique):
        raise ValueError('请重新选择1至500个有效物料')
    values = raw.split(',') if raw is not None else ['1'] * len(unique)
    if len(values) != len(unique) or any(not v.isascii() or not v.isdecimal() or len(v) > 3 for v in values):
        raise ValueError('请按物料逐项填写0至500的整数张数')
    counts = [int(v) for v in values]
    if not 1 <= sum(counts) <= 500:
        raise ValueError('每批标签总数须为1至500张')
    return [by_id[key] for key, count in zip(unique, counts) for _ in range(count)]


# no-test:reason=路由注册辅助函数，能力由 print_batch_labels 路由测试覆盖
def register_label_routes(app):
    @app.route('/label/batch_print')
    @print_token_or_login_required(job_type='label', roles=('warehouse', 'purchase', 'sales', 'production', 'finance'))  # PRINT-ROUTING-F01-P3 + AUD-032
    def print_batch_labels():
        from datetime import datetime
        from sqlalchemy.orm import joinedload
        from app import Material, price_dimension_enabled
        from flask_login import current_user
        show_price = current_user.is_authenticated and price_dimension_enabled()
        from services.material_label import material_label_qr
        ids = request.args.get('ids', '').split(',')
        ids = [int(i) for i in ids if i.strip().isdigit()]
        materials = Material.query.options(
            joinedload(Material.unit),
            joinedload(Material.category),
            joinedload(Material.supplier)
        ).filter(Material.id.in_(ids)).all() if ids else []

        counts = {}
        if ids or request.args.get('copies') is not None:
            try:
                raw = request.args.get('copies')
                if raw is not None and not current_user.is_authenticated:
                    abort(400, description='逐料设置张数需先登录')
                from collections import Counter
                counts = Counter(m.id for m in label_copy_rows(materials, ids, raw))
            except ValueError as exc:
                abort(400, description=str(exc))
            by_id = {m.id: m for m in materials}
            materials = [by_id[key] for key in dict.fromkeys(ids)]
        stock_by_material, label_scope = _label_stock_context(materials)
        materials_data = []
        for m in materials:
            try:
                qr = material_label_qr(m.code, request.args.get('qr_base_url'))
            except ValueError as error:
                abort(400, description=str(error))
            materials_data.append({
                'id': m.id, 'copies': counts[m.id],
                'code': m.code or '',
                'brand': m.brand or '',
                **qr,
                'name': m.name or '',
                'spec': m.spec or '',
                'storage_location': getattr(m, 'storage_location', None) or '',
                'unit_name': m.unit.name if m.unit else '',
                'category_name': m.category.name if m.category else '',
                'stock': format_quantity(stock_by_material[m.id]) if m.id in stock_by_material else '',
                'price': str(m.price) if show_price and m.price is not None else '',
                'barcode': m.code or '',
                'date': datetime.now().strftime('%Y-%m-%d'),
                'supplier_name': m.supplier.name if m.supplier else ''
            })

        # 关键修复：materials_data 是 Python 列表，直接交给 Jinja2 tojson 序列化，
        # 避免 json.dumps + tojson 双重 JSON 化导致 MATERIALS 变成字符串，
        # 进而 MATERIALS.forEach 抛 TypeError，触发"加载失败/网络错误"。
        return render_template('print_batch_labels.html', materials=materials, materials_data=materials_data,
                               label_total=sum(counts.values()), label_scope=label_scope,
                               show_qr_base_controls=True,
                               qr_public_base=materials_data[0]['qrcode'].split('/mobile/material?')[0] if materials_data else '')

    @app.route('/label/excel_preview')
    @print_token_or_login_required(job_type='label', roles=('warehouse', 'purchase', 'sales', 'production', 'finance'))
    def label_excel_preview():
        from datetime import datetime
        from sqlalchemy.orm import joinedload
        from app import ExcelPrintTemplate, Material
        from doc_print_excel import _legacy_builtin_template, _template_path_or_builtin, resolve_excel_template
        from print_fill import template_file_abspath
        from services.label_excel_preview import build_excel_label_preview
        raw_tid = (request.args.get('template_id') or '').strip()
        template_name = '系统默认物料标签模板'
        from flask_login import current_user
        if not current_user.is_authenticated:
            if raw_tid:
                return jsonify(status='error', msg='免登录打印仅支持使用系统默认标签模板'), 403
            raw_tid = ''
        if raw_tid:
            if not raw_tid.isdigit() or int(raw_tid) <= 0:
                return jsonify(status='error', msg='所选 Excel 标签模板参数无效，请重新选择'), 400
            template_id = int(raw_tid)
            template = ExcelPrintTemplate.query.filter_by(
                id=template_id, target_type='label', target_code='material_label').first()
            if template is None:
                return jsonify(status='error', msg='所选 Excel 标签模板不存在，请重新选择'), 404
            template_name = template.name
            if _legacy_builtin_template('material_label', template):
                path = _template_path_or_builtin(template, app.static_folder, 'material_label')
            else:
                path = template_file_abspath(template.excel_template_path, app.static_folder)
        else:
            template = resolve_excel_template('label', 'material_label')
            if template is not None:
                template_name = template.name
            path = _template_path_or_builtin(template, app.static_folder, 'material_label')
        ids = [int(value) for value in request.args.get('ids', '').split(',') if value.strip().isdigit()]
        if not ids or len(ids) > 500:
            return jsonify(status='error', msg='请选择1至500个物料后预览标签'), 400
        materials = Material.query.options(joinedload(Material.unit), joinedload(Material.category),
                                           joinedload(Material.supplier)).filter(Material.id.in_(ids)).all()
        if len(materials) != len(set(ids)):
            return jsonify(status='error', msg='部分所选物料不存在，请重新选择后打印'), 404
        from app import price_dimension_enabled
        show_price = current_user.is_authenticated and price_dimension_enabled()
        try:
            if not current_user.is_authenticated and request.args.get('copies') is not None:
                return jsonify(status='error', msg='设置标签份数需登录'), 403
            materials = label_copy_rows(materials, ids, request.args.get('copies'))
        except ValueError as exc:
            return jsonify(status='error', msg=str(exc)), 400
        stock_by_material, label_scope = _label_stock_context(materials)
        today = datetime.now().strftime('%Y-%m-%d')
        rows = [dict(code=m.code or '', barcode=m.code or '', brand=m.brand or '',
                     name=m.name or '', spec=m.spec or '',
                     storage_location=getattr(m, 'storage_location', None) or '',
                     unit_name=m.unit.name if m.unit else '',
                     category_name=m.category.name if m.category else '',
                     supplier_name=m.supplier.name if m.supplier else '',
                     date=today,
                     price=str(m.price) if show_price and m.price is not None else '',
                     stock=format_quantity(stock_by_material[m.id]) if m.id in stock_by_material else '')
                for m in materials]
        try:
            if not path:
                raise ValueError('所选 Excel 模板文件不存在，请重新选择')
            labels = build_excel_label_preview(path, rows, request.args.get('qr_base_url'))
        except (ValueError, OSError) as error:
            return jsonify(status='error', msg=str(error)), 400
        except Exception:
            app.logger.warning('Excel label preview failed for template %s', raw_tid or 'default')
            return jsonify(status='error', msg='Excel 标签模板无法预览，请检查模板文件和图片格式'), 400
        return jsonify(status='success', template_name=template_name, labels=labels)

    @app.route('/label/batch_print_excel')
    @print_token_or_login_required(job_type='label', roles=('warehouse', 'purchase', 'sales', 'production', 'finance'))  # 与 batch_print 同一 ptoken 绑定（BUG-2026-08-24-002 + AUD-032）
    def batch_print_labels_excel():
        """按所选（或默认）Excel 标签模板生成标签 .xlsx 下载（PRINT-TEMPLATE-F04 A3）。

        支持多行卡片模板（每物料一张标签工作表，嵌入二维码/条码图）与单行清单模板。
        无模板时 render_label_excel_print 回退内置 90×50mm 物料二维码标签模板。
        """
        from datetime import datetime
        from flask import abort, send_file
        from sqlalchemy.orm import joinedload
        from app import Material, price_dimension_enabled
        from flask_login import current_user
        show_price = current_user.is_authenticated and price_dimension_enabled()
        from doc_print_excel import render_label_excel_print
        ids = request.args.get('ids', '').split(',')
        ids = [int(i) for i in ids if i.strip().isdigit()]
        materials = Material.query.options(
            joinedload(Material.unit),
            joinedload(Material.category),
            joinedload(Material.supplier)
        ).filter(Material.id.in_(ids)).all() if ids else []

        # 旧下载链接无逐料份数，无匹配时沿用空白工作簿。
        try:
            if not current_user.is_authenticated and request.args.get('copies') is not None:
                return jsonify(status='error', msg='设置标签份数需登录'), 403
            if materials or request.args.get('copies') is not None:
                materials = label_copy_rows(materials, ids, request.args.get('copies'))
        except ValueError as exc:
            return jsonify(status='error', msg=str(exc)), 400
        stock_by_material, label_scope = _label_stock_context(materials)
        today = datetime.now().strftime('%Y-%m-%d')
        rows = []
        for m in materials:
            rows.append({
                'code': m.code or '',
                'name': m.name or '',
                'brand': m.brand or '',
                'spec': m.spec or '',
                'storage_location': getattr(m, 'storage_location', None) or '',
                'unit_name': m.unit.name if m.unit else '',
                'category_name': m.category.name if m.category else '',
                'supplier_name': m.supplier.name if m.supplier else '',
                'stock': format_quantity(stock_by_material[m.id]) if m.id in stock_by_material else '',
                'price': str(m.price) if show_price and m.price is not None else '',
                'barcode': m.code or '',
                'date': today,
            })
        req_template_id = request.args.get('template_id', type=int) if current_user.is_authenticated else None
        result = render_label_excel_print(
            'material_label', rows,
            template_id=req_template_id,
            static_folder=app.static_folder,
            qr_base_url=request.args.get('qr_base_url'),
            show_price=show_price,
        )
        if result is None:
            abort(404)
        output, filename = result
        return send_file(
            output, download_name=filename, as_attachment=True,
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
