"""打印队列与工作站管理页共用的在线判定。"""
from datetime import datetime, timedelta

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


BUILTIN_WS_CODE = 'LOCAL-SERVER'


def builtin_local_assignment():
    """内置本机代理可用时返回 (workstation_id, printer_id)，否则 None。

    「可用」= 内置工作站启用且心跳在线 + 至少一台启用的在线打印机
    （优先 Windows 默认打印机）。供 enqueue_auto_print_job 零配置兜底调用。
    """
    from models import PrintDevice, PrintWorkstation
    ws = PrintWorkstation.query.filter_by(code=BUILTIN_WS_CODE, enabled=True).first()
    if not workstation_is_online(ws):
        return None
    printers = [d for d in PrintDevice.query.filter_by(
        workstation_id=ws.id, enabled=True).all() if d.status == 'online']
    if not printers:
        return None
    default = next((d for d in printers if d.is_default), printers[0])
    return ws.id, default.id
