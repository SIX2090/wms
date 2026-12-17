"""分享单据生成与下载。主程序仅注入尚未下沉到服务层的依赖。"""

from flask import jsonify, send_file
from flask_login import login_required
from sqlalchemy.orm import joinedload, selectinload

from models import InOrder, InOrderItem, Material, OutOrder, OutOrderItem
from utils import require_role


def register_document_share_routes(app, *,
        _build_order_share_image, _build_order_share_pdf, _load_share_order,
):
    @app.route('/api/share_pdf/<module_key>/<int:id>')
    @login_required
    @require_role('warehouse', 'finance', 'purchase', 'production', 'sales')
    def share_order_pdf(module_key, id):
        if module_key == 'in_order':
            order = InOrder.query.options(
                joinedload(InOrder.supplier),
                joinedload(InOrder.operator),
                selectinload(InOrder.items).joinedload(InOrderItem.material).joinedload(Material.unit)
            ).get_or_404(id)
        elif module_key == 'out_order':
            order = OutOrder.query.options(
                joinedload(OutOrder.department),
                joinedload(OutOrder.operator),
                selectinload(OutOrder.items).joinedload(OutOrderItem.material).joinedload(Material.unit)
            ).get_or_404(id)
        else:
            return jsonify({'status': 'error', 'msg': '当前单据暂未支持PDF分享'}), 404

        output, filename = _build_order_share_pdf(order, module_key)
        return send_file(output, mimetype='application/pdf', as_attachment=True, download_name=filename)

    @app.route('/api/share_image/<module_key>/<int:id>')
    @login_required
    @require_role('warehouse', 'finance', 'purchase', 'production', 'sales')
    def share_order_image(module_key, id):
        if module_key not in {'in_order', 'out_order'}:
            return jsonify({'status': 'error', 'msg': '当前单据暂未支持图片分享'}), 404
        order = _load_share_order(module_key, id)
        output, filename = _build_order_share_image(order, module_key)
        return send_file(output, mimetype='image/png', as_attachment=True, download_name=filename)
