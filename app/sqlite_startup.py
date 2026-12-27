"""SQLite 启动维护的前置检查。导入时不打开数据库或执行备份。"""
import os


_maintenance_path = None
_logger = None


def configure_sqlite_maintenance(resolve_path, *, logger):
    """装配阶段仅保存回调，兼容尚未进入 Flask 上下文的维护命令。"""
    if not callable(resolve_path):
        raise TypeError('数据库维护必须绑定路径回调')
    global _maintenance_path, _logger
    _maintenance_path, _logger = resolve_path, logger


def _maintenance_logger():
    return _logger()


def _resolve_sqlite_db_path():
    if _maintenance_path is None:
        raise RuntimeError('未装配数据库维护路径')
    return _maintenance_path()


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


def _backfill_single_warehouse(db_path, *, logger, resolve_path):
    """启动期自动回填历史无仓库单据到默认仓库（BUG-2026-08-18-005）。

    系统早期采购入库单/领料单未强制选择仓库，单据 warehouse 为空字符串，
    报表按仓库过滤后这些历史单据“有数据也查不出来”。启动时若全库只有一个仓库且该仓是启用的默认仓库，
    则把 warehouse/location 为空的 in_order、production_requisition 及其
    关联 stock_transaction.location 回填为默认仓库名，无需人工执行命令。

    幂等：只处理 NULL/空串行。多仓或无启用的默认仓库时跳过回填。
    对应手工核对脚本 scripts/backfill_document_warehouse.py（dry-run 用）。
    """
    conn = None
    try:
        if db_path is None:
            db_path = resolve_path()
            if db_path is None:
                return
        if not os.path.exists(db_path):
            return
        import sqlite3
        conn = sqlite3.connect(db_path, timeout=60)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute('PRAGMA journal_mode=WAL')
        cur.execute('PRAGMA busy_timeout=60000')

        cur.execute('BEGIN EXCLUSIVE')
        default_wh = cur.execute(
            "SELECT name FROM warehouse "
            "WHERE is_default = 1 AND status = 'active' "
            "AND (SELECT COUNT(*) FROM warehouse) = 1"
        ).fetchone()
        if not default_wh:
            logger.info('[DB] 历史单据缺少唯一默认仓库，保留待核')
            return
        wh_name = default_wh['name']

        total_docs = 0
        total_txns = 0

        # 采购入库单 in_order：warehouse 为空 -> 默认仓库
        cur.execute(
            "SELECT id FROM in_order "
            "WHERE warehouse IS NULL OR TRIM(warehouse) = ''"
        )
        in_doc_ids = [r['id'] for r in cur.fetchall()]
        if in_doc_ids:
            cur.executemany(
                "UPDATE in_order SET warehouse = ? WHERE id = ?",
                [(wh_name, did) for did in in_doc_ids],
            )
            total_docs += len(in_doc_ids)
            for did in in_doc_ids:
                cur.execute(
                    "SELECT id FROM stock_transaction "
                    "WHERE reference_type = ? AND reference_id = ? "
                    "AND (location IS NULL OR TRIM(location) = '')",
                    ('in_order', did),
                )
                txn_ids = [r['id'] for r in cur.fetchall()]
                if txn_ids:
                    cur.executemany(
                        "UPDATE stock_transaction SET location = ? WHERE id = ?",
                        [(wh_name, tid) for tid in txn_ids],
                    )
                    total_txns += len(txn_ids)

        # 领料单 production_requisition：warehouse 为空 -> 默认仓库
        cur.execute(
            "SELECT id FROM production_requisition "
            "WHERE warehouse IS NULL OR TRIM(warehouse) = ''"
        )
        req_doc_ids = [r['id'] for r in cur.fetchall()]
        if req_doc_ids:
            cur.executemany(
                "UPDATE production_requisition SET warehouse = ? WHERE id = ?",
                [(wh_name, did) for did in req_doc_ids],
            )
            total_docs += len(req_doc_ids)
            for did in req_doc_ids:
                cur.execute(
                    "SELECT id FROM stock_transaction "
                    "WHERE reference_type = ? AND reference_id = ? "
                    "AND (location IS NULL OR TRIM(location) = '')",
                    ('requisition', did),
                )
                txn_ids = [r['id'] for r in cur.fetchall()]
                if txn_ids:
                    cur.executemany(
                        "UPDATE stock_transaction SET location = ? WHERE id = ?",
                        [(wh_name, tid) for tid in txn_ids],
                    )
                    total_txns += len(txn_ids)

        if total_docs or total_txns:
            conn.commit()
            logger.info(
                f'[DB] 历史单据仓库回填完成：单据 {total_docs} 条、'
                f'流水 {total_txns} 条 -> 默认仓库 [{wh_name}]'
            )
        else:
            logger.info('[DB] 无空仓库历史单据，跳过回填')
    except Exception as e:
        try:
            logger.error(
                f'backfill_empty_warehouse_documents 回填失败: {e}', exc_info=True)
        except Exception:
            pass
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _sync_default_print_templates(db_path, *, logger, resolve_path, inbound, outbound, ensure_excel):
    """启动期无条件同步内置打印模板类型/内容（BUG-2026-08-21-002）。

    ensure_default_print_templates() 仅在 initialize_database() 未被
    WMS_NO_DB_TOUCH=1 / WMS_SKIP_STARTUP_DB_UPGRADE=1 / *.flag 跳过时才运行；
    而 start_wms_offline.bat / start_wms_auto.bat 默认 WMS_NO_DB_TOUCH=1，
    导致「系统默认入库单模板」「系统默认领料单模板」的 template_type 始终为
    'html'、内容仍是旧样式（RECEIPT 副标题、序号/备注列、合计行、四格签名），
    修改后的 Excel 默认模板在线上永远不生效。

    本函数仿照 backfill_empty_warehouse_documents，用独立 sqlite 连接、独立于
    迁移开关无条件执行、幂等：把两个内置模板的 template_type 对齐为 'excel'、
    html_template_content 对齐为常量，并保证各自表内存在 is_default=1。
    """
    conn = None
    try:
        if db_path is None:
            db_path = resolve_path()
            if db_path is None:
                return
        if not os.path.exists(db_path):
            return
        import sqlite3
        conn = sqlite3.connect(db_path, timeout=60)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute('PRAGMA busy_timeout=60000')

        # 表名单一、逻辑一致；表名来自下方固定白名单（非用户输入），
        # 仅作标识符拼接，值全部走 ? 参数化，无注入风险。
        builtins = (
            ('in_order_print_template', '系统默认入库单模板', inbound),
            ('out_order_print_template', '系统默认领料单模板', outbound),
        )
        changed = False
        for table, name, content in builtins:
            tbl = cur.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
            if not tbl:
                continue
            row = cur.execute(
                "SELECT id, template_type, html_template_content, excel_template_path FROM "
                + table + " WHERE name=?",
                (name,),
            ).fetchone()
            if row is None:
                has_default = cur.execute(
                    "SELECT 1 FROM " + table + " WHERE is_default=1 LIMIT 1"
                ).fetchone() is not None
                cur.execute(
                    "INSERT INTO " + table +
                    " (name, template_type, html_template_content, excel_template_path,"
                    " is_default, created_at, updated_at)"
                    " VALUES (?, 'excel', ?, ?, ?, datetime('now'), datetime('now'))",
                    (name, content, ensure_excel(table),
                     0 if has_default else 1),
                )
                changed = True
            else:
                tid = row['id']
                if (row['template_type'] or '') != 'excel':
                    cur.execute(
                        "UPDATE " + table + " SET template_type='excel', updated_at=datetime('now') WHERE id=?",
                        (tid,),
                    )
                    changed = True
                if (row['html_template_content'] or '') != content:
                    cur.execute(
                        "UPDATE " + table + " SET html_template_content=?, updated_at=datetime('now') WHERE id=?",
                        (content, tid),
                    )
                    changed = True
                # BUG-2026-08-22-002：内置模板缺 Excel 文件时补静态示例副本，
                # 下载/在线编辑/Excel 填充打印即刻可用；builtin_* 前缀为系统
                # 管理的内置副本，随内置版式升级；用户自己上传的文件不动。
                cur_path = (row['excel_template_path'] or '').strip()
                if not cur_path or cur_path.startswith('/static/uploads/print_templates/builtin_'):
                    excel_path = ensure_excel(table)
                    if excel_path and excel_path != cur_path:
                        cur.execute(
                            "UPDATE " + table + " SET excel_template_path=?, updated_at=datetime('now') WHERE id=?",
                            (excel_path, tid),
                        )
                        changed = True
            default_row = cur.execute(
                "SELECT 1 FROM " + table + " WHERE is_default=1 LIMIT 1"
            ).fetchone()
            if default_row is None:
                cur.execute("UPDATE " + table + " SET is_default=1 WHERE name=?", (name,))
                changed = True
        if changed:
            conn.commit()
            logger.info('[DB] 内置打印模板已同步为 Excel 默认样式')
    except Exception as e:
        try:
            logger.error(
                f'_ensure_default_print_templates_unconditional 同步失败: {e}', exc_info=True)
        except Exception:
            pass
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _remove_backup_with_sidecars(path):
    """删除备份文件及其 -wal/-shm/-journal 旁文件（只删 .db 会留下孤儿 sidecar）。"""
    from pathlib import Path
    for candidate in (path, Path(str(path) + '-wal'), Path(str(path) + '-shm'),
                      Path(str(path) + '-journal')):
        try:
            if candidate.exists():
                candidate.unlink()
        except OSError as exc:
            _maintenance_logger().warning('Failed to remove startup backup file %s: %s', candidate, exc)


def create_sqlite_online_backup(source_path, backup_path):
    """Publish a verified snapshot; failed attempts preserve the previous backup."""
    from sqlite_snapshot import create_snapshot
    create_snapshot(source_path, backup_path)
