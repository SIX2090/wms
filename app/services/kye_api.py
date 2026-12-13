"""跨越速运开放平台。只读查询，凭据仅从服务进程环境读取。"""
import base64
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
import threading
import time
from urllib.parse import urlsplit

import requests


_ROOT = 'https://open.ky-express.com'
_PATHS = {
    'sandbox': ('/security/sandbox/accessToken', '/sandbox/router/rest'),
    'production': ('/security/token', '/router/rest'),
}
_lock = threading.Lock()
_cached = None


class KyeError(Exception):
    """只向用户返回本地提示，禁止转发请求、密钥或平台错误正文。"""


def _post(path, headers, body, limit):
    try:
        with requests.Session() as client:
            client.trust_env = False  # 跨越直连，禁止读取代理和 netrc。
            with client.post(_ROOT + path, data=body, headers={'Content-Type': 'application/json', **headers},
                             timeout=(3, 10), stream=True, allow_redirects=False) as response:
                if response.status_code != 200:
                    raise KyeError('跨越服务未返回成功，请核对授权或稍后重试')
                raw = bytearray()
                for chunk in response.iter_content(65536):
                    if len(raw) + len(chunk) > limit:
                        raise KyeError('跨越返回内容过大，请到平台核对')
                    raw.extend(chunk)
                result = json.loads(raw, parse_float=Decimal)
    except (requests.RequestException, ValueError, RecursionError):
        raise KyeError('跨越连接失败或响应异常，请稍后重试') from None
    if not isinstance(result, dict):
        raise KyeError('跨越响应格式异常')
    return result


class _Client:
    def __init__(self):
        self.env = os.getenv('WMS_KYE_ENV', '').strip()
        self.key = os.getenv('WMS_KYE_APP_KEY', '').strip()
        self.secret = os.getenv('WMS_KYE_APP_SECRET', '').strip()
        self.customer = os.getenv('WMS_KYE_CUSTOMER_CODE', '').strip()
        self.flag = os.getenv('WMS_KYE_PLATFORM_FLAG', '').strip()
        if self.env not in _PATHS or not (self.key and self.secret and self.customer):
            raise KyeError('跨越接口尚未配置，请联系管理员或改用选单、手工登记')
        self.identity = (self.env, self.key, hashlib.sha256(self.secret.encode()).digest())

    def _token(self, expired):
        global _cached
        with _lock:
            now = time.monotonic()
            if _cached:
                identity, token, deadline = _cached
                if self.identity == identity and now < deadline and token != expired:
                    return token
            body = json.dumps(dict(appkey=self.key, appsecret=self.secret)).encode()
            result = _post(_PATHS[self.env][0], {'X-from': 'openapi_app'}, body, 65536)
            data = result.get('data')
            if (str(result.get('code')) != '0' or result.get('success') is False
                    or not isinstance(data, dict) or not _text(data.get('token'))):
                raise KyeError('跨越授权失败，请核对应用审核状态、环境和凭据')
            token = data['token']
            try:
                ttl = int(data.get('expire_time'))
            except (TypeError, ValueError, OverflowError):
                ttl = 0
            _cached = self.identity, token, now + max(0, min(ttl, 86400) - 60)
            return token

    def _call(self, method, payload, code='10000', limit=1024 * 1024):
        body = json.dumps({'customerCode': self.customer, **payload}, separators=(',', ':')).encode()
        expired = None
        for attempt in range(2):
            token = self._token(expired)
            stamp = str(time.time_ns() // 1_000_000)
            # 平台约定按原始请求体签名，序列化后不可再次变换。
            sign = hashlib.md5((self.secret + stamp).encode() + body).hexdigest().upper()
            result = _post(_PATHS[self.env][1], dict(appkey=self.key, token=token, method=method,
                           timestamp=stamp, format='json', sign=sign), body, limit)
            status = str(result.get('code'))
            if status in {'6000', '6001', '6002', '6003'} and attempt == 0:
                expired = token
                continue
            if status == code and result.get('success') is not False:
                return result.get('data')
            raise KyeError('跨越未接受请求，请核对客户编码、运单号和接口订阅状态')


def _text(value):
    return value.strip() if isinstance(value, str) else ''


def _object(value):
    return value if isinstance(value, dict) else {}


def _match(rows, bill):
    if not isinstance(rows, list) or len(rows) != 1 or _text(_object(rows[0]).get('waybillNumber')).upper() != bill:
        raise KyeError('未查到唯一匹配的跨越运单，请核对单号及所属客户')
    return rows[0]


def _date(value):
    try:
        return datetime.strptime(_text(value), '%Y-%m-%d %H:%M:%S').isoformat(' ')
    except ValueError:
        return ''


def _freight(client, bill):
    data = _object(client._call('open.api.standard.reconciliation', dict(
        platformFlag=client.flag, waybillNumber=bill, page=1, pageSize=100)))
    # 单号精确查询必须只有一条，拒绝从多页或多笔账单猜测本次费用。
    if str(data.get('rowTotal')) != '1' or str(data.get('pageTotal')) != '1':
        raise KyeError('没有唯一的费用明细')
    row = _match(data.get('esWaybills'), bill)
    try:
        amount = Decimal(str(row.get('receivableAmount')))
        if amount.is_finite() and 0 <= amount < 10**10 and amount == amount.quantize(Decimal('0.01')):
            return format(amount, '.2f')
    except InvalidOperation:
        pass
    raise KyeError('未返回可核对的实收费用')


def query_kye_shipment(bill, *, show_price):
    client = _Client()
    base = _match(client._call('open.api.openCommon.getWaybillBaseInfo',
                              {'waybillNumber': [bill]}, code='0'), bill)
    warnings = []
    order = dict(waybill=bill, warnings=warnings, tracking=[], sandbox=client.env == 'sandbox')
    for key, side in [('origin', 'waybillDelivery'), ('destination', 'waybillPickup')]:
        address = _text(_object(base.get(side)).get('address'))
        if address and len(address) <= 200 and '*' not in address and '＊' not in address:
            order[key] = address
        else:
            warnings.append(('起点' if key == 'origin' else '终点') + '地址不完整，请手工核对。')
    if _date(base.get('operateEndTime')):
        order['signed'] = '1'
    if not client.flag:
        warnings.append('未配置 platformFlag，暂不能查询轨迹' + ('及费用。' if show_price else '。'))
        return order
    returned = False
    try:
        data = _object(client._call('open.api.openCommon.queryRoute', dict(
            platformFlag=client.flag, waybillNumbers=[bill])))
        route = _match(data.get('esWaybill'), bill)
        returned = str(route.get('returnFlag')) == '10' or bool(_text(route.get('ecWaybillNumber')))
        if _date(route.get('receiveDate')):
            order['signed'] = '1'
        events = route.get('exteriorRouteList')
        if not isinstance(events, list) or not events:
            raise KyeError('暂无轨迹')
        for event in events:
            step = _text(_object(event).get('routeStep'))
            if step:
                order['tracking'].append(' '.join(filter(None, (
                    _date(event.get('uploadDate')), _text(event.get('city'))[:50], step[:80]))))
            if str(_object(event).get('id')) == '100':
                order['signed'] = '1'
        order['tracking'].sort(reverse=True)
    except KyeError:
        warnings.append('未获取到轨迹，请核对轨迹接口授权或稍后重试。')
    if returned:
        order.pop('signed', None)
        warnings.append('该单有退回记录，请到跨越核实后手工登记。')
    elif show_price and not order.get('signed'):
        warnings.append('尚未确认签收，实际运费待补。订单完成后请再次查单。')
    elif show_price:
        try:
            order['freight'] = _freight(client, bill)
        except KyeError:
            warnings.append('未获取到唯一有效的实收费用，请核对账单及接口授权。')
    return order


def _receipt_file(item):
    # 不在服务端跟随平台返回的任意 URL。仅允许跨越的 HTTPS 文件链接。
    link = _text(item.get('url'))
    try:
        url = urlsplit(link)
        if (url.scheme == 'https' and url.port in (None, 443) and not url.username and not url.password
                and '\\' not in link and not any(c.isspace() for c in link)
                and ('.' + (url.hostname or '')).endswith(('.ky-express.com', '.kyeapi.com'))):
            return link
    except ValueError:
        pass
    picture = _text(item.get('picture'))
    if picture:
        try:
            raw = base64.b64decode(picture, validate=True)
        except ValueError:
            return None
        for signature, mime in [(b'\xff\xd8\xff', 'jpeg'), (b'\x89PNG\r\n\x1a\n', 'png')]:
            if raw.startswith(signature):
                return 'data:image/' + mime + ';base64,' + picture
    return None


def query_kye_receipts(bill):
    client = _Client()
    row = _match([client._call('open.api.openCommon.queryWaybillPicture',
                                dict(waybillNumber=bill, pictureType='30'), limit=12 * 1024 * 1024)], bill)
    images = row.get('filePictureInfoRes')
    files = [_receipt_file(_object(item)) for item in images] if isinstance(images, list) else []
    if not any(files):
        raise KyeError('未取得可下载的跨越回单，请核对回单服务授权或在平台查看')
    return dict(waybill=bill, sandbox=client.env == 'sandbox', files=list(filter(None, files)))
