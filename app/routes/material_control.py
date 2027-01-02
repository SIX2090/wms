"""物料档案、工单和委外单内嵌操作。统一锁源单并校验打开时的事实。"""
import hashlib
import json
from datetime import date

from flask import jsonify, request
from flask_login import current_user, login_required
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError

from db import db
from models import Material, MaterialPack, WorkOrder, SubcontractOrder
from services.material_checks import _checks, _record
from services.packing import _configure, _packs
from services.stock_primitives import _acquire_order_write_lock
from services.web_document_idempotency import web_document_command_idempotent, stage_document_response
from services.work_alternative import _define, _issue
from utils import require_role


class ControlInput(BaseModel):
    action: str
    token: str
    unit: int | None = None
    material: int | None = None
    line: int | None = None
    rule: int | None = None
    code: str = ''
    original_code: str = ''
    ratio: str | float = ''
    barcode: str = ''
    purpose: str = 'both'
    begin: date | None = None
    end: date | None = None
    as_of: date | None = None
    vendor_used: str | float | None = None
    vendor_loss: str | float | None = None
    vendor_wip: str | float | None = None
    quantity: str | float = ''
    balance: str | float | None = None
    consumed: str | float = ''
    recover: str | float = ''
    scrap: str | float = ''
    transit: str | float = ''
    reason: str = Field('', max_length=200)
    proof: str = Field('', max_length=200)
    location: str = Field('', max_length=100)
    draft: bool = False
    increment: bool = False


_MODELS = dict(pack=Material, work=WorkOrder, vendor=SubcontractOrder)
_ACTIONS = dict(pack=('pack', 'disable'), work=('usage', 'withdraw', 'rule', 'issue', 'disable'),
                vendor=('count', 'withdraw'))


def _allowed(scope, write=False):
    role = current_user.role
    if scope == 'pack':
        return role in ('admin', 'warehouse') or (not write and role == 'purchase')
    return role in ('admin', 'warehouse', 'production') or (not write and role == 'finance')


def _state(scope, doc):
    data = dict(rows=_packs(doc), base=doc.unit_id) if scope == 'pack' else _checks(doc, scope)
    data.update(key=doc.id, scope=scope, status='success', editable=_allowed(scope, True))
    data['token'] = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    return data


def register_material_control_routes(app):
    @app.get('/api/material-control/packages')
    @require_role('warehouse', 'purchase')
    @login_required
    def lookup_material_packages():
        code = request.args.get('code', '').strip()
        barcode = request.args.get('barcode', '').strip().upper()
        pack = MaterialPack.query.filter_by(barcode=barcode, enabled=True).first() if barcode else None
        if barcode and not pack:
            return jsonify(status='error', msg='未确认的包装条码'), 400
        mat = Material.query.filter_by(id=pack.material_id).first() if pack else Material.query.filter_by(code=code).first()
        if not mat or mat.status != 'active' or (code and code != mat.code):
            return jsonify(status='error', msg='物料与包装不符'), 400
        purpose = request.args.get('purpose', '')
        source = request.args.get('source', type=int)
        if source or purpose == 'return':
            from models import InOrderItem, PurchaseOrderItem
            from core.settings import price_dimension_enabled
            if purpose == 'return' and current_user.role not in ('admin', 'warehouse'):
                return jsonify(status='error', msg='无退供权限'), 403
            model = InOrderItem if purpose == 'return' else PurchaseOrderItem
            item = db.session.get(model, source) if source else None
            info = item.packing if item and item.material_id == mat.id else None
            rows = [{k: v for k, v in info.items() if k not in ('price', 'amount')}] if info else []
            if rows and price_dimension_enabled():
                rows[0]['price'] = info['price']
        else:
            rows = [r for r in _packs(mat) if not purpose or r['purpose'] in ('both', purpose)]
        return jsonify(status='success', rows=rows, code=mat.code, selected=pack.id if pack else None)

    @app.get('/api/material-control/<scope>/<int:key>')
    @require_role('warehouse', 'production', 'purchase', 'finance')
    @login_required
    def material_control_view(scope, key):
        if scope not in _MODELS or not _allowed(scope):
            return jsonify(status='error', msg='无查看权限'), 403
        doc = _MODELS[scope].query.get_or_404(key)
        return jsonify(_state(scope, doc))

    @app.route('/api/material-control/<scope>/<int:key>', methods=['POST'])
    @require_role('warehouse', 'production')
    @login_required
    @web_document_command_idempotent
    def material_control_save(scope, key):
        from pydantic import ValidationError
        if scope not in _MODELS or not _allowed(scope, True):
            return jsonify(status='error', msg='无办理权限'), 403
        try:
            cmd = ControlInput(**(request.get_json(silent=True) or {}))
            if cmd.action not in _ACTIONS[scope]:
                raise ValueError('当前业务不能办理此操作')
            model = _MODELS[scope]
            doc = model.query.get_or_404(key)
            doc, locked = _acquire_order_write_lock(model, key, doc.status)
            if not locked:
                return jsonify(status='error', msg='单据已变化，请刷新'), 409
            data = _state(scope, doc)
            if data['token'] != cmd.token:
                db.session.rollback()
                return jsonify(status='error', msg='来源或核对记录已变化，请刷新后复核'), 409
            result = dict(status='success', msg='已保存', id=key)
            if scope == 'pack':
                _configure(doc, cmd, current_user)
            elif cmd.action in ('rule', 'disable'):
                _define(doc, cmd, current_user)
            elif cmd.action == 'issue':
                result['id'] = _issue(doc, cmd, current_user)
            else:
                _record(doc, scope, data, cmd, current_user)
            db.session.flush()
            stage_document_response(result)
            db.session.commit()
            return jsonify(result)
        except (ValidationError, TypeError, IntegrityError):
            db.session.rollback()
            return jsonify(status='error', msg='请核对输入格式及重复记录'), 400
        except ValueError as exc:
            db.session.rollback()
            return jsonify(status='error', msg=str(exc)), 400
