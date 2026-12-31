"""网页与手持端物料查询，保留仓库范围和筛选协议。"""
import re

from flask import jsonify, request
from flask_login import current_user
from sqlalchemy import case
from sqlalchemy.orm import joinedload

from core.auth import get_bearer_user
from core.responses import api_error, api_json_error
from core.settings import location_management_enabled
from db import db
from models import InventoryCheck, InventoryCheckItem, Material
from services.material_label import material_scan_code
from services.material_lookup import material_selectable_filter
from services.stock_primitives import (
    get_warehouse_stock_quantities as _default_get_warehouse_stock_quantities,
    get_warehouse_stock_quantities_for_materials,
)

get_warehouse_stock_quantities = _default_get_warehouse_stock_quantities
from services.warehouse_scope import _warehouse_document_match_clause


# BUG-2026-09-10-002：移动端模糊联想单次返回上限（原魔法数 100 显式化）
MATERIAL_SEARCH_API_LIMIT = 100


def register_material_lookup_routes(
    app, *, web_or_api_required, build_material_locations_map, api_material_payload, validate_inventory_warehouse,
):
    @app.route('/api/material/all', methods=['GET', 'POST'])
    @web_or_api_required
    def material_all_api():
        from pydantic import ValidationError
        from services.lookup_input import MaterialList
        try:
            params = MaterialList.model_validate(request.values.to_dict())
        except ValidationError:
            return api_json_error('物料查询参数无效', 400)
        # 2026-09-25：默认不给停用物料（物料档案停用后不再出现在新建单据的下拉里）。
        # 历史单据需要连停用物料一起显示时显式传 include_inactive=1。
        _sf = material_selectable_filter(
            (params.include_inactive or '').strip() in ('1', 'true', 'yes'))
        _q = Material.query
        if _sf is not None:
            _q = _q.filter(_sf)
        materials = _q.options(joinedload(Material.unit)).order_by(Material.code.asc()).limit(1000).all()
        # BUG-2026-09-10-004：库位分布批量预取——原实现逐物料查 LocationInventory，
        # 1000 条物料即 1000 次库位查询（N+1）；现合并为一次 IN 分组查询。
        _locations_map = (
            build_material_locations_map([m.id for m in materials])
            if location_management_enabled() else None
        )
        return jsonify({
            'status': 'success',
            'success': True,
            'data': [api_material_payload(material, locations_map=_locations_map)
                     for material in materials]
        })

    @app.route('/api/material/search', methods=['GET', 'POST'])
    @web_or_api_required
    def material_search_api():
        from pydantic import ValidationError
        from services.lookup_input import MaterialSearch
        try:
            params = MaterialSearch.model_validate(request.values.to_dict())
        except ValidationError:
            return api_json_error('物料查询参数无效', 400)
        # Native scanners use different query names across released APK builds.
        # Keep the canonical `kw`/`keyword` names and accept the common aliases.
        keyword = (
            params.kw
            or params.keyword
            or params.q
            or params.code
            or ''
        ).strip()
        query = Material.query
        # 2026-09-25：联想接口默认排除停用物料（同上，include_inactive=1 可取全量）
        _sf = material_selectable_filter(
            (params.include_inactive or '').strip() in ('1', 'true', 'yes'))
        if _sf is not None:
            query = query.filter(_sf)
        if keyword:
            matches = [
                Material.code.like(f'%{keyword}%'),
                Material.name.like(f'%{keyword}%'),
                Material.spec.like(f'%{keyword}%'),
                Material.brand.like(f'%{keyword}%'),
            ]
            if hasattr(Material, 'storage_location'):
                matches.append(Material.storage_location.like(f'%{keyword}%'))
            signs = r'[*xX×＊ｘＸ]'
            sides = [side.strip() for side in re.split(signs, keyword, maxsplit=3)]
            if len(sides) in (2, 3) and all(re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', side) for side in sides):
                # Only complete numeric specifications gain alternative spellings. Keep distinct material IDs.
                separator = rf'\s*{signs}\s*'
                parts = [re.escape(side) for side in sides]
                orders = [parts]
                if len(parts) == 3 and parts[0] != parts[-1]:
                    orders.append(parts[::-1])
                ranks = [(Material.code == keyword, 0)]
                for rank, order in enumerate(orders, 1):
                    exact_spec = Material.spec.regexp_match(r'^\s*' + separator.join(order) + r'\s*$')
                    matches.append(exact_spec)
                    ranks.append((exact_spec, rank))
                # Show complete dimensions before ordinary substring hits, even at the result limit.
                query = query.order_by(case(*ranks, else_=len(ranks)))
            query = query.filter(db.or_(*matches))
        # BUG-2026-09-10-002（R1）：模糊联想上限显式化——返回 total 与 truncated，
        # 调用方据此知晓"全部命中 N 条、本次返回前 100 条"，不得把默认上限当全量。
        filtered = query.order_by(Material.code.asc())
        total = query.order_by(None).count()
        materials = filtered.options(joinedload(Material.unit)).limit(MATERIAL_SEARCH_API_LIMIT).all()
        # BUG-2026-09-03-004：支持可选 warehouse（Android 已选仓库时返回该仓库账面库存）
        _wh_obj, _wh_raw = None, (params.warehouse or '').strip()
        if _wh_raw or params.warehouse_id:
            _wh_obj, _wh_err = validate_inventory_warehouse(_wh_raw, params.warehouse_id or None)
            if _wh_err: return api_json_error(_wh_err, 400)
        # BUG-2026-09-10-004（性能）：库存聚合与库位分布各预取一次——原实现每个物料
        # 重复一次全仓聚合 + 一次库位查询（2N 次），命中上限 100 条时高达 200+ 次
        # 查询，手机端搜索明显卡顿。现固定为 1 次聚合 + 1 次库位 IN 查询。
        _per_mat_fn = globals().get('get_warehouse_stock_quantities_for_materials')
        _agg_fn = globals().get('get_warehouse_stock_quantities')
        _use_scoped_agg = (
            callable(_per_mat_fn)
            and _agg_fn is _default_get_warehouse_stock_quantities
        )
        _warehouse_stock_map = (
            (
                _per_mat_fn(_wh_obj, [m.id for m in materials])
                if _use_scoped_agg
                else get_warehouse_stock_quantities(_wh_obj)
            )
            if _wh_obj is not None else None
        )
        # BUG-2026-09-12-005：库位分布必须与上方库存聚合同口径。
        # get_warehouse_stock_quantities 会纳入 warehouse_id 为 NULL 但 location
        # 等于本仓名/编码的历史行，而 build_material_locations_map 默认只做
        # warehouse_id 精确匹配——两者口径分叉会让同一响应出现
        # 「stock=70 但库位明细只列 50」的不一致（实测），作业员按库位找货会
        # 少找 20 件（R2 第 2、3 条）。故带仓上下文时传入 legacy_location_names。
        _legacy_loc_names = None
        if _wh_obj is not None:
            _legacy_loc_names = [_wh_obj.name] + (
                [_wh_obj.code] if (_wh_obj.code or '').strip()
                and _wh_obj.code != _wh_obj.name else []
            )
        _locations_map = (
            build_material_locations_map([m.id for m in materials], wh_obj=_wh_obj,
                                         legacy_location_names=_legacy_loc_names)
            if location_management_enabled() else None
        )
        rows = [api_material_payload(
            material, warehouse=_wh_obj, warehouse_stock_map=_warehouse_stock_map, locations_map=_locations_map,
        ) for material in materials]
        if params.quantity_only == '1':
            for row in rows:
                row.pop('price', None)
        return jsonify({
            'status': 'success',
            'success': True,
            'total': total,
            'truncated': total > len(materials),
            'data': rows,
        })

    @app.route('/api/material/info', methods=['GET', 'POST'])
    @web_or_api_required
    def material_info_api():
        from pydantic import ValidationError
        from services.lookup_input import MaterialInfo
        try:
            params = MaterialInfo.model_validate(request.values.to_dict())
        except ValidationError:
            return api_json_error('物料查询参数无效', 400)
        code = material_scan_code(params.code)
        material_id = int(params.id) if params.id else None

        material = None
        if code:
            material = Material.query.filter_by(code=code).first()
        elif material_id:
            material = db.session.get(Material, material_id)

        # 只有查库存允许解析外盒码，盘点、开单和按 ID 查询保留原有编码语义。
        scan = params.stock_barcode == '1' and code and not params.check_id and not material_id
        if not material and not scan:
            return api_error('物料不存在')

        # BUG-2026-09-03-004：支持可选 warehouse（Android 已选仓库时返回该仓库账面库存）
        _wh_obj, _wh_raw = None, (params.warehouse or '').strip()
        if _wh_raw:
            _wh_obj, _wh_err = validate_inventory_warehouse(_wh_raw)
            if _wh_err: return api_json_error(_wh_err, 400)
        note = ''
        if not material:
            if not _wh_obj:
                return api_json_error('请选择仓库', 400)
            from services.enrollment_lookup import resolve_schneider_barcode
            material, note = resolve_schneider_barcode(code)
            if not material:
                return api_json_error(note or '物料不存在', 404)
        data = api_material_payload(material, warehouse=_wh_obj)
        if note:
            data['barcode_note'] = note
        check_id = int(params.check_id) if params.check_id else None
        if check_id and _wh_obj is not None:
            actor = current_user if current_user.is_authenticated else get_bearer_user()
            if actor and actor.role in ('warehouse', 'admin'):
                data['existing_check_line'] = db.session.query(InventoryCheckItem.id).join(InventoryCheck).filter(
                    InventoryCheck.id == check_id, InventoryCheck.status == 'pending',
                    _warehouse_document_match_clause(InventoryCheck.warehouse, _wh_obj),
                    InventoryCheckItem.material_id == material.id,
                ).first() is not None
        return jsonify({
            'status': 'success',
            'success': True,
            'data': data
        })
