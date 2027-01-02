# -*- coding: utf-8 -*-
"""全品牌型号标准化、关键参数完整性检查及品牌专属查重键规则引擎。"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from services.brand_registry import _parse_json_list, resolve_brand
from services.schneider_barcode import cvs_model, matches_schneider_spec, normalize_gtin

_GENERIC_ORDER_CODE = re.compile(r'^[A-Z0-9][A-Z0-9._/+~-]{1,98}[A-Z0-9]$')
_SIEMENS_MLFB = re.compile(
    r'\b((?:6ES7|6AV[0-9]|6EP[0-9]|6GK[0-9]|6SL[0-9]|6SE[0-9]|3RT[0-9]|3RV[0-9]|3RH[0-9]|3RU[0-9]|5SY[0-9]|5SJ[0-9]|7KM[0-9]|3VA[0-9]|3WL[0-9])[A-Z0-9-]{4,24})\b'
)
# 低压微型断路器常见系列（如正泰 NXB-63 / DZ47 / NB1 / NXBLE，德力西 DZ47s / CDB6，良信 NDB1 / NDB2）
_LV_MCB_SERIES = re.compile(r'\b(NXB[A-Z0-9-]*|NXBLE[A-Z0-9-]*|NB1[A-Z0-9-]*|DZ47[A-Z0-9-]*|CDB[0-9][A-Z0-9-]*|NDB[0-9][A-Z0-9-]*|RMC[0-9][A-Z0-9-]*)\b', re.I)
# 低压塑壳断路器系列（如 NXM-125S / NXMS-160H / NM1 / CDM3 / NDM2 / NDM3 / RMM1）
_LV_MCCB_SERIES = re.compile(r'\b(NXM[A-Z]*-[0-9]+[A-Z]*|NM1-[0-9]+[A-Z]*|CDM[0-9][A-Z0-9-]*|NDM[0-9][A-Z0-9-]*|RMM[0-9][A-Z0-9-]*)\b', re.I)
# 低压接触器系列（如 CJX2 / NC1 / NC2 / CDC19 / NXC）
_LV_CONTACTOR_SERIES = re.compile(r'\b(CJX2[A-Z0-9-]*|NC[12][A-Z0-9-]*|NXC-[0-9]+[A-Z0-9-]*|CDC[0-9]+[A-Z0-9-]*)\b', re.I)

_POLE_RE = re.compile(r'(?<![A-Z0-9])([1-4]P(?:\+N|N|[34]D)?)(?![A-Z0-9])', re.I)
_POLE_SLASH_RE = re.compile(r'/([234])[234][0-9]{2}\b')
_CURVE_CURRENT_RE = re.compile(r'(?<![A-Z0-9])([BCD])\s*([0-9]{1,3})A?(?![A-Z0-9])', re.I)
_CURRENT_ONLY_RE = re.compile(r'(?<![A-Z0-9])([0-9]{1,4})\s*A(?![A-Z0-9])', re.I)
_CURVE_ONLY_RE = re.compile(r'(?<![A-Z0-9])([BCD])\s*型(?![A-Z0-9])', re.I)
_LEAKAGE_RE = re.compile(r'([0-9]{2,4})\s*MA\b', re.I)
_VOLTAGE_RE = re.compile(r'(?:AC|DC)?\s*([0-9]{2,4}(?:/[0-9]{2,4})?)\s*V\b', re.I)
_SCHNEIDER_BATCH = re.compile(r'^TC[0-9]{4,}[A-Z]{2,}$')

PARAM_LABELS = {
    'poles': '极数',
    'rated_current': '额定电流',
    'trip_curve': '脱扣曲线',
    'coil_voltage': '线圈电压',
    'rated_voltage': '额定电压',
    'leakage_current': '漏电动作电流',
    'wire_type': '电线型号',
    'section': '导体截面（mm²）',
    'color': '线色',
}


@dataclass
class BrandIdentityEvaluation:
    brand_code: str = ''
    brand_name: str = ''
    identity_type: str = ''  # order_code | full_model
    identity_value: str = ''
    normalized_value: str = ''
    order_code: str = ''
    full_model: str = ''
    series: str = ''
    complete: bool = True
    missing_params: list[str] = field(default_factory=list)
    extracted_params: dict[str, str] = field(default_factory=dict)
    ambiguous_brand: bool = False
    reason: str = ''


def normalize_text_nfkc(value: str | None) -> str:
    """全角转半角、去除首尾空格与多余空白，保留全部有效标点与后缀。"""
    text = unicodedata.normalize('NFKC', str(value or '')).strip()
    return re.sub(r'\s+', ' ', text)


def normalize_brand_token(value: str | None, *, case_sensitive: bool = False) -> str:
    """标准化型号/订货号：保留数字、字母、连接符、斜杠、小数点、加号及有效后缀。"""
    text = normalize_text_nfkc(value)
    if not text:
        return ''
    return text if case_sensitive else text.upper()


def is_valid_order_code(value: str | None) -> bool:
    """校验是否为可靠原厂订货号（排除纯 GTIN 条码、批次码与空值）。"""
    token = normalize_brand_token(value)
    if not token or cvs_model(token) or normalize_gtin(token) or _SCHNEIDER_BATCH.fullmatch(token):
        return False
    return bool(_GENERIC_ORDER_CODE.fullmatch(token) and re.search(r'[0-9]', token))


def extract_low_voltage_params(text: str) -> tuple[str, str, dict[str, str], list[str]]:
    """分析低压电器（正泰/德力西等）系列、关键参数及缺失参数。返回 (category, series, params, missing)。"""
    norm = normalize_brand_token(text)
    if not norm:
        return '', '', {}, []

    params: dict[str, str] = {}
    # 兼容紧连写法，如 NDB1-63-2PC32 -> 拆出 2P 与 C32
    compact_pc = re.search(r'(?<![A-Z0-9])([1-4]P)([BCD])([0-9]{1,3})A?(?![A-Z0-9])', norm)
    if compact_pc:
        params['poles'] = compact_pc.group(1)
        params['trip_curve'] = compact_pc.group(2)
        params['rated_current'] = f'{compact_pc.group(3)}A'
    else:
        pole_m = _POLE_RE.search(norm)
        if pole_m:
            params['poles'] = pole_m.group(1)
        else:
            slash_m = _POLE_SLASH_RE.search(norm)
            if slash_m:
                params['poles'] = f'{slash_m.group(1)}P'
        cc_m = _CURVE_CURRENT_RE.search(norm)
        if cc_m:
            params['trip_curve'] = cc_m.group(1)
            params['rated_current'] = f'{cc_m.group(2)}A'
        else:
            c_m = _CURVE_ONLY_RE.search(norm)
            if c_m:
                params['trip_curve'] = c_m.group(1)
            cur_m = _CURRENT_ONLY_RE.search(norm)
            if cur_m:
                params['rated_current'] = f'{cur_m.group(1)}A'

    leak_m = _LEAKAGE_RE.search(norm)
    if leak_m:
        params['leakage_current'] = f'{leak_m.group(1)}MA'
    volt_m = _VOLTAGE_RE.search(norm)
    if volt_m:
        params['rated_voltage'] = f'{volt_m.group(1)}V'

    mcb = _LV_MCB_SERIES.search(norm)
    if mcb:
        series = mcb.group(1)
        missing = [k for k in ('poles', 'rated_current', 'trip_curve') if k not in params]
        if 'LE' in series and 'leakage_current' not in params:
            missing.append('leakage_current')
        return 'mcb', series, params, missing

    mccb = _LV_MCCB_SERIES.search(norm)
    if mccb:
        series = mccb.group(1)
        missing = [k for k in ('poles', 'rated_current') if k not in params]
        return 'mccb', series, params, missing

    contactor = _LV_CONTACTOR_SERIES.search(norm)
    if contactor:
        series = contactor.group(1)
        # 接触器仅填系列框架（如 CJX2 或 NXC-09 且缺少线圈电压）视为参数待确认
        has_frame = bool(re.search(r'[0-9]{2,}', series))
        missing = []
        if not has_frame:
            missing.append('rated_current')
        if 'rated_voltage' not in params and not re.search(r'(?:M7|Q7|B7|F7|E7|BD|220|380|24|110)', norm):
            missing.append('coil_voltage')
        return 'contactor', series, params, missing

    return '', '', params, []


def _canonical_lv_model_key(series: str, raw_model: str, params: dict[str, str], case_sensitive: bool) -> str:
    """对完整低压型号做保真标准化，保留极数、脱扣曲线、额定电流、漏电及全部有效后缀。"""
    norm = normalize_brand_token(raw_model, case_sensitive=case_sensitive)
    # 若为标准 MCB 写法（如 NXB-63 2P C16 / NXB-63  2P  c16A），统一多余空格但保留关键参数
    if series and params.get('poles') and params.get('trip_curve') and params.get('rated_current'):
        cleaned = re.sub(r'\s+', ' ', norm)
        # 把尾部重复 A 在 C16A -> C16 保持一致，避免 C16 与 C16A 误判为不同，同时绝不丢失后缀
        cleaned = re.sub(r'\b([BCD])([0-9]{1,3})A\b', r'\1\2', cleaned)
        return cleaned
    return re.sub(r'\s+', ' ', norm)


def normalize_mitsubishi_model_key(raw_model: str) -> str:
    """规范化三菱历史型号书写变体，同时严格保留极数、电流、斜杠、连接符与全部有效后缀。

    兼容历史常见写法：NF-160-SXV-3P160A / NF125-SXV-3P-32A / 末尾 (CH) 或 BREAKER；
    严格区分 2P/3P/4P、50A/100A/35-50A、FX5U-32MT/ES 与 FX5U-32MT/ESS，绝不误合并。
    """
    s = normalize_brand_token(raw_model, case_sensitive=False)
    if not s:
        return ''
    s = re.sub(r'\s*BREAKER\s*$', '', s)
    s = re.sub(r'\s*\(CH\)\s*$', '', s)
    s = re.sub(r'^(NFC?)-(\d+)-', r'\1\2-', s)
    s = re.sub(r'\b(NFC?[0-9]{2,4}-[A-Z]+)-([1-4]P)-?([0-9]+(?:-[0-9]+)?A)\b', r'\1 \2 \3', s)
    return re.sub(r'\s+', ' ', s).strip()


def _baosheng_wire(brand, spec: str, name: str) -> BrandIdentityEvaluation:
    """仅归一可确认的单芯电线。保留阻燃等级、导体型号、电压、截面及颜色。"""
    text = re.sub(r'\s*[-‐‑–—]\s*', '-', f'{spec} {name}')
    patterns = {
        'wire_type': r'(?<![A-Z0-9-])((?:[A-Z][A-Z0-9]*-)*(?:BVR?|RV|BYJ))(?![A-Z0-9]|-[A-Z])',
        'rated_voltage': r'(?<![0-9./])([0-9]{2,4}\s*/\s*[0-9]{2,4}\s*V)(?![A-Z0-9])',
        'section': r'(?<![\d.])([0-9]+(?:\.[0-9]+)?)\s*(?:MM\s*2|平方毫米|平方)(?![0-9])',
        'color': r'(黄绿双|绿黄双|黄绿|绿黄|[浅深淡]?[蓝红黑黄绿白棕橙紫灰粉])(?:色|(?=$|[\s,，/、()]))',
    }
    params = {}
    for field_name, pattern in patterns.items():
        values = {re.sub(r'\s+', '', v) for v in re.findall(pattern, text)}
        if len(values) == 1:
            params[field_name] = values.pop()
    # 不把多芯、组合截面或未验证的后缀降级为单芯。
    if re.search(r'(?<!\d)(?!1\s*[*×X芯])\d+\s*[*×X芯]|\+|多芯', text):
        params.pop('section', None)
    if 'section' in params:
        area = params['section']
        if not area.strip('0.'):
            del params['section']
        elif '.' in area:
            params['section'] = area.rstrip('0').rstrip('.')
    if params.get('color') in ('黄绿双', '绿黄双', '黄绿', '绿黄'):
        params['color'] = '黄绿双'
    missing = [key for key in patterns if key not in params]
    result = BrandIdentityEvaluation(brand_code=brand.code, brand_name=brand.name, full_model=spec,
                                     series=params.get('wire_type', ''), complete=not missing,
                                     missing_params=missing, extracted_params=params)
    if missing:
        result.reason = '请核对宝胜电线的' + '、'.join(PARAM_LABELS[key] for key in missing)
    else:
        key = '{wire_type}-{rated_voltage} 1*{section}MM2 {color}色'.format(**params)
        result.identity_type = 'full_model'
        result.normalized_value = result.identity_value = key
    return result


def extract_brand_identity(brand, *, order_code: str = '', spec: str = '', name: str = '',
                           known_schneider_refs: set[str] | None = None) -> BrandIdentityEvaluation:
    """按品牌配置规则提取并验证唯一产品身份键。"""
    if brand is None:
        return BrandIdentityEvaluation(complete=False, reason='未识别品牌')

    case_sens = bool(getattr(brand, 'case_sensitive', False))
    bcode = brand.code
    bname = brand.name
    strategy = getattr(brand, 'match_strategy', 'order_code_or_model') or 'order_code_or_model'
    oc_clean = normalize_brand_token(order_code, case_sensitive=case_sens)
    spec_clean = normalize_brand_token(spec, case_sensitive=case_sens)
    name_clean = normalize_brand_token(name, case_sensitive=case_sens)
    if bcode == 'baosheng':
        return _baosheng_wire(brand, spec_clean, name_clean)

    # 1. 施耐德专属规则（100% 保持原订货号判重与历史型号栏兼容）
    if bcode == 'schneider':
        ref = oc_clean if is_valid_order_code(oc_clean) else ''
        if not ref and spec_clean:
            ref = _extract_schneider_ref(spec_clean, known_schneider_refs or set())
        if ref:
            return BrandIdentityEvaluation(
                brand_code=bcode, brand_name=bname, identity_type='order_code',
                identity_value=ref, normalized_value=ref, order_code=ref,
                full_model=spec_clean if spec_clean != ref else '', complete=True,
            )
        return BrandIdentityEvaluation(
            brand_code=bcode, brand_name=bname, full_model=spec_clean,
            complete=False, reason='施耐德产品缺少明确原厂订货号',
        )

    # 系列名填入订货号栏也不能绕过型号完整性检查。
    if strategy == 'model_with_params' and oc_clean:
        _, series, _, _ = extract_low_voltage_params(oc_clean)
        if series and series == oc_clean:
            spec_clean = spec_clean or oc_clean
            oc_clean = ''
    if bcode == 'mitsubishi':
        nf_pattern = r'\bNFC?\d{2,4}(?:-[A-Z][A-Z0-9]*)?\b'
        if re.fullmatch(nf_pattern, normalize_mitsubishi_model_key(oc_clean)):
            spec_clean = spec_clean or oc_clean
            oc_clean = ''
        model = normalize_mitsubishi_model_key(spec_clean or name_clean)
        nf = re.search(nf_pattern, model)
        if nf:
            _, _, params, _ = extract_low_voltage_params(model)
            missing = [k for k in ('poles', 'rated_current') if k not in params]
            if missing:
                labels = '、'.join(PARAM_LABELS[k] for k in missing)
                return BrandIdentityEvaluation(
                    brand_code=bcode, brand_name=bname, full_model=model,
                    series=nf.group(), complete=False, missing_params=missing,
                    extracted_params=params, reason=f'请补充{labels}',
                )

    # 2. 明确提供了有效原厂订货号时，所有品牌优先使用 标准品牌 + 原厂订货号
    if oc_clean and is_valid_order_code(oc_clean):
        return BrandIdentityEvaluation(
            brand_code=bcode, brand_name=bname, identity_type='order_code',
            identity_value=oc_clean, normalized_value=oc_clean, order_code=oc_clean,
            full_model=spec_clean, complete=True,
        )

    # 3. 品牌配置了订货号提取正则（如西门子 MLFB）
    regex_text = getattr(brand, 'extract_regex', '') or ''
    if regex_text:
        for text_src in (spec_clean, name_clean):
            if not text_src:
                continue
            hits = re.findall(regex_text, text_src)
            unique_hits = list(dict.fromkeys(h if isinstance(h, str) else h[0] for h in hits if h))
            if len(unique_hits) == 1 and is_valid_order_code(unique_hits[0]):
                ref = normalize_brand_token(unique_hits[0], case_sensitive=case_sens)
                return BrandIdentityEvaluation(
                    brand_code=bcode, brand_name=bname, identity_type='order_code',
                    identity_value=ref, normalized_value=ref, order_code=ref,
                    full_model=spec_clean, complete=True,
                )

    # 4. 从规格栏或历史物料名称栏取完整产品型号（兼容三菱、德力西等老档案型号填在名称栏）
    model_source = spec_clean
    if not model_source and name_clean and re.search(r'[A-Z]{2,}[0-9]', name_clean):
        model_source = name_clean

    if not model_source:
        return BrandIdentityEvaluation(
            brand_code=bcode, brand_name=bname, complete=False,
            reason=f'{bname} 缺少原厂订货号或完整产品型号',
        )

    # 5. 正泰、德力西等低压电器关键参数完整性校验（严禁仅凭系列名建档或判重）
    if strategy == 'model_with_params':
        lv_cat, series, params, missing = extract_low_voltage_params(model_source)
        if series:
            if missing:
                labels = [PARAM_LABELS.get(k, k) for k in missing]
                return BrandIdentityEvaluation(
                    brand_code=bcode, brand_name=bname, full_model=model_source,
                    series=series, complete=False, missing_params=missing,
                    extracted_params=params,
                    reason=f'关键参数不完整（缺少：{"、".join(labels)}），暂不能建档',
                )
            norm_val = _canonical_lv_model_key(series, model_source, params, case_sens)
            return BrandIdentityEvaluation(
                brand_code=bcode, brand_name=bname, identity_type='full_model',
                identity_value=model_source, normalized_value=norm_val,
                full_model=model_source, series=series, complete=True,
                extracted_params=params,
            )

    # 6. 纯订货号品牌（西门子/菲尼克斯/魏德米勒/万可）若仅输入单个合法订货号也可接受
    if strategy == 'order_code':
        if is_valid_order_code(model_source):
            return BrandIdentityEvaluation(
                brand_code=bcode, brand_name=bname, identity_type='order_code',
                identity_value=model_source, normalized_value=model_source,
                order_code=model_source, full_model=model_source, complete=True,
            )
        marked = re.findall(r'(?:订货号[:：]?\s*|\()([A-Z0-9._/+~-]{4,40})(?=\)|\s|$)', model_source)
        if len(marked) == 1 and is_valid_order_code(marked[0]):
            ref = normalize_brand_token(marked[0], case_sensitive=case_sens)
            return BrandIdentityEvaluation(
                brand_code=bcode, brand_name=bname, identity_type='order_code',
                identity_value=ref, normalized_value=ref, order_code=ref,
                full_model=model_source, complete=True,
            )
        # 仍有完整型号时降级按完整型号严格比对，不猜测不合并
        return BrandIdentityEvaluation(
            brand_code=bcode, brand_name=bname, identity_type='full_model',
            identity_value=model_source, normalized_value=model_source,
            full_model=model_source, complete=True,
        )

    # 7. 三菱电机：兼容历史 77 条中 name/spec 书写变体，严格保留极数、电流、斜杠与后缀
    if bcode == 'mitsubishi':
        mits_norm = normalize_mitsubishi_model_key(model_source)
        return BrandIdentityEvaluation(
            brand_code=bcode, brand_name=bname, identity_type='full_model',
            identity_value=model_source, normalized_value=mits_norm or model_source,
            full_model=model_source, complete=True,
        )

    # 8. 欧姆龙 / ABB / 汇川 / 台达 / 明纬 / SMC / 亚德客等：完整保留型号、斜杠、连接符和有效后缀
    return BrandIdentityEvaluation(
        brand_code=bcode, brand_name=bname, identity_type='full_model',
        identity_value=model_source, normalized_value=model_source,
        full_model=model_source, complete=True,
    )


def _extract_schneider_ref(value: str, known_refs: set[str]) -> str:
    if not value or cvs_model(value):
        return ''
    if is_valid_order_code(value):
        return value
    tokens = set(re.split(r'[\s()]+', value))
    known = tokens.intersection(known_refs)
    if len(known) == 1:
        return known.pop()
    marked = re.findall(r'(?:订货号[:：]?\s*|\()([A-Z0-9._/+~-]+)(?=\)|\s|$)', value)
    if len(marked) == 1 and is_valid_order_code(marked[0]):
        return normalize_brand_token(marked[0])
    candidates = [
        t for t in tokens
        if is_valid_order_code(t) and re.fullmatch(r'[A-Z]{1,5}[0-9][A-Z0-9.-]{4,}', t)
    ]
    return candidates[0] if len(candidates) == 1 else ''


def material_matches_brand_identity(material_spec: str, material_name: str, brand,
                                    identity_type: str, normalized_value: str,
                                    known_schneider_refs: set[str] | None = None) -> bool:
    """严格判断存量物料是否匹配给定品牌唯一标识（禁止简单包含关系误判）。"""
    if not brand or not normalized_value:
        return False
    if brand.code == 'schneider' and identity_type == 'order_code':
        return matches_schneider_spec(material_spec, normalized_value)
    ev = extract_brand_identity(
        brand, spec=material_spec or '', name=material_name or '',
        known_schneider_refs=known_schneider_refs,
    )
    if ev.complete and ev.normalized_value == normalized_value:
        return True
    # 兼容历史规格栏把订货号放在括号或空格分隔中的写法
    if identity_type == 'order_code' and material_spec:
        tokens = re.split(r'[\s(),;：:]+', normalize_brand_token(material_spec, case_sensitive=bool(brand.case_sensitive)))
        if normalized_value in tokens:
            return True
    return False


def detect_confusable_characters(value: str) -> list[str]:
    """检测易混淆字符（0/O、1/I/l），用于在 AI/OCR 识别核对时主动高亮提醒。"""
    text = str(value or '')
    warnings = []
    if '0' in text or 'O' in text or 'o' in text:
        warnings.append('包含 0/O，请核对数字 0 与字母 O')
    if '1' in text or 'I' in text or 'l' in text:
        warnings.append('包含 1/I/l，请核对数字 1 与字母 I/l')
    return warnings
