"""AI-R10 仓库工作台只读查询。仅在请求时解析当前用户和数据库会话。"""
from datetime import date

from flask_login import current_user
from sqlalchemy.orm import joinedload

from models import InOrder, InventoryCheck, Material, OutOrder
from models.ai import AIDocumentJob, AIDraftIdempotency, AIRun
from services.stock_predicates import _material_low_stock_filter


def _ai_ww_query_today_inbound_pending(*, offset=0, limit=5):
    """AI-R10 今日待收：InOrder status=pending。返回 (count, list[dict])。"""
    try:
        today = date.today()
        count = InOrder.query.filter_by(status='pending', date=today).count()
        records = (
            InOrder.query.options(joinedload(InOrder.supplier))
            .filter_by(status='pending', date=today)
            .order_by(InOrder.created_at.desc(), InOrder.id.desc())
            .offset(offset).limit(limit)
            .all()
        )
        items = []
        for o in records:
            items.append({
                'id': o.id,
                'title': o.order_no or f'入库单#{o.id}',
                'subtitle': (o.supplier.name if o.supplier else '') or '无供应商',
                'detail': f'{o.business_type or "采购入库"} · {o.date.strftime("%Y-%m-%d") if o.date else ""}',
                'jump_url': f'/in_order/{o.id}',
                'extra': {'status': o.status, 'created_at': o.created_at.isoformat() if o.created_at else ''},
            })
        return count, items
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError('工作台查询失败') from exc


def _ai_ww_query_today_outbound_pending(*, offset=0, limit=5):
    """AI-R10 今日待出：OutOrder status=pending。返回 (count, list[dict])。"""
    try:
        today = date.today()
        count = OutOrder.query.filter_by(status='pending', date=today).count()
        records = (
            OutOrder.query.options(joinedload(OutOrder.department))
            .filter_by(status='pending', date=today)
            .order_by(OutOrder.created_at.desc(), OutOrder.id.desc())
            .offset(offset).limit(limit)
            .all()
        )
        items = []
        for o in records:
            items.append({
                'id': o.id,
                'title': o.order_no or f'出库单#{o.id}',
                'subtitle': (o.department.name if o.department else '') or '无部门',
                'detail': f'{o.business_type or "领料单"} · {o.warehouse or ""} · {o.date.strftime("%Y-%m-%d") if o.date else ""}',
                'jump_url': f'/out_order/{o.id}',
                'extra': {'status': o.status, 'created_at': o.created_at.isoformat() if o.created_at else ''},
            })
        return count, items
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError('工作台查询失败') from exc


def _ai_ww_query_inventory_check_pending(*, offset=0, limit=5):
    """AI-R10 待盘：InventoryCheck status=pending。返回 (count, list[dict])。"""
    try:
        count = InventoryCheck.query.filter_by(status='pending').count()
        records = (
            InventoryCheck.query.filter_by(status='pending')
            .order_by(InventoryCheck.created_at.desc(), InventoryCheck.id.desc())
            .offset(offset).limit(limit)
            .all()
        )
        items = []
        for o in records:
            items.append({
                'id': o.id,
                'title': o.check_no or f'盘点单#{o.id}',
                'subtitle': o.warehouse or '',
                'detail': f'{o.date.strftime("%Y-%m-%d") if o.date else ""}',
                'jump_url': f'/check/{o.id}',
                'extra': {'status': o.status, 'created_at': o.created_at.isoformat() if o.created_at else ''},
            })
        return count, items
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError('工作台查询失败') from exc


def _ai_ww_query_abnormal_stock():
    """AI-R10 异常库存：负库存 + 低库存。返回 (count, list[dict])。"""
    try:
        items = []
        # 负库存
        negative_query = Material.query.filter(Material.stock < 0)
        negative = negative_query.order_by(Material.stock, Material.id).limit(5).all()
        for m in negative:
            items.append({
                'id': m.id,
                'title': m.code or f'物料#{m.id}',
                'subtitle': m.name or '',
                'detail': f'负库存 {m.stock}',
                'jump_url': f'/material/{m.id}',
                'extra': {'severity': 'high', 'stock': m.stock, 'type': 'negative'},
            })
        low_query = Material.query.filter(_material_low_stock_filter(), Material.stock >= 0)
        low = low_query.order_by(Material.id).limit(5).all()
        for m in low:
            items.append({
                'id': m.id,
                'title': m.code or f'物料#{m.id}',
                'subtitle': m.name or '',
                'detail': f'低库存 {m.stock}/{m.min_stock or 0}',
                'jump_url': f'/material/{m.id}',
                'extra': {'severity': 'medium', 'stock': m.stock, 'min_stock': m.min_stock or 0, 'type': 'low'},
            })
        count = negative_query.count() + low_query.count()
        return count, items
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError('工作台查询失败') from exc


def _ai_ww_query_documents_pending_confirmation():
    """AI-R10 文档待确认：AIDocumentJob status=pending_confirmation。返回 (count, list[dict])。"""
    try:
        count = AIDocumentJob.query.filter_by(status='pending_confirmation', user_id=current_user.id).count()
        records = (
            AIDocumentJob.query.filter_by(status='pending_confirmation', user_id=current_user.id)
            .order_by(AIDocumentJob.created_at.desc())
            .limit(5)
            .all()
        )
        items = []
        for j in records:
            items.append({
                'id': j.id,
                'title': f'文档#{j.id}',
                'subtitle': j.supplier or j.customer or j.order_no or '未知来源',
                'detail': f'{j.document_type or "未知类型"} · {(j.source_text_summary or "")[:30]}',
                'jump_url': f'/ai/document_confirm/{j.confirmation_token}' if j.confirmation_token else '/ai/document_jobs',
                'extra': {'status': j.status, 'created_at': j.created_at.isoformat() if j.created_at else ''},
            })
        return count, items
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError('工作台查询失败') from exc


def _ai_ww_query_failed_tasks():
    """AI-R10 失败任务：AIDocumentJob status=failed + AIRun status=failed。返回 (count, list[dict])。"""
    try:
        items = []
        jobs = AIDocumentJob.query.filter_by(status='failed', user_id=current_user.id)
        runs = AIRun.query.filter_by(status='failed', user_id=current_user.id)
        failed_jobs = (
            jobs
            .order_by(AIDocumentJob.created_at.desc())
            .limit(5)
            .all()
        )
        for j in failed_jobs:
            items.append({
                'id': j.id,
                'title': f'文档任务#{j.id}',
                'subtitle': j.document_type or '未知类型',
                'detail': f'失败：{(j.error_message or "")[:40]}',
                'jump_url': '/ai/document_jobs?status=failed',
                'extra': {'status': 'failed', 'type': 'document_job', 'created_at': j.created_at.isoformat() if j.created_at else ''},
            })
        failed_runs = runs.order_by(AIRun.started_at.desc(), AIRun.id.desc()).limit(5).all()
        for r in failed_runs:
            items.append({
                'id': r.id,
                'title': f'AI运行#{r.id}',
                'subtitle': r.endpoint or '未知入口',
                # AI-R10-F03：非文档调用没有独立历史页，只在本人队列显示运行信息。
                'detail': '调用失败',
                'jump_url': '',
                'extra': {'status': 'failed', 'type': 'ai_run', 'created_at': r.started_at.isoformat() if r.started_at else ''},
            })
        count = jobs.count() + runs.count()
        return count, items
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError('工作台查询失败') from exc


def _ai_ww_query_unfinished_drafts():
    """AI-R10 未完成草稿：AIDraftIdempotency status=processing。返回 (count, list[dict])。"""
    try:
        count = AIDraftIdempotency.query.filter_by(status='processing', user_id=current_user.id).count()
        records = (
            AIDraftIdempotency.query.filter_by(status='processing', user_id=current_user.id)
            .order_by(AIDraftIdempotency.created_at.desc())
            .limit(5)
            .all()
        )
        items = []
        for d in records:
            items.append({
                'id': d.id,
                'title': f'{d.draft_type or "草稿"}#{d.draft_id or d.id}',
                'subtitle': d.draft_no or '无单号',
                'detail': f'{d.capability or ""} · {d.source or ""}',
                'jump_url': '/ai/drafts?status=processing',
                'extra': {'status': d.status, 'created_at': d.created_at.isoformat() if d.created_at else ''},
            })
        return count, items
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError('工作台查询失败') from exc
