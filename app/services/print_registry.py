# -*- coding: utf-8 -*-
"""全系统单据打印唯一注册表（Single Source of Truth）。

设计目标：
- 新增任何业务单据时，仅需在 PRINT_DOC_SPECS 追加一条声明配置，并在页面放置
  {{ document_print_menu('<code>', order.id) }}；
- 通用打印路由（/print/doc/<code>/<id>/{options,preview,excel}）、权限映射、
  默认 Excel 模板版式、字段展示白名单、模板中心下拉编码全部从此注册表自动派生，
  不再需要为新单据单独编写打印接口或模板管理页。
"""
from __future__ import annotations

from copy import deepcopy

# 单据打印唯一声明表：
# - label: 中文名称
# - model: app 模块中的 SQLAlchemy 模型名（纯子模板编码如 sales_out 为 None）
# - url_prefix: 历史独立路由前缀（默认等于 code）
# - roles: 允许查看与打印的最小业务角色元组（admin 默认放行）
# - number_attr: 单号属性名
# - items_attr: 明细行属性名（默认 'items'）
# - header / columns / totals: 默认内置 Excel 模板版式定义
# - own_excel_endpoint: 已有独立域内 Excel 渲染端点时填写（如 in_order/out_order）
# - auto_seed_builtin: 是否由 ensure_builtin_excel_doc_templates 自动生成默认行
PRINT_DOC_SPECS = {
    'bom': {
        'label': 'BOM清单',
        'model': 'BOM',
        'url_prefix': 'bom',
        'roles': ('production', 'warehouse', 'finance'),
        'number_attr': 'bom_no',
        'items_attr': 'items',
        'header': [('BOM编号', 'bom_no'), ('产品编码', 'product_code'),
                   ('产品名称', 'product_name'), ('版本', 'version'),
                   ('总成本', 'total_cost'), ('备注', 'remark')],
        'columns': [('物料编码', 'material.code', 12), ('物料名称', 'material.name', 20),
                    ('规格', 'material.spec', 14), ('单位', 'unit.name', 6),
                    ('用量', 'quantity', 8), ('单位成本', 'unit_cost', 10),
                    ('成本金额', 'total_cost', 10), ('用途', 'usage', 14),
                    ('备注', 'remark', 14)],
        'totals': ('quantity',),
        'auto_seed_builtin': True,
    },
    'opening_stock': {
        'label': '期初库存单',
        'model': 'OpeningStockDoc',
        'url_prefix': 'opening_stock',
        'roles': ('warehouse', 'finance'),
        'number_attr': 'doc_no',
        'items_attr': 'lines',
        'header': [('单据编号', 'doc_no'), ('建账日期', 'date'),
                   ('仓库', 'warehouse.name'), ('备注', 'remark'),
                   ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('物料名称', 'material.name', 20),
                    ('规格', 'material.spec', 14), ('单位', 'material.unit.name', 6),
                    ('仓库', 'warehouse.name', 12), ('库位', 'location', 12),
                    ('数量', 'quantity', 8), ('单价', 'price', 10),
                    ('金额', 'amount', 10), ('备注', 'remark', 14)],
        'totals': ('quantity', 'amount'),
        'auto_seed_builtin': True,
    },
    'purchase_request': {
        'label': '采购申请单',
        'model': 'PurchaseRequest',
        'url_prefix': 'purchase_request',
        'roles': ('purchase', 'warehouse', 'finance'),
        'number_attr': 'request_no',
        'items_attr': 'items',
        'header': [('申请编号', 'request_no'), ('日期', 'date'),
                   ('申请人', 'applicant'), ('申请部门', 'department')],
        'columns': [('序号', 'sequence', 5), ('合同编号', 'contract_no', 13.5),
                    ('名称', 'material_name', 21), ('规格', 'spec', 16.5),
                    ('单位', 'unit_name', 12), ('数量', 'quantity', 8.5),
                    ('备注', 'remark', 23)],
        'totals': (),
        'auto_seed_builtin': True,
    },
    'check': {
        'label': '盘点单',
        'model': 'InventoryCheck',
        'url_prefix': 'check',
        'roles': ('warehouse', 'finance'),
        'number_attr': 'check_no',
        'items_attr': 'items',
        'header': [('单据编号', 'check_no'), ('日期', 'date'), ('仓库', 'warehouse'),
                   ('状态', 'status'), ('备注', 'remark'), ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('品牌', 'material.brand', 10),
                    ('物料名称', 'material.name', 20), ('规格', 'material.spec', 14),
                    ('单位', 'material.unit.name', 6), ('账面库存', 'system_stock', 10),
                    ('本行实盘', 'actual_stock', 10), ('物料实盘合计', 'count_total', 12),
                    ('物料净差异', 'difference', 10),
                    ('差异原因', 'reason', 16), ('库位/区域', 'area', 12)],
        'totals': (),
        'auto_seed_builtin': True,
    },
    'transfer': {
        'label': '调拨单',
        'model': 'TransferOrder',
        'url_prefix': 'transfer',
        'roles': ('warehouse', 'finance'),
        'number_attr': 'transfer_no',
        'items_attr': 'items',
        'header': [('调拨单号', 'transfer_no'), ('日期', 'date'), ('调出仓库', 'from_warehouse'),
                   ('调入仓库', 'to_warehouse'), ('状态', 'status'), ('备注', 'remark'),
                   ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('品牌', 'material.brand', 10),
                    ('物料名称', 'material.name', 20), ('规格', 'material.spec', 14),
                    ('单位', 'unit.name', 6), ('数量', 'quantity', 8),
                    ('单价', 'price', 10), ('金额', 'amount', 10), ('备注', 'remark', 14)],
        'totals': ('quantity',),
        'auto_seed_builtin': True,
    },
    'requisition': {
        'label': '工单领料单',
        'model': 'ProductionRequisition',
        'url_prefix': 'requisition',
        'roles': ('production', 'warehouse', 'finance'),
        'number_attr': 'req_no',
        'items_attr': 'items',
        'header': [('领料单号', 'req_no'), ('日期', 'date'), ('生产工单', 'production_order'),
                   ('用途', 'purpose'), ('领料人', 'picker'), ('仓库', 'warehouse'), ('库位', 'location'),
                   ('状态', 'status'), ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('品牌', 'material.brand', 10),
                    ('物料名称', 'material.name', 20), ('规格', 'material.spec', 14),
                    ('单位', 'unit.name', 6), ('申请数量', 'quantity', 10),
                    ('已领数量', 'issued_quantity', 10), ('备注', 'remark', 14)],
        'totals': ('quantity',),
        'auto_seed_builtin': True,
    },
    'purchase_order': {
        'label': '采购订单',
        'model': 'PurchaseOrder',
        'url_prefix': 'purchase_order',
        'roles': ('purchase', 'warehouse', 'finance'),
        'number_attr': 'order_no',
        'items_attr': 'items',
        'header': [('订单号', 'order_no'), ('日期', 'date'), ('供应商', 'supplier.name'),
                   ('联系人', 'supplier.contact'), ('电话', 'supplier.phone'),
                   ('预计到货', 'expected_date'), ('合同编号', 'contract_no'),
                   ('工程名称', 'project_name'), ('备注', 'remark'),
                   ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('品牌', 'material.brand', 10),
                    ('物料名称', 'material.name', 20), ('规格', 'material.spec', 14),
                    ('单位', 'material.unit.name', 6), ('数量', 'quantity', 8),
                    ('已入库', 'received_quantity', 8), ('单价', 'price', 10),
                    ('金额', 'amount', 10), ('合同编号', 'contract_no', 12),
                    ('备注', 'remark', 12)],
        'totals': ('quantity', 'amount'),
        'auto_seed_builtin': True,
    },
    'sales_order': {
        'label': '销售订单',
        'model': 'SalesOrder',
        'url_prefix': 'sales',
        'roles': ('sales', 'warehouse', 'finance'),
        'number_attr': 'order_no',
        'items_attr': 'items',
        'header': [('订单号', 'order_no'), ('日期', 'date'), ('客户', 'customer.name'),
                   ('仓库', 'warehouse'), ('交货日期', 'delivery_date'),
                   ('合同编号', 'contract_no'), ('工程名称', 'project_name'),
                   ('备注', 'remark'), ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('品牌', 'material.brand', 10),
                    ('物料名称', 'material.name', 20), ('规格', 'material.spec', 14),
                    ('单位', 'material.unit.name', 6), ('数量', 'quantity', 8),
                    ('已发货', 'shipped_quantity', 8), ('单价', 'price', 10), ('行交期', 'delivery_date', 12),
                    ('金额', 'amount', 10), ('税率%', 'tax_rate', 8),
                    ('合同编号', 'contract_no', 12), ('备注', 'remark', 12)],
        'totals': ('quantity', 'amount'),
        'auto_seed_builtin': True,
    },
    'sales_quote': {
        'label': '销售报价单',
        'model': 'SalesQuotation',
        'url_prefix': 'sales_quote',
        'roles': ('sales', 'warehouse', 'finance'),
        'number_attr': 'quote_no',
        'items_attr': 'items',
        'header': [('报价单号', 'quote_no'), ('报价日期', 'date'), ('有效期至', 'valid_until'),
                   ('客户', 'customer.name'), ('币别', 'currency'), ('状态', 'status'),
                   ('条款备注', 'notes'), ('操作人', 'operator.username')],
        'columns': [('物料编码', 'code', 14), ('物料名称', 'name', 22),
                    ('数量', 'quantity', 10), ('含税单价', 'price', 12),
                    ('税率', 'tax_rate', 10), ('含税金额', 'amount', 14)],
        'totals': ('quantity', 'amount'),
        'auto_seed_builtin': True,
    },
    'adjustment': {
        'label': '库存调整单',
        'model': 'AdjustmentOrder',
        'url_prefix': 'adjustment',
        'roles': ('warehouse', 'finance'),
        'number_attr': 'adjustment_no',
        'items_attr': 'items',
        'header': [('调整单号', 'adjustment_no'), ('日期', 'date'), ('调整类型', 'adjustment_type'),
                   ('仓库', 'warehouse'), ('状态', 'status'), ('备注', 'remark'),
                   ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('品牌', 'material.brand', 10),
                    ('物料名称', 'material.name', 20), ('规格', 'material.spec', 14),
                    ('单位', 'unit.name', 6), ('库位', 'location', 10),
                    ('调整数量', 'quantity', 10), ('调整原因', 'reason', 18)],
        'totals': ('quantity',),
        'auto_seed_builtin': True,
    },
    'subcontract': {
        'label': '委外加工单',
        'model': 'SubcontractOrder',
        'url_prefix': 'subcontract',
        'roles': ('production', 'warehouse', 'finance'),
        'number_attr': 'order_no',
        'items_attr': 'items',
        'header': [('单号', 'order_no'), ('日期', 'date'), ('加工商', 'supplier.name'),
                   ('联系人', 'contact'), ('电话', 'phone'), ('交期', 'deadline'),
                   ('仓库', 'warehouse'), ('状态', 'status'), ('备注', 'remark')],
        'columns': [('物料编码', 'material.code', 12), ('物料名称', 'material.name', 20),
                    ('规格', 'material.spec', 14), ('单位', 'unit.name', 6),
                    ('数量', 'quantity', 8), ('已回厂', 'returned_quantity', 8),
                    ('损耗', 'loss', 8)],
        'totals': ('quantity',),
        'auto_seed_builtin': True,
    },
    'subcontract_issue': {
        'label': '委外发料单',
        'model': 'SubcontractIssue',
        'url_prefix': 'subcontract_issue',
        'roles': ('production', 'warehouse', 'finance'),
        'number_attr': 'issue_no',
        'items_attr': 'items',
        'header': [('发料单号', 'issue_no'), ('日期', 'date'),
                   ('委外单号', 'subcontract_order.order_no'), ('加工商', 'supplier.name'),
                   ('仓库', 'warehouse'), ('库位', 'location'), ('状态', 'status'),
                   ('备注', 'remark'), ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('物料名称', 'material.name', 20),
                    ('规格', 'material.spec', 14), ('单位', 'unit.name', 6),
                    ('数量', 'quantity', 8), ('备注', 'remark', 16)],
        'totals': ('quantity',),
        'auto_seed_builtin': True,
    },
    'subcontract_receive': {
        'label': '委外收货单',
        'model': 'SubcontractReceive',
        'url_prefix': 'subcontract_receive',
        'roles': ('production', 'warehouse', 'finance'),
        'number_attr': 'receive_no',
        'items_attr': 'items',
        'header': [('收货单号', 'receive_no'), ('日期', 'date'),
                   ('委外单号', 'subcontract_order.order_no'), ('加工商', 'supplier.name'),
                   ('仓库', 'warehouse'), ('库位', 'location'), ('状态', 'status'), ('备注', 'remark'),
                   ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('物料名称', 'material.name', 20),
                    ('规格', 'material.spec', 14), ('单位', 'unit.name', 6),
                    ('数量', 'quantity', 8), ('报废', 'scrap_quantity', 8),
                    ('单位加工费', 'price', 14), ('加工费金额', 'amount', 14), ('备注', 'remark', 12)],
        'totals': ('quantity', 'amount'),
        'auto_seed_builtin': True,
    },
    'after_sale_out': {
        'label': '售后出库单',
        'model': 'AfterSaleOutOrder',
        'url_prefix': 'after_sale_out',
        'roles': ('sales', 'warehouse', 'finance'),
        'number_attr': 'order_no',
        'items_attr': 'items',
        'header': [('单号', 'order_no'), ('日期', 'date'), ('客户', 'customer'),
                   ('联系人', 'contact'), ('电话', 'phone'), ('仓库', 'warehouse'),
                   ('售后原因', 'reason'), ('状态', 'status'), ('备注', 'remark')],
        'columns': [('物料编码', 'material.code', 12), ('原退箱号', 'original_box_no', 14),
                    ('实际补发箱号', 'replacement_box_no', 14),
                    ('物料名称', 'material.name', 20), ('规格', 'material.spec', 14),
                    ('单位', 'material.unit.name', 6), ('数量', 'quantity', 8),
                    ('单价', 'price', 10), ('金额', 'amount', 10),
                    ('合同编号', 'contract_no', 12), ('备注', 'remark', 12)],
        'totals': ('quantity', 'amount'),
        'auto_seed_builtin': True,
    },
    'work_order': {
        'label': '生产工单',
        'model': 'WorkOrder',
        'url_prefix': 'work_order',
        'roles': ('production', 'warehouse', 'finance'),
        'number_attr': 'work_order_no',
        'items_attr': 'materials',
        'header': [('工单编号', 'work_order_no'), ('状态', 'status'),
                   ('产品编码', 'material.code'), ('产品名称', 'material.name'),
                   ('计划数量', 'planned_quantity'), ('已完工数量', 'completed_quantity'),
                   ('发料仓库', 'issue_warehouse.name'), ('入库仓库', 'receipt_warehouse.name'),
                   ('备注', 'remark'), ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('物料名称', 'material.name', 20),
                    ('规格', 'material.spec', 14), ('单位', 'unit.name', 6),
                    ('单套用量', 'per_unit_qty', 10), ('计划用量', 'planned_qty', 10),
                    ('已领数量', 'issued_qty', 10), ('已退数量', 'returned_qty', 10),
                    ('备注', 'remark', 14)],
        'totals': (),
        'auto_seed_builtin': True,
    },
    'sales_out': {
        'label': '销售送货单',
        'model': None,
        'url_prefix': 'out_order',
        'roles': ('warehouse', 'finance', 'purchase', 'production', 'sales'),
        'number_attr': 'order_no',
        'items_attr': 'items',
        'header': [('客户名称', 'customer'), ('NO', 'contract_no'), ('工程名称', 'project_name'),
                   ('单据编号', 'order_no'), ('日期', 'date_cn'), ('仓库', 'warehouse'),
                   ('操作人', 'operator.username')],
        'columns': [('序号', 'seq', 6), ('箱体编号', 'box_no', 16),
                    ('设备名称', 'material.name', 22), ('型号规格', 'material.spec', 18),
                    ('单位', 'material.unit.name', 6), ('数量', 'quantity', 8),
                    ('单价', 'price', 10), ('金额', 'amount', 12), ('备注', 'remark', 16)],
        'totals': ('quantity', 'amount'),
        'auto_seed_builtin': True,
    },
    'in_order': {
        'label': '入库单（通用）',
        'model': 'InOrder',
        'url_prefix': 'in_order',
        'roles': ('warehouse', 'finance', 'purchase', 'production', 'sales'),
        'number_attr': 'order_no',
        'items_attr': 'items',
        'own_excel_endpoint': 'print_in_order_excel',
        'header': [('单据编号', 'order_no'), ('日期', 'date'), ('业务类型', 'business_type'),
                   ('仓库', 'warehouse'), ('供应商', 'supplier.name'), ('客户', 'customer'),
                   ('合同编号', 'contract_no'), ('工程名称', 'project_name'),
                   ('备注', 'remark'), ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('物料名称', 'material.name', 20),
                    ('规格', 'material.spec', 14), ('单位', 'material.unit.name', 6),
                    ('数量', 'quantity', 8), ('单价', 'price', 10),
                    ('金额', 'amount', 10), ('合同编号', 'contract_no', 12),
                    ('备注', 'remark', 14)],
        'totals': ('quantity', 'amount'),
        'auto_seed_builtin': False,
    },
    'out_order': {
        'label': '出库单与领料单',
        'model': 'OutOrder',
        'url_prefix': 'out_order',
        'roles': ('warehouse', 'finance', 'purchase', 'production', 'sales'),
        'number_attr': 'order_no',
        'items_attr': 'items',
        'own_excel_endpoint': 'print_out_order_excel',
        'header': [('单据编号', 'order_no'), ('日期', 'date'), ('业务类型', 'business_type'),
                   ('仓库', 'warehouse'), ('领料人', 'picker'), ('客户', 'customer'),
                   ('用途', 'purpose'), ('合同编号', 'contract_no'),
                   ('工程名称', 'project_name'), ('备注', 'remark'),
                   ('操作人', 'operator.username')],
        'columns': [('物料编码', 'material.code', 12), ('物料名称', 'material.name', 20),
                    ('规格', 'material.spec', 14), ('单位', 'material.unit.name', 6),
                    ('数量', 'quantity', 8), ('单价', 'price', 10),
                    ('金额', 'amount', 10), ('合同编号', 'contract_no', 12),
                    ('备注', 'remark', 14)],
        'totals': ('quantity', 'amount'),
        'auto_seed_builtin': False,
    },
}

_FALLBACK_NUMBER_ATTRS = (
    'order_no', 'work_order_no', 'quote_no', 'request_no', 'check_no',
    'transfer_no', 'adjustment_no', 'req_no', 'bom_no', 'doc_no',
    'issue_no', 'receive_no',
)


def get_print_doc_spec(code: str) -> dict | None:
    """按单据编码读取打印声明配置。"""
    spec = PRINT_DOC_SPECS.get((code or '').strip())
    return dict(spec) if spec is not None else None


def list_print_doc_codes(include_subcodes: bool = True) -> list[str]:
    """返回所有已注册单据编码（可选排除仅用于模板分类的子编码）。"""
    return [
        code for code, spec in PRINT_DOC_SPECS.items()
        if include_subcodes or spec.get('model') is not None
    ]


def doc_url_prefix(code: str) -> str:
    """返回单据历史独立路由前缀；未知编码原样返回。"""
    spec = PRINT_DOC_SPECS.get(code)
    if spec and spec.get('url_prefix'):
        return spec['url_prefix']
    return 'sales' if code == 'sales_order' else code


def print_doc_options_url(code: str, oid) -> str:
    """生成单据统一打印框 URL（已注册单据保持历史前缀兼容，未来新增自动适配）。"""
    prefix = doc_url_prefix(code)
    return f'/{prefix}/{oid}/print_options'


def build_doc_excel_print_types() -> dict:
    """从唯一注册表自动生成 DOC_EXCEL_PRINT_TYPES（与历史结构完全同构）。"""
    result = {}
    for code, spec in PRINT_DOC_SPECS.items():
        result[code] = {
            'label': spec['label'],
            'header': deepcopy(spec['header']),
            'columns': deepcopy(spec['columns']),
            'totals': tuple(spec.get('totals') or ()),
        }
    return result


def build_doc_route_models() -> dict:
    """自动生成动态注册 /<prefix>/<id>/print_excel 的单据模型映射（排除自有域视图及纯子编码）。"""
    return {
        code: (spec.get('url_prefix') or code, spec['model'])
        for code, spec in PRINT_DOC_SPECS.items()
        if spec.get('model') and not spec.get('own_excel_endpoint')
    }


def build_doc_print_role_map() -> dict:
    """从唯一注册表自动生成全系统打印权限映射。"""
    return {
        code: tuple(spec.get('roles') or ('warehouse', 'finance'))
        for code, spec in PRINT_DOC_SPECS.items()
    }


# 动态单据打印与网页预览共同读取同一份角色约束和模型映射。
DOC_PRINT_ROLE_MAP = build_doc_print_role_map()
DOC_ROUTE_MODELS = build_doc_route_models()


def get_doc_number(order, code: str | None = None, fallback: str = '') -> str:
    """按注册表 number_attr 优先获取单据编号，避免各处重复硬编码属性列表。"""
    if order is None:
        return str(fallback)
    spec = PRINT_DOC_SPECS.get(code or '')
    if spec and spec.get('number_attr'):
        val = getattr(order, spec['number_attr'], None)
        if val:
            return str(val)
    for attr in _FALLBACK_NUMBER_ATTRS:
        val = getattr(order, attr, None)
        if val:
            return str(val)
    oid = getattr(order, 'id', None)
    return str(oid) if oid is not None else str(fallback)


def get_doc_items(order, code: str):
    """按注册表 items_attr 统一读取单据明细行集合。"""
    if order is None:
        return []
    spec = PRINT_DOC_SPECS.get(code or '')
    attr = (spec.get('items_attr') if spec else None) or 'items'
    return getattr(order, attr, None)


def resolve_print_model(model_name: str):
    """从 models 包解析打印单据模型（零 app 反向依赖）。"""
    if not model_name:
        return None
    import models as models_pkg
    return getattr(models_pkg, model_name, None)

