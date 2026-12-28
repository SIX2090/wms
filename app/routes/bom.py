#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 物料清单（bom）域路由。
#
# 批量拆分模式：与销售（sales）/售后出库（after_sale_out）域一致，采用
# 「register_bom_routes(app)」直接在 app 上注册路由，endpoint 名保持不变
# （bom_list、bom_detail、print_bom、bom_add_page、save_bom_table、add_bom、
# update_bom、add_bom_item、delete_bom_item、delete_bom、batch_delete_bom、
# calculate_bom_cost、export_bom、import_bom、create_requisition_from_bom 等），
# 与 app.py 内原有 url_for 引用完全兼容。
#
# - 模块级只导入稳定依赖（flask / flask_login / db / utils），不导入 app，避免循环导入。
# - 模型和公共服务直接引用各自实现，不从应用入口反向导入。
#   calculate_bom_cost_value / _material_from_payload / _clean_int /
#   _material_row_common / _render_generic_document_print / _fmt_date / api_error /
#   generate_order_no / log_operation 等）在各路由函数内延迟导入（请求期才执行），
#   避免 app.py 模块加载期触发循环导入。
# - 日志复用 register_bom_routes(app) 传入的 app.logger（与 app.py 原实现一致）。
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明，会触发 lint 脚本
# strip_py_comments 把多行字符串折叠成一行、导致行号偏移、豁免注释检测失效。
from __future__ import annotations
import math
from zipfile import BadZipFile
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, ValidationError

from flask import g, jsonify, render_template, request, send_file, url_for
from flask_login import login_required
from decimal import Decimal
from db import db
from services.device_quantities import check_device_quantity, device_quantity_error
from services.web_document_idempotency import (web_document_idempotent, web_document_command_idempotent, stage_document_response)
from utils import require_role, round_money_product

from core.audit import log_operation
from core.responses import api_error
from core.settings import location_management_enabled, price_dimension_enabled
from models import (
    BOM, BOMItem, Material, ProductionRequisition, ProductionRequisitionItem, Unit, WorkOrder,
)
from services.bom_values import _bom_query_from_args, calculate_bom_cost_value
from services.document_forms import _render_bom_form
from services.document_line_values import _clean_int, _material_from_payload
from services.document_print_context import (
    _fmt_date, _material_row_common, _render_generic_document_print,
)
from services.import_rows import reuse_material_by_name_spec
from services.order_numbering import generate_order_no
from services.stock_primitives import (
    _acquire_order_write_lock, get_active_warehouses, get_default_warehouse,
    resolve_request_warehouse,
)
from utils import (
    parse_float_value, round_to_2_decimals, serialize_bom, validate_excel_extension,
    validate_excel_size,
)


class BomSaveRequest(BaseModel):
    model_config = ConfigDict(extra='allow')
    order_id: int | None = None
    order_no: str = ''
    bom_no: str = ''
    header: dict = Field(default_factory=dict)
    items: list[dict] = Field(default_factory=list)


class BomDeleteRequest(BaseModel):
    ids: list[PositiveInt] = Field(min_length=1)


class BomDraftRequest(BaseModel):
    warehouse_id: PositiveInt | None = None
    warehouse: str = ''
    location: str = ''
    sets: float = 1.0
    production_order: str = ''
    purpose: str = ''
    picker: str = ''


class BomHeaderRequest(BaseModel):
    product_code: str | None = None
    product_name: str | None = None
    version: str | None = None
    status: str | None = Field(default=None, pattern='^(active|inactive)$')
    remark: str | None = None


def _bom_deletion_error(bom):
    if ProductionRequisition.query.filter_by(bom_id=bom.id).first():
        return f'BOM {bom.bom_no} 已被领料单引用，不能删除，请停用'
    if BOM.query.filter_by(parent_bom_id=bom.id).first():
        return f'BOM {bom.bom_no} 已被子BOM引用，不能删除，请停用'
    if WorkOrder.query.filter_by(bom_id=bom.id).first():
        return f'BOM {bom.bom_no} 已被生产工单引用，不能删除，请停用'
    return None


def _bom_line_id(value):
    if value is None or value == '':
        return None
    if type(value) is int:
        identity = value
    elif (isinstance(value, str) and len(value.strip()) <= 19
          and value.strip().isascii() and value.strip().isdigit()):
        identity = int(value.strip())
    else:
        raise ValueError('BOM明细标识无效')
    if not 0 < identity < 2**63:
        raise ValueError('BOM明细标识无效')
    return identity


from services.bom_values import _bom_recorded_values_known


def _bom_lock_current(bom):
    from sqlalchemy.orm import selectinload
    locked, ok = _acquire_order_write_lock(BOM, bom.id, bom.status, selectinload(BOM.items))
    return locked if ok else None


def _bom_begin_batch_write():
    # Imports/batch commands have no single page revision. Start once, before
    # business reads or writes; never roll back a partially processed workbook.
    if getattr(g, 'document_edit_guard', False):
        return
    db.session.rollback()
    if db.engine.dialect.name == 'sqlite':
        db.session.connection().exec_driver_sql('BEGIN IMMEDIATE')


def _parse_bom_scrap_rate(raw):
    """解析 BOM 明细计划损耗率，支持 0.02 或 2% 口径，返回 [0, 1) 浮点值。"""
    if raw is None or raw == '':
        return 0.0
    if isinstance(raw, bool):
        raise ValueError('损耗率必须是 0 至 99.99%（即 0 到 1 之间）的有效数字')
    text = str(raw).strip()
    if not text:
        return 0.0
    is_percent = text.endswith('%')
    if is_percent:
        text = text[:-1].strip()
    try:
        val = float(text)
    except (TypeError, ValueError):
        raise ValueError('损耗率必须是 0 至 99.99%（即 0 到 1 之间）的有效数字')
    if not math.isfinite(val):
        raise ValueError('损耗率必须是 0 至 99.99%（即 0 到 1 之间）的有效数字')
    if is_percent:
        val = val / 100.0
    if val < 0 or val >= 1.0:
        raise ValueError('损耗率必须大于等于 0 且小于 1（如 0.02 或 2%）')
    return round(val, 4)


def _check_bom_cycle_for_product(product_code, direct_child_codes, *, exclude_bom_id=None):
    """检测 product_code -> direct_child_codes 是否经由已有启用 BOM 形成跨级环路。"""
    norm_product = (product_code or '').strip().lower()
    if not norm_product:
        return
    clean_children = [(c or '').strip().lower() for c in (direct_child_codes or ()) if (c or '').strip()]
    for child_code in clean_children:
        if child_code == norm_product:
            raise ValueError(f'物料 {child_code} 不能引用成品自身')
    if not hasattr(BOM.query, 'all'):
        return
    active_boms = BOM.query.filter(db.or_(BOM.status == 'active', BOM.status.is_(None))).all()
    if not active_boms:
        return
    adj = {}
    for b in active_boms:
        if exclude_bom_id is not None and getattr(b, 'id', None) == exclude_bom_id:
            continue
        pcode = (getattr(b, 'product_code', '') or '').strip().lower()
        if not pcode:
            continue
        edges = adj.setdefault(pcode, set())
        for item in (getattr(b, 'items', None) or ()):
            mat = getattr(item, 'material', None)
            ccode = (getattr(mat, 'code', '') or '').strip().lower()
            if ccode:
                edges.add(ccode)
    adj[norm_product] = set(clean_children)
    visited = set()
    stack = list(adj.get(norm_product, ()))
    while stack:
        curr = stack.pop()
        if curr == norm_product:
            raise ValueError(f'BOM 结构存在循环依赖（{product_code} 经由子件回指自身），请检查子件物料')
        if curr in visited:
            continue
        visited.add(curr)
        stack.extend(adj.get(curr, ()))


def _ordinary_kit(bom, warehouse, sets):
    from sqlalchemy.orm import joinedload, selectinload
    from services.production_reconciliation import calculate_bom_kitting
    active = BOM.query.filter_by(status='active').options(
        selectinload(BOM.items).joinedload(BOMItem.material).joinedload(Material.unit),
        selectinload(BOM.items).joinedload(BOMItem.unit)).all()
    return calculate_bom_kitting(bom, warehouse, sets, active_boms=active)


def _prepare_bom_items(items, *, existing_items=None, product_code=None, quantity_only=False):
    norm_product = (product_code or '').strip().lower()
    prepared = []
    for index, raw in enumerate(items, 1):
        material = _material_from_payload(raw)
        if not material:
            raise ValueError(f'第{index}行物料不存在')
        if norm_product and (material.code or '').strip().lower() == norm_product:
            raise ValueError(f'第{index}行物料 {material.code} 不能引用成品自身')
        code = str(raw.get('code') or raw.get('material_code') or '').strip()
        if code and code != material.code:
            raise ValueError(f'第{index}行物料编码与所选物料不一致，请重新选择')
        original = (existing_items.get(_bom_line_id(raw.get('line_id')))
                    if existing_items is not None else None)
        if original is not None and original.material_id != material.id:
            raise ValueError('原BOM明细不能更换物料，请新增明细后移除原行')
        if original is None and getattr(material, 'status', 'active') == 'inactive':
            raise ValueError(f'第{index}行物料 {material.code} 已停用，不能添加到 BOM')
        raw_scrap = raw.get('scrap_rate')
        if raw_scrap is None or raw_scrap == '':
            scrap_rate = 0.0
        elif isinstance(raw_scrap, bool):
            raise ValueError(f'第{index}行损耗率必须是 0 至 99.99%（即 0 到 1 之间）的有效数字')
        else:
            scrap_text = str(raw_scrap).strip()
            if not scrap_text:
                scrap_rate = 0.0
            else:
                scrap_pct = scrap_text.endswith('%')
                if scrap_pct:
                    scrap_text = scrap_text[:-1].strip()
                try:
                    scrap_num = float(scrap_text)
                except (TypeError, ValueError):
                    raise ValueError(f'第{index}行损耗率必须是 0 至 99.99%（即 0 到 1 之间）的有效数字')
                if not math.isfinite(scrap_num):
                    raise ValueError(f'第{index}行损耗率必须是 0 至 99.99%（即 0 到 1 之间）的有效数字')
                if scrap_pct:
                    scrap_num = scrap_num / 100.0
                if scrap_num < 0 or scrap_num >= 1.0:
                    raise ValueError(f'第{index}行损耗率必须大于等于 0 且小于 1（如 0.02 或 2%）')
                scrap_rate = round(scrap_num, 4)
        raw_qty = raw.get('quantity')
        cost_value = raw.get('price')
        if quantity_only:
            cost_value = original.unit_cost if original is not None else None
        if isinstance(raw_qty, bool) or isinstance(cost_value, bool):
            raise ValueError(f'第{index}行数量或单价不是有效数字')
        try:
            quantity = float(raw_qty)
            cost = float(material.price or 0) if cost_value in (None, '') else float(cost_value)
        except (TypeError, ValueError):
            raise ValueError(f'第{index}行数量或单价不是有效数字')
        if not math.isfinite(quantity) or quantity <= 0:
            raise ValueError(f'第{index}行数量必须为大于0的有效数字')
        if not math.isfinite(cost) or cost < 0:
            raise ValueError(f'第{index}行单价必须为非负有效数字')
        try:
            unit_id = int(raw['unit_id']) if raw.get('unit_id') not in (None, '') else material.unit_id
        except (TypeError, ValueError):
            raise ValueError(f'第{index}行请选择有效单位')
        if not unit_id or not db.session.get(Unit, unit_id):
            raise ValueError(f'第{index}行单位不存在，请选择有效单位')
        from services.stock_unit_guard import require_stock_unit
        unit_id = require_stock_unit(material, unit_id)
        # 关价只改备注时原行会计字段并未提交，NULL 与零值均原样保留。
        # 开价编辑及主动改变用量仍沿用原有的历史计价规则。
        same_unit = original is not None and original.unit_id == unit_id
        known = same_unit and _bom_recorded_values_known(original)
        quantity_unchanged = same_unit and (known or quantity_only) and quantity == original.quantity
        cost_unchanged = known and cost == original.unit_cost
        if not quantity_unchanged:
            check_device_quantity(material, raw_qty)
            if quantity != round_to_2_decimals(quantity): raise ValueError(f'第{index}行 BOM 用量最多两位小数，请核对原值 {raw_qty}')
        quantity = original.quantity if quantity_unchanged else round_to_2_decimals(quantity)
        cost = original.unit_cost if cost_unchanged else round_to_2_decimals(cost)
        if quantity <= 0:
            raise ValueError(f'第{index}行数量必须为大于0的有效数字')
        financial_change = not (quantity_unchanged and cost_unchanged)
        amount = (original.total_cost if not financial_change
                  else round_money_product(quantity, cost))
        prepared.append(dict(material=material, quantity=quantity, unit_id=unit_id,
                             unit_cost=cost, total_cost=amount, original=original,
                             financial_change=financial_change,
                             scrap_rate=scrap_rate,
                             usage=str(raw.get('usage') or '').strip(),
                             remark=str(raw.get('remark') or '').strip()))
    if not math.isfinite(sum(row['quantity'] * row['unit_cost'] for row in prepared)):
        raise ValueError('BOM成本计算超出允许范围，请检查数量和单价')
    if quantity_only and existing_items and len(existing_items) == len(prepared) and all(
            row['original'] is not None and row['unit_id'] == row['original'].unit_id
            and row['quantity'] == row['original'].quantity for row in prepared):
        # 整单用料原样保留时不补写历史未知值。有增删或改量时走原计价路径。
        for row in prepared:
            original = row['original']
            row.update(unit_cost=original.unit_cost, total_cost=original.total_cost, financial_change=False)
    return prepared


# no-test:reason=路由注册辅助函数，能力由 bom_* 各路由测试覆盖
def register_bom_routes(app):
    @app.route('/bom')
    @login_required
    def bom_list(*, navigation=False):
        query, filters, sort_by, sort_order = _bom_query_from_args()
        if navigation:
            return query
        boms = query.all()
        units = Unit.query.all()
        return render_template(
            'bom.html',
            boms=[serialize_bom(bom) for bom in boms],
            units=units,
            filters=filters,
            sort_by=sort_by,
            sort_order=sort_order,
            warehouses=get_active_warehouses(),
            default_warehouse=get_default_warehouse(),
            location_management_enabled=location_management_enabled(),
        )

    @app.route('/api/bom/<int:bom_id>/kitting', methods=['GET'])
    @login_required
    def api_bom_kitting(bom_id):
        from sqlalchemy.orm import joinedload, selectinload
        bom = BOM.query.options(
            selectinload(BOM.items).joinedload(BOMItem.material).joinedload(Material.unit),
            selectinload(BOM.items).joinedload(BOMItem.unit),
        ).get_or_404(bom_id)
        if not bom.items:
            return api_error('BOM没有明细，无法试算齐套')
        raw_sets = (request.args.get('sets') or '1').strip()
        try:
            sets_val = float(raw_sets)
            if not math.isfinite(sets_val) or sets_val <= 0 or sets_val > 100000:
                raise ValueError('range')
        except (TypeError, ValueError):
            return api_error('生产套数必须为大于 0 且不超过 100000 的数字')
        warehouse, err = resolve_request_warehouse(request.args)
        if err or warehouse is None:
            return api_error(err or '请选择领料仓库')
        try:
            payload = _ordinary_kit(bom, warehouse, sets_val)
        except ValueError as exc:
            return api_error(str(exc))
        return jsonify({'status': 'success', **payload})

    @app.route('/api/bom/where_used', methods=['GET'])
    @login_required
    def api_bom_where_used():
        from services.production_reconciliation import find_boms_using_material
        raw_mid = (request.args.get('material_id') or '').strip()
        keyword = (request.args.get('keyword') or '').strip()
        material_id = None
        if raw_mid:
            if not raw_mid.isdigit() or int(raw_mid) <= 0:
                return api_error('物料参数无效')
            material_id = int(raw_mid)
        if not material_id and not keyword:
            return api_error('请输入物料编码/名称或选择物料后再反查')
        rows = find_boms_using_material(material_id=material_id, keyword=keyword)
        return jsonify({'status': 'success', 'total': len(rows), 'items': rows})

    @app.route('/bom/<int:id>')
    @login_required
    def bom_detail(id):
        from sqlalchemy.orm import joinedload, selectinload
        bom = BOM.query.options(
            selectinload(BOM.items).joinedload(BOMItem.material).joinedload(Material.unit),
            selectinload(BOM.items).joinedload(BOMItem.unit)
        ).get_or_404(id)
        return _render_bom_form(bom)

    @app.route('/bom/<int:id>/print')
    @login_required
    def print_bom(id):
        from datetime import datetime
        from sqlalchemy.orm import joinedload, selectinload
        bom = BOM.query.options(
            selectinload(BOM.items).joinedload(BOMItem.material).joinedload(Material.unit),
            selectinload(BOM.items).joinedload(BOMItem.unit)
        ).get_or_404(id)
        rows = [
            _material_row_common(
                item,
                price=item.unit_cost or 0,
                amount=item.total_cost or 0,
                extra={'usage': item.usage or ''}
            )
            for item in bom.items
        ]
        return _render_generic_document_print({
            'title': 'BOM清单',
            'subtitle': 'BILL OF MATERIALS',
            'number_label': 'BOM编号',
            'number': bom.bom_no,
            'date_label': '打印日期',
            'date': datetime.now().strftime('%Y-%m-%d'),
            'status': bom.status,
            'info': [
                ('产品编码', bom.product_code),
                ('产品名称', bom.product_name),
                ('版本', bom.version),
                ('层级', bom.level or 1),
                ('总成本', f'{bom.total_cost or 0:.2f}'),
                ('创建时间', _fmt_date(bom.created_at)),
            ],
            'remark': bom.remark or '',
            'columns': [
                ('code', '物料编码', ''),
                ('name', '物料名称', ''),
                ('spec', '规格', ''),
                ('unit', '单位', 'center'),
                ('quantity', '用量', 'right'),
                ('price', '单位成本', 'right money'),
                ('amount', '成本金额', 'right money'),
                ('usage', '用途', ''),
                ('remark', '备注', ''),
            ],
            'rows': rows,
            'total_amount': bom.total_cost or 0,
            'signatures': ['制单', '审核', '生产', '仓库'],
        })

    @app.route('/bom/add', methods=['GET'])
    @login_required
    def bom_add_page():
        return _render_bom_form()

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/bom/save_table', methods=['POST'])
    @require_role('production')
    @login_required
    @web_document_idempotent
    def save_bom_table():
        data = request.get_json(silent=True)
        try:
            if isinstance(data, dict) and data.get('order_id') == '':
                data = dict(data, order_id=None)
            data = BomSaveRequest.model_validate(data).model_dump()
        except ValidationError:
            return api_error('BOM数据格式不正确，请检查表头和明细')
        order_id = _clean_int(data.get('order_id'))
        bom_no = (data.get('order_no') or data.get('bom_no') or '').strip()
        header = data.get('header') or {}
        items_data = data.get('items') or []
        if any(not isinstance(header.get(key, data.get(key, '')), str)
               for key in ('product_code', 'product_name', 'version', 'status', 'remark')):
            return api_error('BOM表头必须填写文字')

        product_code = (header.get('product_code') or data.get('product_code') or '').strip()
        product_name = (header.get('product_name') or data.get('product_name') or '').strip()
        version = (header.get('version') or data.get('version') or 'V1.0').strip()
        status = (header.get('status') or data.get('status') or 'active').strip()
        remark = (header.get('remark') or data.get('remark') or '').strip()

        if not product_code or not product_name:
            return api_error('请输入产品编码和产品名称')
        if status not in ('active', 'inactive'):
            return api_error('BOM状态必须为启用或停用')
        if not items_data:
            return api_error('请至少填写一条BOM明细')

        try:
            if order_id:
                bom = db.session.get(BOM, order_id)
                if not bom:
                    return api_error('BOM不存在，请刷新后重试')
                bom_no = bom.bom_no
                duplicate = BOM.query.filter(BOM.bom_no == bom_no, BOM.id != order_id).first()
                if duplicate:
                    return api_error('BOM编号已存在')
            else:
                bom = None
            if (not bom or (bom.product_code, bom.version) != (product_code, version)):
                if BOM.query.filter_by(product_code=product_code, version=version).first():
                    return api_error('该产品已有同版本 BOM，请修改版本或打开原表编辑')
            originals = {item.id: item for item in bom.items} if bom else {}
            quantity_only = not price_dimension_enabled()
            identified = any('line_id' in row for row in items_data)
            if quantity_only and originals and not identified:
                # 旧页整单不带行号。仅按原物料、单位、精确用量唯一匹配，不能按顺序猜。
                # 新页关价时新增行明确传 null，仍可整单替换。
                legacy = {}
                for old in originals.values():
                    legacy.setdefault((old.material_id, old.unit_id, old.quantity), []).append(old.id)
                for row in items_data:
                    material = _material_from_payload(row)
                    if material is None:
                        continue
                    try:
                        qty = float(row.get('quantity'))
                    except (TypeError, ValueError):
                        continue  # 下方统一进行原有的逐行校验。
                    unit_id = _clean_int(row.get('unit_id')) or material.unit_id
                    matches = legacy.get((material.id, unit_id, qty), [])
                    if len(matches) > 1:
                        raise ValueError('原BOM有多条相同用料明细，请刷新后重试')
                    if matches:
                        row['line_id'] = matches[0]
                        identified = True
            line_ids = [_bom_line_id(row.get('line_id')) for row in items_data]
            retained = [identity for identity in line_ids if identity is not None]
            if (len(retained) != len(set(retained)) or any(identity not in originals for identity in retained)
                    or (not order_id and retained)):
                raise ValueError('BOM明细标识重复或不属于当前BOM，请刷新后重试')
            if order_id and identified and not getattr(g, 'document_edit_guard', False):
                db.session.rollback()
                return api_error('编辑状态已失效，请重新打开BOM后重试', 409)
            prepared = _prepare_bom_items(items_data, existing_items=originals if identified else None,
                                          product_code=product_code, quantity_only=quantity_only)
            if status == 'active':
                _check_bom_cycle_for_product(
                    product_code,
                    [row['material'].code for row in prepared],
                    exclude_bom_id=order_id,
                )
            financial_change = (not order_id or not identified or set(retained) != set(originals)
                                or any(row['financial_change'] for row in prepared))
            if not order_id:
                bom_no = generate_order_no('BOM')
                bom = BOM.query.filter_by(bom_no=bom_no).first()
                if bom:
                    return api_error('BOM编号已存在，请打开原BOM编辑')
                bom = BOM(bom_no=bom_no)
                db.session.add(bom)

            bom.bom_no = bom_no
            bom.product_code = product_code
            bom.product_name = product_name
            bom.version = version
            bom.status = status
            bom.remark = remark
            db.session.flush()
            for old_item in list(bom.items):
                if not identified or old_item.id not in retained:
                    db.session.delete(old_item)
            db.session.flush()
            final_items = []
            for item_data in prepared:
                material = item_data['material']
                quantity = item_data['quantity']
                unit_id = item_data['unit_id']
                unit_cost = item_data['unit_cost']
                values = dict(
                    bom_id=bom.id,
                    material_id=material.id,
                    quantity=quantity,
                    unit_id=unit_id,
                    unit_cost=unit_cost,
                    total_cost=item_data['total_cost'],
                    scrap_rate=float(item_data.get('scrap_rate') or 0.0),
                    usage=(item_data.get('usage') or '').strip(),
                    remark=(item_data.get('remark') or '').strip()
                )
                item = item_data['original']
                if item is None:
                    item = BOMItem(**values)
                    db.session.add(item)
                else:
                    for field, value in values.items():
                        setattr(item, field, value)
                final_items.append(item)

            db.session.flush()
            db.session.expire(bom, ['items'])
            if financial_change or (bom.total_cost is None and not quantity_only):
                bom.total_cost = round_to_2_decimals(sum(item.total_cost for item in final_items))
            if bom.total_cost is not None and not math.isfinite(bom.total_cost):
                raise ValueError('BOM成本计算超出允许范围')
            stage_document_response({'status': 'success', 'msg': '保存成功', 'id': bom.id, 'order_no': bom.bom_no})
            db.session.commit()
            log_operation('保存BOM', f'BOM：{bom.bom_no}', 'bom', bom.id)
            return jsonify({'status': 'success', 'msg': '保存成功', 'id': bom.id, 'order_no': bom.bom_no})
        except ValueError as e:
            db.session.rollback()
            # ValueError 是业务校验（单位/成本范围等），保留可行动的中文文案。
            return api_error(str(e))
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'保存BOM失败: {e}')
            return api_error('保存失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/bom/add', methods=['POST'])
    @require_role('production')
    @login_required
    @web_document_idempotent
    def add_bom():
        try:
            product_code = (request.form.get('product_code') or '').strip()
            product_name = (request.form.get('product_name') or '').strip()
            version = (request.form.get('version') or '1.0').strip()
            remark = (request.form.get('remark') or '').strip()

            if not product_code or not product_name:
                return api_error('请输入成品编码和成品名称')

            if BOM.query.filter_by(product_code=product_code, version=version).first():
                return api_error('该产品已有同版本 BOM，请修改版本或打开原表编辑')
            bom_no = generate_order_no('BOM')
            bom = BOM(
                bom_no=bom_no,
                product_code=product_code,
                product_name=product_name,
                version=version,
                remark=remark,
                status='active'
            )
            db.session.add(bom)
            try:
                db.session.flush()
                stage_document_response({'status': 'success', 'msg': 'BOM 新增成功'})
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return jsonify({'status': 'error', 'msg': '操作失败，请稍后重试'}), 500
            log_operation('新增BOM', f'BOM：{bom_no}', 'bom', bom.id)
            return jsonify({'status': 'success', 'msg': 'BOM 新增成功'})
        except Exception as e:
            db.session.rollback()
            return api_error('操作失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/bom/<int:id>/update', methods=['POST'])
    @require_role('production')
    @login_required
    def update_bom(id):
        bom = BOM.query.get_or_404(id)
        try:
            data = BomHeaderRequest.model_validate(
                request.get_json(silent=True) if request.is_json else request.form.to_dict()).model_dump(exclude_none=True)
            product_code = data.get('product_code', bom.product_code).strip()
            product_name = data.get('product_name', bom.product_name).strip()
            if not product_code or not product_name:
                return api_error('请输入产品编码和产品名称')
            version = (data.get('version') or bom.version or 'V1.0').strip()
            if ((bom.product_code, bom.version) != (product_code, version)
                    and BOM.query.filter_by(product_code=product_code, version=version).first()):
                return api_error('该产品已有同版本 BOM，请修改版本或打开原表编辑')
            bom.product_code = product_code
            bom.product_name = product_name
            bom.version = version
            bom.status = data.get('status') or bom.status or 'active'
            bom.remark = data.get('remark', bom.remark or '').strip()
            if bom.status == 'active':
                child_codes = [
                    (getattr(getattr(it, 'material', None), 'code', '') or '').strip()
                    for it in (getattr(bom, 'items', None) or ())
                ]
                _check_bom_cycle_for_product(product_code, child_codes, exclude_bom_id=bom.id)
            try:
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return jsonify({'status': 'error', 'msg': '操作失败'}), 500
            return jsonify({'status': 'success'})
        except ValueError as e:
            db.session.rollback()
            return api_error(str(e))
        except ValidationError:
            db.session.rollback()
            return api_error('BOM表头格式不正确，状态必须为启用或停用')
        except Exception as e:
            db.session.rollback()
            return api_error('操作失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/bom/<int:id>/item/add', methods=['POST'])
    @require_role('production')
    @login_required
    def add_bom_item(id):
        bom = BOM.query.get_or_404(id)
        try:
            material_code = (request.form.get('material_code') or '').strip()
            # 用 parse_float_value 兜底：传入 "abc" 或负数时回落到 0，
            # 触发下方 quantity <= 0 检查返回明确错误，避免 ValueError 500
            quantity = parse_float_value(request.form.get('quantity'), 0)
            unit_id = request.form.get('unit_id')
            scrap_rate_raw = request.form.get('scrap_rate')
            usage = (request.form.get('usage') or '').strip()
            remark = (request.form.get('remark') or '').strip()

            material = Material.query.filter_by(code=material_code).first()
            if not material:
                return api_error('物料编码不存在')
            if quantity <= 0:
                return api_error('用量必须大于 0')

            prepared = _prepare_bom_items(
                [dict(code=material_code, quantity=quantity, unit_id=unit_id, scrap_rate=scrap_rate_raw)],
                product_code=bom.product_code,
            )[0]
            if (bom.status or 'active') == 'active':
                existing_codes = [
                    (getattr(getattr(it, 'material', None), 'code', '') or '').strip()
                    for it in (getattr(bom, 'items', None) or ())
                ]
                _check_bom_cycle_for_product(bom.product_code, existing_codes + [material.code], exclude_bom_id=bom.id)
            unit_cost = material.price or 0
            item = BOMItem(
                bom_id=id,
                material_id=material.id,
                quantity=prepared['quantity'],
                unit_id=prepared['unit_id'],
                unit_cost=unit_cost,
                total_cost=round_money_product(prepared['quantity'], unit_cost),
                scrap_rate=float(prepared.get('scrap_rate') or 0.0),
                usage=usage,
                remark=remark
            )
            db.session.add(item)
            db.session.flush()
            db.session.expire(bom, ['items'])
            calculate_bom_cost_value(bom, refresh_unit_cost=False, preserve_recorded_costs=True)
            db.session.commit()
            return jsonify({'status': 'success', 'msg': 'BOM 明细新增成功', 'id': item.id})
        except ValueError as e:
            db.session.rollback()
            return api_error(str(e))
        except Exception as e:
            db.session.rollback()
            return api_error('操作失败，请稍后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/bom/<int:id>/add_item', methods=['POST'])
    @require_role('production')
    @login_required
    def add_bom_item_alias(id):
        return add_bom_item(id)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/bom/<int:id>/item/<int:item_id>/delete', methods=['POST'])
    @require_role('production')
    @login_required
    def delete_bom_item(id, item_id):
        item = BOMItem.query.get_or_404(item_id)
        if item.bom_id != id:
            return api_error('BOM')
        try:
            db.session.delete(item)
            db.session.flush()
            bom = db.session.get(BOM, id)
            if bom:
                db.session.expire(bom, ['items'])
                calculate_bom_cost_value(bom, refresh_unit_cost=False, preserve_recorded_costs=True)
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"数据库操作失败: {e}")
            return jsonify({"status": "error", "msg": "操作失败"}), 500
        return jsonify({'status': 'success'})

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/bom/<int:id>/delete_item/<int:item_id>', methods=['POST'])
    @require_role('production')
    @login_required
    def delete_bom_item_alias(id, item_id):
        return delete_bom_item(id, item_id)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/bom/<int:id>/delete', methods=['POST'])
    @require_role('production')
    @login_required
    def delete_bom(id):
        bom = BOM.query.get_or_404(id)
        bom = _bom_lock_current(bom)
        if bom is None:
            return api_error('BOM已变化或正在保存，请刷新后重试', 409)
        error = _bom_deletion_error(bom)
        if error:
            return api_error(error)
        try:
            BOMItem.query.filter_by(bom_id=id).delete()
            db.session.delete(bom)
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"数据库操作失败: {e}")
            return jsonify({"status": "error", "msg": "操作失败"}), 500
        return jsonify({'status': 'success'})

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/bom/delete/<int:id>', methods=['POST'])
    @require_role('production')
    @login_required
    def delete_bom_alias(id):
        return delete_bom(id)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/bom/batch_delete', methods=['POST'])
    @require_role('production')
    @login_required
    def batch_delete_bom():
        try:
            ids = list(dict.fromkeys(BomDeleteRequest.model_validate(request.get_json(silent=True)).ids))
        except ValidationError:
            return api_error('请选择有效的BOM编号')
        try:
            _bom_begin_batch_write()
            query = BOM.query.filter(BOM.id.in_(ids)).order_by(BOM.id)
            if db.engine.dialect.name != 'sqlite':
                query = query.with_for_update()
            boms = query.all()
        except Exception:
            db.session.rollback()
            return api_error('BOM正在保存，请稍后重试', 503)
        if len(boms) != len(ids):
            return api_error('部分BOM不存在，请刷新列表')
        for bom in boms:
            error = _bom_deletion_error(bom)
            if error:
                return api_error(error)
        try:
            BOMItem.query.filter(BOMItem.bom_id.in_(ids)).delete(synchronize_session=False)
            BOM.query.filter(BOM.id.in_(ids)).delete(synchronize_session=False)
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"数据库操作失败: {e}")
            return jsonify({"status": "error", "msg": "操作失败"}), 500
        return jsonify({'status': 'success'})

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/bom/<int:id>/calculate_cost', methods=['POST'])
    @require_role('production')
    @login_required
    def calculate_bom_cost(id):
        bom = BOM.query.get_or_404(id)
        bom = _bom_lock_current(bom)
        if bom is None:
            return api_error('BOM已变化或正在保存，请刷新后重试', 409)
        try:
            show_price = price_dimension_enabled()
            total_cost = calculate_bom_cost_value(bom)
            db.session.commit()
            if not show_price:
                return jsonify({'status': 'success', 'msg': '成本已更新'})
            return jsonify({'status': 'success', 'msg': f'成本已更新，总成本：{total_cost:.2f}', 'total_cost': total_cost})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'计算BOM成本失败: {e}')
            return api_error('计算失败，请稍后重试')

    @app.route('/bom/export')
    @login_required
    def export_bom():
        import io
        from openpyxl import Workbook
        from utils import _sanitize_excel_cell
        show_price = price_dimension_enabled()
        wb = Workbook()
        ws = wb.active
        ws.title = 'BOM'
        ws.append(['BOM编号', '产品编码', '产品名称', '版本', '状态', '层级', '物料数', '总成本', '创建时间', '备注'])
        query, _, _, _ = _bom_query_from_args()
        for bom in query.all():
            status_label = '激活' if bom.status == 'active' else ('停用' if bom.status == 'inactive' else (bom.status or ''))
            ws.append([_sanitize_excel_cell(v) for v in [
                bom.bom_no,
                bom.product_code,
                bom.product_name,
                bom.version,
                status_label,
                bom.level or 1,
                len(bom.items or []),
                (bom.total_cost or 0) if show_price else '',
                bom.created_at.strftime('%Y-%m-%d %H:%M') if bom.created_at else '',
                bom.remark or '',
            ]])
        if not show_price:
            ws.delete_cols(8, 1)
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        return send_file(output, download_name='BOM.xlsx', as_attachment=True)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/bom/import', methods=['POST'])
    @require_role('production')
    @login_required
    def import_bom():
        file = request.files.get('file')
        if not file:
            return api_error('请选择要导入的 BOM 文件')
        _ext_ok, _ext_msg = validate_excel_extension(file.filename)
        if not _ext_ok:
            return api_error(_ext_msg)
        # m-03：限制 Excel 上传 ≤ 5MB，避免大文件读入内存导致 OOM/超时
        _size_ok, _size_msg = validate_excel_size(file)
        if not _size_ok:
            return api_error(_size_msg)
        try:
            from openpyxl import load_workbook
            wb = load_workbook(file)
            ws = wb.active
            header_row = [str(cell).strip() if cell else '' for cell in next(ws.iter_rows(min_row=1, max_row=1, values_only=True))]
            col_map = {}
            for idx, header in enumerate(header_row):
                if not header:
                    continue
                if '产品编码' in header or '成品编码' in header or 'product_code' in header.lower():
                    col_map['product_code'] = idx
                elif '产品名称' in header or '成品名称' in header or 'product_name' in header.lower():
                    col_map['product_name'] = idx
                elif '版本' in header or 'version' in header.lower():
                    col_map['version'] = idx
                elif '物料编码' in header or '子件编码' in header or '材料编码' in header or 'material_code' in header.lower():
                    col_map['material_code'] = idx
                elif '物料名称' in header or '子件名称' in header or '材料名称' in header or 'material_name' in header.lower():
                    col_map['material_name'] = idx
                elif '规格' in header or 'spec' in header.lower():
                    col_map['spec'] = idx
                elif '单位' in header or 'unit' in header.lower():
                    col_map['unit'] = idx
                elif '数量' in header or '用量' in header or 'quantity' in header.lower():
                    col_map['quantity'] = idx
                elif '损耗' in header or 'scrap_rate' in header.lower():
                    col_map['scrap_rate'] = idx
                elif '用途' in header or 'usage' in header.lower():
                    col_map['usage'] = idx
                elif '备注' in header or 'remark' in header.lower():
                    col_map['remark'] = idx

            # Backward compatibility for the old three-column BOM import format.
            legacy_header = len(header_row) == 3 and not any(
                key in col_map for key in ('material_code', 'quantity', 'unit'))
            if legacy_header:
                col_map.setdefault('product_code', 0)
                col_map.setdefault('product_name', 1)
                col_map.setdefault('version', 2)

            if 'product_code' not in col_map or 'product_name' not in col_map:
                msg = f'Excel表头缺少必要列（产品编码、产品名称）。检测到的表头：{", ".join(header_row)}'
                return api_error(msg)

            # no-test:reason=BOM 导入的内部取数辅助函数，由 import_bom 路由测试覆盖
            from services.device_import_quantities import import_quantity_error
            problem = import_quantity_error(ws, col_map, '导入')
            if problem:
                return jsonify(status='error', msg=problem), 400
            from services.entry_precision import review_import_decimals
            review = review_import_decimals(ws, col_map)
            if review is not None:
                return review
            def get_val(row, key):
                if key not in col_map:
                    return ''
                idx = col_map[key]
                if idx >= len(row) or row[idx] is None:
                    return ''
                return str(row[idx]).strip()

            # no-test:reason=BOM 导入的内部取数辅助函数，由 import_bom 路由测试覆盖
            def get_num(row, key, default=0):
                value = get_val(row, key)
                if value == '':
                    return default
                try:
                    if key == 'quantity':
                        return float(value)
                    return round_to_2_decimals(value)
                except (ValueError, TypeError):
                    return 0 if key == 'quantity' else default

            _bom_begin_batch_write()
            boms_by_key = {}
            count = 0
            item_count = 0
            skip = 0
            skip_details = []
            warnings = []
            updated_bom_ids = set()
            updated_items = 0
            seen_item_rows = {}

            for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
                product_code = get_val(row, 'product_code')
                product_name = get_val(row, 'product_name')
                version = get_val(row, 'version') or '1.0'
                if not product_code or not product_name:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：产品编码或产品名称为空')
                    continue
                material_code = get_val(row, 'material_code')
                if 'material_code' in col_map and not material_code:
                    skip += 1
                    skip_details.append(f'第{row_idx}行：物料编码为空')
                    continue
                quantity = get_num(row, 'quantity', 1)
                if math.isfinite(quantity):
                    quantity = round_to_2_decimals(quantity)
                material = None
                unit_name = get_val(row, 'unit')
                row_scrap_rate = 0.0
                if material_code:
                    if material_code.strip().lower() == product_code.strip().lower():
                        skip += 1
                        skip_details.append(f'第{row_idx}行：子件 {material_code} 不能引用成品自身')
                        continue
                    try:
                        row_scrap_rate = _parse_bom_scrap_rate(get_val(row, 'scrap_rate'))
                    except ValueError as exc:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：{exc}')
                        continue
                    if not math.isfinite(quantity) or quantity <= 0:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：数量必须为大于0的有效数字')
                        continue
                    material = Material.query.filter_by(code=material_code).first()
                    if not material:
                        material = reuse_material_by_name_spec(
                            material_code, get_val(row, 'material_name'),
                            get_val(row, 'spec'), warnings=warnings)
                    if material and getattr(material, 'status', 'active') == 'inactive':
                        skip += 1
                        skip_details.append(f'第{row_idx}行：物料 {material.code} 已停用，不能添加到 BOM')
                        continue
                    if not unit_name and not (material and material.unit):
                        skip += 1
                        skip_details.append(f'第{row_idx}行：物料 {material_code} 缺少单位')
                        continue
                    if material and material.unit_id and unit_name:
                        unit = Unit.query.filter(db.or_(Unit.name == unit_name, Unit.code == unit_name)).first()
                        if not unit or unit.id != material.unit_id:
                            skip += 1
                            skip_details.append(f'第{row_idx}行：物料 {material_code} 必须使用库存单位，未配置单位换算')
                            continue
                    unit_cost = (material.price or 0) if material else 0
                    if not math.isfinite(unit_cost) or not math.isfinite(quantity * unit_cost):
                        skip += 1
                        skip_details.append(f'第{row_idx}行：物料成本不是有效数字')
                        continue

                bom_key = (product_code, version)
                bom = boms_by_key.get(bom_key)
                if not bom:
                    # Only two are needed to determine whether the update target is unique.
                    target = BOM.query.filter_by(product_code=product_code, version=version)
                    if db.engine.dialect.name != 'sqlite':
                        target = target.order_by(BOM.id).with_for_update()
                    matches = target.limit(2).all()
                    if len(matches) > 1:
                        skip += 1
                        skip_details.append(f'第{row_idx}行：产品 {product_code}/{version} 有多份BOM，无法确定更新目标')
                        continue
                    if matches:
                        bom = matches[0]
                        updated_bom_ids.add(bom.id)
                        warnings.append(f'第{row_idx}行：更新已有BOM {product_code}/{version}，未涉及子件保留')
                        bom.product_name = product_name
                    else:
                        bom = BOM(bom_no=generate_order_no('BOM'), product_code=product_code,
                                  product_name=product_name, version=version, status='active')
                        db.session.add(bom)
                        db.session.flush()
                        count += 1
                    boms_by_key[bom_key] = bom
                if not material_code:
                    continue  # Legacy three-column files intentionally import only headers.
                if not material:
                    material = Material(code=material_code,
                                        name=get_val(row, 'material_name') or material_code,
                                        spec=get_val(row, 'spec'))
                    db.session.add(material)
                    db.session.flush()
                    warnings.append(f'自动创建物料：{material_code}')
                elif get_val(row, 'material_name') and not material.name:
                    material.name = get_val(row, 'material_name')
                if get_val(row, 'spec') and not material.spec:
                    material.spec = get_val(row, 'spec')
                unit = None
                if unit_name:
                    unit = Unit.query.filter_by(name=unit_name).first() or Unit.query.filter_by(code=unit_name).first()
                    if not unit:
                        unit = Unit(code=unit_name, name=unit_name)
                        db.session.add(unit)
                        db.session.flush()
                        warnings.append(f'自动创建单位：{unit_name}')
                if not unit:
                    unit = material.unit
                if not material.unit_id:
                    material.unit_id = unit.id
                key = (bom.id, material.id)
                if key in seen_item_rows:
                    warnings.append(f'第{row_idx}行重复物料 {material.code}，将覆盖第{seen_item_rows[key]}行的用量')
                seen_item_rows[key] = row_idx
                existing_item = BOMItem.query.filter_by(bom_id=bom.id, material_id=material.id).first()
                unit_cost = material.price or 0
                if existing_item:
                    existing_item.quantity = quantity
                    existing_item.unit_id = unit.id
                    existing_item.unit_cost = unit_cost
                    existing_item.total_cost = round_money_product(quantity, unit_cost)
                    existing_item.scrap_rate = row_scrap_rate
                    existing_item.usage = get_val(row, 'usage')
                    existing_item.remark = get_val(row, 'remark')
                    updated_items += 1
                else:
                    db.session.add(BOMItem(bom_id=bom.id, material_id=material.id, quantity=quantity,
                                           unit_id=unit.id, unit_cost=unit_cost,
                                           total_cost=round_money_product(quantity, unit_cost),
                                           scrap_rate=row_scrap_rate,
                                           usage=get_val(row, 'usage'), remark=get_val(row, 'remark')))
                    item_count += 1
            if not boms_by_key:
                db.session.rollback()
                return api_error('没有可导入的有效BOM行；' + '；'.join(skip_details[:20]))
            for bom in boms_by_key.values():
                db.session.flush()
                db.session.expire(bom, ['items'])
                if (bom.status or 'active') == 'active':
                    child_codes = [
                        (getattr(getattr(it, 'material', None), 'code', '') or '').strip()
                        for it in (bom.items or ())
                    ]
                    _check_bom_cycle_for_product(bom.product_code, child_codes, exclude_bom_id=bom.id)
                calculate_bom_cost_value(bom, refresh_unit_cost=False, preserve_recorded_costs=True)
                if not math.isfinite(bom.total_cost):
                    raise ValueError('BOM成本计算超出允许范围，请检查数量和单价')

            try:
                db.session.commit()
            except Exception as e:
                db.session.rollback()
                app.logger.error(f'数据库操作失败: {e}')
                return jsonify({'status': 'error', 'msg': '操作失败'}), 500
            msg = f'BOM导入成功：新增{count}份，更新{len(updated_bom_ids)}份；新增{item_count}条明细，更新{updated_items}条明细'
            if skip:
                msg += f'，跳过 {skip} 行'
            if skip_details:
                warnings.append(f'跳过详情：{"; ".join(skip_details[:20])}')
            resp = {'status': 'success', 'msg': msg, 'count': count, 'item_count': item_count}
            if warnings:
                resp['warnings'] = '；'.join(warnings)
            return jsonify(resp)
        except ValueError as e:
            db.session.rollback()
            return api_error(str(e))
        except BadZipFile:
            db.session.rollback()
            return api_error('文件不是有效的.xlsx表格；旧版.xls请用Excel另存为.xlsx后导入')
        except Exception as e:
            db.session.rollback()
            app.logger.error('BOM导入失败', exc_info=True)
            return api_error('BOM导入失败，请检查表格格式和数据后重试')

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/bom/<int:bom_id>/create_requisition', methods=['POST'])
    @require_role('production', 'warehouse')
    @login_required
    @web_document_command_idempotent
    def create_requisition_from_bom(bom_id):
        from flask_login import current_user
        bom = BOM.query.get_or_404(bom_id)
        bom = _bom_lock_current(bom)
        if bom is None:
            return api_error('BOM已变化或正在保存，请刷新后重试', 409)
        try:
            data = BomDraftRequest.model_validate(request.get_json(silent=True) or {}).model_dump()
        except ValidationError:
            return api_error('领料草稿参数格式不正确')
        if bom.status != 'active':
            return api_error('停用BOM不能生成领料草稿')
        if not bom.items:
            return api_error('BOM没有明细，请先录入并保存')
        sets_val = data.get('sets', 1.0)
        if isinstance(sets_val, bool) or not (sets_val == sets_val) or sets_val <= 0 or sets_val > 100000:
            return api_error('生产套数必须为大于 0 且不超过 100000 的数字')
        warehouse, error = resolve_request_warehouse(data)
        if error:
            return api_error(error if data['warehouse_id'] or data['warehouse'] else '请先配置并启用默认仓库，或在新建工单领料单时选择仓库')
        location = data['location'].strip()
        if location_management_enabled() and not location:
            return api_error('库位管理已启用，请填写库位后生成领料草稿')
        try:
            prepared = _prepare_bom_items([dict(material_id=item.material_id, quantity=item.quantity,
                                                unit_id=item.unit_id, price=item.unit_cost)
                                           for item in bom.items], product_code=bom.product_code)
            # 单层无损耗无需额外读取仓库库存。多层及含损耗时复用齐套试算的整批需求。
            codes = [item['material'].code.strip() for item in prepared]
            if any(item.scrap_rate for item in bom.items) or BOM.query.filter(
                    BOM.status == 'active', db.func.trim(BOM.product_code).in_(codes)).first():
                plan = _ordinary_kit(bom, warehouse, sets_val)
                prepared = _prepare_bom_items([dict(material_id=line['material_id'],
                    quantity=line['required_qty']) for line in plan['items']])
                multiplier = 1
            else:
                multiplier = sets_val
        except ValueError as error:
            return api_error(str(error))
        # 复用 generate_order_no('REQ')，避免原先基于秒级时间戳生成 req_no
        # 在并发或同秒点击时产生重复单号，触发 unique 约束失败
        req_no = generate_order_no('REQ')
        # BUG-2026-08-05-008：BOM 下推工单领料单自动带入默认仓库
        requisition = ProductionRequisition(
            req_no=req_no,
            bom_id=bom_id,
            warehouse=warehouse.name, location=location,
            production_order=str(data.get('production_order') or '').strip()[:50],
            purpose=str(data.get('purpose') or '').strip()[:200],
            picker=str(data.get('picker') or '').strip()[:50],
            remark=(f'按BOM {bom.bom_no} × {sets_val:g} 套生成' if sets_val != 1.0 else ''),
            status='pending',
            operator_id=current_user.id
        )
        try:
            db.session.add(requisition)
            db.session.flush()
            for item in prepared:
                exact = Decimal(str(item['quantity'])) * Decimal(str(multiplier))
                dev_err = device_quantity_error(item['material'], str(exact))
                if dev_err or exact != exact.quantize(Decimal('0.01')):
                    db.session.rollback()
                    return api_error(dev_err or f"物料 {item['material'].code} 按套数计算的用量超过两位小数，请核对", 400)
                qty = float(exact)
                db.session.add(ProductionRequisitionItem(
                    requisition_id=requisition.id, material_id=item['material'].id,
                    quantity=qty, unit_id=item['unit_id']))
            response_payload = {'status': 'success', 'id': requisition.id,
                                'redirect_url': url_for('requisition_detail', id=requisition.id)}
            stage_document_response(response_payload)
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"数据库操作失败: {e}")
            return jsonify({"status": "error", "msg": "操作失败"}), 500
        return jsonify(response_payload)
