"""File-backed SQLite startup and the final, independent bootstrap repair."""
import os
from datetime import datetime
from pathlib import Path

import runtime_guard
from sqlite_startup import _remove_backup_with_sidecars, _startup_backup_interval_seconds


class StartupDatabase:
    """Read the active application configuration on every call, even outside a request."""

    def __init__(self, app):
        self.app = app

    def _resolve_sqlite_db_path(self, uri=None, instance_path=None):
        """解析SQLite文件路径（Repair task: AUDIT-FULL-20261016-001-F02）。

        返回None表示非SQLite或内存库；调用者必须跳过维护，不得回落默认生产库。
        """
        try:
            if uri is None:
                uri = self.app.config.get('SQLALCHEMY_DATABASE_URI') or ''
            if not uri.startswith('sqlite:///') or uri == 'sqlite:///:memory:':
                return None
            db_path = uri[len('sqlite:///'):]
            if not os.path.isabs(db_path):
                base = instance_path or self.app.instance_path
                db_path = os.path.normpath(os.path.join(base, db_path))
            return db_path.replace('\\', '/')
        except Exception:
            return None

    def get_database_file_path(self):
        uri = self.app.config.get('SQLALCHEMY_DATABASE_URI', '')
        if not uri.startswith('sqlite:///') or uri == 'sqlite:///:memory:':
            raise RuntimeError('仅支持 SQLite 文件数据库备份')
        path = uri.replace('sqlite:///', '', 1)
        # Flask-SQLAlchemy 将相对 sqlite:/// 路径解析到 self.app.instance_path 目录，
        # 直接用 CWD 相对路径会指向错误位置导致备份失败（数据库文件不存在）。
        if not os.path.isabs(path):
            path = os.path.join(self.app.instance_path, path)
        return path

    def backup_sqlite_on_startup(self):
        if self.app.config.get('TESTING'):
            return
        if (os.environ.get('WMS_SKIP_STARTUP_BACKUP') or '').strip().lower() in ('1', 'true', 'yes'):
            return
        resolved = self.app.extensions['wms_maintenance_paths'].sqlite_path()
        if not resolved:
            return
        db_path = Path(resolved).resolve()
        if runtime_guard.server_database_lease_active() and not runtime_guard.server_database_lease_active(db_path):
            raise RuntimeError('启动备份目标与当前数据库租约不一致')
        if not db_path.exists() or db_path.stat().st_size == 0:
            return
        backup_dir = Path(self.app.config.get('BACKUP_FOLDER') or Path(__file__).resolve().parent / 'backups')
        backup_dir.mkdir(parents=True, exist_ok=True)
        # BUG-2026-10-17-012-F05：启动备份必须防抖。2026-10-17 实测 37 秒内
        # 启动了 10 次、每次都全库复制，把此前正常快照全部挤出保留窗口。
        interval = _startup_backup_interval_seconds()
        existing = sorted(backup_dir.glob('auto_startup_*.db'),
                          key=lambda path: path.stat().st_mtime, reverse=True)
        if existing and interval:
            age = datetime.now().timestamp() - existing[0].stat().st_mtime
            if age < interval:
                self.app.logger.info('Startup database backup skipped: latest is %.0fs old (< %ss)',
                                age, interval)
                return
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        backup_path = backup_dir / f'auto_startup_{timestamp}.db'
        try:
            from sqlite_snapshot import create_snapshot
            create_snapshot(db_path, backup_path)
            try:
                keep = max(1, int(os.environ.get('WMS_STARTUP_BACKUP_KEEP', '10')))
            except (TypeError, ValueError):
                keep = 10
            backups = sorted(backup_dir.glob('auto_startup_*.db'),
                             key=lambda path: path.stat().st_mtime, reverse=True)
            for old_backup in backups[keep:]:
                _remove_backup_with_sidecars(old_backup)
            self.app.logger.info('Startup database backup created: %s', backup_path.name)
        except Exception:
            self.app.logger.exception('Startup database backup failed; earlier backups preserved')



def _repair_material_defaults(app, db, Unit, MaterialCategory, Material):
    """Only this final repair is best-effort. Earlier bootstraps own their transactions."""
    # 修复已有物料的空分类/单位
    try:
        default_unit = Unit.query.filter_by(name='个').first()
        default_cat = MaterialCategory.query.filter_by(name='默认分类').first()
        if default_unit:
            cnt = Material.query.filter(db.or_(Material.unit_id.is_(None), Material.unit_id == 0)).update(
                {Material.unit_id: default_unit.id}, synchronize_session=False)
            if cnt:
                app.logger.info(f'修复物料单位: {cnt} 条 → "{default_unit.name}"')
        if default_cat:
            cnt = Material.query.filter(db.or_(Material.category_id.is_(None), Material.category_id == 0)).update(
                {Material.category_id: default_cat.id}, synchronize_session=False)
            if cnt:
                app.logger.info(f'修复物料分类: {cnt} 条 → "{default_cat.name}"')
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        app.logger.warning(f'修复物料字段跳过: {e}')
