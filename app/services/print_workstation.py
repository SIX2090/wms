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
