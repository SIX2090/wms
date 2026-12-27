"""显式初始化默认打印模板，保留用户的 Excel 副本。"""
import os

from db import db
from models import InOrderPrintTemplate, OutOrderPrintTemplate


def ensure_default_print_templates(inbound, outbound, *, ensure_excel):
    """Create the built-in print templates when an installation has none.

    BUG-2026-08-20-003：存量库的「系统默认入库单模板」内容仍是旧样式
    （含副标题 RECEIPT、序号列、备注列、四格签名行），用户已按样式图
    重写 DEFAULT_IN_ORDER_HTML_TEMPLATE。此处对「系统默认」模板做内容
    对齐：若 html_template_content 与常量不一致则覆盖更新，保证重启
    后默认模板自动同步到新样式，同时保留用户自建模板不动。
    """
    changed = False
    defaults = (
        (InOrderPrintTemplate, '系统默认入库单模板', inbound, 'excel', 'in_order_print_template'),
        (OutOrderPrintTemplate, '系统默认领料单模板', outbound, 'excel', 'out_order_print_template'),
    )
    for model, name, content, template_type, table in defaults:
        existing = model.query.filter_by(name=name).first()
        has_default = bool(model.query.filter_by(is_default=True).first())
        if not existing:
            db.session.add(model(
                name=name,
                template_type=template_type,
                html_template_content=content,
                excel_template_path=ensure_excel(table),
                is_default=not has_default,
            ))
            changed = True
        else:
            if not has_default:
                existing.is_default = True
                changed = True
            if (existing.html_template_content or '') != content:
                existing.html_template_content = content
                changed = True
            if (existing.template_type or '') != template_type:
                existing.template_type = template_type
                changed = True
            # BUG-2026-08-22-002：内置模板缺 Excel 文件时补静态示例副本；
            # builtin_* 前缀为系统管理的内置副本，随内置版式升级
            cur_path = (existing.excel_template_path or '').strip()
            if not cur_path or cur_path.startswith('/static/uploads/print_templates/builtin_'):
                excel_path = ensure_excel(table)
                if excel_path and excel_path != cur_path:
                    existing.excel_template_path = excel_path
                    changed = True

    if changed:
        db.session.commit()


def _bind_builtin_excel(app):
    def _ensure_builtin_excel_template_file(table):
        """内置默认打印模板补 Excel 模板文件（BUG-2026-08-22-002）。

        「系统默认入库单模板」「系统默认领料单模板」历史只有
        html_template_content、excel_template_path 为空，导致模板管理页
        下载/在线编辑按钮不显示、「下载当前默认打印模板」入口隐藏、
        Excel 填充打印只能回退内置版式。

        把 static/templates 下的示例 xlsx 复制为 uploads/print_templates 下的
        内置模板副本（在线编辑改写副本，不动静态示例原件），返回应写入
        excel_template_path 的 /static/... URL；源文件缺失或异常返回 None。
        """
        sources = {
            'in_order_print_template': ('入库单打印模板示例.xlsx', 'builtin_in_order_default_v2.xlsx'),
            'out_order_print_template': ('领料单打印模板示例.xlsx', 'builtin_out_order_default_v2.xlsx'),
        }
        spec = sources.get(table)
        if spec is None:
            return None
        src_name, dst_name = spec
        try:
            static_root = app.static_folder
            src = os.path.join(static_root, 'templates', src_name)
            if not os.path.exists(src):
                return None
            dst_dir = os.path.join(static_root, 'uploads', 'print_templates')
            os.makedirs(dst_dir, exist_ok=True)
            dst = os.path.join(dst_dir, dst_name)
            if not os.path.exists(dst):
                import shutil
                shutil.copyfile(src, dst)
            return '/static/uploads/print_templates/' + dst_name
        except Exception:  # noqa: BLE001 - 补文件失败不阻断启动，下载仍按原逻辑 404
            return None

    return _ensure_builtin_excel_template_file
