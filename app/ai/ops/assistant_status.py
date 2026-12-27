"""AI-C15 按应用提供模型状态、备份目录读取及本地技能清单。"""
from dataclasses import dataclass
from typing import Callable

from flask import current_app


@dataclass(frozen=True)
class AssistantStatus:
    configured: Callable
    vision_enabled: Callable
    local_only: Callable
    model: Callable
    backups: Callable
    skills: Callable


def _status() -> AssistantStatus:
    return current_app.extensions['wms_assistant_status']
