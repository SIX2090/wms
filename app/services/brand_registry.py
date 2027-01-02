# -*- coding: utf-8 -*-
"""全品牌基础配置与别名解析服务。支持数据库动态扩展，不把品牌写死在业务流程里。"""
from __future__ import annotations

import json
import unicodedata
from types import SimpleNamespace

from sqlalchemy import inspect as sa_inspect

from db import db
from models import BrandMaster

# 重点品牌 + 工控自动化 + 电气元器件 + 气动机械 + 现有 WMS 高频本地品牌（严格区分不同厂家）
BUILTIN_BRANDS: tuple[dict, ...] = (
    # 第一批重点支持品牌
    dict(code='schneider', name='施耐德', english_name='Schneider Electric', category_group='第一批重点品牌',
         aliases=['施耐德', '施耐德电气', 'Schneider', 'Schneider Electric', 'SE'],
         ambiguous_aliases=[], match_strategy='order_code', priority=10,
         remark='优先原厂订货号，兼容历史规格栏填写订货号与 CVS 完整规格提示'),
    dict(code='mitsubishi', name='三菱电机', english_name='Mitsubishi Electric', category_group='第一批重点品牌',
         aliases=['三菱电机', 'Mitsubishi Electric', 'MITSUBISHI ELECTRIC', 'MELSEC', 'MELSERVO'],
         ambiguous_aliases=['三菱', 'MITSUBISHI'], match_strategy='order_code_or_model', priority=20,
         remark='优先原厂订货号，其次完整型号，严禁删除斜杠、连接符及有效后缀'),
    dict(code='chint', name='正泰', english_name='CHINT', category_group='第一批重点品牌',
         aliases=['正泰', '正泰电器', '正泰电气', 'CHINT', '正泰昆仑', '正泰昆仑系列'],
         ambiguous_aliases=[], match_strategy='model_with_params', priority=30,
         required_params=['poles', 'rated_current', 'trip_curve'],
         remark='优先订货号，无订货号按系列核对极数、额定电流、脱扣曲线等关键参数'),
    dict(code='delixi', name='德力西电气', english_name='DELIXI Electric', category_group='第一批重点品牌',
         aliases=['德力西电气', '德力西', 'DELIXI', 'DELIXI Electric'],
         ambiguous_aliases=[], match_strategy='model_with_params', priority=40,
         required_params=['poles', 'rated_current', 'trip_curve'],
         remark='优先订货号，无订货号按系列核对关键规格参数'),
    dict(code='siemens', name='西门子', english_name='SIEMENS', category_group='第一批重点品牌',
         aliases=['西门子', '西门子电气', 'SIEMENS', 'SIMATIC', 'SINAMICS'],
         ambiguous_aliases=[], match_strategy='order_code', priority=50,
         extract_regex=r'\b(?:6ES7|6AV[0-9]|6EP[0-9]|6GK[0-9]|6SL[0-9]|6SE[0-9]|3RT[0-9]|3RV[0-9]|3RH[0-9]|3RU[0-9]|5SY[0-9]|5SJ[0-9])[A-Z0-9-]{4,24}\b',
         remark='优先完整原厂订货号（MLFB）'),
    dict(code='omron', name='欧姆龙', english_name='OMRON', category_group='第一批重点品牌',
         aliases=['欧姆龙', 'OMRON'],
         ambiguous_aliases=[], match_strategy='order_code_or_model', priority=60,
         remark='优先完整产品型号或订货号'),
    dict(code='abb', name='ABB', english_name='ABB', category_group='第一批重点品牌',
         aliases=['ABB', 'ABB电气', 'ABB电器'],
         ambiguous_aliases=[], match_strategy='order_code_or_model', priority=70,
         remark='优先官方产品订货代码或完整型号'),

    # 第二批常用工控自动化品牌
    dict(code='inovance', name='汇川技术', english_name='Inovance', category_group='工控自动化',
         aliases=['汇川技术', '汇川', 'Inovance', 'INOVANCE'], match_strategy='order_code_or_model', priority=110),
    dict(code='delta', name='台达', english_name='Delta', category_group='工控自动化',
         aliases=['台达', '台达电子', 'Delta', 'DELTA'], match_strategy='order_code_or_model', priority=120),
    dict(code='panasonic', name='松下', english_name='Panasonic', category_group='工控自动化',
         aliases=['松下', '松下电器', 'Panasonic', 'PANASONIC'], match_strategy='order_code_or_model', priority=130),
    dict(code='yaskawa', name='安川', english_name='YASKAWA', category_group='工控自动化',
         aliases=['安川', '安川电机', 'YASKAWA'], match_strategy='order_code_or_model', priority=140),
    dict(code='fuji_electric', name='富士电机', english_name='Fuji Electric', category_group='工控自动化',
         aliases=['富士电机', '富士', 'Fuji Electric', 'FUJI'], match_strategy='order_code_or_model', priority=150),
    dict(code='keyence', name='基恩士', english_name='KEYENCE', category_group='工控自动化',
         aliases=['基恩士', 'KEYENCE'], match_strategy='order_code_or_model', priority=160),
    dict(code='sick', name='施克', english_name='SICK', category_group='工控自动化',
         aliases=['施克', '西克', 'SICK'], match_strategy='order_code_or_model', priority=170),
    dict(code='ifm', name='易福门', english_name='IFM', category_group='工控自动化',
         aliases=['易福门', 'IFM'], match_strategy='order_code_or_model', priority=180),
    dict(code='turck', name='图尔克', english_name='TURCK', category_group='工控自动化',
         aliases=['图尔克', 'TURCK'], match_strategy='order_code_or_model', priority=190),
    dict(code='pepperl_fuchs', name='倍加福', english_name='Pepperl+Fuchs', category_group='工控自动化',
         aliases=['倍加福', 'Pepperl+Fuchs', 'P+F'], match_strategy='order_code_or_model', priority=200),
    dict(code='autonics', name='奥托尼克斯', english_name='Autonics', category_group='工控自动化',
         aliases=['奥托尼克斯', 'Autonics', 'AUTONICS'], match_strategy='order_code_or_model', priority=210),
    dict(code='weintek', name='威纶通', english_name='Weintek', category_group='工控自动化',
         aliases=['威纶通', 'Weintek', 'WEINTEK'], match_strategy='order_code_or_model', priority=220),
    dict(code='mcgs', name='昆仑通态', english_name='MCGS', category_group='工控自动化',
         aliases=['昆仑通态', 'MCGS'], match_strategy='order_code_or_model', priority=230),
    dict(code='xinje', name='信捷', english_name='XINJE', category_group='工控自动化',
         aliases=['信捷', '信捷电气', 'XINJE'], match_strategy='order_code_or_model', priority=240),
    dict(code='hcfa', name='禾川', english_name='HCFA', category_group='工控自动化',
         aliases=['禾川', '禾川科技', 'HCFA'], match_strategy='order_code_or_model', priority=250),
    dict(code='leadshine', name='雷赛', english_name='Leadshine', category_group='工控自动化',
         aliases=['雷赛', '雷赛智能', 'Leadshine', 'LEADSHINE'], match_strategy='order_code_or_model', priority=260),
    dict(code='invt', name='英威腾', english_name='INVT', category_group='工控自动化',
         aliases=['英威腾', 'INVT'], match_strategy='order_code_or_model', priority=270),

    # 常用电气元器件品牌（严格区分不同厂家：人民电器 ≠ 上海人民；菲尼克斯 ≠ 国内凤凰端子）
    dict(code='people_electric', name='人民电器', english_name='PEOPLE Electric', category_group='电气元器件',
         aliases=['人民电器', 'PEOPLE'], match_strategy='model_with_params', priority=310),
    dict(code='tengen', name='天正电气', english_name='TENGEN', category_group='电气元器件',
         aliases=['天正电气', '天正', 'TENGEN'], match_strategy='model_with_params', priority=320),
    dict(code='nader', name='良信电器', english_name='Nader', category_group='电气元器件',
         aliases=['良信电器', '良信', 'Nader', 'NADER'], match_strategy='model_with_params', priority=330),
    dict(code='changshu', name='常熟开关', english_name='Changshu Switchgear', category_group='电气元器件',
         aliases=['常熟开关', '常熟'], match_strategy='model_with_params', priority=340),
    dict(code='shanghai_people', name='上海人民', english_name='Shanghai People', category_group='电气元器件',
         aliases=['上海人民', '上海人民电器', '上联'], match_strategy='model_with_params', priority=350,
         remark='独立厂家，不得与温州人民电器合并'),
    dict(code='hangzhou_zhijiang', name='杭州之江', english_name='Hangzhou Zhijiang', category_group='电气元器件',
         aliases=['杭州之江', '之江开关'], match_strategy='model_with_params', priority=360),
    dict(code='idec', name='和泉', english_name='IDEC', category_group='电气元器件',
         aliases=['和泉', '和泉电气', 'IDEC'], match_strategy='order_code_or_model', priority=370),
    dict(code='moeller', name='金钟穆勒', english_name='Moeller', category_group='电气元器件',
         aliases=['金钟穆勒', '穆勒', 'Moeller', 'MOELLER'], match_strategy='order_code_or_model', priority=380),
    dict(code='eaton', name='伊顿', english_name='Eaton', category_group='电气元器件',
         aliases=['伊顿', '伊顿电气', 'Eaton', 'EATON'], match_strategy='order_code_or_model', priority=390),
    dict(code='phoenix_contact', name='菲尼克斯', english_name='Phoenix Contact', category_group='电气元器件',
         aliases=['菲尼克斯', '菲尼克斯电气', 'Phoenix Contact', 'PHOENIX CONTACT'],
         match_strategy='order_code', priority=400,
         remark='德国 Phoenix Contact，禁止与国内凤凰铜接线端子合并'),
    dict(code='weidmuller', name='魏德米勒', english_name='Weidmüller', category_group='电气元器件',
         aliases=['魏德米勒', 'Weidmüller', 'Weidmuller', 'WEIDMULLER'], match_strategy='order_code', priority=410),
    dict(code='wago', name='万可', english_name='WAGO', category_group='电气元器件',
         aliases=['万可', 'WAGO'], match_strategy='order_code', priority=420),
    dict(code='meanwell', name='明纬', english_name='MEAN WELL', category_group='电气元器件',
         aliases=['明纬', '明纬电源', 'MEAN WELL', 'MEANWELL'], match_strategy='order_code_or_model', priority=430),
    dict(code='hongfa', name='宏发', english_name='HONGFA', category_group='电气元器件',
         aliases=['宏发', '宏发继电器', 'HONGFA'], match_strategy='order_code_or_model', priority=440),

    # 气动及机械配件品牌
    dict(code='airtac', name='亚德客', english_name='AirTAC', category_group='气动及机械配件',
         aliases=['亚德客', 'AirTAC', 'AIRTAC'], match_strategy='order_code_or_model', priority=510),
    dict(code='smc', name='SMC', english_name='SMC', category_group='气动及机械配件',
         aliases=['SMC'], match_strategy='order_code_or_model', priority=520),
    dict(code='festo', name='费斯托', english_name='FESTO', category_group='气动及机械配件',
         aliases=['费斯托', 'FESTO'], match_strategy='order_code_or_model', priority=530),
    dict(code='hiwin', name='上银', english_name='HIWIN', category_group='气动及机械配件',
         aliases=['上银', 'HIWIN'], match_strategy='order_code_or_model', priority=540),
    dict(code='thk', name='THK', english_name='THK', category_group='气动及机械配件',
         aliases=['THK'], match_strategy='order_code_or_model', priority=550),
    dict(code='nsk', name='NSK', english_name='NSK', category_group='气动及机械配件',
         aliases=['NSK'], match_strategy='order_code_or_model', priority=560),
    dict(code='skf', name='SKF', english_name='SKF', category_group='气动及机械配件',
         aliases=['SKF'], match_strategy='order_code_or_model', priority=570),
    dict(code='ntn', name='NTN', english_name='NTN', category_group='气动及机械配件',
         aliases=['NTN'], match_strategy='order_code_or_model', priority=580),
    dict(code='misumi', name='米思米', english_name='MISUMI', category_group='气动及机械配件',
         aliases=['米思米', 'MISUMI'], match_strategy='order_code_or_model', priority=590),

    # 结合现有 WMS 实际物料资料补充的高频品牌（独立厂家，严禁误合并）
    dict(code='guoyou', name='国优', english_name='GUOYOU', category_group='本厂常用品牌',
         aliases=['国优'], match_strategy='order_code_or_model', priority=610),
    dict(code='fenghuang_terminal', name='凤凰', english_name='Fenghuang Terminal', category_group='本厂常用品牌',
         aliases=['凤凰'], match_strategy='order_code_or_model', priority=620,
         remark='国内铜接线端子品牌，与德国菲尼克斯(Phoenix Contact)严格区分'),
    dict(code='shinuo', name='时诺', english_name='SHINUO', category_group='本厂常用品牌',
         aliases=['时诺'], match_strategy='order_code_or_model', priority=630),
    dict(code='yuandong', name='远东', english_name='Far East Cable', category_group='本厂常用品牌',
         aliases=['远东', '远东电缆'], match_strategy='order_code_or_model', priority=640),
    dict(code='baosheng', name='宝胜', english_name='BAOSHENG', category_group='本厂常用品牌',
         aliases=['宝胜电线', '宝胜电缆', '宝胜科技创新股份有限公司'],
         match_strategy='model_with_params', priority=645,
         required_params=['wire_type', 'rated_voltage', 'section', 'color']),
    dict(code='xintai', name='信太', english_name='XINTAI', category_group='本厂常用品牌',
         aliases=['信太'], match_strategy='order_code_or_model', priority=650),
    dict(code='foshan_guanghu', name='佛山广互', english_name='Foshan Guanghu', category_group='本厂常用品牌',
         aliases=['佛山广互', '广互'], match_strategy='order_code_or_model', priority=660),
    dict(code='eagtop', name='上海鹰峰', english_name='EAGTOP', category_group='本厂常用品牌',
         aliases=['上海鹰峰', 'EAGTOP', 'EAGTOP上海鹰峰'], match_strategy='order_code_or_model', priority=670),
    dict(code='kejia', name='科佳', english_name='KEJIA', category_group='本厂常用品牌',
         aliases=['科佳'], match_strategy='order_code_or_model', priority=680),
    dict(code='shihlin', name='士林', english_name='Shihlin Electric', category_group='本厂常用品牌',
         aliases=['士林', '士林电机', 'Shihlin'], match_strategy='order_code_or_model', priority=690),
    dict(code='moxa', name='MOXA', english_name='MOXA', category_group='本厂常用品牌',
         aliases=['MOXA', '摩莎'], match_strategy='order_code_or_model', priority=700),
)


def _norm_key(value: str) -> str:
    text = unicodedata.normalize('NFKC', str(value or '')).strip()
    return ' '.join(text.split()).lower()


def _parse_json_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return [str(item).strip() for item in parsed if str(item).strip()] if isinstance(parsed, list) else []
    except (ValueError, TypeError):
        return []


def _brand_table_ready(session=None) -> bool:
    sess = session if session is not None else db.session
    try:
        conn = sess.connection()
        return bool(conn is not None and sa_inspect(conn).has_table('brand_master'))
    except Exception:
        return False


def ensure_default_brands(commit: bool = False, session=None) -> int:
    """幂等补充内置标准品牌，不覆盖已有手工调整。"""
    sess = session if session is not None else db.session
    if getattr(sess, '_flushing', False) or not _brand_table_ready(sess):
        return 0
    existing_codes = {row[0] for row in sess.query(BrandMaster.code).all()}
    existing_names = {row[0] for row in sess.query(BrandMaster.name).all()}
    added = 0
    for spec in BUILTIN_BRANDS:
        if spec['code'] in existing_codes or spec['name'] in existing_names:
            continue
        sess.add(BrandMaster(
            code=spec['code'],
            name=spec['name'],
            english_name=spec.get('english_name', ''),
            category_group=spec.get('category_group', '扩展品牌'),
            aliases_json=json.dumps(spec.get('aliases', []), ensure_ascii=False),
            ambiguous_aliases_json=json.dumps(spec.get('ambiguous_aliases', []), ensure_ascii=False),
            match_strategy=spec.get('match_strategy', 'order_code_or_model'),
            case_sensitive=bool(spec.get('case_sensitive', False)),
            required_params_json=json.dumps(spec.get('required_params', []), ensure_ascii=False),
            extract_regex=spec.get('extract_regex', ''),
            priority=int(spec.get('priority', 100)),
            is_active=True,
            is_builtin=True,
            remark=spec.get('remark', ''),
        ))
        added += 1
    if added:
        sess.flush()
        if commit:
            sess.commit()
    return added


def _memory_brands() -> list[SimpleNamespace]:
    items = []
    for idx, spec in enumerate(BUILTIN_BRANDS, start=1):
        items.append(SimpleNamespace(
            id=None,
            code=spec['code'],
            name=spec['name'],
            english_name=spec.get('english_name', ''),
            category_group=spec.get('category_group', '扩展品牌'),
            aliases_json=json.dumps(spec.get('aliases', []), ensure_ascii=False),
            ambiguous_aliases_json=json.dumps(spec.get('ambiguous_aliases', []), ensure_ascii=False),
            match_strategy=spec.get('match_strategy', 'order_code_or_model'),
            case_sensitive=bool(spec.get('case_sensitive', False)),
            required_params_json=json.dumps(spec.get('required_params', []), ensure_ascii=False),
            extract_regex=spec.get('extract_regex', ''),
            priority=int(spec.get('priority', 100)),
            is_active=True,
            is_builtin=True,
            remark=spec.get('remark', ''),
        ))
    return items


def list_brands(active_only: bool = True, session=None) -> list:
    """只读获取当前可用品牌配置列表（表未就绪或尚未初始化时安全回退内置配置，绝不触发 flush）。"""
    sess = session if session is not None else db.session
    if not _brand_table_ready(sess):
        return _memory_brands()
    query = sess.query(BrandMaster)
    if active_only:
        query = query.filter(BrandMaster.is_active.is_(True))
    rows = query.order_by(BrandMaster.priority.asc(), BrandMaster.id.asc()).all()
    if not rows:
        return _memory_brands()
    return rows


def get_brand_by_code(code: str, session=None):
    """按品牌编码查找标准品牌。"""
    key = _norm_key(code)
    if not key:
        return None
    for brand in list_brands(active_only=False, session=session):
        if _norm_key(brand.code) == key:
            return brand
    return None


def brand_all_alias_keys(brand) -> set[str]:
    """返回品牌的全部标准化可匹配文本键（含标准名、英文名、别名及歧义别名）。"""
    keys = {_norm_key(brand.name), _norm_key(brand.code)}
    if brand.english_name:
        keys.add(_norm_key(brand.english_name))
    for item in _parse_json_list(brand.aliases_json):
        keys.add(_norm_key(item))
    for item in _parse_json_list(brand.ambiguous_aliases_json):
        keys.add(_norm_key(item))
    keys.discard('')
    return keys


def resolve_brand(raw: str | None, session=None) -> tuple[object | None, str]:
    """解析任意品牌输入，返回 (brand, match_kind: exact|alias|ambiguous|none)。"""
    key = _norm_key(raw or '')
    if not key:
        return None, 'none'
    brands = list_brands(active_only=False, session=session)
    for brand in brands:
        if key in (_norm_key(brand.name), _norm_key(brand.code), _norm_key(brand.english_name)):
            return brand, 'exact'
    for brand in brands:
        aliases = {_norm_key(item) for item in _parse_json_list(brand.aliases_json)}
        if key in aliases:
            return brand, 'alias'
    for brand in brands:
        ambiguous = {_norm_key(item) for item in _parse_json_list(brand.ambiguous_aliases_json)}
        if key in ambiguous:
            return brand, 'ambiguous'
    return None, 'none'


def serialize_brand(brand) -> dict:
    """序列化标准品牌与规则配置，供电脑端与移动端消费。"""
    return dict(
        id=brand.id,
        code=brand.code,
        name=brand.name,
        english_name=brand.english_name or '',
        category_group=brand.category_group or '',
        aliases=_parse_json_list(brand.aliases_json),
        ambiguous_aliases=_parse_json_list(brand.ambiguous_aliases_json),
        match_strategy=brand.match_strategy or 'order_code_or_model',
        case_sensitive=bool(brand.case_sensitive),
        required_params=_parse_json_list(brand.required_params_json),
        extract_regex=brand.extract_regex or '',
        priority=int(brand.priority or 100),
        is_active=bool(brand.is_active),
        is_builtin=bool(brand.is_builtin),
        remark=brand.remark or '',
    )
