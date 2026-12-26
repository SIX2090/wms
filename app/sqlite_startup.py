"""SQLite 启动维护的前置检查。导入时不打开数据库或执行备份。"""
import os


def _sqlite_table_has_print_job(db_path: str) -> bool:
    """返回 sqlite 库里是否存在 print_job 表（避免全新空库时无谓 PRAGMA）。"""
    import sqlite3
    try:
        conn = sqlite3.connect(db_path, timeout=30)
        try:
            row = conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name='print_job'"
            ).fetchone()
            return row is not None
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - 读不到判为无表，交给后续迁移兜底
        return False


def _startup_backup_interval_seconds():
    try:
        return max(0, int(os.environ.get('WMS_STARTUP_BACKUP_MIN_INTERVAL_SECONDS', '600')))
    except (TypeError, ValueError):
        return 600
