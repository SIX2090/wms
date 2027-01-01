"""施耐德外盒码只读查询。外部码不作为 WMS 物料编码写入单据。"""
import gzip
import json
import re
import unicodedata
from functools import lru_cache


def normalize_gtin(value):
    value = str(value or '').strip()
    if not re.fullmatch(r'[0-9]{12,14}', value) or not int(value):
        return None
    if sum(int(n) * (3 if i % 2 else 1) for i, n in enumerate(reversed(value))) % 10:
        return None
    return value.zfill(14)


def _normalized(text):
    return unicodedata.normalize('NFKC', text or '').strip().upper()


def cvs_model(text):
    # 只认完整三段，保留分断等级、脱扣器、电流、极数及保护极数。
    parts = sorted(re.split(r'[\s-]+', _normalized(text)))
    if len(parts) == 3 and all(re.fullmatch(pattern, part) for pattern, part in zip(
            (r'[34]P[34]D', r'CVS[0-9]+[A-Z]+', r'TM[0-9]+D'), parts)):
        return tuple(parts)
    return None


def matches_schneider_spec(spec, reference):
    """旧档的型号栏可单填订货号，也可与规格用空白或括号分隔。"""
    value = _normalized(spec)
    ref = _normalized(reference)
    value = re.sub(r'订货号\s*:?\s*', ' ', value)
    return bool(ref) and ref in re.split(r'[\s(),;]+', value)


@lru_cache(maxsize=1)
def _read_catalog(path, modified_ns, size):
    with gzip.open(path, 'rt', encoding='utf-8') as source:
        catalog = json.load(source)
    if not isinstance(catalog, dict):
        raise ValueError('invalid catalogue')
    return catalog
