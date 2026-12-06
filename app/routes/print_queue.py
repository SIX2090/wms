#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 远程打印队列（print_queue）域路由。
#
# 用于「手机扫码出库 → 本地电脑打印机出纸」场景：
#   - 手机端：POST /print_queue/jobs  写入一条打印任务
#   - 桌面端：GET  /print_queue/station  打开守护页面（轮询 + 自动 window.print()）
#   - 桌面端：POST /print_queue/next  拉取下一条 pending 任务
#   - 桌面端：POST /print_queue/jobs/<id>/complete  标记完成
#   - 桌面端：POST /print_queue/jobs/<id>/fail     标记失败
#
# PRINT-ROUTING-F01-P3：Windows 本地打印代理（agent API v1，工作站令牌鉴权）：
#   - 代理端：POST /print_queue/api/v1/claim            认领本工作站下一条任务
#   - 代理端：POST /print_queue/api/v1/jobs/<id>/complete  上报打印完成
#   - 代理端：POST /print_queue/api/v1/jobs/<id>/fail       上报打印失败
#   - 代理端：POST /print_queue/api/v1/heartbeat          心跳上报在线状态 + 本地打印机列表
#   鉴权方式：Authorization: Bearer <工作站令牌>（管理页生成，免账号密码）
#
# SERVER-AUTOPRINT-01：内置本机打印代理（local_print_agent 模块，服务进程内
# 后台线程）复用本文件的认领/回收/派发/ptoken 逻辑；sync_workstation_printers /
# build_agent_print_url / mark_job_printed / _resolve_job_assignment 为两处共用的
# 单一事实来源；_resolve_job_assignment 在无任何路由规则时兜底到内置代理。
#
# 设计要点：
#   - 单台电脑方案：next 直接返回最早的 pending 任务，不做工作站路由
#   - 状态机：pending → printing → done/failed，attempts 防止死循环
#   - 拉取即占用：next 返回 pending 任务时同时将其置为 printing，避免重复拉取
#   - 超时回收：printing 超过 5 分钟未确认的任务，下次 next 时回收为 pending
#
# 注意：本文件顶部不用多行 """docstring""" 作为模块说明，会触发 lint 脚本
# strip_py_comments 把多行字符串折叠成一行、导致行号偏移、豁免注释检测失效。
from __future__ import annotations

from datetime import datetime, timedelta
from functools import wraps
import secrets

from flask import g, jsonify, render_template, request
from flask_login import current_user, login_required
from pydantic import BaseModel, field_validator

from db import db
from services.native_request_idempotency import native_request_idempotent
from utils import format_quantity, print_token_or_login_required, require_role


# ==================== pydantic 输入模型（A8） ====================

class CreatePrintJobRequest(BaseModel):
    """创建打印任务请求体。"""
    job_type: str  # out_order / in_order / label
    target_id: int | None = None  # 单据 ID（label 时为空）
    target_ids: str | None = None  # label 场景：逗号分隔物料 ID
    copies: int = 1
    force_reprint: bool = False  # 为 True 时允许绕过 5 分钟同单 pending 防连点去重

    @field_validator('job_type')
    @classmethod
    def validate_job_type(cls, v: str) -> str:
        if v not in ('out_order', 'in_order', 'label', 'material_archive'):
            raise ValueError('job_type 必须是 out_order / in_order / label / material_archive')
        return v

    @field_validator('copies')
    @classmethod
    def validate_copies(cls, v: int) -> int:
        if v < 1 or v > 99:
            raise ValueError('copies 必须在 1-99 之间')
        return v

    def validate_target(self) -> str | None:
        """校验目标 ID 与 job_type 匹配，返回错误描述或 None。"""
        if self.job_type == 'label':
            if not self.target_ids:
                return 'label 类型必须提供 target_ids'
        else:
            if not self.target_id:
                return f'{self.job_type} 类型必须提供 target_id'
        return None


class JobStatusRequest(BaseModel):
    """桌面端上报打印结果请求体。"""
    error_msg: str | None = None
    lease_token: str | None = None

    @field_validator('lease_token')
    @classmethod
    def validate_lease_token(cls, v: str | None) -> str | None:
        if v is not None and (not v.strip() or len(v) > 128):
            raise ValueError('打印租约无效')
        return v.strip() if v else None


class AgentClaimRequest(BaseModel):
    """打印代理认领任务请求体（当前无参数，保留扩展位）。"""


class AgentHeartbeatPrinter(BaseModel):
    """心跳上报的单台本地打印机。"""
    system_name: str
    status: str = 'ready'
    is_default: bool = False

    @field_validator('system_name')
    @classmethod
    def validate_system_name(cls, v: str) -> str:
        v = v.strip()
        if not v or len(v) > 200:
            raise ValueError('打印机系统名不能为空且不超过 200 字符')
        return v


class AgentHeartbeatRequest(BaseModel):
    """打印代理心跳请求体：代理版本 + 本地打印机列表。

    printers 三态语义（BUG-2026-08-24-005）：
    - None（缺省/null）：代理未上报或本机枚举失败（Print Spooler 停止/WMI 异常），
      服务端只保活工作站、不动打印机状态（避免把已有打印机误标 offline）；
    - 非空列表：正常 upsert，未上报的本工作站打印机置 offline；
    - 空列表 []：本机确实无打印机，按上报结果把已有打印机置 offline（此时是对的）。
    """
    version: str | None = None
    printers: list[AgentHeartbeatPrinter] | None = None


# ==================== 常量 ====================

PRINTING_TIMEOUT = timedelta(minutes=5)  # printing 状态超过此时间视为僵尸任务，回收
MAX_ATTEMPTS = 5  # 同一任务最多尝试次数，超过则标记 failed
WORKSTATION_ONLINE_WINDOW = timedelta(minutes=5)  # 心跳超过此窗口视为工作站离线


def workstation_is_online(ws):
    """工作站是否可派发任务：启用 + online 且心跳未超窗。

    last_heartbeat 为 NULL 时视为兼容模式（手工置 online、无代理心跳的部署，
    如阶段 1/2 的存量数据），仍按 status 字段判定，避免存量路由失效。
    """
    if not ws or not ws.enabled or ws.status != 'online':
        return False
    if ws.last_heartbeat is None:
        return True
    return (datetime.now() - ws.last_heartbeat) <= WORKSTATION_ONLINE_WINDOW


def _recover_zombie_printing_jobs(workstation_id=None):
    """回收 printing 超时的僵尸任务（代理/守护页崩溃后任务卡 printing）。

    BUG-2026-08-19-010：
    - v1 claim 原本无任何回收 → 代理崩溃后其任务永久卡 printing；
    - legacy next 按 created_at 回收 → 队列积压 >5min 的 pending 任务一旦被
      认领（置 printing），下次轮询立即按 created_at<回收线 重置回 pending，
      无限循环永远打不出。
    统一改按 printing_started_at（认领时间）判定；存量行该字段为 NULL 时退回
    created_at 近似。未达 MAX_ATTEMPTS 重置 pending，达到则 failed。
    workstation_id 限定只回收该工作站的僵尸（各代理只管自家任务）。
    """
    from app import PrintJob
    cutoff = datetime.now() - PRINTING_TIMEOUT
    query = PrintJob.query.filter_by(status='printing')
    if workstation_id is not None:
        query = query.filter_by(workstation_id=workstation_id)
    stale_jobs = [j for j in query.all()
                  if (j.printing_started_at or j.created_at) < cutoff]
    failed_ids = []
    recovered = 0
    for j in stale_jobs:
        if (j.attempts or 0) < MAX_ATTEMPTS:
            values = {'status': 'pending', 'printing_started_at': None, 'lease_token': None}
        else:
            values = {'status': 'failed', 'error_msg': '打印超时且尝试次数过多'}
        updated = PrintJob.query.filter_by(
            id=j.id, status='printing', lease_token=j.lease_token,
            printing_started_at=j.printing_started_at,
        ).update(values, synchronize_session=False)
        recovered += updated
        if updated == 1 and values['status'] == 'failed':
            failed_ids.append(j.id)
    if stale_jobs:
        db.session.commit()
    # PRINT-ROUTING-F01-P7：次数耗尽置 failed 的任务补告警（commit 后、独立事务）
    for job_id in failed_ids:
        try:
            from routes.print_alerts import notify_print_failed
            failed = PrintJob.query.populate_existing().filter_by(id=job_id, status='failed').first()
            if failed is not None:
                notify_print_failed(failed)
        except Exception:
            pass
    return recovered


def _migration_error_response(e):
    """print_job 表缺 printing_started_at 列（服务端未重启迁移）时给 503 明确
    提示，其余 DB 异常给 500，避免误导性的「服务器内部错误」。"""
    msg = str(e)
    if 'database is locked' in msg.lower() or 'database table is locked' in msg.lower():
        db.session.rollback()
        return jsonify({'status': 'error', 'msg': '打印队列忙，结果尚未保存，请稍后重试'}), 503
    if 'printing_started_at' in msg or 'no such column' in msg:
        return jsonify({'status': 'error',
                        'msg': '打印队列表待迁移：请重启 WMS 服务（启动会自动补列）'}), 503
    return jsonify({'status': 'error', 'msg': f'处理失败：{msg}'}), 500


def _claim_result_matches(job, lease_token):
    """仅允许当前 printing 租约上报结果，防止超时旧代理覆盖新认领。"""
    if job.status != 'printing':
        return False
    if not job.lease_token and not lease_token:
        return True
    return bool(lease_token) and secrets.compare_digest(job.lease_token or '', lease_token)


def _claim_pending_job(PrintJob, workstation_id=None):
    """以条件更新原子认领一条任务，避免并发代理拿到同一任务。"""
    query = PrintJob.query.filter_by(status='pending', workstation_id=workstation_id)
    candidates = query.order_by(PrintJob.created_at.asc()).all()
    candidate = next((item for item in candidates if (
        not item.printer_id or (item.printer and item.printer.enabled
                                 and item.printer.status == 'online'))), None)
    if not candidate:
        return None
    lease_token = secrets.token_urlsafe(24)
    updated = query.filter(PrintJob.id == candidate.id).update({
        'status': 'printing',
        'attempts': db.func.coalesce(PrintJob.attempts, 0) + 1,
        'printing_started_at': datetime.now(),
        'lease_token': lease_token,
    }, synchronize_session=False)
    if updated != 1:
        db.session.rollback()
        return None
    db.session.commit()
    return db.session.get(PrintJob, candidate.id)


def _resolve_print_route(job_type, warehouse_name, include_unavailable=False):
    from app import PrintRouteRule
    from services.warehouse_identity import resolve_warehouse_text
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
    """解析打印任务派发目标，返回 dict(workstation_id, printer_id, route_rule_id)。

    优先级（SERVER-AUTOPRINT-01）：
      1. 匹配且在线的路由规则 → 定向到规则指定工作站/打印机
      2. 匹配但离线/不可用的路由规则 → 仍定向到该工作站（等其上线补打，
         不降级到别处，保证专用打印机场景不串台）
      3. 无任何规则 → 内置本机打印代理可用（在线 + 有可用打印机）时兜底到内置
         工作站，实现「零配置开箱即自动打印」
      4. 以上都不满足 → 非定向（workstation_id=None），由网页打印工作站认领
    """
    route = _resolve_print_route(job_type, warehouse_name)
    if route:
        return {'workstation_id': route.workstation_id,
                'printer_id': route.printer_id, 'route_rule_id': route.id}
    offline_route = _resolve_print_route(job_type, warehouse_name, include_unavailable=True)
    if offline_route:
        return {'workstation_id': offline_route.workstation_id,
                'printer_id': offline_route.printer_id, 'route_rule_id': offline_route.id}
    from local_print_agent import builtin_local_assignment
    builtin = builtin_local_assignment()
    if builtin:
        return {'workstation_id': builtin[0], 'printer_id': builtin[1],
                'route_rule_id': None}
    return {'workstation_id': None, 'printer_id': None, 'route_rule_id': None}


def sync_workstation_printers(ws, printers):
    """心跳同步打印机列表：upsert PrintDevice，未上报的本工作站打印机置 offline。

    返回 (created, online)。agent API v1 心跳路由与内置本机打印代理
    （local_print_agent）共用，保证两处设备台账行为一致。
    printers 元素支持 pydantic 对象（.system_name/.status/.is_default）或
    同键 dict（内置代理本机枚举结果）。
    """
    from app import PrintDevice

    def _payload(p):
        if isinstance(p, dict):
            return (str(p.get('system_name') or '').strip(),
                    p.get('status'), p.get('is_default'))
        return p.system_name, p.status, p.is_default

    reported = {}
    for p in printers:
        name, _status, _is_default = _payload(p)
        if name:
            reported[name] = (_status, _is_default)
    existing = {d.system_name: d for d in PrintDevice.query.filter_by(workstation_id=ws.id).all()}
    created, online = 0, 0
    for name, (p_status, p_is_default) in reported.items():
        device = existing.get(name)
        if not device:
            device = PrintDevice(
                workstation_id=ws.id, system_name=name, display_name=name,
                printer_type='mixed', enabled=True,
            )
            db.session.add(device)
            created += 1
        device.status = 'online' if p_status != 'error' else 'error'
        device.is_default = bool(p_is_default)
        online += 1
    for name, device in existing.items():
        if name not in reported and device.enabled:
            device.status = 'offline'
    return created, online


def build_agent_print_url(job):
    """构造代理打印 URL：打印页路径 + 短时效 ptoken（免登录渲染）+ autoprint=1。

    agent API v1 claim 路由与内置本机打印代理共用。
    """
    from utils import generate_print_token
    print_url = _print_url(job)
    sep = '&' if '?' in print_url else '?'
    return f'{print_url}{sep}ptoken={generate_print_token(job.id, job.workstation_id)}&autoprint=1'


def mark_job_printed(job, ok, error_msg=None):
    """认领后回写打印结果（done/failed + printed_at + error_msg）并提交。

    调用方负责租约/归属校验（路由层）或本身就是认领方（内置代理）；
    实际写入仍核对读到的 printing 租约和认领时间，返回是否成功保存。
    失败时在 commit 后挂 PRINT-ROUTING-F01-P7 告警（独立事务，绝不阻断回写）。
    """
    from app import PrintJob
    if job.status != 'printing':
        db.session.rollback()
        return False
    job_id = job.id
    values = {'status': 'done' if ok else 'failed',
              'printed_at': datetime.now() if ok else None}
    if error_msg:
        values['error_msg'] = error_msg[:500]
    updated = PrintJob.query.filter_by(
        id=job_id, status='printing', lease_token=job.lease_token,
        printing_started_at=job.printing_started_at,
    ).update(values, synchronize_session=False)
    if updated != 1:
        db.session.rollback()
        return False
    db.session.commit()
    if not ok:
        try:
            from routes.print_alerts import notify_print_failed
            failed = PrintJob.query.populate_existing().filter_by(id=job_id, status='failed').first()
            if failed is not None:
                notify_print_failed(failed)
        except Exception:
            pass
    return True


def _print_url(job):
    if job.job_type == 'out_order':
        url = f'/out_order/{job.target_id}/print'
    elif job.job_type == 'in_order':
        url = f'/in_order/{job.target_id}/print'
    elif job.job_type == 'material_archive':
        url = f'/material_archive/{job.target_id}/print'
    else:
        url = f'/label/batch_print?ids={job.target_ids or ""}'
    if job.copies and job.copies > 1:
        url += ('&' if '?' in url else '?') + f'copies={job.copies}'
    return url


# PRINT-TEMPLATE-F07：芯烨 TSPL 指令直出（懒渲染，零表结构变更）。
# 判定打印机支持 TSPL 的显式标记是 PrintDevice.printer_type='tspl'；
# 另按系统/显示名称关键词兜底（零配置），便于未手动标记时也能识别芯烨/TSC 机。
_TSPL_PRINTER_KEYWORDS = ('tspl', 'tsc', 'xprinter', '芯烨')


def _printer_supports_tspl(printer):
    """判断目标打印机是否支持 TSPL 直出（printer_type='tspl' 或名称含关键词）。"""
    if printer is None:
        return False
    if (getattr(printer, 'printer_type', '') or '').strip().lower() == 'tspl':
        return True
    name = ((getattr(printer, 'system_name', '') or '') + ' '
            + (getattr(printer, 'display_name', '') or '')).lower()
    return any(k in name for k in _TSPL_PRINTER_KEYWORDS)


def _material_label_data(m):
    """物料 -> 标签数据 dict（取数口径与 label.py 的 batch_print 一致）。"""
    return {
        'code': m.code or '',
        'name': m.name or '',
        'spec': m.spec or '',
        'storage_location': getattr(m, 'storage_location', None) or '',
        'unit_name': m.unit.name if m.unit else '',
        'category_name': m.category.name if m.category else '',
        'supplier_name': m.supplier.name if m.supplier else '',
        'stock': format_quantity(m.stock or 0),
        'price': str(m.price) if m.price else '',
        'barcode': m.code or '',
        'date': datetime.now().strftime('%Y-%m-%d'),
    }


def _build_label_tspl_payload(target_ids, dpi=203):
    """按默认标签模板为一组物料渲染 TSPL 指令（每物料一张，顺序拼接）。

    无默认模板 / 无有效物料 / 渲染为空时返回 None，调用方回退 HTML 打印。
    """
    import json as _json
    from sqlalchemy.orm import joinedload
    from app import LabelTemplate, Material, _normalize_label_template_layout
    import tspl_render

    ids = [int(i) for i in str(target_ids or '').split(',') if i.strip().isdigit()]
    if not ids:
        return None
    template = (LabelTemplate.query.filter_by(is_default=True).first()
                or LabelTemplate.query.first())
    if template is None:
        return None
    try:
        layout = _json.loads(template.layout) if isinstance(template.layout, str) else (template.layout or {})
    except (ValueError, TypeError):
        layout = {}
    tpl = {
        'width': template.width, 'height': template.height,
        'cols': template.cols, 'rows': template.rows,
        'cell_width': template.cell_width, 'cell_height': template.cell_height,
        'layout': _normalize_label_template_layout(layout),
    }
    materials = Material.query.options(
        joinedload(Material.unit), joinedload(Material.category), joinedload(Material.supplier)
    ).filter(Material.id.in_(ids)).all()
    chunks = [tspl_render.render_label_tspl(tpl, _material_label_data(m), dpi=dpi) for m in materials]
    return ''.join(chunks) if chunks else None


def _job_tspl_view(job):
    """返回 {'print_method','payload'}，供 claim/next 响应附带。

    label 任务且目标打印机支持 TSPL 时现场渲染指令（print_method='tspl'）；
    其余情况 print_method='html'、payload=None，代理走既有浏览器打印。
    R4 降级兜底：渲染/查询任何异常都静默回退 html，绝不阻断打印任务下发。
    """
    view = {'print_method': 'html', 'payload': None}
    if getattr(job, 'job_type', None) != 'label':
        return view
    try:
        if not _printer_supports_tspl(getattr(job, 'printer', None)):
            return view
        payload = _build_label_tspl_payload(job.target_ids)
        if payload:
            view['print_method'] = 'tspl'
            view['payload'] = payload
    except Exception:
        pass
    return view


# 自动打印来源事件：enqueue_auto_print_job 各调用点使用的 source_event 取值
# （mobile 扫码提交/草稿确认、native App 入出库）。手动建任务（/print_queue/jobs）
# 走模型默认值 'manual'，不在此列——「提交后自动打印」总开关关闭时，巡检
# 只作废自动来源的滞留任务，手动任务不受影响（BUG-2026-09-16-008）。
AUTO_PRINT_SOURCE_EVENTS = (
    'auto',
    'scan_draft_confirm_in', 'scan_draft_confirm_out',
    'scan_inbound', 'scan_outbound',
    'scan_submit_in', 'scan_submit_out',
)


def auto_print_on_submit_enabled():
    """「提交后自动打印」总开关（BUG-2026-09-16-008）。

    默认开启（保持既有行为：提交入/出库自动建打印任务）；系统设置 → 打印参数
    可关闭。关闭后：enqueue_auto_print_job 不再建任务；check_print_health
    巡检把滞留的自动来源 pending 任务自动作废。
    """
    from app import get_system_setting_bool
    from services.runtime_status import external_operations_paused
    if external_operations_paused():
        return False
    return get_system_setting_bool('auto_print_on_submit', True)


def enqueue_auto_print_job(job_type, target_id, warehouse_name, target_ids=None,
                           copies=1, created_by=None, source_event='auto'):
    """扫码/手工入库出库成功后自动创建打印任务，供桌面打印工作站或定向代理出纸。

    - 有匹配路由规则且目标工作站/打印机在线时：创建「定向」任务（workstation_id /
      printer_id / route_rule_id 指向指定工作站），由该工作站的打印代理或专属队列
      （/print_queue/workstations/<id>/next）认领。
    - 无匹配路由规则（未配置，或目标工作站/打印机不在线）时：回退创建「未定向」任务
      （workstation_id=None），任意桌面打印工作站（/print_queue/next）即可认领并自动
      出纸，满足「手机提交 → 本地电脑自动打印、仅需两端同时登录」的轻量场景。
      SERVER-AUTOPRINT-01：无任何规则时若内置本机打印代理在线且有可用打印机，
      优先兜底定向到内置代理（零配置自动打印），再退化为未定向任务。
    - 任务始终创建，不阻塞业务操作；由调用方同一事务提交，保证单据与打印任务原子写入。
    - BUG-2026-09-16-008：「提交后自动打印」总开关关闭时直接返回 None 不建
      任务（全部调用点均不使用返回值，业务单据照常提交）；手动打印不受影响。
    """
    if not auto_print_on_submit_enabled():
        return None
    from app import PrintJob
    from datetime import datetime, timedelta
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


def _workstation_from_token():
    """从 Authorization: Bearer <token> 解析工作站；无效返回 None。"""
    from app import PrintWorkstation, hash_access_token
    auth = request.headers.get('Authorization', '')
    if not auth.startswith('Bearer '):
        return None
    token_value = auth.split(' ', 1)[1].strip()
    if not token_value:
        return None
    # BUG-2026-09-19-004：先按哈希查（新格式），未命中按明文兜底——
    # 命中存量明文行时原位升级为哈希（平滑迁移，代理配置无需变更）。
    ws = PrintWorkstation.query.filter_by(
        auth_token=hash_access_token(token_value), enabled=True).first()
    if ws:
        return ws
    legacy = PrintWorkstation.query.filter_by(auth_token=token_value, enabled=True).first()
    if legacy:
        try:
            legacy.auth_token = hash_access_token(token_value)
            db.session.commit()
        except Exception:
            db.session.rollback()
    return legacy


def _workstation_token_required(f):
    """打印代理 API 鉴权装饰器：工作站令牌有效时挂到 g.print_workstation。"""
    @wraps(f)
    def decorated_function(*args, **kwargs):  # no-test:reason=装饰器内部函数，能力由 print_queue_api_v1_* 路由测试覆盖
        ws = _workstation_from_token()
        if not ws:
            return jsonify({'status': 'error', 'msg': '工作站令牌无效或工作站已停用'}), 401
        g.print_workstation = ws
        return f(*args, **kwargs)
    return decorated_function


# no-test:reason=路由注册辅助函数，能力由各 print_queue_* 路由测试覆盖
def register_print_queue_routes(app):
    # pydantic:reason=本模块所有 POST 路由均使用 pydantic BaseModel 校验输入
    from app import csrf  # agent API v1 走工作站令牌鉴权，豁免 CSRF（无 Web 会话）

    @app.route('/print_queue/jobs', methods=['POST'])
    # pydantic:reason=请求体经 CreatePrintJobRequest（BaseModel）校验
    @csrf.exempt
    def print_queue_create_job():
        """手机端创建打印任务（Web 会话或移动端 Bearer 令牌均可）。

        手机端提交入库/出库后点"打印单据"、或物料档案详情页点"打印"时调用。
        桌面端 Web 走会话鉴权；移动端走 Bearer 令牌（无 Web 会话，故豁免 CSRF，
        与 native_api 各移动写接口 @csrf.exempt 一致）。
        """
        from app import get_bearer_user
        # 显式 Authorization 必须校验令牌，失败不回落 Cookie 会话。
        bearer_channel = bool(request.headers.get('Authorization'))
        user = get_bearer_user() if bearer_channel else (
            current_user if current_user.is_authenticated else None)
        if user is None:
            return jsonify({'status': 'error', 'success': False, 'msg': '未登录或 Bearer Token 无效'}), 401
        # BUG-2026-10-17-013-F07（审计 S3）：@csrf.exempt 只应服务 Bearer 客户端；
        # Web 会话分支必须自带 CSRF token，否则第三方站点可借登录态塞打印任务。
        # 测试环境关闭 WTF_CSRF_ENABLED 时跳过，避免存量用例需要构造 token。
        from session_csrf import validate_session_write
        error = None if bearer_channel else validate_session_write()
        if error is not None:
            return error
        if user.role != 'admin' and user.role != 'warehouse':
            return jsonify({'status': 'error', 'success': False, 'msg': '当前账号没有权限执行该操作'}), 403
        return _create_print_job(user)

    @native_request_idempotent('print_queue_create_job')
    def _create_print_job(user):
        """Commit the queue entry and its retry receipt in one transaction."""
        from app import PrintJob

        try:
            payload = request.get_json(silent=True) or {}
            req = CreatePrintJobRequest(**payload)
        except Exception as e:
            return jsonify({'status': 'error', 'msg': f'参数错误：{e}'}), 400

        err = req.validate_target()
        if err:
            return jsonify({'status': 'error', 'msg': err}), 400

        warehouse_name = ''
        if req.job_type == 'out_order':
            from app import OutOrder
            target = db.session.get(OutOrder, req.target_id)
            if not target:
                return jsonify({'status': 'error', 'msg': '领料单不存在'}), 404
            warehouse_name = target.warehouse or ''
        elif req.job_type == 'in_order':
            from app import InOrder
            target = db.session.get(InOrder, req.target_id)
            if not target:
                return jsonify({'status': 'error', 'msg': '采购入库单不存在'}), 404
            warehouse_name = target.warehouse or ''
        elif req.job_type == 'material_archive':
            from app import Material
            target = db.session.get(Material, req.target_id)
            if not target:
                return jsonify({'status': 'error', 'msg': '物料不存在'}), 404
        else:
            from app import Material
            ids = [int(value) for value in req.target_ids.split(',') if value.strip().isdigit()]
            if not ids or Material.query.filter(Material.id.in_(ids)).count() != len(set(ids)):
                return jsonify({'status': 'error', 'msg': '标签物料不存在或格式无效'}), 400

        from datetime import datetime, timedelta
        if not req.force_reprint:
            dedupe_cutoff = datetime.now() - timedelta(minutes=5)
            existing_pending = PrintJob.query.filter(
                PrintJob.job_type == req.job_type,
                PrintJob.target_id == req.target_id,
                PrintJob.target_ids == req.target_ids,
                PrintJob.copies == req.copies,
                PrintJob.status == 'pending',
                PrintJob.created_at >= dedupe_cutoff,
            ).order_by(PrintJob.id.desc()).first()
            if existing_pending is not None:
                return jsonify({
                    'status': 'success',
                    'msg': '该单据已在打印队列中等待出纸，已自动避免重复打印',
                    'job_id': existing_pending.id,
                    'deduplicated': True,
                })

        assignment = _resolve_job_assignment(req.job_type, warehouse_name)
        job = PrintJob(
            job_type=req.job_type,
            target_id=req.target_id,
            target_ids=req.target_ids,
            copies=req.copies,
            status='pending',
            created_by=user.id,
            workstation_id=assignment['workstation_id'],
            printer_id=assignment['printer_id'],
            route_rule_id=assignment['route_rule_id'],
        )
        db.session.add(job)
        db.session.commit()
        return jsonify({
            'status': 'success',
            'msg': '已加入打印队列，请到桌面端打印工作站查看',
            'job_id': job.id,
        })

    @app.route('/print_queue/next', methods=['POST'])
    @login_required
    @require_role('warehouse')
    def print_queue_next():
        """桌面端守护页面轮询：返回最早的 pending 任务，并将其置为 printing。

        同时回收 printing 超过 5 分钟的僵尸任务（BUG-2026-08-19-010：
        按 printing_started_at 判定，不再按 created_at 误回收积压任务）。
        """
        from app import PrintJob
        from pydantic import ValidationError
        from request_input import EmptyActionInput

        try:
            EmptyActionInput.model_validate_json(request.get_data() or b'{}')
        except ValidationError:
            return jsonify({'status': 'error', 'msg': '领取打印任务不接受额外参数'}), 400
        # 缺列时（服务端未重启迁移）给 503 明确提示，而非冒泡成 500
        try:
            _recover_zombie_printing_jobs()

            job = _claim_pending_job(PrintJob)
            if not job:
                return jsonify({'status': 'empty', 'msg': '队列为空'})
        except Exception as e:
            return _migration_error_response(e)

        print_url = _print_url(job)
        tspl_view = _job_tspl_view(job)

        return jsonify({
            'status': 'success',
            'job': {
                'id': job.id,
                'job_type': job.job_type,
                'target_id': job.target_id,
                'target_ids': job.target_ids,
                'copies': job.copies,
                'print_url': print_url,
                'print_method': tspl_view['print_method'],
                'payload': tspl_view['payload'],
                'lease_token': job.lease_token,
                'created_at': job.created_at.strftime('%Y-%m-%d %H:%M:%S') if job.created_at else '',
            }
        })

    @app.route('/print_queue/workstations/<int:workstation_id>/next', methods=['POST'])
    @login_required
    @require_role('admin')
    def print_queue_workstation_next(workstation_id):
        from app import PrintJob, PrintWorkstation
        from pydantic import ValidationError
        from request_input import EmptyActionInput

        try:
            EmptyActionInput.model_validate_json(request.get_data() or b'{}')
        except ValidationError:
            return jsonify({'status': 'error', 'msg': '领取打印任务不接受额外参数'}), 400
        workstation = db.session.get(PrintWorkstation, workstation_id)
        if not workstation or not workstation.enabled or workstation.status != 'online':
            return jsonify({'status': 'empty', 'msg': '工作站不可用'})
        # 缺列时（服务端未重启迁移）给 503 明确提示，而非冒泡成 500
        try:
            _recover_zombie_printing_jobs(workstation_id=workstation_id)
            job = _claim_pending_job(PrintJob, workstation_id)
            if not job:
                return jsonify({'status': 'empty', 'msg': '队列为空'})
        except Exception as e:
            return _migration_error_response(e)
        tspl_view = _job_tspl_view(job)
        return jsonify({'status': 'success', 'job': {
            'id': job.id, 'job_type': job.job_type, 'target_id': job.target_id,
            'target_ids': job.target_ids, 'copies': job.copies, 'print_url': _print_url(job),
            'print_method': tspl_view['print_method'], 'payload': tspl_view['payload'],
            'lease_token': job.lease_token,
            'printer_id': job.printer_id,
            'printer_system_name': job.printer.system_name if job.printer else '',
        }})

    @app.route('/print_queue/jobs/<int:job_id>/complete', methods=['POST'])
    @login_required
    @require_role('warehouse')
    def print_queue_complete(job_id):
        """桌面端标记任务完成。"""
        from app import PrintJob
        try:
            payload = request.get_json(silent=True) or {}
            req = JobStatusRequest(**payload)
        except Exception as e:
            return jsonify({'status': 'error', 'msg': f'参数错误：{e}'}), 400

        job = PrintJob.query.get_or_404(job_id)
        if job.status != 'printing' or (req.lease_token and not _claim_result_matches(job, req.lease_token)):
            return jsonify({'status': 'error', 'msg': '任务已重新认领或租约失效'}), 409
        values = {'status': 'done', 'printed_at': datetime.now()}
        if req.error_msg:
            values['error_msg'] = req.error_msg[:500]
        try:
            updated = PrintJob.query.filter_by(
                id=job.id, status='printing', lease_token=job.lease_token,
                printing_started_at=job.printing_started_at,
            ).update(values, synchronize_session=False)
            if updated != 1:
                db.session.rollback()
                return jsonify({'status': 'error', 'msg': '任务已重新认领或租约失效'}), 409
            db.session.commit()
        except Exception as e:
            return _migration_error_response(e)
        return jsonify({'status': 'success', 'msg': '已标记完成'})

    @app.route('/print_queue/jobs/<int:job_id>/fail', methods=['POST'])
    @login_required
    @require_role('warehouse')
    def print_queue_fail(job_id):
        """桌面端标记任务失败。"""
        from app import PrintJob
        try:
            payload = request.get_json(silent=True) or {}
            req = JobStatusRequest(**payload)
        except Exception as e:
            return jsonify({'status': 'error', 'msg': f'参数错误：{e}'}), 400

        job = PrintJob.query.get_or_404(job_id)
        if job.status != 'printing' or (req.lease_token and not _claim_result_matches(job, req.lease_token)):
            return jsonify({'status': 'error', 'msg': '任务已重新认领或租约失效'}), 409
        try:
            updated = PrintJob.query.filter_by(
                id=job.id, status='printing', lease_token=job.lease_token,
                printing_started_at=job.printing_started_at,
            ).update({'status': 'failed', 'printed_at': None,
                      'error_msg': (req.error_msg or '桌面端打印失败')[:500]},
                     synchronize_session=False)
            if updated != 1:
                db.session.rollback()
                return jsonify({'status': 'error', 'msg': '任务已重新认领或租约失效'}), 409
            db.session.commit()
        except Exception as e:
            return _migration_error_response(e)
        return jsonify({'status': 'success', 'msg': '已标记失败'})

    @app.route('/print_queue/station')
    @login_required
    @require_role('warehouse')
    def print_queue_station():
        """桌面端打印工作站守护页面。"""
        return render_template('print_station.html')

    @app.route('/material_archive/<int:material_id>/print')
    @print_token_or_login_required(job_type='material_archive')  # PRINT-ROUTING-F01-P3 + BUG-2026-08-24-002：ptoken 绑定目标物料档案
    def print_material_archive(material_id):
        """物料档案打印页：展示物料基础信息 + 全部档案图片。

        供手机端物料档案"打印"按钮生成的打印队列任务（job_type=material_archive）
        在桌面打印工作站渲染出纸，同时支持 Web 端直接访问。
        """
        from datetime import datetime
        from sqlalchemy.orm import joinedload
        from app import Material, MaterialImage
        material = Material.query.options(
            joinedload(Material.unit),
            joinedload(Material.category),
            joinedload(Material.supplier),
        ).get_or_404(material_id)
        try:
            images = (
                MaterialImage.query.filter_by(material_id=material_id)
                .order_by(MaterialImage.sort_order.asc(), MaterialImage.id.asc())
                .all()
            )
        except Exception:
            images = []
        return render_template(
            'material_archive_print.html',
            material=material,
            images=images,
            now=datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        )

    @app.route('/print_queue/stats')
    @login_required
    @require_role('warehouse')
    def print_queue_stats():
        """打印队列统计（守护页面展示用）。"""
        from app import PrintJob
        pending = PrintJob.query.filter_by(status='pending').count()
        printing = PrintJob.query.filter_by(status='printing').count()
        done = PrintJob.query.filter_by(status='done').count()
        failed = PrintJob.query.filter_by(status='failed').count()
        return jsonify({
            'status': 'success',
            'stats': {'pending': pending, 'printing': printing, 'done': done, 'failed': failed}
        })

    # ==================== agent API v1（Windows 打印代理，工作站令牌鉴权） ====================

    @app.route('/print_queue/api/v1/claim', methods=['POST'])
    # pydantic:reason=请求体经 AgentClaimRequest（BaseModel）校验
    @csrf.exempt
    @_workstation_token_required
    def print_queue_api_v1_claim():
        """打印代理认领本工作站最早的 pending 任务（认领即置 printing）。"""
        from app import PrintJob
        try:
            AgentClaimRequest(**(request.get_json(silent=True) or {}))
        except Exception as e:
            return jsonify({'status': 'error', 'msg': f'参数错误：{e}'}), 400
        ws = g.print_workstation
        if not workstation_is_online(ws):
            return jsonify({'status': 'empty', 'msg': '工作站离线或心跳超时，请先上报心跳'})
        # 认领前的数据库操作（僵尸回收 + 查询 pending + 置 printing）统一包在一个
        # try 里：若 print_job 表尚未迁移出 printing_started_at 列（服务端未重启，
        # 启动时会自动 ALTER 补列），给出明确错误而非误导性 500，便于运营定位。
        try:
            # BUG-2026-08-19-010：认领前回收本工作站僵尸任务（代理崩溃后卡 printing）
            _recover_zombie_printing_jobs(workstation_id=ws.id)
            job = _claim_pending_job(PrintJob, ws.id)
            if not job:
                return jsonify({'status': 'empty', 'msg': '队列为空'})
        except Exception as e:
            from flask import current_app as _cap
            _cap.logger.error("print claim 失败（workstation=%s）：%s", ws.id, e)
            return _migration_error_response(e)
        # 打印 URL 附短时效 ptoken（免登录渲染）与 autoprint=1（页面加载后自动打印）
        print_url = build_agent_print_url(job)
        tspl_view = _job_tspl_view(job)
        return jsonify({'status': 'success', 'job': {
            'id': job.id,
            'job_type': job.job_type,
            'target_id': job.target_id,
            'target_ids': job.target_ids,
            'copies': job.copies,
            'print_url': print_url,
            'print_method': tspl_view['print_method'],
            'payload': tspl_view['payload'],
            'lease_token': job.lease_token,
            'printer_id': job.printer_id,
            'printer_system_name': job.printer.system_name if job.printer else '',
        }})

    @app.route('/print_queue/api/v1/jobs/<int:job_id>/complete', methods=['POST'])
    # pydantic:reason=请求体经 JobStatusRequest（BaseModel）校验
    @csrf.exempt
    @_workstation_token_required
    def print_queue_api_v1_complete(job_id):
        """打印代理上报打印完成（仅允许本工作站的任务）。"""
        from app import PrintJob
        try:
            req = JobStatusRequest(**(request.get_json(silent=True) or {}))
        except Exception as e:
            return jsonify({'status': 'error', 'msg': f'参数错误：{e}'}), 400
        # 缺列时（服务端未重启迁移）给 503 明确提示，而非冒泡成 500
        try:
            job = db.session.get(PrintJob, job_id)
            if not job or job.workstation_id != g.print_workstation.id:
                return jsonify({'status': 'error', 'msg': '任务不存在或不属于本工作站'}), 404
            if not _claim_result_matches(job, req.lease_token):
                return jsonify({'status': 'error', 'msg': '任务已重新认领或租约失效'}), 409
            if not mark_job_printed(job, True, req.error_msg):
                return jsonify({'status': 'error', 'msg': '任务已重新认领或租约失效'}), 409
        except Exception as e:
            return _migration_error_response(e)
        return jsonify({'status': 'success', 'msg': '已标记完成'})

    @app.route('/print_queue/api/v1/jobs/<int:job_id>/fail', methods=['POST'])
    # pydantic:reason=请求体经 JobStatusRequest（BaseModel）校验
    @csrf.exempt
    @_workstation_token_required
    def print_queue_api_v1_fail(job_id):
        """打印代理上报打印失败（仅允许本工作站的任务）。"""
        from app import PrintJob
        try:
            req = JobStatusRequest(**(request.get_json(silent=True) or {}))
        except Exception as e:
            return jsonify({'status': 'error', 'msg': f'参数错误：{e}'}), 400
        try:
            job = db.session.get(PrintJob, job_id)
            if not job or job.workstation_id != g.print_workstation.id:
                return jsonify({'status': 'error', 'msg': '任务不存在或不属于本工作站'}), 404
            if not _claim_result_matches(job, req.lease_token):
                return jsonify({'status': 'error', 'msg': '任务已重新认领或租约失效'}), 409
            if not mark_job_printed(job, False, req.error_msg or '打印代理上报失败'):
                return jsonify({'status': 'error', 'msg': '任务已重新认领或租约失效'}), 409
        except Exception as e:
            return _migration_error_response(e)
        return jsonify({'status': 'success', 'msg': '已标记失败'})

    @app.route('/print_queue/api/v1/heartbeat', methods=['POST'])
    # pydantic:reason=请求体经 AgentHeartbeatRequest（BaseModel）校验
    @csrf.exempt
    @_workstation_token_required
    def print_queue_api_v1_heartbeat():
        """        打印代理心跳：刷新在线状态并同步本地打印机列表。

        - 上报的打印机 upsert 到 PrintDevice（按 workstation_id + system_name 匹配）
        - 本次未上报的本工作站打印机置 offline（已停用 enabled=False 的不动）
        """
        try:
            req = AgentHeartbeatRequest(**(request.get_json(silent=True) or {}))
        except Exception as e:
            return jsonify({'status': 'error', 'msg': f'参数错误：{e}'}), 400
        ws = g.print_workstation
        ws.status = 'online'
        ws.last_heartbeat = datetime.now()
        if req.printers is None:
            # BUG-2026-08-24-005：代理本机枚举失败/未上报 → 只保活工作站，不调用
            # sync_workstation_printers，避免空上报把已有打印机误标 offline。
            created, online = 0, None
        else:
            created, online = sync_workstation_printers(ws, req.printers)
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            return jsonify({'status': 'error', 'msg': '心跳处理失败，请稍后重试'}), 500
        return jsonify({
            'status': 'success',
            'msg': '心跳已记录',
            'data': {'workstation': ws.code, 'printers_online': online, 'printers_created': created},
        })
