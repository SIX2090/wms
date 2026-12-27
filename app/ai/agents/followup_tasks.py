"""AI-C11 仓库与采购任务、AI-SALES-F02 销售跟进。沿用各自的任务落库与失败路径。"""
from ai.analysis.task_list import _ai_pending_document_count
from ai.ops.agent_tasks import (
    _ai_add_agent_step, _ai_create_agent_task, _ai_fail_agent_task, _ai_finish_agent_task,
)
from ai.read_answers import can_query as _ai_capability_allowed
from core.settings import inventory_alert_enabled
from datetime import date, timedelta
from db import db
from flask import url_for
from models import (
    AdjustmentOrder, InOrder, InventoryCheck, Material, OutOrder, PurchaseOrder, PurchaseRequest,
    SalesOrder, TransferOrder,
)
from services.purchase_monitor import build_purchase_order_todo_summary
from services.stock_predicates import _material_low_stock_filter
from utils import normalize_stock_quantity


def _ai_run_warehouse_patrol_agent():
    if not _ai_capability_allowed('warehouse_patrol_agent'):
        return None, 'warehouse_patrol_agent denied'
    task = _ai_create_agent_task('warehouse_patrol', '仓库每日巡检：库存风险、待处理单据、草稿阻塞和采购到货阻塞。')
    try:
        negative_count = Material.query.filter(Material.stock < 0).count()
        alerts_enabled = inventory_alert_enabled()
        low_count = Material.query.filter(_material_low_stock_filter()).count() if alerts_enabled else 0
        _ai_add_agent_step(
            task,
            1,
            '库存风险扫描',
            'warehouse_insights',
            '物料库存、最低库存与库存预警设置',
            (f'负库存：{negative_count} 项；低库存：{low_count} 项。' if alerts_enabled
             else f'负库存：{negative_count} 项；库存预警未启用，未检测低库存。'),
            '打开库存预警',
            url_for('material_list', stock_filter='low'),
        )

        pending_count = _ai_pending_document_count()
        _ai_add_agent_step(
            task,
            2,
            '待处理单据闭环扫描',
            'warehouse_insights',
            '待入库、待出库、调拨、盘点与调整单据',
            f'影响库存闭环的待处理单据：{pending_count} 张。',
            '打开待办中心',
            url_for('pending_documents'),
        )

        draft_parts = []
        for label, model, endpoint in (
            ('入库草稿', InOrder, 'in_order_list'),
            ('出库草稿', OutOrder, 'out_order_list'),
            ('调拨草稿', TransferOrder, 'transfer_list'),
            ('盘点草稿', InventoryCheck, 'check_list'),
            ('调整草稿', AdjustmentOrder, 'adjustment_list'),
        ):
            count = model.query.filter_by(status='pending').count()
            if count:
                draft_parts.append(f'{label}：{count} 张')
        _ai_add_agent_step(
            task,
            3,
            '草稿阻塞扫描',
            'warehouse_insights',
            '仅仓库草稿单据；不执行提交、审核、完成操作',
            '；'.join(draft_parts) if draft_parts else '未发现仓库草稿阻塞。',
            '打开待办中心',
            url_for('pending_documents'),
        )

        purchase_summary = build_purchase_order_todo_summary()
        _ai_add_agent_step(
            task,
            4,
            '采购到货依赖扫描',
            'purchase_insights',
            '关联仓库收货的在途采购订单',
            f'在途采购订单：{purchase_summary.get("open_count", 0)} 张；逾期：{purchase_summary.get("overdue_count", 0)} 张。',
            '打开采购订单',
            url_for('purchase_order_list'),
        )
        summary = f'仓库巡检完成。库存风险 {negative_count + low_count} 项，待处理单据 {pending_count} 张，在途采购订单 {purchase_summary.get("open_count", 0)} 张。'
        if not alerts_enabled:
            summary += '库存风险仅含负库存；库存预警未启用，未检测低库存。'
        return _ai_finish_agent_task(task, 'completed', summary, url_for('pending_documents')), None
    except Exception:
        return _ai_fail_agent_task(task, '仓库巡检')


def _ai_run_purchase_followup_agent():
    if not _ai_capability_allowed('purchase_followup_agent'):
        return None, 'purchase_followup_agent denied'
    task = _ai_create_agent_task('purchase_followup', '采购跟进：逾期订单、即将到货、待处理申请和低库存补货。')
    try:
        summary = build_purchase_order_todo_summary()
        _ai_add_agent_step(
            task,
            1,
            '在途采购订单扫描',
            'purchase_insights',
            '待处理或部分入库的采购订单',
            f'在途订单：{summary.get("open_count", 0)} 张；采购待收：{normalize_stock_quantity(summary.get("pending_receipt_qty", 0))}（可再下推：{normalize_stock_quantity(summary.get("remaining_qty", 0))}）；逾期：{summary.get("overdue_count", 0)} 张。',
            '打开采购订单',
            url_for('purchase_order_list'),
        )

        today_value = date.today()
        due_soon_count = PurchaseOrder.query.filter(
            PurchaseOrder.status.in_(('pending', 'partial')),
            PurchaseOrder.expected_date.isnot(None),
            PurchaseOrder.expected_date >= today_value,
            PurchaseOrder.expected_date <= today_value + timedelta(days=3),
        ).count()
        _ai_add_agent_step(
            task,
            2,
            '即将到货扫描',
            'purchase_insights',
            '预计 3 天内到货的采购订单',
            f'3 天内到货采购订单：{due_soon_count} 张。',
            '打开采购订单',
            url_for('purchase_order_list'),
        )

        pending_request_count = PurchaseRequest.query.filter(PurchaseRequest.status.in_(('pending', 'approved'))).count()
        _ai_add_agent_step(
            task,
            3,
            '采购申请转单扫描',
            'purchase_insights',
            '待审批和已审批的采购申请',
            f'待审批或待转单的采购申请：{pending_request_count} 张。',
            '打开采购申请',
            url_for('purchase_request_list'),
        )

        alerts_enabled = inventory_alert_enabled()
        low_count = Material.query.filter(_material_low_stock_filter()).count() if alerts_enabled else 0
        _ai_add_agent_step(
            task,
            4,
            '低库存补货扫描',
            'purchase_request_draft',
            '低库存物料、在途采购订单剩余数量、待处理采购申请',
            (f'需复核的低库存物料：{low_count} 项。补货草稿仍需人工创建或显式 AI 草稿操作。' if alerts_enabled
             else '库存预警未启用，未检测低库存。补货草稿仍需人工创建或显式 AI 草稿操作。'),
            '创建补货草稿',
            '#',
            risk_level='draft',
        )
        task_summary = f'采购跟进完成。在途订单 {summary.get("open_count", 0)} 张，逾期 {summary.get("overdue_count", 0)} 张，3 天内到货 {due_soon_count} 张，待处理申请 {pending_request_count} 张。'
        if not alerts_enabled:
            task_summary += '库存预警未启用，未检测低库存。'
        return _ai_finish_agent_task(task, 'completed', task_summary, url_for('purchase_order_list')), None
    except Exception:
        return _ai_fail_agent_task(task, '采购跟进')


def _ai_run_sales_followup_agent():
    """AI-SALES-F02 销售履约跟进 Agent（4 步受控任务路径）。

    与 purchase_followup_agent 一致：走 AIAgentTask 流程，催发货话术恒不自动发送。
    """
    if not _ai_capability_allowed('sales_followup_agent'):
        return None, 'sales_followup_agent denied'
    task = _ai_create_agent_task('sales_followup', '销售履约跟进：待发货、逾期订单、部分发货停滞、缺货、客户催发货和合单候选。')

    today_value = date.today()
    pending_count = SalesOrder.query.filter(
        SalesOrder.status.in_(('draft', 'confirmed')),
        SalesOrder.shipment_status.in_(('pending', 'partial')),
        SalesOrder.delivery_date.isnot(None),
        SalesOrder.delivery_date >= today_value,
    ).count()
    _ai_add_agent_step(
        task,
        1,
        '待发货销售订单扫描',
        'sales_insights',
        '待发货或部分发货的销售订单',
        f'待发货销售订单：{pending_count} 张。',
        '打开销售订单',
        url_for('sales_order_list'),
    )

    overdue_count = SalesOrder.query.filter(
        SalesOrder.status.in_(('draft', 'confirmed')),
        SalesOrder.shipment_status.in_(('pending', 'partial')),
        SalesOrder.delivery_date.isnot(None),
        SalesOrder.delivery_date < today_value,
    ).count()
    _ai_add_agent_step(
        task,
        2,
        '逾期发货扫描',
        'sales_insights',
        '交货日期早于今天的销售订单',
        f'逾期销售订单：{overdue_count} 张。',
        '打开逾期销售订单',
        url_for('sales_order_list'),
    )

    # 部分发货停滞
    stalled_count = SalesOrder.query.filter(
        SalesOrder.shipment_status == 'partial',
        SalesOrder.status.in_(['draft', 'confirmed']),
    ).count()
    _ai_add_agent_step(
        task,
        3,
        '部分发货停滞扫描',
        'sales_insights',
        '部分发货且停滞超过 7 天的销售订单',
        f'部分发货停滞销售订单：{stalled_count} 张。',
        '打开部分发货停滞订单',
        url_for('sales_order_list'),
    )

    # 客户催发货话术（只读，不自动发送）
    urgency_count = (
        db.session.query(SalesOrder.customer_id)
        .filter(
            SalesOrder.status.in_(('draft', 'confirmed')),
            SalesOrder.shipment_status.in_(('pending', 'partial')),
            SalesOrder.delivery_date < today_value,
        )
        .distinct()
        .count()
    )
    _ai_add_agent_step(
        task,
        4,
        '客户催发货扫描',
        'sales_insights',
        '有逾期订单、需要跟进话术的客户（需人工确认）',
        f'有逾期订单的客户：{urgency_count} 家。催发货话术不会自动发送，需人工确认。',
        '生成客户跟进话术（只读）',
        '#',
        risk_level='read',
    )
    task_summary = (
        f'销售履约跟进完成。待发货 {pending_count} 张，逾期 {overdue_count} 张，'
        f'部分发货停滞 {stalled_count} 张，需跟进客户 {urgency_count} 家。'
    )
    return _ai_finish_agent_task(task, 'completed', task_summary, url_for('sales_order_list')), None
