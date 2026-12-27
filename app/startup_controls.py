"""Database dispatch controls. Keep this module next to the Flask entry and its flag files."""
import os


def _env_flag(name):
    return os.environ.get(name, '').strip().lower() in ('1', 'true', 'yes', 'on')


def startup_db_touch_disabled():
    """Disable startup database maintenance, including legacy repair hooks."""
    base_dir = os.path.dirname(__file__)
    no_touch_markers = (
        os.path.join(base_dir, 'WMS_NO_DB_TOUCH.flag'),
        os.path.join(base_dir, 'instance', 'WMS_NO_DB_TOUCH.flag'),
    )
    return (
        _env_flag('WMS_NO_DB_TOUCH')
        or any(os.path.exists(path) for path in no_touch_markers)
    )


def startup_db_upgrade_disabled():
    """Skip the main upgrade/bootstrap while retaining upgrade-only semantics."""
    return _env_flag('WMS_SKIP_STARTUP_DB_UPGRADE') or startup_db_touch_disabled()


def _run_startup_db_maintenance(callback):
    """Gate startup dispatch only; explicit maintenance calls remain usable."""
    if startup_db_touch_disabled():
        return None
    return callback()
