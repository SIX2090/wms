"""货拉拉文件预览、确认导入和企业运单查询。"""
import hashlib
import hmac
import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from io import BytesIO
from time import monotonic

from flask import abort, current_app, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from itsdangerous import BadSignature, URLSafeTimedSerializer
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import selectinload

from core.audit import log_operation
from core.settings import _shipment_freight_enabled
from db import db
from models import HllImport, HllWaybill as Bill, SalesShipment
from services.hll_auto_schedule import (
    has_unresolved_unknown, load_auto_state, resolve_covered_unknown_batches, save_auto_state,
    _pickup_matches, _forget_saved,
)
from services.hll_import import (
    ACTIVE, KNOWN, LIMIT, HIDDEN, _apply_review, _history_records, _plan, _review, _scope, parse_hll_export,
)
from services.hll_link import _hll_number, _hll_selection, _hll_shipments, _hll_version
from services.runtime_status import external_operations_paused
from utils import require_role

_WRITERS = ('warehouse', 'admin', 'sales')
_EVENTS = {
    'login_cancel': '已取消登录',
    'login_network': '无法连接货拉拉，请检查网络和登录状态',
    'workbench_error': '工作台通信异常，请重新打开工作台',
    'query_cancelled': '已取消查询，未创建官网导出任务',
    'login_expired': '登录已失效，请重新登录',
    'company_mismatch': '企业身份不符，请核对登录企业',
    'query_failed': '查询失败，请核对企业和日期范围',
    'export_failed': '导出失败，请先核对导出记录',
    'export_unknown': '导出已提交或可能已提交，结果未知，请核对导出记录，勿重复提交',
    'owner_unknown': '无法确认任务归属，请本人核对导出记录',
    'download_failed': '下载失败，请核对导出记录后手工导入',
    'download_timeout': '下载超时，请核对导出记录后手工导入',
    'file_invalid': '文件不完整或格式不符，请核对导出记录',
    'network': '网络中断，结果未知，请核对导出记录和同步记录',
    'cancelled': '已取消操作，如已导出请核对导出记录',
    'account_changed': '制造业务系统账号已变化，请重新打开页面并核对导出记录',
}


class _Upload(BaseModel):
    model_config = ConfigDict(extra='forbid')
    token: str = Field('', max_length=1024)
    confirm_changes: str = Field('0', pattern='^[01]$')
    selected: str = Field('', max_length=210000)
    kept: str = Field('', max_length=210000)
    profile: str = Field('', max_length=64)
    expected: str = Field('', max_length=220000)
    completed: str | None = Field(None, max_length=350000)
    start: date | None = None
    end: date | None = None


class _Event(BaseModel):
    model_config = ConfigDict(extra='forbid')
    profile: str = Field(max_length=64)
    scope: str = Field(max_length=32)
    code: str = Field(max_length=32)
    start: date | None = None
    end: date | None = None


class _ResolveBatch(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    reason: str = Field(min_length=4, max_length=200)


def _profile():
    return hmac.digest(current_app.secret_key.encode(), f'shipment:{current_user.id}'.encode(), 'sha256').hex()


def _prepare(rows, scope, content, form, price, *, classify=False, portal_orders=None):
    numbers = sorted({r['waybill'] for r in rows})
    existing = {}
    for i in range(0, len(numbers), 400):
        existing.update((r.waybill, r) for r in Bill.query.filter_by(scope=scope).filter(
            Bill.waybill.in_(numbers[i:i+400])).all())
    dates = [r['pickup'].date() for r in rows]
    source = '文件导入'
    browser = form.completed is not None
    if browser or form.expected or form.start or form.end:
        if (not form.profile or not form.start or not form.end or min(dates) < form.start
                or max(dates) > form.end or sorted(form.expected.split(',')) != numbers
                or len(numbers) != len(rows)):
            raise ValueError('导出文件与所选日期、列表单号或数量不符，请人工核对')
        source = '工作台同步'
    if browser:
        if not price or form.selected or form.kept or form.confirm_changes != '0':
            raise ValueError('浏览器同步只允许核对实付和新增无冲突订单')
        # Validate the entire export above before excluding any rows.
        source = '浏览器同步'
        if portal_orders:
            if set(portal_orders.keys()) != set(numbers):
                raise ValueError('官网与文件的订单集合不一致，请核对')
            for r in rows:
                exp_status, _exp_cents, exp_pickup = portal_orders[r['waybill']]
                if r['status'] != exp_status or not _pickup_matches(r['pickup'], exp_pickup):
                    raise ValueError('官网与文件的订单状态或用车时间不一致，请核对')
        completed_rows = [r for r in rows if r['status'] == '已完成']
        if form.completed:
            if not completed_rows or any(r['paid'] is None or r['paid'] < 0 for r in completed_rows):
                raise ValueError('已完成订单没有可核对的实付金额')
            paid = sorted(f"{r['waybill']}:{int(r['paid'] * 100)}" for r in completed_rows)
            if paid != sorted(form.completed.split(',')):
                raise ValueError('官网与文件的已完成单号或实付不一致，请核对')
        elif completed_rows:
            raise ValueError('官网与文件的已完成单号或实付不一致，请核对')
        # 分类模式同时保留已存在旧单的状态变化（如已完成->已取消），仅对未保存单过滤非已完成行
        rows = [r for r in rows if r['status'] == '已完成' or (classify and r['waybill'] in existing)]
    digest = hashlib.sha256(content).hexdigest()
    version = [(k, _hll_version(existing[k]), existing[k].details.get('_hll_review'),
                existing[k].details.get('_hll_price_review')) for k in numbers if k in existing]
    signature = hashlib.sha256(json.dumps([current_user.id, scope, digest, source, price, version,
                                           form.start, form.end], sort_keys=True, default=str).encode()).hexdigest()
    stats = dict(total=len(rows), added=0, skipped=0, updated=0, review=0, errors=0,
                 start=str(form.start or min(dates)), end=str(form.end or max(dates)))
    plan = list(_plan(rows, existing))
    entries = _review(plan, price)
    if browser:
        if not classify and any(d['kind'] not in ('added', 'skipped') or d['can_keep'] or d['restricted'] for d in entries):
            raise ValueError('已有订单有差异，请单独核对。本次未导入，不要重新导出')
        stats.update(excluded=len(numbers)-len(rows),
                     paid_cents=sum(int(r['paid'] * 100) for r in rows if r['status'] == '已完成' and r['paid'] is not None))
    for (kind, _, _, count), entry in zip(plan, entries, strict=True):
        if kind == 'conflict':
            stats['review'] += count
        else:
            stats['skipped'] += count - 1
            if kind == 'unknown' or (kind == 'added' and entry['restricted']):
                kind = 'review'
            stats[kind] += 1
    return plan, stats, signature, entries, source


def _safe_auto_selected(plan, entries, scope):
    """HLL-06：筛选允许自动推进更新的安全订单（未完成->已完成，且无已有金额/收货/车牌/关联冲突）。"""
    progressable = {'待接单', '已接单', '运输中', '待确认回单'}
    guarded_fields = {'收货人信息', '收货单位', '收货地址', '收货电话', '车牌号', '企业ID', '用车时间', '起点'}
    candidates = []
    for (kind, old, item, _), entry in zip(plan, entries, strict=True):
        if (kind == 'review' and entry['selectable'] and not entry['restricted']
                and old is not None and old.status in progressable and item['status'] == '已完成'
                and (old.paid is None or old.paid == item['paid'])
                and not old.details.get('_hll_review') and not old.details.get('_hll_price_review')
                and not any(c['field'] in guarded_fields for c in entry['changes'])):
            candidates.append((item['waybill'], item))
    if not candidates:
        return set()
    nums = [n for n, _ in candidates]
    linked = {}
    for s in _hll_shipments().filter(_hll_number().in_(nums)).all():
        linked.setdefault(s.waybill.strip().upper(), []).append(s)
    selected = set()
    for num, item in candidates:
        trips = linked.get(num, [])
        if any(t.hll_scope != scope or (t.freight is not None and t.freight != item['paid']) for t in trips):
            continue
        selected.add(num)
    return selected


def _active_batch(scope):
    state = current_app.extensions.get('hll_relay') or {}
    if state.get('scope') == scope:
        return (state.get('task') or {}).get('batch')
    return None


def _save(plan, entries, stats, source, scope, form, price, started, batch=None, *,
          auto_selected=None, imported_ids=None):
    selected = set(auto_selected) if auto_selected is not None else (
        set(form.selected.split(',')) if form.selected else set())
    kept = set(form.kept.split(',')) if form.kept else set()
    if form.confirm_changes == '1':
        if not price:
            abort(403)
        if selected or kept:
            raise ValueError('请勿混用批量确认与逐单确认')
        selected = {entry['bill'] for entry in entries if entry['selectable']}
    now = datetime.now()
    if batch is None:
        batch = HllImport(scope=scope, source=source, operator_id=current_user.id, created=now, stats={})
        db.session.add(batch)
        db.session.flush()
    _apply_review(plan, entries, stats, selected, price, batch, now, kept=kept)
    db.session.flush()
    stats['ms'] = int((monotonic()-started)*1000)
    outcome = '同步成功'
    if stats['review']:
        outcome = '部分完成' if stats['added'] or stats['updated'] or stats.get('partial') else '待核对'
    batch.stats = dict(batch.stats, ms=stats['ms'], outcome=outcome)
    if outcome in ('同步成功', '部分完成'):
        _forget_saved(scope, {row['waybill'] for kind, _, row, _ in plan
                              if row['status'] == '已完成' and (kind in ('added', 'skipped')
                                                            or row['waybill'] in selected)})
        resolve_covered_unknown_batches(
            scope, stats.get('start', ''), stats.get('end', ''),
            actor_name=current_user.username, reason=f'已被批次 #{batch.id}（{source}）完整核对覆盖',
            by_batch_id=batch.id, imported_ids=imported_ids, active_id=_active_batch(scope),
        )
    db.session.commit()
    return dict(stats, outcome=outcome, batch=batch.id)


def _bill_detail(key):
    # 旧版 SQLite JSON 路径不能稳定匹配转义的中文键。逐单比较解码后的键，
    # 用标量子查询避免展开明细导致分页、金额和待核对统计重复。
    if db.session.get_bind().dialect.name != 'sqlite':
        return Bill.details[key].as_string()
    fields = db.func.json_each(Bill.details).table_valued('key', 'value')
    return db.select(fields.c.value).where(fields.c.key == key).correlate(Bill).scalar_subquery()


def _filters(query):
    params = request.args
    for field, start, end in [(Bill.pickup, 'start', 'end'), (Bill.finished, 'done_start', 'done_end')]:
        try:
            if params.get(start):
                query = query.filter(field >= datetime.fromisoformat(date.fromisoformat(params[start]).isoformat()))
            if params.get(end):
                query = query.filter(field < datetime.combine(date.fromisoformat(params[end])+timedelta(days=1),
                                                              datetime.min.time()))
        except (ValueError, OverflowError):
            abort(400, '请核对日期')
    term = params.get('q', '').strip()
    if term:
        query = query.filter(db.or_(*(col.icontains(term, autoescape=True) for col in (
            Bill.waybill, Bill.recipient, Bill.destination, Bill.phone, Bill.employee, Bill.plate,
            Bill.vehicle, _bill_detail('收货人信息'), _bill_detail('起始路线')))))
    if params.get('status'):
        query = query.filter(Bill.status == params['status'])
    return query


def _shipment_summary(scope):
    number = _hll_number()
    # 先按单号归并，避免多条历史发货把平台行、里程和实付放大。
    return _hll_shipments().with_entities(
        number.label('number'), db.func.count(SalesShipment.id).label('total'),
        db.func.count(db.case((SalesShipment.hll_scope == scope, 1))).label('matched'),
        db.func.max(db.case((SalesShipment.hll_scope == scope, SalesShipment.freight))).label('freight'),
    ).group_by(number).subquery()


def _matching_bills(scope, price):
    summary = _shipment_summary(scope)
    matched = summary.c.matched > 0
    valid = Bill.status.in_(ACTIVE)
    multi = db.cast(_bill_detail('点位数'), db.Float) > 1
    pending = db.or_(Bill.status.notin_(KNOWN), multi, Bill.details['_hll_review'].as_boolean().is_(True),
                     summary.c.total > 1, summary.c.matched == 0, db.and_(matched, ~valid))
    if price:
        pending = db.or_(pending, db.and_(matched, Bill.paid.is_distinct_from(summary.c.freight)))
    query = _filters(Bill.query.outerjoin(summary, summary.c.number == Bill.waybill).filter(Bill.scope == scope))
    link = request.args.get('linked')
    filters = {'yes': matched, 'no': summary.c.number.is_(None), 'review': pending,
               'duplicate': summary.c.total > 1, 'unfinished': Bill.status.in_(['待接单', '已接单', '运输中', '待确认回单'])}
    if link in filters:
        query = query.filter(filters[link])
    return query, summary, pending, valid


def _sorted_bills(query):
    sort = {'old': Bill.pickup.asc(), 'done': Bill.finished.desc(), 'distance': Bill.distance.desc()}
    return query.order_by(sort.get(request.args.get('sort'), Bill.pickup.desc()), Bill.id.desc())


def _bill_shipments(scope, numbers):
    linked, totals = defaultdict(list), defaultdict(int)
    for shipment in _hll_shipments().options(selectinload(SalesShipment.notes)).filter(
            _hll_number().in_(numbers)).order_by(SalesShipment.id):
        number = shipment.waybill.strip().upper()
        totals[number] += 1
        if shipment.hll_scope == scope:
            linked[number].append(shipment)
    return linked, totals


def _list_data(scope, price):
    query, summary, pending, valid = _matching_bills(scope, price)
    sums = query.with_entities(
        db.func.count(db.case((valid, 1))), db.func.count(db.case((Bill.status == '已取消', 1))),
        db.func.count(db.case((summary.c.number.is_(None), 1))),
        db.func.sum(db.case((valid, Bill.distance))),
        db.func.sum(db.case((Bill.status.in_(['已完成', '待确认回单']), Bill.paid))) if price else db.literal(None),
        db.func.count(db.case((pending, 1))),
    ).one()
    page = _sorted_bills(query).paginate(
        page=max(1, request.args.get('page', 1, type=int)), per_page=30, error_out=False)
    linked, totals = _bill_shipments(scope, [r.waybill for r in page.items])
    return dict(page=page, sums=sums, linked=linked, totals=totals)


_BILL_FILTERS = ('q', 'status', 'linked', 'start', 'end', 'done_start', 'done_end')


def _valid_filters(*, exporting=False):
    args = request.args
    allowed = _BILL_FILTERS + ('mode', 'scope', 'sort') if exporting else _BILL_FILTERS
    return (all(k in allowed and len(args.getlist(k)) == 1 for k in args if not (exporting and k == 'number'))
            and args.get('linked', '') in ('', 'yes', 'no', 'review', 'duplicate', 'unfinished'))


def _valid_numbers(numbers):
    return (0 < len(numbers) <= 30 and len(set(numbers)) == len(numbers)
            and all(len(n) == 19 and n.isascii() and n.isdigit() for n in numbers))


def _export_bills(scope, price):
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.utils import get_column_letter

    args = request.args
    mode, numbers = args.get('mode'), args.getlist('number')
    if (not _valid_filters(exporting=True) or mode not in ('selected', 'filtered')
            or (mode == 'selected' and not _valid_numbers(numbers)) or (mode == 'filtered' and numbers)):
        abort(400, '请核对导出范围或重新勾选运单')
    query, _, pending, _ = _matching_bills(scope, price)
    query = _sorted_bills(query).add_columns(pending)
    if mode == 'selected':
        rows = query.filter(Bill.waybill.in_(numbers)).all()
        if len(rows) != len(numbers):
            abort(409, '勾选的运单已变化，请刷新后重新勾选')
        batches = [rows]
    else:
        # 与列表共用查询，不套用页面上限。每批一次性读取发货登记和送货单。
        batches = db.session.execute(query.statement.execution_options(yield_per=200)).partitions(200)

    book = Workbook(write_only=True)
    sheet = book.create_sheet('货拉拉已保存运单')
    sheet.freeze_panes = 'C2'
    columns = [('用车时间', 22), ('订单号', 24), ('订单状态', 14), ('完成时间', 22), ('收货单位', 26),
               ('收货地址', 36), ('车型', 12), ('车牌号', 14), ('里程（公里）', 16)]
    if price:
        columns.append(('实付运费（元）', 18))
    columns.extend([('下单员工', 14), ('关联送货单', 30), ('待核对', 12), ('起始路线', 38),
                    ('收货人信息', 40), ('最近同步', 22)])
    for index, (_, width) in enumerate(columns, 1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.append([title for title, _ in columns])
    for batch in batches:
        linked, totals = _bill_shipments(scope, [bill.waybill for bill, _ in batch])
        for bill, review in batch:
            trips = linked[bill.waybill]
            notes = [n.number for trip in trips for n in trip.notes]
            if totals[bill.waybill] > len(trips):
                notes.append('同号发货企业归属待核对')
            values = [bill.pickup, bill.waybill, bill.status, bill.finished, bill.recipient, bill.destination,
                      bill.vehicle, bill.plate, bill.distance]
            if price:
                values.append(bill.paid)
            values.extend([bill.employee, '、'.join(notes) or ('已关联' if trips else '未关联'),
                           '是' if review else '否', bill.details.get('起始路线'), bill.details.get('收货人信息'),
                           bill.synced])
            cells = []
            for (title, _), value in zip(columns, values, strict=True):
                cell = WriteOnlyCell(sheet, value=value)
                if isinstance(value, str):
                    # 订单号保持 19 位文本，外部导入的文本不能被 Excel 当成公式。
                    cell.data_type = 's'
                elif title == '里程（公里）':
                    cell.number_format = '0.000'
                elif title == '实付运费（元）':
                    cell.number_format = '0.00'
                cells.append(cell)
            sheet.append(cells)
    output = BytesIO()
    book.save(output)
    output.seek(0)
    response = send_file(output, as_attachment=True, download_name=f'货拉拉已保存运单_{datetime.now():%Y%m%d_%H%M%S}.xlsx',
                         mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response.headers['Cache-Control'] = 'private, no-store'
    return response


class _DeleteBills(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    scope: str = Field(min_length=1, max_length=32)
    profile: str = Field(min_length=1, max_length=64)
    mode: str = Field(pattern='^(selected|filtered)$')
    numbers: list[str] = Field(max_length=30)
    token: str = Field('', max_length=512)


def _delete_plan(form):
    args = request.args
    if not _valid_filters():
        raise ValueError('请重新查询后再删除')
    query, summary, _, _ = _matching_bills(form.scope, _shipment_freight_enabled())
    if form.mode == 'selected':
        if not _valid_numbers(form.numbers):
            raise ValueError('请勾选本页要删除的运单')
        query = query.filter(Bill.waybill.in_(form.numbers))
    elif form.numbers or not any(v.strip() for v in args.values()):
        raise ValueError('请先设置筛选条件并查询，不能直接删除全部运单')

    # 与列表共用未分页查询。确认时在写锁内重新核对完整集合，包括不允许删除的行。
    digest = hashlib.sha256()
    digest.update(json.dumps([current_user.id, form.scope, form.mode, sorted(args.items())]).encode())
    eligible = []
    protected = 0
    for row in query.with_entities(*Bill.__table__.columns, summary.c.total).order_by(Bill.id).yield_per(200):
        digest.update(json.dumps(tuple(row), default=str, sort_keys=True).encode())
        if row.total:
            protected += 1
        else:
            eligible.append((row.id, row.waybill))
    if form.mode == 'selected' and len(eligible) != len(form.numbers):
        raise BadSignature('missing or linked')
    return eligible, protected, digest.hexdigest()


def _delete_bills(form):
    signer = URLSafeTimedSerializer(current_app.secret_key, salt='hll-delete')
    if form.token:
        signature = signer.loads(form.token, max_age=300)
        db.session.execute(db.update(Bill).where(db.false()).values(scope=form.scope))
    eligible, protected, digest = _delete_plan(form)
    if not form.token:
        return dict(count=len(eligible), protected=protected, sample=[n for _, n in eligible[:5]],
                    token=signer.dumps(digest) if eligible else '')
    if not eligible or signature != digest or form.scope != _scope():
        raise BadSignature('changed')
    numbers = [n for _, n in eligible]
    for offset in range(0, len(eligible), 400):
        ids = [key for key, _ in eligible[offset:offset+400]]
        count = Bill.query.filter(Bill.scope == form.scope, Bill.id.in_(ids)).delete(synchronize_session=False)
        if count != len(ids):
            raise BadSignature('changed')
    log_operation('删除货拉拉企业运单', f'企业 {form.scope}，共 {len(numbers)} 单：' + '、'.join(numbers),
                  'hll_waybill', commit=False)
    db.session.commit()
    return dict(deleted=len(numbers))


def _record_issue(scope, source, form, started, reason, status=400, code=''):
    cancelled = code in ('login_cancel', 'query_cancelled', 'cancelled')
    outcome = '已取消' if cancelled else '同步失败'
    if code in ('export_unknown', 'network'):
        outcome = '结果未知'
    elif code == 'owner_unknown':
        outcome = '待核对'
    elif code == 'login_network':
        outcome = '登录失败'
    elif code == 'workbench_error':
        outcome = '工作台异常'
    failure = dict(total=0, added=0, updated=0, skipped=0, errors=0 if cancelled else 1, review=0,
                   start=str(form.start or '—'), end=str(form.end or '—'), outcome=outcome,
                   ms=int((monotonic()-started)*1000), error=reason)
    try:
        db.session.add(HllImport(scope=scope, source=source, operator_id=current_user.id,
                                 created=datetime.now(), stats=failure))
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        return jsonify(status='error', msg='同步记录未能保存，请先核对导出记录和运单，勿重复提交'), 503
    if status == 200:
        return jsonify(status='success', data=dict(outcome=outcome))
    return jsonify(status='error', msg=reason), status


class _DeleteBatch(BaseModel):
    model_config = ConfigDict(extra='forbid')
    batch_id: int = Field(gt=0, le=2**63-1)
    scope: str = Field(min_length=1, max_length=32)
    profile: str = Field(min_length=1, max_length=64)
    page: int = Field(1, ge=1)


def _visible_batches(scope):
    return HllImport.query.filter(HllImport.scope == scope, HllImport.stats['deleted'].as_boolean().is_not(True))


def _awaiting_relay(source, stats):
    # 接单端可能仍在回传，未决记录也用于防止同一日期重复向官网发起导出。
    return source == '浏览器同步' and stats.get('outcome') == '结果未知'


def _history_page(scope):
    # 只展开小批次。大批次按需读取并逐页显示，避免一次载入三十批明细。
    records = db.func.json_array_length(HllImport.stats, '$.records')
    small = db.case((records > 50, db.func.json_remove(HllImport.stats, '$.records')),
                    else_=HllImport.stats)
    from models import User
    page = _visible_batches(scope).join(HllImport.operator).with_entities(
        HllImport.id, HllImport.created, HllImport.source, User.username, records.label('size'),
        db.cast(small, db.Text).label('summary')).order_by(HllImport.id.desc()).paginate(
            page=max(1, request.args.get('page', 1, type=int)), per_page=30, error_out=False)
    price = _shipment_freight_enabled()
    batches = []
    for batch in page.items:
        stats = json.loads(batch.summary)
        start = 0
        if batch.size and batch.size > 50 and request.args.get('batch', type=int) == batch.id:
            offset = request.args.get('offset', 0, type=int)
            if offset < 0 or offset >= batch.size or offset % 50:
                abort(400, '请核对明细页码')
            start = offset
            detail = _visible_batches(scope).filter(HllImport.id == batch.id).first()
            if detail is None:
                continue
            stats['records'] = detail.stats['records'][start:start+50]
        batches.append((batch, stats, _history_records(stats, price), start))
    return render_template('hll_history.html', page=page, batches=batches, scope=scope,
                           can_delete=current_user.role == 'admin' and bool(scope), profile=_profile(),
                           awaiting_relay=_awaiting_relay)


def register_hll_routes(app):
    @app.route('/sales/shipments/hll')
    @login_required
    @require_role('sales', 'warehouse', 'finance')
    def hll_enterprise():
        scope, price = _scope(), _shipment_freight_enabled()
        can_write = current_user.role in _WRITERS
        if not can_write and current_user.role != 'finance':
            abort(403)
        filters = {key: request.args[key] for key in _BILL_FILTERS if request.args.get(key, '').strip()}
        today = date.today()
        latest = db.session.query(db.func.max(Bill.synced)).filter(Bill.scope == scope).scalar()
        response = app.make_response(render_template('hll_enterprise.html', **_list_data(scope, price),
            can_delete=current_user.role == 'admin' and bool(scope), filters=filters,
            can_write=can_write, active=ACTIVE, known=KNOWN, money=HIDDEN, price=price, scope=scope, today=today,
            start=today-timedelta(days=29), profile=_profile() if can_write else '', paused=external_operations_paused(),
            statuses=[r[0] for r in db.session.query(Bill.status).filter_by(scope=scope).distinct()],
            latest=latest, params=request.args.to_dict()))
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.route('/sales/shipments/hll/export')
    @login_required
    @require_role('sales', 'warehouse', 'finance')
    def hll_export():
        scope = _scope()
        if not scope or request.args.get('scope') != scope or current_user.role not in (*_WRITERS, 'finance'):
            abort(403)
        return _export_bills(scope, _shipment_freight_enabled())

    @app.route('/sales/shipments/hll/delete', methods=['POST'])
    @login_required
    @require_role('admin')
    def hll_delete():
        from pydantic import ValidationError
        try:
            form = _DeleteBills.model_validate(request.get_json(silent=True))
            if current_user.role != 'admin' or form.scope != _scope() or form.profile != _profile():
                abort(403)
            return jsonify(status='success', data=_delete_bills(form))
        except BadSignature:
            db.session.rollback()
            return jsonify(status='error', msg='运单已变化、已登记发货或确认已过期，请重新查询'), 409
        except ValidationError:
            db.session.rollback()
            return jsonify(status='error', msg='请核对删除参数'), 400
        except ValueError as exc:
            db.session.rollback()
            return jsonify(status='error', msg=str(exc)), 400
        except SQLAlchemyError:
            db.session.rollback()
            return jsonify(status='error', msg='暂时无法删除，请重新查询后核对'), 503

    @app.route('/sales/shipments/hll/session')
    @login_required
    @require_role('warehouse', 'sales')
    def hll_session():
        if current_user.role not in _WRITERS:
            abort(403)
        scope = _scope()
        browser_profile = hmac.digest(current_app.secret_key.encode(),
                                      f'hll:{current_user.id}:{scope}'.encode(), 'sha256').hex()
        response = jsonify(status='success', data=dict(profile=_profile(), scope=scope, browserProfile=browser_profile,
                                                       price=_shipment_freight_enabled(),
                                                       paused=external_operations_paused(), browserSync=1))
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.route('/sales/shipments/hll/relay', methods=['POST'])
    @login_required
    @require_role('warehouse', 'sales')
    def hll_relay():
        from pydantic import ValidationError
        from services.hll_relay import RelayForm, relay_step
        try:
            form = RelayForm.model_validate(request.form.to_dict())
        except ValidationError:
            return jsonify(status='error', msg='请检查日期和同步请求'), 400
        scope = _scope()
        if (current_user.role not in _WRITERS or not scope or scope != form.scope or form.profile != _profile()
                or not _shipment_freight_enabled() or external_operations_paused()):
            abort(403)

        def _mark_batch_rejected(batch_id, outcome, reason):
            db.session.rollback()
            item = HllImport.query.filter_by(id=batch_id, scope=scope, source='浏览器同步').first()
            if item and item.stats.get('outcome') == '结果未知':
                item.stats = dict(item.stats, outcome=outcome, error=reason, errors=1)
                db.session.commit()

        def _finish(job):
            db.session.execute(db.update(HllImport).where(db.false()).values(scope=scope))
            batch = HllImport.query.filter_by(id=job['batch'], scope=scope, operator_id=current_user.id,
                                              source='浏览器同步').one()
            if (batch.stats.get('outcome') != '结果未知' or not _shipment_freight_enabled()
                    or external_operations_paused() or scope != _scope()):
                abort(409)
            checked = _Upload(profile=form.profile, start=job['start'], end=job['end'],
                              expected=job['expected'], completed=job['completed'])
            try:
                rows = parse_hll_export(job['content'], scope)
                all_ids = {r['waybill'] for r in rows}
                plan, stats, _, entries, source = _prepare(
                    rows, scope, job['content'], checked, True,
                    classify=True, portal_orders=job.get('orders') or None,
                )
            except ValueError as exc:
                _mark_batch_rejected(job['batch'], '同步失败', str(exc))
                raise
            auto_sel = _safe_auto_selected(plan, entries, scope)
            if stats['added'] == 0 and not auto_sel and stats['review'] > 0:
                _mark_batch_rejected(job['batch'], '待核对', '已有订单有差异，请单独核对。本次未导入，不要重新导出')
                raise ValueError('已有订单有差异，请单独核对。本次未导入，不要重新导出')
            try:
                return _save(plan, entries, stats, source, scope, checked, True, job['started'], batch,
                             auto_selected=auto_sel, imported_ids=all_ids)
            except ValueError:
                _mark_batch_rejected(job['batch'], '同步失败', '入库校验失败，已回滚，请核对原导出文件')
                raise
            except SQLAlchemyError:
                # 不把 SQL、参数和异常正文写入业务记录。
                _mark_batch_rejected(job['batch'], '同步失败', '入库发生异常，请核对原导出文件，勿重复导出')
                raise
            except Exception:
                _mark_batch_rejected(job['batch'], '同步失败', '入库发生异常，请核对原导出文件，勿重复导出')
                abort(503, description='入库发生异常，请核对原导出文件，勿重复导出')

        try:
            return jsonify(status='success', data=relay_step(form, _finish))
        except ValueError as exc:
            db.session.rollback()
            return jsonify(status='error', msg=str(exc)), 409
        except SQLAlchemyError:
            db.session.rollback()
            return jsonify(status='error', msg='无法确认同步结果，请核对同步记录，勿重复提交'), 503

    @app.route('/sales/shipments/hll/selection')
    @login_required
    @require_role('warehouse', 'sales')
    def hll_selection():
        if current_user.role not in _WRITERS:
            abort(403)
        try:
            result = _hll_selection(request.args.get('waybill', ''))
        except ValueError as exc:
            return jsonify(status='error', msg=str(exc)), 409
        response = jsonify(status='success', data=dict(profile=_profile(), **result))
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.route('/sales/shipments/hll/history')
    @login_required
    @require_role('warehouse', 'sales')
    def hll_history():
        if current_user.role not in _WRITERS:
            abort(403)
        response = app.make_response(_history_page(_scope()))
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.route('/sales/shipments/hll/history/delete', methods=['POST'])
    @login_required
    @require_role('admin')
    def hll_history_delete():
        from pydantic import ValidationError
        data = request.form.to_dict()
        data.pop('csrf_token', None)
        try:
            form = _DeleteBatch.model_validate(data)
        except ValidationError:
            abort(400, '请核对同步批次')
        if current_user.role != 'admin' or form.scope != _scope() or form.profile != _profile():
            abort(403)
        try:
            db.session.execute(db.update(HllImport).where(db.false()).values(scope=form.scope))
            history = _visible_batches(form.scope)
            batch = history.filter(HllImport.id == form.batch_id).first()
            if not batch or _awaiting_relay(batch.source, batch.stats):
                db.session.rollback()
                abort(409, '批次已删除或仍在等待官网回传，请刷新同步记录')
            # 运单的 batch_id 不可为空。清除核对明细和汇总，只保留外键及同步状态所需的结果。
            batch.stats = dict(deleted=True, outcome=batch.stats.get('outcome'))
            log_operation('删除货拉拉同步批次', f'企业 {form.scope}，批次 #{batch.id}，{batch.source}',
                          'hll_import', batch.id, commit=False)
            db.session.flush()
            page = min(form.page, max(1, (history.count()+29)//30))
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            abort(503, '暂时无法删除，请刷新同步记录后重试')
        flash(f'已删除同步批次 #{form.batch_id} 和核对明细，已保存运单及送货单关联均已保留。', 'success')
        return redirect(url_for('hll_history', page=page))

    @app.route('/sales/shipments/hll/history/<int:batch_id>/resolve', methods=['POST'])
    @login_required
    @require_role('admin')
    def hll_resolve_batch(batch_id):
        from pydantic import ValidationError
        if current_user.role != 'admin':
            abort(403)
        scope = _scope()
        if not scope:
            return jsonify(status='error', msg='尚未配置货拉拉企业 ID'), 400
        try:
            form = _ResolveBatch.model_validate(request.get_json(silent=True))
        except ValidationError:
            return jsonify(status='error', msg='请填写至少 4 字的核对解除说明'), 400
        reason = form.reason.strip()
        if len(reason) < 4:
            return jsonify(status='error', msg='请填写至少 4 字的核对解除说明'), 400
        db.session.execute(db.update(HllImport).where(db.false()).values(scope=scope))
        batch = HllImport.query.filter_by(id=batch_id, scope=scope).first()
        if _active_batch(scope) == batch_id:
            return jsonify(status='error', msg='批次尚在同步，不能提前解除'), 409
        if (not batch or batch.source != '浏览器同步' or batch.stats.get('deleted')
                or batch.stats.get('outcome') not in ('结果未知', '待核对', '同步失败')):
            return jsonify(status='error', msg='仅可解除本企业待核对的浏览器同步批次'), 409
        updated = dict(batch.stats or {})
        updated['original_outcome'] = updated.get('outcome')
        updated['outcome'] = '已核对解除'
        updated['resolved_by'] = current_user.username
        updated['resolved_at'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        updated['resolved_reason'] = reason
        batch.stats = updated
        log_operation('核对解除货拉拉异常批次', f'批次 #{batch.id}（{updated.get("start")} 至 {updated.get("end")}）：{reason}',
                      'hll_import', commit=False)
        db.session.flush()
        if not has_unresolved_unknown(scope, '0000-01-01', '9999-12-31'):
            rec = load_auto_state(scope)
            if rec.get('auto_state') == 'needs_review':
                rec['auto_state'] = 'idle'
                rec['review_kind'] = ''
                rec['last_error'] = ''
                save_auto_state(scope, rec)
                return jsonify(status='success', data=dict(batch=batch.id, outcome='已核对解除'))
        db.session.commit()
        return jsonify(status='success', data=dict(batch=batch.id, outcome='已核对解除'))

    @app.route('/sales/shipments/hll/event', methods=['POST'])
    @login_required
    @require_role('warehouse', 'sales')
    def hll_event():
        from pydantic import ValidationError
        if current_user.role not in _WRITERS:
            abort(403)
        try:
            form = _Event.model_validate(request.get_json(silent=True))
        except ValidationError:
            return jsonify(status='error', msg='请核对同步记录参数'), 400
        if not _scope() or form.scope != _scope():
            abort(403)
        if form.code not in _EVENTS or (form.start and form.end and form.start > form.end):
            return jsonify(status='error', msg='同步记录类型或日期不正确'), 400
        changed = form.profile != _profile()
        code = 'account_changed' if changed else form.code
        return _record_issue(form.scope, '工作台同步', form, monotonic(), _EVENTS[code], 403 if changed else 200, code)

    @app.route('/sales/shipments/hll/import', methods=['POST'])
    @login_required
    @require_role('warehouse', 'sales')
    def hll_import():
        from pydantic import ValidationError
        started = monotonic()
        if current_user.role not in _WRITERS:
            abort(403)
        scope = _scope()
        if not scope:
            return jsonify(status='error', msg='请先配置货拉拉企业 ID'), 400
        try:
            form = _Upload.model_validate(request.form.to_dict())
        except ValidationError:
            return jsonify(status='error', msg='请核对导入参数'), 400
        source = '工作台同步' if form.expected else '文件导入'
        if form.completed is not None:
            source = '浏览器同步'
        if form.profile and form.profile != _profile():
            return _record_issue(scope, source, form, started, _EVENTS['account_changed'], 403)
        if form.expected and external_operations_paused():
            return _record_issue(scope, source, form, started, '外部同步已暂停，请核对导出记录', 409)
        upload = request.files.get('file')
        if not upload or len(request.files.getlist('file')) != 1 or not upload.filename.lower().endswith('.xlsx'):
            return _record_issue(scope, source, form, started, '请上传一份官方导出的 xlsx 文件')
        try:
            content = upload.read(LIMIT+1)
            rows = parse_hll_export(content, scope)
            signer = URLSafeTimedSerializer(current_app.secret_key, salt='hll-import')
            if form.token:
                db.session.execute(db.update(HllImport).where(db.false()).values(scope=scope))
            price = _shipment_freight_enabled()
            plan, stats, signature, entries, source = _prepare(rows, scope, content, form, price)
            if not form.token:
                return jsonify(status='success', data=dict(stats, token=signer.dumps(signature),
                    differences=entries, scope=scope, company=rows[0]['details']['企业名称']))
            if signer.loads(form.token, max_age=900) != signature:
                raise BadSignature('stale')
            result = _save(plan, entries, stats, source, scope, form, price, started,
                           imported_ids={r['waybill'] for r in rows})
            return jsonify(status='success', data=result)
        except BadSignature:
            db.session.rollback()
            return _record_issue(scope, source, form, started, '预览已过期、文件或已存运单变化，请重新预览', 409)
        except ValueError as exc:
            db.session.rollback()
            return _record_issue(scope, source, form, started, str(exc))
        except SQLAlchemyError as exc:
            db.session.rollback()
            locked = isinstance(exc, OperationalError) and 'locked' in str(exc.orig).lower()
            reason = '数据库锁定' if locked else '保存异常'
            return _record_issue(scope, source, form, started, reason+'，请核对同步记录后重新预览', 503)
