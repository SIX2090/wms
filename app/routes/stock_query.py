#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 库存查询（stock_query）域路由。
#
# 批量拆分模式：为避免 endpoint 前缀化导致大量 url_for 引用改动，
# 采用「register_<domain>_routes(app)」直接在 app 上注册路由，endpoint 名保持不变
# （如 stock_query、api_query_search），与 app.py 内原有 url_for 引用完全兼容。
#
# - 模型和公共规则直接从所属模块导入，避免依赖主应用的初始化顺序。
# - 日志统一使用 current_app.logger 替代 app.logger。
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明，会触发 lint 脚本
# strip_py_comments 把多行字符串折叠成一行、导致行号偏移、豁免注释检测失效。
from __future__ import annotations

from flask import jsonify, make_response, render_template, request
from flask_login import current_user, login_required

from core.responses import api_error
from core.settings import inventory_alert_enabled, location_management_enabled
from db import db
from models import LocationInventory, Material, MaterialCategory, Supplier, Unit, Warehouse
from services import stock_query_filters
from services.warehouse_validation import _initial_warehouse_page
from services.report_material_category import report_category_clause
from services.stock_primitives import (
    _alert_status_for, get_active_warehouses, get_all_warehouses_stock_quantities,
    get_default_warehouse, get_warehouse_stock_quantities,
    get_warehouse_stock_quantities_for_materials, resolve_request_warehouse,
)
from utils import normalize_stock_quantity


def get_stock_query_filters(args):
    return stock_query_filters.get_stock_query_filters(args, inventory_alert_enabled=inventory_alert_enabled)


def build_stock_material_query(filters, warehouse_stock_map):
    from models import master_data
    return stock_query_filters.build_stock_material_query(
        filters, warehouse_stock_map, models=master_data,
        alert_status=_alert_status_for, category_clause=report_category_clause,
    )


def register_stock_query_routes(app):
    # BUG-2026-07-29-006: 打印/导出路由 404 显式化
    # 历史审计中发现 /material/print_label、/stock_query/print、/report/print 等 URL 直接访问返回 404，
    # 但经全量 grep 后确认：app/templates/ 中没有任何 href/url_for 引用上述 URL。
    # 显式注册为 404 + 提示，避免误判为程序 bug，同时防止未来重新引入。
    @app.route('/stock_query/print')
    @login_required
    def stock_query_print_not_implemented():
        return api_error('库存查询打印功能未实现', code=404)

    @app.route('/stock_query')
    @login_required
    def stock_query():
        """库存查询"""
        if request.args.get('review') == 'warehouse':
            if current_user.role not in ('admin', 'warehouse'):
                return api_error('仅管理员和仓管可核对历史流水', 403)
            if request.args.getlist('warehouse_id') != ['0']:
                return api_error('请明确选择全部仓库后逐笔核对', 400)
            pending = request.args.get('pending', '0')
            before = request.args.get('before')
            if pending not in ('0', '1') or (before is not None and (
                    not 1 <= len(before) <= 19 or not before.isdecimal() or not 0 < int(before) < 2**63)):
                return api_error('核对范围或翻页参数无效', 400)
            from services.warehouse_review import stock_transaction_warehouse_review
            rows, cursor = stock_transaction_warehouse_review(
                before=int(before) if before else None, pending=pending == '1')
            response = make_response(render_template(
                'stock_warehouse_review.html', rows=rows, cursor=cursor, pending=pending == '1', before=before))
            response.cache_control.no_store = True
            return response

        filters = get_stock_query_filters(request.args)
        sort_by, sort_order = filters['sort'], filters['order']
        # 首次进入可预选默认仓。查询、排序和翻页必须携带已选仓库。
        # P1-5（2026-09-25）：warehouse_id=0 为「全部仓库」哨兵值——逐仓汇总所有启用
        # 仓库，不回退全局 Material.stock。与 /alert 全局口径可能不同（页面上标注口径）。
        raw_wh_id = request.args.get('warehouse_id')
        all_warehouses_mode = (raw_wh_id is not None and raw_wh_id.strip() == '0')
        warehouse_id = request.args.get('warehouse_id', type=int)
        if _initial_warehouse_page(request.args):
            default_wh = get_default_warehouse()
            if default_wh:
                warehouse_id = default_wh.id
        elif not (raw_wh_id or '').strip():
            return api_error('请选择仓库', 400)
        elif not all_warehouses_mode and (
            not raw_wh_id.strip().isdecimal() or not warehouse_id or not 0 < warehouse_id <= 2**63 - 1
        ):
            return api_error('仓库参数无效，请重新选择仓库', 400)
        # AI-WMS-FILTER-003：库存查询分页（默认每页 50 条，per_page 走白名单防滥用）
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 50, type=int)
        if not page or page < 1:
            page = 1
        if per_page not in (20, 50, 100, 200):
            per_page = 50

        materials = []
        location_map = {}
        warehouse_stock_map = {}
        pagination = None
        # BUG-2026-08-16-007：库存按仓库级口径展示，不再用全局 material.stock，
        # 与 api_query_search 的 get_warehouse_stock_quantities 口径保持一致。
        # P1-5：全部仓库模式逐仓汇总，口径同为仓库级②/③，不回退全局 Material.stock。
        warehouse = Warehouse.query.get(warehouse_id) if (warehouse_id and warehouse_id > 0) else None
        # BUG-2026-10-17-015-F02：指定了不存在的 warehouse_id 时旧逻辑静默
        # 回退为空库存表（页面全 0），看起来像"该仓没货"而不是"仓库无效"。
        if not all_warehouses_mode and warehouse_id and warehouse_id > 0 and warehouse is None:
            return api_error('仓库不存在或已删除，请重新选择仓库', 400)
        need_full_stock_map = bool(filters.get('stock_filter') or sort_by == 'stock')
        if need_full_stock_map:
            if all_warehouses_mode:
                warehouse_stock_map = get_all_warehouses_stock_quantities()
            elif warehouse:
                warehouse_stock_map = get_warehouse_stock_quantities(warehouse)
        # AGENTS.md：不指定仓库时不得返回数据（全部仓库=显式指定，允许返回）
        if warehouse_id or all_warehouses_mode:
            query = build_stock_material_query(filters, warehouse_stock_map)
            pagination = db.paginate(query, page=page, per_page=per_page, error_out=False)
            materials = pagination.items
            if not need_full_stock_map and materials:
                page_mids = [material.id for material in materials]
                if all_warehouses_mode:
                    warehouse_stock_map = get_all_warehouses_stock_quantities(material_ids=page_mids)
                elif warehouse:
                    warehouse_stock_map = get_warehouse_stock_quantities_for_materials(warehouse, page_mids)
            # 开启库位管理时，库位行只取当前所选仓库的（BUG-2026-08-16-007），
            # 不再把全仓库库位混入展示；兼容历史 warehouse_id IS NULL 且
            # location == 仓库名的旧行。
            if location_management_enabled() and materials and warehouse:
                material_ids = [material.id for material in materials]
                filters_expr = [LocationInventory.material_id.in_(material_ids)]
                name_clauses = [
                    LocationInventory.warehouse_id == warehouse.id,
                    db.and_(
                        LocationInventory.warehouse_id.is_(None),
                        db.or_(
                            LocationInventory.location == (warehouse.name or '').strip(),
                            LocationInventory.location == (warehouse.code or '').strip(),
                        ),
                    ),
                ]
                filters_expr.append(db.or_(*name_clauses))
                rows = LocationInventory.query.filter(*filters_expr).order_by(
                    LocationInventory.location.asc()
                ).all()
                for row in rows:
                    if not row.quantity:
                        continue
                    location_map.setdefault(row.material_id, []).append(row)
        categories = MaterialCategory.query.order_by(MaterialCategory.code.asc(), MaterialCategory.name.asc()).all()
        filters.update(warehouse_id=0 if all_warehouses_mode else (warehouse_id or ''), per_page=per_page)
        from services.warehouse_review import _warehouse_review_notice
        return render_template('stock_query.html', materials=materials, categories=categories, filters=filters, sort_by=sort_by, sort_order=sort_order, location_map=location_map, warehouse_stock_map=warehouse_stock_map, warehouses=get_active_warehouses(), default_warehouse=get_default_warehouse(),
                                   all_warehouses_mode=all_warehouses_mode,
                                   **_warehouse_review_notice(),
                                   pagination=pagination, page=page, per_page=per_page)

    @app.route('/api/query/search', methods=['POST'])
    @login_required
    def api_query_search():
        """模糊查询物料"""
        from pydantic import ValidationError
        from services.route_inputs import SearchStockInput
        try:
            form = SearchStockInput.model_validate(request.form.to_dict())
        except ValidationError:
            return api_error('物料查询参数格式不正确', 400)
        keyword = form.keyword.strip()
        if not keyword:
            return api_error('请输入搜索关键词')

        # INV-AUDIT-004: retain explicit historical code/name resolution.
        warehouse, wh_error = resolve_request_warehouse(request.form, allow_default=False)
        if wh_error:
            return api_error(wh_error, 400)

        # BUG-2026-09-30-005：R1——原实现 .all() 无 LIMIT 无分页，宽关键词命中
        # 全量物料时单请求返回全部行（基线实测 5000 物料 4.73s / 664KB）。
        # 现按 limit+1 探测式分页：默认 100、上限 500、下限 1，has_more 告知
        # 调用方"仅取前 N 条"，免 COUNT 全表扫描。
        try:
            limit = int(form.limit)
        except (TypeError, ValueError):
            limit = 100
        limit = max(1, min(500, limit))

        keyword_like = f'%{keyword}%'
        materials = Material.query.outerjoin(Supplier, Material.supplier_id == Supplier.id).outerjoin(
            MaterialCategory, Material.category_id == MaterialCategory.id
        ).outerjoin(Unit, Material.unit_id == Unit.id).filter(
            db.or_(
                Material.code.like(keyword_like),
                Material.name.like(keyword_like),
                Material.spec.like(keyword_like),
                Material.purpose.like(keyword_like),
                Supplier.name.like(keyword_like),
                MaterialCategory.name.like(keyword_like),
                Unit.name.like(keyword_like)
            )
        ).order_by(Material.code.asc()).limit(limit + 1).all()

        # limit+1 探测：多取 1 条判断 has_more，响应仍只返回 limit 条
        has_more = len(materials) > limit
        materials = materials[:limit]

        # INV-AUDIT-004：库存按仓库级返回，仅聚合当前命中物料集合避免全仓扫描
        warehouse_stock_map = get_warehouse_stock_quantities_for_materials(
            warehouse, [m.id for m in materials]
        )

        data = []
        for m in materials:
            data.append({
                'id': m.id,
                'code': m.code,
                'name': m.name,
                'spec': m.spec or '',
                'stock': normalize_stock_quantity(warehouse_stock_map.get(m.id) or 0),
                'unit': m.unit.name if m.unit else '',
                'supplier': m.supplier.name if m.supplier else ''
            })

        return jsonify({'status': 'success', 'data': data,
                        'limit': limit, 'has_more': has_more})
