"""运行服务与离线维护共用的OS锁；不导入Flask，不读取/修改业务库。"""
import atexit
import os
from pathlib import Path

# Repair task: AUDIT-FULL-20261016-001-F01


def resolve_existing_file(path):
    """Strict resolution, including synthetic Windows profiles without DOS mappings."""
    try:
        return path.resolve(strict=True)
    except PermissionError as denied:
        if (os.name != 'nt' or getattr(denied, 'winerror', None) != 5 or os.environ.get('FLASK_ENV') != 'testing'
                or '..' in path.parts):
            raise
        # A test setting alone grants nothing. Require the OS-owned LPAC profile,
        # pin every component, reject reparse points / hard links and check identity.
        try:
            from scripts.verify_db_guard import owned_test_file
            with owned_test_file(path) as checked:
                if checked == path and checked.samefile(path):
                    return checked
        except (ImportError, SystemExit, OSError, ValueError) as error:
            raise denied from error
        raise


def acquire_database_lease(path, create_parent=False):
    """返回持锁文件句柄；关闭/进程退出自动释放，残留锁文件不表示占用。"""
    target = Path(path).resolve()
    if create_parent:
        target.parent.mkdir(parents=True, exist_ok=True)
    handle = open(target.with_name('.' + target.name + '.wms.lock'), 'a+b')
    try:
        if handle.seek(0, os.SEEK_END) == 0:
            handle.write(b'0')
            handle.flush()
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, ImportError) as exc:
        handle.close()
        raise RuntimeError('数据库正在运行或维护，无法取得独占运行锁；请先停止对应WMS服务。') from exc
    return handle


_server_lease = None


def server_database_lease_active(path=None):
    """Only a live lease owned by this process identifies an explicit server startup."""
    return (_server_lease is not None and _server_lease[0] == os.getpid()
            and not _server_lease[1].closed
            and (path is None or Path(path).resolve() == _server_lease[2]))


def hold_server_database_lease(environ):
    """Hold the selected SQLite file's lease until this server process exits."""
    global _server_lease
    target = server_database_path(environ)
    if target is not None:
        lease = acquire_database_lease(target, create_parent=True)
        atexit.register(lease.close)
        _server_lease = (os.getpid(), lease, target)


def release_server_database_lease():
    """显式释放当前进程持有的 SQLite 独占运行锁（用于启动更新后安全接力重载）。"""
    global _server_lease
    lease_info = _server_lease
    _server_lease = None
    if lease_info is not None:
        handle = lease_info[1]
        try:
            if not handle.closed:
                handle.close()
        except OSError:
            pass


def server_database_path(environ):
    """按Flask SQLite相对路径语义定位；测试内存库、非SQLite不取文件锁。"""
    if environ.get('FLASK_ENV') == 'testing':
        return None
    uri = environ.get('DATABASE_URL') or 'sqlite:///inventory.db'
    if not uri.startswith('sqlite:///') or uri == 'sqlite:///:memory:':
        return None
    raw = uri[len('sqlite:///'):]
    path = Path(raw)
    if not path.is_absolute():
        path = Path(__file__).resolve().parent / 'instance' / path
    return path.resolve()
