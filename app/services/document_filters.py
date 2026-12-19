"""订单列表、状态与来源检索条件。"""

from flask import request
from sqlalchemy import func

from db import db
from models import (
    Customer, Department, InOrder, InOrderItem, Material, OutOrder, OutOrderItem, PurchaseOrder,
    PurchaseOrderItem, PurchaseRequest, SalesOrder, SalesOrderItem, SubcontractIssue,
    SubcontractIssueItem, SubcontractItem, SubcontractOrder, SubcontractReceive,
    SubcontractReceiveItem, Supplier, WorkOrder,
)
from utils import parse_date_value


def _document_status_terms(status):
    status = str(status or '').strip()
    status_map = {
        'pending': ['pending', '未审核', '待审核', '待完成', '待处理', '草稿', '待审批'],
        'completed': ['completed', '已完成', '已审核', '已处理'],
        'approved': ['approved', '已审批', '已审核', '已批准'],
        'rejected': ['rejected', '已驳回', '驳回'],
        'processing': ['processing', '处理中', '加工中'],
        'cancelled': ['cancelled', '已取消', '取消'],
    }
    terms = status_map.get(status, [status])
    return [term for term in terms if term]


def _status_from_search_keyword(keyword, allowed_statuses):
    keyword = str(keyword or '').strip().lower()
    if not keyword:
        return None
    for status in allowed_statuses:
        terms = {str(term).strip().lower() for term in _document_status_terms(status)}
        if any(keyword == term or (len(term) > 1 and term in keyword) or (len(keyword) > 1 and keyword in term) for term in terms):
            return status
    return None


def _get_order_list_filters(allowed_statuses, default_sort='created_at'):
    status_filter = (request.args.get('status') or '').strip()
    search = (request.args.get('search') or '').strip()
    date_start = parse_date_value(request.args.get('date_start'))
    date_end = parse_date_value(request.args.get('date_end'))
    sort_by = request.args.get('sort', default_sort)
    sort_order = request.args.get('order', 'desc')
    if status_filter not in allowed_statuses:
        status_filter = ''
    if sort_order not in ('asc', 'desc'):
        sort_order = 'desc'
    return status_filter, search, date_start, date_end, sort_by, sort_order


def _apply_status_date_filters(query, model, status_filter, date_start, date_end):
    if status_filter:
        query = query.filter(model.status == status_filter)
    if date_start:
        query = query.filter(model.date >= date_start)
    if date_end:
        query = query.filter(model.date <= date_end)
    return query


def _exact_material_query_value(args):
    values = args.getlist('material_id')
    if not values:
        return None
    value = values[0]
    if (len(values) != 1 or not value.isascii() or not value.isdecimal()
            or not 1 <= len(value) <= 19 or not 1 <= int(value) <= 2**63 - 1):
        return 'invalid'
    return str(int(value))


def _apply_exact_material_filter(query, item, args):
    value = _exact_material_query_value(args)
    if value is None:
        return query
    return query.filter(db.false() if value == 'invalid' else item.material_id == int(value))


def _apply_in_order_search(query, search):
    if not search:
        return query
    search_like = f'%{search}%'
    status_from_search = _status_from_search_keyword(search, ('pending', 'completed'))
    conditions = [
        InOrder.order_no.like(search_like),
        InOrder.business_type.like(search_like),
        InOrder.purpose.like(search_like),
        InOrder.customer.has(Customer.name.like(search_like)),
        InOrder.customer.has(Customer.code.like(search_like)),
        InOrder.source_sales_order_no.like(search_like),
        Supplier.name.like(search_like),
        Material.code.like(search_like),
        Material.name.like(search_like),
        Material.spec.like(search_like),
        # 关键词补「品牌」快速匹配（与物料联想搜索 app.py 物料下拉 code/name/spec/brand 口径一致），
        # 物料名称/规格本就在上方条件内，此处仅补缺的品牌维度。
        Material.brand.like(search_like),
        PurchaseOrder.order_no.like(search_like),
    ]
    if status_from_search:
        conditions.append(InOrder.status == status_from_search)
    return (
        query.outerjoin(Material, InOrderItem.material_id == Material.id)
        .outerjoin(Supplier, InOrder.supplier_id == Supplier.id)
        .outerjoin(PurchaseOrderItem, InOrderItem.source_purchase_order_item_id == PurchaseOrderItem.id)
        .outerjoin(PurchaseOrder, db.or_(
            InOrder.source_purchase_order_id == PurchaseOrder.id,
            PurchaseOrderItem.purchase_order_id == PurchaseOrder.id,
        ))
        .filter(db.or_(*conditions))
    )


def _apply_out_order_search(query, search):
    if not search:
        return query
    search_like = f'%{search}%'
    status_from_search = _status_from_search_keyword(search, ('pending', 'completed'))
    conditions = [
        OutOrder.order_no.like(search_like),
        OutOrder.customer.like(search_like),
        OutOrder.picker.like(search_like),
        OutOrder.purpose.like(search_like),
        OutOrder.business_type.like(search_like),
        Department.name.like(search_like),
        Material.code.like(search_like),
        Material.name.like(search_like),
        Material.spec.like(search_like),
    ]
    if status_from_search:
        conditions.append(OutOrder.status == status_from_search)
    return query.outerjoin(Material, OutOrderItem.material_id == Material.id).outerjoin(Department, OutOrder.department_id == Department.id).filter(
        db.or_(*conditions)
    )


def _apply_purchase_request_search(query, search):
    if not search:
        return query
    search_like = f'%{search}%'
    status_from_search = _status_from_search_keyword(search, ('pending', 'approved', 'rejected', 'completed'))
    conditions = [
        PurchaseRequest.request_no.like(search_like),
        PurchaseRequest.applicant.like(search_like),
        PurchaseRequest.department.like(search_like),
        PurchaseRequest.reason.like(search_like),
        PurchaseRequest.remark.like(search_like),
    ]
    if status_from_search:
        conditions.append(PurchaseRequest.status == status_from_search)
    return query.filter(
        db.or_(*conditions)
    )


def _apply_subcontract_search(query, search):
    if not search:
        return query
    search_like = f'%{search}%'
    status_from_search = _status_from_search_keyword(search, ('pending', 'processing', 'completed', 'cancelled'))
    conditions = [
        SubcontractOrder.order_no.like(search_like),
        SubcontractOrder.contact.like(search_like),
        SubcontractOrder.phone.like(search_like),
        SubcontractOrder.remark.like(search_like),
        Supplier.name.like(search_like),
        Material.code.like(search_like),
        Material.name.like(search_like),
        Material.spec.like(search_like),
    ]
    if status_from_search:
        conditions.append(SubcontractOrder.status == status_from_search)
    return query.outerjoin(Supplier, SubcontractOrder.supplier_id == Supplier.id).outerjoin(
        SubcontractItem, SubcontractItem.subcontract_order_id == SubcontractOrder.id
    ).outerjoin(Material, SubcontractItem.material_id == Material.id).filter(db.or_(*conditions)).distinct()


def _apply_subcontract_issue_search(query, search):
    if not search:
        return query
    search_like = f'%{search}%'
    status_from_search = _status_from_search_keyword(search, ('pending', 'completed'))
    conditions = [
        SubcontractIssue.issue_no.like(search_like),
        SubcontractIssue.remark.like(search_like),
        SubcontractOrder.order_no.like(search_like),
        Supplier.name.like(search_like),
        Material.code.like(search_like),
        Material.name.like(search_like),
        Material.spec.like(search_like),
    ]
    if status_from_search:
        conditions.append(SubcontractIssue.status == status_from_search)
    return query.outerjoin(SubcontractOrder, SubcontractIssue.subcontract_order_id == SubcontractOrder.id).outerjoin(
        Supplier, SubcontractIssue.supplier_id == Supplier.id
    ).outerjoin(SubcontractIssueItem, SubcontractIssueItem.issue_id == SubcontractIssue.id).outerjoin(
        Material, SubcontractIssueItem.material_id == Material.id
    ).filter(db.or_(*conditions)).distinct()


def _apply_subcontract_receive_search(query, search):
    if not search:
        return query
    search_like = f'%{search}%'
    status_from_search = _status_from_search_keyword(search, ('pending', 'completed'))
    conditions = [
        SubcontractReceive.receive_no.like(search_like),
        SubcontractReceive.remark.like(search_like),
        SubcontractOrder.order_no.like(search_like),
        Supplier.name.like(search_like),
        Material.code.like(search_like),
        Material.name.like(search_like),
        Material.spec.like(search_like),
    ]
    if status_from_search:
        conditions.append(SubcontractReceive.status == status_from_search)
    return query.outerjoin(SubcontractOrder, SubcontractReceive.subcontract_order_id == SubcontractOrder.id).outerjoin(
        Supplier, SubcontractReceive.supplier_id == Supplier.id
    ).outerjoin(SubcontractReceiveItem, SubcontractReceiveItem.receive_id == SubcontractReceive.id).outerjoin(
        Material, SubcontractReceiveItem.material_id == Material.id
    ).filter(db.or_(*conditions)).distinct()


def _apply_header_or_item_contract_filters(query, header_model, item_model, order_fk_name,
                                           contract_no_filter='', project_name_filter='',
                                           item_level=False):
    """表头或任一明细匹配合同编号/工程名称（避免仅明细有值时列表漏查）。

    ## 两种粒度（BUG-2026-09-18-012）

    外层查询的粒度决定了这里该用哪种模式，传错就会出现「筛选看似没生效」：

    - ``item_level=False``（默认，**单据级**）：``表头命中 OR EXISTS(任一明细命中)``
      → 整张单据通过筛选。适用于**每行 = 一张单据**的查询
      （如 ``sales.py`` 里 ``SalesOrder.query...outerjoin(...).distinct()``）。

    - ``item_level=True``（**明细级**）：筛选**落到明细行**
      → ``本行命中 OR (本行无合同标记 AND 表头命中)``。
      适用于**按明细行展开**的查询（``query(Header, Item).outerjoin(Item, ...)``，
      一个单据有几条明细就渲染几行）。

    为什么必须区分：出库/入库/采购明细表在 ``item_level=False`` 下，只要单据里有
    **一条**明细的合同号匹配，该单据的**全部**明细行都会显示，用户按 HD260909
    筛选却看到 HD260708 的行（截图现象）。粒度必须与展示粒度对齐。

    第二项 ``本行无合同标记 AND 表头命中`` 用于兜底：明细行自身未填合同号时
    （如纯采购单不逐行标合同）它归属表头合同，不能因为 ``item.contract_no IS NULL``
    被整体过滤掉。

    注：所有 ``EXISTS`` 子查询都显式 ``.correlate(header_model)``，只关联表头表、
    明细表保留为子查询自身 FROM——否则外层已 ``outerjoin`` 明细表时，
    SQLAlchemy 自动相关会抽掉子查询的 FROM 子句，编译抛
    「no FROM clauses due to auto-correlation」→ 500（BUG-2026-08-21-003）。
    """
    contract_no_filter = (contract_no_filter or '').strip()
    project_name_filter = (project_name_filter or '').strip()
    if not contract_no_filter and not project_name_filter:
        return query
    fk_col = getattr(item_model, order_fk_name)

    def _condition(header_col, item_col, value):
        """按粒度构造单个筛选条件（合同编号 / 工程名称 各调一次）。"""
        if item_level:
            # 明细级：本行命中 OR（本行无标记 AND 表头命中）
            return db.or_(item_col.contains(value, autoescape=True),
                          db.and_(item_col.is_(None), header_col.contains(value, autoescape=True)))
        # 单据级：表头命中 OR EXISTS(任一明细命中)
        item_exists = db.session.query(item_model.id).filter(
            fk_col == header_model.id,
            item_col.contains(value, autoescape=True),
        ).correlate(header_model).exists()
        return db.or_(header_col.contains(value, autoescape=True), item_exists)

    header_number, header_project = header_model.contract_no, header_model.project_name
    if header_model is InOrder and item_model is InOrderItem:
        def _work_order_term(line_term, order_term):
            return db.session.query(func.coalesce(func.nullif(line_term, ''), order_term)).select_from(
                WorkOrder
            ).join(SalesOrderItem, WorkOrder.source_sales_order_item_id == SalesOrderItem.id).join(
                SalesOrder, SalesOrder.id == SalesOrderItem.sales_order_id,
            ).filter(
                WorkOrder.id == InOrder.source_work_order_id,
                WorkOrder.material_id == SalesOrderItem.material_id,
                InOrder.business_type == '产品入库',
            ).correlate(InOrder).scalar_subquery()

        header_number = func.coalesce(func.nullif(header_number, ''),
                                      _work_order_term(SalesOrderItem.contract_no, SalesOrder.contract_no))
        header_project = func.coalesce(func.nullif(header_project, ''),
                                       _work_order_term(SalesOrderItem.project_name, SalesOrder.project_name))
    if contract_no_filter:
        query = query.filter(_condition(header_number,
                                        item_model.contract_no,
                                        contract_no_filter))
    if project_name_filter:
        query = query.filter(_condition(header_project,
                                        item_model.project_name,
                                        project_name_filter))
    return query


def _apply_order_partner_text_filter(query, order_model, keyword=''):
    """往来单位文本模糊筛选（BUG-2026-08-29-003）。

    供应商筛选此前依赖 JS「全名/全编码精确匹配」回填 supplier_id，手工输入
    部分名称（如「欧姆」）时 id 为空、条件整体失效。本 helper 按名称/编码
    contains（大小写不敏感）匹配往来单位——供应商与客户都参与，供单据列表
    与导出链路共用；调用方需保证 supplier_id 有值时优先走精确过滤。
    """
    kw = (keyword or '').strip()
    if not kw:
        return query
    like = f'%{kw}%'
    conds = []
    if hasattr(order_model, 'supplier_id'):
        conds.append(order_model.supplier.has(db.or_(
            Supplier.name.ilike(like), Supplier.code.ilike(like))))
    if hasattr(order_model, 'customer_id'):
        conds.append(order_model.customer.has(Customer.name.ilike(like)))
    if not conds:
        return query
    return query.filter(db.or_(*conds))
