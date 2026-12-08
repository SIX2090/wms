#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 打印模板在线编辑（PRINT-TEMPLATE-F02）路由模块。
#
# 浏览器"在线修改打印模板"：把 Excel 模板序列化为 JSON 网格供前端编辑，
# 编辑完成回写模板文件。所有导入/出库（及后续其他单据）打印模板共用一个
# 内核路由，注册时指定模板模型即可。
#
# 路由：
#   GET  /{prefix}_print_template/<id>/edit   在线编辑页面
#   GET  /{prefix}_print_template/<id>/grid   读取模板网格 JSON
#   POST /{prefix}_print_template/<id>/grid   保存（覆盖）模板网格（仅 admin）
#
# 安全：
# - grid POST 走 pydantic 校验（A8），sheet/cell/值类型/占位符白名单全部校验；
# - 回写前对全部占位符做白名单校验，任何非法占位符立即 400 且不落盘（原子性）；
# - PRINT-TEMPLATE-F05-A2 起支持样式（styles）与列宽/行高回写，样式键白名单
#   校验，语义「有值=设置 / 显式 null=清除 / 缺失=保持」；
# - PRINT-TEMPLATE-F05-A3 起支持合并/取消合并（merges/unmerges），坐标用删除
#   前原始行号、删行后自动平移；del_rows 与合并区相交一律 400（防坏文件）。
from __future__ import annotations

import re

from flask import jsonify, render_template, request
from flask_login import current_user, login_required
from pydantic import Field, BaseModel, field_validator

from db import db
from utils import require_role


# ==================== pydantic 输入模型（A8） ====================

_GRID_COLOR_RE = re.compile(r'^#[0-9A-Fa-f]{6}$')
_GRID_BORDER_VALUES = frozenset({
    'thin', 'medium', 'thick', 'dashed', 'double', 'hair', 'dotted',
})


class _CellStyleModel(BaseModel):
    """单元格样式（PRINT-TEMPLATE-F05-A2）。

    语义：字段提供且有值=设置；显式 null=清除；字段缺失=保持不变
    （路由层用 exclude_unset dump 保留该语义）。
    """
    bold: bool | None = None
    italic: bool | None = None
    underline: bool | None = None
    font_name: str | None = None
    font_size: float | None = None
    font_color: str | None = None
    bg_color: str | None = None
    h_align: str | None = None
    v_align: str | None = None
    wrap: bool | None = None
    border: dict[str, str | None] | None = None

    @field_validator('font_name')
    @classmethod
    def validate_font_name(cls, v):
        if v is not None and (not v.strip() or len(v) > 30):
            raise ValueError('font_name 必须是 1-30 字符的字体名')
        return v

    @field_validator('font_size')
    @classmethod
    def validate_font_size(cls, v):
        if v is not None and not (6 <= v <= 72):
            raise ValueError('font_size 必须在 6-72 之间')
        return v

    @field_validator('font_color', 'bg_color')
    @classmethod
    def validate_color(cls, v):
        if v is not None and not _GRID_COLOR_RE.match(v):
            raise ValueError('颜色必须是 #RRGGBB 格式')
        return v

    @field_validator('h_align')
    @classmethod
    def validate_h_align(cls, v):
        if v is not None and v not in ('left', 'center', 'right'):
            raise ValueError('h_align 只支持 left/center/right')
        return v

    @field_validator('v_align')
    @classmethod
    def validate_v_align(cls, v):
        if v is not None and v not in ('top', 'center', 'bottom'):
            raise ValueError('v_align 只支持 top/center/bottom')
        return v

    @field_validator('border')
    @classmethod
    def validate_border(cls, v):
        if v is None:
            return v
        if not isinstance(v, dict):
            raise ValueError('border 必须是对象')
        unknown = set(v) - {'top', 'right', 'bottom', 'left'}
        if unknown:
            raise ValueError('不支持的边框边：%s' % '、'.join(sorted(unknown)))
        for edge, edge_style in v.items():
            if edge_style is None or edge_style == 'none':
                continue
            if edge_style not in _GRID_BORDER_VALUES:
                raise ValueError('边框样式 %s 不受支持' % edge_style)
        return v


class _MergeModel(BaseModel):
    """合并区域（PRINT-TEMPLATE-F05-A3），坐标为删除前的原始行号。"""
    row: int
    col: int
    rowspan: int
    colspan: int

    @field_validator('row', 'col', 'rowspan', 'colspan')
    @classmethod
    def validate_positive(cls, v):
        if not isinstance(v, int) or v < 1:
            raise ValueError('合并区域坐标必须是正整数')
        return v


class _PageSetupModel(BaseModel):
    size: str = 'A4'
    orient: str = 'portrait'
    w: float = Field(default=210, ge=20, le=1200, allow_inf_nan=False)
    h: float = Field(default=297, ge=20, le=1200, allow_inf_nan=False)
    mt: float = Field(default=12, ge=0, le=200, allow_inf_nan=False)
    mb: float = Field(default=12, ge=0, le=200, allow_inf_nan=False)
    ml: float = Field(default=12, ge=0, le=200, allow_inf_nan=False)
    mr: float = Field(default=12, ge=0, le=200, allow_inf_nan=False)
    scale: int = Field(default=100, ge=30, le=200)

    @field_validator('size')
    @classmethod
    def validate_size(cls, value):
        if value not in ('A4', 'A5', 'B5', 'custom'):
            raise ValueError('纸张大小无效')
        return value

    @field_validator('orient')
    @classmethod
    def validate_orientation(cls, value):
        if value not in ('portrait', 'landscape'):
            raise ValueError('纸张方向无效')
        return value


class _GridSheetModel(BaseModel):
    """一个工作表内的编辑动作。"""
    name: str
    page_setup: _PageSetupModel | None = None
    print_area: str | None = None
    upserts: list[tuple[int, int, object]] = []
    del_rows: list[int] = []
    styles: list[tuple[int, int, _CellStyleModel]] = []
    col_widths: dict[str, float | None] = {}
    row_heights: dict[str, float | None] = {}
    merges: list[_MergeModel] = []
    unmerges: list[tuple[int, int]] = []

    @field_validator('name')
    @classmethod
    def validate_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError('工作表名称不能为空')
        return v

    @field_validator('upserts', mode='before')
    @classmethod
    def validate_upserts(cls, v):
        value = v or []
        if not isinstance(value, list):
            raise ValueError('upserts 必须是数组')
        for item in value:
            if not (isinstance(item, (list, tuple)) and len(item) == 3):
                raise ValueError('每个单元格必须是 [行, 列, 值]')
            r, c = item[0], item[1]
            if not isinstance(r, int) or not isinstance(c, int):
                raise ValueError('行列坐标必须是整数')
            val = item[2]
            if val is not None and not isinstance(val, (str, int, float, bool)):
                raise ValueError('单元格值只支持字符串或数值')
        return value

    @field_validator('del_rows', mode='before')
    @classmethod
    def validate_del_rows(cls, v):
        value = v or []
        if not isinstance(value, list):
            raise ValueError('del_rows 必须是数组')
        if any(not isinstance(x, int) or x < 1 for x in value):
            raise ValueError('待删除行号必须是正整数')
        return value

    @field_validator('col_widths', 'row_heights', mode='before')
    @classmethod
    def validate_dimensions(cls, v):
        value = v or {}
        if not isinstance(value, dict):
            raise ValueError('尺寸必须是 {序号: 数值或 null} 对象')
        for k, dim in value.items():
            if not str(k).isdigit() or int(k) < 1:
                raise ValueError('尺寸序号必须是正整数')
            if dim is not None and (isinstance(dim, bool)
                                    or not isinstance(dim, (int, float)) or dim <= 0):
                raise ValueError('尺寸数值必须是正数')
        return value

    def to_engine_payload(self) -> dict:
        """转换为引擎入参；styles 按 exclude_unset 保留「缺失=保持」语义。"""
        payload = {
            'name': self.name,
            'page_setup': self.page_setup.model_dump() if self.page_setup else None,
            'upserts': [list(u) for u in self.upserts],
            'del_rows': list(self.del_rows),
            'styles': [[r, c, s.model_dump(exclude_unset=True)]
                       for (r, c, s) in self.styles],
            'col_widths': dict(self.col_widths),
            'row_heights': dict(self.row_heights),
            'merges': [m.model_dump() for m in self.merges],
            'unmerges': [list(u) for u in self.unmerges],
        }
        if 'print_area' in self.model_fields_set:
            payload['print_area'] = self.print_area
        return payload


class PrintTemplateGridRequest(BaseModel):
    """保存模板网格请求体（AUD-023：支持 expected_revision 乐观锁防并发静默覆盖）。"""
    sheets: list[_GridSheetModel] = []
    expected_revision: str | None = None


import threading as _threading
_TPL_LOCKS_GUARD = _threading.Lock()
_TPL_EDIT_LOCKS: dict[tuple[str, int], _threading.Lock] = {}


def _get_template_edit_lock(prefix: str, template_id: int) -> _threading.Lock:
    key = (str(prefix), int(template_id))
    with _TPL_LOCKS_GUARD:
        lock = _TPL_EDIT_LOCKS.get(key)
        if lock is None:
            lock = _threading.Lock()
            _TPL_EDIT_LOCKS[key] = lock
        return lock


def _compute_template_revision(template, file_path: str) -> str:
    import hashlib
    h = hashlib.sha256()
    h.update(str(getattr(template, 'excel_template_path', '') or '').encode('utf-8'))
    h.update(b'|')
    try:
        with open(file_path, 'rb') as fp:
            while True:
                chunk = fp.read(65536)
                if not chunk:
                    break
                h.update(chunk)
    except OSError:
        pass
    return h.hexdigest()[:16]


# ==================== 内核实现 ====================

_META = {
    'in_order': {'label': '入库单'},
    'out_order': {'label': '领料单/出库单'},
    'global': {'label': '通用 Excel 模板'},
}


def _model_for(prefix):
    """按前缀延迟解析模板模型（请求期才 import app，避免模块加载期循环导入）。"""
    from app import ExcelPrintTemplate, InOrderPrintTemplate, OutOrderPrintTemplate
    return {
        'in_order': InOrderPrintTemplate,
        'out_order': OutOrderPrintTemplate,
        'global': ExcelPrintTemplate,
    }.get(prefix)


def _template_scope(prefix, template):
    if prefix in ('in_order', 'out_order'):
        return prefix, ''
    return template.target_type or '', template.target_code or ''


def _template_report_columns(target_type, target_code):
    """Reuse the blank-template schema lookup for reports with generated columns."""
    if target_type != 'report' or not target_code.startswith('report_'):
        return ()
    from doc_print_excel import TABLE_EXCEL_PRINT_TYPES
    if target_code in TABLE_EXCEL_PRINT_TYPES:
        return ()
    from routes.print_template_center import _report_columns_for_blank
    result = _report_columns_for_blank(target_code[len('report_'):])
    return result[1] if result else ()


def _grid_page(prefix, template_id):
    from print_preview import build_field_catalog

    model = _model_for(prefix)
    template = db.session.get(model, template_id)
    if template is None:
        return jsonify({'status': 'error', 'msg': '模板不存在'}), 404
    target_type, target_code = _template_scope(prefix, template)
    fields = build_field_catalog(target_type, target_code,
                                 report_columns=_template_report_columns(target_type, target_code))
    return render_template(
        'print_template_editor.html',
        template_id=template.id,
        template_name=template.name,
        is_default=bool(template.is_default),
        prefix=prefix,
        template_label=_META.get(prefix, {}).get('label', ''),
        field_catalog=fields,
    )


def _grid_read(prefix, template_id):
    import os
    from app import api_error
    from doc_print_excel import resolve_template_file_for_read
    from print_fill import serialize_print_template_grid

    model = _model_for(prefix)
    template = db.session.get(model, template_id)
    if template is None:
        return api_error('模板不存在', 404)
    if not template.excel_template_path:
        return api_error('打印模板缺少 Excel 文件', 404)
    template_path = resolve_template_file_for_read(template, _static_folder())
    if not template_path or not os.path.exists(template_path):
        return api_error('打印模板文件不存在', 404)
    try:
        grid = serialize_print_template_grid(template_path)
    except Exception as e:  # noqa: BLE001 开放异常：坏文件一律 400
        return api_error(f'模板解析失败：{e}', 400)
    rev = _compute_template_revision(template, template_path)
    return jsonify({
        'status': 'success',
        'revision': rev,
        'template': {
            'id': template.id,
            'name': template.name,
            'is_default': bool(template.is_default),
            'prefix': prefix,
            'revision': rev,
        },
        'sheets': grid['sheets'],
    })


def _static_folder():
    try:
        from flask import current_app
        return current_app.static_folder
    except Exception:  # noqa: BLE001
        return None


def _preview_data(prefix, template_id):
    """打印预览示例数据（PRINT-TEMPLATE-F05-A5，GET 无需 pydantic）。"""
    from app import api_error
    from print_preview import build_preview_context

    model = _model_for(prefix)
    template = db.session.get(model, template_id)
    if template is None:
        return api_error('模板不存在', 404)
    target_type, target_code = _template_scope(prefix, template)
    try:
        context = build_preview_context(target_type, target_code,
                                        report_columns=_template_report_columns(target_type, target_code))
    except Exception as e:  # noqa: BLE001 预览数据失败不给 500 详情
        return api_error(f'预览数据生成失败：{e}', 400)
    return jsonify({
        'status': 'success',
        'context': context,
        'target_type': target_type,
        'target_code': target_code,
    })


def _grid_write(prefix, template_id):
    from datetime import datetime
    import os
    import tempfile
    from app import api_error
    from doc_print_excel import resolve_template_file_for_read
    from print_fill import apply_print_template_grid

    raw_payload = request.get_json(silent=True) or {}
    try:
        req = PrintTemplateGridRequest.model_validate(raw_payload)
    except Exception as e:  # noqa: BLE001 pydantic 统一归为 400
        return api_error(f'参数错误：{e}', 400)

    model = _model_for(prefix)
    template = db.session.get(model, template_id)
    if template is None:
        return api_error('模板不存在', 404)
    from flask_login import current_user
    if getattr(template, 'is_default', False) and getattr(current_user, 'role', None) not in ('admin', 'warehouse'):
        return api_error('默认打印模板仅限管理员或仓管修改，请新建自定义副本后编辑', 403)
    if not template.excel_template_path:
        return api_error('打印模板缺少 Excel 文件', 404)
    static_root = _static_folder()
    source_path = resolve_template_file_for_read(template, static_root)
    if not source_path or not os.path.exists(source_path):
        return api_error('打印模板文件不存在', 404)

    # 若记录仍指向共享 builtin_* 内置文件，保存时自动转存为该记录专属副本：
    # 1) 不污染共享内置源文件；2) 存量库旧 builtin_*_default.xlsx 指针立刻转为自定义生效。
    sheets_data = [s.to_engine_payload() for s in req.sheets]
    if not sheets_data:
        return api_error('没有需要保存的内容', 400)

    edit_lock = _get_template_edit_lock(prefix, template.id)
    with edit_lock:
        db.session.refresh(template)
        current_source = resolve_template_file_for_read(template, static_root)
        if not current_source or not os.path.exists(current_source):
            return api_error('打印模板文件不存在', 404)
        current_rev = _compute_template_revision(template, current_source)
        has_rev_key = isinstance(raw_payload, dict) and 'expected_revision' in raw_payload
        if (has_rev_key and not (req.expected_revision or '').strip()) or (req.expected_revision and req.expected_revision != current_rev):
            return api_error('该模板已被其他用户更新，请刷新后重新编辑再保存', 409)

        new_url_path = None
        cur_url = (template.excel_template_path or '').strip()
        if cur_url.startswith('/static/uploads/print_templates/builtin_') and static_root:
            code = getattr(template, 'target_code', None) or prefix
            safe_code = re.sub(r'[^a-zA-Z0-9_]', '_', str(code))[:40] or 'tpl'
            filename = f'custom_{safe_code}_{template.id}_{datetime.now().strftime("%Y%m%d%H%M%S%f")}.xlsx'
            rel_dir = os.path.join('uploads', 'print_templates')
            os.makedirs(os.path.join(static_root, rel_dir), exist_ok=True)
            template_path = os.path.join(static_root, rel_dir, filename)
            new_url_path = f'/static/uploads/print_templates/{filename}'
        else:
            template_path = current_source

        tmp_path = None
        try:
            fd, tmp_path = tempfile.mkstemp(
                prefix='.tmpl_', suffix='.xlsx',
                dir=os.path.dirname(template_path),
            )
            os.close(fd)
            with open(tmp_path, 'wb') as f:
                f.write(apply_print_template_grid(current_source, sheets_data).read())
            import gc as _gc
            import time as _time
            _replace_err = None
            for _attempt in range(6):
                try:
                    os.replace(tmp_path, template_path)
                    _replace_err = None
                    break
                except OSError as _oe:
                    _replace_err = _oe
                    if getattr(_oe, 'winerror', None) not in (5, 13, 32):
                        raise
                    if _attempt < 5:
                        _gc.collect()
                        _time.sleep(0.05 * (2 ** _attempt))
            if _replace_err is not None:
                raise _replace_err
            tmp_path = None
        except ValueError as e:
            return api_error(str(e), 400)
        except Exception as e:  # noqa: BLE001 写盘失败统一 500
            from app import app as _app
            _app.logger.error(f'打印模板在线保存失败: {e}')
            return api_error('保存失败，请稍后重试', 500)
        finally:
            if tmp_path and os.path.exists(tmp_path):
                os.remove(tmp_path)

        if new_url_path:
            template.excel_template_path = new_url_path
        template.updated_at = db.func.now()
        db.session.commit()
        new_rev = _compute_template_revision(template, template_path)
        try:
            from app import log_audit, log_operation
            log_operation('编辑打印模板', f'在线编辑模板：{template.name}', f'{prefix}_print_template', template.id)
            log_audit(
                'edit_print_template', f'{prefix}_print_template', template.id,
                target_name=template.name,
                old_data={'revision': current_rev},
                new_data={'revision': new_rev, 'path': template.excel_template_path},
            )
        except Exception:
            pass
        return jsonify({'status': 'success', 'msg': '模板已更新', 'revision': new_rev})


def register_print_template_editor_routes(app):
    """注册所有打印模板的在线编辑路由（入库/出库/全局）。

    按用户 2026-12-07 拍板：允许所有已登录用户在线编辑 Excel 打印模板。
    """
    for prefix in ('in_order', 'out_order', 'global'):
        _install(app, prefix)


def _install(app, prefix):
    page_ep = f'{prefix}_print_template_editor_page'
    read_ep = f'{prefix}_print_template_grid_read'
    write_ep = f'{prefix}_print_template_grid_write'
    preview_ep = f'{prefix}_print_template_preview_data'

    @app.route(f'/{prefix}_print_template/<int:template_id>/edit', endpoint=page_ep)
    @login_required
    def _edit_page(template_id, _prefix=prefix):
        return _grid_page(_prefix, template_id)

    @app.route(f'/{prefix}_print_template/<int:template_id>/grid', endpoint=read_ep)
    @login_required
    def _read_grid(template_id, _prefix=prefix):
        return _grid_read(_prefix, template_id)

    @app.route(f'/{prefix}_print_template/<int:template_id>/grid', methods=['POST'],
               endpoint=write_ep)
    @login_required
    def _write_grid(template_id, _prefix=prefix):
        return _grid_write(_prefix, template_id)

    @app.route(f'/{prefix}_print_template/<int:template_id>/preview_data',
               endpoint=preview_ep)
    @login_required
    def _preview(template_id, _prefix=prefix):
        return _preview_data(_prefix, template_id)
