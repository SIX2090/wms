"""表单和导入行的物料、合同及日期取值。"""

from datetime import date

from db import db
from models import Material


def stock_edit_quantity(original, submitted, normalized):
    """只沿用本单原行未修改的数量。新数量仍按各入口的精度规则处理。"""
    if original is not None and submitted == original.quantity:
        return original.quantity
    return normalized


def stock_edit_amounts(original, quantity, entered_price, normalized_price):
    """来源匹配后才允许沿用原价和尾差。关价时调用方不传客户端报价。"""
    from utils import round_money_product

    if original is not None and (entered_price is None or entered_price == original.price):
        if quantity == original.quantity:
            return original.price, original.amount, False
        if original.price is not None:
            normalized_price = original.price
    return normalized_price, round_money_product(quantity, normalized_price), True


def resolve_item_contract(order, item_data=None, source_purchase_order_item=None,
                          user_contract_no=None, user_project_name=None,
                          user_contract_id=None):
    """解析单据明细行应写入的合同字段，返回 ``(contract_id, contract_no, project_name)``。

    BUG-2026-09-18-013 引入的统一收口。此前各写入点各自决定要不要带合同号，
    导致「明细行合同号」在多数路径上丢失（新增明细、批量添加、采购单选单生成
    入库单、Excel 导入、手机端扫码入库全都不写），明细行合同归属无法溯源。

    **优先级（高 → 低）**：
      1. 用户在本行显式输入（``user_contract_no`` / ``user_project_name`` /
         ``user_contract_id``，来自前端输入框或 JSON ``item_data``）
      2. 采购/销售来源行的合同号（``source_purchase_order_item``）
      3. 单据表头（``order.contract_*``）

    为什么来源行优先于表头：采购明细的合同归属是**业务真实来源**、粒度更细；
    表头合同号可能是选单/下推时留空或粗略填写的值。追踪到采购明细更符合
    「一张入库单可能对应多张采购单、多个合同」的实际业务。

    每个字段**独立**按优先级取第一个非空值 —— 不要求三者必须来自同一层级，
    避免「表头有合同号但来源行只有工程名称」时把工程名称一起丢掉。
    """
    def _pick(*candidates):
        """取第一个「非 None 且非空白」的值。"""
        for value in candidates:
            if value is None:
                continue
            if isinstance(value, str):
                value = value.strip()
                if not value:
                    continue
            return value
        return None

    data = item_data or {}
    source = source_purchase_order_item
    header = order

    contract_id = _pick(
        user_contract_id,
        data.get('contract_id'),
        getattr(source, 'contract_id', None),
        getattr(header, 'contract_id', None),
    )
    contract_no = _pick(
        user_contract_no,
        data.get('contract_no'),
        getattr(source, 'contract_no', None),
        getattr(header, 'contract_no', None),
    )
    project_name = _pick(
        user_project_name,
        data.get('project_name'),
        getattr(source, 'project_name', None),
        getattr(header, 'project_name', None),
    )
    # contract_id 来自表单/JSON 时是字符串，统一转 int
    if contract_id is not None:
        try:
            contract_id = int(contract_id)
        except (TypeError, ValueError):
            contract_id = None
    return contract_id, contract_no, project_name


def is_future_date(order_date, today=None):
    """判断给定日期是否晚于今天（BUG-DATE-2026-07-27-001）。

    入库/出库单据日期不允许晚于系统当前日期，防止凭证日期提前进入未来账期。
    """
    if not order_date:
        return False
    if today is None:
        today = date.today()
    try:
        return order_date > today
    except TypeError:
        return False


def _clean_int(value):
    if value in (None, '', 'None', 'null'):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _material_from_payload(item_data):
    material_id = _clean_int(item_data.get('material_id'))
    if material_id:
        material = db.session.get(Material, material_id)
        if material:
            return material
    material_code = (item_data.get('code') or item_data.get('material_code') or '').strip()
    if material_code:
        return Material.query.filter_by(code=material_code).first()
    return None
