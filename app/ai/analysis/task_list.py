"""AI-C11、AI-C12 待办、今日摘要和人工任务建议。"""
from ai.reply_cards import _ai_card, _ai_json_response
from core.settings import inventory_alert_enabled
from flask_login import current_user
from models import AfterSaleOutOrder, InOrder, InventoryCheck, Material, OutOrder, TransferOrder
from services.document_watch import (
    PENDING_DOCUMENT_MODULES, _document_nav_value, _format_document_nav_date, _pending_action_label,
    _pending_status_label,
)
from services.stock_predicates import _material_low_stock_filter
from services.stock_primitives import resolve_request_warehouse
from services.warehouse_scope import _warehouse_document_match_clause
from urllib.parse import urlencode
from ai.task_labels import _ai_task_priority_label
from datetime import date, datetime, timedelta
from db import db
from flask import current_app, url_for
from models import OperationLog, PurchaseOrder
from services.purchase_monitor import build_purchase_order_todo_summary, purchase_order_overdue_filter
from sqlalchemy.orm import joinedload
from utils import normalize_stock_quantity
from ai.legacy import report_prices_visible as _ai_report_prices_visible
from ai.read_answers import can_query as _ai_capability_allowed
from ai.reply_cards import _ai_permission_denied_response
from ai.workbench_intents import _ai_is_exception_workbench_question
from models import StockTransaction


def _ai_pending_document_cards(limit=6):
    rows = []
    modules = PENDING_DOCUMENT_MODULES or []
    for config in modules:
        model = config.get('model')
        statuses = tuple(config.get('status') or ())
        if not model or not statuses:
            continue
        date_field = getattr(model, config.get('date'), None)
        order_by = date_field.desc() if date_field is not None else model.id.desc()
        for item in model.query.filter(model.status.in_(statuses)).order_by(order_by, model.id.desc()).limit(3).all():
            number = _document_nav_value(item, config.get('number'))
            title = f'{config.get("label") or "单据"} {number or item.id}'
            meta_parts = [
                _pending_status_label(config, item),
                _pending_action_label(config, item),
                _format_document_nav_date(_document_nav_value(item, config.get('date'))),
                config.get('title')(item) if callable(config.get('title')) else '',
            ]
            endpoint = config.get('detail_endpoint')
            rows.append({
                'title': title,
                'meta': '；'.join(str(part) for part in meta_parts if part),
                'url': url_for(endpoint, id=item.id) if endpoint else '',
                'date_value': _document_nav_value(item, config.get('date')) or date.min,
                'id_value': item.id,
            })
    rows.sort(key=lambda row: (row.get('date_value') or date.min, row.get('id_value') or 0), reverse=True)
    for row in rows:
        row.pop('date_value', None)
        row.pop('id_value', None)
    return rows[:limit]


def _ai_pending_document_count():
    count = 0
    for config in PENDING_DOCUMENT_MODULES or []:
        model = config.get('model')
        statuses = tuple(config.get('status') or ())
        if model and statuses:
            count += model.query.filter(model.status.in_(statuses)).count()
    return count


def _ai_today_summary():
    # AI_FIX_TASK: AI-C02-FIX-DAILY-SUMMARY-20261129-001
    today = date.today()
    dates = {'date_start': today.isoformat(), 'date_end': today.isoformat()}
    warehouse, _warehouse_error = resolve_request_warehouse({})
    role = getattr(current_user, 'role', None)
    documents = [
        ('今日入库单', '/in_order', InOrder.query.filter_by(date=today), InOrder.warehouse),
        ('今日售后出库', url_for('after_sale_out_list'), AfterSaleOutOrder.query.filter_by(date=today), None),
        ('今日调拨', url_for('transfer_list'), TransferOrder.query.filter_by(date=today), None),
        ('今日盘点', url_for('check_list'), InventoryCheck.query.filter_by(date=today), InventoryCheck.warehouse),
    ]
    if role in ('admin', 'warehouse', 'finance', 'purchase', 'production', 'sales'):
        documents.insert(1, ('今日领料单', '/out_order',
                             OutOrder.query.filter(OutOrder.date == today, OutOrder.requisition_filter()),
                             OutOrder.warehouse))

    cards = []
    for title, path, query, warehouse_column in documents:
        params = dict(dates)
        if warehouse_column is not None and warehouse is None:
            meta = '请选择仓库'
        else:
            if warehouse_column is not None:
                query = query.filter(_warehouse_document_match_clause(warehouse_column, warehouse))
                params['warehouse_id'] = warehouse.id
            meta = f'{query.count()} 张'
        cards.append(_ai_card(title, meta, f'{path}?{urlencode(params)}'))

    pending_count = sum(config['model'].query.filter(config['model'].status.in_(config['status'])).count()
                        for config in PENDING_DOCUMENT_MODULES)
    cards.append(_ai_card('待处理单据', f'{pending_count} 张', url_for('pending_documents')))
    if role in ('admin', 'warehouse'):
        negative_count = Material.query.filter(Material.stock < 0).count()
        cards.append(_ai_card('负库存', f'{negative_count} 项',
                              url_for('material_list', stock_filter='negative', status='all')))
        if inventory_alert_enabled():
            low_count = Material.query.filter(_material_low_stock_filter()).count()
            cards.append(_ai_card('低库存', f'{low_count} 项',
                                  url_for('material_list', stock_filter='low', status='all')))

    warehouse_scope = f'入库、领料和盘点按「{warehouse.name}」统计。' if warehouse else ''
    summary = '，'.join(f"{card['title']} {card['meta']}" for card in cards)
    return f'今天业务概况。{warehouse_scope}{summary}。', cards


def _build_task_list(*, llm_configured, vision_enabled, registered_backups):
    today_value = date.today()
    tasks = []

    def add_task(score, module, title, basis, action, url=None, prompt=None, owner='人工确认'):
        tasks.append({
            'score': score,
            'priority': _ai_task_priority_label(score),
            'module': module,
            'title': title,
            'basis': basis,
            'action': action,
            'url': url or '#',
            'prompt': prompt,
            'owner': owner,
        })

    low_materials = []
    if inventory_alert_enabled():
        low_materials = (
            Material.query
            .filter(_material_low_stock_filter())
            .order_by((Material.stock - Material.reorder_point).asc(), Material.code.asc())
            .limit(8)
            .all()
        )
    negative_materials = (
        Material.query
        .filter(Material.stock < 0)
        .order_by(Material.stock.asc(), Material.code.asc())
        .limit(8)
        .all()
    )
    if negative_materials:
        examples = '、'.join(f'{item.code}/{normalize_stock_quantity(item.stock)}' for item in negative_materials[:4])
        add_task(
            96,
            '库存',
            '处理负库存异常',
            f'发现 {len(negative_materials)} 个负库存样本：{examples}',
            '先查最近出入库、调拨、盘点记录，确认是否补录入库或做盘点调整。',
            url_for('material_list'),
            '仓库异常工作台',
            '仓库主管',
        )
    if low_materials:
        examples = '、'.join(f'{item.code}/{normalize_stock_quantity(item.stock)}' for item in low_materials[:4])
        add_task(
            88,
            '采购',
            '低库存生成补货请购',
            f'低库存预警样本 {len(low_materials)} 个：{examples}',
            '扣减未到货采购后，生成采购申请草稿并由采购确认供应商和数量。',
            '#',
            '根据低库存生成采购申请草稿',
            '采购员',
        )

    purchase_summary = build_purchase_order_todo_summary()
    overdue_orders = (
        PurchaseOrder.query.options(joinedload(PurchaseOrder.supplier))
        .filter(purchase_order_overdue_filter(today_value))
        .order_by(PurchaseOrder.expected_date.asc(), PurchaseOrder.id.asc())
        .limit(5)
        .all()
    )
    if overdue_orders:
        first_order = overdue_orders[0]
        add_task(
            92,
            '采购',
            '催交逾期采购订单',
            f'逾期采购 {purchase_summary.get("overdue_count", 0)} 张，最早预计到货 {first_order.expected_date}。',
            '按供应商生成催交话术，记录延期原因和新的承诺到货日。',
            url_for('purchase_order_list', status='overdue', sort='expected_date', order='asc'),
            '生成催供应商跟进话术',
            '采购员',
        )

    pending_modules = PENDING_DOCUMENT_MODULES or []
    pending_items = []
    for config in pending_modules:
        count = config['model'].query.filter(config['model'].status.in_(config['status'])).count()
        if count:
            pending_items.append((config, count))
    pending_total = sum(count for _, count in pending_items)
    if pending_total:
        basis = '；'.join(f'{config["label"]}{count}张' for config, count in pending_items[:5])
        add_task(
            82,
            '单据',
            '清理待审批/待完成单据',
            f'当前待处理单据 {pending_total} 张：{basis}',
            '优先处理影响库存和采购到货的单据，避免账实不一致。',
            url_for('pending_documents_center') if 'pending_documents_center' in current_app.view_functions else url_for('index'),
            '今天优先处理什么',
            '业务主管',
        )

    missing_unit_count = Material.query.filter(Material.unit_id.is_(None)).count()
    missing_supplier_count = Material.query.filter(Material.supplier_id.is_(None)).count()
    missing_category_count = Material.query.filter(Material.category_id.is_(None)).count()
    if missing_unit_count or missing_supplier_count or missing_category_count:
        add_task(
            76,
            '基础资料',
            '补全物料基础属性',
            f'缺单位 {missing_unit_count} 个，缺默认供应商 {missing_supplier_count} 个，缺分类 {missing_category_count} 个。',
            '先补单位和分类，再维护默认供应商，避免采购、报表和导入匹配失败。',
            url_for('material_list'),
            '基础资料修复清单',
            '资料管理员',
        )

    if not llm_configured() or not vision_enabled():
        add_task(
            72,
            'AI助手',
            '完善大模型和图片识别配置',
            f'大模型 {"已配置" if llm_configured() else "未配置"}，图片识别 {"已启用" if vision_enabled() else "未启用"}。',
            '配置接口、模型和视觉模型后，测试送货单图片识别并保留人工确认。',
            url_for('system_settings_page'),
            '识图能力自检',
            '系统管理员',
        )

    backup_files = registered_backups()
    if not backup_files:
        add_task(
            70,
            '系统管理',
            '做一次数据库备份',
            '未发现数据库备份文件。',
            '在批量导入、升级、修改权限前先备份数据库。',
            url_for('backup_page'),
            '系统管理修复清单',
            '系统管理员',
        )

    week_ago = datetime.now() - timedelta(days=7)
    risky_log_count = OperationLog.query.filter(
        OperationLog.created_at >= week_ago,
        db.or_(
            OperationLog.operation_type.ilike('%delete%'),
            OperationLog.operation_type.ilike('%删除%'),
            OperationLog.operation_type.ilike('%反审%'),
            OperationLog.operation_content.ilike('%删除%'),
            OperationLog.operation_content.ilike('%反审%'),
        ),
    ).count()
    if risky_log_count:
        add_task(
            68,
            '审计',
            '复核近期高风险操作',
            f'近7天删除/反审类操作 {risky_log_count} 次。',
            '按用户、单据和时间复核操作原因，必要时导出留痕。',
            url_for('operation_audit_page', risk='1'),
            '操作日志审计',
            '管理员',
        )

    tasks.sort(key=lambda row: row['score'], reverse=True)

    if not tasks:
        add_task(
            40,
            '日常巡检',
            '保持每日 AI 巡检',
            '当前没有检测到高优先级异常。',
            '每天上班先运行 Agent 巡检，再处理新增待办和采购到货。',
            '#',
            'Agent巡检仓库',
            '业务主管',
        )

    cards = []
    for item in tasks[:16]:
        cards.append({
            'title': f'{item["priority"]} {item["module"]}：{item["title"]}',
            'meta': f'负责人：{item["owner"]}；依据：{item["basis"]}；动作：{item["action"]}',
            'url': item['url'],
            'prompt': item.get('prompt'),
        })

    lines = [
        '**AI任务清单**',
        f'- 生成时间：{datetime.now().strftime("%Y-%m-%d %H:%M")}；任务数 {len(tasks)} 项。',
        '- 规则：AI只生成执行清单和入口，不自动审核、不自动扣库存、不自动改权限、不自动删除数据。',
        '',
        '| 优先级 | 模块 | 任务 | 依据 | 建议动作 | 负责人 |',
        '|---|---|---|---|---|---|',
    ]
    for item in tasks[:12]:
        lines.append(
            f'| {item["priority"]} | {item["module"]} | {item["title"]} | {item["basis"]} | {item["action"]} | {item["owner"]} |'
        )
    lines.extend([
        '',
        '建议闭环顺序：先处理 P0/P1 库存和采购风险，再处理基础资料、系统配置和审计任务。每项任务都需要人工确认后进入对应业务页面处理。',
    ])

    return _ai_json_response(
        '\n'.join(lines),
        cards,
        [
            {'label': 'Agent巡检', 'url': '#', 'prompt': 'Agent巡检仓库'},
            {'label': '异常工作台', 'url': '#', 'prompt': '仓库异常工作台'},
            {'label': '采购工作台', 'url': '#', 'prompt': '采购工作台'},
            {'label': '软件建议', 'url': '#', 'prompt': '仓库管理软件改进建议'},
        ],
    )


def _ai_exception_workbench_response(message, context=None, force=False):
    if not force and not _ai_is_exception_workbench_question(message):
        return None
    if not _ai_capability_allowed('warehouse_insights'):
        return _ai_permission_denied_response('warehouse_insights')

    negative_materials = (
        Material.query.options(joinedload(Material.unit), joinedload(Material.category))
        .filter(Material.stock < 0)
        .order_by(Material.stock.asc(), Material.code.asc())
        .limit(5)
        .all()
    )
    low_materials = []
    if inventory_alert_enabled():
        low_materials = (
            Material.query.options(joinedload(Material.unit), joinedload(Material.category))
            .filter(_material_low_stock_filter())
            .order_by((Material.min_stock - Material.stock).desc(), Material.code.asc())
            .limit(5)
            .all()
        )

    cutoff = datetime.now() - timedelta(days=90)
    recent_out_material_ids = (
        db.session.query(StockTransaction.material_id)
        .filter(StockTransaction.transaction_type.in_(['out', 'transfer_out', 'adjustment_out']))
        .filter(StockTransaction.created_at >= cutoff)
        .filter(StockTransaction.material_id.isnot(None))
        .distinct()
        .subquery()
    )
    slow_query = Material.query.options(joinedload(Material.unit)).filter(Material.stock > 0)
    slow_query = slow_query.filter(~Material.id.in_(db.session.query(recent_out_material_ids.c.material_id)))
    slow_count = slow_query.count()
    include_prices = _ai_report_prices_visible()
    if include_prices:
        slow_query = slow_query.order_by((Material.stock * Material.price).desc())
    slow_materials = slow_query.order_by(Material.stock.desc(), Material.id).limit(5).all()

    pending_cards = _ai_pending_document_cards(limit=6)
    pending_count = 0
    for config in PENDING_DOCUMENT_MODULES or []:
        model = config.get('model')
        statuses = tuple(config.get('status') or ())
        if model and statuses:
            pending_count += model.query.filter(model.status.in_(statuses)).count()

    cards = []
    for material in negative_materials:
        unit_name = material.unit.name if material.unit else ''
        cards.append({
            'title': f'负库存 {material.code} {material.name}',
            'meta': f'当前库存 {normalize_stock_quantity(material.stock or 0)}{unit_name}。优先查最近出库、调拨、调整和反提交记录。',
            'url': url_for('material_list', search=material.code or material.name or ''),
        })
    negative_ids = {material.id for material in negative_materials}
    for material in low_materials:
        if material.id in negative_ids:
            continue
        unit_name = material.unit.name if material.unit else ''
        shortage = max(0, (material.min_stock or 0) - (material.stock or 0))
        cards.append({
            'title': f'低库存 {material.code} {material.name}',
            'meta': f'当前 {normalize_stock_quantity(material.stock or 0)}{unit_name}，最低 {normalize_stock_quantity(material.min_stock or 0)}{unit_name}，缺口 {normalize_stock_quantity(shortage)}{unit_name}。',
            'url': url_for('material_list', search=material.code or material.name or ''),
        })
    for material in slow_materials:
        unit_name = material.unit.name if material.unit else ''
        cards.append({
            'title': f'90天未出库 {material.code} {material.name}',
            'meta': f'当前库存 {normalize_stock_quantity(material.stock or 0)}{unit_name}'
                    + (f'，库存金额约 {float((material.stock or 0) * (material.price or 0)):,.2f}。' if include_prices else '。'),
            'url': url_for('material_list', search=material.code or material.name or ''),
        })
    cards.extend(pending_cards)

    lines = [
        '**仓库异常工作台**',
        f'- 负库存：{Material.query.filter(Material.stock < 0).count()} 项，先冻结继续出库并核对最近流水。',
        f'- 低库存：{Material.query.filter(_material_low_stock_filter()).count() if inventory_alert_enabled() else 0} 项，按缺口和生产需求转采购申请。',
        f'- 90天未出库且有库存：{slow_count} 项，建议核对呆滞、替代料和报废处理。',
        f'- 待处理单据：{pending_count} 张，优先处理影响库存的入库、领料、调拨、盘点和调整草稿。',
        '',
        '建议顺序：1. 负库存止血；2. 待完成入出库闭环；3. 低库存补货；4. 呆滞库存复核。'
    ]
    return _ai_json_response(
        '\n'.join(lines),
        cards[:16],
        [
            {'label': '待处理中心', 'url': url_for('pending_documents')},
            {'label': '库存查询', 'url': url_for('stock_query')},
            {'label': '库存预警', 'url': url_for('material_list', stock_filter='low')},
            {'label': '采购申请', 'url': url_for('purchase_request_add_page')},
        ],
    )
