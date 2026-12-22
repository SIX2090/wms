"""Normalize untrusted search metadata without resolving or fetching URLs."""

import json
import re
from urllib.parse import urlsplit


def candidate_http_url(value):
    if not isinstance(value, str):
        return ''
    value = value.strip()
    if not value or any(char.isspace() or ord(char) < 32 for char in value):
        return ''
    try:
        parsed = urlsplit(value)
        if parsed.scheme.lower() not in ('http', 'https') or not parsed.hostname:
            return ''
        parsed.port  # Reject malformed ports without DNS or network access.
    except ValueError:
        return ''
    return value


def normalize_image_candidate(image, thumbnail=None, source=None, title=None,
                              strip_title_html=False):
    image_url = candidate_http_url(image)
    if not image_url:
        return None
    title = title.strip() if isinstance(title, str) else ''
    if strip_title_html:
        title = re.sub(r'<[^>]+>', '', title).strip()
    return {
        'image_url': image_url,
        'thumb_url': candidate_http_url(thumbnail) or image_url,
        'source_url': candidate_http_url(source),
        'title': title[:120],
    }


def _material_image_search_terms(material):
    """按名称+规格构造搜索词，品牌作为补充，去噪声后缀。

    用户要求：查找要按名称规格找图。
    """
    parts = [
        material.name or '',
        material.spec or '',
        material.brand or '',
    ]
    tokens = []
    seen = set()
    for part in parts:
        for token in re.split(r'[\s,，;；/|]+', str(part).strip()):
            token = token.strip()
            if not token or token.lower() in seen:
                continue
            seen.add(token.lower())
            tokens.append(token)
    return ' '.join(tokens[:8]).strip()


def _extract_bing_image_candidates(html, limit=12):
    candidates = []
    seen = set()
    patterns = [
        r'm="(?P<meta>{.*?})"',
        r'&quot;m&quot;:&quot;(?P<meta>{.*?})&quot;',
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, html or '', flags=re.S):
            raw = match.group('meta')
            raw = raw.replace('&quot;', '"').replace('&amp;', '&')
            try:
                meta = json.loads(raw)
            except Exception:
                continue
            if not isinstance(meta, dict):
                continue
            candidate = normalize_image_candidate(
                meta.get('murl'), meta.get('turl'), meta.get('purl'),
                meta.get('t') or meta.get('desc'))
            if candidate is None or candidate['image_url'] in seen:
                continue
            seen.add(candidate['image_url'])
            candidates.append(candidate)
            if len(candidates) >= limit:
                return candidates
    return candidates


def _extract_baidu_image_candidates(data, limit=12):
    """解析百度图片 acjson 接口返回的 JSON，提取候选图列表。

    百度返回的 objURL/fromURL 常为编码串不可直接用，
    取 middleURL（百度缓存中等图）为 image_url，thumbURL 为缩略图。
    """
    candidates = []
    seen = set()
    items = data.get('data', []) if isinstance(data, dict) else []
    if not isinstance(items, (list, tuple)):
        return candidates
    for item in items:
        if not isinstance(item, dict):
            continue
        image_url = candidate_http_url(item.get('middleURL')) or candidate_http_url(item.get('thumbURL'))
        candidate = normalize_image_candidate(
            image_url, item.get('thumbURL'), item.get('fromURL'),
            item.get('fromPageTitle') or item.get('title'), strip_title_html=True)
        if candidate is None or candidate['image_url'] in seen:
            continue
        seen.add(candidate['image_url'])
        candidates.append(candidate)
        if len(candidates) >= limit:
            return candidates
    return candidates
