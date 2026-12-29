#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 原生/移动端 API + 通用数据查询（native_api）域路由。
#
# 批量拆分模式：与销售（sales）、库存调整（adjustment）等域一致，采用
# 「register_native_api_routes(app)」直接在 app 上注册路由，endpoint 名保持不变
# （如 api_csrf_refresh、native_api_login、native_api_inbound、mobile_api_dashboard、
# api_categories 等），与 app.py 内原有 url_for 引用完全兼容。
#
# - 模块级只导入稳定依赖（flask / db），不导入 app，避免循环导入。
# - app.py 内部定义（csrf、api_role_required、mobile_api_idempotent、web_or_api_required
#   等装饰器，User、ApiToken、InOrder、InOrderItem、OutOrder、OutOrderItem、Material、
#   MaterialCategory、Unit、Supplier、Customer、InventoryCheckScan、
#   InventoryCheckScanItem 等模型，以及 api_json_error / api_json_success /
#   api_json_error / get_request_ip / get_bearer_user / add_login_log / parse_api_lines /
#   parse_float_value / generate_order_no / round_to_2_decimals / normalize_stock_quantity /
#   add_stock / deduct_stock / update_location_inventory / check_stock_sufficient /
#   purchase_in_order_requires_order / location_management_enabled /
#   location_required_on_save / allow_negative_stock / inventory_alert_enabled /
#   _create_adjustment_drafts_from_check_scan / _mobile_paginate / _in_order_payload /
#   _in_order_detail_payload / _out_order_payload / _out_order_detail_payload /
#   serialize_unit / serialize_supplier / serialize_customer / MOBILE_API_PAGE_SIZE_DEFAULT /
#   MOBILE_API_PAGE_SIZE_MAX 等）在各路由函数内延迟导入（请求期才执行），
#   避免 app.py 模块加载期触发循环导入。
# - 装饰器 csrf / api_role_required / mobile_api_idempotent / web_or_api_required 需在
#   路由函数定义期可用，故在 register_native_api_routes(app) 函数内延迟导入。
# - 日志复用 register_native_api_routes(app) 传入的 app.logger（与 app.py 原实现一致）。
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明，会触发 lint 脚本
# strip_py_comments 把多行字符串折叠成一行、导致行号偏移、豁免注释检测失效。
from __future__ import annotations

from services.mobile_paging import mobile_page_bounds, mobile_page_count
from services.native_api_bindings import NATIVE_API_BINDINGS_KEY, NativeApiBindings, native_api_bindings

from utils import round_money_product
from services.web_document_idempotency import begin_native_document_write, stage_document_response
import base64
import json
import math
import re
from ai.safe_http import post as safe_ai_post

from flask import jsonify, request

from db import db
from sqlalchemy.exc import OperationalError

_VOICE_MATERIAL_KEYS = (
    'material', 'material_code', 'material_name', 'keyword', 'spec', 'quantity', 'qty',
)
_VOICE_FILTER_KEYS = _VOICE_MATERIAL_KEYS + (
    'order_no', 'date', 'start_date', 'end_date', 'q',
)


def _voice_param_present(params, keys):
    """意图参数里是否已经带了页面吃不下去的业务条件。"""
    if not isinstance(params, dict):
        return False
    for key in keys:
        value = params.get(key)
        if value not in (None, '', [], {}):
            return True
    return False


def _slim_mobile_cards(cards):
    """只留手机能展示的 title/meta/url，不补页面上没有的字段。"""
    slim = []
    if not isinstance(cards, list):
        return slim
    for card in cards[:8]:
        if not isinstance(card, dict):
            continue
        title = (
            card.get('title') or card.get('name')
            or card.get('material_name') or card.get('code') or ''
        )
        meta = card.get('meta') if card.get('meta') not in (None, '') else ''
        if not meta:
            bits = []
            for key in ('code', 'spec', 'stock', 'warehouse', 'order_no', 'status'):
                value = card.get(key)
                if value not in (None, ''):
                    bits.append(f'{key}:{value}')
            meta = ' '.join(bits)
        url = card.get('url') or ''
        if title or meta:
            slim.append({'title': str(title), 'meta': str(meta), 'url': str(url)})
    return slim


def _mobile_capability_allowed(user, capability, drafts=False):
    """与语音建单同一套矩阵、灰度和总开关。内存 Feature Flag 不参与放行。"""
    from flask import current_app
    from ai.ops.rollout_control import evaluate_rollout_access
    from ai.policies import is_ai_capability_allowed_for_role
    from ai.tools.registry import get_ai_tool_spec
    from ai.policies import AI_CAPABILITY_BUSINESS_ENDPOINTS
    _ai_feature_enabled = native_api_bindings().ai_feature_enabled
    _ai_global_enabled = native_api_bindings().ai_global_enabled
    _ai_rollout_mode = native_api_bindings().ai_rollout_mode

    spec = get_ai_tool_spec(capability)
    endpoint_name = AI_CAPABILITY_BUSINESS_ENDPOINTS.get(capability, '')
    biz_view = current_app.view_functions.get(endpoint_name)
    biz_roles = getattr(biz_view, '_required_roles', None) if biz_view else None
    decision = evaluate_rollout_access(
        capability=capability,
        role=getattr(user, 'role', None),
        user_id=getattr(user, 'id', None),
        risk_level=(spec.risk_level if spec else 'read'),
        mode=_ai_rollout_mode(),
        allowed_user_ids=None,
        global_enabled=_ai_global_enabled(),
    )
    drafts_ok = _ai_feature_enabled('ai_feature_drafts_enabled', True) if drafts else True
    return bool(
        spec
        and is_ai_capability_allowed_for_role(
            capability, getattr(user, 'role', None), business_roles=biz_roles)
        and decision.allowed
        and drafts_ok
    )


def _mobile_media_capability_allowed(user, capability):
    """只读评估媒体类 AI 能力（与 mobile_ai_access._media_access_error 同源，不扩大授权、不写拒绝审计）。"""
    from ai.ops.rollout_control import evaluate_rollout_access
    from ai.policies import is_ai_capability_allowed_for_role
    _ai_allowed_user_ids = native_api_bindings().ai_allowed_user_ids
    _ai_global_enabled = native_api_bindings().ai_global_enabled
    _ai_rollout_mode = native_api_bindings().ai_rollout_mode

    role = getattr(user, 'role', None)
    decision = evaluate_rollout_access(
        capability=capability,
        role=role,
        user_id=getattr(user, 'id', None),
        risk_level='read',
        mode=_ai_rollout_mode(),
        allowed_user_ids=_ai_allowed_user_ids(),
        global_enabled=_ai_global_enabled(),
    )
    return bool(decision.allowed and is_ai_capability_allowed_for_role(capability, role))


def _recognized_inbound_draft_allowed(user):
    _ai_feature_enabled = native_api_bindings().ai_feature_enabled
    return (getattr(user, 'role', None) in ('admin', 'warehouse', 'purchase')
            and _mobile_media_capability_allowed(user, 'document_recognition')
            and _ai_feature_enabled('ai_feature_drafts_enabled', True))


def _recognized_inbound_draft_required(view):
    from functools import wraps

    @wraps(view)
    def recognized_draft_access(user, *args, **kwargs):
        from core.responses import api_json_error
        if not _recognized_inbound_draft_allowed(user):
            return api_json_error('当前账号未开放识别入库草稿功能', 403)
        return view(user, *args, **kwargs)

    return recognized_draft_access


def _batch_stocktake_totals(batch):
    """Use the same first frozen balance and counted rows as desktop stocktake."""
    from services.stocktake import stocktake_display_values
    values = stocktake_display_values(batch.items)
    totals = {}
    for row in batch.items:
        value = values[row.id]
        if value['system_stock'] is not None:
            totals[row.material_id] = {
                'system_stock': value['system_stock'],
                'actual_stock': value['count_total'],
                'difference': value['difference'],
            }
    return totals


def _report_bin_location(value, warehouse, enabled):
    # Historical movement rows may put the warehouse name or code in the location field.
    location = (value or '').strip()
    return location if enabled and location not in {warehouse.name, warehouse.code} else ''


def _mobile_account_instance(user):
    # Older imported accounts may not have a creation time. Leave their identity unproven.
    if user.created_at is None:
        return None
    from hashlib import sha256
    identity = f'{user.id}:{user.created_at.isoformat(timespec="microseconds")}'
    return sha256(identity.encode('ascii')).hexdigest()


def _mobile_user_capabilities(user):
    """AND-DEF-08：按当前账号角色与真实 AI 灰度/开关计算客户端可见能力（只读，绝不放宽后端门禁）。"""
    _ai_global_enabled = native_api_bindings().ai_global_enabled

    role = (getattr(user, 'role', None) or '').strip().lower()
    is_warehouse_writer = role in ('admin', 'warehouse')
    is_inbound_draft_writer = role in ('admin', 'warehouse', 'purchase')
    ai_on = bool(_ai_global_enabled())
    return {
        'direct_inbound': is_warehouse_writer,
        'direct_outbound': is_warehouse_writer,
        'stocktake': is_warehouse_writer,
        'opening_stock_edit': is_warehouse_writer,
        'material_image_write': is_warehouse_writer,
        'material_label_print': is_warehouse_writer,
        'inbound_draft': _recognized_inbound_draft_allowed(user),
        'document_ocr': bool(is_inbound_draft_writer and _mobile_media_capability_allowed(user, 'document_recognition')),
        'object_recognize': bool(_mobile_media_capability_allowed(user, 'material_recognition')),
        'voice_out_draft': bool(is_warehouse_writer and _mobile_capability_allowed(user, 'voice_out_draft', drafts=True)),
        'assistant_chat': bool(is_warehouse_writer and ai_on and _mobile_capability_allowed(user, 'knowledge_base', drafts=False)),
    }


def _append_crash_report(report, username):
    """把一条移动端崩溃报告以 JSON 行追加到 logs/crash_reports.log。

    AI-MOB-CRASH-01：崩溃是高信号事件，独立成文件而非混入 app.log——
    普通日志里一条 stacktrace 会被业务日志淹没，独立文件便于管理员定向
    查看与采集。用 RotatingFileHandler（5MB x 3）防止无限增长。

    本函数绝不向外抛异常：崩溃上报是"尽力而为"通道，写不动盘（磁盘满 /
    权限不足）只记一条警告，不能让上报请求因日志失败而返回 5xx——那会让
    App 端误判"上报失败"反复重试。
    """
    import json as _json
    import logging
    import os as _os
    from logging.handlers import RotatingFileHandler

    from flask import current_app

    logger = logging.getLogger('wms.crash')
    if not logger.handlers:
        log_file = current_app.config.get('LOG_FILE') or 'logs/app.log'
        log_dir = _os.path.dirname(log_file) or 'logs'
        try:
            _os.makedirs(log_dir, exist_ok=True)
            handler = RotatingFileHandler(
                _os.path.join(log_dir, 'crash_reports.log'),
                maxBytes=5 * 1024 * 1024, backupCount=3, encoding='utf-8')
            handler.setFormatter(logging.Formatter('%(asctime)s %(message)s'))
            logger.addHandler(handler)
            logger.setLevel(logging.INFO)
            logger.propagate = False
        except Exception:
            current_app.logger.warning('崩溃日志初始化失败', exc_info=True)
            return
    record = dict(report)
    record['username'] = username
    try:
        logger.info(_json.dumps(record, ensure_ascii=False))
    except Exception:
        current_app.logger.warning('写入崩溃日志失败', exc_info=True)


def _native_document_location(parsed):
    from core.settings import location_management_enabled
    if not location_management_enabled():
        return '', None
    locations = set()
    for _material, _quantity, line in parsed:
        location = line.get('location_code') or line.get('location') or ''
        if not isinstance(location, str) or not location.strip() or len(location.strip()) > 100:
            return None, '启用库位管理后必须填写有效库位（1至100字）'
        locations.add(location.strip())
    if len(locations) != 1:
        return None, '当前单据仅支持一个库位，不同库位请分单提交'
    return next(iter(locations)), None


def _native_outbound_stock_error(parsed, warehouse):
    from core.settings import allow_negative_stock, location_management_enabled
    from services.stock_primitives import get_warehouse_stock_quantities
    from utils import normalize_stock_quantity
    location, error = _native_document_location(parsed)
    if error:
        return error
    required = {}
    for material, quantity, line in parsed:
        if location_management_enabled() and not (
                line.get('location_code') or line.get('location') or '').strip():
            return '启用库位管理后，出库必须填写库位'
        required[material.id] = normalize_stock_quantity(
            required.get(material.id, 0) + quantity)
    if not allow_negative_stock():
        stock = get_warehouse_stock_quantities(warehouse)
        for material, _quantity, _line in parsed:
            available = stock.get(material.id, 0)
            quantity = required[material.id]
            if quantity > available:
                return f'{material.code} 库存不足：本仓可用 {available:g}，本次 {quantity:g}'
    if location:
        from models import LocationInventory
        from core.settings import allow_negative_location_stock
        if not allow_negative_location_stock():
            rows = LocationInventory.query.filter(
                LocationInventory.warehouse_id == warehouse.id,
                LocationInventory.material_id.in_(list(required)),
                LocationInventory.location == location,
            ).all()
            quantities = {row.material_id: row.quantity or 0 for row in rows}
            for material, _quantity, _line in parsed:
                available = quantities.get(material.id, 0)
                quantity = required[material.id]
                if quantity > available:
                    return f'{material.code} 库位 {location} 可用 {available:g}，本次 {quantity:g}，请核对库位'
    return None


_LOGIN_SCHEMA_READY_ENGINES = set()


def _ensure_login_schema():
    """确保登录所需的关键表和列存在（仅在未禁用运行期 DB 修改时按引擎幂等检查一次）。

    - 尊重 WMS_NO_DB_TOUCH=1：受控只读/离线升级部署下绝不在登录请求中执行隐式 DDL，
      避免绕过离线迁移与备份保护（schema 缺口由 scripts/upgrade_schema.py 统一离线升级）。
    - 同进程同引擎只检查一次，消除每次登录重复 6 次 inspector 元数据查询开销。
    """
    import logging as _logging
    import os as _os
    from sqlalchemy import inspect as sa_inspect, text
    from db import db as _db
    no_touch = str(_os.environ.get('WMS_NO_DB_TOUCH', '')).strip().lower() in ('1', 'true', 'yes', 'on')
    if no_touch:
        return False
    engine_key = id(_db.engine)
    is_memory_db = ':memory:' in str(_db.engine.url)
    if not is_memory_db and engine_key in _LOGIN_SCHEMA_READY_ENGINES:
        return True
    try:
        inspector = sa_inspect(_db.engine)
        # 1. 确保 api_token 表存在
        if not inspector.has_table('api_token'):
            from models import ApiToken
            ApiToken.__table__.create(_db.engine, checkfirst=True)
        # 2. 确保 login_log 表存在
        if not inspector.has_table('login_log'):
            from models import LoginLog
            LoginLog.__table__.create(_db.engine, checkfirst=True)
        # 3. 确保 user 表缺失的列存在
        if inspector.has_table('user'):
            user_cols = {col['name'] for col in inspector.get_columns('user')}
            missing = {
                'login_failed_count': 'ALTER TABLE "user" ADD COLUMN login_failed_count INTEGER DEFAULT 0',
                'locked_until': 'ALTER TABLE "user" ADD COLUMN locked_until DATETIME',
                'last_login_at': 'ALTER TABLE "user" ADD COLUMN last_login_at DATETIME',
                'last_login_ip': 'ALTER TABLE "user" ADD COLUMN last_login_ip VARCHAR(50)',
                'must_change_password': 'ALTER TABLE "user" ADD COLUMN must_change_password BOOLEAN DEFAULT 0',
                'login_lock_ip': 'ALTER TABLE "user" ADD COLUMN login_lock_ip VARCHAR(50)',
                'login_ip_failed_count': 'ALTER TABLE "user" ADD COLUMN login_ip_failed_count INTEGER DEFAULT 0',
                'login_ip_locked_until': 'ALTER TABLE "user" ADD COLUMN login_ip_locked_until DATETIME',
                'email': 'ALTER TABLE "user" ADD COLUMN email VARCHAR(200)',
                'phone': 'ALTER TABLE "user" ADD COLUMN phone VARCHAR(30)',
                'bio': 'ALTER TABLE "user" ADD COLUMN bio VARCHAR(500)',
            }
            with _db.engine.connect() as conn:
                for col_name, ddl in missing.items():
                    if col_name not in user_cols:
                        conn.execute(text(ddl))
                conn.commit()
        # 4. 确保 api_token 表有 last_used_at 列
        if inspector.has_table('api_token'):
            token_cols = {col['name'] for col in inspector.get_columns('api_token')}
            if 'last_used_at' not in token_cols:
                with _db.engine.connect() as conn:
                    conn.execute(text('ALTER TABLE api_token ADD COLUMN last_used_at DATETIME'))
                    conn.commit()
        # 5. 确保 login_log 表有 fail_reason 列
        if inspector.has_table('login_log'):
            log_cols = {col['name'] for col in inspector.get_columns('login_log')}
            if 'fail_reason' not in log_cols:
                with _db.engine.connect() as conn:
                    conn.execute(text('ALTER TABLE login_log ADD COLUMN fail_reason VARCHAR(200)'))
                    conn.commit()
        _LOGIN_SCHEMA_READY_ENGINES.add(engine_key)
        return True
    except Exception as exc:
        _logging.getLogger('wms.native_api').warning('_ensure_login_schema 失败: %s', exc)
        return False


def _resolve_material_unit(unit_name):
    """解析单位：优先按 name/code 精确匹配，其次忽略大小写，最后回退默认单位。"""
    from sqlalchemy import func
    from models import Unit
    name = (unit_name or '').strip()
    if name:
        unit = Unit.query.filter(
            db.or_(Unit.name == name, Unit.code == name)
        ).first()
        if not unit:
            unit = Unit.query.filter(
                func.lower(Unit.name) == func.lower(name)
            ).first()
        if unit:
            return unit
    default = Unit.query.filter_by(name='个').first()
    return default or Unit.query.first()


def _find_material_by_name_spec(name, spec=None):
    """按名称+规格查既有建档物料，避免自动建档产生重复。

    2026-09-25：判据收敛到 app.find_material_by_name_spec_brand()（去空格 +
    不分大小写 + 带品牌）。原先这里手写了一份「区分大小写、不带品牌」的判据，
    与网页端建档的口径不一致 —— 手机端建出来的物料和网页端判重认定的物料对不上。
    active_only=True：已停用物料不参与自动匹配，避免把弃用编码带回新单据。
    """
    from services.material_lookup import find_material_by_name_spec_brand
    name = (name or '').strip()
    if not name:
        return None
    return find_material_by_name_spec_brand(name, spec, active_only=True)


def _generate_auto_material_code(prefix='M'):
    """为自动建档生成唯一物料编码：{prefix}{四位流水号}（如 M0001）。"""
    from models import Material
    max_number = 0
    for (code,) in Material.query.with_entities(Material.code).filter(
        Material.code.like(f'{prefix}%')
    ).all():
        m = re.match(rf'^{re.escape(prefix)}(\d+)$', code or '')
        if m:
            max_number = max(max_number, int(m.group(1)))
    for n in range(max_number + 1, max_number + 100000):
        candidate = f'{prefix}{n:04d}'
        if not Material.query.filter_by(code=candidate).first():
            return candidate
    raise ValueError('无法生成唯一物料编码')


# ==================== 语音建单：文本归一化与结构化抽取 ====================
# 需求：用户说「领8*25螺丝 1000个」→ 抽出物料关键词「8*25螺丝」+ 数量 1000。
#
# 为什么不复用 app.py 的 _ai_parse_material_lines？实测该函数在本场景直接失效：
#   「领8*25螺丝 1000个」→ 候选「25螺丝」（规格被截断，8* 丢失）
#   「领8*25螺丝」      → 空（完全解析不出）
#   「领料 螺丝8*25 1000个」→ 「螺丝」→8、「25」→1000（数量张冠李戴）
# 根因：它的正则把「数字」一律当数量，不理解「8*25」是一个整体规格。
#
# 本实现的关键差别：**先锁定规格片段，再在规格之外找数量**。

# 中文数字 → 阿拉伯（仅个位/十位组合，够覆盖规格和数量场景）
_VOICE_CN_DIGITS = {
    '零': 0, '〇': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4,
    '五': 5, '六': 6, '七': 7, '八': 8, '九': 9,
}

# 规格分隔符（数字之间出现时统一为 '*'）：乘/叉/杠/横杠/×/x/X/·
_VOICE_SPEC_SEPARATORS = '乘叉杠×xX*·'

# 量词表：只有「数字 + 量词」才算数量，避免把规格里的裸数字当数量
_VOICE_QUANTITY_UNITS = (
    '个', '只', '件', '套', '米', '公斤', 'kg', 'KG', '千克', '克', 'g',
    '盒', '包', '卷', '张', '片', '箱', '桶', '条', '根', '把', '付', '对',
    '支', '块', '袋', '瓶', '排', '组', '台', '盘', '捆',
)

# 建单动词前缀（剥离后剩余部分才是物料词）
_VOICE_VERB_PREFIXES = (
    '开一张', '做一张', '来一张', '建一张', '创建一个', '新建一个',
    '领料单', '出库单', '领用单',
    '领料', '领用', '领取', '出库', '领', '出', '要', '拿', '发', '给', '来',
)

# 数量词（说「一千」这类中文数量时的归一）
_VOICE_SCALE_WORDS = (('千', 1000), ('百', 100), ('十', 10))

# 同音/近音纠错（语音建单专用，补充仓库领域词表之外的口语变体）
_VOICE_HOMOPHONE_FIXES = (
    ('罗丝', '螺丝'), ('罗斯', '螺丝'), ('裸丝', '螺丝'), ('螺栓', '螺丝'),
    ('螺私', '螺丝'), ('落丝', '螺丝'),
    ('零', '领'), ('另', '领'),
    ('成', '乘'), ('称', '乘'),
)


def _voice_cn_number_to_int(token):
    """中文数字串 → 整数。支持「八」「二十五」「一百三十」「一千」；无法解析返回 None。

    累加规则（关键）：个位数字遇到「十/百/千」时要进位，而「十/百/千」之后的
    个位要**累加**而不是覆盖——否则「二十五」会被算成 5（历史上踩过这个坑）。
    """
    token = (token or '').strip()
    if not token:
        return None
    if token.isdigit():
        return int(token)
    total = 0        # 已完成的高位部分
    section = 0      # 当前正在累计的个位
    pending = False  # 是否出现过「十/百/千」
    seen = False
    for ch in token:
        if ch in _VOICE_CN_DIGITS:
            section = _VOICE_CN_DIGITS[ch]
            seen = True
        elif ch in ('十', '百', '千'):
            unit = 10 if ch == '十' else (100 if ch == '百' else 1000)
            # 「十」前无数字表示 1（如「十五」=15）
            total += (section or 1) * unit
            section = 0
            pending = True
            seen = True
        else:
            return None
    return total + section if seen and (pending or section) else (section if seen else None)


def _normalize_voice_text(text):
    """把「听到的」归一成「能算的」。三层处理：同音纠错 → 中文数字 → 规格分隔符统一。

    关键：中文数字转换必须在**规格上下文**中保持分隔语义，
    「八乘二十五」→「8*25」（一个规格），而不是被拼成 825。
    """
    t = (text or '').strip()
    if not t:
        return ''

    # 1) 同音/近音纠错（长词优先，避免「零」先被替换破坏其它词）
    for wrong, right in _VOICE_HOMOPHONE_FIXES:
        t = t.replace(wrong, right)

    # 2) 中文数字 → 阿拉伯数字（含「十/百/千」组合）。
    #    必须在「乘→*」之前做：否则「八乘二十五」会先变成「八*二十五」，
    #    中文数字串被 '*' 切断，「二十五」解析失败（实测会退化成「8*5」）。
    def _cn_repl(m):
        val = _voice_cn_number_to_int(m.group(0))
        return str(val) if val is not None else m.group(0)

    t = re.sub(r'[零〇一二两三四五六七八九十百千]+', _cn_repl, t)

    # 3) 中文规格分隔符「乘/叉/杠」→ '*'（此时两侧已是阿拉伯数字）
    for sep in '乘叉杠':
        t = t.replace(sep, '*')

    # 4) 统一规格分隔符：x / X / × / · / - 在数字之间 → '*'
    t = re.sub(r'(?<=\d)\s*[xX×·]\s*(?=\d)', '*', t)
    t = re.sub(r'(?<=\d)\s*-\s*(?=\d)', '*', t)

    # 5) 压缩空白
    t = re.sub(r'\s+', ' ', t).strip()
    return t


def _parse_voice_out_text(text):
    """语音建单文本 → {keyword, quantity, spec_hint, unit}。

    核心策略（针对「8*25」被当数量的根因）：
      ① 先锁定规格片段（\\d+*\\d+），记录并**从文本中挖除**；
      ② 再在剩余文本里找「数字 + 量词」作为数量（无则 quantity=None）；
      ③ 剥离建单动词，残余即物料关键词；
      ④ 关键词为空时，用规格片段当关键词兜底。

    返回 quantity 为 None 表示「用户没说数量」，由人工填写（不猜、不编造）。
    """
    raw = (text or '').strip()
    normalized = _normalize_voice_text(raw)
    result = {
        'raw': raw,
        'normalized': normalized,
        'keyword': '',
        'quantity': None,
        'unit': '',
        'spec_hint': '',
        'parse_source': 'rules',
    }
    if not normalized:
        return result

    work = normalized

    # ① 锁定规格片段：8*25 / 8*25.5 / M8*25（可带字母前缀，如 M8/M10 螺纹规格）
    #    规格可能多个，取首个为主规格（用户通常只报一个规格）
    _spec_re = r'[A-Za-z]*\d+(?:\.\d+)?(?:\*\d+(?:\.\d+)?)+'
    spec_matches = re.findall(_spec_re, work)
    spec_hint = spec_matches[0] if spec_matches else ''
    result['spec_hint'] = spec_hint
    # 挖除规格，避免其数字被当数量
    work_no_spec = re.sub(_spec_re, ' ', work)

    # ② 在「无规格」文本里找「数字 + 量词」= 真实数量
    unit_alt = '|'.join(sorted(_VOICE_QUANTITY_UNITS, key=len, reverse=True))
    qty_match = re.search(r'(\d+(?:\.\d+)?)\s*(' + unit_alt + r')', work_no_spec)
    if qty_match:
        try:
            qty = float(qty_match.group(1))
        except (TypeError, ValueError):
            qty = None
        if qty is not None and qty > 0:
            result['quantity'] = qty
            result['unit'] = qty_match.group(2)
        work_no_spec = work_no_spec.replace(qty_match.group(0), ' ', 1)

    # ③ 剥离建单动词与无意义标记词
    stem = work_no_spec
    for verb in sorted(_VOICE_VERB_PREFIXES, key=len, reverse=True):
        stem = stem.replace(verb, ' ')
    # 「规格/型号/尺寸」只是引出规格的提示词，不应混入物料关键词
    for marker in ('规格', '型号', '尺寸', '那种', '这种', '的'):
        stem = stem.replace(marker, ' ')
    # 残余里的其余数字（既非规格也非带量词数量）一并剔除，避免混入关键词
    stem = re.sub(r'\d+(?:\.\d+)?', ' ', stem)
    keyword = re.sub(r'\s+', '', stem).strip()

    # ④ 关键词兜底：没有物料词时用规格当关键词
    if not keyword and spec_hint:
        keyword = spec_hint
    result['keyword'] = keyword
    return result


# ---------------------------------------------------------------------------
# WMS-VOICE-LLM-001：语音指令 LLM 解析（2026-10-03）
# 背景：正则解析器对自然语序/口语表达「有点弱智」（用户原话）——只会固定模式；
# 大模型已配置后，优先用 LLM 抽取 keyword/spec_hint/quantity/unit，
# 失败或不确定一律回退正则（R5：不确定不猜）；草稿仍需人工确认，边界不变。
# ---------------------------------------------------------------------------

_VOICE_LLM_PARSE_PROMPT = (
    '把仓库领料/出库语音指令解析成JSON。只输出一个JSON对象，不要输出其他内容。字段：'
    '{"keyword":"物料名称关键词（不含规格/数量/动词）",'
    '"spec_hint":"规格型号（如 8*25、M8、6204，无则空字符串）",'
    '"quantity":数量（数字；用户没说则为 null，禁止猜测）,'
    '"unit":"量词（个/套/盒/件/箱等，没说则空字符串）"}\n'
    '规则：①规格里的数字（如 8*25 的 8 和 25）不是数量；②数量必须带量词才采信；'
    '③领/拿/出库/我要/帮我 等动词与语气词不得混入 keyword；④不确定的字段留空或 null。\n'
    '指令：%s'
)


def _voice_llm_chat(prompt, force_model=None):
    """语音解析专用 LLM 调用：懒导入 app 层配置；未配置/异常一律返回 None（调用方回退正则）。
    force_model: 强制使用指定模型（如 'cn:deepseek-v4-pro'），用于特定场景。
    """
    try:
        _ai_llm_configured = native_api_bindings().ai_llm_configured
        _ai_llm_endpoint = native_api_bindings().ai_llm_endpoint
        _ai_llm_headers = native_api_bindings().ai_llm_headers
        _ai_llm_model = native_api_bindings().ai_llm_model
        _ai_llm_timeout_seconds = native_api_bindings().ai_llm_timeout_seconds
    except Exception:
        return None
    try:
        # 配置读取依赖 app 上下文/数据库，任何异常都按「不可用」处理（回退正则）
        if not _ai_llm_configured():
            return None
        endpoint = _ai_llm_endpoint()
        headers = _ai_llm_headers()
        model = force_model or _ai_llm_model()
        timeout = _ai_llm_timeout_seconds()
    except Exception:
        return None
    import requests as _requests

    payload = {
        'model': model,
        'messages': [
            {'role': 'system', 'content': '你是仓库语音指令解析器，只输出JSON。'},
            {'role': 'user', 'content': prompt},
        ],
        'temperature': 0.1,
        # WMS-AI-THINK-001：思考型模型推理消耗大量 token，给足头部空间避免 content 截断为空
        'max_tokens': 1500,
    }
    try:
        resp = safe_ai_post(
            endpoint,
            headers=headers,
            json=payload,
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        content = (((data.get('choices') or [{}])[0].get('message') or {}).get('content') or '').strip()
        return content or None
    except Exception:
        return None


def _parse_voice_out_text_llm(text, chat_fn=None):
    """LLM 版语音解析：返回与 _parse_voice_out_text 同构的 dict（parse_source='llm'）。

    任何一步失败/不确定（无 LLM、HTTP 异常、非 JSON、字段缺失、数量非法）都返回 None，
    由调用方回退 _parse_voice_out_text（正则）——不猜、不编造（R5）。
    chat_fn 可注入替身便于测试。
    """
    raw = (text or '').strip()
    if not raw:
        return None
    chat = chat_fn or _voice_llm_chat
    content = chat(_VOICE_LLM_PARSE_PROMPT % raw[:200])
    if not content:
        return None
    start, end = content.find('{'), content.rfind('}')
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(content[start:end + 1])
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    keyword = str(data.get('keyword') or '').strip()
    spec_hint = str(data.get('spec_hint') or '').strip()
    unit = str(data.get('unit') or '').strip()
    quantity = data.get('quantity')
    if quantity is not None:
        try:
            quantity = float(quantity)
        except (TypeError, ValueError):
            quantity = None
        else:
            if quantity <= 0:
                quantity = None
    if not keyword and not spec_hint:
        return None
    return {
        'raw': raw,
        'normalized': _normalize_voice_text(raw),
        'keyword': keyword,
        'quantity': quantity,
        'unit': unit,
        'spec_hint': spec_hint,
        'parse_source': 'llm',
    }


# 物料名词根候选：从关键词里剥离规格后，若关键词含以下词根则用词根降级搜索
_VOICE_MATERIAL_ROOTS = (
    '螺丝', '螺栓', '螺钉', '螺帽', '螺母', '垫片', '垫圈', '轴承', '弹簧',
    '接头', '法兰', '阀门', '水管', '气管', '油管', '电缆', '电线', '气管',
    '电机', '马达', '皮带', '齿轮', '链条', '手柄', '按钮', '开关', '继电器',
    '气缸', '油缸', '滤芯', '密封圈', '扎带', '标签', '胶带', '砂纸', '钻头',
)


def _voice_split_root(keyword, spec_hint=''):
    """把关键词拆成 (词根, 规格)。词根用于降级搜索，规格用于相似度排序。

    例：'8*25螺丝' → ('螺丝', '8*25')；'螺丝' → ('螺丝', '')；
        未知词 → (关键词, 规格)，保证仍可整体搜索（不丢失用户意图）。
    """
    kw = (keyword or '').strip()
    if not kw:
        return '', (spec_hint or '').strip()
    # 关键词里若已含规格（如用户说「8*25螺丝」而规格被当关键词兜底），先摘出
    inner_spec = re.findall(r'[A-Za-z]*\d+(?:\.\d+)?(?:\*\d+(?:\.\d+)?)+', kw)
    spec = inner_spec[0] if inner_spec else (spec_hint or '').strip()
    stem = re.sub(r'[A-Za-z]*\d+(?:\.\d+)?(?:\*\d+(?:\.\d+)?)+', '', kw).strip()
    # 在残余里找已知物料词根
    for root in _VOICE_MATERIAL_ROOTS:
        if root in stem:
            return root, spec
    # 没命中词根表：整体当词根（可能是「6芯电缆」这类专有叫法）
    return (stem or kw), spec


def _voice_spec_similarity(material_spec, want_spec):
    """规格相似度打分（0~100），用于多候选排序。越像分越高。

    打分维度：完全相等 > 归一化后相等 > 数字集合重合度。
    规格为空或无法解析时给低分（不淘汰，仍可被人工选中）。
    """
    want = (want_spec or '').strip().lower().replace(' ', '')
    have = (material_spec or '').strip().lower().replace(' ', '')
    if not want:
        return 0
    if not have:
        return 10
    if have == want:
        return 100
    # 归一化：去掉分隔符再比
    compact = lambda s: re.sub(r'[*x×\-/\s]', '', s)  # noqa: E731
    if compact(have) == compact(want):
        return 95
    # 数字集合重合：8*25 vs 8*30 → {8,25} ∩ {8,30} = {8} → 覆盖率 50%
    want_nums = re.findall(r'\d+(?:\.\d+)?', want)
    have_nums = re.findall(r'\d+(?:\.\d+)?', have)
    if not want_nums:
        return 20
    hit = sum(1 for n in want_nums if n in have_nums)
    if hit == 0:
        # 规格里没有匹配数字，但若一方包含另一方（如 8*25 vs M8*25*10）仍给部分分
        return 25 if (want in have or have in want) else 0
    return int(20 + 70 * hit / len(want_nums))


def _match_voice_material(keyword, spec_hint='', warehouse=None, limit=10):
    """语音关键词 → 物料匹配（**六层降级，尽量不返回空**）。

    这是「聪明的 AI」的核心：即使「8*25螺丝」整体匹配不到，也会退到用词根
    「螺丝」搜出候选、再按规格相似度排序，让用户从最可能的几个里挑，
    而不是甩一句「没听清」。

    返回 dict：
      {
        'status': 'success' | 'multiple' | 'not_found',
        'material': Material | None,          # status=success 时给出
        'matches': [{'material':..., 'score':int, 'strategy':str}, ...],
        'root': str, 'spec': str,             # 拆解结果（诊断用）
        'strategies_tried': [str, ...],       # 试过哪些层（诊断用，便于向用户解释）
      }
    """
    from models import Material
    from db import db
    from sqlalchemy.orm import joinedload

    kw = (keyword or '').strip()
    spec = (spec_hint or '').strip()
    root, spec = _voice_split_root(kw, spec)
    tried = []

    def _payload(mat, score, strategy):
        return {'material': mat, 'score': score, 'strategy': strategy}

    if not kw and not spec:
        return {'status': 'not_found', 'material': None, 'matches': [],
                'root': '', 'spec': '', 'strategies_tried': tried}

    _opts = (joinedload(Material.unit), joinedload(Material.category),
             joinedload(Material.supplier))

    # 第 1 层：别名表直查（用户上次纠正过的说法——"越用越聪明"）
    tried.append('alias')
    try:
        from models.ai import AIMaterialAlias
        _ai_material_alias_key = native_api_bindings().ai_material_alias_key
        for candidate in [c for c in (kw, root, f'{spec}{root}', f'{root}{spec}') if c]:
            alias_key = _ai_material_alias_key(candidate)
            if not alias_key:
                continue
            learned = AIMaterialAlias.query.options(
                joinedload(AIMaterialAlias.material).joinedload(Material.unit)
            ).filter_by(alias_key=alias_key, disabled=False).first()
            if learned and learned.material:
                return {'status': 'success', 'material': learned.material,
                        'matches': [_payload(learned.material, 100, 'alias')],
                        'root': root, 'spec': spec, 'strategies_tried': tried}
    except Exception:  # noqa: BLE001 - 别名表缺失不应影响主流程
        pass

    # 第 2 层：完整关键词精确 code
    tried.append('exact_code')
    mat = Material.query.options(*_opts).filter(
        db.func.lower(Material.code) == kw.lower()
    ).first()
    if mat:
        return {'status': 'success', 'material': mat,
                'matches': [_payload(mat, 100, 'exact_code')],
                'root': root, 'spec': spec, 'strategies_tried': tried}

    # 第 3 层：完整关键词模糊（code/name/spec）
    tried.append('fuzzy_full')
    like = f'%{kw}%'
    full_matches = Material.query.options(*_opts).filter(db.or_(
        Material.code.ilike(like),
        Material.name.ilike(like),
        Material.spec.ilike(like),
    )).order_by(Material.code.asc(), Material.id.asc()).limit(limit).all()
    if len(full_matches) == 1:
        return {'status': 'success', 'material': full_matches[0],
                'matches': [_payload(full_matches[0], 90, 'fuzzy_full')],
                'root': root, 'spec': spec, 'strategies_tried': tried}
    if len(full_matches) > 1:
        ranked = sorted(
            (_payload(m, _voice_spec_similarity(m.spec, spec), 'fuzzy_full')
             for m in full_matches),
            key=lambda x: (-x['score'], x['material'].code or ''),
        )
        return {'status': 'multiple', 'material': None, 'matches': ranked,
                'root': root, 'spec': spec, 'strategies_tried': tried}

    # 第 4 层：降级到词根搜索 + 规格相似度排序（**"聪明"的关键**）
    if root and root != kw:
        tried.append('root_fallback')
        rlike = f'%{root}%'
        root_matches = Material.query.options(*_opts).filter(db.or_(
            Material.code.ilike(rlike),
            Material.name.ilike(rlike),
            Material.spec.ilike(rlike),
        )).order_by(Material.code.asc(), Material.id.asc()).limit(50).all()
        if root_matches:
            ranked = sorted(
                (_payload(m, _voice_spec_similarity(m.spec, spec), 'root_fallback')
                 for m in root_matches),
                key=lambda x: (-x['score'], x['material'].code or ''),
            )[:limit]
            # 规格能对上（分>50）且唯一 → 直接算命中，省用户一次点选
            strong = [x for x in ranked if x['score'] >= 95]
            if len(strong) == 1:
                return {'status': 'success', 'material': strong[0]['material'],
                        'matches': ranked, 'root': root, 'spec': spec,
                        'strategies_tried': tried}
            return {'status': 'multiple', 'material': None, 'matches': ranked,
                    'root': root, 'spec': spec, 'strategies_tried': tried}

    # 第 5 层：仅用规格搜 spec 字段
    if spec:
        tried.append('spec_only')
        slike = f'%{spec}%'
        spec_matches = Material.query.options(*_opts).filter(
            Material.spec.ilike(slike)
        ).order_by(Material.code.asc(), Material.id.asc()).limit(limit).all()
        if spec_matches:
            ranked = [_payload(m, _voice_spec_similarity(m.spec, spec), 'spec_only')
                      for m in spec_matches]
            if len(ranked) == 1:
                return {'status': 'success', 'material': ranked[0]['material'],
                        'matches': ranked, 'root': root, 'spec': spec,
                        'strategies_tried': tried}
            return {'status': 'multiple', 'material': None, 'matches': ranked,
                    'root': root, 'spec': spec, 'strategies_tried': tried}

    # 第 6 层：AI 四级匹配（精确→name+spec→别名→唯一模糊）
    tried.append('ai_match')
    try:
        _ai_material_match_one = native_api_bindings().ai_material_match_one
        mat, reason = _ai_material_match_one(name=root or kw, spec=spec)
        if mat is not None:
            return {'status': 'success', 'material': mat,
                    'matches': [_payload(mat, 80, f'ai_{reason}')],
                    'root': root, 'spec': spec, 'strategies_tried': tried}
    except Exception:  # noqa: BLE001 - AI 匹配失败不应中断主流程
        pass

    # 全部失败：明确告知"试过什么"，不编造（符合 R5）
    return {'status': 'not_found', 'material': None, 'matches': [],
            'root': root, 'spec': spec, 'strategies_tried': tried}


def _mobile_alert_warehouse_scoped_ids(warehouse):
    """BUG-2026-10-06-001：仓库级告警"本仓业务物料" id 集合——委托统一服务。"""
    from services.warehouse_material_scope import get_warehouse_scoped_material_ids

    return get_warehouse_scoped_material_ids(warehouse)


# no-test:reason=路由注册辅助函数，能力由 native_api_* 与 mobile_api_* 各路由测试覆盖
def register_native_api_routes(app, *, bindings: NativeApiBindings):
    app.extensions[NATIVE_API_BINDINGS_KEY] = bindings
    api_role_required = bindings.api_role_required
    csrf = bindings.csrf
    mobile_api_idempotent = bindings.mobile_api_idempotent
    web_or_api_required = bindings.web_or_api_required
    web_or_api_role_required = bindings.web_or_api_role_required

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/api/csrf_refresh', methods=['POST'])
    @csrf.exempt  # 该端点本身就是为了获取新 token，不能要求带 token，否则形成鸡生蛋问题
    def api_csrf_refresh():
        from flask import current_app
        from flask_wtf.csrf import generate_csrf
        # 刷新 CSRF token
        # 用于长会话场景：客户端每 25 分钟（寿命 30 分钟）主动调用一次，
        # 更新 <meta name="csrf-token"> 标签，避免停留超过 30 分钟后所有
        # 非 GET 请求因 CSRF 失败而报错。
        # Returns: JSON: { status: 'success', csrf_token: '...' }
        # 如果全局禁用 CSRF，则直接返回空 token，由前端跳过刷新
        if not current_app.config.get('WTF_CSRF_ENABLED', True):
            return jsonify({'status': 'success', 'csrf_token': '', 'csrf_disabled': True})
        # 生成新的 CSRF token（flask_wtf 内部会自动写入 session）
        new_token = generate_csrf()
        return jsonify({'status': 'success', 'csrf_token': new_token})

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/api/login', methods=['POST'])
    @csrf.exempt
    def native_api_login():
        from datetime import datetime, timedelta
        import secrets
        from werkzeug.security import check_password_hash
        from models import ApiToken, User
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        from core.audit import get_request_ip
        add_login_log = native_api_bindings().add_login_log
        LOGIN_IP_RATE_LIMIT_PER_MINUTE = native_api_bindings().login_ip_rate_limit_per_minute()
        from rate_limit import is_rate_limited, record_failure
        # BUG-2026-08-11-001: WMS_NO_DB_TOUCH=1 时 auto_migrate_database 和
        # db.create_all 均被跳过，老数据库可能缺 user 登录安全列 / api_token 表 /
        # login_log 表，导致 /api/login 抛 OperationalError → 500 → nginx 502。
        # 在此兜底补建缺失的表/列，确保登录功能正常。
        request_ip = get_request_ip()
        rate_key = f'login_fail:{request_ip}'
        if is_rate_limited(rate_key, LOGIN_IP_RATE_LIMIT_PER_MINUTE, 60):
            return api_json_error('尝试过于频繁，请稍后再试', 429)
        _ensure_login_schema()
        try:
            payload = request.get_json(silent=True) or {}
            username = (payload.get('username') or '').strip()
            password = payload.get('password') or ''
            if not username or not password:
                return api_json_error('请输入账号和密码', 400)
            if len(username) > 80 or len(password) > 128:
                return api_json_error('用户名或密码长度不正确', 400)
            request_ip = get_request_ip()

            user = User.query.filter_by(username=username).first()
            if not user:
                record_failure(rate_key, 60)
                add_login_log(status='failed', username=username, user=user, fail_reason='api_failed')
                try:
                    db.session.commit()
                except Exception:
                    db.session.rollback()
                return api_json_error('账号或密码错误', 401)
            if not user.is_active:
                return api_json_error('账号已被禁用', 403)
            if user.is_locked_for(request_ip):
                remaining_min = user.login_lock_remaining(request_ip)
                add_login_log(status='failed', username=username, user=user,
                              fail_reason=f'locked {remaining_min}')
                try:
                    db.session.commit()
                except Exception:
                    db.session.rollback()
                return api_json_error(f'账号已锁定，请 {remaining_min} 分钟后再试', 423)
            credential_hash = user.password_hash
            if not check_password_hash(credential_hash, password):
                record_failure(rate_key, 60)
                user.increment_failed_count(request_ip)
                add_login_log(status='failed', username=username, user=user, fail_reason='api_failed')
                try:
                    db.session.commit()
                except Exception:
                    db.session.rollback()
                return api_json_error('账号或密码错误', 401)
            if user.must_change_password:
                return api_json_error('请先通过网页登录修改初始密码', 403)

            # Fence token issuance against a password event after verification.
            # Take a short user-row write lock without rewriting any password value.
            owned = User.query.filter_by(id=user.id, password_hash=credential_hash).update(
                {'login_failed_count': User.login_failed_count}, synchronize_session=False)
            if owned != 1:
                db.session.rollback()
                return api_json_error('凭据已变化，请重新登录', 401)
            db.session.expire(user)
            if not user.is_active or user.must_change_password:
                db.session.rollback()
                return api_json_error('账号状态已变化，请先通过网页登录核对', 403)
            if user.is_locked_for(request_ip):
                db.session.rollback()
                return api_json_error('账号已锁定，请稍后重试', 423)

            # BUG-2026-09-19-004：令牌哈希存储，明文仅在本响应一次性返显
            from core.auth import hash_access_token
            plaintext_token = secrets.token_urlsafe(48)
            token = ApiToken(
                token=hash_access_token(plaintext_token),
                user_id=user.id,
                expires_at=datetime.now() + timedelta(days=7),
            )
            user.last_login_at = datetime.now()
            user.last_login_ip = get_request_ip()
            user.reset_failed_count()
            add_login_log(status='success', username=username, user=user)
            db.session.add(token)
            db.session.commit()
            from services.outbound_qr_confirm import get_outbound_qr_config
            return api_json_success({
                'token': plaintext_token,
                'expires_in': 7 * 24 * 60 * 60,
                'user': {
                    'id': user.id,
                    'account_instance': _mobile_account_instance(user),
                    'username': user.username,
                    'name': user.username,
                    'role': user.role,
                },
                'capabilities': _mobile_user_capabilities(user),
                'outbound_qr_config': get_outbound_qr_config(),
            }, '登录成功')
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'/api/login 异常: {e}', exc_info=True)
            # BUG-2026-08-16-019：不把内部异常细节返回客户端，避免泄露内部路径/堆栈
            return api_json_error('登录服务异常，请稍后重试', 500)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/api/inbound', methods=['POST'])
    @csrf.exempt
    @api_role_required('warehouse')
    @mobile_api_idempotent('inbound')
    def native_api_inbound(user):
        from document_evidence import _decode_evidence, _save_evidence
        from datetime import date
        from models import InOrder, InOrderItem
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success, parse_api_lines
        from services.order_numbering import generate_order_no
        from core.settings import location_management_enabled, location_required_on_save
        from utils import parse_float_value, round_to_2_decimals
        from services.document_line_values import resolve_item_contract
        from services.stock_primitives import resolve_request_warehouse
        purchase_in_order_requires_order = native_api_bindings().purchase_in_order_requires_order
        from services.warehouse_stock_service import apply_stock_delta
        from services.mobile_inbound_service import (
            compose_other_in_remark,
            normalize_mobile_inbound_business_type,
            resolve_mobile_inbound_purpose,
        )
        from services.print_dispatch import enqueue_auto_print_job
        payload = request.get_json(silent=True) or {}
        parsed, error = parse_api_lines(payload)
        if error:
            return api_json_error(error)
        from services.entry_precision import review_mobile_decimals
        review = review_mobile_decimals(
            '扫码入库',
            [(line.get('quantity'), line.get('price')) for _, _, line in parsed],
            {'quantity': 0, 'price': 1},
            action='提交',
        )
        if review is not None:
            return review
        evidence, evidence_error = _decode_evidence(payload)
        if evidence_error:
            return api_json_error(evidence_error, 400)
        raw_business_type = (payload.get('business_type') or payload.get('type') or '').strip()
        business_type, order_prefix, bt_error = normalize_mobile_inbound_business_type(raw_business_type)
        if bt_error:
            return api_json_error(bt_error, 400)
        if business_type == '采购入库' and purchase_in_order_requires_order():
            return api_json_error('系统要求采购入库必须关联采购订单，请从采购订单下推或选单生成入库单', 403)
        warehouse, warehouse_error = resolve_request_warehouse(payload)
        if warehouse_error:
            return api_json_error(warehouse_error, 400)
        order_warehouse = warehouse.name
        document_location, location_error = _native_document_location(parsed)
        if location_error:
            return api_json_error(location_error, 400)
        if location_management_enabled() and location_required_on_save():
            for _material, _quantity, line in parsed:
                location = (line.get('location_code') or line.get('location') or '').strip()
                if not location:
                    return api_json_error('启用库位管理后，入库必须填写库位')

        # BUG-2026-09-18-008：单据头业务字段此前**一个都没读**，导致手机端
        # 提交的入库单 supplier_id / contract_no / remark 恒为空、purpose 与
        # remark 被硬编码常量占满。对照出库（native_api_outbound 读
        # contract_no/department_id/picker 并回填 contract_id/project_name）：
        # InOrder 同样有 supplier_id / customer_id / contract_id / contract_no /
        # project_name / remark 字段，PC 入库单也能填（routes/in_order.py:603），
        # 唯独移动端链路漏了整条。
        #
        # 后果不是"少个可选字段"：每日明细报表 purchase_in 的 party_key='supplier'
        # （见本文件 mobile_api_report_daily_detail），供应商为空即渲染空串，
        # 手机录的每一次采购入库在报表「供应商」列恒为空，采购对账/按供应商归集/
        # 找供应商退货全部断链；且单据 status 落 completed 后无补录入口。
        #
        # 口径与 PC 入库单（routes/in_order.py:603-610）一致：
        #   ① 传了 supplier_id 但查无此供应商 → 明确拒绝（PC 同样拒绝"请选择有效的供应商"，
        #      不能静默吞掉导致字段空着而用户以为填上了）；
        #   ② 只传了名称/编码文本 → 按 code/name 精确匹配兜底（与出库 department 文本
        #      兜底同一手法），命中即写 supplier_id；
        #   ③ 都没命中 → supplier_id 留空。
        # 注意 InOrder **没有**供应商文本列（只有 supplier_id 外键，见
        # models/documents.py），所以"未建档供应商"无法保留原文——不臆造 Supplier
        # 主数据，也不假装存下了，现场请先在主数据建档。
        from models import Contract, Department, Employee, Supplier
        supplier = None
        if business_type != '其他入库':
            supplier_id_input = payload.get('supplier_id')
            try:
                supplier_id_input = int(supplier_id_input) if supplier_id_input not in (None, '') else None
            except (TypeError, ValueError):
                supplier_id_input = None
            if supplier_id_input:
                supplier = db.session.get(Supplier, supplier_id_input)
                if supplier is None:
                    return api_json_error('请选择有效的供应商')
            if supplier is None:
                supplier_text = (payload.get('supplier') or payload.get('supplier_name') or '').strip()
                if supplier_text:
                    supplier = Supplier.query.filter(
                        db.or_(Supplier.code == supplier_text,
                               Supplier.name == supplier_text)).first()

        # 合同编号：命中合同档案回填 contract_id/project_name，未命中保留用户输入文本
        # （与 /api/outbound 同一段实现，出库已稳定运行，此处对齐而非另写一套）。
        contract_no_input = (payload.get('contract_no') or '').strip()
        contract = None
        if contract_no_input:
            contract = Contract.query.filter(
                db.func.lower(Contract.contract_no) == contract_no_input.lower()
            ).first()
        order_contract_id = contract.id if contract else None
        order_contract_no = (contract.contract_no if contract else contract_no_input) or None
        order_project_name = (contract.project_name if contract else None) or None

        # 备注（送货单号、退料部门/退料人等现场信息落点）：purpose 与 remark 不再被常量占满。
        raw_remark_input = (payload.get('remark') or '').strip()
        if business_type == '其他入库':
            dept_name = (payload.get('department') or '').strip()
            dept_id_raw = payload.get('department_id')
            if dept_id_raw not in (None, ''):
                try:
                    dept_id_val = int(dept_id_raw)
                except (TypeError, ValueError):
                    return api_json_error('退料部门参数无效', 400)
                dept_obj = db.session.get(Department, dept_id_val)
                if dept_obj is None:
                    return api_json_error('请选择有效的退料部门', 400)
                dept_name = dept_obj.name or dept_name

            returner_name = (
                payload.get('returner')
                or payload.get('picker')
                or payload.get('employee_name')
                or ''
            ).strip()
            emp_id_raw = payload.get('employee_id')
            if emp_id_raw not in (None, ''):
                try:
                    emp_id_val = int(emp_id_raw)
                except (TypeError, ValueError):
                    return api_json_error('退料人参数无效', 400)
                emp_obj = db.session.get(Employee, emp_id_val)
                if emp_obj is None:
                    return api_json_error('请选择有效的退料人', 400)
                returner_name = emp_obj.name or returner_name
                if not dept_name and getattr(emp_obj, 'department', None):
                    dept_name = emp_obj.department.name or ''

            remark_input = compose_other_in_remark(
                raw_remark_input,
                department_name=dept_name,
                returner_name=returner_name,
            )
        else:
            remark_input = raw_remark_input or 'Android原生端提交'

        order_purpose = resolve_mobile_inbound_purpose(business_type, payload.get('purpose'))

        try:
            order = InOrder(
                order_no=generate_order_no(order_prefix),
                date=date.today(),
                warehouse=order_warehouse,
                supplier_id=supplier.id if supplier else None,
                business_type=business_type,
                purpose=order_purpose,
                location=document_location,
                remark=remark_input,
                status='completed',
                operator_id=user.id,
                contract_id=order_contract_id,
                contract_no=order_contract_no,
                project_name=order_project_name,
                total_amount=0,
            )
            db.session.add(order)
            db.session.flush()
            total_amount = 0
            for material, quantity, line in parsed:
                raw_price = line.get('price')
                if raw_price in (None, ''):
                    price = round_to_2_decimals(max(0.0, float(material.price or 0)))
                else:
                    try:
                        parsed_price = float(raw_price)
                    except (TypeError, ValueError):
                        db.session.rollback()
                        return api_json_error('单价必须是大于等于0的有效数字', 400)
                    if not math.isfinite(parsed_price) or parsed_price < 0:
                        db.session.rollback()
                        return api_json_error('单价不能小于0', 400)
                    price = round_to_2_decimals(parsed_price)
                amount = round_money_product(quantity, price)
                total_amount += amount
                # BUG-2026-09-18-013：Android 扫码无逐行合同输入，明细继承单据表头合同号，
                # 否则同一合同下的扫码入库明细全部丢失合同归属。
                _c_id, _c_no, _p_name = resolve_item_contract(order)
                db.session.add(InOrderItem(
                    in_order_id=order.id,
                    material_id=material.id,
                    quantity=quantity,
                    price=price,
                    amount=amount,
                    contract_id=_c_id,
                    contract_no=_c_no,
                    project_name=_p_name,
                ))
                # P2-3：三账单点收敛。库位账同步条件与旧实现逐字等价——
                # _native_document_location 未开库位管理时返回 ''，旧 `if document_location:`
                # 与 apply_stock_delta 内部 `if location_management_enabled():` 同判。
                ok, msg = apply_stock_delta(
                    material, quantity, transaction_type='in',
                    reference_type='in_order', reference_id=order.id,
                    remark=f'Android入库 {order.order_no}',
                    warehouse=order.warehouse, location=document_location, operator_id=user.id)
                if not ok:
                    db.session.rollback()
                    return api_json_error(msg or '库存增加失败', 500)
            order.total_amount = round_to_2_decimals(total_amount)
            _save_evidence(evidence, 'in_order', order.id, user.id)
            enqueue_auto_print_job('in_order', order.id, order.warehouse,
                                   created_by=user.id, source_event='scan_inbound')
            db.session.flush()
            response = api_json_success(
                {
                    'id': order.id,
                    'order_no': order.order_no,
                    'business_type': order.business_type,
                    'purpose': order.purpose,
                },
                '入库提交成功',
            )
            from services.document_stock_audit import stage_stock_document_snapshot
            stage_stock_document_snapshot(order, deleting=False, actor=user)
            stage_document_response(response.get_json())
            db.session.commit()
            return response
        except Exception as e:
            db.session.rollback()
            app.logger.exception('Android inbound failed')
            return api_json_error('入库提交失败', 500)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/api/outbound/preflight', methods=['POST'])
    @csrf.exempt
    @api_role_required('warehouse')
    def native_api_outbound_preflight(user):
        from pydantic import BaseModel, Field, ValidationError
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success, parse_api_lines
        from services.stock_primitives import resolve_request_warehouse

        class PreflightLine(BaseModel):
            material_code: str = Field(min_length=1)
            quantity: float = Field(gt=0, le=1000000000000, allow_inf_nan=False)
            location_code: str | None = None

        class PreflightRequest(BaseModel):
            lines: list[PreflightLine] = Field(min_length=1, max_length=2000)
            warehouse: str | None = None
            warehouse_code: str | None = None
            warehouse_id: int | None = None

        try:
            payload = PreflightRequest.model_validate(request.get_json(silent=True)).model_dump()
        except ValidationError:
            return api_json_error('参数错误：请检查物料、仓库及正数数量', 400)
        parsed, error = parse_api_lines(payload)
        if error:
            return api_json_error(error, 400)
        warehouse, error = resolve_request_warehouse(payload)
        if error:
            return api_json_error(error, 400)
        error = _native_outbound_stock_error(parsed, warehouse)
        if error:
            return api_json_error(error, 400)
        return api_json_success({'warehouse_code': warehouse.code}, '库存预检通过，实际提交时再次校验')

    @app.route('/api/outbound', methods=['POST'])
    @csrf.exempt
    @api_role_required('warehouse')
    @mobile_api_idempotent('outbound')
    def native_api_outbound(user):
        from document_evidence import _decode_evidence, _save_evidence
        from datetime import date
        from models import OutOrder, OutOrderItem
        from core.settings import (
            allow_negative_stock,
            location_management_enabled,
            location_required_on_save,
        )
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success, parse_api_lines
        from services.order_numbering import generate_order_no
        from utils import parse_float_value, round_to_2_decimals
        from services.stock_primitives import resolve_request_warehouse
        from services.warehouse_stock_service import apply_stock_delta
        from services.outbound_qr_confirm import (
            MOBILE_OUTBOUND_PREFIX_MAP,
            create_direct_fallback_record,
            get_outbound_qr_config,
            normalize_mobile_outbound_type,
            validate_direct_fallback_reason,
        )
        from services.print_dispatch import enqueue_auto_print_job
        from pydantic import ValidationError
        from request_input import json_object_body
        from services.route_inputs import MobileOutboundInput
        try:
            payload = json_object_body()
            MobileOutboundInput.model_validate(payload)
        except (ValidationError, ValueError):
            return api_json_error('出库请求参数格式不正确', 400)
        business_type, bt_error = normalize_mobile_outbound_type(
            payload.get('business_type') or payload.get('type'),
            allow_legacy_fallback=True,
        )
        if bt_error:
            return api_json_error(bt_error, 400)
        qr_cfg = get_outbound_qr_config()
        if business_type == '其他出库' and not qr_cfg['other_out_allow_direct']:
            return api_json_error('系统已关闭手机端其他出库直接出库，请使用微信扫码确认出库', 403)
        if business_type == '领料单' and not qr_cfg['outbound_allow_direct_fallback']:
            return api_json_error('系统已关闭手机端生产领料直接出库，请使用微信扫码确认出库', 403)
        raw_fallback_reason = payload.get('fallback_reason')
        raw_fallback_detail = payload.get('fallback_detail')
        normalized_fallback_reason = None
        if raw_fallback_reason is not None or payload.get('require_fallback_reason'):
            normalized_fallback_reason, fb_err = validate_direct_fallback_reason(
                business_type,
                raw_fallback_reason,
                raw_fallback_detail,
            )
            if fb_err:
                return api_json_error(fb_err, 400)
        parsed, error = parse_api_lines(payload)
        if error:
            return api_json_error(error)
        from services.entry_precision import review_mobile_decimals
        review = review_mobile_decimals(
            '扫码出库',
            [(line.get('quantity'), line.get('price')) for _, _, line in parsed],
            {'quantity': 0, 'price': 1},
            action='提交',
        )
        if review is not None:
            return review
        warehouse, warehouse_error = resolve_request_warehouse(payload)
        if warehouse_error:
            return api_json_error(warehouse_error, 400)
        order_warehouse = warehouse.name
        # 合同编号（选填）：命中合同档案则回填 contract_id/project_name，
        evidence, evidence_error = _decode_evidence(payload)
        if evidence_error:
            return api_json_error(evidence_error, 400)
        document_location, location_error = _native_document_location(parsed)
        if location_error:
            return api_json_error(location_error, 400)
        # 未命中仍保留用户输入文本（与 Web 端单据头口径一致）。
        from models import Contract
        contract_no_input = (payload.get('contract_no') or '').strip()
        contract = None
        if contract_no_input:
            contract = Contract.query.filter(
                db.func.lower(Contract.contract_no) == contract_no_input.lower()
            ).first()
        order_contract_id = contract.id if contract else None
        order_contract_no = (contract.contract_no if contract else contract_no_input) or None
        order_project_name = (contract.project_name if contract else None) or None
        if location_management_enabled() and location_required_on_save():
            for _material, _quantity, line in parsed:
                location = (line.get('location_code') or line.get('location') or '').strip()
                if not location:
                    return api_json_error('启用库位管理后，出库必须填写库位')

        # F2.9（审计 §1.2 TOCTOU 高危）：并发出库必须串行化「仓库级校验 → 建单 →
        # 扣减」。SQLite 无 SELECT ... FOR UPDATE，用 BEGIN IMMEDIATE 取写锁（与
        # routes/sales.py 同式）；取锁后 _native_outbound_stock_error 重新读取，
        # 看到的是最新库存，两个并发请求不会都通过校验把同一仓扣成负数。
        # 取锁前本请求只有读操作，rollback 安全。
        if db.engine.dialect.name == 'sqlite':
            begin_native_document_write()
        stock_error = _native_outbound_stock_error(parsed, warehouse)
        if stock_error:
            db.session.rollback()
            return api_json_error(stock_error, 400)

        try:
            # 2026-09-12 领料部门/领料人：department_id 优先，department 文本
            # 按 code/name 查询兜底（与 PC 领料单 routes/mobile.py 口径一致），
            # 命中 → department_id + customer=部门名；picker → OutOrder.picker
            # 专用字段。部门不再借用 purpose 文本（purpose 固定来源标记）。
            from models import Department, Employee
            from core.audit import get_request_ip
            preset_emp = None
            raw_emp_id = payload.get('employee_id')
            if raw_emp_id not in (None, ''):
                try:
                    preset_emp = db.session.get(Employee, int(raw_emp_id))
                except (TypeError, ValueError):
                    preset_emp = None
            department = None
            department_id_input = payload.get('department_id')
            try:
                department_id_input = int(department_id_input) if department_id_input not in (None, '') else None
            except (TypeError, ValueError):
                department_id_input = None
            if department_id_input:
                department = db.session.get(Department, department_id_input)
            if department is None:
                department_text = (payload.get('department') or '').strip()
                if department_text:
                    department = Department.query.filter(
                        db.or_(Department.code == department_text,
                               Department.name == department_text)).first()
            if department is None and preset_emp is not None and preset_emp.department_id:
                department = db.session.get(Department, preset_emp.department_id)
            receiver_text = (payload.get('receiver') or '').strip() or None
            picker_text = (payload.get('picker') or '').strip() or (preset_emp.name if preset_emp else None)

            remark_input = (payload.get('remark') or '').strip()[:200]
            purpose_input = (payload.get('purpose') or '').strip()[:200]
            if not purpose_input:
                purpose_input = '其他出库' if business_type == '其他出库' else 'Android原生端提交'
            if business_type == '其他出库':
                order_customer = receiver_text or (department.name if department else None)
            else:
                order_customer = (department.name if department else receiver_text) or None
            order_prefix = MOBILE_OUTBOUND_PREFIX_MAP[business_type]
            order = OutOrder(
                order_no=generate_order_no(order_prefix),
                date=date.today(),
                customer=order_customer,
                # BUG-2026-09-10-002：手机原生端出库支持「领料单」(OU)与「其他出库」(OO)；
                # 历史 'Android扫码出库' 单据由 daily_detail 报表口径兼容命中。
                # AND-DEF-11：来源标记保留在 purpose，用户备注独立保存在 remark。
                business_type=business_type,
                warehouse=order_warehouse,
                department_id=department.id if department else None,
                picker=picker_text,
                purpose=purpose_input,
                location=document_location,
                remark=remark_input,
                status='completed',
                operator_id=user.id,
                contract_id=order_contract_id,
                contract_no=order_contract_no,
                project_name=order_project_name,
                total_amount=0,
            )
            db.session.add(order)
            db.session.flush()
            total_amount = 0
            for material, quantity, line in parsed:
                raw_price = line.get('price')
                if raw_price in (None, ''):
                    price = round_to_2_decimals(max(0.0, float(material.price or 0)))
                else:
                    try:
                        parsed_price = float(raw_price)
                    except (TypeError, ValueError):
                        db.session.rollback()
                        return api_json_error('单价必须是大于等于0的有效数字', 400)
                    if not math.isfinite(parsed_price) or parsed_price < 0:
                        db.session.rollback()
                        return api_json_error('单价不能小于0', 400)
                    price = round_to_2_decimals(parsed_price)
                amount = round_money_product(quantity, price)
                total_amount += amount
                db.session.add(OutOrderItem(
                    out_order_id=order.id,
                    material_id=material.id,
                    quantity=quantity,
                    price=price,
                    amount=amount,
                    remark=(line.get('remark') or '').strip() or None,
                    # 明细级冗余合同字段（与存量单据「表头→明细」口径一致，
                    # 报表/导出读取 item.contract_no 时无需回退表头）
                    contract_id=order_contract_id,
                    contract_no=order_contract_no,
                    project_name=order_project_name,
                ))
                # P2-3：三账单点收敛。BUG-2026-08-16-020 的「仅开库位管理时写库位账」
                # 语义由入口内部同判（关库位管理不写隐形库位账），保持向后兼容。
                location = (line.get('location_code') or line.get('location') or '').strip()
                ok, msg = apply_stock_delta(
                    material, -quantity, transaction_type='out',
                    reference_type='out_order', reference_id=order.id,
                    remark=f'Android出库 {order.order_no}',
                    warehouse=order.warehouse, location=location, operator_id=user.id)
                if not ok:
                    db.session.rollback()
                    return api_json_error(msg)
            order.total_amount = round_to_2_decimals(total_amount)
            _save_evidence(evidence, 'out_order', order.id, user.id)
            if normalized_fallback_reason:
                create_direct_fallback_record(
                    order,
                    user_id=user.id,
                    fallback_reason=normalized_fallback_reason,
                    preset_employee_id=preset_emp.id if preset_emp else None,
                    preset_picker_name=picker_text,
                    client_ip=get_request_ip(),
                    user_agent=(request.headers.get('User-Agent') or '').strip()[:300],
                )
            enqueue_auto_print_job('out_order', order.id, order.warehouse,
                                   created_by=user.id, source_event='scan_outbound')
            db.session.flush()
            response = api_json_success({
                'id': order.id,
                'order_no': order.order_no,
                'business_type': order.business_type,
                'purpose': order.purpose or '',
            }, '出库提交成功')
            from services.document_stock_audit import stage_stock_document_snapshot
            stage_stock_document_snapshot(
                order, deleting=False, actor=user,
                reason=f'未扫码直接出库（原因：{normalized_fallback_reason}）' if normalized_fallback_reason else None,
            )
            stage_document_response(response.get_json())
            db.session.commit()
            return response
        except OperationalError:
            # F2.9：BEGIN IMMEDIATE 取写锁超时（SQLite "database is locked"）或并发
            # 写冲突——可重试的瞬时冲突，返回 409 而非 500，客户端可重试。
            db.session.rollback()
            app.logger.warning('Android outbound 写锁冲突（可重试）')
            return api_json_error('当前有其他出库操作正在处理，请稍后重试', 409)
        except Exception:
            db.session.rollback()
            app.logger.exception('Android outbound failed')
            return api_json_error('出库提交失败', 500)

    # pydantic:reason=存量路由从 app.py 原样迁移，保持行为不变，pydantic 迁移另行任务
    @app.route('/api/stocktake', methods=['POST'])
    @csrf.exempt
    @api_role_required('warehouse')
    @mobile_api_idempotent('stocktake')
    def native_api_stocktake(user):
        from datetime import date
        from models import InventoryCheck, InventoryCheckScan, InventoryCheckScanItem, Material
        from services.stock_primitives import (
            _acquire_order_write_lock,
            get_default_warehouse,
            get_warehouse_stock_quantities,
        )
        from services.inventory_checks import (
            _apply_scan_to_batch,
            _create_adjustment_drafts_from_check_scan,
            _find_active_check_batch,
        )
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        from services.order_numbering import generate_order_no
        from utils import parse_float_value, round_to_2_decimals
        from core.settings import location_management_enabled
        from sqlalchemy.orm import selectinload
        from services.warehouse_validation import validate_inventory_warehouse
        payload = request.get_json(silent=True) or {}
        lines = payload.get('lines') if isinstance(payload, dict) else None
        if not isinstance(lines, list) or not lines:
            return api_json_error('盘点明细不能为空')

        from request_input import StockDocumentItemInput
        for index, line in enumerate(lines, start=1):
            try:
                if not isinstance(line, dict):
                    raise ValueError('明细格式不正确')
                counted = StockDocumentItemInput.model_validate({'actual_stock': line.get('actual_stock')})
            except (ValueError, TypeError):
                return api_json_error(f'第 {index} 行实际库存必须是有限数字且不能为负数', 400)
            if counted.actual_stock is None:
                return api_json_error(f'第 {index} 行请输入实盘数量，盘到零请填 0', 400)

        def _clean_text(val):
            return val.strip() if isinstance(val, str) else ''

        # BUG-2026-08-11-021：扫码盘点仓库必填，未填写时自动带入默认仓库
        warehouse = _clean_text(payload.get('warehouse')) or _clean_text(payload.get('warehouse_code'))
        if not warehouse:
            default_wh = get_default_warehouse()
            if default_wh:
                warehouse = default_wh.name
        if not warehouse:
            return api_json_error('请选择盘点仓库', 400)
        # INV-AUDIT-005：仓库必须存在且 active（与盘点/调整等库存单据对称）
        wh_obj, wh_err = validate_inventory_warehouse(warehouse)
        if wh_err:
            return api_json_error(wh_err, 400)
        warehouse = wh_obj.name

        from sqlalchemy.exc import OperationalError
        try:
            # INV-BATCH-001-E / BUG-2026-09-04-005：移动盘点强制选单。
            # 必须先选择 PC 端进行中的盘点单（check_id=InventoryCheck.id），
            # 明细统一 upsert 进该批次、由 PC「完成盘点」统一生成调整草稿；
            # 不再支持"无单自动建独立扫码盘点单"旁路——旧版 App（3.5.1）
            # 不带 check_id 的提交将被拒绝。
            raw_check_id = payload.get('check_id') or payload.get('checkOrderId') or ''
            try:
                check_id = int(str(raw_check_id).strip())
            except (TypeError, ValueError):
                check_id = 0
            if check_id <= 0:
                return api_json_error('请选择进行中的盘点单（在电脑端创建盘点单后选择，手机端不支持无单盘点）', 400)
            batch = db.session.get(InventoryCheck, check_id)
            if batch is None:
                return api_json_error(f'盘点单不存在：{check_id}，请刷新盘点单列表后重选', 400)
            if batch.status != 'pending':
                return api_json_error(f'盘点单 {batch.check_no} 已完结，请重新选择进行中的盘点单', 400)
            locked_batch, lock_ok = _acquire_order_write_lock(
                InventoryCheck, batch.id, 'pending',
                selectinload(InventoryCheck.items))
            if not lock_ok:
                return api_json_error(
                    f'盘点单 {batch.check_no} 正被其他操作占用（可能正在完成/反提交），请稍后重试', 409)
            batch = locked_batch
            from models import OperationLog
            from core.audit import get_request_ip
            from services.stock_primitives import resolve_inventory_warehouse_id
            if resolve_inventory_warehouse_id(batch.warehouse) != wh_obj.id:
                message = (f'盘点单 {batch.check_no} 属于仓库「{batch.warehouse}」，'
                           f'与所选盘点仓库「{warehouse}」不一致，请重新选择')
                db.session.rollback()
                return api_json_error(message, 400)
            check = InventoryCheckScan(
                check_no=generate_order_no('CS'),
                date=date.today(),
                warehouse=warehouse,
                remark=f"Android盘点：{payload.get('mode') or 'all'}",
                status='completed',
                operator_id=user.id,
                check_id=batch.id,
            )
            db.session.add(check)
            db.session.flush()
            # INV-AUDIT-003-FIX-01 / AND-DEF-07：盘点账面完全由服务端按批次冻结数或仓级账面确定，
            # 绝不采信客户端传入的 system_stock；停用物料区分既有历史盘点行（允许继续盘点）与新录入（拒绝）。
            warehouse_stock_map = get_warehouse_stock_quantities(wh_obj)
            frozen_by_material = {}
            existing_material_ids = set()
            for existing_row in sorted(batch.items, key=lambda r: r.id or 0):
                if existing_row.material_id:
                    existing_material_ids.add(existing_row.material_id)
                    frozen_by_material.setdefault(existing_row.material_id, existing_row.system_stock)
            locations_enabled = location_management_enabled()
            staged_scan_lines = []
            for index, line in enumerate(lines, start=1):
                code = _clean_text(line.get('material_code')) or _clean_text(line.get('code'))
                # 盘点区域（可选；开启库位管理时必填）：分区盘点时按"物料+区域"分行
                area = (_clean_text(line.get('area')) or _clean_text(line.get('region'))
                        or _clean_text(line.get('location')) or _clean_text(line.get('location_code')))
                if locations_enabled and not area:
                    db.session.rollback()
                    return api_json_error(f'第 {index} 行库位管理已启用，盘点差异必须填写库位/区域', 400)
                material = Material.query.filter_by(code=code).first()
                if not material:
                    db.session.rollback()
                    return api_json_error(f'第 {index} 行物料不存在：{code}')
                if (material.status or 'active') == 'inactive' and material.id not in existing_material_ids:
                    db.session.rollback()
                    return api_json_error(f'第 {index} 行物料 {code} 已停用，不能新增到盘点单', 400)
                default_book = (
                    frozen_by_material[material.id]
                    if material.id in frozen_by_material
                    else (warehouse_stock_map.get(material.id) or 0)
                )
                system_stock = round_to_2_decimals(default_book)
                from services.device_quantities import check_device_quantity
                try:
                    check_device_quantity(material, line.get('actual_stock'))
                except ValueError as error:
                    db.session.rollback()
                    return api_json_error(f'{material.code} {material.name}：{error}', 400)
                staged_scan_lines.append((material, area, system_stock, line.get('actual_stock')))

            from services.entry_precision import review_mobile_decimals
            review = review_mobile_decimals(
                '扫码盘点',
                [(raw_actual,) for _, _, _, raw_actual in staged_scan_lines],
                {'actual_stock': 0},
                action='提交',
            )
            if review is not None:
                db.session.rollback()
                return review

            for material, area, system_stock, raw_actual in staged_scan_lines:
                actual_stock = round_to_2_decimals(parse_float_value(raw_actual, 0))
                db.session.add(InventoryCheckScanItem(
                    check_scan_id=check.id,
                    material_id=material.id,
                    area=area,
                    system_stock=system_stock,
                    actual_stock=actual_stock,
                    difference=round_to_2_decimals(actual_stock - system_stock),
                ))
            # INV-BATCH-001-E：明细 upsert 进所选批次，不独立生成草稿
            error = _apply_scan_to_batch(
                batch, check, warehouse_stock_map, operator_id=user.id,
                allow_supplement=db.session().info.get('native_request') is not None)
            if error:
                db.session.rollback()
                return api_json_error(error, 400)
            data = {
                'check_no': check.check_no,
                'batch_no': batch.check_no,
                'inventory_check_id': batch.id,
                'adjustment_nos': [],
            }
            msg = f'盘点提交成功，已挂批次 {batch.check_no}'
            db.session.add(OperationLog(
                user_id=user.id,
                operation_type='手机扫码盘点',
                operation_content=f'扫码盘点单：{check.check_no}，批次：{batch.check_no}',
                target_type='inventory_check_scan',
                target_id=check.id,
                ip_address=get_request_ip(),
            ))
            db.session.flush()
            response = api_json_success(data, msg)
            stage_document_response(response.get_json())
            db.session.commit()
            return response
        except OperationalError:
            db.session.rollback()
            app.logger.warning('Android stocktake write lock contention')
            return api_json_error('盘点单正被其他操作占用，请稍后重试', 409)
        except Exception:
            db.session.rollback()
            app.logger.exception('Android stocktake failed')
            return api_json_error('盘点提交失败', 500)

    # INV-REVERT-001 / BUG-2026-09-02-003：Android 端扫码盘点单作废入口。
    # 扫码盘点创建即 completed 且此前无任何回退路径，扫错后无法纠正。
    # 按 check_no 作废（Android 提交响应 data.check_no 回传即可撤销），
    # 核心逻辑复用 app._void_check_scan：级联删除未提交调整草稿 + 状态
    # 置 void 留痕；关联调整单已提交则拒绝（先反提交调整单）。
    # Android App 接入撤销 UI 无需后端再发版。
    @app.route('/api/stocktake/void', methods=['POST'])
    @csrf.exempt
    @api_role_required('warehouse')
    def native_api_stocktake_void(user):
        from pydantic import BaseModel, Field, field_validator
        from models import InventoryCheckScan
        from services.inventory_checks import _void_check_scan
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success

        # A8：提交参数用 pydantic 输入校验（对齐 scan_submit 的契约模式）
        class StocktakeVoidRequest(BaseModel):
            check_no: str = Field(min_length=1)

            @field_validator('check_no')
            @classmethod
            def _norm(cls, v):
                v = (v or '').strip()
                if not v:
                    raise ValueError('缺少盘点单号 check_no')
                return v

        payload = request.get_json(silent=True) or {}
        try:
            req = StocktakeVoidRequest.model_validate(payload)
        except Exception as exc:
            return api_json_error(f'参数校验失败：{exc}')
        check = InventoryCheckScan.query.filter_by(check_no=req.check_no).first()
        if not check:
            return api_json_error(f'扫码盘点单不存在：{req.check_no}', 404)
        voided, deleted_nos, error, error_code = _void_check_scan(check.id, actor=user)
        if error:
            status_code = {'not_found': 404, 'forbidden': 403, 'save_failed': 500}.get(error_code, 400)
            return api_json_error(error, status_code)
        msg = f'已作废扫码盘点单：{voided.check_no}'
        if deleted_nos:
            msg += f'，同步删除未提交调整草稿：{"、".join(deleted_nos)}'
        return api_json_success(
            {
                'check_id': voided.id,
                'check_no': voided.check_no,
                'deleted_adjustment_nos': deleted_nos,
            },
            msg,
        )

    @app.route('/api/stocktake/check_orders')
    @csrf.exempt
    @api_role_required('warehouse')
    def native_api_stocktake_check_orders(user):
        """Android 盘点单选择列表（INV-BATCH-001-E）。

        返回进行中（status='pending'）的 PC 盘点单；带 warehouse 参数时按仓库
        过滤（支持名称或编码），不带则返回全部。App 扫码/识物盘点先经此接口
        选单，提交时携带所选 check_id。
        """
        from services.inventory_checks import _list_pending_check_orders
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        from services.warehouse_validation import validate_inventory_warehouse
        wh = (request.args.get('warehouse')
              or request.args.get('warehouse_code') or '').strip()
        if not wh:
            orders = _list_pending_check_orders(None)
        else:
            wh_obj, wh_err = validate_inventory_warehouse(wh)
            if wh_err:
                return api_json_error(wh_err, 400)
            orders = _list_pending_check_orders(wh_obj.name)
        return api_json_success({'orders': orders})

    # AI-MOB-CHECK-F01：Android 盘点记录回查（仅本人提交的扫码盘点单）。
    # 背景：手机盘点此前"提交即失联"——native_api_stocktake 返回后记录只挂在
    # PC 批次详情，作业员本人无从回看自己盘过哪些单、差异多少、批次与调整草稿
    # 是否被采纳，出错时无处对账。本接口按 operator_id == 当前用户过滤，
    # 只读、分页（R1）、支持仓库/状态筛选。
    @app.route('/api/mobile/stocktake/list')
    @csrf.exempt
    @api_role_required('warehouse')
    def native_api_stocktake_list(user):
        """盘点记录回查列表（Android）。

        数据源：InventoryCheckScan（手机端提交的扫码盘点单，INV-BATCH-001-E
        后均携带 check_id 挂到 PC 批次）。仅返回 operator_id == 当前登录用户
        的记录——盘点记录的可见范围是"本人经手"，跨人查看走 PC 批次详情。

        查询参数：
        - warehouse / warehouse_code / warehouse_id：按仓库筛选（名称或编码）；
          缺省不加仓库条件（回看全部经手记录，非业务写入，不受仓库必填约束）。
        - status：completed（默认，正常记录）/ void（已作废留痕）/ all。
        - page / page_size：分页，page_size 上限 MOBILE_API_PAGE_SIZE_MAX。
        - check_no：按盘点单号模糊查询。

        返回 items 每行：
        - check_no / date / warehouse / status / remark / created_at；
        - item_count 为本次扫码条数，diff_count 为批次盘齐后有净差的物料种数；
        - batch_no / batch_status：关联 PC 批次单号与状态（待盘点/已完成）；
        - adjustment_status：调整草稿审核状态——pending（待审核）/
          completed（已审核，库存已真实调整）/ cancelled（已撤回）/ 空串（批次未完成或无差异，
          尚未生成调整草稿）。INV-BATCH-001-E 后手机盘点不再独立生成草稿，
          故状态取批次（InventoryCheck）维度，与 PC「完成盘点」的口径一致。
        """
        from models import AdjustmentOrder, InventoryCheck, InventoryCheckScan
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        from services.warehouse_validation import validate_inventory_warehouse
        STOCK_COMPARE_EPSILON = native_api_bindings().stock_compare_epsilon()
        _mobile_paginate = native_api_bindings().mobile_paginate
        MOBILE_API_PAGE_SIZE_DEFAULT = native_api_bindings().mobile_api_page_size_default()
        MOBILE_API_PAGE_SIZE_MAX = native_api_bindings().mobile_api_page_size_max()
        page = request.args.get('page', 1, type=int)
        page_size = request.args.get('page_size', MOBILE_API_PAGE_SIZE_DEFAULT,
                                     type=int)
        if page_size is None or page_size <= 0:
            page_size = MOBILE_API_PAGE_SIZE_DEFAULT
        page_size = min(page_size, MOBILE_API_PAGE_SIZE_MAX)

        # 仓库筛选：提供参数时才过滤（含历史 warehouse 为空的脏数据不丢，
        # 缺省展示本人全部经手记录）
        from sqlalchemy.orm import selectinload
        from services.warehouse_scope import _warehouse_document_match_clause
        wh_name = (request.args.get('warehouse')
                   or request.args.get('warehouse_code') or '').strip()
        raw_wh_id = (request.args.get('warehouse_id') or '').strip()
        query = InventoryCheckScan.query.options(selectinload(InventoryCheckScan.items)).filter(
            InventoryCheckScan.operator_id == user.id)
        if wh_name or raw_wh_id:
            wh_obj, wh_err = validate_inventory_warehouse(wh_name, raw_wh_id or None)
            if wh_err:
                return api_json_error(wh_err, 400)
            query = query.filter(_warehouse_document_match_clause(InventoryCheckScan.warehouse, wh_obj))

        status_filter = (request.args.get('status') or 'completed').strip()
        if status_filter in ('completed', 'pending', 'void'):
            query = query.filter(InventoryCheckScan.status == status_filter)
        elif status_filter != 'all':
            return api_json_error(
                '状态筛选只支持 completed / void / all', 400)

        check_no_kw = (request.args.get('check_no') or '').strip()
        if check_no_kw:
            query = query.filter(
                InventoryCheckScan.check_no.like(f'%{check_no_kw}%'))

        # 稳定排序：同秒内创建的多条记录按 id 倒序，避免分页抖动（R1）
        query = query.order_by(InventoryCheckScan.created_at.desc(),
                               InventoryCheckScan.id.desc())
        page_data = _mobile_paginate(query, page, page_size)
        rows = page_data['items']

        # 批量预取本页涉及的批次与调整草稿，避免逐行查询（N+1）
        batch_ids = {r.check_id for r in rows if r.check_id}
        batches = {}
        if batch_ids:
            batches = {
                b.id: b for b in InventoryCheck.query.options(selectinload(InventoryCheck.items)).filter(
                    InventoryCheck.id.in_(batch_ids)).all()
            }
        # 调整草稿按批次维度（source_type='check'）聚合，另兼容 INV-BATCH-001-E
        # 之前按扫码单维度（source_type='check_scan'）生成的历史草稿
        scan_ids = {r.id for r in rows}
        adj_by_batch = {}
        adj_by_scan = {}
        if batch_ids or scan_ids:
            from sqlalchemy import or_
            conds = []
            if batch_ids:
                conds.append(db.and_(AdjustmentOrder.source_type == 'check',
                                     AdjustmentOrder.source_id.in_(batch_ids)))
            if scan_ids:
                conds.append(db.and_(AdjustmentOrder.source_type == 'check_scan',
                                     AdjustmentOrder.source_id.in_(scan_ids)))
            linked = AdjustmentOrder.query.filter(or_(*conds), AdjustmentOrder.status.is_distinct_from('deleted')).all()
            for order in linked:
                bucket = (adj_by_batch if order.source_type == 'check'
                          else adj_by_scan)
                bucket.setdefault(order.source_id, []).append(order)

        batch_diffs = {}
        for batch_id, batch in batches.items():
            differences = [row['difference'] for row in _batch_stocktake_totals(batch).values()]
            batch_diffs[batch_id] = (None if not differences or None in differences else
                                     sum(abs(diff) > STOCK_COMPARE_EPSILON for diff in differences))
        items = []
        for scan in rows:
            scan_adj = adj_by_scan.get(scan.id, [])
            batch = batches.get(scan.check_id) if scan.check_id else None
            batch_adj = adj_by_batch.get(scan.check_id, []) if scan.check_id else []
            # 批次调整优先，旧版按扫码生成的调整只归属于该次扫码。
            linked_adj = batch_adj or scan_adj
            if any(o.status == 'pending' for o in linked_adj):
                adjustment_status = 'pending'
            elif linked_adj and any(o.status == 'completed' for o in linked_adj):
                adjustment_status = 'completed'
            elif any(o.status == 'cancelled' for o in linked_adj):
                adjustment_status = 'cancelled'
            else:
                adjustment_status = ''

            item_count = len(scan.items)
            diff_count = batch_diffs.get(scan.check_id)
            items.append({
                'id': scan.id,
                'check_no': scan.check_no or '',
                'date': scan.date.isoformat() if scan.date else '',
                'warehouse': scan.warehouse or '',
                'status': scan.status or '',
                'remark': scan.remark or '',
                'created_at': (scan.created_at.strftime('%Y-%m-%d %H:%M')
                               if scan.created_at else ''),
                'item_count': item_count,
                'diff_count': diff_count,
                'batch_no': batch.check_no if batch else '',
                'batch_status': batch.status if batch else '',
                'batch_status_label': (
                    '已完成' if batch and batch.status == 'completed'
                    else ('进行中' if batch else '未挂批次')),
                'adjustment_status': adjustment_status,
            })
        return api_json_success({
            'items': items,
            'total': page_data['total'],
            'page': page_data['page'],
            'page_size': page_data['page_size'],
            'total_pages': page_data['total_pages'],
        })

    @app.route('/api/mobile/stocktake/detail')
    @csrf.exempt
    @api_role_required('warehouse')
    def native_api_stocktake_detail(user):
        """盘点记录差异明细下钻（Android，AI-APP-FIX-505）。

        列表（/api/mobile/stocktake/list）只有 item_count/diff_count 汇总，
        作业员对账时看不到"具体哪个物料、账面多少、实盘多少、差多少"。
        本端点返回单条扫码盘点单的全部明细行。

        查询参数：
        - id：InventoryCheckScan.id（必填）。

        可见范围与列表同口径：仅本人（operator_id == 当前登录用户）记录；
        不存在与他人记录同样回 404，不暴露记录是否存在。

        items 列出该次扫码的物料、规格、区域、单位与实盘。挂批次的记录另用
        batch_totals 展示同物料的冻结、实盘合计以及净差，未盘齐的量保留空值。
        历史独立扫码记录可回看该记录当时保存的账面与差异。
        """
        from sqlalchemy.orm import joinedload, selectinload
        from models import InventoryCheckScan, InventoryCheckScanItem, Material
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        STOCK_COMPARE_EPSILON = native_api_bindings().stock_compare_epsilon()
        scan_id = request.args.get('id', type=int)
        if not scan_id:
            return api_json_error('缺少参数 id', 400)
        scan = InventoryCheckScan.query.options(
            selectinload(InventoryCheckScan.items).joinedload(InventoryCheckScanItem.material).joinedload(Material.unit),
        ).filter(
            InventoryCheckScan.id == scan_id,
            InventoryCheckScan.operator_id == user.id).first()
        if scan is None:
            return api_json_error('盘点记录不存在', 404)

        items = []
        batch_totals = _batch_stocktake_totals(scan.batch) if scan.batch else {}
        material_totals = {}
        for it in (scan.items or []):
            material = it.material
            if it.material_id in batch_totals:
                material_totals[it.material_id] = {
                    'material_code': material.code if material else '',
                    'material_name': material.name if material else '',
                    **batch_totals[it.material_id],
                }
            items.append({
                'material_code': material.code if material else '',
                'material_name': material.name if material else '',
                'spec': (material.spec or '') if material else '',
                'brand': (material.brand or '') if material else '',
                'unit': (material.unit.name
                         if material and material.unit else ''),
                'area': it.area or '',
                'system_stock': None if scan.check_id else it.system_stock,
                'actual_stock': it.actual_stock or 0,
                'difference': None if scan.check_id else it.difference,
                'is_diff': not scan.check_id and abs(it.difference or 0) > STOCK_COMPARE_EPSILON,
            })
        items.sort(key=lambda row: (not row['is_diff'], row['material_code'], row['area']))

        return api_json_success({
            'id': scan.id,
            'check_no': scan.check_no or '',
            'date': scan.date.isoformat() if scan.date else '',
            'warehouse': scan.warehouse or '',
            'status': scan.status or '',
            'remark': scan.remark or '',
            'items': items,
            'batch_totals': list(material_totals.values()),
        })

    @app.route('/api/mobile/dashboard')
    @csrf.exempt
    @web_or_api_required
    def mobile_api_dashboard():
        """移动端首页概览：今日进出统计、待处理数、库存告警（按仓库隔离）。

        BUG-2026-09-10-010：多仓用户（4 个以上仓库）反馈首页"今日入库/出库"数字
        明显偏小甚至为 0——首页此前不带仓库参数、服务端一律回退默认仓库，录在其他
        仓的单据全部不计入。现与每日报表（BUG-2026-09-10-009）口径统一：
        - warehouse_id / warehouse_code / warehouse → 指定仓库（缺省提示选择仓库，
          AGENTS.md 仓库必填）
        - 显式传 `all` → 全部仓库汇总（用户主动跨仓，不是"未指定仓库"，不违反必填）
        """
        from datetime import date
        from sqlalchemy import func
        from models import InOrder, InOrderItem, Material, OutOrder, OutOrderItem, Unit
        from services.stock_primitives import (
            _material_alert_status_values,
            get_warehouse_stock_quantities,
            resolve_request_warehouse,
        )
        from services.warehouse_scope import _warehouse_document_match_clause
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        from db import db
        inventory_alert_enabled = native_api_bindings().inventory_alert_enabled
        from services.aging_return_reports import format_mobile_unit_totals
        # 全部仓库汇总模式：显式 all 才跨仓，否则仍按仓库必填规则解析
        raw_wh_param = str(request.args.get('warehouse_id')
                           or request.args.get('warehouse_code')
                           or request.args.get('warehouse') or '').strip()
        all_warehouses = raw_wh_param.lower() == 'all'
        if all_warehouses:
            warehouse, wh_err = None, None
        else:
            warehouse, wh_err = resolve_request_warehouse(request.args, allow_default=False)
            if wh_err:
                return api_json_error(wh_err, 400)
        warehouse_name = (warehouse.name or '') if warehouse else ''
        # 单仓模式加仓库条件；全部仓库模式不加（含历史 warehouse 为空的脏数据，
        # 避免漏数，R2）
        # BUG-2026-09-22-014：兼容仓库名/编码两种历史写法（R6 同根因收敛）
        wh_filters = [] if all_warehouses else [
            _warehouse_document_match_clause(InOrder.warehouse, warehouse)
        ]
        out_wh_filters = [] if all_warehouses else [
            _warehouse_document_match_clause(OutOrder.warehouse, warehouse)
        ]
        today = date.today()

        # 今日入库统计
        today_in_count = InOrder.query.filter(
            InOrder.date == today,
            InOrder.status == 'completed',
            *wh_filters,
        ).count()
        today_in_items = db.session.query(func.coalesce(func.sum(InOrderItem.quantity), 0)).join(
            InOrder, InOrderItem.in_order_id == InOrder.id
        ).filter(
            InOrder.date == today,
            InOrder.status == 'completed',
            *wh_filters,
        ).scalar() or 0
        today_in_unit_rows = db.session.query(
            func.coalesce(Unit.name, ''),
            func.coalesce(func.sum(InOrderItem.quantity), 0),
        ).join(InOrder, InOrderItem.in_order_id == InOrder.id).join(
            Material, InOrderItem.material_id == Material.id
        ).outerjoin(Unit, Material.unit_id == Unit.id).filter(
            InOrder.date == today,
            InOrder.status == 'completed',
            *wh_filters,
        ).group_by(Unit.name).all()
        today_in_unit_totals, today_in_unit_text, _ = format_mobile_unit_totals(
            {str(u or ''): float(q or 0) for u, q in today_in_unit_rows}
        )

        # 今日出库统计
        today_out_count = OutOrder.query.filter(
            OutOrder.date == today,
            OutOrder.status == 'completed',
            *out_wh_filters,
        ).count()
        today_out_items = db.session.query(func.coalesce(func.sum(OutOrderItem.quantity), 0)).join(
            OutOrder, OutOrderItem.out_order_id == OutOrder.id
        ).filter(
            OutOrder.date == today,
            OutOrder.status == 'completed',
            *out_wh_filters,
        ).scalar() or 0
        today_out_unit_rows = db.session.query(
            func.coalesce(Unit.name, ''),
            func.coalesce(func.sum(OutOrderItem.quantity), 0),
        ).join(OutOrder, OutOrderItem.out_order_id == OutOrder.id).join(
            Material, OutOrderItem.material_id == Material.id
        ).outerjoin(Unit, Material.unit_id == Unit.id).filter(
            OutOrder.date == today,
            OutOrder.status == 'completed',
            *out_wh_filters,
        ).group_by(Unit.name).all()
        today_out_unit_totals, today_out_unit_text, _ = format_mobile_unit_totals(
            {str(u or ''): float(q or 0) for u, q in today_out_unit_rows}
        )

        # 待处理入库单
        pending_in = InOrder.query.filter(
            InOrder.status == 'pending', *wh_filters
        ).count()

        # 待处理出库单
        pending_out = OutOrder.query.filter(
            OutOrder.status == 'pending', *out_wh_filters
        ).count()

        # 库存告警（按仓库级数量判定，不读全局 Material.stock）
        # AI-CI-GREEN-005-F04：两级判定（low: <= 最低库存；danger: <= 安全库存），
        # 与 PC 的 _material_low_stock_filter() / /alert 页同口径；此前只比
        # min_stock，漏掉了「低于安全库存（danger 档）但高于最低库存」这一整档。
        alert_count = 0
        if inventory_alert_enabled():
            candidates = Material.query.filter(
                Material.status != 'inactive',
                db.or_(Material.min_stock > 0, Material.reorder_point > 0),
            ).all()

            def _alerting(quantities, m):
                return _material_alert_status_values(
                    m, stock=quantities.get(m.id, 0))[3] in ('low', 'danger')

            if all_warehouses:
                # 全部仓库汇总：逐仓判定，任一仓告警即计一次
                # （同一物料在多仓告警只算一条，避免重复计数）
                from models import Warehouse as _Warehouse
                alert_material_ids = set()
                for wh in _Warehouse.query.filter_by(status='active').all():
                    quantities = get_warehouse_stock_quantities(wh)
                    # BUG-2026-10-06-001：逐仓也要套"本仓业务物料"范围过滤，
                    # 与单仓视图同口径。
                    wh_scoped = _mobile_alert_warehouse_scoped_ids(wh)
                    for m in candidates:
                        if m.id in wh_scoped and _alerting(quantities, m):
                            alert_material_ids.add(m.id)
                alert_count = len(alert_material_ids)
            else:
                quantities = get_warehouse_stock_quantities(warehouse)
                # BUG-2026-10-06-001：首页告警计数须套"本仓业务物料"范围过滤，
                # 与 /api/mobile/alert/list 同口径——否则首页计数 20 点进去
                # 空列表（铜排这类专仓物料从未进项目仓，不该计入）。
                scoped_ids = _mobile_alert_warehouse_scoped_ids(warehouse)
                alert_count = sum(
                    1 for m in candidates
                    if m.id in scoped_ids and _alerting(quantities, m))

        return api_json_success({
            'today_in_orders': today_in_count,
            'today_in_quantity': float(today_in_items),
            'today_in_unit_totals': today_in_unit_totals,
            'today_in_unit_totals_text': today_in_unit_text,
            'today_out_orders': today_out_count,
            'today_out_quantity': float(today_out_items),
            'today_out_unit_totals': today_out_unit_totals,
            'today_out_unit_totals_text': today_out_unit_text,
            'pending_in_orders': pending_in,
            'pending_out_orders': pending_out,
            'alert_count': alert_count,
            'date': today.isoformat(),
            # BUG-2026-09-10-010：回传仓库上下文，手机端可显示"当前口径是哪个仓"
            'warehouse': '全部仓库' if all_warehouses else warehouse_name,
            'warehouse_id': None if all_warehouses else (warehouse.id if warehouse else None),
            'all_warehouses': all_warehouses,
        })

    @app.route('/api/mobile/document/<document_type>/<int:order_id>/evidence')
    @csrf.exempt
    @api_role_required('warehouse', 'production')
    def native_api_document_evidence(user, document_type, order_id):
        import base64
        from models import InOrder, OutOrder
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        from document_evidence import DocumentEvidence
        model = {'in_order': InOrder, 'out_order': OutOrder}.get(document_type)
        if model is None:
            return api_json_error('不支持的单据类型', 400)
        order = db.session.get(model, order_id)
        if not order or (user.role != 'admin' and order.operator_id != user.id):
            return api_json_error('单据不存在或无权查看', 404)
        column = DocumentEvidence.in_order_id if document_type == 'in_order' else DocumentEvidence.out_order_id
        rows = DocumentEvidence.query.filter(column == order_id).order_by(DocumentEvidence.id).all()
        response = api_json_success({'items': [base64.b64encode(row.image).decode('ascii') for row in rows]})
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.route('/api/mobile/location/options')
    @csrf.exempt
    @api_role_required('warehouse', 'production')
    def native_api_location_options(user):
        from models import LocationInventory
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        from core.settings import location_management_enabled
        from services.stock_primitives import resolve_request_warehouse
        warehouse, error = resolve_request_warehouse(request.args)
        if error:
            return api_json_error(error, 400)
        enabled = location_management_enabled()
        page = max(1, request.args.get('page', 1, type=int) or 1)
        page_size = min(100, max(1, request.args.get('page_size', 100, type=int) or 100))
        query = db.session.query(LocationInventory.location).filter(
            LocationInventory.warehouse_id == warehouse.id,
            LocationInventory.location != '',
        ).distinct()
        total = query.count() if enabled else 0
        rows = query.order_by(LocationInventory.location).offset((page - 1) * page_size).limit(page_size).all() if enabled else []
        return api_json_success({
            'warehouse_code': warehouse.code, 'enabled': enabled,
            'items': [row[0] for row in rows], 'default_location': None,
            'total': total, 'page': page, 'page_size': page_size,
            'total_pages': (total + page_size - 1) // page_size,
        })

    @app.route('/api/mobile/stock/query')
    @csrf.exempt
    @web_or_api_required
    def mobile_api_stock_query():
        """移动端库存查询：多条件模糊搜索 + 分页（按仓库级数量）"""
        from datetime import datetime
        from sqlalchemy.orm import joinedload
        from models import Material, OpeningStock
        from services.stock_primitives import (
            _material_alert_status_values,
            _warehouse_ledger_quantities,
            get_warehouse_stock_quantities,
            resolve_request_warehouse,
        )
        from services.stock_predicates import _OUTBOUND_TXN_TYPES
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success, build_material_locations_map
        from core.settings import location_management_enabled
        from utils import normalize_stock_quantity, round_to_2_decimals
        MOBILE_API_PAGE_SIZE_DEFAULT = native_api_bindings().mobile_api_page_size_default()
        MOBILE_API_PAGE_SIZE_MAX = native_api_bindings().mobile_api_page_size_max()
        STOCK_COMPARE_EPSILON = native_api_bindings().stock_compare_epsilon()
        _mobile_paginate = native_api_bindings().mobile_paginate
        price_dimension_enabled = native_api_bindings().price_dimension_enabled
        # BUG-2026-08-12-004：仓库必填
        warehouse, wh_err = resolve_request_warehouse(request.args, allow_default=False)
        if wh_err:
            return api_json_error(wh_err, 400)
        keyword = (request.args.get('keyword') or request.args.get('kw') or '').strip()
        page = request.args.get('page', 1, type=int)
        page_size = request.args.get('page_size', MOBILE_API_PAGE_SIZE_DEFAULT, type=int)

        # 关键词条件只写一份：主查询与「物料档案命中数」共用（R6——两处各写一遍
        # LIKE 条件，迟早漂移成不同口径，正是 BUG-2026-09-12-005 那类问题）。
        base_query = Material.query
        if keyword:
            like = f'%{keyword}%'
            base_query = base_query.filter(db.or_(
                Material.code.like(like),
                Material.name.like(like),
                Material.spec.like(like),
                Material.brand.like(like),
                Material.purpose.like(like),
            ))

        query = base_query.options(
            joinedload(Material.unit),
            joinedload(Material.category),
            joinedload(Material.supplier),
        )

        # AI-MOB-STOCK-F02（清单 P1-1/P1-2）：按仓库级库存排序与筛选。
        #
        # 为什么不在 SQL 层排序：仓库级库存不是 Material 的列，而是由
        # get_warehouse_stock_quantities 从 LocationInventory（库位管理开）
        # 或 StockTransaction（关，且单仓时退化为全局 Material.stock）聚合而来。
        # 若在 SQL 里另写一套聚合用于 ORDER BY，一旦与上面 quantities 的口径
        # 分叉，就会出现「排序按 A 口径、显示按 B 值」的错乱——这正是
        # BUG-2026-09-12-005 那类同根因问题（R6）。故此处复用同一份 quantities。
        #
        # 为什么不能先分页再排序：那样只排当前 20 条，用户看到的是"排了序"
        # 的假象，真正的顺序依然错——比不做更糟。故带排序/筛选时改为
        # 先取全集、Python 层排序筛选、再手动切片分页。
        #
        # 默认（不带 sort / stock_filter）完全走原 SQL 分页路径，行为零变化。
        sort = (request.args.get('sort') or '').strip()
        stock_filter = (request.args.get('stock_filter') or '').strip()
        if sort and sort not in ('code_asc', 'code_desc', 'stock_asc', 'stock_desc'):
            return api_json_error(
                'sort 只支持 code_asc / code_desc / stock_asc / stock_desc', 400)
        if stock_filter and stock_filter not in ('all', 'nonzero', 'zero', 'low'):
            return api_json_error(
                'stock_filter 只支持 all / nonzero / zero / low', 400)

        query = query.order_by(Material.code.asc())

        # 仓库级数量汇总；无记录的物料按 0 处理，绝不回退全局 Material.stock
        quantities = get_warehouse_stock_quantities(warehouse)
        bins_enabled = location_management_enabled()
        # 库位行（含零）或本仓真实余额能证明归属。已用完的料还可由本仓正常出库、
        # 调出等流水证明；误收入仓后完全冲回不能把其他仓的料长期留在本仓列表。
        member_ids = {mid for mid, qty in quantities.items() if normalize_stock_quantity(qty) != 0}
        if bins_enabled:
            # 入库反提交会保留 quantity=0 的库位行。独立登记的零库位仍可列入，
            # 只有冲销流水的残留库位不能当作本仓物料。
            zero_bins = quantities.keys() - member_ids
            if zero_bins:
                ledger = _warehouse_ledger_quantities(warehouse, material_ids=zero_bins)
                member_ids.update(mid for mid in zero_bins if mid not in ledger or normalize_stock_quantity(ledger[mid]) != 0)
        issue_types = tuple(kind for kind in _OUTBOUND_TXN_TYPES if kind != 'transfer_out') + (
            'requisition', 'subcontract_issue')
        issue_and_reversals = issue_types + tuple(f'revert_{kind}' for kind in issue_types)
        # 调拨反提交会以同一来源单号交换调入、调出方向。两张独立调拨按各自净额判断。
        # 调拨和普通出库分别归集，防止历史无来源号的调入抵消同仓实际领用。
        for kinds in (issue_and_reversals, ('transfer_out', 'transfer_in', 'revert_transfer_out', 'revert_transfer_in')):
            by_document = _warehouse_ledger_quantities(warehouse, transaction_types=kinds, by_source=True)
            member_ids.update(mid for (mid, _, _), net in by_document.items() if normalize_stock_quantity(net) < 0)
        # 已建账的零期初也有明确仓库，但可能没有任何库存变动流水。
        member_ids.update(mid for mid, in db.session.query(OpeningStock.material_id).filter_by(
            warehouse_id=warehouse.id).distinct())
        query = query.filter(Material.id.in_(member_ids))

        if sort or stock_filter:
            all_materials = query.all()
            filtered = []
            for m in all_materials:
                qty = normalize_stock_quantity(quantities.get(m.id, 0))
                if stock_filter == 'nonzero' and abs(qty) < STOCK_COMPARE_EPSILON:
                    continue
                if stock_filter == 'zero' and abs(qty) >= STOCK_COMPARE_EPSILON:
                    continue
                # AI-CI-GREEN-005-F04：与库存告警页同口径 —— 走两级判定
                # （low: <= min_stock；danger: <= safety_stock），不再只比 min_stock。
                if stock_filter == 'low' and _material_alert_status_values(
                        m, stock=qty)[3] not in ('low', 'danger'):
                    continue
                filtered.append(m)
            if sort == 'stock_asc':
                # 次排序键用 code：库存相同（尤其中间一片 0）时保证分页稳定不抖动
                filtered.sort(key=lambda m: (
                    normalize_stock_quantity(quantities.get(m.id, 0)), m.code or ''))
            elif sort == 'stock_desc':
                filtered.sort(key=lambda m: (
                    -normalize_stock_quantity(quantities.get(m.id, 0)), m.code or ''))
            elif sort == 'code_desc':
                filtered.sort(key=lambda m: m.code or '', reverse=True)
            total = len(filtered)
            page, page_size = mobile_page_bounds(
                page, page_size, MOBILE_API_PAGE_SIZE_DEFAULT, MOBILE_API_PAGE_SIZE_MAX,
            )
            materials = filtered[(page - 1) * page_size: page * page_size]
            total_pages = mobile_page_count(total, page_size)
        else:
            result = _mobile_paginate(query, page, page_size)
            materials = result['items']
            total = result['total']
            page = result['page']
            page_size = result['page_size']
            total_pages = result['total_pages']

        # BUG-2026-09-12-003：列表模式与扫码（mobile_material_payload）字段对齐。
        # 此前列表接口只下发 stock/price/min_stock/reorder_point，漏了下发
        # brand 与 locations —— 扫码能看到库位、列表里看不到，作业员必须逐个
        # 点进去扫才能知道货在哪，正是列表模式本该解决的问题。
        #
        # 实现要点：
        # ① 复用 build_material_locations_map（BUG-2026-09-10-004 为消除 N+1 而引入的
        #    批量预取函数），而非逐条查询：本页最多 20~100 条物料，逐条查会产生
        #    N+1（实测 50 条物料 = 50 条 SQL，批量 IN = 1 条，快约 5.8x）。
        #    一并继承它与 /api/material/search、/api/material/all 完全一致的口径
        #    （非零、数量降序、库位升序、IN 分批 500），避免同根因在多消费点分叉（R6）。
        # ② 传入 legacy_location_names 纳入历史脏数据行（warehouse_id 为 NULL 但
        #    location 写的是本仓库名/编码）——与上方 get_warehouse_stock_quantities
        #    同口径，否则会出现「汇总库存有值但库位明细少列」的不一致（R2 第 2、3 条）。
        locations_by_material = {}
        if bins_enabled and materials:
            legacy_names = [warehouse.name] + (
                [warehouse.code] if (warehouse.code or '').strip()
                and warehouse.code != warehouse.name else []
            )
            locations_by_material = build_material_locations_map(
                [m.id for m in materials], wh_obj=warehouse,
                legacy_location_names=legacy_names,
            )

        # P1-3（清单）：空态必须能区分「物料档案里根本没这个编码」与「档案里有、
        # 但这个仓没货 / 被当前筛选排除」。原接口只回 total=0，两种情形都显示
        # 「未找到包含「xx」的物料」，作业员会误以为要去建档，实际可能只是选错
        # 了仓库或勾了"仅有货"。带上 stock_filter 后这个歧义是真实可达的：
        # keyword 命中 + stock_filter=nonzero + 本仓库存 0 → total=0 但档案里有。
        #
        # 档案命中数只看物料档案，不看仓库、不看库存，故能在 total=0 时区分两者。
        # 无关键词时 total 本身已表达全部语义，不再多查一次 COUNT。
        keyword_material_total = base_query.count() if keyword else None

        # P2-3（清单）：在线查询没有任何"数据截止时间"，作业员无法判断看到的
        # 是实时值还是几分钟前的，而查库存是要拿来决策（要不要领、领多少）的。
        # 由服务端直接格式化成 hh:mm 下发：该值只用于显示、不参与计算，交给
        # 手机端按本地时区格式化，反而会在手机时区不准时显示错的时间。
        server_time = datetime.now().strftime('%H:%M')

        show_price = price_dimension_enabled()
        return api_json_success({
            'items': [
                {
                    'id': m.id,
                    'code': m.code or '',
                    'name': m.name or '',
                    'brand': m.brand or '',
                    'spec': m.spec or '',
                    'unit': m.unit.name if m.unit else '',
                    'category': m.category.name if m.category else '',
                    'supplier': m.supplier.name if m.supplier else '',
                    'stock': normalize_stock_quantity(quantities.get(m.id, 0)),
                    'price': round_to_2_decimals(m.price or 0) if show_price else None,
                    'min_stock': m.min_stock or 0,
                    'reorder_point': m.reorder_point or 0,
                    'locations': locations_by_material.get(m.id, []),
                }
                for m in materials
            ],
            'price_dimension_enabled': show_price,
            'total': total,
            'page': page,
            'page_size': page_size,
            'total_pages': total_pages,
            'keyword_material_total': keyword_material_total,
            'server_time': server_time,
        })

    @app.route('/api/mobile/alert/list')
    @csrf.exempt
    @web_or_api_required
    def mobile_api_alert_list():
        """移动端库存告警列表：仓库级库存需要预警的物料（两级：low/danger）。"""
        from sqlalchemy.orm import joinedload
        from models import Material
        from services.stock_primitives import (
            _material_alert_status_values,
            get_warehouse_stock_quantities,
            resolve_request_warehouse,
        )
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        from db import db
        from utils import normalize_stock_quantity
        MOBILE_API_PAGE_SIZE_DEFAULT = native_api_bindings().mobile_api_page_size_default()
        MOBILE_API_PAGE_SIZE_MAX = native_api_bindings().mobile_api_page_size_max()
        inventory_alert_enabled = native_api_bindings().inventory_alert_enabled
        # BUG-2026-08-12-004：仓库必填
        warehouse, wh_err = resolve_request_warehouse(request.args, allow_default=False)
        if wh_err:
            return api_json_error(wh_err, 400)
        if not inventory_alert_enabled():
            return api_json_success({
                'items': [],
                'total': 0,
                'page': 1,
                'page_size': MOBILE_API_PAGE_SIZE_DEFAULT,
                'total_pages': 0,
            }, '库存预警未启用')

        page = request.args.get('page', 1, type=int)
        page_size = request.args.get('page_size', MOBILE_API_PAGE_SIZE_DEFAULT, type=int)
        page, page_size = mobile_page_bounds(
            page, page_size, MOBILE_API_PAGE_SIZE_DEFAULT, MOBILE_API_PAGE_SIZE_MAX,
        )

        # 仓库级数量汇总；预警判定针对解析仓库，不读全局 Material.stock
        # AI-CI-GREEN-005-F04：两级判定（low/danger），与 PC 同口径。此前只比
        # min_stock，手机端因此完全看不到「低于安全库存」的 danger 档。
        quantities = get_warehouse_stock_quantities(warehouse)
        candidates = Material.query.options(
            joinedload(Material.unit),
            joinedload(Material.category),
            joinedload(Material.supplier),
        ).filter(
            Material.status != 'inactive',
            db.or_(Material.min_stock > 0, Material.reorder_point > 0),
        ).order_by(Material.code.asc()).all()

        # BUG-2026-10-05-004：只对"本仓业务物料"告警——从未进过该仓 / 误录已冲回
        # （净流水 0 且无库位行）的物料不参与，与 PC /alert 同口径。
        # 注意：quantities 的 keys() 可能含流水聚合出的净额 0 行（误录已冲回），
        # 必须按净额>0 过滤，不能直接采信。
        # v2 判据 c：存在正常出库流水（'out'）也算本仓业务物料——真用光
        # （入 20 出 20 净 0、无库位行）与误录冲回账面相同，靠有无 out
        # 流水区分，否则真缺货被静默屏蔽（漏报回归，与 PC 端同步）。
        # BUG-2026-10-06-001：判据逻辑提取至 _mobile_alert_warehouse_scoped_ids，
        # 供 dashboard alert_count 复用，消除首页计数与列表口径不一致。
        scoped_ids = _mobile_alert_warehouse_scoped_ids(warehouse)
        candidates = [m for m in candidates if m.id in scoped_ids]

        rows = []
        for m in candidates:
            qty = normalize_stock_quantity(quantities.get(m.id, 0))
            _, min_stock, safety_stock, status = _material_alert_status_values(m, stock=qty)
            if status not in ('low', 'danger'):
                continue
            # 缺口一律按「安全库存」算：补货目标是把库存拉回预警线之上，
            # 而不是只拉回红线（最低库存）之上。
            rows.append((m, qty, min_stock, safety_stock, status,
                         max(0.0, safety_stock - qty)))
        rows.sort(key=lambda r: (0 if r[4] == 'low' else 1, -r[5], r[0].code or ''))

        total = len(rows)
        page_rows = rows[(page - 1) * page_size: page * page_size]

        return api_json_success({
            'items': [
                {
                    'id': m.id,
                    'code': m.code or '',
                    'name': m.name or '',
                    'spec': m.spec or '',
                    'unit': m.unit.name if m.unit else '',
                    'stock': qty,
                    'min_stock': min_stock or 0,
                    'reorder_point': m.reorder_point or 0,
                    # AI-CI-GREEN-005-F04：下发计算值安全库存，手机端不必自行解释
                    'safety_stock': safety_stock or 0,
                    'status': status,
                    'gap': gap,
                }
                for m, qty, min_stock, safety_stock, status, gap in page_rows
            ],
            'total': total,
            'page': page,
            'page_size': page_size,
            'total_pages': mobile_page_count(total, page_size),
        })

    @app.route('/api/mobile/in_order/list')
    @csrf.exempt
    @web_or_api_required
    def mobile_api_in_order_list():
        """移动端入库单列表：分页 + 状态筛选（按仓库隔离）"""
        from sqlalchemy.orm import joinedload
        from models import InOrder, InOrderItem, Material
        from services.mobile_payloads import _in_order_payload, api_json_success
        from services.warehouse_scope import _warehouse_document_match_clause
        from core.responses import api_json_error
        from services.stock_primitives import resolve_request_warehouse
        MOBILE_API_PAGE_SIZE_DEFAULT = native_api_bindings().mobile_api_page_size_default()
        _mobile_paginate = native_api_bindings().mobile_paginate
        # BUG-2026-08-12-004：仓库必填
        warehouse, wh_err = resolve_request_warehouse(request.args)
        if wh_err:
            return api_json_error(wh_err, 400)
        page = request.args.get('page', 1, type=int)
        page_size = request.args.get('page_size', MOBILE_API_PAGE_SIZE_DEFAULT, type=int)
        status = (request.args.get('status') or '').strip()
        keyword = (request.args.get('keyword') or '').strip()

        query = InOrder.query.options(
            joinedload(InOrder.operator),
            joinedload(InOrder.items).joinedload(InOrderItem.material),
        ).filter(
            # BUG-2026-09-22-014：兼容仓库名/编码两种历史写法（R6 同根因收敛）
            _warehouse_document_match_clause(InOrder.warehouse, warehouse))

        if status and status in ('pending', 'completed'):
            query = query.filter(InOrder.status == status)
        if keyword:
            like = f'%{keyword}%'
            query = query.filter(InOrder.order_no.like(like))

        query = query.order_by(InOrder.created_at.desc(), InOrder.id.desc())

        result = _mobile_paginate(query, page, page_size)
        orders = result['items']
        from flask_login import current_user
        from utils import round_to_2_decimals
        get_bearer_user = native_api_bindings().get_bearer_user
        from services.document_edit_guard import document_row_revision
        actor = current_user if current_user.is_authenticated else get_bearer_user()
        actor_id = actor.id if actor and getattr(actor, 'id', None) else None

        def _attach_in_rev(o):
            item = _in_order_payload(o)
            item['total_quantity'] = round_to_2_decimals(sum((ln.quantity or 0) for ln in (o.items or [])))
            if o.status == 'pending' and actor_id is not None:
                item['document_revision'] = document_row_revision('in_order', o, user_id=actor_id)
            return item

        return api_json_success({
            'items': [_attach_in_rev(o) for o in orders],
            'total': result['total'],
            'page': result['page'],
            'page_size': result['page_size'],
            'total_pages': result['total_pages'],
        })

    @app.route('/api/mobile/in_order/<int:order_id>')
    @csrf.exempt
    @web_or_api_required
    def mobile_api_in_order_detail(order_id):
        """移动端入库单详情（按仓库隔离，跨仓返回 404）"""
        from sqlalchemy.orm import joinedload
        from flask_login import current_user
        from models import InOrder, InOrderItem, Material, Unit
        from services.mobile_payloads import _in_order_detail_payload, api_json_success
        from services.warehouse_scope import _warehouse_document_match_clause
        from core.responses import api_json_error
        from services.stock_primitives import resolve_request_warehouse
        from utils import round_to_2_decimals
        get_bearer_user = native_api_bindings().get_bearer_user
        from services.document_edit_guard import document_row_revision
        # BUG-2026-08-12-004：仓库必填
        warehouse, wh_err = resolve_request_warehouse(request.args)
        if wh_err:
            return api_json_error(wh_err, 400)
        order = InOrder.query.options(
            joinedload(InOrder.operator),
            joinedload(InOrder.supplier),
            joinedload(InOrder.items).joinedload(InOrderItem.material).joinedload(Material.unit),
        ).filter(InOrder.id == order_id,
                 _warehouse_document_match_clause(InOrder.warehouse, warehouse)).one_or_none()

        if order is None:
            return api_json_error('入库单不存在', 404)

        payload = _in_order_detail_payload(order)
        payload['total_quantity'] = round_to_2_decimals(sum((ln.quantity or 0) for ln in (order.items or [])))
        actor = current_user if current_user.is_authenticated else get_bearer_user()
        if order.status == 'pending' and actor and getattr(actor, 'id', None):
            payload['document_revision'] = document_row_revision('in_order', order, user_id=actor.id)
        return api_json_success(payload)

    @app.route('/api/mobile/out_order/list')
    @csrf.exempt
    @web_or_api_required
    def mobile_api_out_order_list():
        """移动端出库单列表：分页 + 状态筛选（按仓库隔离）"""
        from sqlalchemy.orm import joinedload
        from flask_login import current_user
        from models import OutOrder, OutOrderItem, Material
        from services.mobile_payloads import _out_order_payload, api_json_success
        from services.warehouse_scope import _warehouse_document_match_clause
        from core.responses import api_json_error
        from services.stock_primitives import resolve_request_warehouse
        from utils import round_to_2_decimals
        MOBILE_API_PAGE_SIZE_DEFAULT = native_api_bindings().mobile_api_page_size_default()
        _mobile_paginate = native_api_bindings().mobile_paginate
        get_bearer_user = native_api_bindings().get_bearer_user
        from services.document_edit_guard import document_row_revision
        # BUG-2026-08-12-004：仓库必填
        warehouse, wh_err = resolve_request_warehouse(request.args)
        if wh_err:
            return api_json_error(wh_err, 400)
        page = request.args.get('page', 1, type=int)
        page_size = request.args.get('page_size', MOBILE_API_PAGE_SIZE_DEFAULT, type=int)
        status = (request.args.get('status') or '').strip()
        keyword = (request.args.get('keyword') or '').strip()

        query = OutOrder.query.options(
            joinedload(OutOrder.operator),
            joinedload(OutOrder.department),
            joinedload(OutOrder.items).joinedload(OutOrderItem.material),
        ).filter(
            # BUG-2026-09-22-014：兼容仓库名/编码两种历史写法（R6 同根因收敛）
            _warehouse_document_match_clause(OutOrder.warehouse, warehouse))

        if status and status in ('pending', 'completed'):
            query = query.filter(OutOrder.status == status)
        if keyword:
            like = f'%{keyword}%'
            query = query.filter(OutOrder.order_no.like(like))

        query = query.order_by(OutOrder.created_at.desc(), OutOrder.id.desc())

        result = _mobile_paginate(query, page, page_size)
        orders = result['items']
        actor = current_user if current_user.is_authenticated else get_bearer_user()
        actor_id = actor.id if actor and getattr(actor, 'id', None) else None

        def _attach_out_rev(o):
            item = _out_order_payload(o)
            item['total_quantity'] = round_to_2_decimals(sum((ln.quantity or 0) for ln in (o.items or [])))
            if o.status == 'pending' and actor_id is not None:
                item['document_revision'] = document_row_revision('out_order', o, user_id=actor_id)
            return item

        return api_json_success({
            'items': [_attach_out_rev(o) for o in orders],
            'total': result['total'],
            'page': result['page'],
            'page_size': result['page_size'],
            'total_pages': result['total_pages'],
        })

    @app.route('/api/mobile/out_order/<int:order_id>')
    @csrf.exempt
    @web_or_api_required
    def mobile_api_out_order_detail(order_id):
        """移动端出库单详情（按仓库隔离，跨仓返回 404）"""
        from sqlalchemy.orm import joinedload
        from flask_login import current_user
        from models import OutOrder, OutOrderItem, Material, Unit
        from services.mobile_payloads import _out_order_detail_payload, api_json_success
        from services.warehouse_scope import _warehouse_document_match_clause
        from core.responses import api_json_error
        from services.stock_primitives import resolve_request_warehouse
        from utils import round_to_2_decimals
        get_bearer_user = native_api_bindings().get_bearer_user
        from services.document_edit_guard import document_row_revision
        # BUG-2026-08-12-004：仓库必填
        warehouse, wh_err = resolve_request_warehouse(request.args)
        if wh_err:
            return api_json_error(wh_err, 400)
        order = OutOrder.query.options(
            joinedload(OutOrder.operator),
            joinedload(OutOrder.department),
            joinedload(OutOrder.items).joinedload(OutOrderItem.material).joinedload(Material.unit),
        ).filter(OutOrder.id == order_id,
                 _warehouse_document_match_clause(OutOrder.warehouse, warehouse)).one_or_none()

        if order is None:
            return api_json_error('出库单不存在', 404)

        payload = _out_order_detail_payload(order)
        payload['total_quantity'] = round_to_2_decimals(sum((ln.quantity or 0) for ln in (order.items or [])))
        actor = current_user if current_user.is_authenticated else get_bearer_user()
        if order.status == 'pending' and actor and getattr(actor, 'id', None):
            payload['document_revision'] = document_row_revision('out_order', order, user_id=actor.id)
        return api_json_success(payload)

    @app.route('/api/mobile/contracts')
    @csrf.exempt
    @web_or_api_required
    def mobile_api_contracts_search():
        """移动端合同编号模糊搜索（出库单等选填合同字段的快速匹配）。

        keyword 片段大小写不敏感包含匹配 contract_no / project_name：
        如输入 0709 可匹配 HD260709。仅返回启用状态合同，最多 20 条。
        """
        from models import Contract
        from services.mobile_payloads import api_json_success
        keyword = (request.args.get('keyword') or request.args.get('q') or '').strip()
        query = Contract.query.filter(Contract.status == 'active')
        if keyword:
            like = f'%{keyword}%'
            query = query.filter(db.or_(
                Contract.contract_no.ilike(like),
                Contract.project_name.ilike(like),
            ))
        contracts = query.order_by(Contract.contract_no).limit(20).all()
        return api_json_success({
            'items': [{
                'id': c.id,
                'contract_no': c.contract_no or '',
                'project_name': c.project_name or '',
            } for c in contracts]
        })

    @app.route('/api/mobile/report/daily_detail')
    @csrf.exempt
    @web_or_api_role_required('warehouse', 'finance', 'purchase', 'sales', 'production')
    def mobile_api_report_daily_detail():
        """移动端每日明细报表：按日期 + 业务类型查看明细行（默认按仓库隔离）。

        供手机端报表页使用：
        - type=purchase_in  → 当日采购入库单明细
        - type=requisition  → 当日领料单明细
        - warehouse_id / warehouse_code / warehouse → 指定仓库（缺省提示选择仓库，
          AGENTS.md 仓库必填）；显式传 `all` 表示**全部仓库汇总**（用户主动跨仓，
          不是"未指定仓库"，不违反仓库必填规则）
        仅统计已完成单据；汇总基于全集（不受分页影响）。
        """
        from datetime import date as _date, datetime as _dt
        from sqlalchemy import func
        from sqlalchemy.orm import joinedload
        from models import InOrder, InOrderItem, Material, OutOrder, OutOrderItem, Unit
        from services.warehouse_scope import _warehouse_document_match_clause
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        from utils import normalize_stock_quantity, round_to_2_decimals
        from services.stock_primitives import resolve_request_warehouse
        MOBILE_API_PAGE_SIZE_DEFAULT = native_api_bindings().mobile_api_page_size_default()
        _mobile_paginate = native_api_bindings().mobile_paginate
        price_dimension_enabled = native_api_bindings().price_dimension_enabled
        from services.aging_return_reports import format_mobile_unit_totals
        # BUG-2026-09-10-009：多仓用户（4 个以上仓库）反馈日报"查不到今天的记录"——
        # 手机报表页此前没有仓库参数，服务端一律回退默认仓库，录在其他仓的单据全部
        # 看不到。现支持显式指定仓库，以及 warehouse_id=all 的全部仓库汇总。
        raw_wh_param = str(request.args.get('warehouse_id')
                           or request.args.get('warehouse_code')
                           or request.args.get('warehouse') or '').strip()
        all_warehouses = raw_wh_param.lower() == 'all'
        if all_warehouses:
            warehouse, wh_err = None, None
        else:
            warehouse, wh_err = resolve_request_warehouse(request.args, allow_default=False)
            if wh_err:
                return api_json_error(wh_err, 400)

        TYPE_DEFS = {
            'purchase_in': {
                'label': '采购入库', 'order_model': InOrder, 'item_model': InOrderItem,
                'join_cond': InOrderItem.in_order_id == InOrder.id,
                'business_types': ('采购入库',), 'match_null_type': False,
                'party_key': 'supplier',
            },
            'requisition': {
                'label': '领料单', 'order_model': OutOrder, 'item_model': OutOrderItem,
                'join_cond': OutOrderItem.out_order_id == OutOrder.id,
                # BUG-2026-09-10-001：手机原生端 /api/outbound 历史上固定写
                # business_type='Android扫码出库'，严格等值 '领料单' 会让手机扫的
                # 出库在每日报表里一条都不出现（首页"今日出库"却显示有数，口径自相
                # 矛盾）。改为业务类型集合匹配，并兼容历史脏数据（类型为空按领料计，
                # 与 PC 领料单列表 out_order_list 口径一致）。
                'business_types': ('领料单', 'Android扫码出库'), 'match_null_type': True,
                'party_key': 'department',
            },
        }
        report_type = (request.args.get('type') or '').strip()
        cfg = TYPE_DEFS.get(report_type)
        if cfg is None:
            return api_json_error('报表类型无效，支持 purchase_in（采购入库）/ requisition（领料单）', 400)

        raw_date = (request.args.get('date') or '').strip()
        if raw_date:
            try:
                target_date = _dt.strptime(raw_date, '%Y-%m-%d').date()
            except ValueError:
                return api_json_error('日期格式无效，应为 YYYY-MM-DD', 400)
        else:
            target_date = _date.today()
        if target_date > _date.today():
            return api_json_error('date 不能晚于今天', 400)

        page = request.args.get('page', 1, type=int)
        page_size = request.args.get('page_size', MOBILE_API_PAGE_SIZE_DEFAULT, type=int)

        OrderModel, ItemModel = cfg['order_model'], cfg['item_model']
        wh_name = (warehouse.name or '') if warehouse else ''
        # 业务类型口径：集合匹配 +（可选）空类型兜底，见 TYPE_DEFS 注释。
        if report_type == 'requisition':
            type_filter = OutOrder.requisition_filter()
        else:
            type_conds = [OrderModel.business_type == bt for bt in cfg['business_types']]
            if cfg['match_null_type']:
                type_conds.append(OrderModel.business_type.is_(None))
            type_filter = db.or_(*type_conds) if len(type_conds) > 1 else type_conds[0]
        # 全部仓库模式不加仓库条件（含历史 warehouse 为空的脏数据，避免漏数，R2）；
        # 单仓模式兼容历史仓库编码/名称两种写法（AUD-011a / R6 同根因收敛）。
        wh_filters = [] if all_warehouses else [_warehouse_document_match_clause(OrderModel.warehouse, warehouse)]
        base_filters = wh_filters + [
            type_filter,
            OrderModel.status == 'completed',
            OrderModel.date == target_date,
        ]

        # 汇总基于全集：单据数 / 明细数 / 总数量 / 总金额
        agg = db.session.query(
            func.count(ItemModel.id),
            func.coalesce(func.sum(ItemModel.quantity), 0.0),
            func.coalesce(func.sum(ItemModel.amount), 0.0),
            func.count(func.distinct(OrderModel.id)),
        ).join(OrderModel, cfg['join_cond']).join(
            Material, ItemModel.material_id == Material.id
        ).filter(*base_filters).one()
        unit_rows = db.session.query(
            func.coalesce(Unit.name, ''),
            func.coalesce(func.sum(ItemModel.quantity), 0.0),
        ).join(OrderModel, cfg['join_cond']).join(
            Material, ItemModel.material_id == Material.id
        ).outerjoin(Unit, Material.unit_id == Unit.id).filter(
            *base_filters
        ).group_by(Unit.name).all()
        dd_unit_totals, dd_unit_totals_text, dd_mixed_units = format_mobile_unit_totals(
            {str(u or ''): float(q or 0) for u, q in unit_rows}
        )
        show_price = price_dimension_enabled()

        if report_type == 'purchase_in':
            query = (ItemModel.query
                     .join(InOrder, InOrderItem.in_order_id == InOrder.id)
                     .join(Material, ItemModel.material_id == Material.id)
                     .options(
                         joinedload(InOrderItem.in_order).joinedload(InOrder.supplier),
                         joinedload(InOrderItem.in_order).joinedload(InOrder.operator),
                         joinedload(InOrderItem.material).joinedload(Material.unit),
                     )
                     .filter(*base_filters)
                     .order_by(InOrder.order_no.desc(), InOrderItem.id.desc()))
        else:
            query = (ItemModel.query
                     .join(OutOrder, OutOrderItem.out_order_id == OutOrder.id)
                     .join(Material, ItemModel.material_id == Material.id)
                     .options(
                         joinedload(OutOrderItem.out_order).joinedload(OutOrder.department),
                         joinedload(OutOrderItem.out_order).joinedload(OutOrder.operator),
                         joinedload(OutOrderItem.material).joinedload(Material.unit),
                     )
                     .filter(*base_filters)
                     .order_by(OutOrder.order_no.desc(), OutOrderItem.id.desc()))

        result = _mobile_paginate(query, page, page_size)
        rows = []
        for item in result['items']:
            order = item.in_order if report_type == 'purchase_in' else item.out_order
            material = item.material
            party = order.supplier if report_type == 'purchase_in' else order.department
            rows.append({
                'order_id': order.id,
                'order_no': order.order_no or '',
                'date': order.date.isoformat() if order.date else '',
                # BUG-2026-09-10-009：全部仓库汇总模式下必须能看出每行属于哪个仓
                'warehouse': order.warehouse or '',
                'material_code': material.code if material else '',
                'material_name': material.name if material else '',
                # BUG-2026-08-24-007：material.spec 列可空，显式 null 会让 Gson
                # （绕过构造器默认值）把 App 端非空字段置 null 引发 NPE，统一兜底为 ''
                'spec': (material.spec if material else '') or '',
                'unit': material.unit.name if material and material.unit else '',
                'quantity': normalize_stock_quantity(item.quantity or 0),
                'price': round_to_2_decimals(item.price or 0) if show_price else None,
                'amount': round_to_2_decimals(item.amount or 0) if show_price else None,
                cfg['party_key']: party.name if party else '',
                'operator': order.operator.username if order.operator else '',
                # 手机端报表展示合同编号（明细级优先，回退单据头）
                'contract_no': (item.contract_no or order.contract_no or ''),
                'remark': item.remark or '',
            })

        # 诊断信息（BUG-2026-09-10-001）：报表只统计「已完成」单据，而 PC 端入库/出库
        # 保存后默认是 pending（需人工点完成），手机端因此表现为"今天的记录查不到"
        # 却没有任何线索。这里回传查询仓库、服务器当天日期、待完成单据数、以及当天
        # 该仓已完成但业务类型不在本报表口径内的单据分布，供手机端给出明确提示。
        pending_orders = OrderModel.query.filter(
            *wh_filters,
            type_filter,
            OrderModel.date == target_date,
            db.or_(OrderModel.status != 'completed', OrderModel.status.is_(None)),
        ).count()
        other_type_orders = []
        for biz_type, order_cnt in db.session.query(
            OrderModel.business_type, func.count(func.distinct(OrderModel.id))
        ).filter(
            *wh_filters,
            OrderModel.date == target_date,
            OrderModel.status == 'completed',
            ~type_filter,
        ).group_by(OrderModel.business_type).all():
            if order_cnt:
                other_type_orders.append({
                    'business_type': biz_type or '未填写',
                    'orders': order_cnt,
                })
        other_type_orders.sort(key=lambda row: (-row['orders'], row['business_type']))
        matched_types = list(cfg['business_types'])
        if cfg['match_null_type']:
            matched_types.append('未填写')

        return api_json_success({
            'date': target_date.isoformat(),
            'type': report_type,
            'type_label': cfg['label'],
            'warehouse': '全部仓库' if all_warehouses else wh_name,
            'warehouse_id': None if all_warehouses else (warehouse.id if warehouse else None),
            'all_warehouses': all_warehouses,
            'price_dimension_enabled': show_price,
            'server_today': _date.today().isoformat(),
            'diagnostics': {
                'business_types': matched_types,
                'pending_orders': pending_orders,
                'other_type_orders': other_type_orders,
            },
            'summary': {
                'order_count': agg[3],
                'item_count': agg[0],
                'quantity': round_to_2_decimals(agg[1]),
                'amount': round_to_2_decimals(agg[2]) if show_price else None,
                'unit_totals': dd_unit_totals,
                'unit_totals_text': dd_unit_totals_text,
                'mixed_units': dd_mixed_units,
            },
            'items': rows,
            'total': result['total'],
            'page': result['page'],
            'page_size': result['page_size'],
            'total_pages': result['total_pages'],
        })

    @app.route('/api/mobile/report/stock_daily')
    @csrf.exempt
    @web_or_api_role_required('warehouse', 'finance', 'purchase', 'sales', 'production')
    def mobile_api_report_stock_daily():
        """移动端库存日报（AI-MOB-RPT-F02）：按仓库查看当天各物料结存明细。

        口径：结存 = get_warehouse_stock_quantities(warehouse) 的仓库级当前库存，
        无记录物料按 0 处理，绝不回退全局 Material.stock（A11/R2）。
        仓库必填（AGENTS.md §二，resolve_request_warehouse 缺省回退默认仓）；
        不支持全部仓库汇总——结存跨仓无意义，避免误导（用户明确"按仓来查询"）。
        汇总（summary）基于过滤后全集，与分页解耦（R1）；只读，无任何写操作。

        AI-MOB-RPT-F03（需求 2026-09-17）口径扩展：
        - date 参数（yyyy-MM-dd，默认今天）：历史某天结存 = 当前结存 − 该日之后
          归属该仓的流水增量（流水为事实来源，归属与 get_warehouse_stock_quantities
          逐条一致，R6）；未来日期与非法格式 → 400。
        - 明细只出结存 > 0 的物料（用户口径"显示库存大于 0 的物料"）；
          零/负库存种数仍计入 summary.zero_materials 供参考。
        - generated_at：今天 = 当前 hh:mm；历史日期 = 23:59（当天收市语义）。
        """
        from decimal import Decimal
        from datetime import date as _date, datetime as _dt, timedelta as _td
        from sqlalchemy.orm import joinedload
        from models import Material, StockTransaction, Warehouse
        from services.stock_primitives import (
            ReportFilterError,
            _filter_txn_list_by_warehouse_scope,
            get_warehouse_stock_quantities,
            resolve_request_warehouse,
        )
        from services.ledger_references import _ledger_document_date_map
        from services.report_filters import _warehouse_scoped_txn_condition
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        from core.settings import location_management_enabled
        from utils import normalize_stock_quantity, round_to_2_decimals
        MOBILE_API_PAGE_SIZE_DEFAULT = native_api_bindings().mobile_api_page_size_default()
        MOBILE_API_PAGE_SIZE_MAX = native_api_bindings().mobile_api_page_size_max()
        _begin_report_read = native_api_bindings().begin_report_read
        from services.aging_return_reports import format_mobile_unit_totals

        warehouse, wh_err = resolve_request_warehouse(request.args, allow_default=False)
        if wh_err:
            return api_json_error(wh_err, 400)

        keyword = (request.args.get('keyword') or request.args.get('kw') or '').strip()
        sort = (request.args.get('sort') or 'code_asc').strip()
        if sort not in ('code_asc', 'code_desc', 'stock_asc', 'stock_desc'):
            return api_json_error(
                'sort 只支持 code_asc / code_desc / stock_asc / stock_desc', 400)

        # AI-MOB-RPT-F03：date 参数校验（默认今天；非法格式/未来日期 → 400）
        date_str = (request.args.get('date') or '').strip()
        today = _date.today()
        query_date = today
        if date_str:
            try:
                query_date = _dt.strptime(date_str, '%Y-%m-%d').date()
            except ValueError:
                return api_json_error('date 格式须为 yyyy-MM-dd', 400)
        if query_date > today:
            return api_json_error('date 不能晚于今天', 400)

        page = request.args.get('page', 1, type=int)
        page_size = request.args.get('page_size', MOBILE_API_PAGE_SIZE_DEFAULT, type=int)

        query = Material.query.options(
            joinedload(Material.unit),
            joinedload(Material.category),
        )
        if keyword:
            like = f'%{keyword}%'
            query = query.filter(db.or_(
                Material.code.like(like),
                Material.name.like(like),
                Material.spec.like(like),
            ))

        # 与 /api/mobile/stock/query 排序路径同模式：汇总与排序都基于同一份
        # quantities（R6 防口径分叉）；summary 需要全集数字，故统一走
        # 「取全集 → Python 层计算/排序 → 手动切片分页」，不做先分页后排序的假象。
        _begin_report_read()
        try:
            materials = query.all()
            matched_ids = {m.id for m in materials}
            quantities = get_warehouse_stock_quantities(warehouse)
            # 统一回推业务日期严格晚于 query_date 的本仓流水净额（含今日预录未来日期单据）。
            delta = {}
            if matched_ids:
                single_wh_fallback = not location_management_enabled() and Warehouse.query.count() == 1
                if single_wh_fallback:
                    loc_names, wh_cond, wid = [], None, warehouse.id
                else:
                    wh_filters = {
                        'warehouse': warehouse.name or '',
                        'warehouse_id': warehouse.id,
                        'warehouse_code': warehouse.code or '',
                    }
                    loc_names, wh_cond, wid = _warehouse_scoped_txn_condition(wh_filters)
                txn_query = StockTransaction.query
                if wh_cond is not None:
                    txn_query = txn_query.filter(wh_cond)
                if keyword and len(matched_ids) <= 300:
                    txn_query = txn_query.filter(StockTransaction.material_id.in_(matched_ids))
                verify_scope = set(loc_names) | {warehouse.name or '', warehouse.code or ''}
                delta_dec = {}
                last_id = 0
                while True:
                    batch = txn_query.filter(StockTransaction.id > last_id).order_by(StockTransaction.id).limit(1000).all()
                    if not batch:
                        break
                    last_id = batch[-1].id
                    if not single_wh_fallback:
                        batch = _filter_txn_list_by_warehouse_scope(
                            batch, loc_names, wid, verify_transfer_scope=verify_scope
                        )
                    dates = _ledger_document_date_map(batch)
                    for txn in batch:
                        if txn.material_id not in matched_ids:
                            continue
                        txn_date = dates.get(txn.id) or (txn.created_at or _dt.min).date()
                        if txn_date > query_date:
                            mid = txn.material_id
                            delta_dec[mid] = delta_dec.get(mid, Decimal(0)) + Decimal(str(txn.quantity or 0))
                delta = {mid: float(val) for mid, val in delta_dec.items()}
        except ReportFilterError as exc:
            return api_json_error(str(exc), 400)
        rows = []
        total_qty = 0.0
        in_stock_count = 0
        zero_count = 0
        negative_count = 0
        unit_qty_map = {}
        for m in materials:
            qty = normalize_stock_quantity(
                quantities.get(m.id, 0) - delta.get(m.id, 0))
            # F03 用户口径：只展示结存 > 0 的物料；零/负库存只计入 summary
            if qty > 0:
                in_stock_count += 1
                total_qty += qty
                u_name = (m.unit.name if m.unit else '') or ''
                unit_qty_map[u_name] = unit_qty_map.get(u_name, 0.0) + qty
                rows.append((m, qty))
            else:
                zero_count += 1
                if qty < 0:
                    negative_count += 1
        sd_unit_totals, sd_unit_totals_text, sd_mixed_units = format_mobile_unit_totals(unit_qty_map)

        if sort == 'stock_asc':
            rows.sort(key=lambda row: (row[1], row[0].code or ''))
        elif sort == 'stock_desc':
            rows.sort(key=lambda row: (-row[1], row[0].code or ''))
        elif sort == 'code_desc':
            rows.sort(key=lambda row: row[0].code or '', reverse=True)
        else:
            rows.sort(key=lambda row: row[0].code or '')

        total = len(rows)
        page, page_size = mobile_page_bounds(
            page, page_size, MOBILE_API_PAGE_SIZE_DEFAULT, MOBILE_API_PAGE_SIZE_MAX,
        )
        page_rows = rows[(page - 1) * page_size: page * page_size]
        total_pages = mobile_page_count(total, page_size)

        return api_json_success({
            'date': query_date.isoformat(),
            # 只用于显示的数据截止时间，由服务端格式化（与 stock/query 同理由：
            # 手机本地时区不准时会显示错的时间）。F03：历史日期显示 23:59
            # （当天收市结存语义），今天显示当前时刻。
            'generated_at': (_dt.now().strftime('%H:%M') if query_date == today
                             else '23:59'),
            'warehouse': {
                'id': warehouse.id,
                'name': warehouse.name or '',
                'code': warehouse.code or '',
            },
            'summary': {
                # F03：展示集即结存 > 0 的物料，total_materials 与之同口径；
                # 零/负库存种数单列，便于知道"被滤掉多少种"
                'total_materials': total,
                'in_stock_materials': in_stock_count,
                'zero_materials': zero_count,
                'negative_materials': negative_count,
                'total_quantity': round_to_2_decimals(total_qty),
                'unit_totals': sd_unit_totals,
                'unit_totals_text': sd_unit_totals_text,
                'mixed_units': sd_mixed_units,
            },
            'items': [
                {
                    'id': m.id,
                    'code': m.code or '',
                    'name': m.name or '',
                    'brand': m.brand or '',
                    # spec 可空列，显式 null 会让 Gson 把 App 端非空字段置 null
                    # 引发 NPE（BUG-2026-08-24-007），统一兜底为 ''
                    'spec': m.spec or '',
                    'unit': m.unit.name if m.unit else '',
                    'category': m.category.name if m.category else '',
                    'stock': qty,
                }
                for m, qty in page_rows
            ],
            'total': total,
            'page': page,
            'page_size': page_size,
            'total_pages': total_pages,
        })

    @app.route('/api/mobile/report/in_out_detail')
    @csrf.exempt
    @web_or_api_role_required('warehouse', 'finance', 'purchase', 'sales', 'production')
    def mobile_api_report_in_out_detail():
        """移动端出入库明细（AI-MOB-RPT-F01 缺口项）：按仓库查看指定日期范围内的
        出入库流水明细，只读、无任何写操作。

        口径：
        - 仓库必填（resolve_request_warehouse，缺省回退默认仓；AGENTS.md §二）；
        - 仓库隔离严格走 _warehouse_scoped_txn_condition + _filter_txn_list_by_warehouse_scope
          （与库存台账 _collect_ledger_rows 同源，R2 防串仓）；
        - 汇总（summary）基于过滤后全集、与分页解耦（R1）；分页元数据完整返回
          （total / page / page_size / total_pages）；
        - 历史空 location 流水经来源单据仓库归属过滤，绝不误归/漏归（BUG-2026-08-27-003/004）；
        - 默认日期范围为今天（start_date=end_date=today），支持 yyyy-MM-dd 自定义范围；
        - direction=in（quantity>0）/ out（quantity<0）/ all（不限）方向过滤；
        - keyword 按物料编码/名称/规格模糊匹配；sort 支持 time_desc/time_asc/code_asc/code_desc。
        该端点为只读 GET，R5 边界天然满足（仅查询，不建单、不扣库存）。
        """
        from decimal import Decimal
        from datetime import date as _date, datetime as _dt
        from sqlalchemy.orm import joinedload
        from services.stock_report_flow import stock_report_flow
        from services.aging_return_reports import format_mobile_unit_totals
        from models import StockTransaction, Material
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        from utils import round_to_2_decimals
        from services.stock_primitives import (
            resolve_request_warehouse,
            _filter_txn_list_by_warehouse_scope,
        )
        from services.ledger_references import REPORT_REFERENCE_LINKS, _ledger_document_date_map, ledger_reference_label
        from services.report_filters import _warehouse_scoped_txn_condition, _material_filter_clause
        from services.report_catalog import REFERENCE_TYPE_LABELS
        MOBILE_API_PAGE_SIZE_DEFAULT = native_api_bindings().mobile_api_page_size_default()
        MOBILE_API_PAGE_SIZE_MAX = native_api_bindings().mobile_api_page_size_max()
        _begin_report_read = native_api_bindings().begin_report_read
        LEDGER_ROW_LIMIT = native_api_bindings().ledger_row_limit()
        _ledger_out_order_labels = native_api_bindings().ledger_out_order_labels

        warehouse, wh_err = resolve_request_warehouse(request.args, allow_default=False)
        if wh_err:
            return api_json_error(wh_err, 400)

        # 日期范围（默认今天；非法格式 / 范围倒置 / 未来日期 → 400）
        today = _date.today()
        start_str = (request.args.get('start_date') or '').strip()
        end_str = (request.args.get('end_date') or '').strip()
        start_date = today
        end_date = today
        if start_str:
            try:
                start_date = _dt.strptime(start_str, '%Y-%m-%d').date()
            except ValueError:
                return api_json_error('start_date 格式须为 yyyy-MM-dd', 400)
        if end_str:
            try:
                end_date = _dt.strptime(end_str, '%Y-%m-%d').date()
            except ValueError:
                return api_json_error('end_date 格式须为 yyyy-MM-dd', 400)
        if start_date > end_date:
            return api_json_error('start_date 不能晚于 end_date', 400)
        if end_date > today:
            return api_json_error('end_date 不能晚于今天', 400)

        # direction 方向过滤：in=入库(quantity>0) / out=出库(quantity<0) / all=不限
        direction = (request.args.get('direction') or 'all').strip().lower()
        if direction not in ('in', 'out', 'all'):
            return api_json_error('direction 只支持 in / out / all', 400)

        keyword = (request.args.get('keyword') or request.args.get('kw') or '').strip()
        sort = (request.args.get('sort') or 'time_desc').strip()
        if sort not in ('time_desc', 'time_asc', 'code_asc', 'code_desc'):
            return api_json_error(
                'sort 只支持 time_desc / time_asc / code_asc / code_desc', 400)

        page = request.args.get('page', 1, type=int)
        page_size = request.args.get('page_size', MOBILE_API_PAGE_SIZE_DEFAULT, type=int)

        # —— 仓库隔离（R2，与库存台账 _collect_ledger_rows 同源）——
        _begin_report_read()
        filters = {'warehouse': warehouse.name or '',
                   'warehouse_id': warehouse.id,
                   'warehouse_code': warehouse.code or ''}
        loc_names, wh_condition, wid = _warehouse_scoped_txn_condition(filters)

        query = StockTransaction.query.options(
            joinedload(StockTransaction.material).joinedload(Material.unit),
            joinedload(StockTransaction.operator),
        )
        if wh_condition is not None:
            query = query.filter(wh_condition)

        # 物料模糊匹配（需 join Material）
        if keyword:
            query = query.join(StockTransaction.material)
            m_clause = _material_filter_clause(keyword)
            if m_clause is not None:
                query = query.filter(m_clause)

        # AUD-001a：按业务日期 + stock_report_flow 核算期间收发（与电脑月报/台账 100% 同源），
        # 避免跨月原单更正/反提交按 created_at 落入错误月份或把入库更正算成出库。
        matched_entries = []
        total_in = Decimal(0)
        total_out = Decimal(0)
        in_unit_map = {}
        out_unit_map = {}
        last_id = 0
        verify_scope = set(loc_names) | {warehouse.name or '', warehouse.code or ''}
        while True:
            batch = query.filter(StockTransaction.id > last_id).order_by(StockTransaction.id).limit(500).all()
            if not batch:
                break
            last_id = batch[-1].id
            batch = _filter_txn_list_by_warehouse_scope(
                batch, loc_names, wid, verify_transfer_scope=verify_scope, end_date=end_date,
            )
            dates = _ledger_document_date_map(batch)
            from services.stock_report_flow import is_opening_transaction
            for t in batch:
                if is_opening_transaction(t):
                    continue
                txn_date = dates.get(t.id) or (t.created_at or _dt.min).date()
                if txn_date < start_date or txn_date > end_date:
                    continue
                incoming, outgoing = stock_report_flow(t, original_document_known=t.id in dates)
                if direction == 'in' and incoming == 0:
                    continue
                if direction == 'out' and outgoing == 0:
                    continue
                matched_entries.append((t, txn_date, incoming, outgoing))
                total_in += incoming
                total_out += outgoing
                u_name = (t.material.unit.name if (t.material and t.material.unit) else '') or ''
                if incoming != 0:
                    in_unit_map[u_name] = in_unit_map.get(u_name, 0.0) + float(incoming)
                if outgoing != 0:
                    out_unit_map[u_name] = out_unit_map.get(u_name, 0.0) + float(outgoing)
            if len(matched_entries) > LEDGER_ROW_LIMIT:
                return api_json_error('期间出入库明细超过显示上限，请缩小日期范围', 400)

        if sort == 'code_asc':
            matched_entries.sort(key=lambda e: (
                (e[0].material.code if e[0].material else '') or '',
                -((e[0].created_at - _dt(1970, 1, 1)).total_seconds() if e[0].created_at else 0.0),
                -(e[0].id or 0),
            ))
        elif sort == 'code_desc':
            matched_entries.sort(key=lambda e: (
                (e[0].material.code if e[0].material else '') or '',
                ((e[0].created_at - _dt(1970, 1, 1)).total_seconds() if e[0].created_at else 0.0),
                e[0].id or 0,
            ), reverse=True)
        elif sort == 'time_asc':
            matched_entries.sort(key=lambda e: (e[1], e[0].created_at or _dt.min, e[0].id or 0))
        else:  # time_desc
            matched_entries.sort(key=lambda e: (e[1], e[0].created_at or _dt.min, e[0].id or 0), reverse=True)

        total = len(matched_entries)

        # 分页（Python 切片，全集已加载；页码/页大小按 R1 规范钳制）
        page, page_size = mobile_page_bounds(
            page, page_size, MOBILE_API_PAGE_SIZE_DEFAULT, MOBILE_API_PAGE_SIZE_MAX,
        )
        page_entries = matched_entries[(page - 1) * page_size: page * page_size]
        page_rows = [e[0] for e in page_entries]
        total_pages = mobile_page_count(total, page_size)

        from services.report_catalog import TRANSACTION_TYPE_LABELS
        out_order_labels = _ledger_out_order_labels(page_rows)
        from core.settings import location_management_enabled
        locations_enabled = location_management_enabled()
        documents = {}
        groups = {}
        for t in page_rows:
            if t.reference_id is not None and t.reference_type:
                groups.setdefault(t.reference_type, set()).add(t.reference_id)
        for kind, ids in groups.items():
            config = REPORT_REFERENCE_LINKS.get(kind)
            if config:
                model = config['model']
                documents.update(((kind, doc.id), doc) for doc in model.query.filter(model.id.in_(ids)).all())
        in_unit_totals, in_unit_totals_text, in_mixed_units = format_mobile_unit_totals(in_unit_map)
        out_unit_totals, out_unit_totals_text, out_mixed_units = format_mobile_unit_totals(out_unit_map)
        mixed_units = bool(
            in_mixed_units
            or out_mixed_units
            or len(set(in_unit_map.keys()) | set(out_unit_map.keys())) > 1
        )
        items = []
        for t, txn_date, incoming, outgoing in page_entries:
            m = t.material
            q = float(t.quantity or 0)
            base_label = ledger_reference_label(
                t, documents, out_order_labels, TRANSACTION_TYPE_LABELS.get(
                    t.transaction_type,
                    REFERENCE_TYPE_LABELS.get(t.reference_type, t.transaction_type or '库存流水'),
                )
            )
            txn_type_str = t.transaction_type or ''
            if txn_type_str.startswith('revert_'):
                if t.reference_type == 'out_order' and '冲销' not in base_label:
                    base_label = f'{base_label}（反提交冲销）'
                elif '冲销' not in base_label and '冲回' not in base_label:
                    base_label = f'{base_label}（冲回）'
            elif txn_type_str in ('adjust_in_item', 'delete_in_item', 'add_in_item') and '更正' not in base_label:
                base_label = f'{base_label}（入库更正）'
            ref_cfg = REPORT_REFERENCE_LINKS.get(t.reference_type or '')
            doc = documents.get((t.reference_type, t.reference_id)) if ref_cfg else None
            reference_no = str(getattr(doc, ref_cfg['number'], '') or '') if (doc and ref_cfg) else ''
            items.append({
                'id': t.id,
                'business_date': txn_date.isoformat(),
                'created_at': (t.created_at.strftime('%Y-%m-%d %H:%M:%S')
                               if t.created_at else ''),
                'material_id': m.id if m else None,
                'material_code': m.code if m else '',
                'material_name': m.name if m else '',
                'spec': m.spec or '' if m else '',
                'unit': m.unit.name if (m and m.unit) else '',
                'transaction_type': txn_type_str,
                'transaction_type_label': base_label,
                'reference_type': t.reference_type or '',
                'reference_id': t.reference_id,
                'reference_no': reference_no,
                'quantity': round_to_2_decimals(q),
                'direction': 'in' if incoming != 0 else ('out' if outgoing != 0 else 'zero'),
                'operator': t.operator.username if t.operator else '',
                'location': _report_bin_location(t.location, warehouse, locations_enabled),
                'remark': t.remark or '',
            })

        return api_json_success({
            'location_management_enabled': locations_enabled,
            'warehouse': {
                'id': warehouse.id,
                'name': warehouse.name or '',
                'code': warehouse.code or '',
            },
            'start_date': start_date.isoformat(),
            'end_date': end_date.isoformat(),
            'direction': direction,
            'summary': {
                'total_count': total,
                'total_in_quantity': round_to_2_decimals(float(total_in)),
                'total_out_quantity': round_to_2_decimals(float(total_out)),
                'in_unit_totals': in_unit_totals,
                'in_unit_totals_text': in_unit_totals_text,
                'out_unit_totals': out_unit_totals,
                'out_unit_totals_text': out_unit_totals_text,
                'mixed_units': mixed_units,
            },
            'items': items,
            'total': total,
            'page': page,
            'page_size': page_size,
            'total_pages': total_pages,
        })

    @app.route('/api/mobile/report/stock_ledger')
    @csrf.exempt
    @web_or_api_role_required('warehouse', 'finance', 'purchase', 'sales', 'production')
    def mobile_api_report_stock_ledger():
        """移动端库存台账（AI-MOB-LDG-F01）：按单一物料查看库存流水账——
        期初结存、逐笔入/出、行级结存、期末结存，只读、无任何写操作。

        口径（与电脑端库存台账 _build_ledger_report 同源）：
        - 仓库必填，客户端可预选默认仓后显式传入；
        - 物料必填且按编码**精确匹配**（单一物料口径，AI-OS-LD-001；模糊找料由
          /api/material/search 前置完成后传入确切编码，相似编码不串）；
        - 流水收集复用 _collect_ledger_rows（仓库隔离 + 空 location 归属 +
          running balance + 期初结存/本期合计 marker 行，R2 防串仓）；
        - 默认全部流水（start_date 缺省 = 从建账起算，opening_balance=0），
          支持 yyyy-MM-dd 自定义范围，非法/倒置/未来 → 400；
        - summary（opening/total_in/total_out/ending/count）基于过滤后全集、
          与分页解耦（R1）；分页元数据完整（total/page/page_size/total_pages）；
        - 物料当前结存走 get_warehouse_stock_quantities 仓库级口径（A11/R2，
          绝不回退全局 material.stock）。
        R5 边界天然满足：只读 GET，不建单、不扣库存。
        """
        from datetime import date as _date, datetime as _dt
        from sqlalchemy import func
        from models import Material
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        from services.stock_primitives import (
            resolve_request_warehouse,
            get_warehouse_stock_quantities,
            ReportFilterError,
        )
        MOBILE_API_PAGE_SIZE_DEFAULT = native_api_bindings().mobile_api_page_size_default()
        MOBILE_API_PAGE_SIZE_MAX = native_api_bindings().mobile_api_page_size_max()
        _collect_ledger_rows = native_api_bindings().collect_ledger_rows
        _begin_report_read = native_api_bindings().begin_report_read

        _begin_report_read()

        warehouse, wh_err = resolve_request_warehouse(request.args, allow_default=False)
        if wh_err:
            return api_json_error(wh_err, 400)

        # 物料必填：编码精确匹配（单一物料台账口径；模糊找料走 /api/material/search）
        material_code = (request.args.get('material_code') or '').strip()
        if not material_code:
            return api_json_error('库存台账需按单一物料查询，请传入 material_code', 400)
        material = Material.query.filter(
            func.lower(Material.code) == material_code.lower()).first()
        if not material:
            return api_json_error(f'物料 {material_code} 不存在', 400)

        # 日期范围（默认全部流水：start_date 缺省；end_date 默认今天）
        today = _date.today()
        start_str = (request.args.get('start_date') or '').strip()
        end_str = (request.args.get('end_date') or '').strip()
        start_date = None
        end_date = today
        if start_str:
            try:
                start_date = _dt.strptime(start_str, '%Y-%m-%d').date()
            except ValueError:
                return api_json_error('start_date 格式须为 yyyy-MM-dd', 400)
        if end_str:
            try:
                end_date = _dt.strptime(end_str, '%Y-%m-%d').date()
            except ValueError:
                return api_json_error('end_date 格式须为 yyyy-MM-dd', 400)
        if start_date and start_date > end_date:
            return api_json_error('start_date 不能晚于 end_date', 400)
        if end_date > today:
            return api_json_error('end_date 不能晚于今天', 400)

        page = request.args.get('page', 1, type=int)
        page_size = request.args.get('page_size', MOBILE_API_PAGE_SIZE_DEFAULT, type=int)

        # —— 台账流水（与电脑端同一收集函数：仓库隔离/归属/running balance）——
        filters = {'warehouse': warehouse.name or '',
                   'warehouse_id': warehouse.id,
                   'warehouse_code': warehouse.code or '',
                   'material_id': material.id,
                   'start_date': start_date,
                   'end_date': end_date}
        try:
            rows = _collect_ledger_rows(filters)
        except ReportFilterError as exc:
            return api_json_error(str(exc), 400)

        # marker 行（期初结存/本期合计）转 summary，不下发给手机端列表
        opening_balance = 0.0
        total_in = 0.0
        total_out = 0.0
        ending_balance = 0.0
        txn_rows = []
        for row in rows:
            ref_label = row.get('reference_type')
            if ref_label == '期初结存':
                opening_balance = float(row.get('balance_quantity') or 0)
                continue
            if ref_label == '本期合计':
                opening_balance = float(row.get('opening_quantity') or 0)
                total_in = float(row.get('in_quantity') or 0)
                total_out = float(row.get('out_quantity') or 0)
                ending_balance = float(row.get('balance_quantity') or 0)
                continue
            txn_rows.append(row)

        total = len(txn_rows)
        page, page_size = mobile_page_bounds(
            page, page_size, MOBILE_API_PAGE_SIZE_DEFAULT, MOBILE_API_PAGE_SIZE_MAX,
        )
        page_rows = txn_rows[(page - 1) * page_size: page * page_size]
        total_pages = mobile_page_count(total, page_size)

        from core.settings import location_management_enabled
        locations_enabled = location_management_enabled()
        items = []
        for row in page_rows:
            # AND-DEF-04 / 2026-12-03 业务决定：保留原业务方向有符号流水（如入库更正 -2 归属 in_quantity=-2、out_quantity=0），
            # 绝不把入库更正塞进 out_quantity 显示为实际出库；同时透传净变动 quantity。
            is_opening = bool(row.get('opening_quantity'))
            in_qty = 0.0 if is_opening else float(row.get('in_quantity') or 0.0)
            out_qty = 0.0 if is_opening else float(row.get('out_quantity') or 0.0)
            signed_qty = 0.0 if is_opening else float(row.get('quantity') or 0.0)
            opening_qty = float(row.get('opening_quantity') or 0.0) if is_opening else 0.0
            items.append({
                'date': row.get('date') or '',
                'reference_type': row.get('reference_type') or '',
                'reference_no': row.get('reference_no') or '',
                'is_opening': is_opening,
                'opening_quantity': round(opening_qty, 4),
                'in_quantity': round(in_qty, 4),
                'out_quantity': round(out_qty, 4),
                'quantity': round(signed_qty, 4),
                'balance_quantity': round(row.get('balance_quantity') or 0, 4),
                'operator': row.get('operator') or '',
                'location': _report_bin_location(row.get('location'), warehouse, locations_enabled),
                'remark': row.get('remark') or '',
            })

        # 物料当前结存（仓库级口径，A11/R2：不回退全局 material.stock）
        warehouse_stock = get_warehouse_stock_quantities(warehouse).get(material.id, 0.0)

        data = {
            'location_management_enabled': locations_enabled,
            'warehouse': {'id': warehouse.id, 'name': warehouse.name or '',
                          'code': warehouse.code or ''},
            'material': {
                'id': material.id,
                'code': material.code or '',
                'name': material.name or '',
                'spec': material.spec or '',
                'unit': material.unit.name if material.unit else '',
                'warehouse_stock': round(warehouse_stock, 4),
            },
            'start_date': start_date.isoformat() if start_date else '',
            'end_date': end_date.isoformat(),
            'summary': {
                'count': total,
                'opening_balance': round(opening_balance, 4),
                'total_in_quantity': round(total_in, 4),
                'total_out_quantity': round(total_out, 4),
                'ending_balance': round(ending_balance, 4),
            },
            'items': items,
            'total': total,
            'page': page,
            'page_size': page_size,
            'total_pages': total_pages,
        }
        return api_json_success(data)

    @app.route('/api/mobile/profile')
    @csrf.exempt
    @web_or_api_required
    def mobile_api_profile():
        """移动端个人中心：用户信息"""
        from flask_login import current_user
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        get_bearer_user = native_api_bindings().get_bearer_user
        user = get_bearer_user() or current_user
        if not user or not user.is_authenticated:
            return api_json_error('未登录', 401)

        return api_json_success({
            'id': user.id,
            'account_instance': _mobile_account_instance(user),
            'username': user.username,
            'name': user.username,
            'role': user.role,
            'capabilities': _mobile_user_capabilities(user),
            'last_login_at': user.last_login_at.isoformat() if user.last_login_at else '',
            'last_login_ip': user.last_login_ip or '',
            'must_change_password': user.must_change_password or False,
        })

    @app.route('/api/mobile/crash_report', methods=['POST'])
    @csrf.exempt
    def mobile_api_crash_report():
        """移动端崩溃上报（AI-MOB-CRASH-01）。

        鉴权策略——**不强制登录**：崩溃可能发生在登录前或 token 失效后，若强制
        鉴权，恰恰是"登录页就崩、用户完全进不去"这类最高价值崩溃会丢。有合法
        Bearer 则记录用户名，没有则记为 anonymous。处理请求前按可信来源 IP
        和进程总量分配配额，超限返回 429。

        存储：追加写入 logs/crash_reports.log（见 _append_crash_report），
        不入业务库、不做 schema 迁移，管理员经既有日志通道即可查看。

        A8：新增 POST 路由用 pydantic 输入校验；任一字段超限一律 400，不写盘。
        """
        from pydantic import BaseModel, Field, ValidationError
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        from core.audit import get_request_ip
        get_bearer_user = native_api_bindings().get_bearer_user
        from rate_limit import CRASH_REPORT_WINDOW_SECONDS, allow_crash_report

        if not allow_crash_report(get_request_ip()):
            response, status = api_json_error('崩溃报告提交过于频繁，请稍后重试', 429)
            response.headers['Retry-After'] = str(CRASH_REPORT_WINDOW_SECONDS)
            return response, status

        class CrashReportRequest(BaseModel):
            app_version: str = Field(..., min_length=1, max_length=40)
            version_code: int = Field(..., ge=0)
            android_sdk: int = Field(..., ge=0, le=1000)
            device: str = Field('', max_length=200)
            thread: str = Field('', max_length=120)
            exception: str = Field(..., min_length=1, max_length=300)
            stacktrace: str = Field(..., min_length=1, max_length=20000)
            occurred_at: int = Field(0, ge=0)

        payload = request.get_json(silent=True) or {}
        try:
            req = CrashReportRequest.model_validate(payload)
        except ValidationError:
            return api_json_error('崩溃报告格式错误', 400)

        user = get_bearer_user()
        username = user.username if user else 'anonymous'
        _append_crash_report(req.model_dump(), username)
        return api_json_success({}, message='崩溃报告已收到')

    @app.route('/api/warehouses')
    @web_or_api_required
    def native_api_warehouses():
        """移动端仓库列表：返回启用的仓库，供期初建账等场景选择"""
        from models import Warehouse
        from services.mobile_payloads import api_json_success
        warehouses = Warehouse.query.filter_by(status='active').order_by(Warehouse.code.asc(), Warehouse.id.asc()).all()
        return api_json_success({
            'items': [
                {'id': w.id, 'code': w.code or '', 'name': w.name or '', 'is_default': bool(w.is_default)}
                for w in warehouses
            ]
        })

    @app.route('/api/departments')
    @web_or_api_required
    def native_api_departments():
        """移动端部门列表（2026-09-12）：返回启用部门，供出库领料部门下拉选择"""
        from models import Department
        from services.mobile_payloads import api_json_success
        departments = Department.query.filter(Department.status.in_(('active', '启用'))).order_by(
            Department.code.asc(), Department.id.asc()).all()
        return api_json_success({
            'items': [
                {'id': d.id, 'code': d.code or '', 'name': d.name or ''}
                for d in departments
            ]
        })

    @app.route('/api/mobile/suppliers')
    @web_or_api_required
    def native_api_suppliers():
        """移动端供应商列表（BUG-2026-09-18-008）：供入库页「供应商」下拉选择。

        与 /api/departments 同形状（items: id/code/name），App 侧复用同一套
        下拉组件，避免为供应商再造一套选择器。

        为什么不复用 /api/suppliers：那个端点返回全量 Supplier 序列化对象
        （含 contact/phone/address/created_at），字段冗余；移动端下拉只需
        id/code/name。不过滤「停用」是因为 Supplier 主数据表没有 status 列
        （见 models/master_data.py），不臆造不存在的字段——若将来补了 status，
        此处应同步加 filter_by(status='active')，与 /api/departments 对齐。

        排序按 code 升序、id 升序（与部门/员工接口一致），保证下拉顺序稳定。
        """
        from models import Supplier
        from services.mobile_payloads import api_json_success
        suppliers = Supplier.query.order_by(
            Supplier.code.asc(), Supplier.id.asc()).all()
        return api_json_success({
            'items': [
                {'id': s.id, 'code': s.code or '', 'name': s.name or ''}
                for s in suppliers
            ]
        })

    @app.route('/api/employees')
    @web_or_api_required
    def native_api_employees():
        """移动端员工列表（2026-09-12）：供出库领料人下拉选择。

        支持 ?department_id= 过滤（选了领料部门后 App 联动只显示该部门员工；
        不传则返回全部员工，含无部门员工）。
        """
        from models import Employee
        from services.mobile_payloads import api_json_success
        query = Employee.query
        department_id = (request.args.get('department_id') or '').strip()
        if department_id.isdigit():
            query = query.filter(Employee.department_id == int(department_id))
        employees = query.order_by(Employee.code.asc(), Employee.id.asc()).all()
        return api_json_success({
            'items': [
                {
                    'id': e.id,
                    'code': e.code or '',
                    'name': e.name or '',
                    'position': e.position or '',
                    'department_id': e.department_id,
                    'department_name': e.department.name if e.department else '',
                }
                for e in employees
            ]
        })


    @app.route('/api/opening_stock')
    @web_or_api_required
    def native_api_opening_stock_list():
        """移动端已建账明细列表：按仓库过滤 + 标准分页（P1-C）。

        R1：此前这里写死 `.limit(200)` —— 分页上限被当成了业务上限，
        第 201 条之后的建账记录手机端永远看不到，且响应不带 total，
        用户无法知道"本仓到底建了多少条"。现在走 `_mobile_paginate`，
        与 /api/mobile/alert/list 等列表接口同一分页约定：
        page（默认 1）/ page_size（默认 20，上限 100），响应带
        total / page / page_size / total_pages。
        **分页只影响明细返回，不影响 total**（total 基于过滤后全集）。

        另返回 built_total（本仓建账明细行数）与 built_quantity（本仓期初
        数量合计），二者基于**过滤前**的仓库全集计算，与分页彻底解耦（R1），
        供 App 顶部展示"本仓已建账 N 项 / 合计 Q"。
        """
        from services.opening_lines import opening_stock_lines_query
        from flask_login import current_user
        from services.document_edit_guard import opening_line_revision
        from models import OpeningStock
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        from utils import normalize_stock_quantity, round_to_2_decimals
        from services.stock_primitives import resolve_request_warehouse
        _mobile_paginate = native_api_bindings().mobile_paginate
        MOBILE_API_PAGE_SIZE_DEFAULT = native_api_bindings().mobile_api_page_size_default()
        get_bearer_user = native_api_bindings().get_bearer_user
        # BUG-2026-08-12-004：仓库必填——查询缺少仓库参数时返回 400
        warehouse, wh_err = resolve_request_warehouse(request.args, allow_default=False)
        if wh_err:
            return api_json_error(wh_err, 400)
        keyword = (request.args.get('keyword') or '').strip()

        page = request.args.get('page', 1, type=int)
        page_size = request.args.get('page_size', MOBILE_API_PAGE_SIZE_DEFAULT, type=int)

        # 汇总口径：本仓全集（不受 keyword 与分页影响），与明细彻底解耦（R1）
        built_total = OpeningStock.query.filter(
            OpeningStock.warehouse_id == warehouse.id
        ).count()
        built_quantity = OpeningStock.query.filter(
            OpeningStock.warehouse_id == warehouse.id
        ).with_entities(
            db.func.coalesce(db.func.sum(OpeningStock.quantity), 0)
        ).scalar()

        price_dimension_enabled = native_api_bindings().price_dimension_enabled
        prices_visible = price_dimension_enabled()
        query = opening_stock_lines_query(warehouse.id, keyword)
        page_data = _mobile_paginate(query, page, page_size)
        actor = current_user if current_user.is_authenticated else get_bearer_user()
        return api_json_success({
            'items': [
                {
                    'id': o.id,
                    'material_code': o.material.code if o.material else '',
                    'material_name': o.material.name if o.material else '',
                    'spec': o.material.spec if o.material else '',
                    'unit': o.material.unit.name if o.material and o.material.unit else '',
                    'warehouse_id': o.warehouse_id,
                    'warehouse_name': o.warehouse.name if o.warehouse else '',
                    'date': o.date.isoformat() if o.date else '',
                    'quantity': normalize_stock_quantity(o.quantity or 0),
                    'price_dimension_enabled': prices_visible,
                    **({'price': round_to_2_decimals(o.price or 0),
                        'amount': round_to_2_decimals(o.amount or 0)} if prices_visible else {}),
                    'remark': o.remark or '',
                    'revision': opening_line_revision(o, actor.id),
                }
                for o in page_data['items']
            ],
            'total': page_data['total'],
            'page': page_data['page'],
            'page_size': page_data['page_size'],
            'total_pages': page_data['total_pages'],
            'built_total': built_total,
            'built_quantity': normalize_stock_quantity(built_quantity or 0),
        })

    # pydantic:reason=存量路由按手写校验，与同文件 POST /api/opening_stock 一致，pydantic 迁移另行任务
    @app.route('/api/opening_stock/<int:line_id>', methods=['POST'])
    @csrf.exempt
    @api_role_required('warehouse')
    @mobile_api_idempotent('opening_stock_edit')
    def native_api_opening_stock_update(user, line_id):
        """移动端编辑已建账明细：按差额调整数量/单价（P1-C）。

        口径与 PC 端 POST /opening_stock/edit/<id> 完全一致：
        - 走 `_apply_opening_stock_balance`，内部按 delta = new − old 调整
          Material.stock 并写 opening 流水（绝不覆盖式写总账）；
        - 不允许换物料、不允许换仓库（换目标请到那边新建）；
        - 库位账同步失败（ValueError）返回 400 并整体回滚，不写脏账。

        请求体：{quantity?, price?, remark?} —— 三个字段都可选，
        缺省的按原值保留（PATCH 语义）。至少给一个，否则 400。
        """
        from models import Material, OpeningStock
        from services.opening_lines import (
            _apply_opening_stock_balance,
            _opening_stock_preserve_validated_line,
        )
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        from utils import normalize_stock_quantity, parse_float_value, round_to_2_decimals
        from services.document_stock_audit import snapshot_audit_row, stage_order_audit
        if line_id >= 2**63:
            return api_json_error('期初库存记录标识超出范围', 400)
        payload = request.get_json(silent=True) or {}
        if not isinstance(payload, dict):
            return api_json_error('请求格式错误', 400)
        if not any(k in payload for k in ('quantity', 'price', 'remark')):
            return api_json_error('请至少提交 quantity / price / remark 之一', 400)

        from request_input import OpeningLineEditInput
        try:
            OpeningLineEditInput.model_validate(payload)
        except (ValueError, TypeError):
            return api_json_error('期初库存参数格式不正确，请检查版本、数量、单价和备注', 400)

        from services.document_edit_guard import opening_line_revision, opening_line_revision_matches
        actor_id = user.id
        # SQLite ignores FOR UPDATE. Serialize the comparison with the stock
        # delta; a second account must not pass its check on an old snapshot.
        try:
            begin_native_document_write()
            opening = OpeningStock.query.filter_by(id=line_id).with_for_update().first()
        except OperationalError:
            db.session.rollback()
            return api_json_error('期初库存正在保存，请保留输入并稍后重试', 503)
        if not opening:
            return api_json_error('期初库存记录不存在', 404)
        if opening.warehouse_id is None:
            # 历史无仓库归属行（"看得见的空洞"）：不允许手机端改，
            # 避免在仓库归属未知时改动总账（warehouse_id 是唯一归属依据）。
            return api_json_error('该期初记录未归属仓库，请在 PC 端先补齐仓库', 400)
        if not opening_line_revision_matches(opening, actor_id, payload.get('revision')):
            db.session.rollback()
            return api_json_error('期初库存版本缺失或已变化，本次修改未保存，请保留输入，刷新列表后重新打开该行核对', 409)
        material = db.session.get(Material, opening.material_id)
        if not material:
            return api_json_error('物料不存在，无法调整', 400)

        try:
            # 数量：缺省保留原值；显式传空串视为未填
            if 'quantity' in payload:
                raw_qty = payload.get('quantity')
                if raw_qty is None or (isinstance(raw_qty, str) and not raw_qty.strip()):
                    return api_json_error('数量不能为空', 400)
                quantity = parse_float_value(raw_qty, None)
                raw_quantity_for_compare = quantity
                if quantity is None:
                    return api_json_error(f'数量 [{raw_qty}] 无效，必须是大于等于 0 的数字', 400)
                from services.device_quantities import check_device_quantity
                try:
                    check_device_quantity(material, raw_qty)
                except ValueError as error:
                    db.session.rollback()
                    return api_json_error(f'{material.code} {material.name}：{error}', 400)
                quantity = normalize_stock_quantity(quantity)
            else:
                quantity = normalize_stock_quantity(opening.quantity or 0)
                raw_quantity_for_compare = quantity

            # 单价：缺省保留原值，允许 0
            price_dimension_enabled = native_api_bindings().price_dimension_enabled
            prices_visible = price_dimension_enabled()
            if 'price' in payload and prices_visible:
                raw_price = payload.get('price')
                if raw_price is None or (isinstance(raw_price, str) and not raw_price.strip()):
                    price = round_to_2_decimals(opening.price or 0)
                    raw_price_for_compare = price
                else:
                    raw_price_for_compare = parse_float_value(raw_price, None)
                    if raw_price_for_compare is None:
                        raise ValueError('单价必须是大于等于 0 的有限数字')
                    price = round_to_2_decimals(raw_price_for_compare)
            else:
                price = round_to_2_decimals(opening.price or 0)
                raw_price_for_compare = price

            remark = payload.get('remark')
            remark = remark.strip() if isinstance(remark, str) else (opening.remark or '')
            amount = round_money_product(quantity, price)
        except (ArithmeticError, ValueError, OverflowError):
            db.session.rollback()
            return api_json_error('数量或单价无效，或金额超出可处理范围', 400)

        from services.entry_precision import review_mobile_decimals
        edit_review_row = [
            payload.get('quantity') if ('quantity' in payload and raw_quantity_for_compare != float(opening.quantity or 0)) else None,
            payload.get('price') if ('price' in payload and prices_visible and raw_price_for_compare != float(opening.price or 0)) else None,
        ]
        edit_review = review_mobile_decimals(
            '修改期初库存',
            [edit_review_row],
            {'stock': 0, 'price': 1},
            action='保存',
        )
        if edit_review is not None:
            db.session.rollback()
            return edit_review

        try:
            checked = _opening_stock_preserve_validated_line(opening, {
                'line_id': opening.id, '_raw_quantity': raw_quantity_for_compare,
                '_raw_price': raw_price_for_compare, 'quantity': quantity, 'price': price, 'amount': amount,
            }, guarded=True)
            quantity, price, amount = checked['quantity'], checked['price'], checked['amount']
            old = snapshot_audit_row(opening)
            opening, delta = _apply_opening_stock_balance(
                opening, material, quantity, price, amount, remark,
                opening.warehouse, opening.date, operator_id=actor_id,
            )
            stage_order_audit(
                'native_opening_edit', opening, old=old,
                new={**snapshot_audit_row(opening), 'stock_delta': delta}, actor=user,
                target_name=opening.doc.doc_no if opening.doc else f'期初明细 #{opening.id}',
                reason='移动端编辑期初库存',
            )
            response_data = {
                'id': opening.id,
                'material_code': material.code or '',
                'quantity': normalize_stock_quantity(opening.quantity or 0),
                **({'price': round_to_2_decimals(opening.price or 0),
                    'amount': round_to_2_decimals(opening.amount or 0)} if prices_visible else {}),
                'delta': delta,
                'revision': opening_line_revision(opening, actor_id),
            }
            db.session.flush()
            response = api_json_success(response_data, '期初库存已更新')
            stage_document_response(response.get_json())
            db.session.commit()
            return response
        except ValueError as ve:
            # BUG-2026-08-16-002 同口径：库位账同步失败要回明确原因并整体回滚
            db.session.rollback()
            return api_json_error(str(ve), 400)
        except Exception:
            db.session.rollback()
            app.logger.exception('Android opening stock update failed')
            return api_json_error('期初库存更新失败', 500)

    # pydantic:reason=存量起步按手写校验，pydantic 迁移另行任务
    @app.route('/api/opening_stock', methods=['POST'])
    @csrf.exempt
    @api_role_required('warehouse')
    @mobile_api_idempotent('opening_stock')
    def native_api_opening_stock_submit(user):
        """移动端期初建账提交：选择日期+仓库，扫码录入物料行"""
        from models import Material, OpeningStock, Warehouse
        from services.opening_lines import _apply_opening_stock_balance
        from services.opening_stock_legacy import _opening_stock_compat_doc, _parse_opening_stock_date
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        from services.order_numbering import generate_order_no
        from utils import normalize_stock_quantity, parse_float_value, round_to_2_decimals
        from services.document_stock_audit import snapshot_audit_row, stage_order_audit
        payload = request.get_json(silent=True) or {}
        lines = payload.get('lines') if isinstance(payload, dict) else None
        if not isinstance(lines, list) or not lines:
            return api_json_error('期初库存明细不能为空', 400)

        warehouse_code = (payload.get('warehouse_code') or payload.get('warehouse') or '').strip()
        if not warehouse_code:
            return api_json_error('请选择仓库', 400)
        from services.warehouse_identity import resolve_warehouse_text
        warehouse = resolve_warehouse_text(warehouse_code)
        if not warehouse:
            return api_json_error(f'仓库不存在：{warehouse_code}', 400)
        if (warehouse.status or 'active') != 'active':
            return api_json_error(f'仓库 [{warehouse.name}] 已停用，禁止期初建账', 403)
        doc_date = _parse_opening_stock_date(payload.get('date'))
        # BUG-2026-09-16-009：移动端提交必须归入单据——此前调
        # _apply_opening_stock_balance 漏传 doc_id，明细行 doc_id=NULL，
        # PC 端单据列表/首上下末导航永远找不到（跨端黑洞），只能整库清。
        # 无单据号时只更新唯一匹配行并保留归属；多行拒绝猜测。
        # 仅新行或历史 NULL 行懒建/收养到 QSLEGACY，不移动已有单据行。
        from services.opening_stock_legacy import (
            _OpeningOwnershipError, _begin_legacy_opening_write, _resolve_legacy_opening)

        try:
            price_dimension_enabled = native_api_bindings().price_dimension_enabled
            _begin_legacy_opening_write()
            prices_visible = price_dimension_enabled()
            staged_opening = []
            for index, line in enumerate(lines, start=1):
                if not isinstance(line, dict):
                    db.session.rollback()
                    return api_json_error(f'第 {index} 行格式错误', 400)
                code = (line.get('material_code') or line.get('code') or '').strip()
                if not code:
                    db.session.rollback()
                    return api_json_error(f'第 {index} 行缺少物料编码', 400)
                material = Material.query.filter_by(code=code).first()
                if not material:
                    db.session.rollback()
                    return api_json_error(f'第 {index} 行物料不存在：{code}', 400)
                raw_qty = str(line.get('quantity') if line.get('quantity') is not None else '').strip()
                if raw_qty == '':
                    db.session.rollback()
                    return api_json_error(f'第 {index} 行请输入数量', 400)
                quantity = parse_float_value(raw_qty, None)
                if quantity is None:
                    raise ValueError(f'第 {index} 行期初数量必须是大于等于 0 的有限数字')
                from services.device_quantities import check_device_quantity
                try:
                    check_device_quantity(material, raw_qty)
                except ValueError as error:
                    db.session.rollback()
                    return api_json_error(f'{material.code} {material.name}：{error}', 400)
                raw_price = line.get('price') if prices_visible else None
                if raw_price is not None and not (isinstance(raw_price, str) and not raw_price.strip()):
                    if parse_float_value(raw_price, None) is None:
                        raise ValueError(f'第 {index} 行单价必须是大于等于 0 的有限数字')
                staged_opening.append((code, material, raw_qty, quantity, raw_price, line))

            from services.entry_precision import review_mobile_decimals
            opening_review = review_mobile_decimals(
                '期初建账',
                [(raw_qty, raw_price if prices_visible else None) for _, _, raw_qty, _, raw_price, _ in staged_opening],
                {'stock': 0, 'price': 1} if prices_visible else {'stock': 0},
                action='保存',
            )
            if opening_review is not None:
                db.session.rollback()
                return opening_review

            saved = []
            for code, material, _raw_qty, raw_quantity_num, raw_price, line in staged_opening:
                quantity = normalize_stock_quantity(raw_quantity_num)
                opening, compat_doc, effective_date = _resolve_legacy_opening(
                    material, warehouse, payload.get('date'), generate_order_no)
                if raw_price is None or (isinstance(raw_price, str) and not raw_price.strip()):
                    base_price = opening.price if opening is not None else material.price
                    price = parse_float_value(base_price or 0, None)
                else:
                    price = parse_float_value(raw_price, None)
                if price is None:
                    raise ValueError('单价必须是大于等于 0 的有限数字')
                price = round_to_2_decimals(price)
                amount = round_money_product(quantity, price)
                remark = (line.get('remark') or '').strip() or None

                old = snapshot_audit_row(opening) if opening is not None else None
                opening, delta = _apply_opening_stock_balance(
                    opening, material, quantity, price, amount, remark, warehouse, effective_date,
                    doc_id=compat_doc.id, operator_id=user.id,
                )
                stage_order_audit(
                    'native_opening_save', opening, old=old,
                    new={**snapshot_audit_row(opening), 'stock_delta': delta}, actor=user,
                    target_name=compat_doc.doc_no, reason='移动端保存期初库存',
                )
                saved.append({'material_code': code, 'quantity': quantity,
                              **({'price': price} if prices_visible else {})})
            db.session.flush()
            response = api_json_success({'count': len(saved), 'lines': saved}, f'期初库存已保存，共 {len(saved)} 行')
            stage_document_response(response.get_json())
            db.session.commit()
            return response
        except _OpeningOwnershipError as exc:
            db.session.rollback()
            return api_json_error(str(exc), 400)
        except (ArithmeticError, ValueError, OverflowError):
            db.session.rollback()
            return api_json_error('期初数量或单价无效，或金额超出可处理范围', 400)
        except Exception:
            db.session.rollback()
            app.logger.exception('Android opening stock submit failed')
            return api_json_error('期初库存提交失败', 500)

    @app.route('/api/categories')
    @web_or_api_required
    def api_categories():
        from models import MaterialCategory
        cats = MaterialCategory.query.all()
        return jsonify([{'id': c.id, 'code': c.code, 'name': c.name} for c in cats])

    @app.route('/api/units')
    @web_or_api_required
    def api_units():
        from models import Unit
        from utils import serialize_unit
        units = Unit.query.order_by(Unit.code.asc(), Unit.id.asc()).all()
        return jsonify([serialize_unit(unit) for unit in units])

    @app.route('/api/suppliers')
    @web_or_api_required
    def api_suppliers():
        from models import Supplier
        from utils import serialize_supplier
        suppliers = Supplier.query.order_by(Supplier.code.asc(), Supplier.id.asc()).all()
        return jsonify([serialize_supplier(supplier) for supplier in suppliers])

    @app.route('/api/customers')
    @web_or_api_required
    def api_customers():
        from models import Customer
        from utils import serialize_customer
        customers = Customer.query.order_by(Customer.code.asc(), Customer.id.asc()).all()
        return jsonify([serialize_customer(customer) for customer in customers])

    # pydantic:reason=新增移动端识别单据确认端点，按 A8 要求使用 pydantic 输入校验
    @app.route('/api/mobile/inbound_draft', methods=['POST'])
    @csrf.exempt
    @api_role_required('warehouse', 'purchase')
    @_recognized_inbound_draft_required
    @mobile_api_idempotent('inbound_draft')
    def native_api_inbound_draft(user):
        """移动端识别单据确认后生成入库草稿（status=pending）。

        拦截未匹配到建档物料的识别行；仓库必填（未传入时尝试自动带入默认仓库）。
        生成的是 pending 草稿，不直接加库存，需在职员确认后才正式入库。
        """
        from datetime import date
        from pydantic import BaseModel, Field, field_validator
        from models import InOrder, InOrderItem, Material, Supplier, Warehouse
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        from services.order_numbering import generate_order_no
        from services.stock_primitives import get_default_warehouse
        from core.settings import location_management_enabled, location_required_on_save
        from services.document_line_values import resolve_item_contract
        from utils import round_to_2_decimals
        purchase_in_order_requires_order = native_api_bindings().purchase_in_order_requires_order

        class InboundDraftLine(BaseModel):
            material_code: str = Field(min_length=1)
            quantity: float = Field(gt=0)
            price: float | None = None
            # 自动建档字段：当物料档案无此名称/型号时，据 name/spec/unit 自动建档
            name: str | None = None
            spec: str | None = None
            unit: str | None = None

        class InboundDraftRequest(BaseModel):
            lines: list[InboundDraftLine] = Field(min_length=1)
            business_type: str = '其他入库'
            warehouse: str | None = None
            warehouse_code: str | None = None
            supplier_id: int | None = None
            supplier_name: str | None = None
            supplier: str | None = None
            remark: str | None = None
            # 置 True 时，未匹配到建档物料的识别行将按 name/spec/unit 自动建档
            auto_create_material: bool = False

            @field_validator('business_type')
            @classmethod
            def normalize_business_type(cls, v):  # no-test:reason=字段归一化逻辑已在 verify_mobile_inbound_draft_api.py 的确认流程测试中覆盖
                v = (v or '').strip()
                if v in ('product', '产品', '产品入库'):
                    return '产品入库'
                if v in ('purchase', '采购', '采购入库'):
                    return '采购入库'
                if v in ('other', '其他', '其他入库'):
                    return '其他入库'
                raise ValueError('识别建稿仅支持采购入库、产品入库和其他入库，退货请从原出库单办理')

        payload = request.get_json(silent=True) or {}
        try:
            req = InboundDraftRequest.model_validate(payload)
        except Exception as exc:  # noqa: BLE001 - pydantic 校验错误统一转为 400
            return api_json_error(f'参数校验失败：{exc}', 400)

        try:
            # 解析物料行：能匹配建档物料则使用建档物料；
            # 未匹配时若启用自动建档则按 name/spec/unit 自动建档，否则拦截。
            from services.native_request_idempotency import activate_native_business_transaction
            activate_native_business_transaction()
            matched = []
            unmatched = []
            auto_created = []
            for line in req.lines:
                code = (line.material_code or '').strip()
                material = Material.query.filter_by(code=code).first() if code else None
                if material is not None and material.status == 'inactive':
                    db.session.rollback()
                    return api_json_error(f'物料 {code} 已停用，不能生成新草稿', 400)
                if material is None:
                    material = _find_material_by_name_spec(line.name, line.spec)
                if material is None:
                    if req.auto_create_material:
                        name = (line.name or '').strip()
                        if not name:
                            unmatched.append(code or '(空)')
                            continue
                        unit = _resolve_material_unit(line.unit)
                        new_code = _generate_auto_material_code()
                        material = Material(
                            code=new_code,
                            name=name,
                            spec=(line.spec or '').strip() or None,
                            unit_id=unit.id if unit else None,
                            price=0,
                            stock=0,
                        )
                        db.session.add(material)
                        db.session.flush()
                        auto_created.append({'code': new_code, 'name': name})
                    else:
                        unmatched.append(code or '(空)')
                        continue
                from services.device_quantities import check_device_quantity
                try:
                    check_device_quantity(material, line.quantity)
                except ValueError as error:
                    db.session.rollback()
                    return api_json_error(f'{material.code} {material.name}：{error}', 400)
                price = round_to_2_decimals(
                    line.price if line.price is not None else (material.price or 0)
                )
                matched.append({
                    'material': material,
                    'raw_quantity': line.quantity,
                    'raw_price': line.price,
                    'quantity': round_to_2_decimals(line.quantity),
                    'price': price,
                })
            if unmatched:
                db.session.rollback()
                return api_json_error(
                    '以下物料未建档，无法生成入库草稿，请先建档或转人工处理：'
                    + '、'.join(dict.fromkeys(unmatched)),
                    400,
                )
            if not matched:
                db.session.rollback()
                return api_json_error('没有可生成草稿的有效物料行', 400)
            from services.entry_precision import review_mobile_decimals
            draft_review = review_mobile_decimals(
                '识别入库草稿',
                [(row['raw_quantity'], row['raw_price']) for row in matched],
                {'quantity': 0, 'price': 1},
                action='提交',
            )
            if draft_review is not None:
                db.session.rollback()
                return draft_review

            # 仓库必填：优先用传入值，否则自动带默认仓库
            warehouse_code = (req.warehouse_code or req.warehouse or '').strip()
            warehouse = None
            if warehouse_code:
                from services.warehouse_identity import resolve_warehouse_text
                warehouse = resolve_warehouse_text(warehouse_code)
                if warehouse is None:
                    return api_json_error(f'仓库不存在：{warehouse_code}', 400)
                if (warehouse.status or 'active') != 'active':
                    return api_json_error(f'仓库 [{warehouse.name}] 已停用', 403)
            else:
                warehouse = get_default_warehouse()
                if warehouse is None:
                    return api_json_error('请选择仓库', 400)

            # 库位管理开启且保存强制时，以仓库作为库位兜底
            if location_management_enabled() and location_required_on_save():
                if warehouse is None or not (warehouse.name or warehouse.code):
                    return api_json_error('启用库位管理后，入库草稿必须填写仓库/库位', 400)

            business_type = req.business_type
            if business_type == '采购入库' and purchase_in_order_requires_order():
                return api_json_error('系统要求采购入库必须关联采购订单，请从采购订单下推或选单生成', 403)

            # AND-DEF-10：保留用户确认的供应商；同名/编码冲突/简称多候选/未建档无法唯一匹配时留待人工选择。
            supplier = None
            supplier_match_status = 'none'
            supplier_candidates = []
            supplier_message = ''
            supplier_text = (req.supplier_name or req.supplier or '').strip()
            if req.supplier_id is not None:
                supplier = db.session.get(Supplier, req.supplier_id)
                if supplier is None:
                    db.session.rollback()
                    return api_json_error('请选择有效的供应商', 400)
                supplier_match_status = 'matched'
            elif supplier_text:
                exact_hits = Supplier.query.filter(
                    db.or_(Supplier.code == supplier_text, Supplier.name == supplier_text)
                ).order_by(Supplier.id.asc()).all()
                if not exact_hits:
                    lowered = supplier_text.lower()
                    exact_hits = Supplier.query.filter(
                        db.or_(
                            db.func.lower(Supplier.code) == lowered,
                            db.func.lower(Supplier.name) == lowered,
                        )
                    ).order_by(Supplier.id.asc()).all()
                if len(exact_hits) == 1:
                    supplier = exact_hits[0]
                    supplier_match_status = 'matched'
                elif len(exact_hits) > 1:
                    supplier_match_status = 'ambiguous'
                    supplier_candidates = [
                        {'id': s.id, 'code': s.code or '', 'name': s.name or ''}
                        for s in exact_hits[:10]
                    ]
                    supplier_message = f'供应商「{supplier_text}」匹配到 {len(exact_hits)} 个候选，请到电脑端人工选择'
                else:
                    fuzzy_hits = Supplier.query.filter(
                        Supplier.name.contains(supplier_text)
                    ).order_by(Supplier.id.asc()).limit(10).all()
                    if len(fuzzy_hits) > 1:
                        supplier_match_status = 'ambiguous'
                        supplier_candidates = [
                            {'id': s.id, 'code': s.code or '', 'name': s.name or ''}
                            for s in fuzzy_hits
                        ]
                        supplier_message = f'供应商「{supplier_text}」存在 {len(fuzzy_hits)} 个相似候选，请到电脑端人工选择'
                    else:
                        supplier_match_status = 'unmatched'
                        supplier_candidates = [
                            {'id': s.id, 'code': s.code or '', 'name': s.name or ''}
                            for s in fuzzy_hits
                        ]
                        supplier_message = f'供应商「{supplier_text}」未精确匹配，已保留原名称待人工选择'

            base_remark = (req.remark or '').strip()
            if supplier_match_status in ('ambiguous', 'unmatched') and supplier_text:
                sup_note = f'待人工选择供应商：{supplier_text}'
                final_remark = f'{base_remark}；{sup_note}' if base_remark else sup_note
            else:
                final_remark = base_remark or '移动端拍照识别，经人工确认生成草稿'

            order = InOrder(
                order_no=generate_order_no('IN'),
                date=date.today(),
                warehouse=warehouse.name if warehouse else None,
                supplier_id=supplier.id if supplier else None,
                business_type=business_type,
                purpose='移动端识别单据确认',
                remark=final_remark[:200],
                status='pending',
                operator_id=user.id,
                total_amount=0,
            )
            db.session.add(order)
            db.session.flush()
            total_amount = 0
            for row in matched:
                material = row['material']
                quantity = row['quantity']
                price = row['price']
                amount = round_money_product(quantity, price)
                total_amount += amount
                # BUG-2026-09-18-013：明细继承表头合同号（草稿入口无逐行合同输入）。
                _c_id, _c_no, _p_name = resolve_item_contract(order)
                db.session.add(InOrderItem(
                    in_order_id=order.id,
                    material_id=material.id,
                    quantity=quantity,
                    price=price,
                    amount=amount,
                    remark='移动端识别，经人工确认',
                    contract_id=_c_id,
                    contract_no=_c_no,
                    project_name=_p_name,
                ))
            order.total_amount = round_to_2_decimals(total_amount)
            msg = '入库草稿已生成'
            if auto_created:
                msg += f'，同时自动建档 {len(auto_created)} 个物料'
            if supplier_message:
                msg += f'；{supplier_message}'
            db.session.flush()
            response = api_json_success({
                'order_no': order.order_no,
                'status': 'pending',
                'supplier_id': supplier.id if supplier else None,
                'supplier_name': supplier.name if supplier else (supplier_text or None),
                'supplier_match_status': supplier_match_status,
                'supplier_candidates': supplier_candidates,
                'supplier_message': supplier_message,
                'auto_created': auto_created,
                'items': [
                    {'code': row['material'].code, 'name': row['material'].name,
                     'quantity': row['quantity']}
                    for row in matched
                ],
            }, msg)
            stage_document_response(response.get_json())
            db.session.commit()
            return response
        except Exception as e:  # noqa: BLE001
            db.session.rollback()
            app.logger.exception('Mobile inbound draft failed')
            return api_json_error('入库草稿生成失败', 500)

    # pydantic:reason=新增移动端语音建单端点，按 A8 要求使用 pydantic 输入校验
    @app.route('/api/mobile/voice_out_draft', methods=['POST'])
    @csrf.exempt
    @api_role_required('warehouse')
    @mobile_api_idempotent('voice_out_draft')
    def native_api_voice_out_draft(user):
        """手机端语音建单：说「领8*25螺丝 1000个」→ 生成领料单草稿（status=pending）。

        两阶段协议（dry_run）：
          - dry_run=true  → 只解析+匹配，返回候选供用户点选（不建单）
          - dry_run=false → 用用户确认的物料+数量建草稿

        边界（AGENTS.md:20 / R5）：
          - 只建 pending 草稿，**不扣库存**；提交/完成仍由人工在出库页执行
          - 多命中/低置信度必须回退人工选择，不擅自替用户决定
          - 全失败时明确告知"听成了什么 + 试过哪些策略"，不编造
        """
        from datetime import date
        from pydantic import BaseModel, Field
        from models import Material, OutOrder, OutOrderItem, Warehouse
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success
        from services.order_numbering import generate_order_no
        from services.stock_primitives import get_default_warehouse
        from core.settings import location_management_enabled, location_required_on_save
        from utils import round_to_2_decimals

        # AI-VOICE-OUT-F01 / AI_PERMISSION_MATRIX.md「维护要求 1」：
        # 语音建单是按能力键 voice_out_draft 注册的 AI 草稿能力，必须经能力矩阵校验，
        # 不能只依赖 @api_role_required('warehouse')。这样能力可被
        # AI_PERMISSION_MATRIX / rollout 灰度 / 总开关统一治理，权限收口在服务端。
        #
        # 注意：这里**不能**用「AI 能力总校验」那个读 current_user 的函数——它依赖
        # Flask-Login 的 current_user，而本端点走 @api_role_required 的 Bearer Token
        # 通道（get_bearer_user() 不会写 current_user），一定拿到 AnonymousUser 而误拒。
        # 正确做法是用已解析出的 user 直接问角色矩阵，并叠加灰度/总开关/草稿开关。
        from ai.policies import AI_CAPABILITY_BUSINESS_ENDPOINTS
        _ai_feature_enabled = native_api_bindings().ai_feature_enabled
        _ai_global_enabled = native_api_bindings().ai_global_enabled
        _ai_permission_denied_text = native_api_bindings().ai_permission_denied_text
        _ai_rollout_mode = native_api_bindings().ai_rollout_mode
        from ai.ops.rollout_control import evaluate_rollout_access
        from ai.tools.registry import get_ai_tool_spec
        # BUG-2026-09-06-003：app 不是包，`from app.ai.policies import` 在生产
        # 布局必然 ModuleNotFoundError（语音建单门禁直接 500）。统一走
        # `from ai.policies import`（app/ 目录在 sys.path，同上方 ai.ops 写法）。
        from ai.policies import is_ai_capability_allowed_for_role

        _voice_cap = 'voice_out_draft'
        _voice_spec = get_ai_tool_spec(_voice_cap)
        _biz_view = app.view_functions.get(AI_CAPABILITY_BUSINESS_ENDPOINTS.get(_voice_cap, ''))
        _biz_roles = getattr(_biz_view, '_required_roles', None) if _biz_view else None
        _voice_decision = evaluate_rollout_access(
            capability=_voice_cap,
            role=user.role,
            user_id=user.id,
            risk_level=(_voice_spec.risk_level if _voice_spec else 'draft'),
            mode=_ai_rollout_mode(),
            allowed_user_ids=None,
            global_enabled=_ai_global_enabled(),
        )
        if not (_voice_spec
                and is_ai_capability_allowed_for_role(
                    _voice_cap, user.role, business_roles=_biz_roles)
                and _voice_decision.allowed
                and _ai_feature_enabled('ai_feature_drafts_enabled', True)):
            return api_json_error(_ai_permission_denied_text(_voice_cap), 403)

        class VoiceOutDraftRequest(BaseModel):
            text: str = Field(min_length=1, max_length=500)
            warehouse: str | None = None
            warehouse_code: str | None = None
            picker: str | None = None
            remark: str | None = None
            # true=只解析匹配（消歧用）；false=建草稿
            dry_run: bool = True
            # 消歧后用户选定的物料编码/数量（dry_run=false 时必填）
            material_code: str | None = None
            quantity: float | None = None

        payload = request.get_json(silent=True) or {}
        try:
            req = VoiceOutDraftRequest.model_validate(payload)
        except Exception as exc:  # noqa: BLE001 - pydantic 校验错误统一转 400
            return api_json_error(f'参数校验失败：{exc}', 400)

        # AI_FIX_TASK: AI-C01-FIX-DELETE-20261229-001
        denied = native_api_bindings().ai_high_risk_denied_response(req.text, only='delete')
        if denied is not None:
            return api_json_error(denied.get_json()['reply'], 403)
        # 仓库必填（未传时默认仓库兜底）
        warehouse_code = (req.warehouse_code or req.warehouse or '').strip()
        warehouse = None
        if warehouse_code:
            from services.warehouse_identity import resolve_warehouse_text
            warehouse = resolve_warehouse_text(warehouse_code)
            if warehouse is None:
                return api_json_error(f'仓库不存在：{warehouse_code}', 400)
            if (warehouse.status or 'active') != 'active':
                return api_json_error(f'仓库 [{warehouse.name}] 已停用', 403)
        else:
            warehouse = get_default_warehouse()
            if warehouse is None:
                return api_json_error('请选择仓库', 400)

        # ① 解析语音文本 → 关键词/数量/规格
        # WMS-VOICE-LLM-001：LLM 优先（自然口语理解），失败回退正则（不猜、不编造）
        parsed = _parse_voice_out_text_llm(req.text) or _parse_voice_out_text(req.text)
        keyword = parsed['keyword']
        spec_hint = parsed['spec_hint']

        if not keyword and not spec_hint:
            # 听不出任何物料信息（如只说「领料」）——导航意图，不是建单
            return api_json_error(
                '没听到物料信息。请说「领8*25螺丝 1000个」这样的完整指令', 400
            )

        # ② 解析物料：优先用用户已确认的编码（第二阶段），否则走六层降级匹配
        if not req.dry_run and req.material_code:
            chosen = Material.query.filter_by(code=req.material_code.strip()).first()
            if chosen is None:
                return api_json_error(f'物料不存在：{req.material_code}', 400)
            matches_payload = [{'material': chosen, 'score': 100, 'strategy': 'user_choice'}]
            match_result = {
                'status': 'success', 'material': chosen,
                'matches': matches_payload, 'root': parsed['keyword'],
                'spec': spec_hint, 'strategies_tried': ['user_choice'],
            }
        else:
            match_result = _match_voice_material(keyword, spec_hint, warehouse)

        # 数量：用户确认值优先，其次语音解析值；都没有则 None（人工填，不猜）
        quantity = req.quantity if req.quantity is not None else parsed['quantity']

        price_dimension_enabled = native_api_bindings().price_dimension_enabled
        prices_visible = price_dimension_enabled()

        def _match_to_json(item):
            material = item['material']
            return {
                'material_id': material.id,
                'code': material.code,
                'name': material.name or '',
                'spec': material.spec or '',
                'unit': material.unit.name if material.unit else '',
                'category': material.category.name if material.category else '',
                **({'price': round_to_2_decimals(material.price or 0)} if prices_visible else {}),
                'score': item['score'],
                'strategy': item['strategy'],
            }

        # ③ dry_run：只返回解析+匹配结果，供客户端消歧
        if req.dry_run:
            return api_json_success({
                'stage': 'preview',
                'heard_text': parsed['raw'],
                'normalized_text': parsed['normalized'],
                'keyword': keyword,
                'root': match_result['root'],
                'spec': spec_hint,
                'quantity': quantity,
                'unit': parsed['unit'],
                'match_status': match_result['status'],
                'matches': [_match_to_json(m) for m in match_result['matches']],
                'strategies_tried': match_result['strategies_tried'],
                'warehouse': warehouse.name if warehouse else '',
                'warehouse_code': warehouse.code if warehouse else '',
                # 降级说明：让客户端能告诉用户"我做了什么努力"（R5 不编造）
                'degraded': match_result['status'] != 'success',
            }, '解析完成' if match_result['status'] == 'success'
               else '请选择物料' if match_result['status'] == 'multiple'
               else '未找到匹配物料')

        # ④ 建草稿：必须是唯一确定的物料（多命中不允许擅自建单）
        material = match_result['material']
        if material is None:
            return api_json_error(
                '未能确定物料，请先选择具体物料后再生成草稿', 400
            )
        if quantity is None or quantity <= 0:
            return api_json_error(
                '未识别到数量，请补充数量后再生成草稿（如「领8*25螺丝 1000个」）', 400
            )

        # 库位：开库位管理且强制时，以仓库名兜底（与 scan_batch_draft 一致）
        location = (warehouse.name or '').strip()
        if location_management_enabled() and location_required_on_save() and not location:
            return api_json_error('启用库位管理后，出库草稿必须填写仓库/库位', 400)

        try:
            from services.device_quantities import check_device_quantity
            from services.entry_precision import review_mobile_decimals
            try:
                check_device_quantity(material, quantity)
            except ValueError as error:
                db.session.rollback()
                return api_json_error(f'{material.code} {material.name}：{error}', 400)
            voice_review = review_mobile_decimals('语音出库草稿', [[quantity]], {'quantity': 0}, action='提交')
            if voice_review is not None:
                db.session.rollback()
                return voice_review
            qty = round_to_2_decimals(quantity)
            price = round_to_2_decimals(material.price or 0)
            order = OutOrder(
                order_no=generate_order_no('OU'),
                date=date.today(),
                business_type='领料单',
                warehouse=warehouse.name,
                location=location,
                purpose='语音建单（待确认）',
                remark=(req.remark or '').strip()[:200],
                picker=(req.picker or '').strip()[:50] or None,
                status='pending',  # 草稿：人工确认后才 deduct_stock
                operator_id=user.id,
            )
            db.session.add(order)
            db.session.flush()
            db.session.add(OutOrderItem(
                out_order_id=order.id,
                material_id=material.id,
                quantity=qty,
                price=price,
                amount=round_money_product(qty, price),
            ))
            order.total_amount = sum(item.amount or 0 for item in order.items)
            db.session.commit()

            return api_json_success({
                'stage': 'created',
                'order_id': order.id,
                'order_no': order.order_no,
                'status': order.status,
                'warehouse': order.warehouse,
                'picker': order.picker or '',
                'heard_text': parsed['raw'],
                'items': [{
                    'material_id': material.id,
                    'code': material.code,
                    'name': material.name or '',
                    'spec': material.spec or '',
                    'unit': material.unit.name if material.unit else '',
                    'quantity': qty,
                }],
            }, f'已生成待确认草稿：{order.order_no}')
        except Exception:  # noqa: BLE001
            db.session.rollback()
            app.logger.exception('Mobile voice out draft failed')
            return api_json_error('语音建单草稿生成失败，请稍后重试', 500)

    # ------------------------------------------------------------------
    # AI-VOICE-INTENT-001：语音意图理解端点（App 本地 contains 的 LLM 替代）
    #
    # 背景：App 端 parseCommand 是 13 个 contains 对暗号，「我要领点螺丝」这类
    # 口语永远「未识别到可执行指令」。本端点把 ASR 文本交给后端 LLM 意图路由
    # （复用 PC AI 助手的 _ai_call_llm_intent，同一套 prompt/口径），返回
    # 移动端动作协议；App 本地 contains 降级为 LLM 不可用时的兜底。
    #
    # 边界：本端点只做「意图 → 动作建议」，不执行任何业务写操作（不建草稿、
    # 不改库存）；create_out_* 仅告知 App 走已有 voice_out_draft 建单链路。
    @app.route('/api/mobile/voice_intent', methods=['POST'])
    @csrf.exempt
    @api_role_required('warehouse')
    @mobile_api_idempotent('voice_intent')
    def native_api_voice_intent(user):
        from pydantic import BaseModel, Field
        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success

        class VoiceIntentRequest(BaseModel):
            text: str = Field(min_length=1, max_length=300)

        req_body = request.get_json(silent=True) or {}
        try:
            req = VoiceIntentRequest(**req_body)
        except Exception:  # noqa: BLE001
            return api_json_error('请求参数不合法', 400)
        text = req.text.strip()

        # AUD-037：高危业务指令前置拦截（不耗 LLM、不回退本地执行）
        _ai_call_llm_intent = native_api_bindings().ai_call_llm_intent
        _ai_global_enabled = native_api_bindings().ai_global_enabled
        _ai_high_risk_denied_response = native_api_bindings().ai_high_risk_denied_response
        denied_resp = _ai_high_risk_denied_response(text)
        if denied_resp is not None:
            denied_body = denied_resp.get_json(silent=True) or {}
            return api_json_success({
                'action': 'reply',
                'intent': 'high_risk_blocked',
                'speak': str(denied_body.get('reply') or '该操作属于高危业务动作，请人工在单据页面核对执行。'),
                'cards': [],
            }, '高危指令已拦截')

        # LLM 不可用（未配置/总开关关闭）→ 明确告知 App 走本地兜底，不猜
        if not _ai_global_enabled():
            return api_json_success({
                'action': 'fallback_local',
                'reason': 'ai_disabled',
            }, 'AI 功能未启用')
        if not _mobile_capability_allowed(user, 'knowledge_base'):
            return api_json_success({
                'action': 'fallback_local',
                'reason': 'permission_denied',
            }, '当前账号不能使用语音助手')
        # AI_FIX_TASK: WMS-AI-THINK-001-FIX-REPORTS。沿用下方 Bearer 登录上下文与权限检查。
        from ai.read_queries import is_purchase_arrival_query
        from ai.business_reads import _local_read
        intent_payload = _ai_call_llm_intent(text)
        problem = request.environ.get('wms.ai.intent_error')
        if problem:
            return api_json_success({'action': 'reply', 'speak': problem, 'cards': []}, '语音识别服务异常')
        arrival = is_purchase_arrival_query(text)
        if arrival:
            intent_payload = {'intent': 'today_received_materials', 'params': {}}
        elif _local_read(text):
            intent_payload = {'intent': 'local_business_read', 'params': {}}
        if not intent_payload:
            return api_json_success({
                'action': 'fallback_local',
                'reason': 'llm_unavailable',
            }, 'LLM 意图不可用，请用本地指令')

        intent = intent_payload.get('intent')
        params = intent_payload.get('params') or {}
        if intent == 'create_out_order_draft' and _voice_param_present(params, _VOICE_MATERIAL_KEYS):
            if _mobile_capability_allowed(user, 'voice_out_draft', drafts=True):
                return api_json_success({
                    'action': 'voice_out_draft',
                    'intent': intent,
                    'text': text,
                    'speak': '好的，先核对领料内容',
                }, '先核对领料内容')
            return api_json_success({
                'action': 'reply',
                'intent': intent,
                'speak': '领料草稿当前未开放，请到出库页手工开单',
                'cards': [],
            }, '领料草稿未开放')

        # intent → 移动端动作映射（App Screen 有限，无对应页面的返回 reply 文本）
        # 说明：query_material/stock_alerts 等查询类在 App 端落到对应页面后
        # 由页面自身带参查询；此处只导航不传业务参数（页面尚无深链参数协议）。
        _NAV = {
            'create_in_order_draft': ('inbound', '好的，打开入库页'),
            'create_out_order_draft': ('outbound', '好的，打开出库页'),
            'create_check_draft': ('stocktake', '好的，打开盘点页'),
            'query_material': ('stock_query', '好的，打开查库存'),
            'stock_alerts': ('overview_alerts', '好的，打开库存告警'),
            'pending_documents': ('overview_orders', '好的，打开待处理单据'),
            'today_issued_materials': ('in_out_detail_report', '好的，打开出入库明细'),
            'today_received_materials': ('in_out_detail_report', '好的，打开出入库明细'),
            'today_summary': ('home', '好的，回到首页看板'),
            'delivery_note_inbound': ('document_ocr', '好的，打开识别单据'),
        }
        screen_key, speak = _NAV.get(intent, (None, None))
        if intent == 'today_issued_materials':
            # 通用收发明细不保留今日、已完成和领料等业务范围。
            screen_key = None
        if intent == 'today_received_materials':
            from ai.read_queries import inbound_business_types
            if arrival or inbound_business_types(text):
                # 通用出入库明细页不能携带此类型，直接回复后台筛选后的明细。
                screen_key = None
        if (
            screen_key
            and intent != 'today_summary'
            and _voice_param_present(params, _VOICE_FILTER_KEYS)
        ):
            screen_key = None
        if screen_key:
            return api_json_success({
                'action': 'navigate',
                'screen': screen_key,
                'intent': intent,
                'speak': speak,
            }, speak or '导航指令')

        # AUD-009 & AUD-037：无页面映射的 intent 执行前先拦截高危指令词；
        # 仅在当前请求上下文绑定 g._login_user，绝不调 login_user(user) 签发全站 Web Session Cookie。
        from flask import g
        _ai_execute_intent = native_api_bindings().ai_execute_intent
        _ai_high_risk_denied_response = native_api_bindings().ai_high_risk_denied_response
        denied_resp = _ai_high_risk_denied_response(text)
        if denied_resp is not None:
            denied_body = denied_resp.get_json(silent=True) or {}
            return api_json_success({
                'action': 'reply',
                'intent': intent,
                'speak': str(denied_body.get('reply') or '该操作属于高危业务动作，请人工在单据页面核对执行。'),
                'cards': [],
            }, '高危指令已拦截')
        had_prev_login = hasattr(g, '_login_user')
        prev_login_user = getattr(g, '_login_user', None)
        try:
            g._login_user = user
            g._wms_bearer_user = user
            context = {'page_url': '/mobile/voice', 'page_title': '语音助手'}
            if intent == 'local_business_read':
                from ai.read_queries import read_query_response
                resp = read_query_response(text, context, [])
            else:
                resp = _ai_execute_intent(text, intent_payload, context=context)
            reply = ''
            cards = []
            if resp is not None:
                try:
                    body = resp.get_json() or {}
                    reply = str(body.get('reply') or '')
                    cards = body.get('cards') or []
                except Exception:  # noqa: BLE001
                    reply = ''
            if reply:
                # PC reply 可能带 markdown 表格（分析类），App 侧以文本展示
                return api_json_success({
                    'action': 'reply',
                    'intent': intent,
                    'speak': reply,
                    'cards': _slim_mobile_cards(cards),
                }, '语音回复')
        except Exception:  # noqa: BLE001
            app.logger.exception('voice_intent execute failed')
        finally:
            if had_prev_login:
                g._login_user = prev_login_user
            elif hasattr(g, '_login_user'):
                delattr(g, '_login_user')

        # 意图明确但执行失败/空回复：让 App 走本地兜底（例如建单动词命中）
        return api_json_success({
            'action': 'fallback_local',
            'reason': 'intent_no_mapping',
            'intent': intent,
        }, '请使用标准指令说法')



    # ---------------------------------------------------------------------------
    # AI-ASSISTANT-MOBILE-001：App 端 AI 助手对话端点。
    #
    # 背景：AI 助手此前只有 PC web 入口（/api/ai/warehouse_assistant），App 全部
    # 40 个端点无任何 AI 对话入口，仓库端手机用户完全用不上 AI 助手的 28 个意图
    # （查库存/查单号/今日概况/五类建单草稿/分析类问答）。
    #
    # 设计：
    # - 与 PC 共用同一处理函数 _ai_handle_warehouse_assistant_request（含高危
    #   拦截、意图路由、草稿生成、图片识别、知识库全链路），保证双端行为一致，
    #   不长第二套逻辑；
    # - PC 返回 {status, reply, cards, actions}（flask Response）；App 侧把
    #   cards/actions 原样透传（App 用 route_key/actions 里 label 提示，页面跳转
    #   由 App 端 screenByRouteKey/意图映射自行决定，跳转协议同 voice_intent）；
    # - 每轮对话写 ai_conversation/ai_message（经 audit.py），App 与 PC 后续可共享
    #   「对话历史恢复」能力（AI-ASSISTANT-HISTORY-001 前提）；
    # - 鉴权同 document_ocr：web_or_api_role_required + Bearer token，仓库角色可用。
    # ---------------------------------------------------------------------------
    @app.route('/api/mobile/assistant_chat', methods=['POST'])
    @csrf.exempt
    @api_role_required('warehouse')
    @mobile_api_idempotent('assistant_chat')
    def native_api_assistant_chat(user):
        from pydantic import BaseModel, Field

        from core.responses import api_json_error
        from services.mobile_payloads import api_json_success

        class AssistantChatRequest(BaseModel):
            # AUDIT-2026-10-07-009-P2：有附件时允许空文本（纯图/纯文件直接发送）
            text: str = Field('', max_length=2000)
            image: str | None = Field(None, max_length=10_000_000)  # base64，可选
            file: str | None = Field(None, max_length=10_000_000)  # base64，可选
            file_name: str | None = Field(None, max_length=255)  # 文件名（解析用）
            conversation_id: int | None = Field(None, gt=0, le=2**63 - 1)

        payload = request.get_json(silent=True) or {}
        try:
            req = AssistantChatRequest(**payload)
        except Exception:  # noqa: BLE001
            return api_json_error('消息内容不能为空且不超过 2000 字', 400)

        text = req.text.strip()
        if not text and not req.image and not (req.file and req.file_name):
            return api_json_error('消息内容不能为空', 400)

        _ai_handle_warehouse_assistant_request = native_api_bindings().ai_handle_warehouse_assistant_request
        _ai_global_enabled = native_api_bindings().ai_global_enabled

        if not _ai_global_enabled():
            return api_json_success({
                'action': 'reply',
                'reply': 'AI 功能当前已由管理员关闭，请联系管理员在系统设置中开启。',
            }, 'AI 未启用')
        if not _mobile_capability_allowed(user, 'knowledge_base'):
            return api_json_error('当前账号没有权限使用 AI 助手', 403)

        # AUD-009：仅在当前请求上下文绑定 g._login_user 供共用 AI 逻辑读取 current_user，
        # 绝不调用 login_user(user) 向无状态 Bearer 响应注入 Web Session Cookie。
        from flask import g
        g._login_user = user
        g._wms_bearer_user = user
        g.ai_history_channel = 'mobile'
        g.ai_bound_conversation_id = None
        g.ai_requested_conversation_id = None
        # 移动幂等层已校验回放权限，非 2xx 会释放占位，不会持久化限流结果。
        from ai.rate_guard import _rate_limited_response
        limited = _rate_limited_response()
        if limited is not None:
            return limited

        # AI_FIX_TASK: WMS-AI-THINK-001-FIX-CONTEXT
        # Android 只在成功返回新编号时更新会话。旧编号无效时不把本轮追问当独立指令执行。
        if req.conversation_id:
            from ai.audit import create_conversation, get_conversation
            conv = get_conversation(req.conversation_id, user_id=user.id)
            if not conv or conv.status != 'active':
                fresh = create_conversation(user.id)
                return api_json_success({
                    'action': 'reply', 'conversation_id': fresh.id, 'cards': [], 'actions': [],
                    'reply': '原会话不可用，已开启新会话。本次未处理，请重新发送完整问题及所需附件。',
                }, 'AI 助手回复')
            g.ai_requested_conversation_id = conv.id

        # BUG-2026-10-07-009：App 支持上传图片/文件给 AI 识别
        # AUDIT-2026-10-07-009-P3：MIME 按图片二进制头嗅探（PNG/WEBP/GIF/BMP），
        # 不再写死 jpeg——相册选 PNG/HEIC 转 JPEG 之外的格式时 MIME 与内容不符，
        # 严格的 vision API 会拒。嗅探失败回退 jpeg（相机拍照恒为 JPEG）。
        images = []
        if req.image:
            # 图片大小预检：base64 超过 5MB（约 3.7MB 原图）拒绝，避免 vision 超时
            if len(req.image) > 5 * 1024 * 1024:
                return api_json_error('图片太大（超过 5MB），请压缩后重试', 400)
            try:
                img_bytes = base64.b64decode(req.image, validate=True)
            except ValueError:
                return api_json_error('图片编码无效，请重新选择图片', 400)
            if img_bytes.startswith(b'\x89PNG\r\n\x1a\n'):
                mime = 'image/png'
            elif img_bytes[:4] == b'RIFF' and img_bytes[8:12] == b'WEBP':
                mime = 'image/webp'
            elif img_bytes[:6] in (b'GIF87a', b'GIF89a'):
                mime = 'image/gif'
            elif img_bytes[:2] == b'BM':
                mime = 'image/bmp'
            else:
                mime = 'image/jpeg'
            images.append({'data_url': f'data:{mime};base64,{req.image}'})
        files = []
        if req.file and req.file_name:
            files.append({'data_url': f'data:application/octet-stream;base64,{req.file}', 'name': req.file_name})

        resp = _ai_handle_warehouse_assistant_request({
            'message': text,
            'page_url': '/mobile/assistant',
            'page_title': 'AI 助手（App）',
            'images': images if images else None,
            'files': files if files else None,
        })
        if resp is None:
            return api_json_error('AI 助手暂时不可用，请稍后重试', 503)

        # PC 通道错误分支返回 (Response, code) 元组
        if isinstance(resp, tuple):
            try:
                body = resp[0].get_json(silent=True) or {}
                msg = str(body.get('msg') or '处理失败')
            except Exception:  # noqa: BLE001
                msg = '处理失败'
            return api_json_error(msg, int(resp[1]) if len(resp) > 1 else 400)

        try:
            body = resp.get_json(silent=True) or {}
        except Exception:  # noqa: BLE001
            body = {}
        reply = str(body.get('reply') or '')
        if not reply:
            return api_json_error('AI 助手没有返回有效回复，请换个说法试试', 502)

        from flask import g
        conversation_id = getattr(g, 'ai_bound_conversation_id', None)

        return api_json_success({
            'action': 'reply',
            'reply': reply,
            'cards': body.get('cards') or [],
            'actions': body.get('actions') or [],
            'conversation_id': conversation_id,
        }, 'AI 助手回复')
