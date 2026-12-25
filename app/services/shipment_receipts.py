"""Private original images. Never accept a caller-supplied URL or path."""
import base64
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from uuid import uuid4

from flask import current_app, url_for
from itsdangerous import BadData, URLSafeTimedSerializer
from PIL import Image
import requests

from db import db
from models import ShipmentReceipt

LIMIT = 8 * 1024 * 1024
BATCH_LIMIT = 24 * 1024 * 1024


def active_receipt_files(row):
    """查件和发货信息共用当前运单的归档文件，不包含换票前的附件。"""
    return [dict(url=url_for('shipment_receipt_file', id=row.id, file_id=f.id),
                 kind=f.kind, source=f.source, created=f.created_at.strftime('%Y-%m-%d %H:%M'))
            for f in row.receipts if f.active]


def _root():
    value = os.environ.get('WMS_SHIPMENT_RECEIPT_DIR', '').strip()
    if not value or not Path(value).is_absolute():
        raise ValueError('请管理员配置独立的发货回单私有目录')
    root = Path(value).resolve()
    code = Path(current_app.root_path).resolve()
    if root.is_relative_to(code) or root == Path(root.anchor):
        raise ValueError('回单目录不可放在应用或公开目录内')
    return root


def _path(key):
    if not re.fullmatch('[a-f0-9]{32}', key):
        raise ValueError('回单标识无效')
    root = _root()
    path = root / key
    if path.resolve() != path:
        raise ValueError('回单路径异常')
    return path


def _decode(content):
    if not content or len(content) > (LIMIT + 2) // 3 * 4:
        raise ValueError('回单图片不得超过 8 MB')
    try:
        raw = base64.b64decode(content, validate=True)
        if not raw or len(raw) > LIMIT:
            raise ValueError
        with Image.open(BytesIO(raw), formats=['JPEG', 'PNG']) as im:
            if im.width * im.height > 24000000 or getattr(im, 'n_frames', 1) != 1:
                raise ValueError
            im.verify()
        with Image.open(BytesIO(raw), formats=['JPEG', 'PNG']) as im:
            im.load()
            return raw, 'image/' + im.format.lower(), sha256(raw).hexdigest()
    except (ValueError, OSError, SyntaxError, Image.DecompressionBombError, OverflowError):
        raise ValueError('请使用有效的 JPEG、PNG 单张原图，最多 2400 万像素') from None


def _download(value, sandbox):
    if value.startswith('data:image/'):
        return value.split(',', 1)[-1]
    u = urlsplit(value)
    host = 'api-uat.kyeapi.com' if sandbox else 'api.ky-express.com'
    prefix = '/router/download/waybill_upload_image_receipt/'
    if (u.scheme != 'https' or u.netloc != host or not u.path.startswith(prefix)
            or not u.path[len(prefix):] or '..' in u.path or '%' in u.path or u.fragment
            or '\\' in value or any(ord(c) < 33 for c in value)):
        raise ValueError('回单图片地址无效')
    with requests.Session() as client:
        client.trust_env = False
        with client.get(value, timeout=(3, 10), stream=True, allow_redirects=False) as response:
            if response.status_code != 200 or int(response.headers.get('Content-Length', 0)) > LIMIT:
                raise ValueError('图片已失效或过大')
            raw = bytearray()
            for chunk in response.iter_content(65536):
                if len(raw) + len(chunk) > LIMIT:
                    raise ValueError('图片过大')
                raw.extend(chunk)
    return base64.b64encode(raw).decode('ascii')


def _proof():
    return URLSafeTimedSerializer(current_app.secret_key, salt='shipment-receipt-v1')


def _binding(row, user_id, digest):
    return [row.id, row.request_key, row.version, row.carrier, row.waybill, user_id, digest]


def preview_receipts(row, user_id, result):
    if result['waybill'] != row.waybill:
        raise ValueError('跨越返回的运单号不匹配')
    files, seen = [], set()
    entries = result['entries']
    failed = result['skipped'] + max(0, len(entries) - 12)
    remaining = BATCH_LIMIT
    for entry in entries[:12]:
        try:
            content = _download(entry['value'], result['sandbox'])
            raw, mime, digest = _decode(content)
            kind = entry['kind']
            if (kind, digest) in seen:
                continue
            if len(raw) > remaining:
                raise ValueError
            remaining -= len(raw)
            seen.add((kind, digest))
            source = 'sandbox' if result['sandbox'] else 'kye'
            proof = _proof().dumps([_binding(row, user_id, digest), kind, source])
            files.append(dict(content=content, mime=mime, proof=proof, kind=kind, source=source))
        except (ValueError, requests.RequestException):
            failed += 1
    return dict(files=files, failed=failed, sandbox=result['sandbox'], version=row.version)


def receipt_bytes(receipt):
    with _path(receipt.storage_key).open('rb') as stream:
        raw = stream.read(LIMIT + 1)
    if len(raw) != receipt.size or sha256(raw).hexdigest() != receipt.digest:
        raise ValueError('回单文件校验失败')
    return raw


def archive_receipts(row, user_id, payload, created):
    known = {(f.kind, f.digest) for f in row.receipts if f.active}
    pending = []
    remaining = BATCH_LIMIT
    for item in payload.files:
        raw, mime, digest = _decode(item.content)
        remaining -= len(raw)
        if remaining < 0:
            raise ValueError('一次最多保存 24 MB，请分次上传')
        kind, source = 'photo', 'manual'
        if payload.action == 'archive':
            try:
                bound, kind, source = _proof().loads(item.proof, max_age=900)
            except (BadData, TypeError, ValueError):
                raise ValueError('回单预览已失效，请重新查询') from None
            if bound != _binding(row, user_id, digest):
                raise ValueError('回单与当前发货信息不匹配，请重新查询')
        if (kind, digest) not in known:
            known.add((kind, digest))
            pending.append((raw, ShipmentReceipt(shipment_id=row.id, active=True, carrier=row.carrier,
                waybill=row.waybill, source=source, kind=kind, storage_key=uuid4().hex,
                digest=digest, mime=mime, size=len(raw), operator_id=user_id)))
    if pending:
        _root().mkdir(parents=True, exist_ok=True)
        row.version += 1
        db.session.flush()  # 先按整单版本取得写锁，过期请求不落盘。
        for raw, attachment in pending:
            path = _path(attachment.storage_key)
            with path.open('xb') as stream:
                created.append(path)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            db.session.add(attachment)
    return len(pending)
