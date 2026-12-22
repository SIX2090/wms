"""自动打印任务路由解析与入队服务（print_queue、mobile、native_api、outbound_qr_confirm 共用）。"""
from datetime import datetime, timedelta

from services.print_submit_policy import auto_print_on_submit_enabled
from db import db
from models import PrintJob, PrintRouteRule
from services.print_workstation import builtin_local_assignment, workstation_is_online
from services.warehouse_identity import resolve_warehouse_text


def _resolve_print_route(job_type, warehouse_name, include_unavailable=False):
    warehouse = None
    if warehouse_name:
        warehouse = resolve_warehouse_text(warehouse_name, strict=True)
    rules = PrintRouteRule.query.filter_by(business_event=job_type, enabled=True).order_by(
        PrintRouteRule.priority.asc(), PrintRouteRule.id.asc()).all()
    matching_rules = [rule for rule in rules if (
        rule.warehouse_id is None or (warehouse and rule.warehouse_id == warehouse.id))]
    if include_unavailable:
        return matching_rules[0] if matching_rules else None
    for rule in matching_rules:
        if (workstation_is_online(rule.workstation)
                and rule.printer.enabled and rule.printer.status == 'online'):
            return rule
    return None


def _resolve_job_assignment(job_type, warehouse_name):
    """解析打印任务派发目标，返回 dict(workstation_id, printer_id, route_rule_id)。"""
    route = _resolve_print_route(job_type, warehouse_name)
    if route:
        return {'workstation_id': route.workstation_id,
                'printer_id': route.printer_id, 'route_rule_id': route.id}
    offline_route = _resolve_print_route(job_type, warehouse_name, include_unavailable=True)
    if offline_route:
        return {'workstation_id': offline_route.workstation_id,
                'printer_id': offline_route.printer_id, 'route_rule_id': offline_route.id}
    builtin = builtin_local_assignment()
    if builtin:
        return {'workstation_id': builtin[0], 'printer_id': builtin[1],
                'route_rule_id': None}
    return {'workstation_id': None, 'printer_id': None, 'route_rule_id': None}


def enqueue_auto_print_job(job_type, target_id, warehouse_name, target_ids=None,
                           copies=1, created_by=None, source_event='auto'):
    """扫码/手工入库出库成功后自动创建打印任务，供桌面打印工作站或定向代理出纸。

    - BUG-2026-09-16-008：「提交后自动打印」总开关关闭时直接返回 None 不建任务；
    - 60 秒内同单同类型重复入队自动幂等去重；
    - 由调用方同一事务提交，保证单据与打印任务原子写入。
    """
    if not auto_print_on_submit_enabled():
        return None
    recent_cutoff = datetime.now() - timedelta(seconds=60)
    existing_auto = PrintJob.query.filter(
        PrintJob.job_type == job_type,
        PrintJob.target_id == target_id,
        PrintJob.target_ids == target_ids,
        PrintJob.copies == copies,
        PrintJob.status == 'pending',
        PrintJob.source_event == source_event,
        PrintJob.created_at >= recent_cutoff,
    ).order_by(PrintJob.id.desc()).first()
    if existing_auto is not None:
        return existing_auto
    assignment = _resolve_job_assignment(job_type, warehouse_name)
    job = PrintJob(
        job_type=job_type,
        target_id=target_id,
        target_ids=target_ids,
        copies=copies,
        status='pending',
        created_by=created_by,
        workstation_id=assignment['workstation_id'],
        printer_id=assignment['printer_id'],
        route_rule_id=assignment['route_rule_id'],
        source_event=source_event,
    )
    db.session.add(job)
    db.session.flush()
    return job
