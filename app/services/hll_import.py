"""货拉拉企业版同城发货单。官方模板实际范围可能误报为 A1。"""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO
import os
import re
import unicodedata
from zipfile import ZipFile

from openpyxl import load_workbook

LIMIT = 8 * 1024 * 1024
ACTIVE = ('运输中', '待确认回单', '已完成')
KNOWN = (*ACTIVE, '已取消', '待接单', '已接单')
_REQUIRED = set('订单状态 企业ID 企业名称 订单号 用车时间 完成时间 车型 起始路线 点位数 里程(公里) 收货人信息 车牌号 订单金额(元) 实付金额(元) 下单人(员工)'.split())
MONEY = set(('订单金额(元) 账期金额(元) 非账期金额(元) 优惠金额 政府补贴金额 礼品卡抵扣 额外费用 '
             '高速路桥费 停车费 搬运费 等候费 其他费用 加价 远途调车服务费 实付金额(元) '
             '可开票金额(元) 赠金消耗(元) 券抵扣额(元) 货物保障(元)').split())
_ALLOWED = _REQUIRED | MONEY | set('发货城市 终点城市 订单备注 用车原由标签 用车原由描述 是否保价 支付方式 上级部门 部门 订单类型 订单服务类型'.split())


def _scope():
    value = os.environ.get('WMS_HLL_ENTERPRISE_ID', '').strip()
    return value if re.fullmatch('[0-9]{1,32}', value) else ''


def _hll_selected(key):
    from models import HllWaybill as Bill

    if not key or not _scope():
        return None
    return Bill.query.filter_by(scope=_scope(), id=key).filter(Bill.status.in_(ACTIVE)).first()


def _number(value, digits=2):
    if not value or value == '-':
        return None
    try:
        n = Decimal(value)
        if not n.is_finite() or abs(n) >= 10 ** (12 - digits) or n != n.quantize(Decimal(1).scaleb(-digits)):
            raise ValueError('金额或里程超出范围或精度')
        return n
    except InvalidOperation:
        raise ValueError('金额或里程格式错误') from None


def _parse_row(raw, scope):
    if raw['企业ID'] != scope or not raw['企业名称']:
        raise ValueError('企业不匹配，请核对导出账号')
    status = raw['订单状态']
    if not status or len(status) > 40:
        raise ValueError('缺少有效订单状态')
    try:
        pickup = datetime.strptime(raw['用车时间'], '%Y-%m-%d %H:%M:%S')
        finished = datetime.strptime(raw['完成时间'], '%Y-%m-%d %H:%M:%S') if raw['完成时间'] not in ('', '-') else None
    except ValueError:
        raise ValueError('请核对用车时间和完成时间') from None
    if finished and finished < pickup:
        raise ValueError('完成时间早于用车时间')
    for key in MONEY.intersection(raw):
        value = _number(raw[key])
        raw[key] = None if value is None else format(value, '.2f')
    points = _number(raw['点位数'], 0)
    distance = _number(raw['里程(公里)'], 3)
    if points is None or points < 1 or (distance is not None and distance < 0):
        raise ValueError('请核对点位数和里程')
    # 单点样本格式为 起点 至 终点，地址\姓名\电话 或 地址\电话。多点保留原文。
    route = raw['起始路线'].split(' 至 ')
    contact = raw['收货人信息'].split('\\')
    origin = recipient = phone = destination = ''
    if points == 1:
        if len(route) == 2:
            origin, recipient = route
        if len(contact) in (2, 3) and re.fullmatch(r'[0-9+ -]{6,40}', contact[-1]):
            destination, phone = contact[0], contact[-1]
            if len(contact) == 3:
                raw['收货人'] = contact[1]
        elif len(contact) == 1:
            destination = contact[0]
    return dict(scope=scope, waybill=raw['订单号'], status=status, pickup=pickup, finished=finished,
                vehicle=raw['车型'], plate=raw['车牌号'], origin=origin, recipient=recipient,
                destination=destination, phone=phone, employee=raw['下单人(员工)'],
                distance=distance, paid=_number(raw['实付金额(元)']), details=raw)


def parse_hll_export(content, scope):
    if not content or len(content) > LIMIT:
        raise ValueError('请选择不超过 8 MiB 的官方 Excel 文件')
    book = None
    try:
        with ZipFile(BytesIO(content)) as archive:
            files = archive.infolist()
            if len(files) > 250 or sum(f.file_size for f in files) > 48 * 1024 ** 2:
                raise ValueError('文件过大，请分段导出')
            if any(f.filename.endswith('vbaProject.bin') for f in files):
                raise ValueError('不支持含宏的文件')
        book = load_workbook(BytesIO(content), read_only=True, data_only=False, keep_links=False)
        if book.sheetnames != ['订单导出']:
            raise ValueError('请使用货拉拉企业版官方订单导出原文件')
        sheet = book.active
        sheet.reset_dimensions()
        rows = iter(sheet.rows)
        headers = [unicodedata.normalize('NFKC', str(c.value or '').strip()) for c in next(rows)]
        headers = ['可开票金额(元)' if k == '可开票金额(元))' else k for k in headers]
        if (len(headers) != len(set(headers)) or not _REQUIRED.issubset(headers)
                or not set(headers).issubset(_ALLOWED)):
            raise ValueError('表头缺失、重复或模板变化，请核对官方发货单')
        result = []
        for index, cells in enumerate(rows, 2):
            if index > 10002 or len(cells) > len(headers):
                raise ValueError('行列超出限制，请核对模板并分段导出')
            if any(c.data_type in ('f', 'e') for c in cells):
                raise ValueError(f'第 {index} 行含公式或错误值')
            values = [str(c.value).strip() if c.value is not None else '' for c in cells]
            unique = set(values) - {''}
            if not unique or (index == 2 and len(unique) == 1 and next(iter(unique)).startswith('说明：')):
                continue
            if any(len(v) > 2000 for v in values):
                raise ValueError(f'第 {index} 行字段过长')
            raw = dict.fromkeys(headers, '')
            raw.update(zip(headers, values))
            if not re.fullmatch('[0-9]{19}', raw['订单号']) or cells[headers.index('订单号')].data_type != 's':
                raise ValueError(f'第 {index} 行订单号须为原始 19 位文本，不能使用数值或科学计数法')
            try:
                result.append(_parse_row(raw, scope))
            except ValueError as exc:
                raise ValueError(f'第 {index} 行：{exc}') from exc
        if not result:
            raise ValueError('没有可导入的订单')
        if len({r['details']['企业名称'] for r in result}) != 1:
            raise ValueError('请核对文件内的企业名称是否一致')
        return result
    except ValueError as exc:
        if not str(exc).isascii() and str(exc).startswith(('请', '表头', '第 ', '行列', '没有', '文件过大', '不支持')):
            raise
        raise ValueError('文件内容异常，请重新导出') from None
    except Exception as exc:
        raise ValueError('无法读取 Excel，请检查格式、加密和文件完整性') from exc
    finally:
        if book:
            book.close()


def _plan(rows, existing):
    groups = defaultdict(list)
    for item in rows:
        groups[item['waybill']].append(item)
    for bill, group in groups.items():
        record, item = existing.get(bill), group[0]
        if item['status'] not in KNOWN and record is None and all(other == item for other in group):
            yield 'unknown', record, item, len(group)
        elif any(other != item for other in group) or item['status'] not in KNOWN:
            yield 'conflict', record, item, len(group)
        else:
            kind = 'added' if record is None else 'skipped' if record.details == item['details'] else 'review'
            yield kind, record, item, len(group)
