"""Quotations are commercial records; only a converted order can be shipped."""
import hashlib
import hmac
import json
from datetime import date
from typing import Literal

from flask import current_app, jsonify, render_template, request, url_for
from flask_login import current_user, login_required
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.exc import IntegrityError

from db import db
from models import Contract, Customer, DocumentPushLine, Material, OperationLog, SalesOrder, SalesOrderItem, SalesQuotation
from services.web_document_idempotency import stage_document_response, web_document_command_idempotent
from utils import require_role, round_money_product, round_to_2_decimals

from core.audit import get_request_ip
from core.settings import price_dimension_enabled
from services.material_lookup import material_selectable_filter
from services.order_numbering import generate_order_no
from services.price_visibility import PricePurpose, can_expose_price
from services.sales_fulfillment import recalculate_sales_order
from services.stock_primitives import (
    _acquire_order_write_lock, get_active_warehouses, get_default_warehouse,
)
from services.warehouse_validation import validate_sales_warehouse


class QuoteLineInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    code: str = Field(min_length=1, max_length=50)
    quantity: float = Field(gt=0, allow_inf_nan=False)
    price: float = Field(ge=0, allow_inf_nan=False)
    tax_rate: float = Field(ge=0, le=1, allow_inf_nan=False)


class QuoteInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    customer_id: int = Field(gt=0)
    date: date
    valid_until: date
    currency: str = Field(pattern=r'^[A-Z]{3}$')
    notes: str = Field('', max_length=500)
    revision: str = Field('', max_length=1024)
    items: list[QuoteLineInput] = Field(min_length=1, max_length=1000)

    @model_validator(mode='after')
    def dates_in_order(self):
        if self.valid_until < self.date:
            raise ValueError('报价有效期不能早于报价日期')
        return self


class QuoteActionInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['confirm', 'revise', 'copy', 'convert']
    warehouse_id: int | None = Field(None, gt=0)
    contract_id: int | None = Field(None, gt=0)
    revision: str = Field('', max_length=1024)


def quote_revision(quote, user_id):
    """Sign the exact persisted snapshot, including line order, without sending it back."""
    from itsdangerous import Signer
    snapshot = [user_id, quote.id, quote.status, quote.date.isoformat(),
                quote.valid_until.isoformat(), quote.customer_id, quote.currency, quote.notes, quote.items]
    serialized = json.dumps(snapshot, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    digest = hashlib.sha256(serialized.encode('utf-8')).hexdigest()
    return Signer(current_app.secret_key, salt='sales-quote-v2', digest_method=hashlib.sha256).sign(digest).decode('ascii')


def _require_quote_revision(quote, supplied):
    if not hmac.compare_digest(quote_revision(quote, current_user.id).encode('ascii'), supplied.encode('utf-8')):
        raise ValueError('报价版本无效或已被他人更新，请刷新核对后再试')


# no-test:reason=注册函数由销售报价和退货组件的真实 HTTP 请求覆盖
def register_sales_quote_routes(app):
    @app.route('/sales/quotes')
    @require_role('warehouse', 'sales', 'finance')
    @login_required
    def sales_quote_list(*, navigation=False):
        search = request.args.get('search', '').strip()
        query = SalesQuotation.query.join(Customer)
        if search:
            query = query.filter(db.or_(SalesQuotation.quote_no.icontains(search, autoescape=True),
                                        Customer.name.icontains(search, autoescape=True),
                                        Customer.code.icontains(search, autoescape=True)))
        if navigation:
            return query.order_by(SalesQuotation.date.desc(), SalesQuotation.id.desc())
        quotes = query.order_by(SalesQuotation.date.desc(), SalesQuotation.id.desc()).paginate(per_page=25, error_out=False)
        return render_template('sales_quote_list.html', quotes=quotes, search=search, today=date.today())

    @app.route('/sales/quotes/new')
    @app.route('/sales/quotes/<int:id>')
    @require_role('warehouse', 'sales', 'finance')
    @login_required
    def sales_quote_detail(id=None):

        quote = db.get_or_404(SalesQuotation, id) if id else None
        can_manage = current_user.role in ('admin', 'warehouse', 'sales')
        if not quote and not can_manage:
            return jsonify(status='error', msg='没有新增销售报价权限'), 403
        can_write = can_manage and (not quote or quote.status == 'draft')
        show_price = can_expose_price(
            PricePurpose.DOCUMENT_QUERY,
            getattr(current_user, 'role', None),
            price_enabled=price_dimension_enabled(),
        )
        edit = can_write and show_price
        revision = quote_revision(quote, current_user.id) if quote and can_write else ''
        return render_template('sales_quote.html', quote=quote, today=date.today(), can_edit=edit,
                               revision=revision, show_price=show_price, warehouses=get_active_warehouses(),
                               default_warehouse=get_default_warehouse(),
                               customers=Customer.query.order_by(Customer.code).all() if edit else [],
                               contracts=Contract.query.filter_by(status='active').order_by(Contract.contract_no).all() if can_manage else [])

    @app.route('/sales/quotes/save', methods=['POST'])
    @app.route('/sales/quotes/<int:id>/save', methods=['POST'])
    @require_role('warehouse', 'sales')
    @login_required
    @web_document_command_idempotent
    def save_sales_quote(id=None):
        from pydantic import ValidationError

        try:
            payload = QuoteInput.model_validate(request.get_json(silent=True))
        except ValidationError:
            return jsonify(status='error', msg='请核对客户、有效期、币别和报价明细'), 400
        try:
            if id:
                quote, ok = _acquire_order_write_lock(SalesQuotation, id, 'draft')
                if not ok:
                    return jsonify(status='error', msg='报价状态已改变，请刷新页面'), 409
                _require_quote_revision(quote, payload.revision)
            else:
                quote = SalesQuotation(quote_no=generate_order_no('SQ'), operator_id=current_user.id)
            if not db.session.get(Customer, payload.customer_id):
                raise ValueError('请选择有效客户')
            codes = {line.code.strip() for line in payload.items}
            materials = {row.code: row for row in Material.query.filter(Material.code.in_(codes), material_selectable_filter(False))}
            if materials.keys() != codes:
                raise ValueError('物料编码不存在或物料不可用于销售')
            quote.customer_id = payload.customer_id
            quote.date, quote.valid_until = payload.date, payload.valid_until
            quote.currency, quote.notes = payload.currency, payload.notes.strip()
            from services.device_quantities import check_device_quantity
            # 先保留整行完全相同的记录。剩余行按物料和未改的字段唯一匹配，原行只能用一次。
            from collections import defaultdict, deque
            previous = defaultdict(deque)
            available = {}
            for index, row in enumerate(quote.items or []):
                previous[(row['code'], row['quantity'], row['price'])].append(index)
                available[index] = row
            matched = {}
            for index, line in enumerate(payload.items):
                exact = previous.get((line.code.strip(), line.quantity, line.price))
                if exact:
                    matched[index] = available.pop(exact.popleft())
            rows = []
            for index, line in enumerate(payload.items):
                code = line.code.strip()
                check_device_quantity(materials[code], line.quantity)
                old = matched.get(index, {})
                if not old and available:
                    candidates = [key for key, row in available.items() if row['code'] == code and
                                  (row['quantity'] == line.quantity or row['price'] == line.price)]
                    if len(candidates) == 1:
                        old = available.pop(candidates[0])
                qty = line.quantity if line.quantity == old.get('quantity') else round_to_2_decimals(line.quantity)
                price = line.price if line.price == old.get('price') else round_to_2_decimals(line.price)
                if qty <= 0:
                    raise ValueError('报价数量四舍五入到两位后必须大于零')
                same = qty == old.get('quantity') and price == old.get('price')
                amount = old['amount'] if same and old.get('amount') is not None else round_money_product(qty, price)
                rows.append(dict(material_id=materials[code].id, code=code, name=materials[code].name,
                                 quantity=qty, price=price, tax_rate=line.tax_rate, amount=amount))
            quote.items = rows
            db.session.add(quote)
            db.session.flush()
            return _commit_quote(quote, '保存销售报价')
        except ValueError as error:
            db.session.rollback()
            return jsonify(status='error', msg=str(error)), 400
        except IntegrityError:
            db.session.rollback()
            return jsonify(status='error', msg='报价同时被更新，请刷新后再试'), 409

    @app.route('/sales/quotes/<int:id>/action', methods=['POST'])
    @require_role('warehouse', 'sales')
    @login_required
    @web_document_command_idempotent
    def sales_quote_action(id):
        from pydantic import ValidationError

        try:
            payload = QuoteActionInput.model_validate(request.get_json(silent=True))
        except ValidationError:
            return jsonify(status='error', msg='报价操作参数无效'), 400
        try:
            quote, ok = _acquire_order_write_lock(SalesQuotation, id, ('draft', 'confirmed', 'superseded', 'converted'))
            if not ok:
                return jsonify(status='error', msg='报价状态已变更，请刷新'), 409
            if payload.action == 'convert' and quote.sales_order:
                return jsonify(status='success', redirect_url=url_for('sales_order_detail', id=quote.sales_order_id))
            if payload.action in ('copy', 'revise'):
                if payload.action == 'revise' and quote.status != 'confirmed':
                    raise ValueError('只有已确认且尚未转订单的报价可以修订')
                new_quote = SalesQuotation(quote_no=generate_order_no('SQ'), operator_id=current_user.id,
                                           date=date.today(), valid_until=max(date.today(), quote.valid_until),
                                           customer_id=quote.customer_id, currency=quote.currency,
                                           notes=quote.notes, items=quote.items)
                if payload.action == 'revise':
                    quote.status = 'superseded'
                    new_quote.previous_id = quote.id
                db.session.add(new_quote)
                db.session.flush()
                return _commit_quote(new_quote, '修订销售报价' if payload.action == 'revise' else '复制销售报价')
            if quote.valid_until < date.today() or quote.date > date.today():
                raise ValueError('请核对报价日期和有效期')
            if payload.action == 'confirm':
                if quote.status != 'draft':
                    raise ValueError('只有草稿报价可以确认')
                _require_quote_revision(quote, payload.revision)
                quote.status = 'confirmed'
                return _commit_quote(quote, '确认销售报价')
            if quote.status != 'confirmed':
                raise ValueError('只有已确认报价可以转销售订单')
            warehouse, reason = validate_sales_warehouse(warehouse_id=payload.warehouse_id)
            if not warehouse:
                raise ValueError(reason or '请选择发货仓库')
            contract = Contract.query.filter_by(id=payload.contract_id, status='active').first() if payload.contract_id else None
            if payload.contract_id and contract is None:
                raise ValueError('请选择有效合同')
            ids = {line['material_id'] for line in quote.items}
            if Material.query.filter(Material.id.in_(ids), material_selectable_filter(False)).count() != len(ids):
                raise ValueError('报价含已停用或不可销售的物料，请先修订报价')
            order = SalesOrder(order_no=generate_order_no('SO'), date=date.today(), customer_id=quote.customer_id,
                               warehouse=warehouse.name, warehouse_id=warehouse.id, currency=quote.currency,
                               remark=quote.notes, status='draft', shipment_status='pending', operator_id=current_user.id,
                               contract=contract, contract_no=contract.contract_no if contract else None,
                               project_name=contract.project_name if contract else None)
            db.session.add(order)
            db.session.flush()
            for number, row in enumerate(quote.items, start=1):
                item = SalesOrderItem(sales_order=order, material_id=row['material_id'], quantity=row['quantity'],
                                      price=row['price'], tax_rate=row['tax_rate'], contract=contract,
                                      contract_no=order.contract_no, project_name=order.project_name)
                db.session.add(item)
                db.session.flush()
                db.session.add(DocumentPushLine(source_document_type='sales_quote', source_document_id=quote.id,
                                                source_document_no=quote.quote_no, source_item_id=number,
                                                target_document_type='sales_order', target_document_id=order.id,
                                                target_document_no=order.order_no, target_item_id=item.id,
                                                pushed_quantity=item.quantity, request_id=f'quote-{quote.id}',
                                                created_by=current_user.id))
            recalculate_sales_order(order)
            quote.sales_order_id = order.id
            quote.status = 'converted'
            return _commit_quote(quote, '报价转销售订单', url_for('sales_order_detail', id=order.id))
        except ValueError as error:
            db.session.rollback()
            return jsonify(status='error', msg=str(error)), 400
        except IntegrityError:
            db.session.rollback()
            return jsonify(status='error', msg='报价已被处理，请刷新核对'), 409

    @app.route('/sales/quotes/<int:id>/export')
    @require_role('warehouse', 'sales', 'finance')
    @login_required
    def sales_quote_export(id):
        import io
        from flask import send_file
        from openpyxl import Workbook
        from utils import _sanitize_excel_cell

        quote = db.get_or_404(SalesQuotation, id)
        show_price = can_expose_price(
            PricePurpose.EXPORT_CSV_EXCEL,
            getattr(current_user, 'role', None),
            price_enabled=price_dimension_enabled(),
        )
        book = Workbook()
        sheet = book.active
        sheet.title = '销售报价单'
        sheet.append(['报价单', quote.quote_no, '客户', _sanitize_excel_cell(quote.customer.name)])
        sheet.append(['报价日期', quote.date, '有效期至', quote.valid_until, '币别', quote.currency])
        headers = ['物料编码', '物料名称', '数量']
        if show_price:
            headers.extend(['含税单价', '税率', '含税金额'])
        sheet.append(headers)
        for row in quote.items:
            values = [_sanitize_excel_cell(row['code']), _sanitize_excel_cell(row['name']), row['quantity']]
            if show_price:
                values.extend([row['price'], row['tax_rate'], row['amount']])
            sheet.append(values)
        sheet.append(['条款备注', _sanitize_excel_cell(quote.notes)])
        output = io.BytesIO()
        book.save(output)
        output.seek(0)
        return send_file(output, download_name=f'{quote.quote_no}.xlsx', as_attachment=True)


def _commit_quote(quote, action, destination=None):

    db.session.add(OperationLog(user_id=current_user.id, operation_type=action, operation_content=quote.quote_no,
                                target_type='sales_quote', target_id=quote.id, ip_address=get_request_ip()))
    response = dict(status='success', id=quote.id, redirect_url=destination or url_for('sales_quote_detail', id=quote.id))
    stage_document_response(response)
    db.session.commit()
    return jsonify(response)
