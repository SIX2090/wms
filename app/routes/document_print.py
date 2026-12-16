"""One read-only template selection and preview flow for existing document print files."""
from pathlib import Path
import io

from flask import g,render_template,request,url_for
from flask_login import login_required
from werkzeug.exceptions import HTTPException

from routes.doc_print_excel import DOC_PRINT_ROLE_MAP, _DOC_ROUTE_MODELS
from routes.purchase_order import purchase_order_read_required
from utils import require_role

_DOCUMENTS={code:(prefix,model,f'doc_print_excel_{code}')
            for code,(prefix,model) in _DOC_ROUTE_MODELS.items()}
_DOCUMENTS.update(in_order=('in_order','InOrder','print_in_order_excel'),
                  out_order=('out_order','OutOrder','print_out_order_excel'))


def _base_context(code,oid):
    prefix,_,download=_DOCUMENTS[code]
    query={'template_id':request.args['template_id']} if request.args.get('template_id') else {}
    web_query={'format':'html'} if code in ('purchase_request','in_order','out_order') else {}
    return dict(title='单据打印',number='',templates=[],selected_id=request.args.get('template_id',''),
                memory_key=code,
                error=None,preview_url=f'/{prefix}/{oid}/print_preview',
                selection_url=f'/{prefix}/{oid}/print_options',
                download_url=url_for(f'document_{code}_print_file',id=oid,**query),
                fallback_download_url=url_for(download,id=oid,**query),
                web_url=url_for('print_purchase_request',id=oid,**web_query) if code=='purchase_request'
                         else f'/{prefix}/{oid}/print'+('?format=html' if web_query else ''),
                settings_url=url_for('print_templates', target_type='document') if code in ('in_order', 'out_order')
                             else url_for('print_templates', target_type='document', target_code=code))


def _print_context(code,oid):
    import app as w
    from doc_print_excel import DOC_EXCEL_PRINT_TYPES, get_disabled_print_template_ids
    from print_fill import template_file_abspath
    disabled_ids = get_disabled_print_template_ids()
    _,model,_=_DOCUMENTS[code];order=w.db.session.get(getattr(w,model),oid)
    if order is None or (code == 'adjustment' and order.status == 'deleted'):
        from flask import abort
        abort(404)
    is_sales_out = (code == 'out_order' and getattr(order, 'business_type', None) == '销售出库')
    result=_base_context(code,oid)
    result['memory_key'] = 'sales_out' if is_sales_out else code
    result.update(title=('销售出库（送货单）' if is_sales_out else
                  (DOC_EXCEL_PRINT_TYPES[code]['label'] if code in DOC_EXCEL_PRINT_TYPES
                  else (order.business_type or ('入库单' if code=='in_order' else '出库单')))),
                  number=next((str(getattr(order,n)) for n in ('order_no','work_order_no','request_no','check_no','transfer_no',
                              'adjustment_no','req_no','bom_no','doc_no','issue_no','receive_no') if getattr(order,n,None)),str(oid)))
    if is_sales_out:
        result['settings_url'] = url_for('print_templates', target_type='document', target_code='sales_out')
        sales_query = w.ExcelPrintTemplate.query.filter_by(
            target_type='document', target_code='sales_out', template_type='excel'
        )
        if disabled_ids:
            sales_query = sales_query.filter(~w.ExcelPrintTemplate.id.in_(disabled_ids))
        records = sales_query.order_by(
            w.ExcelPrintTemplate.is_default.desc(), w.ExcelPrintTemplate.id.asc()
        ).all()
        if records:
            for record in records:
                path = template_file_abspath(record.excel_template_path, w.app.static_folder)
                result['templates'].append(dict(id=record.id, name=record.name, is_default=bool(record.is_default),
                                                available=bool(path and Path(path).is_file())))
        else:
            # 只读兜底：未预先初始化数据库记录时直接提供双送货单内置样式选择（不写库）
            result['templates'].append(dict(id='builtin:sales_out_6', name='送货单（6行短版）', is_default=True, available=True))
            result['templates'].append(dict(id='builtin:sales_out_25', name='送货单（A4整页25行）', is_default=False, available=True))
        # 同时兼容已有 OutOrderPrintTemplate 中的自定义模板
        legacy_records = w.OutOrderPrintTemplate.query.filter_by(template_type='excel').order_by(
            w.OutOrderPrintTemplate.is_default.desc(), w.OutOrderPrintTemplate.updated_at.desc()
        ).all()
        for record in legacy_records:
            fname = (record.excel_template_path or '').replace('\\', '/').split('/')[-1]
            if fname == 'builtin_out_order_default_v2.xlsx':
                continue
            path = template_file_abspath(record.excel_template_path, w.app.static_folder)
            result['templates'].append(dict(id=f'legacy:{record.id}', name=f'{record.name}（旧自定义）', is_default=False,
                                            available=bool(path and Path(path).is_file())))
    elif code in ('in_order','out_order'):
        result['settings_url'] = url_for('print_templates', target_type='document')
        model=w.InOrderPrintTemplate if code=='in_order' else w.OutOrderPrintTemplate
        query=model.query.filter_by(template_type='excel')
        records=query.order_by(model.is_default.desc(),model.updated_at.desc()).all()
        for record in records:
            path=template_file_abspath(record.excel_template_path,w.app.static_folder)
            result['templates'].append(dict(id=record.id,name=record.name,is_default=bool(record.is_default),
                                            available=bool(path and Path(path).is_file())))
    else:
        query=w.ExcelPrintTemplate.query.filter_by(target_type='document',target_code=code,template_type='excel')
        if disabled_ids:
            query = query.filter(~w.ExcelPrintTemplate.id.in_(disabled_ids))
        records=query.order_by(w.ExcelPrintTemplate.is_default.desc(),w.ExcelPrintTemplate.updated_at.desc()).all()
        for record in records:
            path=template_file_abspath(record.excel_template_path,w.app.static_folder)
            result['templates'].append(dict(id=record.id,name=record.name,is_default=bool(record.is_default),
                                            available=bool(path and Path(path).is_file())))
    raw=request.args.get('template_id','').strip()
    if raw:
        if is_sales_out and raw in ('builtin:sales_out_6', 'builtin:sales_out_25'):
            chosen = next((t for t in result['templates'] if str(t['id']) == raw), None)
            result['template_name'] = chosen['name'] if chosen else ('送货单（6行短版）' if raw.endswith('_6') else '送货单（A4整页25行）')
            return result
        if is_sales_out and raw.startswith('legacy:') and raw[7:].isdigit():
            chosen = next((t for t in result['templates'] if str(t['id']) == raw), None)
            if chosen is None:
                raise ValueError('所选模板不属于当前单据类型，请重新选择')
            if not chosen['available']:
                raise ValueError('所选模板文件不可用，请在模板设置中修复后重试')
            result['template_name'] = chosen['name']
            leg = w.db.session.get(w.OutOrderPrintTemplate, int(raw[7:]))
            result['selected_path'] = template_file_abspath(leg.excel_template_path, w.app.static_folder) if leg else None
            return result
        if not raw.isdigit() or int(raw)<=0:raise ValueError('打印模板参数不正确，请重新选择')
        chosen=next((t for t in result['templates'] if str(t['id'])==raw),None)
        if chosen is None:
            # 兼容销售出库直接传入旧 OutOrderPrintTemplate 数字 ID
            if is_sales_out:
                leg = w.OutOrderPrintTemplate.query.filter_by(id=int(raw), template_type='excel').first()
                if leg is not None:
                    path = template_file_abspath(leg.excel_template_path, w.app.static_folder)
                    if not (path and Path(path).is_file()):
                        raise ValueError('所选模板文件不可用，请在模板设置中修复后重试')
                    result['template_name'] = leg.name
                    result['selected_path'] = path
                    return result
            raise ValueError('所选模板不属于当前单据类型，请重新选择')
        if not chosen['available']:raise ValueError('所选模板文件不可用，请在模板设置中修复后重试')
        result['template_name']=chosen['name']
        selected=next(t for t in records if t.id==int(raw))
        result['selected_path']=template_file_abspath(selected.excel_template_path,w.app.static_folder)
    else:
        default_tpl = next((t for t in result['templates'] if t['is_default'] and t['available']), None)
        result['template_name'] = default_tpl['name'] if default_tpl else '默认版式'
        if is_sales_out and default_tpl:
            result['selected_id'] = str(default_tpl['id'])
            result['download_url'] = url_for(
                f'document_{code}_print_file', id=oid, template_id=str(default_tpl['id'])
            )
    return result


def _make_document_print_view(app,code,preview,download=False):
    def _view(id):
        context=_base_context(code,id)
        try:
            context=_print_context(code,id)
            if preview or download:
                from services.document_excel_preview import build_document_excel_preview
                from print_fill import validate_template_file
                if context.get('selected_path'):
                    selected=Path(context['selected_path'])
                    if selected.stat().st_size>10*1024*1024:raise ValueError('模板文件不能超过 10MB，请精简后打印')
                    error=validate_template_file(selected.read_bytes())
                    if error:raise ValueError(error)
                previous=getattr(g,'document_excel_layout',False)
                g.document_excel_layout=True
                try:response=app.make_response(app.view_functions[_DOCUMENTS[code][2]](id))
                finally:g.document_excel_layout=previous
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
                    response.headers['Cache-Control']='no-store'
                    return response
                try:
                    if response.status_code!=200 or 'spreadsheetml' not in response.mimetype:
                        raise ValueError('Excel打印文件生成失败，请检查所选模板后重试')
                    response.direct_passthrough=False
                    context['pages']=build_document_excel_preview(io.BytesIO(response.get_data()))
                finally:response.close()
        except ValueError as exc:
            context['error']=str(exc);status=400
        except HTTPException:
            raise
        except Exception:
            app.logger.exception('单据Excel打印预览失败：%s/%s',code,id)
            context['error']='打印预览生成失败，请检查模板后重试';status=500
        else:status=200
        result=app.make_response((render_template('document_excel_preview.html' if preview else 'document_print_options.html',**context),status))
        result.headers['Cache-Control']='no-store'
        return result
    return _view


def register_document_print_routes(app):
    """Register selection and filled-workbook preview for every existing Excel print type."""
    for code,(prefix,_,_) in _DOCUMENTS.items():
        for preview,download,suffix in ((False,False,'print_options'),(True,False,'print_preview'),(True,True,'print_file')):
            view = _make_document_print_view(app, code, preview, download)
            if code == 'purchase_order':
                view = purchase_order_read_required(view)
            elif code in ('in_order', 'out_order'):
                view = require_role('warehouse', 'finance', 'purchase', 'production', 'sales')(view)
            else:
                roles = DOC_PRINT_ROLE_MAP.get(code, ('warehouse', 'finance'))
                view = require_role(*roles)(view)
            view = login_required(view)
            app.add_url_rule(f'/{prefix}/<int:id>/{suffix}',endpoint=f'document_{code}_{suffix}',
                             view_func=view,methods=['GET'])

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
        from flask import abort
        from flask_login import current_user
        if not current_user.is_authenticated:
            return None
        if getattr(current_user, 'role', None) == 'admin':
            return None
        allowed = DOC_PRINT_ROLE_MAP.get(code, ('warehouse', 'finance'))
        if getattr(current_user, 'role', None) not in allowed:
            abort(403)
        return None
