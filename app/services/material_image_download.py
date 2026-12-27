"""物料图片的候选检索、逐跳主机检查与本地保存。"""
import io
import os
from urllib.parse import quote_plus, urljoin, urlparse
import uuid

import requests

from services.material_image_candidates import (
    _extract_baidu_image_candidates, _extract_bing_image_candidates, _material_image_search_terms,
)


def _search_material_images_online(material, limit=12):
    """按名称+规格搜索物料图片。

    搜索方向：国内优先。首选百度图片（JSON API，结果丰富、国内速度快），
    百度无结果或异常时 fallback 到 Bing 图片（HTML 解析）。
    """
    query = _material_image_search_terms(material)
    if not query:
        return [], ''
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                      '(KHTML, like Gecko) Chrome/126.0 Safari/537.36',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.6',
    }

    # 1) 首选：百度图片 acjson 接口（国内 JSON API）
    try:
        baidu_url = (
            f'https://image.baidu.com/search/acjson?tn=resultjson_com'
            f'&word={quote_plus(query)}&queryWord={quote_plus(query)}'
            f'&pn=0&rn={limit}&ie=utf-8&oe=utf-8&cl=2&lm=-1&st=-1&face=0&nc=1'
        )
        baidu_headers = {**headers, 'Referer': 'https://image.baidu.com/'}
        resp = requests.get(baidu_url, headers=baidu_headers, timeout=8)
        resp.raise_for_status()
        candidates = _extract_baidu_image_candidates(resp.json(), limit=limit)
        if candidates:
            return candidates, query
        # 百度返回空结果，继续尝试 Bing
    except Exception:
        pass  # 百度失败不阻断，继续 fallback

    # 2) Fallback：Bing 图片（HTML 解析）
    try:
        bing_url = f'https://www.bing.com/images/search?q={quote_plus(query)}&form=HDRSC2&first=1'
        resp = requests.get(bing_url, headers=headers, timeout=8)
        resp.raise_for_status()
        return _extract_bing_image_candidates(resp.text, limit=limit), query
    except Exception:
        return [], query


def _bind_image_download(app, *, _is_private_or_loopback_host):
    def _save_material_image_from_url(material, image_url):
        image_url = (image_url or '').strip()
        if not image_url.lower().startswith(('http://', 'https://')):
            return None, '图片地址无效'

        # SSRF 防护：解析 URL 主机名，拒绝指向内网/回环/私有地址的请求
        parsed_url = urlparse(image_url)
        hostname = parsed_url.hostname
        if not hostname:
            return None, '图片地址无效'
        if _is_private_or_loopback_host(hostname):
            return None, '不允许访问内网地址'

        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                          '(KHTML, like Gecko) Chrome/126.0 Safari/537.36',
            'Referer': 'https://www.bing.com/',
        }
        # BUG-2026-08-13-003: requests.get 不接受 max_redirects 参数，改用手动逐跳跟随
        # BUG-2026-08-13-004: 对每一跳 Location 主机重新做内网校验
        MAX_REDIRECTS = 5
        next_url = image_url
        response = requests.get(next_url, headers=headers, timeout=12, stream=True, allow_redirects=False)
        redirects = 0
        while response.is_redirect or response.is_permanent_redirect:
            if redirects >= MAX_REDIRECTS:
                response.close()
                return None, '图片地址重定向次数过多'
            redirects += 1
            location = response.headers.get('Location')
            response.close()
            if not location:
                return None, '图片地址重定向目标缺失'
            next_url = urljoin(next_url, location)
            redir_parsed = urlparse(next_url)
            if redir_parsed.scheme not in ('http', 'https'):
                return None, '不允许的重定向协议'
            redir_host = redir_parsed.hostname
            if not redir_host or _is_private_or_loopback_host(redir_host):
                return None, '不允许访问内网地址'
            response = requests.get(next_url, headers=headers, timeout=12, stream=True, allow_redirects=False)
        try:
            response.raise_for_status()
            content_type = (response.headers.get('Content-Type') or '').split(';', 1)[0].lower()
            if content_type and not content_type.startswith('image/'):
                response.close()
                return None, '远程地址不是图片'
            max_bytes = 8 * 1024 * 1024
            image_bytes = bytearray()
            for chunk in response.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                image_bytes.extend(chunk)
                if len(image_bytes) > max_bytes:
                    response.close()
                    return None, '图片文件过大'
        finally:
            response.close()

        try:
            from PIL import Image, ImageOps
            with Image.open(io.BytesIO(bytes(image_bytes))) as image:
                image = ImageOps.exif_transpose(image)
                if image.mode not in ('RGB', 'L'):
                    if image.mode in ('RGBA', 'LA'):
                        background = Image.new('RGB', image.size, 'white')
                        rgba = image.convert('RGBA')
                        background.paste(rgba, mask=rgba.split()[-1])
                        image = background
                    else:
                        image = image.convert('RGB')
                elif image.mode == 'L':
                    image = image.convert('RGB')
                if max(image.size) > 1600:
                    image.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
                relative_dir = os.path.join('uploads', 'material_images')
                absolute_dir = os.path.join(app.static_folder, relative_dir)
                os.makedirs(absolute_dir, exist_ok=True)
                filename = f'material_{material.id}_{uuid.uuid4().hex}.jpg'
                absolute_path = os.path.join(absolute_dir, filename)
                image.save(absolute_path, format='JPEG', quality=88, optimize=True)
        except Exception as exc:
            app.logger.warning('Material image download validation failed: %s', exc)
            return None, '图片下载后无法识别，请换一张'

        return f'uploads/material_images/{filename}', ''

    return _save_material_image_from_url
