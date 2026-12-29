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
HIDDEN = MONEY | {'支付方式', '订单类型', '是否保价'}
_ALLOWED = _REQUIRED | MONEY | set('发货城市 终点城市 订单备注 用车原由标签 用车原由描述 是否保价 支付方式 上级部门 部门 订单类型 订单服务类型'.split())
_PRIVATE = re.compile(
    r'(?:cookie|token|password|authorization|密码|验证码)\s*[:：=为]|验证码\s*\d{4,8}'
    r'|https?://\S*?[?&](?:[\w-]*signature|[\w-]*sign|sig|[\w-]*token)=', re.I)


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
            if any(_PRIVATE.search(v) for v in values):
                raise ValueError(f'第 {index} 行含登录资料或签名地址，请核对官方文件')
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


def _business_details(record):
    return {k: v for k, v in record.details.items() if k not in ('_hll_review', '_hll_price_review')}


def _plan(rows, existing):
    groups = defaultdict(list)
    for item in rows:
        groups[item['waybill']].append(item)
    for bill, group in groups.items():
        record = existing.get(bill)
        if record is not None:
            # 缺列保留，空单元格以文件为准进入核对。收货人由必填列解析，不能继承已删除的姓名。
            previous = _business_details(record)
            retained = {k: v for k, v in previous.items() if k != '收货人'}
            group = [dict(row, details=retained | row['details']) for row in group]
        item = group[0]
        if any(other != item for other in group):
            kind = 'conflict'
            item = dict(item, variants=group)  # 逐条展示，不取首行覆盖或判断整组的费用差异。
        elif record is None:
            kind = 'added' if item['status'] in KNOWN else 'unknown'
        elif item['status'] not in KNOWN:
            kind = 'conflict'
        else:
            kind = 'skipped' if previous == item['details'] else 'review'
        yield kind, record, item, len(group)


def _masked_contact(value):
    def _hide(match):
        digits = re.sub(r'\D', '', match.group())
        return digits[:3] + '****' + digits[-4:] if len(digits) >= 11 else '****'

    return re.sub(r'\+?\d[\d -]{4,}\d', _hide, value) if value else None


def _changes(old, item, price):
    """官方原文与结构化收货字段一并核对，完整电话只供经办人在预览中展开。"""
    before = _business_details(old)
    after = dict(item['details'])
    for label, name in [('起点', 'origin'), ('收货单位', 'recipient'),
                        ('收货地址', 'destination'), ('收货电话', 'phone')]:
        before[label], after[label] = getattr(old, name), item[name]
    changed = []
    for field in sorted(before.keys() | after.keys()):
        if (not price and field in HIDDEN) or (field in before and before[field] == after.get(field)):
            continue
        first = before.get(field, '未提供') or None
        last = after.get(field) or None
        if first and _PRIVATE.search(str(first)):
            first = '涉及敏感信息，已隐藏'
        if field in ('收货电话', '收货人信息'):
            changed.append(dict(field=field, before=_masked_contact(first), after=_masked_contact(last),
                                before_full=first, after_full=last))
        else:
            changed.append(dict(field=field, before=first, after=last))
    return changed


def _review(plan, price):
    entries = []
    for kind, old, item, count in plan:
        previous = old.details if old else {}
        details = item['details']
        variants = item.get('variants', [item])
        settlement = any(k in row['details'] and (k not in previous or previous[k] != row['details'][k])
                         for row in variants for k in HIDDEN)
        prior_fee = bool(previous.get('_hll_price_review'))
        restricted = not price and (settlement or prior_fee)
        changes = []
        if old and kind in ('review', 'conflict'):
            for position, row in enumerate(variants, 1):
                for change in _changes(old, row, price):
                    if len(variants) > 1:
                        change['position'] = position
                    changes.append(change)
        reason = {
            'added': '新增', 'skipped': '无变化', 'review': '请核对原值和导入值',
            'conflict': '文件内同号内容不一致或状态未知，整组待核对',
            'unknown': '新状态，仅保存原文并标记待核对',
        }[kind]
        risk = kind in ('unknown', 'conflict') or prior_fee
        prior_review = kind == 'skipped' and bool(previous.get('_hll_review'))
        if prior_review:
            reason = '本次与原值相同，仍有历史差异待核对。请先核对同步记录'
        if kind == 'review':
            warnings = []
            if previous.get('_hll_review'):
                warnings.append('仍有历史差异待核对，请先查同步记录')
            if old.status != item['status'] and (old.status in ('已完成', '已取消')
                                                 or item['status'] == '已取消' or old.status not in KNOWN):
                warnings.append('状态回退、取消或恢复')
            if old.finished and not item['finished']:
                warnings.append('完成时间消失')
            if settlement or prior_fee:
                warnings.append('费用或结算待核对')
            if previous.get('收货人信息') != details['收货人信息'] or old.recipient != item['recipient']:
                warnings.append('收货资料变更')
            if any(c['before'] and c['after'] is None for c in changes):
                warnings.append('原值将被清空')
            risk = bool(warnings)
            if warnings:
                reason = '、'.join(warnings) + '。文件时间不能证明数据较新'
        if restricted:
            reason += '。仅处理非价格信息，费用及结算待有权限人员核对'
        if Decimal(details['点位数']) > 1:
            reason += '。多点配送请按原文核对'
        selectable = kind == 'review' and bool(changes)
        can_keep = (old is not None and old.status in KNOWN and not restricted
                    and (selectable or (prior_review and price)))
        entries.append(dict(bill=item['waybill'], kind=kind, count=count, reason=reason, risk=risk,
                            selectable=selectable, can_keep=can_keep, restricted=restricted, changes=changes))
    return entries


def _history_records(stats, price):
    # 既有批次可能只有汇总。每次按当前价格权限过滤，不能沿用导入人的权限。
    return [dict(row, changes=[change for change in row['changes'] if price or change['field'] not in HIDDEN])
            for row in stats.get('records', [])]


def _write_snapshot(record, item, price, entry, now):
    from db import db
    from models import HllWaybill

    if record is None:
        record = HllWaybill(created=now)
        db.session.add(record)
    details = dict(item['details'])
    if not price:
        # 关价时连首次导入也不写入文件费用。已有快照逐项沿用原值，不能把空金额变成零。
        details = {k: v for k, v in details.items() if k not in HIDDEN}
        details.update({k: v for k, v in (record.details or {}).items() if k in HIDDEN})
    if entry['restricted'] or entry['kind'] == 'unknown':
        details['_hll_review'] = True
    if entry['restricted']:
        details['_hll_price_review'] = True
    for key, value in item.items():
        if key != 'details' and (price or key != 'paid'):
            setattr(record, key, value)
    record.details = details
    record.changed = now
    return record


def _apply_review(plan, entries, stats, selected, price, batch, now, *, kept=frozenset()):
    """同一写事务内只采用重算后可选的订单。批次与快照由调用方统一提交或回滚。"""
    eligible = {e['bill'] for e in entries if e['selectable']}
    keepable = {e['bill'] for e in entries if e['can_keep']}
    if selected & kept or not selected <= eligible or not kept <= keepable:
        raise ValueError('所选订单不在可核对范围或存在受限变更，请重新预览')
    records = []
    stats['partial'] = 0
    for (kind, record, item, _), entry in zip(plan, entries, strict=True):
        bill = item['waybill']
        if bill in kept:
            if kind == 'review':
                stats['skipped'] += 1
                stats['review'] -= 1
            record.details = _business_details(record)
            result = '保留原值'
        elif kind == 'conflict' or (kind == 'review' and bill not in selected):
            if record is not None:
                flags = dict(_hll_review=True)
                if entry['restricted'] or any(c['field'] in HIDDEN for c in entry['changes']):
                    flags['_hll_price_review'] = True
                record.details = dict(record.details, **flags)
            result = '异常待核对' if kind == 'conflict' else '跳过，保留原值待核对'
        else:
            if kind != 'skipped':
                record = _write_snapshot(record, item, price, entry, now)
            if kind == 'review':
                if entry['restricted']:
                    stats['partial'] += 1
                    result = '已更新非价格信息，结算待核对'
                else:
                    stats['updated'] += 1
                    stats['review'] -= 1
                    result = '已更新'
            elif kind == 'skipped':
                result = '无变化'
            elif entry['restricted']:
                if kind == 'added':
                    stats['partial'] += 1
                result = '已保存非价格信息，结算待核对'
            else:
                result = '已保存原文，待核对' if kind == 'unknown' else '已新增'
            record.batch_id = batch.id
            record.synced = now
        changes = [{k: c[k] for k in ('field', 'before', 'after', 'position') if k in c} for c in entry['changes']]
        records.append(dict(bill=bill, kind=kind, count=entry['count'], reason=entry['reason'],
                            result=result, changes=changes))
    batch.stats = dict(stats, records=records)
