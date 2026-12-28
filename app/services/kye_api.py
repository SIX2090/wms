"""跨越速运开放平台。只读查询，凭据仅从服务进程环境读取。"""
import base64
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
import re
import threading
import time
from typing import Literal
from urllib.parse import urlsplit

import requests
from pydantic import BaseModel, ConfigDict, Field


_ROOT = 'https://open.ky-express.com'
_PATHS = {
    'sandbox': ('/security/sandbox/accessToken', '/sandbox/router/rest'),
    'production': ('/security/token', '/router/rest'),
}
_lock = threading.Lock()
_cached = None


class KyeQuery(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    waybill: str = Field(pattern=r'^(?:[Kk][Yy])?[0-9]{6,30}$')
    action: Literal['lookup', 'receipt', 'paper', 'records', 'bill', 'checked_bill'] = 'lookup'
    shipment_id: int | None = Field(None, gt=0, le=2147483647)


class KyeError(Exception):
    """只向用户返回本地提示，禁止转发请求、密钥或平台错误正文。"""


class KyeDateError(KyeError):
    pass


class KyeTimeout(KyeError):
    pass


class KyeOrderNotSent(KyeError):
    """首次获取令牌失败，尚未发出寄件请求。"""


class KyePermissionError(KyeError):
    @property
    def business_code(self):
        return next((code for code in ('10010', '10107', '10108') if code in str(self)), '待核')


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
    except requests.Timeout:
        raise KyeTimeout('跨越查询超时，请重试') from None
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
            try:
                token = self._token(expired)
            except KyeError:
                if attempt == 0 and method == 'open.api.openCommon.batchOrder':
                    raise KyeOrderNotSent('跨越授权未成功，未发送下单请求') from None
                raise
            stamp = str(time.time_ns() // 1_000_000)
            # 平台约定按原始请求体签名，序列化后不可再次变换。
            sign = hashlib.md5((self.secret + stamp).encode() + body).hexdigest().upper()
            result = _post(_PATHS[self.env][1], dict(appkey=self.key, token=token, method=method,
                           timestamp=stamp, format='json', sign=sign), body, limit)
            status = str(result.get('code'))
            if (status in {'6000', '6001', '6002', '6003'} and attempt == 0
                    and method != 'open.api.openCommon.batchOrder'):
                expired = token
                continue
            if status == code and result.get('success') is not False:
                return result.get('data')
            if status in {'10108', '10010', '10107'}:
                version = {'queryWaybillPicture': '1.1', 'queryPublicRoute': '1.2',
                           'reconciliation': '1.1'}.get(method.split('.')[-1], '1.0')
                if status == '10107':
                    raise KyePermissionError(f'{method} V{version} 请求未成功（10107），请核对接口权限和订阅状态')
                raise KyePermissionError(f'{method} V{version} 查询未成功（{status}），请核对应用授权和运单所属渠道')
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


def _bill_row(client, bill):
    data = _object(client._call('open.api.standard.reconciliation', dict(
        platformFlag=client.flag, waybillNumber=bill, page=1, pageSize=100)))
    rows = data.get('esWaybills')
    count = str(data.get('rowTotal'))
    if (not isinstance(rows, list) or str(data.get('page', 1)) != '1'
            or str(data.get('pageSize', 100)) != '100'):
        raise KyeError('账单分页或明细不完整，请重新查询')
    if count == '0' and not rows and str(data.get('pageTotal', 0)) in ('0', '1'):
        raise KyeError('该单暂无账单记录，请确认已出账后再查')
    if len(rows) > 1 or re.fullmatch(r'[2-9]|[1-9][0-9]+', count):
        raise KyeError('该运单对应多条费用明细，请到企业账单核对，不能自动选取')
    if count != '1' or len(rows) != 1 or str(data.get('pageTotal', 1)) != '1':
        raise KyeError('账单返回数据不完整，请重新查询')
    if _text(_object(rows[0]).get('waybillNumber')).upper() != bill:
        raise KyeError('账单返回单号不匹配，已停止取费，请核对运单号')
    return rows[0], 'pageTotal' in data


def _bill_amount(row, order=None):
    """同一票按可核实的签收证据取费。列表只使用账单，单票也检查运输结果。"""
    order = order or {}
    if order.get('delivery_issue'):
        return '', order['delivery_issue']
    if _returned(row):
        return '', '账单有退回记录，请核对跨越原单'
    stamp = _date(row.get('operateEndTime'))
    if not stamp and row.get('operateEndTime') not in (None, ''):
        return '', '账单签收时间格式异常，请核对跨越原单'
    if stamp and order.get('signed_at') and stamp != order['signed_at']:
        return '', '账单与运输签收时间不一致，请核对跨越原单'
    if not stamp and not (order.get('signed') or order.get('manually_confirmed')):
        return '', '账单尚无签收时间，请在签收后复查'
    amount = _receivable(row)
    if not amount:
        return '', '账单未返回有效实收费用，请核对跨越对账单'
    if not stamp:
        if not order.get('signed'):
            return amount, '账单缺少签收时间，已采用本票人工签收记录，请核实。'
        return amount, '账单缺少签收时间，已按运输签收记录核对。'
    if order and not order.get('signed'):
        return amount, '仅依据账单签收时间展示，请另行核对运输状态。'
    return amount, ''


def _freight(client, bill, order):
    row, complete = _bill_row(client, bill)
    amount, notice = _bill_amount(row, order)
    if notice:
        order['warnings'].append(notice)
    if not amount:
        return
    if not complete:
        order['preview_amount'] = amount
        order['warnings'].append('账单预览 ' + amount + ' 元，缺少总页数，仅供参考，不能自动填入。')
        return
    for key, value in _contact_fields(row).items():
        order.setdefault(key, value)
    order['freight'] = amount


def _receivable(row):
    return _money(row.get('receivableAmount'))


def _money(value):
    try:
        amount = Decimal(str(value))
        if amount.is_finite() and 0 <= amount < 10**10 and amount == amount.quantize(Decimal('0.01')):
            return format(amount, '.2f')
    except InvalidOperation:
        pass
    return ''


def _waybill_fees(row):
    # 运单价会调整，不能写到发货信息使用的账单 freight 字段。
    fees = {}
    for key, field in [('reference_freight', 'totalFreightAmount'), ('waybill_total', 'totalAmount')]:
        amount = _money(row.get(field))
        if amount:
            fees[key] = amount
    return fees


def _contact_fields(base):
    fields = {}
    for key, source in [('origin', 'address'), ('destination', 'collectAddress')]:
        address = _text(base.get(source))
        if address and len(address) <= 200 and not re.search('[*＊]', address):
            fields[key] = address
    phone = _text(base.get('collectMobile'))
    if re.fullmatch(r'[+0-9() -]{6,40}', phone) and sum(c.isdigit() for c in phone) >= 6:
        fields['phone'] = phone
    return fields


def _bill_fields(row, bill, order=None):
    signed_at = _date(row.get('operateEndTime'))
    amount, notice = _bill_amount(row, order)
    mobile = _text(row.get('sendMobile'))
    return dict(waybill=bill, pickup=_date(row.get('pickupTime')),
                sender=_text(row.get('sendPerson'))[:100], mobile=mobile if re.fullmatch(r'1[0-9]{10}', mobile) else '',
                recipient=_text(row.get('collectPerson'))[:100],
                pay={'10': '寄付', '20': '到付', '30': '第三方'}.get(str(row.get('customerPayMode')), '待核实'),
                delivered_at=signed_at, amount=amount, fee_notice=notice, **_contact_fields(row))


def query_kye_bill(bill, *, verify_delivery=True):
    client = _Client()
    if not client.flag:
        raise KyeError('跨越账单需要配置平台标识')
    row, complete = _bill_row(client, bill)
    order, transport_notice = None, ''
    if verify_delivery:
        try:
            order = query_kye_shipment(bill, show_price=False)
        except KyeError as exc:
            # 精确账单独立可查，运输查询异常绝不能用来推断签收或填入费用。
            order = dict(delivery_unavailable=True)
            transport_notice = '运输核对失败，' + str(exc)
    result = _bill_fields(row, bill, order)
    if transport_notice:
        result['fee_notice'] = transport_notice + '。' + result['fee_notice']
    return dict(result, sandbox=client.env == 'sandbox', preview_only=not complete)


def _bill_records(client, start, end, *, before_page=None):
    """分页校验共用。只在服务端遍历原始记录，不把跨越整行交给浏览器。"""
    from services import runtime_status
    if not client.flag:
        raise KyeError('跨越账单需要配置平台标识')
    size, page, total = 100, 1, None
    seen = set()
    while True:
        if before_page:
            before_page()
        if runtime_status.external_operations_paused():
            raise KyeError('当前已暂停外部接口')
        data = _object(client._call('open.api.standard.reconciliation', dict(
            platformFlag=client.flag, beginTime=f'{start} 00:00:00', endTime=f'{end} 23:59:59',
            page=page, pageSize=size)))
        try:
            count = int(data['rowTotal'])
            batch = data['esWaybills']
            pages = (count + size - 1) // size
            # 空结果的第一页可能按一页空表返回，不能因此丢弃其他日期段。
            allowed_pages = (0, 1) if count == 0 and page == 1 else (pages,)
            # 官网单页示例只有 rowTotal 和 esWaybills。仅当首包已覆盖全集时允许省略分页信息。
            complete = page == 1 and count <= size and len(batch) == count
            if not complete and not {'page', 'pageSize', 'pageTotal'} <= data.keys():
                raise ValueError
            if (count < 0 or (total is not None and total != count) or
                    int(data.get('page', page)) != page or int(data.get('pageSize', size)) != size or
                    int(data.get('pageTotal', pages)) not in allowed_pages or not isinstance(batch, list) or
                    len(batch) != min(size, count - len(seen))):
                raise ValueError
        except (KeyError, TypeError, ValueError, OverflowError):
            raise KyeError('账单分页有变化或数据不完整，请重新查询') from None
        total = count
        for item in batch:
            row = _object(item)
            bill = _text(row.get('waybillNumber')).upper()
            if not re.fullmatch(r'(?:KY)?[0-9]{6,30}', bill) or bill in seen:
                raise KyeError('账单运单号无效或重复，请缩短查询范围后重试')
            seen.add(bill)
            yield bill, row
        if page >= pages:
            break
        page += 1


def query_kye_bills(start, end, mobile):
    """账单按报单时间查询。寄件时间可能在范围外，寄件手机不能当作下单账号。"""
    client = _Client()
    rows, unknown = [], 0
    for bill, row in _bill_records(client, start, end):
        fields = _bill_fields(row, bill)
        if not fields['mobile']:
            unknown += 1
        if mobile and not fields['mobile'].endswith(mobile):
            continue
        rows.append(fields)
    return dict(rows=rows, total=len(rows), page=1, page_size=max(1, len(rows)), total_pages=int(bool(rows)),
                unknown_mobile=unknown, sandbox=client.env == 'sandbox')


_RECEIPT_TYPES = {'10': '纸质原件', '20': '无需回单', '30': '仅回单照片', '40': '电子回单'}


def query_kye_history(start, end, page, *, sync_client=None, show_price=False):
    if start > end:
        raise KyeDateError('寄件开始日期不能晚于结束日期')
    if (end - start).days > 6:
        raise KyeDateError('寄件日期含首尾最多七天')
    client = sync_client or _Client()
    size = 20
    data = _object(client._call('open.api.openCommon.queryWaybillInfo', dict(
        beginTime=f'{start} 00:00:00', endTime=f'{end} 23:59:59', page=page, pageSize=size)))
    try:
        total, pages = int(data['rowTotal']), int(data['pageTotal'])
        if total == 0 and page == 1 and pages == 1:
            pages = 0
        if (int(data['page']) != page or int(data['pageSize']) != size or total < 0
                or pages != (total + size - 1) // size or not isinstance(data['esWaybills'], list)
                or len(data['esWaybills']) != max(0, min(size, total - (page - 1) * size))):
            raise ValueError
    except (KeyError, TypeError, ValueError, OverflowError):
        raise KyeError('跨越历史分页异常，请缩短日期范围重试') from None
    rows = []
    for item in data['esWaybills']:
        row = _object(item)
        bill, pickup = _text(row.get('waybillNumber')), _date(row.get('pickupTime'))
        if not re.fullmatch(r'(?:KY)?[0-9]{6,30}', bill) or not str(start) <= pickup[:10] <= str(end):
            raise KyeError('跨越历史单号或寄件时间异常，请到平台核实')
        item = dict(waybill=bill, pickup=pickup, **_contact_fields(row))
        if sync_client is None:
            mobile = _text(row.get('sendMobile'))
            if show_price and not _returned(row):
                item.update(_waybill_fees(row))
            item.update(receipt_type=_RECEIPT_TYPES.get(str(row.get('receiptFlag')), ''),
                        mobile=mobile if re.fullmatch(r'1[0-9]{10}', mobile) else '',
                        recipient=_text(row.get('collectPerson'))[:100],
                        delivered_at='' if _returned(row) else _date(row.get('operateEndTime')),
                        returned=_returned(row),
                        sender=_text(row.get('sendPerson'))[:100],
                        pay={'10': '寄付', '20': '到付', '30': '第三方', '寄方付': '寄付',
                             '收方付': '到付', '第三方付': '第三方', '寄付': '寄付', '到付': '到付'}.get(
                            str(row.get('payMode')), '待核实'))
        if sync_client is not None:
            item.update(sender=_text(row.get('sendPerson'))[:100], recipient=_text(row.get('collectPerson'))[:100],
                        channel={'10': '系统对接', '20': '非系统对接'}.get(str(row.get('waybillSource')), '未知'),
                        transport='有退回记录' if _returned(row) else (
                            '已签收' if _date(row.get('operateEndTime')) else '待核实'))
        rows.append(item)
    return dict(rows=rows, total=total, page=page, page_size=size, total_pages=pages, sandbox=client.env == 'sandbox')


def _returned(row):
    return str(row.get('returnFlag')) == '10' or bool(_text(row.get('ecWaybillNumber')))


def query_kye_tracking(bill):
    """历史超时后只展示单号严格匹配的轨迹，不推断签收或费用。"""
    return _tracking_only(_Client(), bill, '历史运单查询超时')


def _tracking_only(client, bill, reason):
    order = dict(waybill=bill, warnings=[reason + '，请人工核实签收和费用。'],
                 tracking=[], sandbox=client.env == 'sandbox')
    if client.flag:
        if _read_route(client, bill, order, set()):
            order['delivery_issue'] = '该单有退回记录，请到跨越核实后手工登记。'
            order['warnings'].append(order['delivery_issue'])
        order.pop('signed', None)
    else:
        order['warnings'].append('未配置 platformFlag，暂不能查询轨迹。')
    return order


def query_kye_shipment(bill, *, show_price, confirmed=False):
    client = _Client()
    warnings = []
    order = dict(waybill=bill, warnings=warnings, tracking=[], sandbox=client.env == 'sandbox')
    try:
        result = _object(client._call('open.api.openCommon.queryWaybillInfo',
                                      dict(waybillNumber=bill, page=1, pageSize=10)))
        if (str(result.get('rowTotal')) == '0' and str(result.get('pageTotal')) in ('0', '1')
                and result.get('esWaybills') == []):
            return _tracking_only(client, bill, '历史记录中未找到该单')
        if str(result.get('rowTotal')) != '1' or str(result.get('pageTotal')) != '1':
            raise KyeError('未查到唯一匹配的跨越运单')
        base = _match(result.get('esWaybills'), bill)
    except KyePermissionError as exc:
        warnings.append('历史运单' + str(exc))
        base = {}
    order.update(_contact_fields(base))
    for key, label in [('origin', '起点'), ('destination', '终点')]:
        if base and key not in order:
            warnings.append(label + '地址不完整，请手工核对。')
    stamp = _date(base.get('operateEndTime'))
    stamps = {stamp} if stamp else set()
    returned = _returned(base)
    if client.flag:
        returned = _read_route(client, bill, order, stamps) or returned
    else:
        warnings.append('未配置 platformFlag，暂不能查询轨迹' + ('及账单。' if show_price else '。'))
    if returned or len(stamps) > 1:
        order.pop('signed', None)
        order['delivery_issue'] = ('该单有退回记录' if returned else '签收时间不一致') + '，请到跨越核实后手工登记。'
        warnings.append(order['delivery_issue'])
        return order
    if stamps:
        order.update(signed='1', signed_at=stamps.pop())
    if show_price and base:
        order.update(_waybill_fees(base))
    if show_price and client.flag:
        if not (order.get('signed') or confirmed):
            warnings.append('尚未确认签收，实际运费待补。订单完成后请再次查单。')
        else:
            if confirmed and not order.get('signed'):
                order['manually_confirmed'] = True
            try:
                _freight(client, bill, order)
            except KyeTimeout:
                warnings.append('账单查询超时，请稍后单独查本票账单。')
            except KyeError as exc:
                warnings.append(str(exc))
    return order


def _waybill_route(client, bill):
    data = _object(client._call('open.api.openCommon.queryPublicRoute', dict(
        platformFlag=client.flag, waybillNumbers=[bill])))
    missing = data.get('notFindWaybillNumbers')
    if missing is not None and not isinstance(missing, list):
        raise KyeError('轨迹返回的未匹配单号格式异常，请稍后重查')
    if bill in (missing or []):
        raise KyeError('该运单没有轨迹')
    if str(data.get('resultCount', 1)) != '1':
        raise KyeError('该运单没有唯一匹配的轨迹')
    return _match(data.get('esWaybill'), bill)


def _read_route(client, bill, order, stamps):
    returned = False
    try:
        route = _waybill_route(client, bill)
        returned = _returned(route)
        if _date(route.get('receiveDate')):
            stamps.add(_date(route.get('receiveDate')))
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
                if _date(event.get('uploadDate')):
                    stamps.add(_date(event.get('uploadDate')))
        order['tracking'].sort(reverse=True)
    except KyeError as exc:
        order['warnings'].append('轨迹查询：' + str(exc))
    return returned


def query_kye_paper(bill):
    """只读回单专用路由。主运单退货单号及货物签收均不能作为回单签回依据。"""
    client = _Client()
    row = _match([client._call('open.api.openCommon.getReceiptAreaAndHandler',
                               dict(waybillNumber=bill))], bill)
    flag = str(row.get('receiptFlag'))
    if flag not in _RECEIPT_TYPES:
        raise KyeError('回单类型不明，请到跨越核对')
    status = '纸质原件，暂未查到回寄单号' if flag == '10' else _RECEIPT_TYPES[flag]
    result = dict(waybill=bill, sandbox=client.env == 'sandbox', number='', status=status,
                  events=[], signed_at='')
    number = _text(row.get('receiptWaybillNumber')).upper()
    if flag != '10' or not number:
        return result
    if not re.fullmatch(r'(?:KY)?[0-9]{6,30}', number) or number == bill:
        raise KyeError('回单返回单号异常，请到跨越核对')
    result.update(number=number, status='已生成回寄单号，暂无轨迹')
    events = row.get('exteriorRouteList')
    if events is None:
        return result
    if not isinstance(events, list):
        raise KyeError('回单路由格式异常')
    for event in events:
        event = _object(event)
        stamp = _date(event.get('uploadDate'))
        step = _text(event.get('routeStep'))[:80]
        if stamp and step:
            result['events'].append(stamp + ' ' + step)
            if str(event.get('id')) == '100':
                result['signed_at'] = max(result['signed_at'], stamp)
    result['events'].sort(reverse=True)
    if result['events']:
        result['status'] = '回寄件已签收' if result['signed_at'] else '回寄件尚未查到签收'
    return result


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
    # V1.1 由应用订阅选择。仅明确的照片和电子回单可归档。
    if images is None:
        images = []
    if not isinstance(images, list):
        raise KyeError('跨越回单格式异常')
    entries, files = [], []
    for item in images:
        file = _object(item)
        try:
            value = _receipt_file(file)
        except ValueError:
            continue
        kind = {'10': 'photo', '20': 'electronic'}.get(str(file.get('bizType')))
        if value and kind:
            entries.append(dict(kind=kind, value=value))
        if value and (kind or 'bizType' not in file):
            files.append(value)
    return dict(waybill=bill, sandbox=client.env == 'sandbox', files=files,
                entries=entries, skipped=len(images) - len(entries))
