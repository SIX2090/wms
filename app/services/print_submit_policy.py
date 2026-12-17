"""Single policy for auto-enqueued and stale print work."""
from core.settings import get_system_setting_bool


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
    from services.runtime_status import external_operations_paused
    if external_operations_paused():
        return False
    return get_system_setting_bool('auto_print_on_submit', True)
