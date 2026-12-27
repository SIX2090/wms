"""显式初始化默认打印模板，保留用户的 Excel 副本。"""
import os

from db import db
from models import InOrderPrintTemplate, OutOrderPrintTemplate


# BUG-2026-08-20-003：按用户提供的样式图重写默认入库单模板——
# 标题"采购入库单"（无副标题），表头仅供应商/采购单号/日期三栏，
# 表格列为 物料编码|品牌|物料名称|规格|单位|数量|单价|金额|合同编号，
# 底部仅留"收货："签名位，整体干净简洁。
DEFAULT_IN_ORDER_HTML_TEMPLATE = """<div class="print-document">
    <style>
        .print-document { font-family: "Microsoft YaHei", SimSun, serif; color: #111; }
        .print-title { text-align: center; font-size: 26px; font-weight: 700; margin-bottom: 16px; }
        .print-header { display: flex; justify-content: space-between; margin-bottom: 10px; font-size: 13px; }
        .print-header span { flex: 1; }
        .print-table { width: 100%; border-collapse: collapse; font-size: 12px; }
        .print-table th, .print-table td { border: 1px solid #333; padding: 6px 8px; text-align: center; }
        .print-table th { background: #fff; font-weight: bold; }
        .text-right { text-align: right; }
        .signature-row { text-align: right; margin-top: 50px; font-size: 13px; padding-right: 40px; }
    </style>
    <div class="print-title">采购入库单</div>
    <div class="print-header">
        <span>供应商：{{ order.supplier.name if order.supplier else '' }}</span>
        <span>采购单号：{{ order.order_no }}</span>
        <span>日期：{{ order.date.strftime('%Y-%m-%d') if order.date else '' }}</span>
    </div>
    <table class="print-table">
        <thead>
            <tr>
                <th>物料编码</th>
                <th>品牌</th>
                <th>物料名称</th>
                <th>规格</th>
                <th>单位</th>
                <th>数量</th>
                <th>单价</th>
                <th>金额</th>
                <th>合同编号</th>
            </tr>
        </thead>
        <tbody>
            {% for item in order.items %}
            <tr>
                <td>{{ item.material.code if item.material else '' }}</td>
                <td>{{ item.material.brand if item.material else '' }}</td>
                <td>{{ item.material.name if item.material else '' }}</td>
                <td>{{ item.material.spec if item.material else '' }}</td>
                <td>{{ item.material.unit.name if item.material and item.material.unit else '' }}</td>
                <td>{{ '%.2f'|format(item.quantity or 0) }}</td>
                <td>{{ '%.2f'|format(item.price or 0) }}</td>
                <td>{{ '%.2f'|format(item.amount or 0) }}</td>
                <td>{{ item.contract_no or order.contract_no or '' }}</td>
            </tr>
            {% endfor %}
        </tbody>
    </table>
    <div class="signature-row">收货：</div>
</div>"""

# BUG-2026-08-20-004：按用户提供的样式图重写默认领料单模板——
# 标题"领料单"（无副标题），表头仅领料部门/日期两栏，
# 表格列为 物料编码|品牌|物料名称|规格|单位|数量|单价|金额|合同编号，
# 底部仅留"领料："签名位，与采购入库单模板风格统一。
DEFAULT_OUT_ORDER_HTML_TEMPLATE = """<div class="print-document">
    <style>
        .print-document { font-family: "Microsoft YaHei", SimSun, serif; color: #111; }
        .print-title { text-align: center; font-size: 26px; font-weight: 700; margin-bottom: 16px; }
        .print-header { display: flex; justify-content: space-between; margin-bottom: 10px; font-size: 13px; }
        .print-header span { flex: 1; }
        .print-table { width: 100%; border-collapse: collapse; font-size: 12px; }
        .print-table th, .print-table td { border: 1px solid #333; padding: 6px 8px; text-align: center; }
        .print-table th { background: #fff; font-weight: bold; }
        .text-right { text-align: right; }
        .signature-row { text-align: right; margin-top: 50px; font-size: 13px; padding-right: 40px; }
    </style>
    <div class="print-title">领料单</div>
    <div class="print-header">
        <span>领料部门：{{ order.department.name if order.department else (order.customer or '') }}</span>
        <span>日期：{{ order.date.strftime('%Y-%m-%d') if order.date else '' }}</span>
    </div>
    <table class="print-table">
        <thead>
            <tr>
                <th>物料编码</th>
                <th>品牌</th>
                <th>物料名称</th>
                <th>规格</th>
                <th>单位</th>
                <th>数量</th>
                <th>单价</th>
                <th>金额</th>
                <th>合同编号</th>
            </tr>
        </thead>
        <tbody>
            {% for item in order.items %}
            <tr>
                <td>{{ item.material.code if item.material else '' }}</td>
                <td>{{ item.material.brand if item.material else '' }}</td>
                <td>{{ item.material.name if item.material else '' }}</td>
                <td>{{ item.material.spec if item.material else '' }}</td>
                <td>{{ item.material.unit.name if item.material and item.material.unit else '' }}</td>
                <td>{{ '%.2f'|format(item.quantity or 0) }}</td>
                <td>{{ '%.2f'|format(item.price or 0) }}</td>
                <td>{{ '%.2f'|format(item.amount or 0) }}</td>
                <td>{{ item.contract_no or order.contract_no or '' }}</td>
            </tr>
            {% endfor %}
        </tbody>
    </table>
    <div class="signature-row">领料：</div>
</div>"""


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
