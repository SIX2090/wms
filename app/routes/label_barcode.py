# 标签模板收口重定向 + 条码 + 二维码（barcode + qrcode）域路由：register-on-app 模式，
# endpoint 名与 app.py 原实现一致。
#
# 全站打印模板已统一收口至「Excel 打印模板中心」（/print_templates）：
# - 旧版 /label_template* 页面入口统一 302 重定向到 Excel 打印模板中心（标签分类）；
# - 旧版 /label_template/<id>/print 带 ids 参数时直接重定向到 /label/batch_print；
# - 旧版写操作与旧 JSON API 返回 410 Gone，指引迁移至 Excel 打印模板中心；
# - /barcode/generate、/api/barcode/<code、/api/qrcode/<data> 图像接口完整保留。
from flask import jsonify, redirect, request, url_for
from flask_login import login_required

from utils import require_role

_LABEL_EXCEL_CENTER_URL = '/print_templates?target_type=label&target_code=material_label'
_RETIRED_LABEL_DESIGNER_MSG = '旧版标签模板设计器已下线，请前往「Excel打印模板中心」管理物料标签模板'


def _parse_label_layout(raw):
    """兼容旧辅助函数签名：把 JSON/对象归一化为 dict。"""
    import json

    if raw is None:
        return {}
    if isinstance(raw, (dict, list)):
        data = raw
    else:
        text = str(raw).strip()
        if not text:
            return {}
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise ValueError('布局数据不是合法 JSON') from exc
    if isinstance(data, list):
        data = {'cells': data}
    if not isinstance(data, dict):
        raise ValueError('布局数据必须为对象')
    return data


def _retired_designer_response():
    return jsonify({
        'status': 'error',
        'msg': _RETIRED_LABEL_DESIGNER_MSG,
        'redirect': _LABEL_EXCEL_CENTER_URL,
    }), 410


# no-test:reason=路由注册辅助函数，能力由 label_barcode_* 各路由测试覆盖
def register_label_barcode_routes(app):
    @app.route('/label_template')
    @login_required
    def label_template_list():
        return redirect(_LABEL_EXCEL_CENTER_URL)

    # pydantic:reason=已下线旧路由收口返回 410，不写入数据库
    @app.route('/label_template/add', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def add_label_template():
        return _retired_designer_response()

    @app.route('/label_template/<int:id>')
    @require_role('admin', 'warehouse')
    @login_required
    def label_template_detail(id):
        return redirect(_LABEL_EXCEL_CENTER_URL)

    # pydantic:reason=已下线旧路由收口返回 410，不写入数据库
    @app.route('/label_template/<int:id>/delete', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def delete_label_template(id):
        return _retired_designer_response()

    # pydantic:reason=已下线旧路由收口返回 410，不写入数据库
    @app.route('/label_template/<int:id>/save_layout', methods=['POST'])
    @require_role('admin', 'warehouse')
    @login_required
    def save_label_template_layout(id):
        return _retired_designer_response()

    @app.route('/label_template/<int:id>/preview')
    @login_required
    def preview_label_template(id):
        return redirect(_LABEL_EXCEL_CENTER_URL)

    @app.route('/label_template/<int:id>/print')
    @require_role('admin', 'warehouse')
    @login_required
    def print_labels(id):
        ids = [i.strip() for i in (request.args.get('ids') or '').split(',') if i.strip().isdigit()]
        if ids:
            scope = {key: request.args.getlist(key) for key in ('warehouse_id', 'warehouse') if key in request.args}
            return redirect(url_for('print_batch_labels', ids=','.join(ids), **scope))
        return redirect(_LABEL_EXCEL_CENTER_URL)

    # pydantic:reason=已下线旧路由收口返回 410，不写入数据库
    @app.route('/label_template/<int:id>/set_default', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def set_default_template(id):
        return _retired_designer_response()

    @app.route('/label_template/api/list')
    @login_required
    def api_label_template_list():
        return _retired_designer_response()

    @app.route('/label_template/api/<int:id>/detail')
    @login_required
    def api_label_template_detail(id):
        return _retired_designer_response()

    @app.route('/barcode/generate')
    @login_required
    def generate_barcode():
        from app import api_error, io, request, send_file
        code = request.args.get('code', '')
        if not code:
            return api_error('缺少条码内容')
        from reportlab.graphics.barcode import createBarcodeDrawing
        from reportlab.graphics import renderPDF

        drawing = createBarcodeDrawing(
            'Code128',
            value=code,
            barHeight=36,
            barWidth=1.0,
            humanReadable=True,
        )
        output = io.BytesIO(renderPDF.drawToString(drawing))
        output.seek(0)
        return send_file(output, mimetype='application/pdf', download_name=f'{code}.pdf')

    @app.route('/api/barcode/<path:code>')
    @login_required
    def api_barcode_image(code):
        """生成条码图片（PNG格式）"""
        from app import io, jsonify, send_file
        if not code:
            return jsonify({'status': 'error', 'msg': '缺少条码内容'}), 400
        try:
            import barcode
            from barcode.writer import ImageWriter

            Code128 = barcode.get_barcode_class('code128')
            code128 = Code128(code, writer=ImageWriter())
            output = io.BytesIO()
            # BUG-2026-08-22-001：600 DPI 高分辨率输出，避免浏览器/打印机
            # 把低分辨率 PNG 放大到毫米级尺寸时产生模糊灰边
            code128.write(output, {'module_width': 0.33, 'module_height': 15.0, 'font_size': 10, 'text_distance': 5, 'quiet_zone': 2, 'dpi': 600})
            output.seek(0)
            return send_file(output, mimetype='image/png')
        except Exception as e:
            app.logger.error(f'生成条码失败: {e}')
            return jsonify({'status': 'error', 'msg': '生成条码失败'}), 500

    def _restore_url_scheme_slashes(value):
        text = value or ''
        if text.startswith('https:/') and not text.startswith('https://'):
            return 'https://' + text[len('https:/'):]
        if text.startswith('http:/') and not text.startswith('http://'):
            return 'http://' + text[len('http:/'):]
        return text

    @app.route('/api/qrcode/<path:data>')
    @login_required
    def api_qrcode_image(data):
        """生成二维码图片（PNG格式）
        
        支持查询参数：
        - size: 图片尺寸（像素，默认 200）
        - error_correction: 纠错级别 L/M/Q/H（默认 M）
        - border: 边框宽度（模块数，默认 1）
        """
        from app import io, jsonify, request, send_file
        data = _restore_url_scheme_slashes(data)
        if not data:
            return jsonify({'status': 'error', 'msg': '缺少二维码内容'}), 400
        try:
            import qrcode

            # 解析参数
            size = request.args.get('size', '200')
            try:
                size = max(100, min(600, int(size)))
            except (ValueError, TypeError):
                size = 200

            ec_level = request.args.get('error_correction', 'M').upper()
            ec_map = {'L': qrcode.constants.ERROR_CORRECT_L,
                      'M': qrcode.constants.ERROR_CORRECT_M,
                      'Q': qrcode.constants.ERROR_CORRECT_Q,
                      'H': qrcode.constants.ERROR_CORRECT_H}
            error_correction = ec_map.get(ec_level, qrcode.constants.ERROR_CORRECT_M)

            border = request.args.get('border', '1')
            try:
                border = max(0, min(4, int(border)))
            except (ValueError, TypeError):
                border = 1

            # 自动适配版本（fit=True 根据数据长度自动选择）
            qr = qrcode.QRCode(version=None, box_size=10, border=border, error_correction=error_correction)
            qr.add_data(data)
            qr.make(fit=True)
            # BUG-2026-08-22-001：二维码禁止 LANCZOS 重采样（灰边导致打印模糊），
            # 改用整数 box_size 让输出尺寸恰好是模块数的整数倍，边缘 100% 锐利
            total_modules = qr.modules_count + border * 2
            qr.box_size = max(4, -(-size // total_modules))  # 向上取整，不小于请求尺寸
            img = qr.make_image(fill_color='black', back_color='white')
            output = io.BytesIO()
            img.save(output, format='PNG')
            output.seek(0)
            return send_file(output, mimetype='image/png')
        except Exception as e:
            app.logger.error(f'生成二维码失败: {e}')
            return jsonify({'status': 'error', 'msg': '生成二维码失败'}), 500
