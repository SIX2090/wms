"""打印模板文件回收；只处理当前静态目录中已失去所有模板引用的文件。"""
import os
from pathlib import Path

from flask import current_app


def template_file_abspath(excel_template_path, static_folder):
    """把模板记录的 excel_template_path（静态 URL）解析为绝对文件路径（AUD-021 路径越界防护）。"""
    if not excel_template_path or not static_folder:
        return None
    p = str(excel_template_path).replace('\\', '/')
    if p.startswith('/static/'):
        rel = p[len('/static/'):]
    elif p.startswith('uploads/'):
        rel = p
    else:
        # 历史/兜底：仅保留文件名放入 uploads/print_templates
        rel = os.path.join('uploads', 'print_templates', os.path.basename(p))
    rel = rel.replace(os.sep, '/')
    if '..' in rel.split('/') or ':' in rel or '\x00' in rel:
        return None
    base_real = os.path.realpath(static_folder)
    if rel.startswith('uploads/print_templates/'):
        # 封存程序的 uploads 映射至持久目录。只允许该目录下直接存放的模板，
        # 不跟随 print_templates 子目录或文件的二次重定向。
        name = rel[len('uploads/print_templates/'):]
        if '/' in name or not name.lower().endswith(('.xlsx', '.xls')):
            return None
        uploads = os.path.realpath(os.path.join(base_real, 'uploads'))
        path = os.path.join(uploads, 'print_templates', name)
        return path if os.path.normcase(os.path.realpath(path)) == os.path.normcase(path) else None
    candidate_real = os.path.realpath(os.path.join(base_real, rel))
    try:
        if os.path.commonpath([base_real, candidate_real]) != base_real:
            return None
    except ValueError:
        return None
    return candidate_real


def _discard_unreferenced_template_file(template_path, static_folder):
    from models.print import ExcelPrintTemplate, InOrderPrintTemplate, OutOrderPrintTemplate

    try:
        if not template_path:
            return
        directory = (Path(static_folder) / 'uploads' / 'print_templates').resolve()
        raw = Path(template_file_abspath(template_path, static_folder))
        target = raw.resolve()
        if (raw.is_symlink() or target.parent != directory
                or target.name.lower().startswith('builtin_')
                or target.suffix.lower() not in ('.xlsx', '.xls')
                or not target.is_file() or target.stat().st_nlink != 1):
            return
        for model in (InOrderPrintTemplate, OutOrderPrintTemplate, ExcelPrintTemplate):
            for (reference,) in model.query.with_entities(model.excel_template_path).all():
                if reference and Path(template_file_abspath(reference, static_folder)).resolve() == target:
                    return
        target.unlink()
    except Exception:
        # 数据库已提交的结果不因文件占用/查询失败变成失败；保留文件供后续核查。
        current_app.logger.warning('打印模板文件暂未回收：%s', template_path, exc_info=True)
