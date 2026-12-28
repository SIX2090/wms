"""货拉拉文件预览、确认导入和企业运单查询。"""
import hashlib
import hmac
from datetime import date, datetime, timedelta
from time import monotonic

from flask import abort, current_app, jsonify, render_template, request
from flask_login import current_user, login_required
from itsdangerous import BadSignature, URLSafeTimedSerializer
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import selectinload

from core.settings import price_dimension_enabled
from db import db
from models import HllImport, HllWaybill as Bill, SalesShipment
from services.hll_import import ACTIVE, KNOWN, LIMIT, MONEY, _plan, _scope, parse_hll_export
from services.runtime_status import external_operations_paused
from utils import require_role

_WRITERS = ('warehouse', 'admin', 'sales')


class _Upload(BaseModel):
    model_config = ConfigDict(extra='forbid')
    token: str = Field('', max_length=1024)
    confirm_changes: str = Field('0', pattern='^[01]$')
    profile: str = Field('', max_length=64)
    expected: str = Field('', max_length=220000)
    start: date | None = None
    end: date | None = None


def _profile():
    return hmac.digest(current_app.secret_key.encode(), f'shipment:{current_user.id}'.encode(), 'sha256').hex()


def _shipment_join():
    return db.and_(SalesShipment.carrier == '货拉拉', SalesShipment.waybill == Bill.waybill)


def _selected(key):
    if not key or not _scope():
        return None
    return Bill.query.filter_by(scope=_scope(), id=key).filter(Bill.status.in_(ACTIVE)).first()


def _prepare(rows, scope, content, form, price):
    numbers = sorted({r['waybill'] for r in rows})
    existing = {}
    for i in range(0, len(numbers), 400):
        existing.update((r.waybill, r) for r in Bill.query.filter_by(scope=scope).filter(
            Bill.waybill.in_(numbers[i:i+400])).all())
    plan = list(_plan(rows, existing))
    dates = [r['pickup'].date() for r in rows]
    source = '文件导入'
    if form.expected or form.start or form.end:
        if (not form.profile or not form.start or not form.end or min(dates) < form.start
                or max(dates) > form.end or sorted(form.expected.split(',')) != numbers
                or len(numbers) != len(rows)):
            raise ValueError('导出文件与所选日期、列表单号或数量不符，请人工核对')
        source = '工作台同步'
    digest = hashlib.sha256(content).hexdigest()
    version = [(k, existing[k].batch_id) for k in numbers if k in existing]
    signature = hashlib.sha256(str((current_user.id, scope, digest, source, price, version,
                                    form.start, form.end)).encode()).hexdigest()
    stats = dict(total=len(rows), added=0, skipped=0, updated=0, review=0, errors=0,
                 start=str(form.start or min(dates)), end=str(form.end or max(dates)))
    differences = []
    for kind, old, item, count in plan:
        if kind == 'conflict':
            stats['review'] += count
            differences.append(dict(bill=item['waybill'], reason='文件内冲突或未知状态，整组不写入'))
            continue
        stats['skipped'] += count-1
        if kind == 'unknown':
            stats['review'] += 1
            differences.append(dict(bill=item['waybill'], reason='新状态，仅保存原文并标记待核对'))
            continue
        if kind == 'review':
            changes = [key for key in sorted(old.details.keys() | item['details'].keys())
                       if old.details.get(key) != item['details'].get(key)]
            visible = [key for key in changes if price or key not in MONEY]
            reason = '、'.join(f"{k}（{old.details.get(k) or '空'} → {item['details'].get(k) or '空'}）"
                              for k in visible if k not in ('订单状态', '实付金额(元)', '收货人信息'))
            reason = reason or '、'.join(visible) or '有不可见字段变动'
            differences.append(dict(bill=item['waybill'], reason=reason, old=old.status,
                                    new=item['status'], **(dict(before=str(old.paid) if old.paid is not None else '—',
                                    after=item['details']['实付金额(元)']) if price else {})))
        stats[kind] += 1
    return plan, stats, signature, differences, source


def _save(plan, stats, source, scope, confirm, started):
    now = datetime.now()
    batch = HllImport(scope=scope, source=source, operator_id=current_user.id, created=now, stats={})
    db.session.add(batch)
    db.session.flush()
    for kind, record, item, _ in plan:
        if kind == 'conflict' or (kind == 'review' and not confirm):
            continue
        if kind in ('added', 'unknown'):
            record = Bill(created=now)
            db.session.add(record)
        if kind == 'review':
            stats['updated'] += 1
            stats['review'] -= 1
        if kind != 'skipped':
            for key, value in item.items():
                setattr(record, key, value)
            record.changed = now
        record.batch_id = batch.id
        record.synced = now
    stats['ms'] = int((monotonic()-started)*1000)
    batch.stats = dict(stats)
    db.session.commit()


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
            Bill.vehicle, Bill.details['收货人信息'].as_string(), Bill.details['起始路线'].as_string()))))
    if params.get('status'):
        query = query.filter(Bill.status == params['status'])
    if params.get('linked') in ('yes', 'no'):
        query = query.filter(SalesShipment.id.isnot(None) if params['linked'] == 'yes' else SalesShipment.id.is_(None))
    return query


def _import_failure(scope, form, started, reason):
    # No raw file, private row data, signed link or platform credentials in history.
    failure = dict(total=0, added=0, updated=0, skipped=0, errors=1, review=0,
                   start=str(form.start or '—'), end=str(form.end or '—'),
                   ms=int((monotonic()-started)*1000), error=reason)
    try:
        db.session.add(HllImport(scope=scope, source='工作台同步' if form.expected else '文件导入',
                                 operator_id=current_user.id, created=datetime.now(), stats=failure))
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        return jsonify(status='error', msg='文件未导入，异常记录保存失败，请稍后重试'), 503
    return jsonify(status='error', msg=reason), 400


def register_hll_routes(app):
    @app.route('/sales/shipments/hll')
    @login_required
    @require_role('sales', 'warehouse', 'finance')
    def hll_enterprise():
        scope, price = _scope(), price_dimension_enabled()
        can_write = current_user.role in _WRITERS
        if not can_write and current_user.role != 'finance':
            abort(403)
        query = _filters(Bill.query.outerjoin(SalesShipment, _shipment_join()).filter(Bill.scope == scope))
        valid = Bill.status.in_(ACTIVE)
        sums = query.with_entities(
            db.func.count(db.case((valid, 1))), db.func.count(db.case((Bill.status == '已取消', 1))),
            db.func.count(db.case((SalesShipment.id.is_(None), 1))),
            db.func.sum(db.case((valid, Bill.distance))),
            db.func.sum(db.case((Bill.status.in_(['已完成', '待确认回单']), Bill.paid))) if price else db.literal(None)
        ).one()
        sort = {'old': Bill.pickup.asc(), 'done': Bill.finished.desc(), 'distance': Bill.distance.desc()}
        page = query.order_by(sort.get(request.args.get('sort'), Bill.pickup.desc()), Bill.id.desc()).paginate(
            page=max(1, request.args.get('page', 1, type=int)), per_page=30, error_out=False)
        bills = [r.waybill for r in page.items]
        linked = {s.waybill: s for s in SalesShipment.query.options(selectinload(SalesShipment.notes)).filter(
            SalesShipment.carrier == '货拉拉', SalesShipment.waybill.in_(bills))}
        today = date.today()
        response = app.make_response(render_template('hll_enterprise.html', page=page, sums=sums, linked=linked,
            can_write=can_write, active=ACTIVE, known=KNOWN, money=MONEY, price=price, scope=scope, today=today,
            start=today-timedelta(days=29), profile=_profile() if can_write else '', paused=external_operations_paused(),
            statuses=[r[0] for r in db.session.query(Bill.status).filter_by(scope=scope).distinct()],
            params=request.args.to_dict()))
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.route('/sales/shipments/hll/session')
    @login_required
    @require_role('warehouse', 'sales')
    def hll_session():
        if current_user.role not in _WRITERS:
            abort(403)
        response = jsonify(status='success', data=dict(profile=_profile(), scope=_scope(),
                                                       paused=external_operations_paused()))
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.route('/sales/shipments/hll/history')
    @login_required
    @require_role('warehouse', 'sales')
    def hll_history():
        if current_user.role not in _WRITERS:
            abort(403)
        page = HllImport.query.filter_by(scope=_scope()).order_by(HllImport.id.desc()).paginate(
            page=max(1, request.args.get('page', 1, type=int)), per_page=30, error_out=False)
        return render_template('hll_history.html', page=page)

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
        if form.profile and form.profile != _profile():
            return jsonify(status='error', msg='登录账号已变化，请重新打开页面'), 403
        if form.expected and external_operations_paused():
            return jsonify(status='error', msg='外部同步已暂停'), 409
        upload = request.files.get('file')
        if not upload or len(request.files.getlist('file')) != 1 or not upload.filename.lower().endswith('.xlsx'):
            return jsonify(status='error', msg='请上传一份官方导出的 xlsx 文件'), 400
        try:
            content = upload.read(LIMIT+1)
            rows = parse_hll_export(content, scope)
            signer = URLSafeTimedSerializer(current_app.secret_key, salt='hll-import')
            if form.token:
                # 先进入写事务，再查企业快照，防止另一个经办人刚好在预览之后修改。
                db.session.execute(db.update(HllImport).where(db.false()).values(scope=scope))
            price = price_dimension_enabled()
            plan, stats, signature, differences, source = _prepare(rows, scope, content, form, price)
            if not form.token:
                return jsonify(status='success', data=dict(stats, token=signer.dumps(signature),
                    differences=differences, scope=scope, company=rows[0]['details']['企业名称']))
            if signer.loads(form.token, max_age=900) != signature:
                raise BadSignature('stale')
            if form.confirm_changes == '1' and not price:
                abort(403)
            _save(plan, stats, source, scope, form.confirm_changes == '1', started)
            return jsonify(status='success', data=stats)
        except BadSignature:
            db.session.rollback()
            return jsonify(status='error', msg='预览已过期、文件或已存运单变化，请重新预览'), 409
        except ValueError as exc:
            db.session.rollback()
            return _import_failure(scope, form, started, str(exc))
        except SQLAlchemyError:
            db.session.rollback()
            return jsonify(status='error', msg='保存失败或其他用户正在同步，请稍后重新预览'), 503
