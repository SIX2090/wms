"""单据上一张、下一张与列表导航，沿用各单据的历史业务类型口径。"""
from flask import jsonify, request
from flask_login import login_required

from core.responses import api_error
from db import db
from models import AdjustmentOrder


def register_document_navigation_routes(
    app, *, modules, serialize_item, matches, legacy_scan_type,
):
    @app.route('/api/document_navigation/<module_key>')
    @login_required
    def api_document_navigation(module_key):
        config = modules.get(module_key)
        if not config:
            return jsonify({'status': 'error', 'msg': '暂不支持该单据导航'}), 404

        current_id = request.args.get('current_id', type=int)
        keyword = (request.args.get('q') or '').strip().lower()
        model = config['model']
        query = model.query
        if module_key == 'adjustment':
            query = query.filter(AdjustmentOrder.status.is_distinct_from('deleted'))
        if module_key in ('in_order', 'out_order'):
            current = db.session.get(model, current_id) if current_id else None
            business_type = ((current.business_type or ('采购入库' if module_key == 'in_order' else '领料单'))
                             if current else (request.args.get('business_type') or '').strip())
            allowed_types = (('采购入库', '产品入库', '其他入库', '销售退货入库')
                             if module_key == 'in_order' else ('领料单', '销售出库', '其他出库', '采购退货出库'))
            if module_key == 'out_order' and business_type in ('生产出库', legacy_scan_type):
                business_type = '领料单'
            if business_type and business_type not in allowed_types:
                return api_error('单据业务类型不正确', 400)
            if business_type:
                if business_type == ('采购入库' if module_key == 'in_order' else '领料单'):
                    legacy_types = [business_type, '']
                    if module_key == 'out_order':
                        legacy_types.extend(['生产出库', legacy_scan_type])
                    query = query.filter(db.or_(model.business_type.in_(legacy_types), model.business_type.is_(None)))
                else:
                    query = query.filter(model.business_type == business_type)
        items = query.order_by(model.id.asc()).all()
        rows = []
        for item in items:
            row = serialize_item(item, config)
            if matches(item, row, config, keyword):
                rows.append(row)

        ids = [row['id'] for row in rows]
        current_index = ids.index(current_id) if current_id in ids else -1
        return jsonify({
            'status': 'success',
            'current_id': current_id if current_index >= 0 else None,
            'first_id': ids[0] if ids else None,
            'prev_id': ids[current_index - 1] if current_index > 0 else None,
            'next_id': ids[current_index + 1] if 0 <= current_index < len(ids) - 1 else None,
            'last_id': ids[-1] if ids else None,
            'list': rows[:80],
            'total': len(rows),
        })
