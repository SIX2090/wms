"""启动、打印和备份只接受当前应用装配的数据库路径，禁止猜测默认库。"""
from dataclasses import dataclass
from typing import Callable

from flask import current_app, has_app_context


@dataclass(frozen=True)
class MaintenancePaths:
    sqlite_path: Callable[[], str | None]
    backup_source: Callable[[], str]
    backup_directory: Callable[[], str]


def _current_sqlite_path():
    if not has_app_context():
        return None
    paths = current_app.extensions.get('wms_maintenance_paths')
    return paths.sqlite_path() if paths is not None else None
