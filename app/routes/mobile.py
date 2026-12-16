# 手机端扫码（mobile）域路由：register-on-app 模式，endpoint 名与 app.py 原实现一致。
# 共享辅助函数（add_stock / deduct_stock / _create_adjustment_drafts_from_check_scan 等）仍留在 app.py，
# 各路由函数内部延迟导入，避免模块加载期循环导入。
import os
import threading
import time
from collections import defaultdict

from flask_login import login_required
from sqlalchemy.exc import OperationalError

from utils import sync_material_primary_image
from utils import round_money_product
from services.material_label import material_scan_code
from services.web_document_idempotency import mobile_document_idempotent, stage_document_response

# A2白名单：@_web_or_api_required / @_web_or_api_role_required 会在 lint_wms_rules.py KNOWN_DECORATOR_HINTS 注册

# 物料档案：每个物料最多归档 5 张图片（移动端上传数量上限）
MAX_MATERIAL_IMAGES = 5

# F2.6 / S7：APK 下载重定向白名单。
# 允许三类目标：① 同源 host；② GitHub 发布域（release 直链）；③ 私网/回环地址
# （内网文件服务器分发 APK 是合法且主要的方式）。其余公网第三方域一律拒绝，
# 防止 WMS 被诱导跳转到钓鱼站（开放重定向）。
_APK_REDIRECT_ALLOWED_HOSTS = frozenset({
    'gd2026.top', 'www.gd2026.top',
    'github.com', 'www.github.com', 'codeload.github.com',
    'objects.githubusercontent.com', 'github-releases.githubusercontent.com',
    'release-assets.githubusercontent.com', 'raw.githubusercontent.com',
})

OFFICIAL_ANDROID_APK_URL = 'https://gd2026.top/mobile/app'
OFFICIAL_ANDROID_QR_LANDING_URL = 'https://gd2026.top/mobile/app/get'


def _is_private_or_loopback_host(host):
    """host 是否为私网/回环/链路本地地址（内网分发 APK 的合法场景）。"""
    import ipaddress
    h = (host or '').strip().lower()
    if h == 'localhost':
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    return bool(ip.is_private or ip.is_loopback or ip.is_link_local)


def _apk_redirect_allowed(url, request_host):
    """F2.6/S7：校验 APK 重定向目标是否在允许范围内。"""
    from urllib.parse import urlparse
    try:
        parsed = urlparse((url or '').strip())
    except Exception:  # noqa: BLE001
        return False
    if parsed.scheme not in ('http', 'https'):
        return False
    host = (parsed.hostname or '').strip().lower()
    if not host:
        return False
    req_host = (request_host or '').split(':')[0].strip().lower()
    if req_host and host == req_host:
        return True
    if host in _APK_REDIRECT_ALLOWED_HOSTS:
        return True
    return _is_private_or_loopback_host(host)


def _resolve_app_download_qr_url(request_host=''):
    """优先使用自定义内网分发地址；默认返回微信友好的官方扫码落地页。"""
    configured = (os.environ.get('WMS_ANDROID_APK_URL') or '').strip()
    if configured and _apk_redirect_allowed(configured, request_host):
        if configured.rstrip('/') != OFFICIAL_ANDROID_APK_URL:
            return configured
    return OFFICIAL_ANDROID_QR_LANDING_URL


def _read_local_mirror_version_label():
    """只读读取本机官网镜像当前稳定版本信息（缺失或不可读时返回空串）。"""
    import json
    from pathlib import Path
    mirror_dir = Path(r'C:\nginx\wms-mobile-stable\updates')
    pointer = mirror_dir / 'channel.json'
    try:
        if not pointer.is_file():
            return ''
        channel = json.loads(pointer.read_text(encoding='utf-8'))
        if not isinstance(channel, dict):
            return ''
        tag = channel.get('tag', '')
        import re
        if not isinstance(tag, str) or not re.fullmatch(r'android-mobile-stable-v[1-9][0-9]*-[0-9a-f]{40}', tag):
            return ''
        meta_file = mirror_dir / tag / 'update.json'
        if not meta_file.is_file():
            return ''
        meta = json.loads(meta_file.read_text(encoding='utf-8'))
        if not isinstance(meta, dict):
            return ''
        version_name = meta.get('versionName')
        if not isinstance(version_name, str):
            return ''
        version_name = version_name.strip()
        version_code = meta.get('versionCode')
        if version_name and type(version_code) is int and version_code > 0:
            return f'v{version_name}（build {version_code}）'
        return version_name
    except (OSError, UnicodeError, json.JSONDecodeError):
        return ''


def _render_qr_data_uri(content):
    """使用整数模块渲染高清 PNG 二维码 Data URI，不依赖外网或二次请求。"""
    import base64
    import io
    text = (content or '').strip()
    if not text:
        return None
    try:
        import qrcode
        qr = qrcode.QRCode(
            version=None,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=10,
            border=2,
        )
        qr.add_data(text)
        qr.make(fit=True)
        total_modules = qr.modules_count + 4
        qr.box_size = max(5, -(-280 // total_modules))
        img = qr.make_image(fill_color='#0f172a', back_color='white')
        buf = io.BytesIO()
        img.save(buf, format='PNG')
        encoded = base64.b64encode(buf.getvalue()).decode('ascii')
        return f'data:image/png;base64,{encoded}'
    except Exception:  # noqa: BLE001
        return None


def _web_or_api_required(f):
    """Accept a web session or a mobile Bearer token; lazily resolve app deps
    to avoid import-order issues (register_mobile_routes runs before the
    app.py auth decorators are defined)."""
    from functools import wraps
    from flask import jsonify, request
    from flask_login import current_user

    # no-test:reason=装饰器包装函数，由 endpoint 测试覆盖
    @wraps(f)
    def decorated_function(*args, **kwargs):
        from app import get_bearer_user
        if current_user.is_authenticated:
            from session_csrf import validate_session_write
            error = validate_session_write()
            if error is not None:
                return error
            return f(*args, **kwargs)
        if get_bearer_user():
            return f(*args, **kwargs)
        return jsonify({'status': 'error', 'success': False, 'msg': '未登录或 Bearer Token 无效'}), 401
    return decorated_function


def _web_or_api_role_required(*roles):
    """Accept a web session or a mobile Bearer token AND require one of the
    given business roles. Mirrors app.web_or_api_role_required but resolves
    get_bearer_user lazily (register_mobile_routes runs before the app.py
    auth decorators are defined). Used to keep mobile write endpoints (e.g.
    material image upload/delete) consistent with their web-side role gates."""
    from functools import wraps
    allowed = set(roles or ())

    # no-test:reason=装饰器工厂，由 endpoint 测试覆盖
    def decorator(f):
        @wraps(f)  # no-test:reason=装饰器包装函数，由 endpoint 测试覆盖
        def decorated_function(*args, **kwargs):
            from flask import jsonify
            from flask_login import current_user
            from app import get_bearer_user
            user = current_user if current_user.is_authenticated else get_bearer_user()
            if user is None:
                return jsonify({'status': 'error', 'success': False, 'msg': '未登录或 Bearer Token 无效'}), 401
            if user.role != 'admin' and user.role not in allowed:
                return jsonify({'status': 'error', 'success': False, 'msg': '当前账号没有权限执行该操作'}), 403
            from session_csrf import validate_session_write
            error = validate_session_write()
            if error is not None:
                return error
            return f(*args, **kwargs)
        return decorated_function
    return decorator


# 识图速率限制：AI 识图耗时且昂贵，限制每个用户每分钟最多调用 N 次，
# 防止耗尽大模型 API 配额或导致服务超时。
_RECOGNIZE_RATE_LIMIT = 5
_RECOGNIZE_WINDOW = 60
_recognize_hits = defaultdict(list)
_recognize_lock = threading.Lock()

# BUG-2026-09-14-035：手机端物料档案「浏览全部」安全上限。物料主数据量可控，
# 空关键字返回全部；此上限仅防极端大目录拖垮响应，超限时响应带 truncated 标记与真实 total。
_MATERIAL_ARCHIVE_BROWSE_MAX = 5000


def _recognize_rate_limited(key):
    """记录一次识图调用并检查限流。超限返回需等待秒数（int），否则返回 None。"""
    now = time.time()
    with _recognize_lock:
        stamps = [t for t in _recognize_hits.get(key, []) if now - t < _RECOGNIZE_WINDOW]
        if len(stamps) >= _RECOGNIZE_RATE_LIMIT:
            _recognize_hits[key] = stamps
            return int(_RECOGNIZE_WINDOW - (now - stamps[0]))
        stamps.append(now)
        _recognize_hits[key] = stamps
        return None


# no-test:reason=从 app.py 原样迁移的辅助函数，能力由 mobile_* 各路由测试覆盖
def mobile_material_payload(material, warehouse=None):
    from app import price_dimension_enabled
    from app import (
        LocationInventory,
        db,
        get_warehouse_stock_quantities,
        location_management_enabled,
        normalize_stock_quantity,
        round_to_2_decimals,
        validate_inventory_warehouse,
    )
    # BUG-2026-09-03-002：展示口径支持仓库上下文——手机盘点/查询/扫码结果
    # 展示的"系统库存"应为所选仓库的账面库存，而非全局 Material.stock。
    # 调用方在已选仓库时传入 warehouse（Warehouse 对象或仓库名/编码字符串）；
    # 未传入（未选仓库的查询/识物场景）维持全局库存展示，向后兼容。
    wh_obj = warehouse
    if wh_obj is not None and not hasattr(wh_obj, 'name'):
        wh_obj, _wh_err = validate_inventory_warehouse(str(wh_obj or '').strip() or None)
    if wh_obj is not None:
        stock = normalize_stock_quantity(get_warehouse_stock_quantities(wh_obj).get(material.id) or 0)
    else:
        stock = normalize_stock_quantity(material.stock or 0)

    locations = []
    if location_management_enabled():
        query = LocationInventory.query.filter_by(material_id=material.id)
        if wh_obj is not None:
            # 库位列表只展示当前仓库（含历史 NULL warehouse_id、location 为仓库名/编码的兼容行）
            loc_names = [wh_obj.name] + ([wh_obj.code] if (wh_obj.code or '').strip() and wh_obj.code != wh_obj.name else [])
            query = query.filter(db.or_(
                LocationInventory.warehouse_id == wh_obj.id,
                db.and_(LocationInventory.warehouse_id.is_(None), LocationInventory.location.in_(loc_names)),
            ))
        rows = query.order_by(LocationInventory.location.asc()).all()
        locations = [
            {
                'location': row.location,
                'quantity': normalize_stock_quantity(row.quantity or 0),
            }
            for row in rows
            if normalize_stock_quantity(row.quantity or 0) != 0
        ]

    return {
        'id': material.id,
        'code': material.code or '',
        'name': material.name or '',
        'brand': material.brand or '',
        'spec': material.spec or '',
        'storage_location': getattr(material, 'storage_location', None) or '',
        'unit': material.unit.name if material.unit else '',
        'category': material.category.name if material.category else '',
        'supplier': material.supplier.name if material.supplier else '',
        'stock': stock,
        **({'price': round_to_2_decimals(material.price or 0)} if price_dimension_enabled() else {}),
        'locations': locations,
    }


def _match_material_by_description(description, query):
    """图形/外观识别回退匹配：用外观描述中的型号字母数字或关键词匹配物料库。

    当图片里没有清晰可读的文字（纯外观/图形/logo）时，视觉模型会输出一段
    description（如"深沟球轴承 6204 金属 银色"）。本函数优先从描述中抽取
    强标识的字母数字型号（如 6204、M8、SKF），再退化为整段描述关键词匹配
    Material 的 code/spec/name 字段。返回匹配到的 Material 列表（最多 5 条）。
    query 为已带 joinedload 的 Material 查询基座，需用 db.or_ 构造新查询。
    """
    from app import Material, db
    description = (description or '').strip()
    if not description:
        return []

    def _search(term):
        if len(term) < 2:
            return []
        search = f'%{term}%'
        return query.filter(
            db.or_(
                Material.code.like(search),
                Material.spec.like(search),
                Material.name.like(search),
            )
        ).limit(5).all()

    # 优先抽取字母数字型号（轴承 6204、螺纹 M8、品牌 SKF6204 等），强标识
    import re
    tokens = re.findall(r'[A-Za-z0-9][A-Za-z0-9.\-]*', description)
    for token in tokens:
        token = token.strip()
        if len(token) < 2:
            continue
        found = _search(token)
        if found:
            return found

    # 退化为中文外观描述匹配：物料名/规格作为外观描述的子串即命中。
    # 中文描述通常是一整段（如"红色塑料外壳继电器"），而物料名是其中的短片段（"继电器"），
    # 故用反向子串匹配（description LIKE '%'||name||'%'）。
    # 空名称/规格会让 LIKE '%%' 命中全部物料；用 length 排除空值，不写成字段比较，
    # 避免与物料判重口径（find_material_by_name_spec_brand）的 AST 防腐门禁混淆。
    from sqlalchemy import and_, func, literal
    return query.filter(db.or_(
        and_(func.length(Material.name) > 0, literal(description).like('%' + Material.name + '%')),
        and_(func.length(Material.spec) > 0, literal(description).like('%' + Material.spec + '%')),
    )).limit(5).all()


# no-test:reason=从 app.py 原样迁移的辅助函数，能力由 mobile_* 各路由测试覆盖
def find_mobile_material(keyword):
    from app import Material, db, joinedload
    keyword = material_scan_code(keyword)
    if not keyword:
        return None, []

    query_options = (
        joinedload(Material.unit),
        joinedload(Material.category),
        joinedload(Material.supplier),
    )
    exact = Material.query.options(*query_options).filter_by(code=keyword).first()
    if exact:
        return exact, []

    like = f'%{keyword}%'
    matches = (
        Material.query.options(*query_options)
        .filter(db.or_(
            Material.code.like(like),
            Material.name.like(like),
            Material.spec.like(like),
        ))
        .order_by(Material.code.asc(), Material.id.asc())
        .limit(10)
        .all()
    )
    if len(matches) == 1:
        return matches[0], []
    return None, matches


# no-test:reason=路由注册辅助函数，能力由 mobile_* 各路由测试覆盖
def register_mobile_routes(app):
    @app.route('/mobile')
    @app.route('/mobile/')
    @login_required
    def mobile_home():
        """Mobile web entry; existing business endpoints retain their authorization."""
        from flask import render_template
        return render_template('mobile_home.html')

    @app.route('/mobile/me')
    @login_required
    def mobile_profile():
        """Show the current web account without generating credentials or changing state."""
        from flask import render_template
        return render_template('mobile_profile.html')

    @app.route('/mobile/material')
    @login_required
    def mobile_material_detail():
        from flask import abort, render_template, request
        from app import Material, Warehouse, get_default_warehouse, validate_inventory_warehouse
        code = (request.args.get('code') or '').strip()
        material = Material.query.filter_by(code=code).first_or_404()
        warehouses = Warehouse.query.filter_by(status='active').order_by(Warehouse.code).all()
        raw = (request.args.get('warehouse') or '').strip()
        warehouse = get_default_warehouse()
        if raw:
            warehouse, error = validate_inventory_warehouse(raw)
            if error:
                abort(400, description=error)
        images = _safe_material_image_list(material.id)
        return render_template('mobile_material_detail.html', material=material, images=images,
                               warehouses=warehouses, warehouse=warehouse,
                               stock=mobile_material_payload(material, warehouse=warehouse)['stock'] if warehouse else None)

    # 启动自检：语音指令（/mobile/api/asr）优先依赖腾讯云 ASR 密钥环境变量；
    # 缺失时自动回退 TokenHub 同步 ASR（复用 LLM 网关 API Key），
    # 两者都没有才告警不可用（FEATURE-2026-10-08-ASR）。
    if not os.environ.get('TENCENTCLOUD_SECRET_ID', '').strip() \
            or not os.environ.get('TENCENTCLOUD_SECRET_KEY', '').strip():
        app.logger.warning(
            '腾讯云 ASR 密钥未配置（TENCENTCLOUD_SECRET_ID / TENCENTCLOUD_SECRET_KEY），'
            '语音指令将回退 TokenHub 同步 ASR（wand-asr-v1）；'
            '若大模型 API Key 也未配置，手机 App 语音识别将不可用'
        )

    @app.route('/mobile/app')
    def mobile_app_download():
        from app import ANDROID_APK_PATHS, os, send_file, render_template, redirect
        # BUG-2026-08-27-008：此前 APK 文件不在仓库（git 从未提交二进制）、CI 只构建
        # debug 上传 artifact 不落部署机，两个候选路径永远不存在 → abort(404)，
        # 用户点"下载扫码APP"看到裸 404 页，即"下载地址不正确"。
        # 修复为三级兜底：
        # 1. 管理员配置 WMS_ANDROID_APK_URL（内网文件服务器/GitHub Releases）→ 302 跳转；
        apk_url = (os.environ.get('WMS_ANDROID_APK_URL') or '').strip()
        if apk_url:
            from flask import request as _request
            if _apk_redirect_allowed(apk_url, _request.host):
                return redirect(apk_url)
            # F2.6/S7：非白名单目标拒绝重定向（防开放重定向），落回本地文件/说明页。
            app.logger.warning(
                'F2.6：WMS_ANDROID_APK_URL 指向非白名单域，拒绝重定向：%s', apk_url
            )
        # 2. 本地 APK 文件（仓库根 app-release.apk 或构建输出）→ 直接发送；
        apk_path = next((path for path in ANDROID_APK_PATHS if os.path.isfile(path)), None)
        if apk_path:
            return send_file(
                apk_path,
                mimetype='application/vnd.android.package-archive',
                as_attachment=True,
                download_name='wms-mobile-scan.apk'
            )
        # 3. 均无 → 友好说明页（200），含网页版扫码入口与管理员部署指引，不再裸 404。
        return render_template('mobile_app_download_fallback.html'), 200

    @app.route('/mobile/app/download')
    @login_required
    def mobile_app_download_page():
        from app import render_template, request, url_for
        download_url = _resolve_app_download_qr_url(request.host)
        return render_template(
            'mobile_app_download.html',
            download_url=download_url,
            qr_data_uri=_render_qr_data_uri(download_url),
            app_version_label=_read_local_mirror_version_label(),
        )

    @app.route('/mobile/app/get')
    def mobile_app_qr_landing():
        """免登录手机微信扫码落地页：微信内引导在浏览器中打开，浏览器内直接拉起下载。"""
        from app import render_template, request, url_for
        ua = (request.headers.get('User-Agent') or '').lower()
        is_wechat = 'micromessenger' in ua
        configured = (os.environ.get('WMS_ANDROID_APK_URL') or '').strip()
        if configured and _apk_redirect_allowed(configured, request.host):
            apk_download_url = configured
        else:
            apk_download_url = url_for('mobile_app_download')
        return render_template(
            'mobile_app_qr_landing.html',
            is_wechat=is_wechat,
            apk_download_url=apk_download_url,
            app_version_label=_read_local_mirror_version_label(),
        )

    @app.route('/mobile/connect')
    @login_required
    def mobile_connect():
        from app import render_template, request, url_for
        base_url = request.url_root.rstrip('/')
        return render_template(
            'mobile_connect.html',
            base_url=base_url,
            qr_url=url_for('api_qrcode_image', data=base_url),
        )

    @app.route('/mobile/scan')
    @login_required
    def mobile_scan():
        from app import (
            Department,
            get_default_warehouse,
            MOBILE_SCAN_MODES,
            Warehouse,
            current_user,
            render_template,
            request,
            validate_inventory_warehouse,
        )
        mode = (request.args.get('mode') or 'query').strip()
        if mode not in MOBILE_SCAN_MODES:
            mode = 'query'
        warehouses = Warehouse.query.filter_by(status='active').order_by(Warehouse.code.asc(), Warehouse.id.asc()).all()
        departments = Department.query.filter(Department.status.in_(('active', '启用'))).order_by(Department.code.asc(), Department.id.asc()).all()
        return render_template(
            'mobile_scan.html',
            mode=mode,
            modes=MOBILE_SCAN_MODES,
            mode_config={**MOBILE_SCAN_MODES[mode], 'title': {
                'in': '入库', 'out': '出库', 'query': '查库存',
                'check': '盘点', 'confirm': '待确认',
            }[mode]},
            warehouses=warehouses,
            default_warehouse=(validate_inventory_warehouse(request.args.get('warehouse'))[0]
                               if request.args.get('warehouse') else get_default_warehouse()),
            departments=departments,
            can_write=current_user.role in ('admin', 'warehouse'),
            initial_code=material_scan_code(request.args.get('code')),
        )

    @app.route('/mobile/api/stock_lookup', endpoint='mobile_stock_lookup')
    @app.route('/mobile/api/material_lookup')
    @login_required
    def mobile_material_lookup():
        from app import jsonify, request
        keyword = (request.args.get('code') or request.args.get('q') or '').strip()
        # BUG-2026-09-03-002：查询支持可选 warehouse（仓库名/编码），返回该仓库级账面库存
        from app import validate_inventory_warehouse
        _lk_wh, _lk_wh_raw = None, (request.args.get('warehouse') or '').strip()
        if request.endpoint == 'mobile_stock_lookup':
            _lk_wh, _lk_err = validate_inventory_warehouse(_lk_wh_raw)
            if not _lk_wh_raw or _lk_err:
                return jsonify({'status': 'error', 'success': False, 'msg': _lk_err or '请选择仓库'}), 400
        if _lk_wh_raw:
            _lk_wh, _lk_err = validate_inventory_warehouse(_lk_wh_raw)
            if _lk_err: return jsonify({'status': 'error', 'success': False, 'msg': _lk_err}), 400
        material, matches = find_mobile_material(keyword)
        if material:
            return jsonify({
                'status': 'success',
                'success': True,
                'data': mobile_material_payload(material, warehouse=_lk_wh),
            })
        if matches:
            return jsonify({
                'status': 'multiple',
                'success': True,
                'msg': '请选择物料',
                'data': {
                    'matches': [mobile_material_payload(item, warehouse=_lk_wh) for item in matches],
                },
            })
        return jsonify({'status': 'error', 'success': False, 'msg': '物料不存在'}), 404

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/mobile/api/scan_submit', methods=['POST'])
    @_web_or_api_role_required('warehouse')
    @mobile_document_idempotent
    def mobile_scan_submit():
        from flask import current_app, g
        from app import (
            Department,
            InOrder,
            InOrderItem,
            InventoryCheck,
            InventoryCheckScan,
            InventoryCheckScanItem,
            LocationInventory,
            MOBILE_SCAN_MODES,
            Material,
            OutOrder,
            OutOrderItem,
            _acquire_order_write_lock,
            _apply_scan_to_batch,
            _find_active_check_batch,
            allow_negative_location_stock,
            allow_negative_stock,
            current_user,
            date,
            db,
            generate_order_no,
            get_bearer_user,
            get_warehouse_stock_quantities,
            is_stock_sufficient,
            joinedload,
            jsonify,
            location_available_stock_control,
            location_management_enabled,
            location_required_on_save,
            log_operation,
            normalize_stock_quantity,
            parse_float_value,
            request,
            resolve_request_warehouse,
            validate_inventory_warehouse,
            round_to_2_decimals,
            selectinload,
            _create_adjustment_drafts_from_check_scan,
        )
        from services.document_stock_audit import stage_stock_document_snapshot
        from services.warehouse_stock_service import apply_stock_delta
        from pydantic import BaseModel, Field, field_validator
        from routes.print_queue import enqueue_auto_print_job

        # A8：提交参数用 pydantic 输入校验，避免数据类型 BUG / 字段漂移。
        # 仅校验核心必填字段（mode/code）；其余业务字段（quantity/target/
        # receiver/remark 等）仍由下方 data 原样解析，保持行为兼容，
        # 不在此声明以免造成"已校验"的误导。
        class ScanSubmitRequest(BaseModel):
            mode: str = Field(min_length=1)
            code: str = Field(min_length=1)

            @field_validator('mode')
            @classmethod
            def _norm_mode(cls, v):
                v = (v or '').strip()
                if v not in MOBILE_SCAN_MODES:
                    raise ValueError('扫码类型不正确')
                return v

        payload = request.get_json(silent=True) or {}
        data = dict(payload)
        try:
            req = ScanSubmitRequest.model_validate(payload)
        except Exception as exc:
            return jsonify({'status': 'error', 'success': False, 'msg': f'参数校验失败：{exc}'}), 400

        mode = req.mode
        code = material_scan_code(req.code)
        # BUG-2026-08-13-002：装饰器接受 Web 会话或 Bearer Token 任一，这里解析真实操作人
        actor = current_user if current_user.is_authenticated else get_bearer_user()

        material = (
            Material.query.options(joinedload(Material.unit), joinedload(Material.category), joinedload(Material.supplier))
            .filter_by(code=code)
            .first()
        )
        if not material:
            return jsonify({'status': 'error', 'success': False, 'msg': f'物料不存在：{code}'}), 404

        if mode in ('in', 'out') and material.status == 'inactive':
            return jsonify({'status': 'error', 'success': False, 'msg': f'物料 {code} 已停用，不能用于新单据'}), 400

        if mode == 'query':
            query_warehouse = (data.get('warehouse') or data.get('warehouse_code') or '').strip()
            _q_wh, _q_wh_err = validate_inventory_warehouse(query_warehouse, warehouse_id=data.get('warehouse_id'))
            if (not query_warehouse and not data.get('warehouse_id')) or _q_wh_err:
                return jsonify({'status': 'error', 'success': False, 'msg': _q_wh_err or '请选择仓库'}), 400
            return jsonify({
                'status': 'success',
                'success': True,
                'msg': '查询成功',
                'data': {'material': mobile_material_payload(material, warehouse=_q_wh)},
            })

        # BUG-2026-08-13-002：统一用 actor（Web 会话或 Bearer Token）
        if actor.role not in ('admin', 'warehouse'):
            return jsonify({'status': 'error', 'success': False, 'msg': '当前账号没有仓库操作权限'}), 403

        # INV-AUDIT-003：仓库始终必填（AGENTS.md 规则），库位单独解析
        # 不再用 warehouse 字段同时充当仓库名和库位字符串，避免两者混淆。
        warehouse, wh_error = resolve_request_warehouse(data)
        if wh_error:
            return jsonify({'status': 'error', 'success': False, 'msg': wh_error}), 400
        # 库位字段独立解析：data.location 或 data.location_name
        location = (data.get('location') or data.get('location_name') or '').strip()
        # BUG-2026-08-18-003：手机端传仓库编号（如 WH001）作为 location，
        # 但 add_stock 会把 warehouse 对象转为仓库名写入流水，导致
        # 历史流水 location 不一致（有的写编号、有的写名称）。
        # 规范化：未开启库位管理时，location 统一用仓库名。
        if not location:
            location = (warehouse.name or '').strip()
        elif not location_management_enabled():
            # 关库位管理时 location 应等于仓库名；若客户端传的是仓库编号，
            # 检查是否匹配当前仓库的 code，是则替换为仓库名。
            if (warehouse.code or '').strip() and location == (warehouse.code or '').strip():
                location = (warehouse.name or '').strip()
        # 开启库位管理时 location 必填（AGENTS.md 规则二），未填且无默认库位时拒绝保存
        if mode in ('in', 'out') and location_management_enabled() and location_required_on_save() and not (data.get('location') or data.get('location_name') or '').strip():
            return jsonify({'status': 'error', 'success': False, 'msg': '启用库位管理后，扫码出入库必须填写库位'}), 400
        remark = (data.get('remark') or '').strip()

        try:
            if mode == 'in':
                from services.device_quantities import check_device_quantity
                try:
                    check_device_quantity(material, data.get('quantity'))
                except ValueError as error:
                    return jsonify(status='error', success=False, msg=str(error)), 400
                quantity = round_to_2_decimals(parse_float_value(data.get('quantity'), 0))
                if quantity <= 0:
                    return jsonify({'status': 'error', 'success': False, 'msg': '入库数量必须大于0'}), 400

                price = round_to_2_decimals(material.price or 0)
                order = InOrder(
                    order_no=generate_order_no('IN'),
                    date=date.today(),
                    # F2.15：手机扫码入库实际是采购入库（与 PC/Android 口径对齐）
                    business_type='采购入库',
                    purpose='手机扫码入库',
                    warehouse=warehouse.name,
                    location=location,
                    remark=remark,
                    status='completed',
                    operator_id=actor.id,
                    total_amount=round_money_product(quantity, price),
                )
                db.session.add(order)
                db.session.flush()
                db.session.add(InOrderItem(
                    in_order_id=order.id,
                    material_id=material.id,
                    quantity=quantity,
                    price=price,
                    amount=round_money_product(quantity, price),
                ))
                # P2-3：三账（①总账 + ③流水 + ②库位账）单点收敛，库位账由入口
                # 按 location_management_enabled() 自行决定是否同步（旧实现
                # 由调用方手工双写，是 BUG-2026-08-16-002 型静默账实分裂的温床）。
                ok, error_msg = apply_stock_delta(
                    material, quantity, transaction_type='in',
                    reference_type='in_order', reference_id=order.id,
                    remark=f'手机扫码入库 {order.order_no}',
                    warehouse=warehouse, location=location, operator_id=actor.id)
                if not ok:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'success': False, 'msg': error_msg or '库存增加失败'}), 500
                enqueue_auto_print_job(
                    'in_order', order.id, order.warehouse,
                    created_by=actor.id, source_event='scan_submit_in',
                )
                db.session.flush()
                db.session.expire(material)
                response = {
                    'status': 'success',
                    'success': True,
                    'msg': f'入库成功：{order.order_no}',
                    'data': {'order_no': order.order_no, 'material': mobile_material_payload(material, warehouse=warehouse)},
                }
                stage_stock_document_snapshot(order, deleting=False, actor=actor, operation='h5_inbound')
                stage_document_response(response)
                db.session.commit()
                log_operation('手机扫码入库', f'入库单：{order.order_no}', 'in_order', order.id)
                return jsonify(response)

            if mode == 'out':
                from services.device_quantities import check_device_quantity
                try:
                    check_device_quantity(material, data.get('quantity'))
                except ValueError as error:
                    return jsonify(status='error', success=False, msg=str(error)), 400
                quantity = round_to_2_decimals(parse_float_value(data.get('quantity'), 0))
                if quantity <= 0:
                    return jsonify({'status': 'error', 'success': False, 'msg': '出库数量必须大于0'}), 400

                # F2.9（审计 §1.2 TOCTOU 高危）：并发出库必须串行化「仓库级校验 →
                # 建单 → 扣减」。SQLite 无 SELECT ... FOR UPDATE，用 BEGIN IMMEDIATE
                # 取写锁（与 routes/sales.py 同式）；取锁后下方
                # get_warehouse_stock_quantities 重新读取，看到的是最新库存，两个
                # 并发请求不会都通过校验把同一仓扣成负数。取锁前无未提交写入，rollback 安全。
                if db.engine.dialect.name == 'sqlite' and not getattr(g, 'web_document_receipt', None):
                    db.session.rollback()
                    db.session.connection().exec_driver_sql('BEGIN IMMEDIATE')

                # INV-AUDIT-003：优先按仓库级库存校验，避免使用全局 Material.stock
                warehouse_stock_map = get_warehouse_stock_quantities(warehouse)
                current_stock = normalize_stock_quantity(warehouse_stock_map.get(material.id) or 0)
                if not allow_negative_stock() and not is_stock_sufficient(current_stock, quantity):
                    # 已取写锁，错误出口先 rollback 释放，避免锁悬挂到请求结束
                    db.session.rollback()
                    return jsonify({
                        'status': 'error',
                        'success': False,
                        'msg': f'物料 {material.code} 在仓库 [{warehouse.name}] 库存不足，当前仓库库存：{current_stock:.2f}',
                    }), 400
                if location_management_enabled() and location and location_available_stock_control() and not allow_negative_location_stock():
                    location_inventory = LocationInventory.query.filter_by(
                        material_id=material.id,
                        warehouse_id=warehouse.id,
                        location=location,
                    ).first()
                    location_stock = normalize_stock_quantity(location_inventory.quantity if location_inventory else 0)
                    if not is_stock_sufficient(location_stock, quantity):
                        db.session.rollback()
                        return jsonify({
                            'status': 'error',
                            'success': False,
                            'msg': f'物料 {material.code} 在 {location} 库位库存不足，当前库位库存：{location_stock:.2f}',
                        }), 400

                target = (data.get('target') or data.get('receiver') or '').strip()
                department = None
                if target:
                    department = Department.query.filter(db.or_(Department.code == target, Department.name == target)).first()
                price = round_to_2_decimals(material.price or 0)
                order = OutOrder(
                    order_no=generate_order_no('OU'),
                    date=date.today(),
                    department_id=department.id if department else None,
                    customer=(department.name if department else target) or None,
                    business_type='领料单',
                    warehouse=warehouse.name,
                    location=location,
                    purpose='手机扫码出库',
                    remark=remark,
                    status='completed',
                    operator_id=actor.id,
                    total_amount=round_money_product(quantity, price),
                )
                db.session.add(order)
                db.session.flush()
                db.session.add(OutOrderItem(
                    out_order_id=order.id,
                    material_id=material.id,
                    quantity=quantity,
                    price=price,
                    amount=round_money_product(quantity, price),
                ))
                # P2-3：三账单点收敛（同上，delta 取负走原子条件扣减）。
                ok, error_msg = apply_stock_delta(
                    material, -quantity, transaction_type='out',
                    reference_type='out_order', reference_id=order.id,
                    remark=f'手机扫码出库 {order.order_no}',
                    warehouse=warehouse, location=location, operator_id=actor.id)
                if not ok:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'success': False, 'msg': error_msg or '库存扣减失败'}), 400
                enqueue_auto_print_job(
                    'out_order', order.id, order.warehouse,
                    created_by=actor.id, source_event='scan_submit_out',
                )
                db.session.flush()
                db.session.expire(material)
                response = {
                    'status': 'success',
                    'success': True,
                    'msg': f'出库成功：{order.order_no}',
                    'data': {'order_no': order.order_no, 'material': mobile_material_payload(material, warehouse=warehouse)},
                }
                stage_stock_document_snapshot(order, deleting=False, actor=actor, operation='h5_outbound')
                stage_document_response(response)
                db.session.commit()
                log_operation('手机扫码出库', f'领料单：{order.order_no}', 'out_order', order.id)
                return jsonify(response)

            if mode == 'check':
                def _clean_text(val):
                    return val.strip() if isinstance(val, str) else ''

                # 盘点区域（可选；开启库位管理时必填）：分区盘点时按"物料+区域"分行
                area = (_clean_text(data.get('area')) or _clean_text(data.get('region'))
                        or _clean_text(data.get('location')) or _clean_text(data.get('location_code')))
                # FEATURE-2026-09-05-004：行级差异原因（可选），盘出差异时当场备注
                reason = _clean_text(data.get('reason'))
                if location_management_enabled() and not area:
                    return jsonify({'status': 'error', 'success': False,
                                    'msg': '库位管理已启用，请填写盘点库位/区域'}), 400
                actual_raw = data.get('actual_stock')
                if actual_raw is None or str(actual_raw).strip() == '':
                    actual_raw = data.get('quantity')
                if actual_raw is None or str(actual_raw).strip() == '':
                    return jsonify({'status': 'error', 'success': False, 'msg': '请输入盘点数量'}), 400
                from request_input import StockDocumentItemInput
                try:
                    StockDocumentItemInput.model_validate({'actual_stock': actual_raw})
                except (ValueError, TypeError):
                    return jsonify({'status': 'error', 'success': False, 'msg': '实际库存必须是有限数字且不能为负数'}), 400
                from services.device_quantities import check_device_quantity
                try:
                    check_device_quantity(material, actual_raw)
                except ValueError as error:
                    return jsonify(status='error', success=False, msg=str(error)), 400
                actual_stock = round_to_2_decimals(parse_float_value(actual_raw, 0))
                # INV-BATCH-001-E / BUG-2026-09-04-005：盘点强制选单。必须先选择
                # PC 端进行中的盘点单（check_id=InventoryCheck.id），本次盘点结果
                # 统一 upsert 进该批次，由 PC「完成盘点」统一生成调整草稿；不再
                # 支持无单自动建独立扫码盘点单（扫错作废走 void 并可回退批次行）。
                raw_check_id = data.get('check_id') or data.get('checkOrderId') or ''
                try:
                    check_id = int(str(raw_check_id).strip()) if raw_check_id not in (None, '') else 0
                except (TypeError, ValueError):
                    check_id = 0
                if check_id <= 0:
                    return jsonify({'status': 'error', 'success': False,
                                    'msg': '请选择进行中的盘点单（在电脑端创建盘点单后选择，手机端不支持无单盘点）'}), 400
                batch = db.session.get(InventoryCheck, check_id)
                if batch is None:
                    return jsonify({'status': 'error', 'success': False,
                                    'msg': f'盘点单不存在：{check_id}，请刷新盘点单列表后重选'}), 400
                if batch.status != 'pending':
                    return jsonify({'status': 'error', 'success': False,
                                    'msg': f'盘点单 {batch.check_no} 已完结，请重新选择进行中的盘点单'}), 400
                locked_batch, lock_ok = _acquire_order_write_lock(
                    InventoryCheck, batch.id, 'pending',
                    selectinload(InventoryCheck.items))
                if not lock_ok:
                    return jsonify({'status': 'error', 'success': False,
                                    'msg': f'盘点单 {batch.check_no} 正被其他操作占用（可能正在完成/反提交），请稍后重试'}), 400
                batch = locked_batch
                from app import resolve_inventory_warehouse_id
                if resolve_inventory_warehouse_id(batch.warehouse) != warehouse.id:
                    message = (f'盘点单 {batch.check_no} 属于仓库「{batch.warehouse}」，'
                               f'与当前盘点仓库「{warehouse.name}」不一致，请重新选择')
                    db.session.rollback()
                    return jsonify({'status': 'error', 'success': False, 'msg': message}), 400
                existing_material_ids = {it.material_id for it in batch.items if it.material_id}
                if (material.status or 'active') == 'inactive' and material.id not in existing_material_ids:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'success': False,
                                    'msg': f'物料 {code} 已停用，不能新增到盘点单'}), 400
                # 在写锁内计算仓库级库存，优先沿用批次已冻结的该物料账面，避免手机记录与电脑账面口径偏离。
                warehouse_stock_map = get_warehouse_stock_quantities(warehouse)
                frozen_row = next(
                    (it for it in sorted(batch.items, key=lambda r: r.id or 0)
                     if it.material_id == material.id),
                    None,
                )
                system_stock = (
                    normalize_stock_quantity(frozen_row.system_stock)
                    if frozen_row is not None
                    else normalize_stock_quantity(warehouse_stock_map.get(material.id) or 0)
                )
                check = InventoryCheckScan(
                    check_no=generate_order_no('CS'),
                    date=date.today(),
                    warehouse=warehouse.name,
                    remark=remark or '手机扫码盘点',
                    status='completed',
                    operator_id=actor.id,
                    check_id=batch.id,
                )
                db.session.add(check)
                db.session.flush()
                db.session.add(InventoryCheckScanItem(
                    check_scan_id=check.id,
                    material_id=material.id,
                    area=area,
                    system_stock=system_stock,
                    actual_stock=actual_stock,
                    difference=round_to_2_decimals(actual_stock - system_stock),
                ))
                # 明细 upsert 进所选批次，不独立生成草稿
                error = _apply_scan_to_batch(
                    batch, check, warehouse_stock_map, operator_id=actor.id,
                    reason=reason, allow_supplement=bool(getattr(g, 'web_document_receipt', None)))
                if error:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'success': False, 'msg': error}), 400
                msg = f'盘点保存成功：{check.check_no}，已挂批次 {batch.check_no}'
                db.session.flush()
                db.session.expire(material)
                response = {
                    'status': 'success',
                    'success': True,
                    'msg': msg,
                    'data': {
                        'check_id': check.id,
                        'check_no': check.check_no,
                        'batch_no': batch.check_no,
                        'inventory_check_id': batch.id,
                        'adjustment_nos': [],
                        'material': mobile_material_payload(material, warehouse=warehouse),
                    },
                }
                stage_document_response(response)
                db.session.commit()
                log_operation('手机扫码盘点', f'扫码盘点单：{check.check_no}', 'inventory_check_scan', check.id)
                return jsonify(response)
        except OperationalError:
            # F2.9：BEGIN IMMEDIATE 取写锁超时（SQLite "database is locked"）或
            # 并发写冲突——这是可重试的瞬时冲突，返回 409 而非 500，客户端可重试。
            db.session.rollback()
            current_app.logger.warning('Mobile scan submit 写锁冲突（可重试）')
            return jsonify({'status': 'error', 'success': False,
                            'msg': '当前有其他库存操作正在处理，请稍后重试'}), 409
        except Exception:
            db.session.rollback()
            current_app.logger.exception('Mobile scan submit failed')
            return jsonify({'status': 'error', 'success': False, 'msg': '提交失败，请稍后重试'}), 500

        return jsonify({'status': 'error', 'success': False, 'msg': '扫码类型不正确'}), 400

    # INV-REVERT-001 / BUG-2026-09-02-003：扫码盘点单作废（可回退）。
    # 扫码盘点创建即 completed 且此前无任何回退路径，扫错后无法纠正。
    # 作废 = 级联删除未提交调整草稿 + 状态置 void 留痕；关联调整单已
    # 提交则拒绝（先反提交调整单）。Web 会话与 Bearer Token 均可调用，
    # mobile_scan.html 的撤销按钮与本端点对接。
    # pydantic:reason=无请求体参数，check_id 由路由 <int:> 转换器完成类型校验，无需 pydantic 模型。
    @app.route('/mobile/api/check_scan/<int:check_id>/void', methods=['POST'])
    @_web_or_api_role_required('warehouse')
    def mobile_check_scan_void(check_id):
        from app import (_void_check_scan, current_user, get_bearer_user,
                          jsonify)
        actor = current_user if current_user.is_authenticated else get_bearer_user()
        check, deleted_nos, error, error_code = _void_check_scan(check_id, actor=actor)
        if error:
            status_code = {'not_found': 404, 'forbidden': 403, 'save_failed': 500}.get(error_code, 400)
            return jsonify({'status': 'error', 'success': False, 'msg': error}), status_code
        msg = f'已作废扫码盘点单：{check.check_no}'
        if deleted_nos:
            msg += f'，同步删除未提交调整草稿：{"、".join(deleted_nos)}'
        return jsonify({
            'status': 'success',
            'success': True,
            'msg': msg,
            'data': {
                'check_id': check.id,
                'check_no': check.check_no,
                'deleted_adjustment_nos': deleted_nos,
            },
        })

    # INV-BATCH-001-E / BUG-2026-09-04-005：H5 盘点单选择列表。返回进行中
    # （status='pending'）的 PC 盘点单，带 warehouse 参数按仓库过滤；H5 盘点
    # 页先经此接口选单再提交 scan_submit（payload 携带 check_id）。
    @app.route('/mobile/api/check_orders')
    @_web_or_api_role_required('warehouse')
    def mobile_check_orders():
        from app import (_list_pending_check_orders, jsonify, request,
                         validate_inventory_warehouse)
        wh = (request.args.get('warehouse')
              or request.args.get('warehouse_code') or '').strip()
        if not wh:
            orders = _list_pending_check_orders(None)
        else:
            wh_obj, wh_err = validate_inventory_warehouse(wh)
            if wh_err:
                return jsonify({'status': 'error', 'success': False, 'msg': wh_err}), 400
            orders = _list_pending_check_orders(wh_obj.name)
        return jsonify({'status': 'success', 'success': True,
                        'data': {'orders': orders}})

    # FEATURE-2026-09-05-003 / BUG-2026-09-05-007：H5 盘点进度与待盘清单。
    # 选单后展示「已盘 X/共 Y」+ 未盘物料清单，扫码提交/撤销后前端刷新本接口。
    # 盲盘设计：不下发各行账面数（system_stock）——盘点人看到账面会照着填，
    # 盘点失去意义；已盘行回传实盘与盘点人/时间供自查，未盘行只给物料识别信息。
    @app.route('/mobile/api/check_orders/<int:check_id>/items')
    @_web_or_api_role_required('warehouse')
    def mobile_check_order_items(check_id):
        from sqlalchemy.orm import selectinload
        from app import InventoryCheck, InventoryCheckItem, db, jsonify
        check = db.session.get(
            InventoryCheck,
            check_id,
            options=[
                selectinload(InventoryCheck.items).joinedload(InventoryCheckItem.material),
                selectinload(InventoryCheck.items).joinedload(InventoryCheckItem.counted_by_user),
            ],
        )
        if check is None:
            return jsonify({'status': 'error', 'success': False,
                            'msg': f'盘点单不存在：{check_id}'}), 404
        items = []
        counted = 0
        for it in check.items:
            if not it.material_id:
                continue
            done = it.has_actual_count
            if done:
                counted += 1
            m = it.material
            items.append({
                'material_id': it.material_id,
                'code': (m.code if m else '') or '',
                'name': (m.name if m else '') or '',
                'spec': (m.spec if m else '') or '',
                'brand': (m.brand if m else '') or '',
                'area': it.area or '',
                'counted': done,
                'actual_stock': (float(it.actual_stock or 0) if done else None),
                'counted_by': (it.counted_by_user.username
                               if getattr(it, 'counted_by_user', None) else ''),
                'counted_at': it.counted_at.strftime('%m-%d %H:%M') if it.counted_at else '',
            })
        # 未盘在前（按编码序），已盘在后
        items.sort(key=lambda x: (x['counted'], x['code'], x['area']))
        return jsonify({'status': 'success', 'success': True, 'data': {
            'check_id': check.id,
            'check_no': check.check_no,
            'warehouse': check.warehouse or '',
            'status': check.status,
            'total': len(items),
            'counted': counted,
            'items': items,
        }})

    # ───────────────────────── 手机扫码出入库草稿制 ─────────────────────────
    # 目标：扫码出入库提交时先生成 status='pending' 草稿，不动库存、不打印；
    # 在手机端"待确认草稿清单"里人工核对确认后，才 add_stock/deduct_stock 动账 +
    # enqueue_auto_print_job 打印。降低手机端误扫/误输直接动库存的风险（A8 用 pydantic）。

    # 批量提交：一次扫码队列生成一张草稿（含多条明细），与"AUDIT 入库单"草稿流程一致
    @app.route('/mobile/api/scan_batch_draft', methods=['POST'])
    @_web_or_api_role_required('warehouse')
    @mobile_document_idempotent
    def mobile_scan_batch_draft():
        from flask import current_app
        from typing import Optional
        from pydantic import BaseModel, Field, field_validator
        from app import (InOrder, InOrderItem, Material, OutOrder, OutOrderItem,
                         current_user, date, db, generate_order_no,
                         get_bearer_user, jsonify, location_management_enabled,
                         location_required_on_save, request,
                         resolve_request_warehouse, round_to_2_decimals,
                         parse_float_value)

        class DraftLine(BaseModel):
            material_code: str = Field(min_length=1)
            quantity: float = Field(gt=0)
            price: Optional[float] = None
            location: Optional[str] = None
            target: Optional[str] = None

        class BatchDraftRequest(BaseModel):
            mode: str = 'in'
            lines: list[DraftLine] = Field(min_length=1)
            warehouse: Optional[str] = None
            warehouse_code: Optional[str] = None
            location: Optional[str] = None
            remark: Optional[str] = None

            @field_validator('mode')
            @classmethod
            def _norm_mode(cls, v):
                v = (v or '').strip()
                # FIX: BUG-2026-08-20-009 批量扫码仅支持入库/出库；
                # 盘点(check)等其它模式不应被静默当成入库，直接校验失败
                if v not in ('in', 'out'):
                    raise ValueError('批量扫码仅支持入库/出库模式')
                return v

        payload = request.get_json(silent=True) or {}
        try:
            req = BatchDraftRequest.model_validate(payload)
        except Exception as exc:
            return jsonify({'status': 'error', 'success': False, 'msg': f'参数校验失败：{exc}'}), 400

        # 仓库必填（未传时默认仓库兜底），库位独立解析
        warehouse, wh_error = resolve_request_warehouse(payload)
        if wh_error:
            return jsonify({'status': 'error', 'success': False, 'msg': wh_error}), 400
        # BUG-2026-08-20-011：位置字段与 scan_submit 采用同一套规范化，保持一致。
        # 未开启库位管理时，库位应等于仓库名；若客户端传的是仓库编号，
        # 检查是否匹配当前仓库的 code，是则替换为仓库名。
        location = (req.location or '').strip()
        if location_management_enabled():
            locations = {(line.location or '').strip() for line in req.lines} - {''}
            if location:
                locations.add(location)
            if len(locations) > 1:
                return jsonify(status='error', success=False, msg='同一批明细必须使用同一库位，请按库位分别提交'), 400
            location = next(iter(locations), '')
            if not location and location_required_on_save():
                return jsonify(status='error', success=False, msg='请填写批量扫码的库位'), 400
        elif location == (warehouse.code or '').strip():
            location = ''
        location = location or (warehouse.name or '').strip()

        # 解析物料
        resolved = []
        for idx, line in enumerate(req.lines, start=1):
            code = (line.material_code or '').strip()
            material = Material.query.filter_by(code=code).first()
            if not material:
                return jsonify({'status': 'error', 'success': False, 'msg': f'第 {idx} 行物料不存在：{code}'}), 404
            if req.mode in ('in', 'out') and material.status == 'inactive':
                return jsonify({'status': 'error', 'success': False, 'msg': f'第 {idx} 行物料 {code} 已停用'}), 400
            resolved.append((material, line))

        actor = current_user if current_user.is_authenticated else get_bearer_user()

        try:
            if req.mode == 'in':
                order = InOrder(
                    order_no=generate_order_no('IN'),
                    date=date.today(),
                    # F2.15：手机扫码入库实际是采购入库（与 PC/Android 口径对齐）
                    business_type='采购入库',
                    purpose='手机扫码入库（待确认）',
                    warehouse=warehouse.name,
                    location=location,
                    remark=(req.remark or '').strip()[:200],
                    status='pending',  # 草稿：暂不动库存，人工确认后才 add_stock
                    operator_id=actor.id,
                )
                db.session.add(order)
                db.session.flush()
                for material, line in resolved:
                    price = round_to_2_decimals(parse_float_value(line.price, material.price or 0))
                    db.session.add(InOrderItem(
                        in_order_id=order.id,
                        material_id=material.id,
                        quantity=round_to_2_decimals(line.quantity),
                        price=price,
                        amount=round_money_product(round_to_2_decimals(line.quantity), price),
                    ))
            else:
                order = OutOrder(
                    order_no=generate_order_no('OU'),
                    date=date.today(),
                    business_type='领料单',
                    warehouse=warehouse.name,
                    location=location,
                    purpose='手机扫码出库（待确认）',
                    remark=(req.remark or '').strip()[:200],
                    status='pending',  # 草稿：人工确认后才 deduct_stock
                    operator_id=actor.id,
                )
                db.session.add(order)
                db.session.flush()
                for material, line in resolved:
                    price = round_to_2_decimals(parse_float_value(line.price, material.price or 0))
                    db.session.add(OutOrderItem(
                        out_order_id=order.id,
                        material_id=material.id,
                        quantity=round_to_2_decimals(line.quantity),
                        price=price,
                        amount=round_money_product(round_to_2_decimals(line.quantity), price),
                        remark=(line.target or '').strip() or None,
                    ))
            order.total_amount = sum(item.amount or 0 for item in order.items)
            from services.document_edit_guard import document_row_revision
            draft_family = 'in_order' if req.mode == 'in' else 'out_order'
            response = {
                'status': 'success',
                'success': True,
                'msg': f'已生成待确认草稿：{order.order_no}',
                'data': {
                    'order_type': req.mode,
                    'order_id': order.id,
                    'order_no': order.order_no,
                    'item_count': len(resolved),
                    'document_revision': document_row_revision(draft_family, order, user_id=actor.id),
                },
            }
            stage_document_response(response)
            db.session.commit()
            return jsonify(response)
        except Exception:
            db.session.rollback()
            current_app.logger.exception('Mobile scan batch draft failed')
            return jsonify({'status': 'error', 'success': False, 'msg': '生成草稿失败，请稍后重试'}), 500

    # 确认草稿：仅 status='pending' 且 admin/warehouse 角色可确认，动库存+打印
    @app.route('/mobile/api/scan_draft_confirm/<int:order_id>', methods=['POST'])
    @_web_or_api_role_required('warehouse')
    @mobile_document_idempotent
    def mobile_scan_draft_confirm(order_id):
        from typing import Optional
        from pydantic import BaseModel, Field
        from sqlalchemy.orm import selectinload
        from flask import current_app
        from app import (InOrder, InOrderItem, OutOrder, OutOrderItem, PurchaseOrderItem, StockTransaction,
                         assert_warehouse_active, current_user, db, generate_order_no, get_bearer_user,
                         get_default_warehouse, is_future_date, jsonify, location_management_enabled, log_operation,
                         normalize_stock_quantity, request, round_to_2_decimals,
                         validate_purchase_in_order_source, validate_sales_outbound_warehouse,
                         _acquire_order_write_lock)
        from services.document_stock_audit import stage_stock_document_snapshot
        from services.in_order_completion import (
            check_purchase_order_not_closed_for_inbound,
            check_purchase_over_receive_for_order,
            check_inbound_materials, check_supplied_receipt_order,
            execute_auto_push_requisition,
            sync_in_order_purchase_order_statuses,
        )
        from services.warehouse_stock_service import apply_stock_delta

        class ConfirmRequest(BaseModel):
            order_type: str = Field(pattern='^(in|out)$')
            document_revision: Optional[str] = None

        payload = request.get_json(silent=True) or {}
        try:
            c_req = ConfirmRequest.model_validate(payload)
        except Exception as exc:
            return jsonify({'status': 'error', 'success': False, 'msg': f'参数校验失败：{exc}'}), 400

        from routes.print_queue import enqueue_auto_print_job
        from services.document_edit_guard import HEADER as DOC_REV_HEADER, verify_document_revision
        actor = current_user if current_user.is_authenticated else get_bearer_user()
        auto_requisition = None
        rev_token = (
            c_req.document_revision
            if c_req.document_revision is not None
            else request.headers.get(DOC_REV_HEADER)
        )

        try:
            if c_req.order_type == 'in':
                locked, ok = _acquire_order_write_lock(InOrder, order_id, 'pending', [
                    selectinload(InOrder.items).selectinload(InOrderItem.material),
                    selectinload(InOrder.items).selectinload(InOrderItem.source_purchase_order_item).selectinload(PurchaseOrderItem.purchase_order),
                ])
                if not ok:
                    return jsonify({'status': 'error', 'success': False, 'msg': '该入库草稿已提交或不存在'}), 400
            else:
                locked, ok = _acquire_order_write_lock(OutOrder, order_id, 'pending', [
                    selectinload(OutOrder.items).selectinload(OutOrderItem.material),
                ])
                if not ok:
                    return jsonify({'status': 'error', 'success': False, 'msg': '该出库草稿已提交或不存在'}), 400
            order = locked
            if rev_token is not None:
                doc_family = 'in_order' if c_req.order_type == 'in' else 'out_order'
                rev_ok, rev_err = verify_document_revision(doc_family, order, rev_token, user_id=actor.id)
                if not rev_ok:
                    db.session.rollback()
                    return jsonify({
                        'status': 'error',
                        'success': False,
                        'code': 'DOCUMENT_EDIT_CONFLICT',
                        'msg': rev_err,
                    }), 409
            if not (order.warehouse or '').strip():
                default_wh = get_default_warehouse()
                if not default_wh:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'success': False, 'msg': '请选择仓库'}), 400
                order.warehouse = default_wh.name
            if c_req.order_type == 'out' and order.business_type == '销售出库':
                active, error = validate_sales_outbound_warehouse(order)
            else:
                active, error = assert_warehouse_active(order.warehouse, allow_empty=False)
            if not active:
                db.session.rollback()
                return jsonify({'status': 'error', 'success': False, 'msg': error}), 400
            if location_management_enabled() and not (order.location or '').strip():
                db.session.rollback()
                return jsonify({'status': 'error', 'success': False, 'msg': '库位管理已启用，请选择库位'}), 400

            if c_req.order_type == 'in':
                if is_future_date(order.date):
                    db.session.rollback()
                    return jsonify({'status': 'error', 'success': False, 'msg': '入库日期不能晚于今天，请先修改单据日期'}), 400
                if not order.items:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'success': False, 'msg': '入库草稿没有明细，无法确认'}), 400
                if getattr(order, 'source_work_order_id', None):
                    from services.work_order_sync import check_work_order_allows_execution_change
                    wo_ok, wo_msg = check_work_order_allows_execution_change(order.source_work_order_id, action_label='确认入库')
                    if not wo_ok:
                        db.session.rollback()
                        return jsonify({'status': 'error', 'success': False, 'msg': wo_msg}), 400
                ownership_error = check_inbound_materials(order) or check_supplied_receipt_order(order)
                if ownership_error:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'success': False, 'msg': ownership_error}), 400
                valid_source, source_msg = validate_purchase_in_order_source(order)
                if not valid_source:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'success': False, 'msg': source_msg}), 400
                po_open_ok, po_open_msg = check_purchase_order_not_closed_for_inbound(order, lock_purchase_orders=True)
                if not po_open_ok:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'success': False, 'msg': po_open_msg}), 400
                over_ok, over_msg = check_purchase_over_receive_for_order(order)
                if not over_ok:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'success': False, 'msg': over_msg}), 400
                # This endpoint accepts existing PC drafts as well as scan drafts.
                if order.business_type == '销售退货入库':
                    from app import sales_return_remaining_check
                    valid, message = sales_return_remaining_check(order, require_shipment=True)
                    if not valid:
                        db.session.rollback()
                        return jsonify({'status': 'error', 'success': False, 'msg': message}), 400
                if getattr(order, 'source_work_order_id', None) or (getattr(order, 'purpose', '') or '').startswith('生产退料：原领料单 '):
                    from services.work_order_sync import check_work_order_return_remaining
                    wo_ret_ok, wo_ret_msg = check_work_order_return_remaining(order)
                    if not wo_ret_ok:
                        db.session.rollback()
                        return jsonify({'status': 'error', 'success': False, 'msg': wo_ret_msg}), 400
                if getattr(order, 'source_work_order_id', None):
                    from services.work_order_sync import check_work_order_finished_receipt

                    finish_error = check_work_order_finished_receipt(order)
                    if finish_error:
                        db.session.rollback()
                        return jsonify({'status': 'error', 'success': False, 'msg': finish_error}), 400
                last_movement_id = db.session.query(db.func.max(StockTransaction.id)).filter(
                    StockTransaction.reference_type == 'in_order', StockTransaction.reference_id == order.id,
                ).scalar() or 0
                for item in order.items:
                    if item.material:
                        # P2-3：三账单点收敛；库位键沿用单据的
                        # `order.location or order.warehouse` 口径，与
                        # apply_stock_delta 内部回退逻辑同构（逐字一致）。
                        ok, err = apply_stock_delta(
                            item.material, item.quantity,
                            transaction_type='in', reference_type='in_order',
                            reference_id=order.id,
                            remark=f'手机确认入库 {order.order_no}',
                            warehouse=order.warehouse,
                            location=order.location or order.warehouse, operator_id=actor.id)
                        if not ok:
                            db.session.rollback()
                            return jsonify({'status': 'error', 'success': False, 'msg': err or '库存增加失败'}), 500
                order.status = 'completed'
                order.total_amount = round_to_2_decimals(sum((item.amount or 0) for item in order.items))
                sync_in_order_purchase_order_statuses(order)
                if getattr(order, 'source_work_order_id', None):
                    from services.work_order_sync import sync_work_order_execution_from_db
                    sync_work_order_execution_from_db(order.source_work_order_id)
                if order.auto_push_requisition:
                    auto_requisition, req_err = execute_auto_push_requisition(
                        order, actor=actor, generate_order_no=generate_order_no, reason='手机确认入库自动完成领料',
                    )
                    if req_err:
                        db.session.rollback()
                        return jsonify({'status': 'error', 'success': False, 'msg': req_err}), 400
                enqueue_auto_print_job('in_order', order.id, order.warehouse, created_by=actor.id, source_event='scan_draft_confirm_in')
                order_no = order.order_no
            else:
                if is_future_date(order.date):
                    db.session.rollback()
                    return jsonify({'status': 'error', 'success': False, 'msg': '出库日期不能晚于今天，请先修改单据日期'}), 400
                if not order.items:
                    db.session.rollback()
                    return jsonify({'status': 'error', 'success': False, 'msg': '出库草稿没有明细，无法确认'}), 400
                if order.business_type == '销售出库':
                    from app import sales_outbound_remaining_check
                    valid, message = sales_outbound_remaining_check(order)
                    if not valid:
                        db.session.rollback()
                        return jsonify({'status': 'error', 'success': False, 'msg': message}), 400
                elif order.business_type == '采购退货出库':
                    from app import purchase_return_remaining_check
                    valid, message = purchase_return_remaining_check(order, check_requires_order=True)
                    if not valid:
                        db.session.rollback()
                        return jsonify({'status': 'error', 'success': False, 'msg': message}), 400
                    from services.purchase_fulfillment import apply_purchase_return_reservations
                    error = apply_purchase_return_reservations(order)
                    if error:
                        db.session.rollback()
                        return jsonify({'status': 'error', 'success': False, 'msg': error}), 400
                last_movement_id = db.session.query(db.func.max(StockTransaction.id)).filter(
                    StockTransaction.reference_type == 'out_order', StockTransaction.reference_id == order.id,
                ).scalar() or 0
                for item in order.items:
                    if item.material:
                        # P2-3：三账单点收敛（delta 取负走原子条件扣减）。
                        ok, err = apply_stock_delta(
                            item.material, -item.quantity,
                            transaction_type='out', reference_type='out_order',
                            reference_id=order.id,
                            remark=f'手机确认出库 {order.order_no}',
                            warehouse=order.warehouse,
                            location=order.location or order.warehouse, operator_id=actor.id)
                        if not ok:
                            db.session.rollback()
                            return jsonify({'status': 'error', 'success': False, 'msg': err or '库存扣减失败'}), 400
                order.status = 'completed'
                order.total_amount = round_to_2_decimals(sum((item.amount or 0) for item in order.items))
                if order.business_type == '销售出库':
                    from app import sync_sales_order_shipment
                    sync_sales_order_shipment(order, quantity_sign=1)
                elif order.business_type == '采购退货出库':
                    from services.report_detail_summary import sync_purchase_orders_for_return_out_order
                    sync_purchase_orders_for_return_out_order(order)
                enqueue_auto_print_job('out_order', order.id, order.warehouse, created_by=actor.id, source_event='scan_draft_confirm_out')
                order_no = order.order_no
            stage_stock_document_snapshot(
                order, deleting=False, actor=actor, operation='h5_confirm_' + order.__tablename__,
                previous_status='pending', after_movement_id=last_movement_id,
            )
            resp_data = {'order_no': order_no}
            if auto_requisition is not None:
                resp_data['auto_requisition_id'] = auto_requisition.id
                resp_data['auto_requisition_no'] = auto_requisition.order_no
            response = {'status': 'success', 'success': True, 'msg': f'确认成功：{order_no}', 'data': resp_data}
            stage_document_response(response)
            db.session.commit()
            if c_req.order_type == 'in':
                log_operation('入库', f'手机确认入库单：{order_no}', 'in_order', order.id)
                if auto_requisition is not None:
                    log_operation('自动完成领料单', f'采购入库单：{order_no} 自动下推领料单：{auto_requisition.order_no}', 'out_order', auto_requisition.id)
            else:
                log_operation('出库', f'手机确认出库单：{order_no}', 'out_order', order.id)
            return jsonify(response)
        except Exception:
            db.session.rollback()
            current_app.logger.exception('Mobile scan draft confirm failed')
            return jsonify({'status': 'error', 'success': False, 'msg': '确认失败，请稍后重试'}), 500

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/mobile/api/recognize_material', methods=['POST'])
    @_web_or_api_required
    def mobile_recognize_material():
        from flask import current_app
        from app import Material, db, joinedload, jsonify, request
        from app import _ai_call_llm_vision, _ai_llm_configured, _ai_llm_vision_enabled
        from services.mobile_ai_access import _media_access_error
        denied = _media_access_error('material_recognition')
        if denied is not None:
            return denied
        if not _ai_llm_configured() or not _ai_llm_vision_enabled():
            return jsonify({'status': 'error', 'success': False, 'msg': '请先在系统设置中启用大模型和图片识别'}), 400

        # 识图限流：按当前用户（web 会话或 Bearer token）限流，每分钟最多 5 次
        from flask_login import current_user
        from app import get_bearer_user, get_request_ip
        _user = current_user if current_user.is_authenticated else get_bearer_user()
        rate_key = f'user:{_user.id}' if _user else f"ip:{get_request_ip() or 'unknown'}"
        wait = _recognize_rate_limited(rate_key)
        if wait is not None:
            return jsonify({'status': 'error', 'success': False, 'msg': f'识图过于频繁，请 {wait} 秒后再试'}), 429

        if 'image' not in request.files:
            return jsonify({'status': 'error', 'success': False, 'msg': '请上传图片'}), 400

        file = request.files['image']
        if not file.filename:
            return jsonify({'status': 'error', 'success': False, 'msg': '请选择图片文件'}), 400

        allowed_ext = {'png', 'jpg', 'jpeg', 'gif', 'bmp', 'webp'}
        ext = file.filename.rsplit('.', 1)[-1].lower() if '.' in file.filename else ''
        if ext not in allowed_ext:
            return jsonify({'status': 'error', 'success': False, 'msg': '不支持的图片格式'}), 400

        file.seek(0, 2)
        file_size = file.tell()
        file.seek(0)
        if file_size == 0:
            return jsonify({'status': 'error', 'success': False, 'msg': '图片内容不能为空'}), 400
        if file_size > 10 * 1024 * 1024:
            return jsonify({'status': 'error', 'success': False, 'msg': '图片大小不能超过10MB'}), 400

        try:
            import base64
            from utils import is_valid_image_bytes
            raw_img_bytes = file.read()
            if not is_valid_image_bytes(raw_img_bytes):
                return jsonify({'status': 'error', 'success': False, 'msg': '上传文件不是有效的图片格式'}), 400
            img_data = base64.b64encode(raw_img_bytes).decode('ascii')
            data_url = f'data:image/{ext};base64,{img_data}'

            material_system_prompt = '''你是仓库管理系统里的AI拍照识物助手。用户会上传物料的外包装、物品本身、物品表面标签或物品上的图形logo。

识别渠道（三条都要尽力）：
1. 外包装文字：箱标、唛头、条码旁文字、包装印刷文字等。
2. 物品表面文字/型号：物品上印刷、刻印的型号与厂商文字（如轴承型号 6204、螺纹规格 M8、品牌 SKF）。
3. 图形外观：当没有清晰可读文字时，根据物品的形状、颜色、结构、logo、材质等外观特征推断它是什么物料。

请提取：
1. 物料编码（如有）
2. 物料名称
3. 规格型号
4. 数量（如有）
5. description：无论文字是否可读，都用一句短语描述外观特征（如"深沟球轴承 6204 金属 银色"、"红色塑料外壳继电器"），供无文字时的外观匹配使用。

请在回答末尾追加 JSON 代码块（用 ```json 包裹），格式如下：
```json
{"code": "编码(无则空串)", "name": "名称(无则空串)", "spec": "规格(无则空串)", "quantity": 数量或null, "confidence": 0.8, "description": "外观描述(无则空串)"}
```
如果完全无法识别，code/name/spec/description 留空，confidence 设为 0。'''

            denied = _media_access_error('material_recognition', provider=True)
            if denied is not None:
                return denied
            reply, extracted, error = _ai_call_llm_vision(
                '请识别这张图片中的物料，并输出结构化 JSON。',
                [{'data_url': data_url}],
                system_prompt=material_system_prompt,
            )
            if error:
                # BUG-2026-10-07-013：识物失败不留任何痕迹（不写 ai_run/操作日志），
                # 现场排障只能靠猜。这里补一条 warning（仅状态与原因，不含图片数据
                # 与供应商原始响应，避免敏感信息入日志）。
                current_app.logger.warning(
                    '识物失败 user=%s size=%dKB reason=%s',
                    getattr(_user, 'id', None), file_size // 1024, error[:200],
                )
                return jsonify({'status': 'error', 'success': False, 'msg': error}), 500

            matches = []
            if extracted:
                code = (extracted.get('code') or '').strip()
                name = (extracted.get('name') or '').strip()
                spec = (extracted.get('spec') or '').strip()
                description = (extracted.get('description') or '').strip()

                query = Material.query.options(
                    joinedload(Material.unit),
                    joinedload(Material.category),
                    joinedload(Material.supplier)
                )
                if code:
                    exact = query.filter_by(code=code).first()
                    if exact:
                        matches = [exact]
                    else:
                        search = f'%{code}%'
                        matches = query.filter(Material.code.like(search)).limit(5).all()
                if not matches and name:
                    search = f'%{name}%'
                    matches = query.filter(
                        db.or_(Material.name.like(search), Material.code.like(search))
                    ).limit(5).all()
                if not matches and spec:
                    search = f'%{spec}%'
                    matches = query.filter(Material.spec.like(search)).limit(5).all()

                # 图形/外观识别回退：前三项文字匹配都失败时，用外观描述中的
                # 型号字母数字（如 6204、M8、SKF）或描述关键词匹配物料库。
                if not matches:
                    matches = _match_material_by_description(description, query)

            return jsonify({
                'status': 'success',
                'success': True,
                'data': {
                    'reply': reply,
                    'extracted': extracted,
                    'matches': [mobile_material_payload(m) for m in matches],
                    'match_count': len(matches),
                },
            })
        except Exception:
            # 记录堆栈但不记录异常字符串，避免大模型 API 响应等敏感信息写入日志
            current_app.logger.exception('拍照识物失败')
            return jsonify({'status': 'error', 'success': False, 'msg': '识别失败，请稍后重试'}), 500

    # pydantic:reason=文件上传（multipart/form-data）路由，非 JSON Body，pydantic 输入模型不适用；音频格式/大小在校验逻辑内手工校验
    @app.route('/mobile/api/asr', methods=['POST'])
    @_web_or_api_required
    def mobile_asr():
        """手机端语音指令：接收音频 -> 语音识别 -> 返回中文文本。

        音频由 Android 端录音后上传（wav/mp3/m4a 等），短指令（<60s）走
        一句话识别，返回文本供 App 端做关键词指令解析。

        引擎选择（FEATURE-2026-10-08-ASR）：
        1. 配置了腾讯云 ASR 密钥（TENCENTCLOUD_SECRET_ID / _KEY）→ 腾讯云一句话识别；
        2. 未配置 → 回退 TokenHub 同步 ASR（wand-asr-v1，复用 LLM 网关 API Key）。
        """
        from flask import current_app, jsonify, request

        from services.mobile_ai_access import _media_access_error
        denied = _media_access_error('audio_transcription')
        if denied is not None:
            return denied

        secret_id = os.environ.get('TENCENTCLOUD_SECRET_ID', '').strip()
        secret_key = os.environ.get('TENCENTCLOUD_SECRET_KEY', '').strip()
        region = os.environ.get('TENCENTCLOUD_REGION', 'ap-guangzhou').strip()
        use_tencent = bool(secret_id and secret_key)

        if 'audio' not in request.files:
            return jsonify({'status': 'error', 'success': False, 'msg': '请上传音频文件'}), 400

        file = request.files['audio']
        if not file.filename:
            return jsonify({'status': 'error', 'success': False, 'msg': '请选择音频文件'}), 400

        allowed_ext = {'wav', 'mp3', 'm4a', 'aac', 'pcm', 'opus', 'spx', 'silk', 'amr', 'flac', 'ogg', 'wma', 'caf'}
        ext = file.filename.rsplit('.', 1)[-1].lower() if '.' in file.filename else ''
        if ext not in allowed_ext:
            return jsonify({'status': 'error', 'success': False, 'msg': '不支持的音频格式'}), 400

        file.seek(0, 2)
        file_size = file.tell()
        file.seek(0)
        if file_size == 0:
            return jsonify({'status': 'error', 'success': False, 'msg': '音频内容不能为空'}), 400
        if file_size > 10 * 1024 * 1024:
            return jsonify({'status': 'error', 'success': False, 'msg': '音频大小不能超过10MB'}), 400

        audio_bytes = file.read()
        # AUD-022：用户级滑动窗口限流（每分钟最多 20 次），防止恶意刷爆第三方 ASR 费用
        from flask_login import current_user
        from app import get_bearer_user, get_request_ip
        from rate_limit import is_rate_limited, record_failure
        _user = current_user if current_user.is_authenticated else get_bearer_user()
        asr_rate_key = f'mobile_asr:{getattr(_user, "id", 0) or get_request_ip() or "anon"}'
        if is_rate_limited(asr_rate_key, 20, 60):
            return jsonify({'status': 'error', 'success': False, 'msg': '语音识别请求过于频繁，请稍后再试'}), 429
        record_failure(asr_rate_key, 60)
        denied = _media_access_error('audio_transcription', provider=True)
        if denied is not None:
            return denied

        # 分支一：腾讯云一句话识别（热词表同音增强）
        if use_tencent:
            try:
                from tencent_asr import TencentAsrError, correct_voice_asr_text, sentence_recognition
                # BUG-2026-09-07-002：核心指令词全部提到权重 100（同音增强替换），
                # 识别内容只允许收敛到仓库领域词；领料/盘点/查库存等此前仅权重 5~11，
                # 约束力不足，实测「领料」被识别成「饮料」。
                text = sentence_recognition(
                    audio_bytes,
                    secret_id=secret_id,
                    secret_key=secret_key,
                    region=region,
                    voice_format=ext,
                    eng_service_type='16k_zh',
                    hotword_list='入库|100,出库|100,领料|100,盘点|100,查库存|100,库存|100,识物|100,识别|100,期初|100,送货单|100,退货|100,调拨|100,首页|11,返回|11,退出|11,扫码|11,打印|11',
                )
                # 双保险：腾讯云热词同音替换仍可能漏网（如 欲哭→入库），
                # 识别后按领域词表强制纠正一次再返回给 App。
                text = correct_voice_asr_text(text)
                return jsonify({'status': 'success', 'success': True, 'text': text})
            except TencentAsrError as e:
                current_app.logger.exception('腾讯云 ASR 失败')
                # 透传腾讯云错误摘要（含错误码，截断防超长），便于 App 端和管理员定位
                # 是密钥无效、服务未开通还是音频参数问题，而非笼统的"请重试"
                detail = str(e)[:120]
                return jsonify({
                    'status': 'error',
                    'success': False,
                    'msg': '语音识别失败：{0}'.format(detail),
                }), 502
            except Exception:
                current_app.logger.exception('语音识别失败')
                return jsonify({'status': 'error', 'success': False, 'msg': '语音识别失败，请稍后重试'}), 500

        # 分支二（FEATURE-2026-10-08-ASR）：TokenHub 同步 ASR 回退。
        # 无腾讯云专用密钥时不再直接报错，改用 LLM 网关（TokenHub）的
        # wand-asr-v1 模型识别；识别结果同样过领域词纠正兜底。
        try:
            from app import _asr_call_tokenhub
            from tencent_asr import correct_voice_asr_text
            text, asr_error = _asr_call_tokenhub(audio_bytes, voice_format=ext)
            if asr_error:
                return jsonify({'status': 'error', 'success': False, 'msg': asr_error}), 502
            text = correct_voice_asr_text(text)
            return jsonify({'status': 'success', 'success': True, 'text': text})
        except Exception:
            current_app.logger.exception('TokenHub ASR 失败')
            return jsonify({'status': 'error', 'success': False, 'msg': '语音识别失败，请稍后重试'}), 500

    # ───────────────────────── 物料档案（多图） ─────────────────────────
    # 移动端物料档案：每个物料最多 MAX_MATERIAL_IMAGES 张图片，存于
    # material_image 表（由 db.create_all() 自动创建）。图片保存到
    # static/uploads/material_images/ 子目录，路径存 relative，URL 走 url_for。
    # 认证复用 _web_or_api_required（web 会话或 Bearer token）。

    # no-test:reason=从 mobile_* 路由内联 JS 里抽出的辅助函数，能力由 mobile_material_archive_* 路由测试覆盖
    def _archive_image_payload(img):
        from flask import url_for as _url_for
        return {
            'id': img.id,
            'image': img.image,
            'sort_order': img.sort_order,
            'created_at': img.created_at.strftime('%Y-%m-%d %H:%M:%S') if img.created_at else '',
            'url': _url_for('static', filename=img.image),
        }

    # BUG-2026-08-10-002: material_image 表在 WMS_SKIP_STARTUP_DB_UPGRADE /
    # WMS_NO_DB_TOUCH 场景下不会由 db.create_all() 自动建好。两个专用端点
    # (mobile_material_archive_images / _upload) 历史裸调 MaterialImage.query
    # 一旦缺表直接 500；仅 _archive_material_payload 有 try/except 兜底。
    # 统一抽出 _safe_material_image_count / _list 复用，list 缺表回退 []、
    # count 缺表回退 0，与现有 _archive_material_payload 行为一致。
    def _has_material_image_table():
        from sqlalchemy import inspect as sa_inspect
        from app import db
        try:
            return bool(sa_inspect(db.engine).has_table('material_image'))
        except Exception:
            return False

    # no-test:reason=helper 函数，能力由 _archive_material_payload 已有 T12 + 本次新加 T13/T14 测试覆盖
    def _safe_material_image_count(material_id):
        from app import MaterialImage
        try:
            return MaterialImage.query.filter_by(material_id=material_id).count()
        except Exception:
            if _has_material_image_table():
                raise
            return 0

    def _safe_material_image_counts(material_ids):
        """批量统计多个物料的档案图片数（一次 GROUP BY），返回 {material_id: count}。

        BUG-2026-09-14-035：搜索取全（空关键字返回全部物料）时，若仍逐物料
        COUNT 会产生 N+1（数千次 SQL）。改为一次分组聚合；缺表回退空 dict（count 视为 0）。
        """
        from app import MaterialImage, db
        if not material_ids:
            return {}
        try:
            from sqlalchemy import func as sa_func
            rows = (
                db.session.query(MaterialImage.material_id, sa_func.count(MaterialImage.id))
                .filter(MaterialImage.material_id.in_(material_ids))
                .group_by(MaterialImage.material_id)
                .all()
            )
            return {mid: cnt for mid, cnt in rows}
        except Exception:
            if _has_material_image_table():
                raise
            return {}

    # no-test:reason=helper 函数，能力由 mobile_material_archive_images T13 测试覆盖
    def _safe_material_image_list(material_id):
        from app import MaterialImage
        try:
            return (
                MaterialImage.query.filter_by(material_id=material_id)
                .order_by(MaterialImage.sort_order.asc(), MaterialImage.id.asc())
                .all()
            )
        except Exception:
            if _has_material_image_table():
                raise
            return []

    # no-test:reason=helper 函数，能力由 mobile_material_archive_upload T14 测试覆盖
    def _ensure_material_image_table_inline():
        """缺表时尝试用 SQLAlchemy 现场补建（兼容 sqlite/mysql/postgres）。

        启动期 fix_db_columns._ensure_material_image_table 只走 sqlite3；
        运行时本 helper 走 SQLAlchemy __table__.create，跨方言。
        失败返回 False，由调用方决定如何向用户报告。
        """
        from flask import current_app
        if _has_material_image_table():
            return True
        try:
            from app import MaterialImage, db
            MaterialImage.__table__.create(db.engine, checkfirst=True)
            return _has_material_image_table()
        except Exception:
            current_app.logger.warning('移动端 material_image 表补建失败', exc_info=True)
            return False

    # no-test:reason=从 mobile_* 路由内联 JS 里抽出的辅助函数，能力由 mobile_material_archive_* 路由测试覆盖
    def _archive_material_payload(material, image_count=None):
        return {
            'id': material.id,
            'code': material.code or '',
            'name': material.name or '',
            'spec': material.spec or '',
            'storage_location': getattr(material, 'storage_location', None) or '',
            'unit': material.unit.name if material.unit else '',
            'category': material.category.name if material.category else '',
            # BUG-2026-09-14-035：image_count 由调用方批量预取传入（修 N+1）；未传则单条查询兜底
            'image_count': _safe_material_image_count(material.id) if image_count is None else image_count,
        }

    @app.route('/mobile/api/material_archive/search')
    @_web_or_api_required
    def mobile_material_archive_search():
        """按关键字搜索物料（编码/名称/规格/品牌），供物料档案定位目标物料。"""
        from flask import jsonify, request
        from app import Material, db
        keyword = (request.args.get('keyword') or '').strip()
        # BUG-2026-09-14-035：预加载 unit/category，避免取全时逐物料惰性加载的二次 N+1
        from sqlalchemy.orm import joinedload as _joinedload
        query = Material.query.options(
            _joinedload(Material.unit), _joinedload(Material.category)
        )
        if keyword:
            like = f'%{keyword}%'
            query = query.filter(db.or_(
                Material.code.like(like),
                Material.name.like(like),
                Material.spec.like(like),
                Material.brand.like(like),
                Material.storage_location.like(like),
            ))
        # BUG-2026-09-14-035：手机端物料档案需展示全部物料。原 .limit(50) 把空关键字
        # 浏览截断为前 50（R1：默认上限被当成全量）。改为返回全部匹配物料（主数据量可控），
        # 附 total 元数据；仅设安全上限 _MATERIAL_ARCHIVE_BROWSE_MAX，超限 truncated + 真实 total。
        total = query.count()
        materials = query.order_by(Material.code.asc()).limit(_MATERIAL_ARCHIVE_BROWSE_MAX).all()
        # N+1 修复：图片数一次 GROUP BY 批量预取（原逐物料 COUNT，取全时数千次 SQL）。
        image_counts = _safe_material_image_counts([m.id for m in materials])
        return jsonify({
            'status': 'success',
            'success': True,
            'total': total,
            'truncated': total > _MATERIAL_ARCHIVE_BROWSE_MAX,
            'data': [_archive_material_payload(m, image_counts.get(m.id, 0)) for m in materials],
        })

    @app.route('/mobile/api/material_archive/<int:id>/images')
    @_web_or_api_required
    def mobile_material_archive_images(id):
        """列出某物料的全部档案图片。"""
        from flask import jsonify
        from app import Material, db
        material = db.session.get(Material, id)
        if not material:
            return jsonify({'status': 'error', 'success': False, 'msg': '物料不存在'}), 404
        # BUG-2026-08-10-002: 缺表时回退空列表，避免 500
        images = _safe_material_image_list(id)
        return jsonify({
            'status': 'success',
            'success': True,
            'data': {
                'material': _archive_material_payload(material),
                'images': [_archive_image_payload(img) for img in images],
            },
        })

    # pydantic:reason=文件上传（multipart/form-data）路由，非 JSON Body，pydantic 输入模型不适用；最多 5 张限制在路由内校验
    @app.route('/mobile/api/material_archive/<int:id>/images', methods=['POST'])
    @_web_or_api_role_required('warehouse')
    def mobile_material_archive_upload(id):
        """上传一张物料档案图片，超过 MAX_MATERIAL_IMAGES 拒绝。"""
        from flask import current_app, jsonify, request
        from app import Material, MaterialImage, db, save_upload_image
        material = db.session.get(Material, id)
        if not material:
            return jsonify({'status': 'error', 'success': False, 'msg': '物料不存在'}), 404

        # BUG-2026-08-10-002: 缺表时先尝试用 SQLAlchemy 现场补建（跨方言），
        # 仍失败则明确返回 500 提示用户，避免静默 500。
        if not _has_material_image_table() and not _ensure_material_image_table_inline():
            return jsonify({
                'status': 'error',
                'success': False,
                'msg': '物料档案表未就绪，请稍后重试或联系管理员',
            }), 500

        # BUG-2026-08-10-002: 缺表时回退 0，不阻断首张上传
        current_count = _safe_material_image_count(id)
        if current_count >= MAX_MATERIAL_IMAGES:
            return jsonify({
                'status': 'error',
                'success': False,
                'msg': f'每个物料最多上传 {MAX_MATERIAL_IMAGES} 张图片',
            }), 400

        file = request.files.get('image')
        if not file or not file.filename:
            return jsonify({'status': 'error', 'success': False, 'msg': '请选择要上传的图片'}), 400

        image_path, err = save_upload_image(file, subfolder='material_images')
        if err:
            return jsonify({'status': 'error', 'success': False, 'msg': err}), 400

        img = MaterialImage(material_id=id, image=image_path, sort_order=current_count)
        db.session.add(img)
        try:
            db.session.commit()
            sync_material_primary_image(material)  # 同步 Material.image 主图为首图
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f'保存物料档案图片失败: {e}')
            return jsonify({'status': 'error', 'success': False, 'msg': '保存图片失败'}), 500

        return jsonify({'status': 'success', 'success': True, 'data': _archive_image_payload(img)})

    # pydantic:reason=DELETE 无请求体，pydantic 输入模型不适用
    @app.route('/mobile/api/material_archive/images/<int:image_id>', methods=['DELETE'])
    @_web_or_api_role_required('warehouse')
    def mobile_material_archive_delete_image(image_id):
        """删除一张物料档案图片。"""
        from flask import current_app, jsonify
        from app import MaterialImage, db
        img = db.session.get(MaterialImage, image_id)
        if not img:
            return jsonify({'status': 'error', 'success': False, 'msg': '图片不存在'}), 404
        material = img.material
        db.session.delete(img)
        try:
            db.session.commit()
            sync_material_primary_image(material)  # 删除后重新同步主图
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f'删除物料档案图片失败: {e}')
            return jsonify({'status': 'error', 'success': False, 'msg': '删除图片失败'}), 500
        return jsonify({'status': 'success', 'success': True, 'msg': '图片已删除'})

    from routes.mobile_requisition import register_mobile_requisition_routes
    register_mobile_requisition_routes(app)
