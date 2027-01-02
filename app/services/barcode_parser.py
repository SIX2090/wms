# -*- coding: utf-8 -*-
"""多制式工业条码与二维码统一解析服务。

严格区分：商品条码、外箱条码、原厂订货号、产品型号、生产批次号、产品序列号、
防伪验证码、生产日期、内部物料编码及供应商自定义条码。
禁止将序列号当作产品唯一标识，禁止按条码数字规律猜测品牌或型号。
"""
from __future__ import annotations

from datetime import date
import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit

from services.schneider_barcode import normalize_gtin

_TRUSTED_DIGITAL_LINK_HOSTS = {
    'id.gs1.org': '',
    'se.com': 'schneider',
    'www.se.com': 'schneider',
    'go2se.com': 'schneider',
    'siemens.com': 'siemens',
    'www.siemens.com': 'siemens',
    'mall.industry.siemens.com': 'siemens',
    'abb.com': 'abb',
    'new.abb.com': 'abb',
    'chint.com': 'chint',
    'www.chint.com': 'chint',
    'delixi-electric.com': 'delixi',
    'www.delixi-electric.com': 'delixi',
    'mitsubishielectric.com': 'mitsubishi',
    'www.mitsubishielectric.com': 'mitsubishi',
    'omron.com': 'omron',
    'www.omron.com': 'omron',
    'phoenixcontact.com': 'phoenix_contact',
    'www.phoenixcontact.com': 'phoenix_contact',
    'weidmueller.com': 'weidmuller',
    'www.weidmueller.com': 'weidmuller',
    'meanwell.com': 'meanwell',
    'www.meanwell.com': 'meanwell',
    'smcworld.com': 'smc',
    'airtac.com': 'airtac',
}

# 西门子官方 2D DataMatrix 规范：1P(订货号) + 31P(型号) + S(序列号) + T(批次/厂别)
_SIEMENS_DMC_TOKEN = re.compile(r'^(1P|31P|23S|20P|S|T|Q|V|D)(.+)$')
# 三菱低压断路器包装。3 型第二段为 S/N，4 型第二段为 L/N。
_MITSUBISHI_LVCB_QR = re.compile(
    r'^(?P<kind>[34])(?P<gc>[A-Z0-9]{6,8})\s+(?P<dynamic>[A-Z0-9]{1,16})\s+'
    r'(?P<prod_date>20[0-9]{6})'
    r'(?P<factory>[A-Z0-9]{2,8})\s*$'
)
_MITSUBISHI_GC_KEY = re.compile(r'^MITSUBISHI:GC:(?P<gc>[A-Z0-9]{6,8})$')
_MITSUBISHI_GC_STRICT = re.compile(r'^(?=.*[A-Z])(?=.*[0-9])[A-Z0-9]{6,8}$')
_SERIAL_PREFIX = re.compile(r'^(?:S/?N|SERIAL|SER|21|S)[-:\s]?[A-Z0-9]{4,}$', re.I)
_BATCH_PREFIX = re.compile(r'^(?:LOT|BATCH|10)[-:\s]?[A-Z0-9]{2,}$', re.I)
_DATE_ONLY = re.compile(r'^(?:20[0-9]{2}[-/.]?(?:0[1-9]|1[0-2])[-/.]?(?:0[1-9]|[12][0-9]|3[01])|[0-9]{6})$')
_SCHNEIDER_BATCH = re.compile(r'^TC[0-9]{4,}[A-Z]{2,}$')
_ANTI_COUNTERFEIT_HOST = re.compile(r'(?:fw|verify|fangwei|check|trace|anti)', re.I)


@dataclass
class ParsedBarcode:
    raw: str
    classification: str  # product_gtin | outer_gtin | vendor_structured | serial_only | batch_only | date_only | anti_counterfeit | unknown
    barcode_type: str = 'UNKNOWN'
    barcode_key: str = ''
    gtin14: str = ''
    package_type: str = ''
    package_qty: int | None = None
    brand_code: str = ''
    order_code: str = ''
    model: str = ''
    lot: str = ''
    serial: str = ''
    production_date: str = ''
    message: str = ''
    extra: dict = field(default_factory=dict)

    @property
    def usable_for_enrollment(self) -> bool:
        return self.classification in ('product_gtin', 'outer_gtin', 'vendor_structured')


def validate_gtin_any(value: str) -> tuple[str | None, str]:
    """校验 EAN-8 / UPC-A(12) / EAN-13 / GTIN-14 / ITF-14，返回 (gtin14, barcode_type)。"""
    digits = unicodedata.normalize('NFKC', str(value or '')).strip()
    if not re.fullmatch(r'[0-9]{8}|[0-9]{12,14}', digits):
        return None, ''
    if not int(digits):
        return None, ''
    total = sum(int(ch) * (3 if i % 2 else 1) for i, ch in enumerate(reversed(digits)))
    if total % 10 != 0:
        return None, ''
    btype = {8: 'EAN-8', 12: 'UPC-A', 13: 'EAN-13', 14: 'GTIN-14'}[len(digits)]
    return digits.zfill(14), btype


def _package_from_gtin(gtin14: str, raw_digits: str, btype: str) -> tuple[str, str]:
    if len(raw_digits) == 14 and raw_digits[0] in '12345678':
        return 'outer_gtin', '整箱'
    if len(raw_digits) == 14 and raw_digits[0] == '9':
        return 'outer_gtin', '托盘'
    return 'product_gtin', '单品' if btype in ('EAN-13', 'EAN-8', 'UPC-A') else '商品码'


def _parse_gs1_elements(text: str) -> dict[str, str] | None:
    """解析带括号或 FNC1/符号标识的 GS1-128 / GS1 DataMatrix 元素串。"""
    cleaned = text.strip()
    sym_prefix = ''
    for prefix in (']C1', ']d2', ']Q3', ']e0'):
        if cleaned.startswith(prefix):
            sym_prefix = prefix
            cleaned = cleaned[len(prefix):]
            break

    # 括号格式：(01)03606480221927(10)LOT1(21)SN99
    if '(' in cleaned and ')' in cleaned:
        pairs = re.findall(r'\(([0-9]{2,4})\)([^(\x1d]*)', cleaned)
        if pairs:
            result = {ai: val.strip() for ai, val in pairs}
            result['_sym'] = sym_prefix
            return result

    # 非括号标准 GS1：必须以 01 + 14位数字开头，且满足纯 GS1 结构或包含符号前缀/控制符
    m = re.match(r'^01([0-9]{14})(.*)$', cleaned)
    if not m:
        return None
    gtin14, rest = m.group(1), m.group(2)
    if not rest and not sym_prefix:
        return None
    result = {'01': gtin14, '_sym': sym_prefix}
    pos = 0
    while pos < len(rest):
        if rest[pos] == '\x1d':
            pos += 1
            continue
        ai2 = rest[pos:pos + 2]
        if ai2 in ('11', '13', '15', '17') and pos + 8 <= len(rest) and rest[pos + 2:pos + 8].isdigit():
            result[ai2] = rest[pos + 2:pos + 8]
            pos += 8
            continue
        if ai2 in ('10', '21', '30', '37'):
            end = rest.find('\x1d', pos + 2)
            if end == -1:
                result[ai2] = rest[pos + 2:]
                break
            result[ai2] = rest[pos + 2:end]
            pos = end + 1
            continue
        ai3 = rest[pos:pos + 3]
        if ai3 in ('240', '241'):
            end = rest.find('\x1d', pos + 3)
            if end == -1:
                result[ai3] = rest[pos + 3:]
                break
            result[ai3] = rest[pos + 3:end]
            pos = end + 1
            continue
        break
    return result


def _parse_digital_link(raw: str) -> ParsedBarcode | None:
    if not raw.lower().startswith(('http://', 'https://')):
        return None
    try:
        url = urlsplit(raw)
    except ValueError:
        return ParsedBarcode(raw=raw, classification='unknown', barcode_type='QR',
                             message='二维码链接格式无效，请扫描商品条码或拍摄标签')
    host = (url.hostname or '').lower()
    if _ANTI_COUNTERFEIT_HOST.search(host) or _ANTI_COUNTERFEIT_HOST.search(url.path or ''):
        if host not in _TRUSTED_DIGITAL_LINK_HOSTS:
            return ParsedBarcode(raw=raw, classification='anti_counterfeit', barcode_type='QR',
                                 message='检测到防伪验证二维码，防伪码不能用于物料建档')
    if host not in _TRUSTED_DIGITAL_LINK_HOSTS:
        return ParsedBarcode(raw=raw, classification='unknown', barcode_type='QR',
                             message='未受信任的二维码链接，请扫描商品条码或拍摄外包装标签')
    brand_code = _TRUSTED_DIGITAL_LINK_HOSTS[host]
    m = re.match(r'^/01/([0-9]{8,14})(?:/.*)?$', url.path or '')
    if m:
        gtin14, btype = validate_gtin_any(m.group(1))
        if not gtin14:
            return ParsedBarcode(raw=raw, classification='unknown', barcode_type='QR',
                                 message='GS1 链接中的商品条码校验失败')
        cls, pkg = _package_from_gtin(gtin14, m.group(1), btype)
        lot_m = re.search(r'/10/([^/?#]+)', url.path or '')
        sn_m = re.search(r'/21/([^/?#]+)', url.path or '')
        return ParsedBarcode(
            raw=raw, classification=cls, barcode_type='GS1-DigitalLink',
            barcode_key=gtin14, gtin14=gtin14, package_type=pkg, brand_code=brand_code,
            lot=lot_m.group(1) if lot_m else '', serial=sn_m.group(1) if sn_m else '',
        )
    qs = parse_qs(url.query or '')
    for key in ('order_code', 'mlfb', 'ref', 'part', 'reference'):
        vals = qs.get(key)
        if vals and vals[0].strip() and brand_code:
            oc = unicodedata.normalize('NFKC', vals[0]).strip().upper()
            return ParsedBarcode(
                raw=raw, classification='vendor_structured', barcode_type='QR',
                barcode_key=f'VENDOR:{brand_code}:{oc}', brand_code=brand_code,
                order_code=oc, package_type='单品',
            )
    return ParsedBarcode(raw=raw, classification='unknown', barcode_type='QR',
                         message='官网二维码未包含商品条码或订货号，请扫描商品码或拍摄标签')


def _parse_siemens_dmc(raw: str) -> ParsedBarcode | None:
    """解析西门子官方 2D DataMatrix（例如 1P6ES7516-3AN02-0AB0+31P...+S...+T...）。"""
    parts = [p.strip() for p in re.split(r'[+\x1d\r\n]+', raw) if p.strip()]
    if len(parts) < 1:
        return None
    has_1p = any(p.startswith('1P') and len(p) >= 6 for p in parts)
    if not has_1p:
        return None
    # 单段 1P 必须匹配西门子典型 MLFB 或与 31P/S/T 组合，防止误伤普通字符
    fields = {}
    for p in parts:
        m = _SIEMENS_DMC_TOKEN.match(p)
        if m:
            fields[m.group(1)] = m.group(2).strip()
    order_code = unicodedata.normalize('NFKC', fields.get('1P', '')).strip().upper()
    if not order_code:
        return None
    is_siemens_mlfb = bool(re.match(r'^(?:6ES7|6AV|6EP|6GK|6SL|6SE|3RT|3RV|3RH|3RU|5SY|5SJ|S55)', order_code))
    if not is_siemens_mlfb and not any(k in fields for k in ('31P', 'S', 'T', '23S')):
        return None
    model = unicodedata.normalize('NFKC', fields.get('31P', '')).strip().upper()
    qty = int(fields['Q']) if fields.get('Q', '').isdigit() else None
    brand_code = 'siemens' if is_siemens_mlfb else ''
    return ParsedBarcode(
        raw=raw,
        classification='vendor_structured',
        barcode_type='DataMatrix',
        barcode_key=f'VENDOR:{brand_code or "dmc"}:{order_code}',
        brand_code=brand_code,
        order_code=order_code,
        model=model,
        serial=fields.get('S', ''),
        lot=fields.get('T', ''),
        production_date=fields.get('D', ''),
        package_type='整箱' if (qty and qty > 1) else '单品',
        package_qty=qty,
    )


def _parse_mitsubishi_lvcb_qr(raw: str) -> ParsedBarcode | None:
    """解析三菱电机低压断路器外包装二维码及标准化 G/C 目录键。

    严格分离 G/C（候选产品识别代码）与 S/N（动态序列号）、生产日期；
    barcode_key 仅保留稳定的 MITSUBISHI:GC:<gc_code>，绝不将含 S/N 整串用于永久绑定。
    """
    upper = raw.strip().upper()
    m_key = _MITSUBISHI_GC_KEY.fullmatch(upper)
    if m_key and _MITSUBISHI_GC_STRICT.fullmatch(m_key.group('gc')):
        gc = m_key.group('gc')
        return ParsedBarcode(
            raw=raw,
            classification='vendor_structured',
            barcode_type='QR_GC',
            barcode_key=f'MITSUBISHI:GC:{gc}',
            brand_code='mitsubishi',
            package_type='单品',
            extra={'gc_code': gc, 'allow_raw_binding': False},
        )

    m = _MITSUBISHI_LVCB_QR.match(upper)
    if not m:
        return None
    gc = m.group('gc')
    is_lot = m.group('kind') == '4'
    dynamic = m.group('dynamic')
    pattern = r'[A-Z0-9]{10}' if is_lot else r'[0-9]{8,12}'
    pdate_raw = m.group('prod_date')
    try:
        pdate = date.fromisoformat(f'{pdate_raw[:4]}-{pdate_raw[4:6]}-{pdate_raw[6:8]}').isoformat()
    except ValueError:
        pdate = ''
    if (not _MITSUBISHI_GC_STRICT.fullmatch(gc) or not re.fullmatch(pattern, dynamic)
            or not pdate or (is_lot and len(gc) != 7)):
        # 损坏的多段码不能降级为可永久绑定的普通一维码。
        return ParsedBarcode(raw=raw, classification='unknown', barcode_type='QR',
                             message='包装码格式异常，请拍摄完整标签核对')
    factory_raw = m.group('factory')
    region = factory_raw[-2:] if len(factory_raw) >= 4 and factory_raw[-2:].isalpha() else ''
    factory_code = factory_raw[:-2] if region else factory_raw
    return ParsedBarcode(
        raw=raw,
        classification='vendor_structured',
        barcode_type='QR_GC',
        barcode_key=f'MITSUBISHI:GC:{gc}',
        brand_code='mitsubishi',
        serial='' if is_lot else dynamic,
        lot=dynamic if is_lot else '',
        production_date=pdate,
        package_type='单品',
        extra={
            'gc_code': gc,
            'factory_code': factory_code,
            'region_code': region,
            'allow_raw_binding': False,
        },
    )


def _parse_vendor_kv(raw: str) -> ParsedBarcode | None:
    """解析明确带键值标签的厂家结构化二维码（如 BRAND=CHINT;MODEL=NXB-63 2P C16;SN=xxx）。"""
    if '=' not in raw and ':' not in raw:
        return None
    segments = [s.strip() for s in re.split(r'[;\r\n|]+', raw) if s.strip()]
    if len(segments) < 2:
        return None
    kv = {}
    for seg in segments:
        m = re.match(r'^([A-Za-z0-9_\u4e00-\u9fa5]{1,20})\s*[:=]\s*(.+)$', seg)
        if m:
            kv[m.group(1).strip().upper()] = m.group(2).strip()
    if not kv:
        return None
    order_code = kv.get('ORDER') or kv.get('ORDER_CODE') or kv.get('PN') or kv.get('1P') or kv.get('REF') or kv.get('订货号') or ''
    model = kv.get('MODEL') or kv.get('TYPE') or kv.get('SPEC') or kv.get('型号') or ''
    brand_raw = kv.get('BRAND') or kv.get('MFR') or kv.get('品牌') or ''
    gtin_raw = kv.get('GTIN') or kv.get('EAN') or kv.get('BARCODE') or ''
    serial = kv.get('SN') or kv.get('SERIAL') or kv.get('S') or kv.get('序列号') or ''
    lot = kv.get('LOT') or kv.get('BATCH') or kv.get('批次') or ''
    if gtin_raw:
        gtin14, btype = validate_gtin_any(gtin_raw)
        if gtin14:
            cls, pkg = _package_from_gtin(gtin14, gtin_raw, btype)
            return ParsedBarcode(
                raw=raw, classification=cls, barcode_type='QR', barcode_key=gtin14,
                gtin14=gtin14, package_type=pkg, order_code=order_code, model=model,
                serial=serial, lot=lot, extra={'brand_raw': brand_raw},
            )
    if order_code or model:
        from services.brand_registry import resolve_brand
        brand, kind = resolve_brand(brand_raw) if brand_raw else (None, 'none')
        bcode = brand.code if (brand and kind in ('exact', 'alias')) else ''
        ident = unicodedata.normalize('NFKC', order_code or model).strip().upper()
        return ParsedBarcode(
            raw=raw, classification='vendor_structured', barcode_type='QR',
            barcode_key=f'VENDOR:{bcode or "kv"}:{ident}', brand_code=bcode,
            order_code=order_code, model=model, serial=serial, lot=lot,
            package_type='单品', extra={'brand_raw': brand_raw},
        )
    if serial and not (order_code or model or gtin_raw):
        return ParsedBarcode(raw=raw, classification='serial_only', barcode_type='QR',
                             serial=serial, message='扫描到产品序列号，序列号不能作为产品唯一标识建档')
    return None


def parse_barcode_payload(raw_code: str) -> ParsedBarcode:
    """统一解析扫描条码/二维码内容，严格分类并过滤批次、序列号和防伪码。"""
    raw = str(raw_code or '').strip()
    if not raw:
        return ParsedBarcode(raw='', classification='unknown', message='请扫描商品条码或输入原厂标识')

    # 1. URL / GS1 Digital Link / 官网二维码
    # 宝胜合格证上是逐卷查询链接。只能提示品牌，不能成为商品键或触发外部请求。
    if re.fullmatch(r'https://query\.baoshengcable\.com/bsqr/qrSearch/BSDX/20[0-9]{2}/[a-zA-Z0-9]{6,40}', raw):
        return ParsedBarcode(raw=raw, classification='serial_only', barcode_type='QR', brand_code='baosheng',
                             message='已识别宝胜电线卷码，请拍合格证，核对型号、电压、截面和颜色')
    dl = _parse_digital_link(raw)
    if dl is not None:
        return dl

    # 2. GS1-128 / GS1 DataMatrix（含 AI 01/10/11/17/21/30/37）
    gs1 = _parse_gs1_elements(raw)
    if gs1 and '01' in gs1:
        gtin14, btype = validate_gtin_any(gs1['01'])
        if not gtin14:
            return ParsedBarcode(raw=raw, classification='unknown', barcode_type='GS1-128',
                                 message='GS1 商品码校验位错误，请重新扫描')
        sym = gs1.get('_sym', '')
        real_type = 'GS1-DataMatrix' if sym == ']d2' else 'GS1-128'
        cls, pkg = _package_from_gtin(gtin14, gs1['01'], btype)
        qty_raw = gs1.get('30') or gs1.get('37') or ''
        qty = int(qty_raw) if qty_raw.isdigit() else None
        return ParsedBarcode(
            raw=raw, classification=cls, barcode_type=real_type,
            barcode_key=gtin14, gtin14=gtin14, package_type=pkg, package_qty=qty,
            lot=gs1.get('10', ''), serial=gs1.get('21', ''), production_date=gs1.get('11', ''),
            order_code=gs1.get('240', '') or gs1.get('241', ''),
        )
    if gs1 and ('21' in gs1 or '10' in gs1) and '01' not in gs1:
        if '21' in gs1:
            return ParsedBarcode(raw=raw, classification='serial_only', barcode_type='GS1-128',
                                 serial=gs1['21'], message='仅扫描到 GS1 序列号(21)，序列号不能用于物料建档')
        return ParsedBarcode(raw=raw, classification='batch_only', barcode_type='GS1-128',
                             lot=gs1['10'], message='仅扫描到生产批次号(10)，批次号不能用于物料建档')

    # 3. 优先排除纯生产日期（如 20261231 / 2026-12-31），再校验标准数字商品码：EAN-8 / UPC-A / EAN-13 / GTIN-14
    nfkc = unicodedata.normalize('NFKC', raw).strip()
    if _DATE_ONLY.fullmatch(nfkc):
        return ParsedBarcode(raw=raw, classification='date_only', barcode_type='Code128',
                             production_date=nfkc, message='扫描到生产日期，不能用于物料建档')
    if re.fullmatch(r'[0-9]{8}|[0-9]{12,14}', nfkc):
        gtin14, btype = validate_gtin_any(nfkc)
        if not gtin14:
            return ParsedBarcode(raw=raw, classification='unknown', barcode_type='INVALID_GTIN',
                                 message='商品条码校验失败，请重扫外盒商品条码')
        cls, pkg = _package_from_gtin(gtin14, nfkc, btype)
        return ParsedBarcode(raw=raw, classification=cls, barcode_type=btype,
                             barcode_key=gtin14, gtin14=gtin14, package_type=pkg)

    # 4. 西门子官方 1P/31P/S/T DataMatrix
    siemens = _parse_siemens_dmc(nfkc)
    if siemens is not None:
        return siemens

    # 4b. 三菱电机外包装二维码（提取 G/C，剥离 S/N 与生产日期，严禁绑定含 S/N 原文）
    mitsubishi_qr = _parse_mitsubishi_lvcb_qr(nfkc)
    if mitsubishi_qr is not None:
        return mitsubishi_qr

    # 5. 明确的厂家结构化键值二维码
    kv = _parse_vendor_kv(nfkc)
    if kv is not None:
        return kv

    # 6. 显式排除批次号、序列号、生产日期、施耐德批次码
    upper = nfkc.upper()
    if _SCHNEIDER_BATCH.fullmatch(upper) or _BATCH_PREFIX.fullmatch(upper):
        return ParsedBarcode(raw=raw, classification='batch_only', barcode_type='Code128',
                             lot=upper, message='扫描到生产批次码，批次号不能用于物料建档')
    if _SERIAL_PREFIX.fullmatch(upper):
        return ParsedBarcode(raw=raw, classification='serial_only', barcode_type='Code128',
                             serial=upper, message='扫描到产品序列号，序列号不能作为产品唯一标识建档')
    if _DATE_ONLY.fullmatch(upper):
        return ParsedBarcode(raw=raw, classification='date_only', barcode_type='Code128',
                             production_date=upper, message='扫描到生产日期，不能用于物料建档')
    if re.fullmatch(r'[0-9]{15,32}', nfkc):
        return ParsedBarcode(raw=raw, classification='anti_counterfeit', barcode_type='Code128',
                             message='检测到长数字防伪码或物流追踪码，请扫描商品条码或拍摄标签')

    # 7. 可靠的一维 Code128 / Code39 条码（不能猜测品牌，仅交由已绑定库/目录库精确匹配）
    if re.fullmatch(r'[A-Za-z0-9._/+ -]{4,64}', nfkc) and re.search(r'[A-Za-z]', nfkc) and re.search(r'[0-9]', nfkc):
        btype = 'Code39' if re.fullmatch(r'[A-Z0-9 .$%/+-]+', nfkc) else 'Code128'
        return ParsedBarcode(
            raw=raw, classification='vendor_structured', barcode_type=btype,
            barcode_key=f'CODE:{upper}', package_type='商品码',
            extra={'candidate_code': upper},
        )

    return ParsedBarcode(raw=raw, classification='unknown', barcode_type='UNKNOWN',
                         message='请扫描商品条码，批次、序列号和防伪码不能建档')
