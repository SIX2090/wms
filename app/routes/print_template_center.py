"""统一 Excel 打印模板中心（PRINT-TEMPLATE-F01/F03/F04）。

所有单据、列表、报表、标签的 Excel 打印模板统一在此管理与在线设计
（参考简道云打印模板）：
- 列表/筛选/上传/下载/设默认/删除（F01/F03）；
- 每张模板「在线编辑」跳转 /global_print_template/<id>/edit 网格编辑器（F02）；
- 「在线新建」免上传：按注册表/报表列定义复制内置模板生成新模板并直达
  在线编辑器（F04 A5）；
- 业务编码按模板分类联动（单据 10 种 / 列表 / 报表 report_* / 标签）。
"""
from __future__ import annotations

import os
import re
import shutil
from datetime import datetime
from typing import Literal
from uuid import uuid4

from flask import jsonify, redirect, render_template, request, send_file, url_for
from flask_login import login_required
from pydantic import BaseModel, Field, field_validator

from db import db
from print_template_files import _discard_unreferenced_template_file

TARGET_TYPES = {
    'document': '单据打印',
    'list': '列表打印',
    'report': '报表打印',
    'label': '标签打印',
}

_TARGET_CODE_RE = re.compile(r'^[a-z0-9_]{1,80}$')


def _model():
    from app import ExcelPrintTemplate
    return ExcelPrintTemplate


def _code_options():
    """各分类可选业务编码（上传/在线新建表单联动）。"""
    from doc_print_excel import (DOC_EXCEL_PRINT_TYPES,
                                 LABEL_EXCEL_PRINT_TYPES,
                                 TABLE_EXCEL_PRINT_TYPES)
    options = {key: [] for key in TARGET_TYPES}
    for code, spec in DOC_EXCEL_PRINT_TYPES.items():
        options['document'].append({'code': code, 'label': spec['label']})
    for code, spec in TABLE_EXCEL_PRINT_TYPES.items():
        options[spec['target_type']].append(
            {'code': code, 'label': spec['label']})
    for code, spec in LABEL_EXCEL_PRINT_TYPES.items():
        options['label'].append({'code': code, 'label': spec['label']})
    try:
        from app import REPORT_DEFINITIONS
        for rtype, definition in REPORT_DEFINITIONS.items():
            options['report'].append({
                'code': f'report_{rtype}', 'label': definition['title']})
    except Exception:  # noqa: BLE001 报表定义不可达时仅缺联动选项
        pass
    return options


def _is_registered_code(target_type, target_code):
    """校验业务编码在该分类下已注册（内置模板可生成）。"""
    from doc_print_excel import (DOC_EXCEL_PRINT_TYPES,
                                 LABEL_EXCEL_PRINT_TYPES,
                                 TABLE_EXCEL_PRINT_TYPES)
    if target_type == 'document':
        return target_code in DOC_EXCEL_PRINT_TYPES
    if target_type == 'label':
        return target_code in LABEL_EXCEL_PRINT_TYPES
    if target_type == 'list':
        return target_code in TABLE_EXCEL_PRINT_TYPES and \
            TABLE_EXCEL_PRINT_TYPES[target_code]['target_type'] == 'list'
    if target_type == 'report':
        if target_code in TABLE_EXCEL_PRINT_TYPES:
            return TABLE_EXCEL_PRINT_TYPES[target_code]['target_type'] == 'report'
        return target_code.startswith('report_')
    return False


class CreateBlankTemplateRequest(BaseModel):
    """在线新建模板请求（A8 pydantic 校验）。"""
    name: str
    target_type: str
    target_code: str

    @field_validator('name')
    @classmethod
    def validate_name(cls, v: str) -> str:
        v = (v or '').strip()
        if not v or len(v) > 100:
            raise ValueError('模板名称必填且不超过 100 字')
        return v

    @field_validator('target_type')
    @classmethod
    def validate_target_type(cls, v: str) -> str:
        v = (v or '').strip()
        if v not in TARGET_TYPES:
            raise ValueError('模板分类不合法')
        return v

    @field_validator('target_code')
    @classmethod
    def validate_target_code(cls, v: str) -> str:
        v = (v or '').strip()
        if not _TARGET_CODE_RE.match(v):
            raise ValueError('业务编码只能包含小写字母、数字和下划线')
        return v


class TemplateNameRequest(BaseModel):
    action: Literal['save_as', 'rename']
    name: str
    template_id: int | None = Field(default=None, gt=0, strict=True)
    builtin: Literal['purchase_request', 'material_label', 'sales_out', 'sales_out_25'] | None = None
    expected_name: str | None = None
    created_at: str = ''

    @field_validator('name')
    @classmethod
    def validate_name(cls, v: str) -> str:
        v = v.strip()
        if not v or len(v) > 100 or any(ord(c) < 32 for c in v):
            raise ValueError('请填写 1 到 100 字的单行模板名称')
        return v


def _report_columns_for_blank(report_type):
    """取报表列定义用于生成内置模板；失败返回 None。"""
    try:
        from app import (REPORT_DEFINITIONS, Warehouse, _build_report_payload,
                         get_default_warehouse)
        if report_type not in REPORT_DEFINITIONS:
            return None
        warehouse = get_default_warehouse() or Warehouse.query.filter_by(
            status='active').first()
        filters = {
            'start_date': None, 'end_date': None,
            'warehouse_id': warehouse.id if warehouse else 0,
            'warehouse': warehouse.name if warehouse else '',
            'warehouse_code': '', 'business_type': '', 'material_code': '',
            'supplier_id': 0, 'supplier': '', 'customer': '', 'status': '',
            'sort_field': '', 'sort_order': 'asc', 'page': 1, 'page_size': 1,
            'hide_zero': False, 'export': '',
        }
        payload = _build_report_payload(report_type, filters)
        return payload['title'], payload['columns']
    except Exception:  # noqa: BLE001 列定义不可达时由调用方给指引
        return None


def _blank_source_path(target_type, target_code, static_folder):
    """在线新建的源模板绝对路径；无法生成返回 None。"""
    from doc_print_excel import (DOC_EXCEL_PRINT_TYPES,
                                 LABEL_EXCEL_PRINT_TYPES,
                                 TABLE_EXCEL_PRINT_TYPES,
                                 _builtin_filename, _builtin_template_abspath,
                                 generate_report_builtin_template)
    if target_code in DOC_EXCEL_PRINT_TYPES \
            or target_code in TABLE_EXCEL_PRINT_TYPES \
            or target_code in LABEL_EXCEL_PRINT_TYPES:
        return _builtin_template_abspath(static_folder, target_code)
    if target_type == 'report' and target_code.startswith('report_'):
        report_type = target_code[len('report_'):]
        candidate = os.path.join(static_folder, 'uploads', 'print_templates',
                                 _builtin_filename(target_code))
        if os.path.exists(candidate):
            return candidate
        meta = _report_columns_for_blank(report_type)
        if not meta:
            return None
        title, columns = meta
        content = generate_report_builtin_template(title, columns)
        if content is None:
            return None
        os.makedirs(os.path.dirname(candidate), exist_ok=True)
        with open(candidate, 'wb') as f:
            f.write(content.read())
        return candidate
    return None


def _apply_template_name(app, req):
    from app import log_audit, log_operation
    from doc_print_excel import generate_builtin_template, resolve_template_file_for_read
    from print_fill import template_file_abspath

    model = _model()
    original = None
    if req.template_id:
        original = db.session.get(model, req.template_id)
        if not original or original.target_type not in ('label', 'document', 'report'):
            return jsonify(status='error', msg='模板不存在，请刷新列表'), 404
        created = original.created_at.isoformat() if original.created_at else ''
        if original.name != req.expected_name or created != req.created_at:
            return jsonify(status='error', msg='模板已变更，请刷新列表后重试'), 409
        category, code = original.target_type, original.target_code
    else:
        code = req.builtin
        category = 'label' if code == 'material_label' else 'document'
        if code == 'sales_out_25':
            code = 'sales_out'
    group = model.query.filter_by(target_type=category, target_code=code)
    if group.filter(db.func.trim(model.name) == req.name).first():
        return jsonify(status='error', msg='该业务已有同名模板，请换一个名称'), 409

    copying = req.action == 'save_as'
    created_path = None
    try:
        if copying:
            if original:
                path = resolve_template_file_for_read(original, app.static_folder)
                if not path or not os.path.isfile(path):
                    return jsonify(status='error', msg='源模板文件不存在，无法另存为'), 404
                source = open(path, 'rb')
            else:
                source = generate_builtin_template(req.builtin)
                if source is None:
                    return jsonify(status='error', msg='内置版式暂不可用'), 404
            with source:
                url = f'/static/uploads/print_templates/custom_{uuid4().hex}.xlsx'
                dest = template_file_abspath(url, app.static_folder)
                if not dest:
                    raise ValueError('模板保存路径不可用')
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, 'xb') as output:
                    created_path = url
                    shutil.copyfileobj(source, output)
            # 单据和标签在未指定默认时按最近更新取首条。固定原选择，避免副本抢占。
            # 报表在无默认时使用动态内置版式，保留该行为。
            previous = group.order_by(model.is_default.desc(), model.updated_at.desc()).first()
            if category in ('label', 'document') and previous and not previous.is_default:
                previous.is_default = True
                previous.updated_at = model.updated_at
            saved = model(name=req.name, target_type=category, target_code=code,
                          template_type='excel', excel_template_path=url, is_default=False)
            db.session.add(saved)
            db.session.flush()
            result_id = saved.id
        else:
            # 仅改显示名，保留版式更新时间和无显式默认时的打印顺序。
            changed = group.filter_by(id=original.id, name=req.expected_name).update(
                {model.name: req.name, model.updated_at: model.updated_at}, synchronize_session=False)
            if not changed:
                db.session.rollback()
                return jsonify(status='error', msg='模板已变更，请刷新列表后重试'), 409
            result_id = original.id
        db.session.commit()
    except Exception:
        db.session.rollback()
        if created_path:
            _discard_unreferenced_template_file(created_path, app.static_folder)
        app.logger.exception('模板另存或重命名失败')
        return jsonify(status='error', msg='操作失败，请稍后重试'), 500

    try:
        log_operation('另存打印模板' if copying else '重命名打印模板',
                      f'{category}/{code}: {req.name}', 'print_template', result_id)
        log_audit(f'{req.action}_print_template', 'print_template', result_id,
                  target_name=req.name, old_data={'name': req.expected_name, 'source': req.template_id or code},
                  new_data={'name': req.name, 'target_type': category, 'target_code': code})
    except Exception:
        app.logger.exception('打印模板已保存，记录操作日志失败')
    return jsonify(status='success', template_id=result_id)


def register_print_template_center_routes(app):
    @app.before_request
    def _block_anonymous_print_template_static():
        from flask_login import current_user
        if (request.path or '').replace('\\', '/').startswith('/static/uploads/print_templates/'):
            if not getattr(current_user, 'is_authenticated', False):
                return jsonify({'status': 'error', 'msg': '请先登录后再下载打印模板'}), 403
        return None

    @app.route('/print_templates')
    @login_required
    def print_templates():
        from doc_print_excel import get_disabled_print_template_ids, is_builtin_template_record
        model = _model()
        target_type = (request.args.get('target_type') or '').strip()
        target_code = (request.args.get('target_code') or '').strip()
        show_inactive = (request.args.get('show_inactive') or '').strip() == '1'
        disabled_ids = get_disabled_print_template_ids()
        visible_types = {key: label for key, label in TARGET_TYPES.items() if key != 'list'}
        if target_type == 'list':
            target_type = ''
        query = model.query.filter(model.target_type != 'list')
        if not show_inactive and disabled_ids:
            query = query.filter(~model.id.in_(disabled_ids))
        if target_type in visible_types:
            query = query.filter_by(target_type=target_type)
        if target_code:
            query = query.filter_by(target_code=target_code)
        templates = query.order_by(model.target_type, model.target_code, model.is_default.desc(), model.updated_at.desc()).all()
        has_sales_out_db = any(t.target_code == 'sales_out' for t in templates)
        return render_template(
            'print_template_center.html', templates=templates,
            target_types=visible_types, selected_type=target_type,
            selected_code=target_code, show_inactive=show_inactive,
            disabled_ids=disabled_ids,
            is_builtin_template=is_builtin_template_record,
            show_sales_out_builtin=target_type in ('', 'document') and target_code in ('', 'sales_out') and not has_sales_out_db,
            show_purchase_request_builtin=target_type in ('', 'document') and target_code in ('', 'purchase_request'),
            show_material_label_builtin=target_type in ('', 'label') and target_code in ('', 'material_label'),
            code_options={key: value for key, value in _code_options().items() if key != 'list'})

    @app.route('/print_templates/builtin/<target_code>/download')
    @login_required
    def download_builtin_print_template(target_code):
        from flask import abort
        from doc_print_excel import generate_builtin_template
        output = generate_builtin_template(target_code)
        if output is None:
            abort(404)
        return send_file(output, download_name=f'{target_code}_template.xlsx', as_attachment=True,
                         mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

    @app.route('/print_templates/create_blank', methods=['POST'])
    @login_required
    def create_blank_print_template():
        """在线新建：复制内置模板生成新模板并直达在线编辑器（免本地上传）。"""
        from pydantic import ValidationError
        try:
            req = CreateBlankTemplateRequest.model_validate(
                request.form.to_dict())
        except ValidationError as e:
            return jsonify({'status': 'error', 'msg': f'参数错误：{e}'}), 400
        if not _is_registered_code(req.target_type, req.target_code):
            return jsonify({
                'status': 'error',
                'msg': '该分类下未注册此业务编码，请从下拉建议中选择'}), 400
        source = _blank_source_path(req.target_type, req.target_code,
                                    app.static_folder)
        if not source or not os.path.exists(source):
            return jsonify({
                'status': 'error',
                'msg': '内置模板暂不可用：请先在对应打印/报表页执行一次模板打印，'
                       '或改用上传 .xlsx 方式新建'}), 400
        rel_dir = os.path.join('uploads', 'print_templates')
        os.makedirs(os.path.join(app.static_folder, rel_dir), exist_ok=True)
        filename = 'custom_%s_%s.xlsx' % (
            req.target_code, datetime.now().strftime('%Y%m%d%H%M%S%f'))
        dest = os.path.join(app.static_folder, rel_dir, filename)
        try:
            shutil.copyfile(source, dest)
            model = _model()
            template = model(
                name=req.name, target_type=req.target_type,
                target_code=req.target_code, template_type='excel',
                excel_template_path=f'/static/uploads/print_templates/{filename}',
                is_default=False)
            db.session.add(template)
            db.session.commit()
            from app import log_audit, log_operation
            log_operation('新建打印模板', f'{template.target_type}/{template.target_code}: {template.name}', 'print_template', template.id)
            log_audit('create_print_template', 'print_template', template.id,
                      target_name=template.name,
                      new_data={'target_type': template.target_type, 'target_code': template.target_code, 'is_default': False})
            return redirect(f'/global_print_template/{template.id}/edit')
        except Exception:
            db.session.rollback()
            _discard_unreferenced_template_file(
                f'/static/uploads/print_templates/{filename}', app.static_folder)
            app.logger.exception('打印模板新建失败')
            return jsonify({'status': 'error', 'msg': '操作失败，请稍后重试'}), 500

    @app.route('/print_templates/name_action', methods=['POST'])
    @login_required
    def print_template_name_action():
        """2026-12-15 用户确认：允许所有已登录用户另存为和重命名打印模板（仅设默认/停用/删除限管理员和仓管）。"""
        from pydantic import ValidationError
        from routes.print_template_editor import _get_template_edit_lock

        try:
            req = TemplateNameRequest.model_validate(request.get_json(silent=True))
        except ValidationError:
            return jsonify(status='error', msg='请检查操作并填写 1 到 100 字的单行模板名称'), 400
        if bool(req.template_id) == bool(req.builtin) or (req.builtin and req.action != 'save_as'):
            return jsonify(status='error', msg='请选择有效模板，内置版式仅可另存为'), 400
        # 同一服务内串行查重和落库，读取已保存文件时与在线编辑共用锁。
        with _get_template_edit_lock('template_names', 0), _get_template_edit_lock('global', req.template_id or 0):
            return _apply_template_name(app, req)

    @app.route('/print_templates/upload', methods=['POST'])
    @login_required
    def upload_print_template():
        model = _model()
        name = (request.form.get('name') or '').strip()
        target_type = (request.form.get('target_type') or '').strip()
        target_code = (request.form.get('target_code') or '').strip()
        upload = request.files.get('excel_file')
        if not name or target_type not in TARGET_TYPES or not target_code:
            return jsonify({'status': 'error', 'msg': '请完整填写模板名称、模板分类和业务编码'}), 400
        # PC-P2-03：上传模板同样校验 target_code 合法性，防止任意未注册编码写入模板表
        if not (_is_registered_code(target_type, target_code)
                or (target_type == 'document' and target_code in ('in_order', 'out_order'))):
            return jsonify({'status': 'error', 'msg': f'未注册的业务编码：{target_code}'}), 400
        if not upload or not upload.filename or os.path.splitext(upload.filename)[1].lower() != '.xlsx':
            return jsonify({'status': 'error', 'msg': '仅支持 .xlsx 格式'}), 400
        from print_fill import read_stream_limited, validate_template_file
        raw = read_stream_limited(upload.stream)
        if raw is None:
            return jsonify({'status': 'error', 'msg': '打印模板文件不能超过 10MB'}), 400
        error = validate_template_file(raw)
        if error:
            return jsonify({'status': 'error', 'msg': error}), 400
        upload.stream.seek(0)
        from app import save_print_template_file, log_audit, log_operation
        from flask_login import current_user
        path = ''
        try:
            path = save_print_template_file(upload, 'global', app.static_folder)
            # AUD-021：仅 admin/warehouse 允许上传时直接设为默认模板
            can_manage_default = getattr(current_user, 'role', None) in ('admin', 'warehouse')
            is_default = (request.form.get('is_default') == '1') and can_manage_default
            if is_default:
                model.query.filter_by(target_type=target_type, target_code=target_code, is_default=True).update({'is_default': False})
            template = model(name=name, target_type=target_type, target_code=target_code, template_type='excel', excel_template_path=path, is_default=is_default)
            db.session.add(template)
            db.session.commit()
            log_operation('上传打印模板', f'{target_type}/{target_code}: {name} (默认={is_default})', 'print_template', template.id)
            log_audit('upload_print_template', 'print_template', template.id,
                      target_name=name,
                      new_data={'target_type': target_type, 'target_code': target_code, 'is_default': is_default})
            return redirect(url_for('print_templates'))
        except Exception:
            db.session.rollback()
            _discard_unreferenced_template_file(path, app.static_folder)
            app.logger.exception('打印模板上传失败')
            return jsonify({'status': 'error', 'msg': '操作失败，请稍后重试'}), 500

    @app.route('/print_templates/<int:template_id>/set_default', methods=['POST'])
    @login_required
    def set_print_template_default(template_id):
        from flask_login import current_user
        from app import log_audit, log_operation
        if getattr(current_user, 'role', None) not in ('admin', 'warehouse'):
            return jsonify({'status': 'error', 'msg': '仅管理员或仓管员可设置默认打印模板'}), 403
        model = _model()
        template = db.session.get(model, template_id)
        if template is None:
            return jsonify({'status': 'error', 'msg': '模板不存在'}), 404
        old_default = model.query.filter_by(
            target_type=template.target_type, target_code=template.target_code, is_default=True
        ).first()
        old_default_id = old_default.id if old_default else None
        from doc_print_excel import set_print_template_active
        model.query.filter_by(target_type=template.target_type, target_code=template.target_code, is_default=True).update({'is_default': False})
        template.is_default = True
        set_print_template_active(template.id, True)
        db.session.commit()
        log_operation('设置默认打印模板', f'{template.target_type}/{template.target_code}: {template.name}', 'print_template', template.id)
        log_audit('set_default_print_template', 'print_template', template.id,
                  target_name=template.name,
                  old_data={'default_template_id': old_default_id},
                  new_data={'default_template_id': template.id, 'target_type': template.target_type, 'target_code': template.target_code})
        return jsonify({'status': 'success'})

    @app.route('/print_templates/<int:template_id>/download')
    @login_required
    def download_print_template(template_id):
        import io as _io
        model = _model()
        template = db.session.get(model, template_id)
        if template is None:
            return jsonify({'status': 'error', 'msg': '模板不存在'}), 404
        from doc_print_excel import resolve_template_file_for_read
        from print_fill import sanitize_download_filename
        path = resolve_template_file_for_read(template, app.static_folder)
        if not path or not os.path.exists(path):
            return jsonify({'status': 'error', 'msg': '模板文件不存在'}), 404
        with open(path, 'rb') as fp:
            data = fp.read()
        dl_name = sanitize_download_filename(template.name, default=f'template_{template_id}') + '.xlsx'
        return send_file(
            _io.BytesIO(data), as_attachment=True, download_name=dl_name,
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )

    @app.route('/print_templates/<int:template_id>/toggle_active', methods=['POST'])
    @login_required
    def toggle_print_template_active(template_id):
        from flask_login import current_user
        from pydantic import BaseModel as _PydanticBaseModel, ValidationError as _PydanticValidationError
        from app import log_audit, log_operation
        if getattr(current_user, 'role', None) not in ('admin', 'warehouse'):
            return jsonify({'status': 'error', 'msg': '仅管理员或仓管员可停用或启用打印模板'}), 403

        class _ToggleActivePayload(_PydanticBaseModel):
            is_active: bool | None = None

        raw_body = request.get_json(silent=True) or {}
        try:
            parsed = _ToggleActivePayload(**(raw_body if isinstance(raw_body, dict) else {}))
        except _PydanticValidationError:
            return jsonify({'status': 'error', 'msg': '停用/启用参数格式不正确'}), 400
        model = _model()
        template = db.session.get(model, template_id)
        if template is None:
            return jsonify({'status': 'error', 'msg': '模板不存在'}), 404
        from doc_print_excel import is_print_template_active, set_print_template_active
        old_active = is_print_template_active(template.id)
        new_active = (not old_active) if parsed.is_active is None else bool(parsed.is_active)
        set_print_template_active(template.id, new_active)
        if not new_active and template.is_default:
            template.is_default = False
        db.session.commit()
        action = '启用打印模板' if new_active else '停用打印模板'
        log_operation(action, f'{template.target_type}/{template.target_code}: {template.name}', 'print_template', template.id)
        log_audit('toggle_print_template_active', 'print_template', template.id,
                  target_name=template.name,
                  old_data={'is_active': old_active},
                  new_data={'is_active': new_active})
        return jsonify({'status': 'success', 'is_active': new_active})

    @app.route('/print_templates/<int:template_id>/delete', methods=['POST'])
    @login_required
    def delete_print_template_center(template_id):
        from flask_login import current_user
        from app import log_audit, log_operation
        from doc_print_excel import is_builtin_template_record
        if getattr(current_user, 'role', None) not in ('admin', 'warehouse'):
            return jsonify({'status': 'error', 'msg': '仅管理员或仓管员可删除打印模板'}), 403
        model = _model()
        template = db.session.get(model, template_id)
        if template is None:
            return jsonify({'status': 'error', 'msg': '模板不存在'}), 404
        if is_builtin_template_record(template):
            return jsonify({'status': 'error', 'msg': '内置出厂基准模板不可物理删除；如需隐藏请点击「停用」，如需修改请点「另存为」'}), 400
        path = template.excel_template_path
        tpl_meta = {
            'id': template.id, 'name': template.name,
            'target_type': template.target_type, 'target_code': template.target_code,
            'is_default': bool(template.is_default),
        }
        from doc_print_excel import set_print_template_active
        try:
            db.session.delete(template)
            set_print_template_active(template_id, True)
            db.session.commit()
        except Exception:
            db.session.rollback()
            app.logger.exception('打印模板删除失败')
            return jsonify({'status': 'error', 'msg': '操作失败，请稍后重试'}), 500
        _discard_unreferenced_template_file(path, app.static_folder)
        log_operation('删除打印模板', f'{tpl_meta["target_type"]}/{tpl_meta["target_code"]}: {tpl_meta["name"]}', 'print_template', tpl_meta['id'])
        log_audit('delete_print_template', 'print_template', tpl_meta['id'],
                  target_name=tpl_meta['name'], old_data=tpl_meta, new_data=None)
        return jsonify({'status': 'success'})
