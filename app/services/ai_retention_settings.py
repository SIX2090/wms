"""AI-R14-F01 管理页和清理任务共用的持久化保留策略，只读。"""
from core.settings import get_system_setting


def _ai_data_retention_config(dry_run=True):
    """构建 AI 数据保留配置：优先读取 SystemSetting 中管理员保存的值，缺省回退默认。

    持久化键：ai_retention_<category>_days（如 ai_retention_conversations_days）。
    """
    from ai.ops.data_retention import (
        CATEGORY_AUDIT as _DR_AUDIT,
        DEFAULT_RETENTION_DAYS as _DR_DEFAULT_DAYS,
        RetentionConfig,
        RetentionPolicy,
    )
    policies = []
    for category, default_days in _DR_DEFAULT_DAYS.items():
        raw = get_system_setting(f'ai_retention_{category}_days', '')
        try:
            days = int(raw) if raw not in ('', None) else int(default_days)
        except (TypeError, ValueError):
            days = int(default_days)
        if days < 0 or (days == 0 and category != _DR_AUDIT):
            days = int(default_days)
        policies.append(RetentionPolicy(
            category=category,
            retention_days=days,
            critical_exempt=(category == _DR_AUDIT),
            description=f'{category} 保留 {days if days > 0 else "永久"} 天',
        ))
    return RetentionConfig(policies=tuple(policies), dry_run=dry_run, enabled=True)
