"""按日期读取跨越历史、企业账单和手动同步。"""
from datetime import date

from flask import jsonify, request
from flask_login import current_user, login_required
from pydantic import BaseModel, ConfigDict, Field

from core.settings import price_dimension_enabled
from services import kye_api, kye_enterprise, runtime_status
from utils import require_role


class SyncRange(BaseModel):
    model_config = ConfigDict(extra='forbid')
    start: date
    end: date


class HistoryQuery(SyncRange):
    page: int = Field(1, gt=0, le=100000)


class BillQuery(SyncRange):
    mobile: str = Field('', pattern=r'^(?:[0-9]{4}|1[0-9]{10})?$')


def register_kye_history_routes(app):
    @app.route('/sales/shipments/kye/enterprise/sync', methods=['POST'])
    @login_required
    @require_role('warehouse', 'sales')
    def sales_shipment_enterprise_sync():
        from pydantic import ValidationError

        try:
            period = SyncRange.model_validate(request.get_json(silent=True))
        except ValidationError:
            return jsonify(status='error', msg='请核对寄件日期'), 400
        result, error, code = kye_enterprise.sync_kye_waybills(
            period.start, period.end, expected_scope=request.args.get('account'))
        if error:
            return jsonify(status='error', msg=error), code
        return jsonify(status='success', data=result)

    @app.route('/sales/shipments/kye/bills', methods=['POST'])
    @login_required
    @require_role('warehouse', 'sales')
    def sales_shipment_bills():
        from pydantic import ValidationError

        if not price_dimension_enabled():
            return jsonify(status='error', msg='价格维度已关闭，不能查询账单'), 403
        if runtime_status.external_operations_paused():
            return jsonify(status='error', msg='当前已暂停外部接口'), 503
        try:
            query = BillQuery.model_validate(request.get_json(silent=True))
        except ValidationError:
            return jsonify(status='error', msg='请核对报单日期，寄件手机可填完整手机号或后四位'), 400
        if not query.start <= query.end <= date.today() or (query.end - query.start).days >= 7:
            return jsonify(status='error', msg='单次请求限七天，截止日期不能晚于今天'), 400
        try:
            data = kye_api.query_kye_bills(query.start, query.end, query.mobile)
        except kye_api.KyePermissionError as exc:
            code = exc.business_code
            return jsonify(status='error', msg=f'open.api.standard.reconciliation V1.1 账单查询未成功（{code}），请核对账单权限及范围'), 502
        except kye_api.KyeError as exc:
            return jsonify(status='error', msg=str(exc)), 502
        response = jsonify(status='success', data=data)
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.route('/sales/shipments/kye/history', methods=['POST'])
    @login_required
    @require_role('warehouse', 'sales')
    def sales_shipment_history():
        from pydantic import ValidationError

        if runtime_status.external_operations_paused():
            return jsonify(status='error', msg='当前已暂停外部接口'), 503
        try:
            query = HistoryQuery.model_validate(request.get_json(silent=True))
            tracking = request.args.get('view') == 'track' and current_user.role in ('admin', 'sales', 'warehouse')
            result = kye_api.query_kye_history(**query.model_dump(), show_price=tracking or price_dimension_enabled())
        except ValidationError:
            return jsonify(status='error', msg='请核对寄件日期及页码'), 400
        except kye_api.KyeDateError as exc:
            return jsonify(status='error', msg=str(exc)), 400
        except kye_api.KyeError as exc:
            return jsonify(status='error', msg=str(exc)), 502
        response = jsonify(status='success', data=result)
        response.headers['Cache-Control'] = 'private, no-store'
        return response
