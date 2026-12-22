import atexit
import logging
import os
import signal
import subprocess
import sys
from datetime import datetime

# 强制 UTF-8 输出，解决 Windows 控制台 GBK 乱码
if sys.platform == 'win32':
    import codecs
    sys.stdout = codecs.getwriter('utf-8')(sys.stdout.buffer, 'strict')
    sys.stderr = codecs.getwriter('utf-8')(sys.stderr.buffer, 'strict')

from waitress import serve

# Repair task: AUDIT-FULL-20261016-001-F01
# 必须在导入app（含启动DDL/回填）之前取得运行锁，恢复期间不能启动写库。
from runtime_guard import (
    hold_server_database_lease,
    release_server_database_lease,
    server_database_lease_active,
)
from pathlib import Path
from services.runtime_status import preflight_runtime_identity

preflight_runtime_identity(Path(__file__).resolve().parent)

hold_server_database_lease(os.environ)

from app import (
    Material,
    User,
    app,
    db,
    MaterialCategory,
    Unit,
    Supplier,
    _prepare_startup_files,
    _run_explicit_startup_maintenance,
    backup_sqlite_on_startup,
    initialize_database,
    init_notification_scheduler,
    run_due_wechat_share_jobs,
)

# AI_TASK: AI-DEPLOY-F01
# AI_TASK: AI-DEPLOY-F01-FIX-01
# 启动前可选从 GitHub main 更新：仅当系统设置 github_auto_update_enabled 开启时执行（默认关闭）。
# 环境变量 WMS_SKIP_AUTO_UPDATE=1 可强制跳过（测试、安装、特殊运维）。
import auto_update  # noqa: E402


LOG_FORMAT = "%(asctime)s - %(levelname)s - %(name)s - %(message)s"

# Module-level scheduler reference for graceful shutdown.
_scheduler = None


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")


def _log_level():
    level_name = str(app.config.get("LOG_LEVEL", "INFO")).upper()
    return getattr(logging, level_name, logging.INFO)


def _configure_console_logging():
    level = _log_level()
    formatter = logging.Formatter(LOG_FORMAT)

    for logger_name in ("waitress", "waitress.queue", "waitress.error"):
        logger = logging.getLogger(logger_name)
        logger.setLevel(level)
        logger.propagate = False
        logger.handlers.clear()

        handler = logging.StreamHandler(sys.stdout)
        handler.setLevel(level)
        handler.setFormatter(formatter)
        logger.addHandler(handler)


def _shutdown_scheduler(signum=None, frame=None):
    """Gracefully shut down the background scheduler on SIGTERM/SIGINT/exit."""
    global _scheduler
    if _scheduler is not None:
        try:
            if _scheduler.running:
                _scheduler.shutdown(wait=False)
                app.logger.info("Notification scheduler shut down (signal=%s)", signum)
        except Exception:
            app.logger.exception("Error shutting down scheduler")
        _scheduler = None


def _is_addr_in_use_error(exc: OSError) -> bool:
    """判断 OSError 是否为端口占用（Linux Errno 98 / Windows WinError 10048 / macOS 48）。"""
    return (getattr(exc, 'errno', None) in (98, 10048, 48)
            or 'address already in use' in str(exc).lower())


def _default_waitress_threads() -> int:
    """按 CPU 核数自适应的 Waitress 默认线程数（BUG-2026-09-13-001）。

    历史：默认值曾从 8 写死上调为 16（缓解生产日志中 queue depth 12 的排队）。
    但生产部署多为 2 vCPU / 2GB 低配云主机：Python GIL 下同进程纯计算无法
    多核并行，16 线程在 2 核机器上并不能提升吞吐，反而徒增内存占用
    （每线程栈 + 每请求上下文）与上下文切换开销，间接加剧排队。

    规则：4 线程起步，每核 4 线程，封顶 16（保持 4 核及以上机器的既有行为不变）。
    """
    cores = os.cpu_count() or 1
    return max(4, min(16, cores * 4))


def _resolve_waitress_threads(env) -> int:
    """解析最终线程数：WMS_THREADS 环境变量显式设置时优先，否则用自适应默认。

    环境变量值会 strip；空字符串/未设置视为未设置。非法值按原行为由 int() 抛错
    （启动期快速失败，便于现场发现配置笔误）。
    """
    raw = (env.get("WMS_THREADS") or "").strip()
    if raw:
        return int(raw)
    return _default_waitress_threads()


def _resolve_bind_host(env, config) -> str:
    """解析监听地址（S4 / F2.4）。

    默认仅绑定回环 ``127.0.0.1``，避免服务在 ``0.0.0.0`` 上默认暴露给整个网段。
    需要外部直连（不经 nginx 反代）时，显式设置 ``WMS_HOST``（如 ``WMS_HOST=0.0.0.0``）
    或 ``app.config['HOST']`` 覆盖。环境变量值会 strip；空串视为未设置。
    """
    explicit = (env.get("WMS_HOST") or config.get("HOST") or "").strip()
    return explicit or "127.0.0.1"


def _github_auto_update_setting_enabled() -> bool:
    """Read system setting github_auto_update_enabled; default False if unavailable."""
    try:
        with app.app_context():
            from app import github_auto_update_enabled
            return bool(github_auto_update_enabled())
    except Exception as e:  # noqa: BLE001
        print(f"[AUTO_UPDATE] 读取自动更新开关失败，默认关闭: {e}", flush=True)
        return False


def _relaunch_after_startup_update(status: dict) -> None:
    """实际拉取新代码后释放数据库租约并接力启动新版本进程，消除同进程混版运行。"""
    if not status.get("deps_ok", True):
        print(
            f"[AUTO_UPDATE][警告] 代码已更新但依赖安装失败（{status.get('deps_error') or '未知原因'}），"
            "仍将按新代码重新加载启动，由启动自检与依赖保护把关。",
            flush=True,
        )
    print(
        f"[AUTO_UPDATE] 检测到代码变更（{str(status.get('pre_sha') or '')[:10]} -> "
        f"{str(status.get('post_sha') or '')[:10]}），释放运行锁并重新加载新版本服务...",
        flush=True,
    )
    release_server_database_lease()
    reloaded_env = os.environ.copy()
    reloaded_env["WMS_SKIP_AUTO_UPDATE"] = "1"
    reloaded_env["WMS_AUTO_UPDATE_RELOADED"] = "1"
    cmd = [sys.executable, *sys.argv]
    if os.name == "nt":
        # Windows 上 os.execv 会使父进程立即退出导致计划任务/NSSM 误判停止；
        # 改为释放租约后同步接力等待新版本子进程，保持单实例托管生命周期。
        result = subprocess.run(cmd, env=reloaded_env)
        sys.exit(result.returncode)
    os.execve(sys.executable, cmd, reloaded_env)


def _run_startup_auto_update():
    """AI-DEPLOY-F01 / AI-DEPLOY-F01-FIX-01: 可选的启动前 GitHub 更新。

    默认关闭；仅当系统设置「启动时自动从 GitHub 更新」开启时执行。
    任何步骤失败都不阻断 WMS 启动。WMS_SKIP_AUTO_UPDATE=1 可强制跳过。
    实际拉取到新版本代码时自动释放租约并重载进程，确保全链路加载同一版本。
    """
    if os.environ.get("WMS_AUTO_UPDATE_RELOADED", "").strip().lower() in ("1", "true", "yes", "on"):
        print("[AUTO_UPDATE] 已处于更新后重载进程，跳过二次启动更新", flush=True)
        return
    if os.environ.get("WMS_SKIP_AUTO_UPDATE", "").strip().lower() in ("1", "true", "yes", "on"):
        print("[AUTO_UPDATE] WMS_SKIP_AUTO_UPDATE=1, 跳过启动前自动更新", flush=True)
        return
    if not _github_auto_update_setting_enabled():
        print(
            "[AUTO_UPDATE] 系统设置「启动时自动从 GitHub 更新」未开启（默认关闭），跳过自动更新",
            flush=True,
        )
        return
    print("=" * 60, flush=True)
    print("WMS 启动前自动更新检查（AI-DEPLOY-F01）", flush=True)
    print("=" * 60, flush=True)
    try:
        auto_update.main()
    except Exception as e:  # noqa: BLE001
        # 自动更新失败不阻断 WMS 启动，用现有代码启动保证可用性
        print(f"[AUTO_UPDATE][警告] 自动更新异常（不阻断启动）: {e}", flush=True)
    print("=" * 60, flush=True)
    status = getattr(auto_update, "LAST_UPDATE_STATUS", None)
    if isinstance(status, dict) and status.get("updated"):
        _relaunch_after_startup_update(status)


def main():
    _configure_console_logging()

    # P0-3 / R3 生效闭环：启动日志第一行输出 版本+关键配置 自检结果，
    # 让"改了什么、以什么配置跑"在日志里可核对（防"改了没重启"扯皮）。
    from startup_check import log_startup_self_check
    config_check_line = log_startup_self_check(app)

    # AI-DEPLOY-F01: 启动前自动从 GitHub 更新代码和依赖（失败不阻断启动）
    _run_startup_auto_update()

    # 端口/Host 支持环境变量覆盖：CI 测试时用 WMS_PORT=18080 避免与本机服务冲突
    # S4 / F2.4：默认仅绑回环（127.0.0.1），需外部直连时显式设 WMS_HOST=0.0.0.0。
    host = _resolve_bind_host(os.environ, app.config)
    port = int(os.environ.get("WMS_PORT", app.config.get("PORT", 8080)))
    # 线程数默认按 CPU 核数自适应（BUG-2026-09-13-001）：
    # 曾写死 16（8→16 为缓解 queue depth 12），但生产多为 2 vCPU/2GB 低配云主机，
    # GIL 下 16 线程不增吞吐，只增内存占用与上下文切换开销，反而加剧排队。
    # WMS_THREADS 可显式覆盖；SQLite 写仍由 BEGIN IMMEDIATE 串行化。
    threads = _resolve_waitress_threads(os.environ)

    # Initialize schema and bootstrap admin during explicit server startup only.
    try:
        _prepare_startup_files()
        with app.app_context():
            if server_database_lease_active():
                backup_sqlite_on_startup()
            _run_explicit_startup_maintenance()
            initialize_database()
            if os.environ.get("WMS_INIT_SAMPLE_DATA") == "1":
                init_test_data()
    except Exception:
        app.logger.exception("Database initialization failed")
        raise

    # P0-3：迁移哨兵自检（initialize_database 之后），缺失列/表一眼可见。
    db_check_line = log_startup_self_check(app, db=db, include_db=True)

    # F3.3：表/列/类型/FK 四维 schema diff——实物库与代码声明不一致即
    # 阻断启动（连错库/版本回滚未处理 schema 时不再带病运行）。
    # Read-only validation is independent of startup write controls.
    # A protected but incompatible database must fail before serving requests.
    from startup_check import verify_schema_or_raise
    schema_check_line = verify_schema_or_raise(app, db)
    app.logger.info(schema_check_line)

    print("=" * 60, flush=True)
    print("WMS server starting", flush=True)
    print(config_check_line, flush=True)
    print(db_check_line, flush=True)
    print(f"URL: http://127.0.0.1:{port}", flush=True)
    print(f"Bind: http://{host}:{port}", flush=True)
    print("Press Ctrl+C to stop", flush=True)
    print("=" * 60, flush=True)

    # SERVER-AUTOPRINT-01：内置本机打印代理（无人值守自动打印）。
    # 随服务进程常驻：自动心跳/认领定向到本机的打印任务并 kiosk 静默出纸，
    # 无需再打开「打印工作站」网页。WMS_LOCAL_PRINT_AGENT=0 可关闭。
    # 失败不阻断 WMS 主服务。
    try:
        from local_print_agent import start_local_print_agent
        start_local_print_agent(app, base_url=f"http://127.0.0.1:{port}")
    except Exception:
        app.logger.exception("Local print agent failed to start")

    global _scheduler
    try:
        _scheduler = init_notification_scheduler(app, db, Material, User)
        # F1.2：每日自动备份（AUTO_BACKUP_* 配置接入，失败 logger.exception 可见）
        from backup_scheduler import register_backup_jobs
        register_backup_jobs(_scheduler, app)
        _scheduler.add_job(
            lambda: run_due_wechat_share_jobs(),
            "interval",
            minutes=1,
            id="wechat_share_due_check",
            replace_existing=True,
            max_instances=1,
        )
        # PRINT-ROUTING-F01-P7：打印链路健康巡检（任务滞留/工作站离线告警）。
        # 失败不阻断调度器；告警内部独立事务且当日去重。
        def _print_health_check():
            with app.app_context():
                try:
                    from routes.print_alerts import check_print_health
                    check_print_health()
                except Exception:
                    app.logger.exception("Print health check failed")

        _scheduler.add_job(
            _print_health_check,
            "interval",
            minutes=1,
            id="print_health_check",
            replace_existing=True,
            max_instances=1,
        )
        app.logger.info("Notification scheduler started")
    except Exception:
        app.logger.exception("Notification scheduler failed to start")
        raise

    # Register graceful shutdown handlers: SIGTERM (container/service stop),
    # SIGINT (Ctrl+C), and atexit (normal interpreter exit).
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _shutdown_scheduler)
        except (ValueError, OSError):
            # signal.signal can fail when not in the main thread
            pass
    atexit.register(_shutdown_scheduler)

    try:
        app.logger.info("Starting Waitress on %s:%s with %s threads", host, port, threads)
        serve(app, host=host, port=port, threads=threads)
    except OSError as exc:
        if _is_addr_in_use_error(exc):
            # 端口占用是现场最高频的启动失败原因（旧实例未退出）。
            # 给操作员可读指引，而不是一串英文 traceback。
            app.logger.error("端口 %s 已被占用，WMS 启动失败", port)
            print(flush=True)
            print(f"[启动失败] 端口 {port} 已被占用：很可能有旧的 WMS 实例还在运行。", flush=True)
            print("处理方法：", flush=True)
            print("  1. 先运行 stop_wms_offline.bat 停止旧实例，再重新启动；", flush=True)
            print("  2. 或换端口启动：先执行 set WMS_PORT=18080（Linux: export WMS_PORT=18080）再启动。", flush=True)
            sys.exit(1)
        app.logger.exception("Server failed to start")
        raise
    except Exception:
        app.logger.exception("Server failed to start")
        raise


def init_test_data():
    """初始化测试数据，确保系统有可用的物料数据"""
    # 检查是否已有物料数据
    if Material.query.count() > 0:
        return

    print("[INIT] 创建默认测试物料数据...", flush=True)

    # 创建基础数据
    category = MaterialCategory.query.first()
    if not category:
        category = MaterialCategory(name="默认分类")
        db.session.add(category)

    unit = Unit.query.first()
    if not unit:
        unit = Unit(name="件")
        db.session.add(unit)

    supplier = Supplier.query.first()
    if not supplier:
        supplier = Supplier(name="默认供应商", contact="联系人", phone="13800138000")
        db.session.add(supplier)

    db.session.flush()

    # 创建测试物料
    materials = [
        {"code": "001", "name": "螺丝钉", "spec": "M4x20", "stock": 1000, "price": 0.5},
        {"code": "002", "name": "螺母", "spec": "M4", "stock": 500, "price": 0.3},
        {"code": "003", "name": "垫片", "spec": "Φ10", "stock": 800, "price": 0.2},
        {"code": "1001", "name": "电阻", "spec": "1KΩ", "stock": 2000, "price": 0.1},
        {"code": "1002", "name": "电容", "spec": "100μF", "stock": 1500, "price": 0.15},
        {"code": "A001", "name": "轴承", "spec": "6204", "stock": 100, "price": 25.0},
        {"code": "B001", "name": "密封圈", "spec": "O型", "stock": 300, "price": 2.5},
    ]

    for m in materials:
        if not Material.query.filter_by(code=m["code"]).first():
            mat = Material(
                code=m["code"],
                name=m["name"],
                spec=m["spec"],
                category_id=category.id,
                unit_id=unit.id,
                supplier_id=supplier.id,
                stock=m["stock"],
                price=m["price"],
                min_stock=10,
                created_at=datetime.now(),
            )
            db.session.add(mat)

    db.session.commit()
    print(f"[INIT] 已创建 {len(materials)} 条测试物料数据", flush=True)


if __name__ == "__main__":
    main()
