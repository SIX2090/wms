"""Authenticated shipment attachment endpoints, independent of accounting and tracking."""
from io import BytesIO
from typing import Literal

from flask import abort, current_app, jsonify, request, send_file, url_for
from flask_login import current_user, login_required
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm.exc import StaleDataError

from db import db
from models import OperationLog, SalesShipment, ShipmentReceipt
from services import kye_api, runtime_status
from services.shipment_receipts import active_receipt_files, archive_receipts, preview_receipts, receipt_bytes
from utils import require_role


class ReceiptFile(BaseModel):
    model_config = ConfigDict(extra='forbid')
    content: str = Field(min_length=1, max_length=11184812)
    proof: str = Field('', max_length=2048)


class ReceiptRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['query', 'upload', 'archive']
    version: int = Field(gt=0)
    files: list[ReceiptFile] = Field(default_factory=list, max_length=12)


def _private(data):
    response = jsonify(status='success', data=data)
    response.headers['Cache-Control'] = 'private, no-store'
    return response


def _listing(row):
    return dict(version=row.version, waybill=row.waybill, carrier=row.carrier,
                notes=[dict(number=n.number, customer=n.customer) for n in row.notes],
                files=active_receipt_files(row),
                history=[dict(url=url_for('shipment_receipt_file', id=row.id, file_id=f.id, history=1),
                              carrier=f.carrier, waybill=f.waybill, kind=f.kind, source=f.source,
                              created=f.created_at.strftime('%Y-%m-%d %H:%M'))
                         for f in row.receipts if f.active is None])


def register_shipment_receipts(app):
    @app.route('/sales/shipments/<int:id>/receipts', methods=['GET', 'POST'])
    @login_required
    @require_role('warehouse', 'sales', 'finance')
    def shipment_receipts(id):
        if request.method == 'POST' and current_user.role == 'finance':
            abort(403)
        row = db.get_or_404(SalesShipment, id)
        if request.method == 'GET':
            return _private(_listing(row))
        from pydantic import ValidationError
        created = []
        committed = False
        try:
            data = ReceiptRequest.model_validate(request.get_json(silent=True))
            if data.version != row.version:
                return jsonify(status='error', msg='发货信息已改变，请刷新后重新核对'), 409
            from services import kye_booking
            if (row.carrier in ('跨越', '跨越速运', '跨越物流') and
                    (any(b.state == '单号冲突' or (b.active and b.state not in kye_booking.EFFECTIVE)
                          for b in row.bookings)
                     or (row.waybill and kye_booking._blocked_bill(row.waybill.upper())))):
                return jsonify(status='error', msg='预约或账号归属待核，暂不能查询或归档'), 409
            if data.action == 'query':
                if row.carrier not in ('跨越', '跨越速运', '跨越物流') or not row.waybill or data.files:
                    raise ValueError('请先保存跨越物流公司和运单号')
                if runtime_status.external_operations_paused():
                    return jsonify(status='error', msg='外部接口暂停，可查看已保存的回单'), 503
                bill = kye_api.KyeQuery(waybill=row.waybill).waybill
                result = preview_receipts(row, current_user.id, kye_api.query_kye_receipts(bill))
                db.session.refresh(row)
                if row.version != data.version:
                    return jsonify(status='error', msg='查询期间发货信息已改变，请刷新核对'), 409
                return _private(result)
            if not data.files:
                raise ValueError('请先选择需要归档的回单')
            count = archive_receipts(row, current_user.id, data, created)
            if count:
                db.session.add(OperationLog(user_id=current_user.id, target_type='sales_shipment',
                    target_id=id, operation_type='修改', ip_address=request.remote_addr,
                    operation_content=f'发货 #{id} 归档回单 {count} 份（{data.action}）'))
            db.session.commit()
            committed = True
            return _private(dict(_listing(row), added=count))
        except ValidationError:
            return jsonify(status='error', msg='请核对跨越单号、文件数量及图片大小'), 400
        except kye_api.KyeError as error:
            return jsonify(status='error', msg=str(error)), 502
        except ValueError as error:
            return jsonify(status='error', msg=str(error)), 400
        except (StaleDataError, IntegrityError):
            return jsonify(status='error', msg='发货信息已更新或回单重复，请刷新核对'), 409
        except (OSError, SQLAlchemyError):
            current_app.logger.warning('回单存取失败 shipment=%s', id)
            return jsonify(status='error', msg='回单存取失败，请检查私有目录或稍后重试'), 503
        finally:
            if not committed and created:
                db.session.rollback()
                for path in created:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        current_app.logger.warning('回单文件待清理 shipment=%s', id)

    @app.route('/sales/shipments/<int:id>/receipts/<int:file_id>')
    @login_required
    @require_role('warehouse', 'sales', 'finance')
    def shipment_receipt_file(id, file_id):
        active = None if request.args.get('history') == '1' else True
        attachment = ShipmentReceipt.query.filter_by(id=file_id, shipment_id=id, active=active).first_or_404()
        try:
            raw = receipt_bytes(attachment)
        except (OSError, ValueError):
            abort(404)
        suffix = 'png' if attachment.mime == 'image/png' else 'jpg'
        response = send_file(BytesIO(raw), mimetype=attachment.mime, as_attachment=request.args.get('download') == '1',
                             download_name=f'receipt-{id}-{file_id}.{suffix}')
        response.headers['Cache-Control'] = 'private, no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response
