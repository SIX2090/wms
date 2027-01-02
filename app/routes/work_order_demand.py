"""跨工单缺料分析。网页、查询、打印和表格共用一次完整分配后的筛选口径。"""
from datetime import date
from io import BytesIO
from math import ceil

from flask import jsonify, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from openpyxl import Workbook
from openpyxl.utils import get_column_letter

from services.purchase_order_access import can_read_purchase_order
from services.stock_primitives import get_active_warehouses
from services.work_order_demand import work_order_demand
from utils import _sanitize_excel_cell, require_role

_AMOUNTS = {
    'planned': '计划用量', 'net': '净领', 'remaining': '未领', 'stock_used': '分到现货',
    'arrival_quantity': '分到按期供应', 'physical_shortage': '今天实物缺口',
    'shortage': '按期缺口', 'requestable': '建议新增请购',
}
_COLUMNS = {
    'warehouse': '发料仓', 'source': '需求来源', 'work_order_no': '工单', 'contract_no': '合同',
    'version': '总表版本', 'line_id': '来源行', 'execution_line_id': '普通工单执行行',
    'required_date': '需料日', 'delivery_date': '交期',
    'code': '物料', 'name': '名称', 'unit': '单位', **_AMOUNTS, 'reason': '分配说明',
}
_STOCK = {'warehouse': '仓库', 'code': '物料', 'unit': '单位', 'on_hand': '现存', 'committed': '销售占用',
          'available': '公共可用', 'allocated': '现货已分', 'usage': '分配去向'}
_SUPPLY = {'warehouse': '仓库', 'code': '物料', 'unit': '单位', 'kind': '来源', 'number': '单号',
           'line_id': '原行', 'owner': '专属工单', 'quantity': '余额', 'date': '到仓或预计日期',
           'status': '状态', 'allocated': '已分配', 'held': '仅防重', 'usage': '分配去向'}
_STATES = {'': '全部状态', 'short': '按期缺料', 'physical': '现货不足', 'undated': '需料日待核',
           'covered': '按期够用'}


def _workbook(report, columns):
    book = Workbook()
    for index, (title, headers, lines) in enumerate((
        ('跨工单缺料', columns, report['rows']),
        ('分仓现货', _STOCK, report['stocks']),
        ('供应分配', _SUPPLY, report['supplies']),
        ('筛选汇总', {'unit': '单位', 'earliest_shortage': '最早缺料日', 'total': '明细行数', **_AMOUNTS},
         report['by_unit']),
    )):
        sheet = book.create_sheet(title) if index else book.active
        sheet.title = title
        sheet.freeze_panes = 'C2'
        sheet.append(list(headers.values()))
        for line in lines:
            sheet.append([_sanitize_excel_cell(line.get(key)) for key in headers])
        for col, key in enumerate(headers, 1):
            sheet.column_dimensions[get_column_letter(col)].width = 50 if key in ('reason', 'usage') else 18
    data = BytesIO()
    book.save(data)
    data.seek(0)
    return send_file(data, download_name='跨工单缺料分析.xlsx', as_attachment=True,
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


def _matches(row, filters):
    for key, text in (('work_order', row['work_order_no']), ('contract', row['contract_no']),
                      ('material', row['code'] + ' ' + row['name'])):
        if filters[key].casefold() not in text.casefold():
            return False
    due = row['required_date']
    if (filters['date_from'] and due < filters['date_from']
            or filters['date_to'] and (not due or due > filters['date_to'])):
        return False
    return {'': True, 'short': bool(row['shortage']), 'physical': bool(row['physical_shortage']),
            'undated': not due, 'covered': bool(due and not row['shortage'])}[filters['state']]


def _usage(plan):
    return '，'.join(f"{use['number']} × {use['quantity']:g}" for use in plan['uses'])


def _visible_supply(plans, mids, can_confirm):
    visible, options = [], {}
    for plan in plans:
        if plan['material_id'] not in mids:
            continue
        plan.pop('roots')
        number = plan['number']
        key = plan.pop('key')
        kind = plan['kind']
        if key and can_confirm and not plan['invalid']:
            options[key] = f"{kind} {number} · {plan['warehouse']}"
        plan['usage'] = _usage(plan)
        plan['status'] = plan['invalid'] or ('未转请购' if kind == '请购' else
                                            '已确认' if plan['confirmed'] else '未确认')
        if plan['replacement']:
            plan['status'] += f" · 退货待补 {plan['replacement']:g}"
        if current_user.role == 'purchase':
            plan['owner_id'] = None
        if ((kind == '采购' and not can_read_purchase_order(current_user))
                or (kind == '在制' and current_user.role == 'purchase')):
            plan.update(number='', document_id=None, line_id=None)
        if plan['document_id']:
            endpoint = {'采购': 'purchase_order_detail', '请购': 'purchase_request_detail',
                        '在制': 'work_order_detail', '委外': 'subcontract_detail'}[kind]
            plan['url'] = url_for(endpoint, id=plan['document_id'])
        visible.append(plan)
    return visible, options


def _report(stores, filters, dates, can_confirm, *, output, page, size):
    rows, stocks, supply = work_order_demand(stores, supply_dates=dates)
    # 完整竞争结束后再筛选。采购沿用工单追料的工单号，不能直达工单、合同和执行行。
    selected = [row for row in rows if _matches(row, filters)]
    if current_user.role == 'purchase':
        for row in selected:
            row.update(work_order_id=None, contract_no='', line_id=None, execution_line_id=None, version=None)
    if filters['sort'] == 'shortage':
        selected.sort(key=lambda row: -row['shortage'])
    keys = {(r['warehouse_id'], r['material_id']) for r in selected}
    grouped = {}
    for row in selected:
        grouped.setdefault(row['unit'], []).append(row)
    by_unit = []
    for unit, lines in grouped.items():
        due = min((r['required_date'] for r in lines if r['shortage'] and r['required_date']), default='')
        sums = {k: round(sum(r[k] for r in lines), 4) for k in _AMOUNTS}
        by_unit.append(dict(unit=unit, earliest_shortage=due, total=len(lines), **sums))
    totals = {k: by_unit[0][k] if len(by_unit) == 1 else None if by_unit else 0 for k in _AMOUNTS}
    earliest = min((r['required_date'] for r in selected if r['shortage'] and r['required_date']), default='')
    stock = [dict(s, usage=_usage(s)) for s in stocks if (s['warehouse_id'], s['material_id']) in keys]
    supplies, options = _visible_supply(supply, {key[1] for key in keys}, can_confirm)
    pages = ceil(len(selected) / size)
    page = min(page, pages or 1)
    shown = selected if output else selected[(page - 1) * size:page * size]
    return dict(rows=shown, stocks=stock, supplies=supplies, totals=totals, by_unit=by_unit, earliest_shortage=earliest,
                total=len(selected), page=page, page_size=size, total_pages=pages), options


def register_work_order_demand_routes(app):
    @app.route('/api/mrp/work-demand', endpoint='api_work_order_demand')
    @app.route('/mrp/work-demand')
    @require_role('admin', 'warehouse', 'production', 'purchase', 'finance')
    @login_required
    def mrp_work_demand():
        api = request.endpoint == 'api_work_order_demand'
        args = request.args
        wh, output = args.get('warehouse_id', ''), args.get('format', '')
        stores = get_active_warehouses()
        selected = [store for store in stores if wh in ('all', str(store.id))]
        filters = {key: args.get(key, '').strip() for key in
                   ('work_order', 'contract', 'material', 'state', 'date_from', 'date_to', 'sort')}
        can_confirm = current_user.role in ('admin', 'warehouse', 'production')
        dates = {k: args[k] for k in args if k.startswith(('wo:', 'sc:')) and args[k]}
        if (filters['contract'] and current_user.role == 'purchase') or (dates and not can_confirm):
            return jsonify(status='error', msg='没有此项试算权限'), 403
        if not selected and ('warehouse_id' in args or output or api):
            return jsonify(status='error', msg='请选择仓库'), 400
        try:
            page = int(args.get('page', 1))
            size = int(args.get('page_size', 30))
            if (page < 1 or not 1 <= size <= 200 or filters['sort'] not in ('', 'shortage')
                    or filters['state'] not in _STATES or output not in ('', 'print', 'xlsx') or (output and api)):
                raise ValueError
            for day in (filters['date_from'], filters['date_to'], *dates.values()):
                if day and date.fromisoformat(day).isoformat() != day:
                    raise ValueError
            if filters['date_to'] and filters['date_from'] > filters['date_to']:
                raise ValueError
        except ValueError:
            return jsonify(status='error', msg='请核对日期、页码或筛选条件'), 400
        columns = dict(_COLUMNS)
        if current_user.role == 'purchase':
            for key in ('line_id', 'execution_line_id', 'version', 'contract_no'):
                columns.pop(key)
        report, options = None, {}
        if selected:
            report, options = _report(selected, filters, dates, can_confirm, output=output, page=page, size=size)
            if api:
                return jsonify(status='success', success=True, **report)
            if output == 'xlsx':
                return _workbook(report, columns)
        query = dict(warehouse_id=wh, page_size=size, **{k: v for k, v in filters.items() if v}, **dates)
        return render_template('work_order_demand.html', report=report, stores=stores, filters=filters,
                               wh=wh, columns=columns, stock_columns=_STOCK, supply_columns=_SUPPLY,
                               states=_STATES, amounts=_AMOUNTS, printing=output == 'print',
                               query=query, dates=dates, options=options)
