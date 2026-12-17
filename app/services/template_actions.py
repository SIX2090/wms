"""打印模板检索、新增、默认切换和删除。"""

import os

from flask import current_app, jsonify, request
from flask_login import current_user

from core.audit import log_operation
from core.responses import api_error
from db import db
from services.master_filters import _apply_master_order, _get_master_list_filters
from services.operation_history import log_audit
from utils import save_print_template_file


def _print_template_query_from_args(model):
    search, status_filter, sort_by, sort_order = _get_master_list_filters('created_at')
    type_filter = (request.args.get('type') or '').strip()
    if status_filter not in ('default', 'normal'):
        status_filter = ''
    # 打印模板仅允许 Excel，类型过滤只接受 excel
    if type_filter != 'excel':
        type_filter = ''
    allowed_sorts = {'name', 'template_type', 'is_default', 'created_at', 'updated_at'}
    query = model.query
    if search:
        search_like = f'%{search}%'
        search_lower = search.lower()
        conditions = [
            model.name.like(search_like),
            model.template_type.like(search_like),
        ]
        if search_lower in {'默认', 'default'}:
            conditions.append(model.is_default.is_(True))
        if search_lower in {'普通', 'normal', '非默认'}:
            conditions.append(model.is_default.is_(False))
        if search_lower in {'excel', '表格', '电子表格'}:
            conditions.append(model.template_type == 'excel')
        if search_lower in {'html', '网页'}:
            conditions.append(model.template_type == 'html')
        query = query.filter(db.or_(*conditions))
    if status_filter == 'default':
        query = query.filter(model.is_default.is_(True))
    elif status_filter == 'normal':
        query = query.filter(model.is_default.is_(False))
    if type_filter:
        query = query.filter(model.template_type == type_filter)
    query, sort_by = _apply_master_order(query, model, sort_by, sort_order, allowed_sorts, 'created_at')
    if sort_by != 'is_default':
        query = query.order_by(model.is_default.desc())
    return query, {'search': search, 'status': status_filter, 'type': type_filter}, sort_by, sort_order


def create_print_template(model, prefix):
    # 打印模板仅允许 Excel：忽略前端传入的 template_type/html_content，
    # 一律按 Excel 模板保存，杜绝 HTML 模板（防存储型 XSS 且统一为 Excel 版式）。
    name = (request.form.get('name') or '').strip()
    template_type = 'excel'
    # AUD-021：仅 admin/warehouse 允许上传时直接设为默认模板；严格真值解析防止 '0'/'false' 误判为 True
    raw_default = (request.form.get('is_default') or '').strip().lower() in ('1', 'true', 'yes', 'on')
    can_manage_default = getattr(current_user, 'role', None) in ('admin', 'warehouse')
    is_default = raw_default and can_manage_default

    if not name:
        return api_error('Template name is required')

    excel_file = request.files.get('excel_file')
    if not excel_file or not excel_file.filename:
        return api_error('Excel template file is required')

    # 仅接受 .xlsx：.xls（OLE 格式，openpyxl 无法解析）与其他格式一律拒绝
    ext = os.path.splitext(excel_file.filename)[1].lower()
    if ext != '.xlsx':
        return api_error('仅支持 .xlsx 格式的 Excel 模板（.xls/HTML 等其他格式不支持）')

    # 内容校验：损坏/超大(含解压炸弹)/非法占位符在上传即拒绝，而非打印时静默出错
    from print_fill import validate_template_file
    raw = excel_file.read()
    excel_file.stream.seek(0)
    validate_msg = validate_template_file(raw)
    if validate_msg:
        return api_error(validate_msg)

    excel_template_path = ''
    from print_template_files import _discard_unreferenced_template_file
    html_template_content = ''

    try:
        excel_template_path = save_print_template_file(excel_file, prefix, current_app.static_folder)
        if is_default:
            for template in model.query.filter_by(is_default=True).all():
                template.is_default = False

        template = model(
            name=name,
            template_type=template_type,
            excel_template_path=excel_template_path,
            html_template_content=html_template_content,
            is_default=is_default
        )
        db.session.add(template)
        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            _discard_unreferenced_template_file(excel_template_path, current_app.static_folder)
            current_app.logger.error(f'数据库操作失败: {e}')
            return jsonify({'status': 'error', 'msg': '操作失败'}), 500
        log_operation('上传打印模板', f'{prefix}: {name} (默认={is_default})', f'{prefix}_print_template', template.id)
        log_audit('create_print_template', f'{prefix}_print_template', template.id,
                  target_name=name, new_data={'prefix': prefix, 'is_default': is_default})
        return jsonify({'status': 'success', 'id': template.id})
    except Exception as e:
        db.session.rollback()
        _discard_unreferenced_template_file(excel_template_path, current_app.static_folder)
        current_app.logger.exception('打印模板创建失败')
        return jsonify({'status': 'error', 'msg': '操作失败，请稍后重试'}), 500


def set_default_print_template(model, template_id):
    template = model.query.get_or_404(template_id)
    try:
        for current in model.query.filter_by(is_default=True).all():
            current.is_default = False
        template.is_default = True
        db.session.commit()
        return jsonify({'status': 'success'})
    except Exception as e:
        db.session.rollback()
        return api_error('操作失败，请稍后重试')


def delete_print_template(model, template_id):
    from print_template_files import _discard_unreferenced_template_file
    template = model.query.get_or_404(template_id)
    template_path = template.excel_template_path
    try:
        db.session.delete(template)
        db.session.commit()
        _discard_unreferenced_template_file(template_path, current_app.static_folder)
        return jsonify({'status': 'success'})
    except Exception as e:
        db.session.rollback()
        return api_error('操作失败，请稍后重试')
