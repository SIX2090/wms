"""One read-only template selection and preview flow for existing and future document print files."""
from pathlib import Path
import io

from flask import abort, current_app, g, render_template, request, url_for
from db import db
from models import ExcelPrintTemplate, InOrderPrintTemplate, OutOrderPrintTemplate
from flask_login import current_user, login_required
from werkzeug.exceptions import HTTPException

from services.print_registry import DOC_PRINT_ROLE_MAP
from services.purchase_order_access import can_read_purchase_order, purchase_order_read_required
from services.print_registry import PRINT_DOC_SPECS, doc_url_prefix, get_doc_number, print_doc_options_url, resolve_print_model
from utils import require_role

_DOCUMENTS = {
    code: (
        spec.get('url_prefix') or code,
        spec['model'],
        spec.get('own_excel_endpoint') or f'doc_print_excel_{code}',
    )
    for code, spec in PRINT_DOC_SPECS.items()
    if spec.get('model')
}


def _base_context(code, oid):
    prefix, _, download = _DOCUMENTS[code]
    query = {'template_id': request.args['template_id']} if request.args.get('template_id') else {}
    if request.args.get('show_box') == '0':
        query['show_box'] = '0'
    web_query = {'format': 'html'} if code in ('purchase_request', 'in_order', 'out_order') else {}
    return dict(
        title='单据打印',
        number='',
        templates=[],
        selected_id=request.args.get('template_id', ''),
        memory_key=code,
        has_box_numbers=False,
        show_box=(request.args.get('show_box', '1') != '0'),
        error=None,
        preview_url=f'/{prefix}/{oid}/print_preview',
        selection_url=f'/{prefix}/{oid}/print_options',
        download_url=url_for(f'document_{code}_print_file', id=oid, **query),
        fallback_download_url=url_for(download, id=oid, **query),
        web_url=url_for('print_purchase_request', id=oid, **web_query) if code == 'purchase_request'
        else f'/{prefix}/{oid}/print' + ('?format=html' if web_query else ''),
        settings_url=url_for('print_templates', target_type='document', target_code=code),
    )


def _print_context(code, oid):
    from doc_print_excel import DOC_EXCEL_PRINT_TYPES, get_disabled_print_template_ids
    from print_fill import template_file_abspath
    disabled_ids = get_disabled_print_template_ids()
    _, model_name, _ = _DOCUMENTS[code]
    model_cls = resolve_print_model(model_name)
    order = db.session.get(model_cls, oid) if model_cls is not None else None
    if order is None or (code == 'adjustment' and order.status == 'deleted'):
        abort(404)
    is_sales_out = (code == 'out_order' and getattr(order, 'business_type', None) == '销售出库')
    result = _base_context(code, oid)
    result['memory_key'] = 'sales_out' if is_sales_out else code
    result.update(
        title=(
            '销售出库（送货单）' if is_sales_out else (
                (order.business_type or ('入库单' if code == 'in_order' else '出库单'))
                if code in ('in_order', 'out_order')
                else DOC_EXCEL_PRINT_TYPES[code]['label']
            )
        ),
        number=get_doc_number(order, code, fallback=str(oid)),
    )
    center_records = []
    records = []
    if is_sales_out:
        try:
            from services.document_detail import get_out_order_box_numbers
            result['has_box_numbers'] = bool(get_out_order_box_numbers(order))
        except Exception:
            result['has_box_numbers'] = False
        result['settings_url'] = url_for('print_templates', target_type='document', target_code='sales_out')
        sales_query = ExcelPrintTemplate.query.filter_by(
            target_type='document', target_code='sales_out', template_type='excel'
        )
        if disabled_ids:
            sales_query = sales_query.filter(~ExcelPrintTemplate.id.in_(disabled_ids))
        records = sales_query.order_by(
            ExcelPrintTemplate.is_default.desc(), ExcelPrintTemplate.id.asc()
        ).all()
        if records:
            for record in records:
                path = template_file_abspath(record.excel_template_path, current_app.static_folder)
                result['templates'].append(dict(
                    id=record.id, name=record.name, is_default=bool(record.is_default),
                    available=bool(path and Path(path).is_file()),
                ))
        else:
            # 只读兜底：未预先初始化数据库记录时直接提供双送货单内置样式选择（不写库）
            result['templates'].append(dict(id='builtin:sales_out_6', name='送货单（6行短版）', is_default=True, available=True))
            result['templates'].append(dict(id='builtin:sales_out_25', name='送货单（A4整页25行）', is_default=False, available=True))
        legacy_records = OutOrderPrintTemplate.query.filter_by(template_type='excel').order_by(
            OutOrderPrintTemplate.is_default.desc(), OutOrderPrintTemplate.updated_at.desc()
        ).all()
        for record in legacy_records:
            fname = (record.excel_template_path or '').replace('\\', '/').split('/')[-1]
            if fname == 'builtin_out_order_default_v2.xlsx':
                continue
            path = template_file_abspath(record.excel_template_path, current_app.static_folder)
            result['templates'].append(dict(
                id=f'legacy:{record.id}', name=f'{record.name}（旧自定义）', is_default=False,
                available=bool(path and Path(path).is_file()),
            ))
    elif code in ('in_order', 'out_order'):
        # 统一优先合并读取模板中心 ExcelPrintTemplate，同时兼容历史旧表模板
        result['settings_url'] = url_for('print_templates', target_type='document', target_code=code)
        center_q = ExcelPrintTemplate.query.filter_by(
            target_type='document', target_code=code, template_type='excel'
        )
        if disabled_ids:
            center_q = center_q.filter(~ExcelPrintTemplate.id.in_(disabled_ids))
        center_records = center_q.order_by(
            ExcelPrintTemplate.is_default.desc(), ExcelPrintTemplate.updated_at.desc()
        ).all()
        center_has_default = False
        for record in center_records:
            path = template_file_abspath(record.excel_template_path, current_app.static_folder)
            avail = bool(path and Path(path).is_file())
            if record.is_default and avail:
                center_has_default = True
            result['templates'].append(dict(
                id=f'center:{record.id}', name=record.name, is_default=bool(record.is_default),
                available=avail,
            ))
        legacy_model = InOrderPrintTemplate if code == 'in_order' else OutOrderPrintTemplate
        records = legacy_model.query.filter_by(template_type='excel').order_by(
            legacy_model.is_default.desc(), legacy_model.updated_at.desc()
        ).all()
        for record in records:
            path = template_file_abspath(record.excel_template_path, current_app.static_folder)
            result['templates'].append(dict(
                id=record.id,
                name=record.name,
                is_default=(bool(record.is_default) and not center_has_default),
                available=bool(path and Path(path).is_file()),
            ))
    else:
        query = ExcelPrintTemplate.query.filter_by(target_type='document', target_code=code, template_type='excel')
        if disabled_ids:
            query = query.filter(~ExcelPrintTemplate.id.in_(disabled_ids))
        records = query.order_by(ExcelPrintTemplate.is_default.desc(), ExcelPrintTemplate.updated_at.desc()).all()
        for record in records:
            path = template_file_abspath(record.excel_template_path, current_app.static_folder)
            result['templates'].append(dict(
                id=record.id, name=record.name, is_default=bool(record.is_default),
                available=bool(path and Path(path).is_file()),
            ))

    raw = request.args.get('template_id', '').strip()
    if raw:
        if is_sales_out and raw in ('builtin:sales_out_6', 'builtin:sales_out_25'):
            chosen = next((t for t in result['templates'] if str(t['id']) == raw), None)
            result['template_name'] = chosen['name'] if chosen else ('送货单（6行短版）' if raw.endswith('_6') else '送货单（A4整页25行）')
            return result
        if code in ('in_order', 'out_order') and not is_sales_out and raw.startswith('center:') and raw[7:].isdigit():
            chosen = next((t for t in result['templates'] if str(t['id']) == raw), None)
            if chosen is None:
                raise ValueError('所选模板不属于当前单据类型，请重新选择')
            if not chosen['available']:
                raise ValueError('所选模板文件不可用，请在模板设置中修复后重试')
            result['template_name'] = chosen['name']
            selected = next(t for t in center_records if t.id == int(raw[7:]))
            result['selected_path'] = template_file_abspath(selected.excel_template_path, current_app.static_folder)
            return result
        if is_sales_out and raw.startswith('legacy:') and raw[7:].isdigit():
            chosen = next((t for t in result['templates'] if str(t['id']) == raw), None)
            if chosen is None:
                raise ValueError('所选模板不属于当前单据类型，请重新选择')
            if not chosen['available']:
                raise ValueError('所选模板文件不可用，请在模板设置中修复后重试')
            result['template_name'] = chosen['name']
            leg = db.session.get(OutOrderPrintTemplate, int(raw[7:]))
            result['selected_path'] = template_file_abspath(leg.excel_template_path, current_app.static_folder) if leg else None
            return result
        if not raw.isdigit() or int(raw) <= 0:
            raise ValueError('打印模板参数不正确，请重新选择')
        chosen = next((t for t in result['templates'] if str(t['id']) == raw), None)
        if chosen is None:
            if is_sales_out:
                leg = OutOrderPrintTemplate.query.filter_by(id=int(raw), template_type='excel').first()
                if leg is not None:
                    path = template_file_abspath(leg.excel_template_path, current_app.static_folder)
                    if not (path and Path(path).is_file()):
                        raise ValueError('所选模板文件不可用，请在模板设置中修复后重试')
                    result['template_name'] = leg.name
                    result['selected_path'] = path
                    return result
            raise ValueError('所选模板不属于当前单据类型，请重新选择')
        if not chosen['available']:
            raise ValueError('所选模板文件不可用，请在模板设置中修复后重试')
        result['template_name'] = chosen['name']
        selected = next(t for t in records if t.id == int(raw))
        result['selected_path'] = template_file_abspath(selected.excel_template_path, current_app.static_folder)
    else:
        default_tpl = next((t for t in result['templates'] if t['is_default'] and t['available']), None)
        result['template_name'] = default_tpl['name'] if default_tpl else '默认版式'
        if default_tpl and (is_sales_out or str(default_tpl['id']).startswith('center:')):
            result['selected_id'] = str(default_tpl['id'])
            dl_q = {'template_id': str(default_tpl['id'])}
            if request.args.get('show_box') == '0':
                dl_q['show_box'] = '0'
            result['download_url'] = url_for(f'document_{code}_print_file', id=oid, **dl_q)
    return result


def _make_document_print_view(app, code, preview, download=False):
    def _view(id):
        context = _base_context(code, id)
        try:
            context = _print_context(code, id)
            if preview or download:
                from services.document_excel_preview import build_document_excel_preview
                from print_fill import validate_template_file
                if context.get('selected_path'):
                    selected = Path(context['selected_path'])
                    if selected.stat().st_size > 10 * 1024 * 1024:
                        raise ValueError('模板文件不能超过 10MB，请精简后打印')
                    error = validate_template_file(selected.read_bytes())
                    if error:
                        raise ValueError(error)
                previous = getattr(g, 'document_excel_layout', False)
                g.document_excel_layout = True
                try:
                    response = app.make_response(app.view_functions[_DOCUMENTS[code][2]](id))
                finally:
                    g.document_excel_layout = previous
                if download:
                    if response.status_code != 200 or 'spreadsheetml' not in response.mimetype:
                        err_msg = 'Excel打印文件生成失败，请检查所选模板后重试'
                        try:
                            response.direct_passthrough = False
                            err_json = response.get_json(silent=True) or {}
                            if err_json.get('msg'):
                                err_msg = str(err_json['msg'])
                        finally:
                            response.close()
                        raise ValueError(err_msg)
                    response.headers['Cache-Control'] = 'no-store'
                    return response
                try:
                    if response.status_code != 200 or 'spreadsheetml' not in response.mimetype:
                        raise ValueError('Excel打印文件生成失败，请检查所选模板后重试')
                    response.direct_passthrough = False
                    context['pages'] = build_document_excel_preview(io.BytesIO(response.get_data()))
                finally:
                    response.close()
        except ValueError as exc:
            context['error'] = str(exc)
            status = 400
        except HTTPException:
            raise
        except Exception:
            app.logger.exception('单据Excel打印预览失败：%s/%s', code, id)
            context['error'] = '打印预览生成失败，请检查模板后重试'
            status = 500
        else:
            status = 200
        result = app.make_response((
            render_template('document_excel_preview.html' if preview else 'document_print_options.html', **context),
            status,
        ))
        result.headers['Cache-Control'] = 'no-store'
        return result
    return _view


def can_print_document(code):
    """模板和通用打印路由共用注册表；模板宏不依赖调用页传角色。"""
    role = getattr(current_user, 'role', None)
    if role == 'admin':
        return True
    if code == 'purchase_order':
        return can_read_purchase_order(current_user)
    return role in DOC_PRINT_ROLE_MAP.get(code, ('warehouse', 'finance'))


def _check_generic_print_role(code):
    if not can_print_document(code):
        abort(403)


def register_document_print_routes(app):
    """Register generic + legacy-compatible selection, preview and download routes for every registered document."""
    for code, (prefix, _, _) in _DOCUMENTS.items():
        for preview, download, suffix in ((False, False, 'print_options'), (True, False, 'print_preview'), (True, True, 'print_file')):
            view = _make_document_print_view(app, code, preview, download)
            if code == 'purchase_order':
                view = purchase_order_read_required(view)
            elif code in ('in_order', 'out_order'):
                view = require_role('warehouse', 'finance', 'purchase', 'production', 'sales')(view)
            else:
                roles = DOC_PRINT_ROLE_MAP.get(code, ('warehouse', 'finance'))
                view = require_role(*roles)(view)
            view = login_required(view)
            app.add_url_rule(
                f'/{prefix}/<int:id>/{suffix}',
                endpoint=f'document_{code}_{suffix}',
                view_func=view,
                methods=['GET'],
            )

    # 全系统通用泛型打印入口：以后新增任何单据，只需在 print_registry.py 声明即可直接打印，0 新增路由
    @app.route('/print/doc/<doc_code>/<int:id>/options', endpoint='generic_document_print_options')
    @login_required
    def generic_document_print_options(doc_code, id):
        if doc_code not in _DOCUMENTS:
            abort(404)
        _check_generic_print_role(doc_code)
        return _make_document_print_view(app, doc_code, preview=False, download=False)(id)

    @app.route('/print/doc/<doc_code>/<int:id>/preview', endpoint='generic_document_print_preview')
    @login_required
    def generic_document_print_preview(doc_code, id):
        if doc_code not in _DOCUMENTS:
            abort(404)
        _check_generic_print_role(doc_code)
        return _make_document_print_view(app, doc_code, preview=True, download=False)(id)

    @app.route('/print/doc/<doc_code>/<int:id>/excel', endpoint='generic_document_print_excel')
    @login_required
    def generic_document_print_excel(doc_code, id):
        if doc_code not in _DOCUMENTS:
            abort(404)
        _check_generic_print_role(doc_code)
        return _make_document_print_view(app, doc_code, preview=True, download=True)(id)

    app.jinja_env.globals['can_print_document'] = can_print_document

    @app.context_processor
    def _inject_print_url_helpers():
        return {'print_doc_options_url': print_doc_options_url}

    # 为遗留老版 /<prefix>/<id>/print HTML 打印端点统一补齐与 DOC_PRINT_ROLE_MAP 一致的角色读权限
    _LEGACY_HTML_PRINT_ENDPOINTS = {
        'print_adjustment': 'adjustment',
        'print_after_sale_out': 'after_sale_out',
        'print_bom': 'bom',
        'print_single_check': 'check',
        'print_purchase_request': 'purchase_request',
        'print_single_requisition': 'requisition',
        'print_sales_order': 'sales_order',
        'print_subcontract': 'subcontract',
        'print_subcontract_issue': 'subcontract_issue',
        'print_subcontract_receive': 'subcontract_receive',
        'print_single_transfer': 'transfer',
        'work_order_print': 'work_order',
    }

    @app.before_request
    def _enforce_legacy_html_print_roles():
        code = _LEGACY_HTML_PRINT_ENDPOINTS.get(request.endpoint or '')
        if not code:
            return None
        if not current_user.is_authenticated:
            return None
        if getattr(current_user, 'role', None) == 'admin':
            return None
        allowed = DOC_PRINT_ROLE_MAP.get(code, ('warehouse', 'finance'))
        if getattr(current_user, 'role', None) not in allowed:
            abort(403)
        return None
