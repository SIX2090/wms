# -*- coding: utf-8 -*-
"""物料合并关键电气与型号参数冲突守卫。

防止历史档案误填相同订货号（如 102060/102061/102078 均标 A9F28206 但分别为
2P D6A / 3P D10A / 4P D63A）时被人工或自动误合并。
仅当两份档案均明确出现同类关键参数且取值明显冲突时阻断，不误杀一方省略参数的正常重复档案。
"""
from __future__ import annotations

import re
from services.brand_rules import normalize_brand_token

_VALID_MCB_CURRENTS = {
    1, 2, 3, 4, 5, 6, 8, 10, 13, 15, 16, 20, 25, 32, 40, 50, 63, 80, 100, 125,
}

_COMPACT_POLE_CURVE_RE = re.compile(
    r'(?<![A-Z0-9])([1-4]P(?:\+N|N)?)\s*([BCD])\s*([0-9]{1,3})A?(?![A-Z0-9])'
)
_POLE_RE = re.compile(
    r'(?<![A-Z0-9])([1-4]P(?:\+N|N|[34]D)?)(?=[BCD][0-9]|[0-9]+A|[^A-Z0-9]|$)'
)
_CURVE_CURRENT_RE = re.compile(
    r'(?<![A-Z0-9])([BCD])\s*([0-9]{1,3})(A)?(?![A-Z0-9])'
)
_CURRENT_ONLY_RE = re.compile(
    r'(?<![A-Z0-9])([0-9]{1,4}(?:-[0-9]{1,4})?)\s*A(?:\s+([BCD])(?![A-Z0-9]))?(?![A-Z0-9])'
)
_CURVE_CN_RE = re.compile(r'(?<![A-Z0-9])([BCD])\s*(?:型|曲线)')
_LEAKAGE_RE = re.compile(r'(?<![A-Z0-9])([0-9]{2,4})\s*MA(?![A-Z0-9])')
_VOLTAGE_PRE_RE = re.compile(
    r'(?<![A-Z0-9])(AC/DC|AC|DC)?\s*([0-9]{2,4}(?:/[0-9]{2,4})?)\s*V(AC|DC)?(?![A-Z0-9])'
)
_POWER_RE = re.compile(r'(?<![A-Z0-9])([0-9]+(?:\.[0-9]+)?)\s*(KW|W)(?![A-Z0-9])')

_CN_POLE_MAP = (
    ('单极', '1P'),
    ('两极', '2P'),
    ('二极', '2P'),
    ('双极', '2P'),
    ('三极', '3P'),
    ('四极', '4P'),
)

_MODEL_PATTERNS = (
    re.compile(r'(?<![A-Z0-9])(FX[0-9A-Z]+-[0-9A-Z/.-]+)(?![A-Z0-9])'),
    re.compile(r'(?<![A-Z0-9])(NF-?[0-9]{2,4}-[A-Z0-9]+)(?![A-Z0-9])'),
    re.compile(r'(?<![A-Z0-9])(NV-?[0-9]{2,4}-[A-Z0-9]+)(?![A-Z0-9])'),
    re.compile(r'(?<![A-Z0-9])(NFC-?[0-9]{2,4}-[A-Z0-9]+)(?![A-Z0-9])'),
    re.compile(r'(?<![A-Z0-9])(MR-[A-Z0-9-]+)(?![A-Z0-9])'),
    re.compile(r'(?<![A-Z0-9])(FR-[A-Z0-9.-]+)(?![A-Z0-9])'),
    re.compile(r'(?<![A-Z0-9])(HG-[A-Z0-9-]+)(?![A-Z0-9])'),
    re.compile(r'(?<![A-Z0-9])(HK-[A-Z0-9-]+)(?![A-Z0-9])'),
    re.compile(r'(?<![A-Z0-9])(IC65[NHLV]|C65[NHLV]|EA9[A-Z0-9-]*)(?![A-Z0-9])'),
    re.compile(r'(?<![A-Z0-9])(NSX[0-9]+[A-Z]*|CVS[0-9]+[A-Z]*)(?![A-Z0-9])'),
    re.compile(r'(?<![A-Z0-9])(LC1[DEF][0-9]+[A-Z0-9]*)(?![A-Z0-9])'),
    re.compile(r'(?<![A-Z0-9])(NXB[A-Z]*-[0-9]+|NXM[A-Z]*-[0-9]+[A-Z]*)(?![A-Z0-9])'),
    re.compile(r'(?<![A-Z0-9])(DZ47[A-Z0-9-]*|CDB[0-9][A-Z0-9-]*|NDB[0-9][A-Z0-9-]*)(?![A-Z0-9])'),
    re.compile(r'(?<![A-Z0-9])(CJX2-[0-9]+|NXC-[0-9]+)(?![A-Z0-9])'),
    re.compile(r'(?<![A-Z0-9])(MY[24][A-Z0-9-]*|G2R-[12][A-Z0-9-]*|LY[24][A-Z0-9-]*)(?![A-Z0-9])'),
    re.compile(r'(?<![A-Z0-9])((?:LRS|NDR|SDR|EDR)-[0-9]+-[0-9]+)(?![A-Z0-9])'),
    re.compile(r'(?<![A-Z0-9])(H[235]U-[0-9A-Z-]+|DVP[0-9A-Z-]+)(?![A-Z0-9])'),
)

_PARAM_LABELS = {
    'poles': '极数',
    'rated_current': '额定电流',
    'trip_curve': '脱扣曲线',
    'leakage_current': '漏电动作电流',
    'voltage': '额定/线圈电压',
    'power': '功率',
    'model': '产品型号/系列',
}


def _norm_poles(raw: str) -> str:
    val = raw.upper().strip()
    if val in ('1PN', '1P+N'):
        return '1P+N'
    if val in ('3PN', '3P+N'):
        return '3P+N'
    return val


def _norm_current(raw: str) -> str:
    parts = [str(int(p)) if p.isdigit() else p for p in raw.split('-')]
    return '-'.join(parts) + 'A'


def _extract_models(text: str) -> list[str]:
    found = []
    for pat in _MODEL_PATTERNS:
        for hit in pat.findall(text):
            val = re.sub(r'^(NF|NV|NFC)-([0-9])', r'\1\2', hit.upper())
            if val not in found:
                found.append(val)
    return found


def extract_material_critical_params(name: str | None, spec: str | None) -> dict[str, str]:
    """从物料名称与规格中提取明确出现的关键电气与型号参数。"""
    combined = f'{normalize_brand_token(name)} {normalize_brand_token(spec)}'.strip()
    if not combined:
        return {}
    params: dict[str, str] = {}

    m_comp = _COMPACT_POLE_CURVE_RE.search(combined)
    if m_comp and int(m_comp.group(3)) in _VALID_MCB_CURRENTS:
        params['poles'] = _norm_poles(m_comp.group(1))
        params['trip_curve'] = m_comp.group(2)
        params['rated_current'] = _norm_current(m_comp.group(3))
    else:
        m_pole = _POLE_RE.search(combined)
        if m_pole:
            params['poles'] = _norm_poles(m_pole.group(1))
        else:
            for cn, norm_p in _CN_POLE_MAP:
                if cn in combined:
                    params['poles'] = norm_p
                    break

        for m_cc in _CURVE_CURRENT_RE.finditer(combined):
            num = int(m_cc.group(2))
            has_amp = bool(m_cc.group(3))
            if has_amp or num in _VALID_MCB_CURRENTS:
                params['trip_curve'] = m_cc.group(1)
                params['rated_current'] = _norm_current(m_cc.group(2))
                break

        if 'rated_current' not in params:
            m_cur = _CURRENT_ONLY_RE.search(combined)
            if m_cur:
                params['rated_current'] = _norm_current(m_cur.group(1))
                if m_cur.group(2) and 'trip_curve' not in params:
                    params['trip_curve'] = m_cur.group(2)

        if 'trip_curve' not in params:
            m_cn_c = _CURVE_CN_RE.search(combined)
            if m_cn_c:
                params['trip_curve'] = m_cn_c.group(1)

    m_leak = _LEAKAGE_RE.search(combined)
    if m_leak:
        params['leakage_current'] = f'{int(m_leak.group(1))}mA'

    m_volt = _VOLTAGE_PRE_RE.search(combined)
    if m_volt:
        kind = (m_volt.group(1) or m_volt.group(3) or '').upper()
        val = m_volt.group(2)
        params['voltage'] = f'{kind}{val}V' if kind else f'{val}V'

    m_pow = _POWER_RE.search(combined)
    if m_pow:
        num = m_pow.group(1).rstrip('0').rstrip('.') if '.' in m_pow.group(1) else m_pow.group(1)
        params['power'] = f'{num}{m_pow.group(2).upper()}'

    models = _extract_models(combined)
    if len(models) == 1:
        params['model'] = models[0]
    return params


def _voltages_conflict(v1: str, v2: str) -> bool:
    if v1 == v2:
        return False
    m1 = re.fullmatch(r'(AC/DC|AC|DC)?([0-9/]+)V', v1)
    m2 = re.fullmatch(r'(AC/DC|AC|DC)?([0-9/]+)V', v2)
    if not m1 or not m2:
        return v1 != v2
    if m1.group(2) != m2.group(2):
        return True
    k1, k2 = m1.group(1), m2.group(1)
    return bool(k1 and k2 and k1 != k2)


def detect_material_merge_critical_conflicts(target, source) -> list[str]:
    """检测两个物料之间不可忽略的关键身份参数冲突（即使订货号相同也阻断）。"""
    from services.brand_registry import _brand_table_ready, resolve_brand

    conflicts: list[str] = []
    if _brand_table_ready():
        t_brand, t_amb = resolve_brand(getattr(target, 'brand', None))
        s_brand, s_amb = resolve_brand(getattr(source, 'brand', None))
        if t_brand and s_brand and not t_amb and not s_amb and t_brand.id != s_brand.id:
            conflicts.append(f'标准品牌冲突（{source.code}:{s_brand.name} vs {target.code}:{t_brand.name}）')

    t_params = extract_material_critical_params(getattr(target, 'name', ''), getattr(target, 'spec', ''))
    s_params = extract_material_critical_params(getattr(source, 'name', ''), getattr(source, 'spec', ''))

    for key in ('poles', 'rated_current', 'trip_curve', 'leakage_current', 'voltage', 'power', 'model'):
        tv, sv = t_params.get(key), s_params.get(key)
        if not tv or not sv:
            continue
        is_conflict = _voltages_conflict(tv, sv) if key == 'voltage' else (tv != sv)
        if is_conflict:
            label = _PARAM_LABELS[key]
            conflicts.append(f'{label}冲突（{source.code}:{sv} vs {target.code}:{tv}）')
    return conflicts
