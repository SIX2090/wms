"""AI-C01 只读问答所需的上层应答。每个应用绑定一次，结果和权限按请求计算。"""
from dataclasses import dataclass
from typing import Callable

from flask import current_app


@dataclass(frozen=True)
class ReadAnswers:
    knowledge: Callable
    intent: Callable
    today: Callable
    exceptions: Callable
    sales: Callable
    health: Callable
    tasks: Callable
    roadmap: Callable
    navigation: Callable
    analysis: Callable


def read_answers() -> ReadAnswers:
    return current_app.extensions['wms_read_answers']


def can_query(capability: str) -> bool:
    return current_app.extensions['wms_ai_can_query'](capability)
