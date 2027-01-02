"""AI-C01 主数据质量、待核对清单与导入建议，只读并沿用主数据授权。"""
from heapq import nlargest

from ai.help_intents import (
    _ai_is_master_data_fix_list_question,
    _ai_is_master_data_health_question,
    _ai_is_master_data_import_question,
)
from ai.read_answers import can_query as _ai_capability_allowed
from ai.reply_cards import _ai_append_data_source, _ai_json_response, _ai_permission_denied_response
from db import db
from flask import url_for
from models import Customer, Material, MaterialCategory, Supplier, Unit, Warehouse
from services.material_lookup import _material_dedupe_expr
from sqlalchemy import func
from sqlalchemy.orm import joinedload
from utils import normalize_stock_quantity


def _ai_duplicate_group_count(model, *columns):
    if not columns:
        return 0
    expressions = [func.lower(func.coalesce(column, '')) for column in columns]
    query = db.session.query(*expressions, func.count(model.id)).group_by(*expressions).having(func.count(model.id) > 1)
    for expression in expressions:
        query = query.filter(expression != '')
    return query.count()


def _ai_master_data_health_response(message, context=None, force=False):
    if not force and not _ai_is_master_data_health_question(message):
        return None
    if not _ai_capability_allowed('master_data_insights'):
        return _ai_permission_denied_response('master_data_insights')

    material_count = Material.query.count()
    supplier_count = Supplier.query.count()
    customer_count = Customer.query.count()
    warehouse_count = Warehouse.query.count()
    unit_count = Unit.query.count()
    category_count = MaterialCategory.query.count()

    missing_unit = Material.query.filter(db.or_(Material.unit_id.is_(None), Material.unit_id == 0)).count()
    missing_category = Material.query.filter(db.or_(Material.category_id.is_(None), Material.category_id == 0)).count()
    missing_supplier = Material.query.filter(db.or_(Material.supplier_id.is_(None), Material.supplier_id == 0)).count()
    missing_price = Material.query.filter(db.or_(Material.price.is_(None), Material.price <= 0)).count()
    missing_stock_rule = Material.query.filter(
        db.and_(
            db.or_(Material.min_stock.is_(None), Material.min_stock <= 0),
            db.or_(Material.reorder_point.is_(None), Material.reorder_point <= 0),
            db.or_(Material.max_stock.is_(None), Material.max_stock <= 0),
        )
    ).count()
    negative_stock = Material.query.filter(Material.stock < 0).count()
    duplicate_material_name_spec = _ai_duplicate_group_count(Material, Material.name, Material.spec)
    duplicate_supplier_contact = Supplier.query.filter(
        db.and_(
            db.or_(Supplier.contact.is_(None), Supplier.contact == ''),
            db.or_(Supplier.phone.is_(None), Supplier.phone == ''),
        )
    ).count()
    duplicate_customer_contact = Customer.query.filter(
        db.and_(
            db.or_(Customer.contact.is_(None), Customer.contact == ''),
            db.or_(Customer.phone.is_(None), Customer.phone == ''),
        )
    ).count()
    inactive_warehouses = Warehouse.query.filter(Warehouse.status != 'active').count()

    risk_score = (
        missing_unit * 3 + missing_category + missing_supplier + missing_price + missing_stock_rule
        + negative_stock * 4 + duplicate_material_name_spec * 3 + duplicate_supplier_contact + duplicate_customer_contact
    )
    quality_score = max(0, min(100, 100 - risk_score))
    if risk_score >= 30:
        level = '高'
    elif risk_score >= 8:
        level = '中'
    else:
        level = '低'

    cards = [
        {'title': '物料档案完整性', 'meta': f'物料 {material_count} 个；缺单位 {missing_unit}，缺分类 {missing_category}，缺供应商 {missing_supplier}，缺价格 {missing_price}', 'url': url_for('material_list')},
        {'title': '库存预警基础', 'meta': f'未维护最低/安全/最高库存 {missing_stock_rule} 个；负库存 {negative_stock} 个', 'url': url_for('material_list', stock_filter='low')},
        {'title': '重复物料线索', 'meta': f'同名称+规格重复组 {duplicate_material_name_spec} 组，建议导入前先清洗', 'url': url_for('material_list')},
        {'title': '供应商资料', 'meta': f'供应商 {supplier_count} 个；缺联系人和电话 {duplicate_supplier_contact} 个', 'url': url_for('supplier_list')},
        {'title': '客户资料', 'meta': f'客户 {customer_count} 个；缺联系人和电话 {duplicate_customer_contact} 个', 'url': url_for('customer_list')},
        {'title': '仓库/单位/分类', 'meta': f'仓库 {warehouse_count} 个，停用 {inactive_warehouses}；单位 {unit_count} 个；分类 {category_count} 个', 'url': url_for('warehouse_list')},
    ]

    lines = [
        f'**基础资料AI体检：风险 {level}**',
        f'- 物料档案：{material_count} 个；缺单位 {missing_unit}，缺分类 {missing_category}，缺默认供应商 {missing_supplier}，缺参考价 {missing_price}。',
        f'- 库存控制：未维护库存预警规则 {missing_stock_rule} 个；负库存 {negative_stock} 个。',
        f'- 重复线索：同名称+规格物料重复组 {duplicate_material_name_spec} 组。',
        f'- 往来单位：供应商 {supplier_count} 个，客户 {customer_count} 个；缺联系人/电话的供应商 {duplicate_supplier_contact} 个、客户 {duplicate_customer_contact} 个。',
        f'- 仓库/单位/分类：仓库 {warehouse_count} 个，单位 {unit_count} 个，物料分类 {category_count} 个。',
        '',
        '建议顺序：1. 先补物料单位和分类；2. 处理负库存和预警上下限；3. 合并或停用重复物料线索；4. 补齐供应商/客户联系人；5. 批量导入前先用模板清洗编码、单位、供应商名称。',
        'AI只做检查和定位，不会自动删除、停用或合并基础资料。',
    ]
    reply_text = '\n'.join(lines)
    reply_text += '\n' + f'- 质量评分：{quality_score}/100；风险分 {risk_score}。评分按缺单位、缺分类、缺供应商、缺价格、缺库存预警、负库存、重复物料和往来单位联系方式加权扣分。'
    reply_text = _ai_append_data_source(
        reply_text,
        '实时数据库查询',
        '基础资料当前档案状态；不自动修改主数据',
        ['material', 'supplier', 'customer', 'warehouse', 'unit', 'material_category'],
    )
    return _ai_json_response(
        reply_text,
        cards,
        [
            {'label': '物料档案', 'url': url_for('material_list')},
            {'label': '供应商', 'url': url_for('supplier_list')},
            {'label': '客户', 'url': url_for('customer_list')},
            {'label': '仓库', 'url': url_for('warehouse_list')},
        ],
    )


def _ai_material_master_issues(material):
    issues = []
    if not material.unit_id:
        issues.append(('缺单位', 4))
    if not material.category_id:
        issues.append(('缺分类', 2))
    if not material.supplier_id:
        issues.append(('缺默认供应商', 2))
    if not material.price or material.price <= 0:
        issues.append(('缺参考价', 1))
    if (
        (not material.min_stock or material.min_stock <= 0)
        and (not material.reorder_point or material.reorder_point <= 0)
        and (not material.max_stock or material.max_stock <= 0)
    ):
        issues.append(('缺库存预警规则', 2))
    # stock-truth:reason=AI 主数据体检检测的正是总账本身的负库存数据质量问题，总账口径即正确口径
    if material.stock is not None and material.stock < 0:
        issues.append(('负库存', 5))
    return issues


def _ai_master_data_fix_list_response(message, context=None, force=False):
    if not force and not _ai_is_master_data_fix_list_question(message):
        return None
    if not _ai_capability_allowed('master_data_insights'):
        return _ai_permission_denied_response('master_data_insights')

    materials = (
        Material.query.options(joinedload(Material.unit), joinedload(Material.category), joinedload(Material.supplier))
        .order_by(Material.created_at.desc(), Material.id.desc())
        .yield_per(300)
    )
    issue_count = 0

    def candidates():
        nonlocal issue_count
        for material in materials:
            issues = _ai_material_master_issues(material)
            if issues:
                issue_count += 1
                score = sum(weight for _name, weight in issues)
                yield score, material, [name for name, _weight in issues]

    # 全量沿用同一套检查规则，只在内存保留优先级最高的十二项。
    material_rows = nlargest(12, candidates(), key=lambda row: (row[0], abs(row[1].stock or 0)))

    suppliers = (
        Supplier.query
        .filter(db.or_(Supplier.contact.is_(None), Supplier.contact == '', Supplier.phone.is_(None), Supplier.phone == ''))
        .order_by(Supplier.created_at.desc(), Supplier.id.desc())
        .limit(8)
        .all()
    )
    customers = (
        Customer.query
        .filter(db.or_(Customer.contact.is_(None), Customer.contact == '', Customer.phone.is_(None), Customer.phone == ''))
        .order_by(Customer.created_at.desc(), Customer.id.desc())
        .limit(8)
        .all()
    )

    # 2026-09-25（判重收敛）：这里原本按「name + spec 精确相等」分组（不含品牌、
    # 区分大小写与空格），是第五份判重实现 —— 生产库实测它只报得出 2 组，而按
    # 业务口径真实重复是 5 组。改用唯一判重键的 SQL 表达式分组，与建档判重同源。
    _dup_name = _material_dedupe_expr(Material.name)
    _dup_spec = _material_dedupe_expr(Material.spec)
    _dup_brand = _material_dedupe_expr(Material.brand)
    duplicate_rows = (
        db.session.query(
            func.max(Material.name).label('name'),
            func.max(Material.spec).label('spec'),
            func.count(Material.id).label('cnt'),
            func.count().over().label('group_count'),
            func.group_concat(Material.code, ',').label('codes'),
        )
        .filter(_dup_name != '')
        .group_by(_dup_name, _dup_spec, _dup_brand)
        .having(func.count(Material.id) > 1)
        .order_by(func.count(Material.id).desc())
        .limit(5)
        .all()
    )
    supplier_missing_contact_count = Supplier.query.filter(
        db.or_(Supplier.contact.is_(None), Supplier.contact == '', Supplier.phone.is_(None), Supplier.phone == '')
    ).count()
    customer_missing_contact_count = Customer.query.filter(
        db.or_(Customer.contact.is_(None), Customer.contact == '', Customer.phone.is_(None), Customer.phone == '')
    ).count()

    cards = []
    for score, material, issues in material_rows[:12]:
        cards.append({
            'title': f'{material.code} {material.name}',
            'meta': f'待补：{"、".join(issues)}；库存 {normalize_stock_quantity(material.stock or 0)}；单位 {material.unit.name if material.unit else "-"}；供应商 {material.supplier.name if material.supplier else "-"}',
            'url': url_for('material_list', search=material.code or material.name or ''),
            'score': score,
        })
    for supplier in suppliers[:4]:
        missing = []
        if not supplier.contact:
            missing.append('联系人')
        if not supplier.phone:
            missing.append('电话')
        cards.append({
            'title': f'供应商待补 {supplier.code} {supplier.name}',
            'meta': f'缺：{"、".join(missing)}',
            'url': url_for('supplier_list', search=supplier.name),
        })
    for customer in customers[:4]:
        missing = []
        if not customer.contact:
            missing.append('联系人')
        if not customer.phone:
            missing.append('电话')
        cards.append({
            'title': f'客户待补 {customer.code} {customer.name}',
            'meta': f'缺：{"、".join(missing)}',
            'url': url_for('customer_list', search=customer.name),
        })

    lines = [
        '**基础资料修复清单**',
        f'- 待修物料：{issue_count} 个；优先显示前 {len(material_rows)} 个。',
        f'- 待补供应商联系人/电话：{supplier_missing_contact_count} 个。',
        f'- 待补客户联系人/电话：{customer_missing_contact_count} 个。',
        f'- 重复物料线索：{duplicate_rows[0].group_count if duplicate_rows else 0} 组，列出 {len(duplicate_rows)} 组。',
        '',
    ]
    if material_rows:
        lines.append('| 优先级 | 物料 | 待补字段 |')
        lines.append('|---:|---|---|')
        for score, material, issues in material_rows[:10]:
            lines.append(f'| {score} | {material.code} {material.name} | {"、".join(issues)} |')
    if duplicate_rows:
        lines.append('')
        lines.append('**重复物料线索**')
        for row in duplicate_rows:
            lines.append(f'- {row.name} / {row.spec or "-"}：{row.cnt} 条，编码 {row.codes or "-"}')
    lines.extend([
        '',
        '处理建议：先修“缺单位、负库存、缺库存预警规则”的物料；再补供应商/客户联系方式；重复物料只给线索，需要人工确认后再合并或停用。',
    ])

    reply_text = _ai_append_data_source(
        '\n'.join(lines),
        '实时数据库查询',
        '基础资料待补字段、重复物料线索和联系方式缺失；只生成修复清单',
        ['material', 'supplier', 'customer'],
    )
    return _ai_json_response(
        reply_text,
        cards[:20],
        [
            {'label': '物料档案', 'url': url_for('material_list')},
            {'label': '供应商', 'url': url_for('supplier_list')},
            {'label': '客户', 'url': url_for('customer_list')},
            {'label': '基础资料体检', 'url': '#', 'prompt': '基础资料AI体检'},
        ],
    )


def _ai_master_data_import_response(message, context=None, force=False):
    if not force and not _ai_is_master_data_import_question(message):
        return None
    if not _ai_capability_allowed('master_data_insights'):
        return _ai_permission_denied_response('master_data_insights')

    unit_count = Unit.query.count()
    category_count = MaterialCategory.query.count()
    supplier_count = Supplier.query.count()
    warehouse_count = Warehouse.query.count()
    material_count = Material.query.count()
    duplicate_material_name_spec = _ai_duplicate_group_count(Material, Material.name, Material.spec)

    cards = [
        {'title': '1. 单位导入/维护', 'meta': f'当前单位 {unit_count} 个；物料导入前先统一“个、件、箱、米”等单位写法', 'url': url_for('unit.unit_list')},
        {'title': '2. 物料分类导入/维护', 'meta': f'当前分类 {category_count} 个；建议先建原材料、半成品、成品、辅料等分类', 'url': url_for('category_list')},
        {'title': '3. 供应商导入/维护', 'meta': f'当前供应商 {supplier_count} 个；物料默认供应商必须先统一名称', 'url': url_for('supplier_list')},
        {'title': '4. 仓库导入/维护', 'meta': f'当前仓库 {warehouse_count} 个；启用库位管理时先统一仓库/库位编码', 'url': url_for('warehouse_list')},
        {'title': '5. 物料导入', 'meta': f'当前物料 {material_count} 个；同名称+规格重复线索 {duplicate_material_name_spec} 组', 'url': url_for('material_list')},
        {'title': '导入后体检', 'meta': '导入完成后跑基础资料AI体检和修复清单，检查缺单位、缺供应商、负库存和重复线索', 'url': '#', 'prompt': '基础资料AI体检'},
    ]

    lines = [
        '**基础资料导入助手**',
        '建议导入顺序：1. 单位；2. 物料分类；3. 供应商/客户；4. 仓库；5. 物料；6. 期初库存或业务单据。',
        '',
        '**导入前清洗规则**',
        '- 编码：物料、供应商、客户、仓库编码必须唯一且稳定，避免用名称当编码。',
        '- 名称：供应商/客户名称要统一全称，避免“有限公司/公司/简称”混用。',
        '- 单位：物料单位必须先存在，避免“PCS、pcs、个、只”混成多套单位。',
        '- 规格：同名物料必须填规格，否则后续扫码、采购、出入库容易选错。',
        '- 价格/库存：参考价可以为0但导入后要体检；期初库存不要混在物料档案里反复导入。',
        '',
        f'当前基础数据：单位 {unit_count} 个，分类 {category_count} 个，供应商 {supplier_count} 个，仓库 {warehouse_count} 个，物料 {material_count} 个。',
        'AI只做导入顺序和清洗检查，不自动上传Excel、不自动写库。',
    ]
    return _ai_json_response(
        '\n'.join(lines),
        cards,
        [
            {'label': '单位', 'url': url_for('unit.unit_list')},
            {'label': '物料分类', 'url': url_for('category_list')},
            {'label': '供应商', 'url': url_for('supplier_list')},
            {'label': '物料档案', 'url': url_for('material_list')},
            {'label': '导入后体检', 'url': '#', 'prompt': '基础资料修复清单'},
        ],
    )


def _ai_master_data_insights_response(message, context=None):
    for handler in (
        _ai_master_data_health_response,
        _ai_master_data_fix_list_response,
        _ai_master_data_import_response,
    ):
        response = handler(message, context)
        if response:
            return response
    return None
