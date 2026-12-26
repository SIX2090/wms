"""历史库存表约束检查与 SQLite 表重建。事务和提交由既有升级调用方持有。"""
from datetime import datetime
import logging


def _opening_stock_legacy_unique_index(cursor):
    """探测 opening_stock 上是否仍带 AI-OS-MW-001 的 UNIQUE(material_id, warehouse_id)。

    ARCH-OS-DOC-01：期初库存升级为多单据后，同物料同仓允许多行（不同单据各一份），
    这个全局唯一约束必须移除——否则第二张单直接撞约束 500。

    返回索引名（需重建表才能移除），无则返回 None。
    """
    try:
        cursor.execute("PRAGMA index_list(opening_stock)")
        indexes = cursor.fetchall()
    except Exception:
        return None
    for idx in indexes:
        # idx = (seq, name, unique, origin, partial)
        if len(idx) < 3 or not idx[2]:
            continue
        name = idx[1]
        try:
            cursor.execute("SELECT name FROM pragma_index_info(?, 'main') ORDER BY seqno", (name,))
            cols = [row[0] for row in cursor.fetchall()]
        except Exception:
            continue
        if cols == ['material_id', 'warehouse_id']:
            return name
    return None


def _opening_stock_rebuild_table(cursor):
    """SQLite 下重建 opening_stock 表以移除 UNIQUE(material_id, warehouse_id)。

    SQLite 不支持 ALTER TABLE DROP CONSTRAINT，只能走官方 12 步重建。
    调用前置条件（调用方已保证）：
      1. 已在 BEGIN EXCLUSIVE 事务内（本函数不自行提交）；
      2. 连接未开启 PRAGMA foreign_keys（本项目的 sqlite3.connect 未开），
         因此 DROP/RENAME 不会触发外键级联破坏 stock_transaction 等表。
    重建后由调用方比对行数，不一致则抛异常整体回滚。
    """
    if not cursor.connection.in_transaction:
        raise RuntimeError('期初库存重建缺少外层事务，拒绝执行')
    if not cursor.execute(
        "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=? COLLATE NOCASE",
        ('opening_stock',),
    ).fetchone():
        raise RuntimeError('主库缺少期初库存表，拒绝重建')
    # TEMP 对象可以遮蔽主库表；不能把已有对象当成本次迁移的临时表。
    if cursor.execute(
        "SELECT 1 FROM sqlite_master WHERE name=? COLLATE NOCASE "
        "UNION ALL SELECT 1 FROM sqlite_temp_master WHERE name COLLATE NOCASE IN (?, ?) LIMIT 1",
        ('opening_stock_new', 'opening_stock_new', 'opening_stock'),
    ).fetchone():
        raise RuntimeError('期初库存重建对象已存在或被临时对象遮蔽，请先人工核对')
    if cursor.execute('PRAGMA foreign_keys').fetchone()[0]:
        raise RuntimeError('外键约束已启用，拒绝重建期初库存表')
    # DROP 主表也会移除附着其上的 TEMP 触发器；无法证明其安全重建时保留原表。
    if cursor.execute(
        "SELECT 1 FROM sqlite_temp_master WHERE type='trigger' AND tbl_name=? COLLATE NOCASE LIMIT 1",
        ('opening_stock',),
    ).fetchone():
        raise RuntimeError('期初库存存在临时触发器，拒绝重建')
    # SQLite 不支持 DROP CONSTRAINT。保留原 CREATE TABLE 的列、默认值、
    # CHECK、外键与表选项，只移除能明确识别的旧双列 UNIQUE。
    # 任何无法识别的定义均拒绝重建，由调用方回滚。
    import re

    ddl_row = cursor.execute(
        "SELECT sql FROM main.sqlite_master WHERE type='table' AND name='opening_stock'"
    ).fetchone()
    ddl = ddl_row[0] if ddl_row else None
    if not isinstance(ddl, str):
        raise RuntimeError('无法读取期初库存表定义')
    opening = ddl.find('(')
    identifier = r'(?:"opening_stock"|`opening_stock`|\[opening_stock\]|opening_stock)'
    if opening < 0 or not re.fullmatch(
            r'\s*CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?' + identifier + r'\s*',
            ddl[:opening], flags=re.IGNORECASE):
        raise RuntimeError('期初库存表定义无法安全识别')

    parts = []
    start = opening + 1
    depth = 1
    i = start
    quote = None
    while i < len(ddl) and depth:
        ch = ddl[i]
        if quote:
            if ch == quote:
                if quote != ']' and i + 1 < len(ddl) and ddl[i + 1] == quote:
                    i += 2
                    continue
                quote = None
        elif ddl.startswith('--', i):
            end = ddl.find('\n', i + 2)
            i = len(ddl) if end < 0 else end + 1
            continue
        elif ddl.startswith('/*', i):
            end = ddl.find('*/', i + 2)
            if end < 0:
                raise RuntimeError('期初库存表定义注释不完整')
            i = end + 2
            continue
        elif ch in ("'", '"', '`', '['):
            quote = ']' if ch == '[' else ch
        elif ch == '(':
            depth += 1
        elif ch == ')':
            depth -= 1
            if depth == 0:
                parts.append(ddl[start:i])
                break
        elif ch == ',' and depth == 1:
            parts.append(ddl[start:i])
            start = i + 1
        i += 1
    if depth or quote:
        raise RuntimeError('期初库存表定义括号或引号不完整')
    suffix = ddl[i + 1:].strip().rstrip(';').strip()
    if suffix and not re.fullmatch(
            r'(?:WITHOUT\s+ROWID|STRICT)(?:\s*,\s*(?:WITHOUT\s+ROWID|STRICT))?',
            suffix, flags=re.IGNORECASE):
        raise RuntimeError('期初库存表选项无法安全识别')

    column_name = r'(?:{0}|"{0}"|`{0}`|\[{0}\])'
    legacy_constraint = re.compile(
        r'^\s*(?:CONSTRAINT\s+(?:"[^"]+"|`[^`]+`|\[[^\]]+\]|[A-Za-z_][\w$]*)\s+)?'
        r'UNIQUE\s*\(\s*' + column_name.format('material_id') + r'\s*,\s*'
        + column_name.format('warehouse_id') + r'\s*\)'
        r'(?:\s+ON\s+CONFLICT\s+(?:ROLLBACK|ABORT|FAIL|IGNORE|REPLACE))?\s*$',
        re.IGNORECASE,
    )
    kept = [part for part in parts if not legacy_constraint.fullmatch(part)]
    removed_constraint = len(parts) - len(kept)

    # 显式索引与触发器会随 DROP TABLE 被删除，迁移后必须原样重建。
    definitions = cursor.execute(
        "SELECT type, name, sql FROM main.sqlite_master "
        "WHERE tbl_name='opening_stock' AND type IN ('index','trigger') AND sql IS NOT NULL "
        "ORDER BY CASE type WHEN 'index' THEN 0 ELSE 1 END, name"
    ).fetchall()
    obsolete_indexes = set()
    for index in cursor.execute('PRAGMA main.index_list(opening_stock)').fetchall():
        name, unique, origin, partial = index[1], index[2], index[3], index[4]
        if not unique:
            continue
        keys = cursor.execute(
            'SELECT name, "desc", coll FROM pragma_index_xinfo(?, \'main\') WHERE "key"=1 ORDER BY seqno',
            (name,),
        ).fetchall()
        if [key[0] for key in keys] != ['material_id', 'warehouse_id']:
            continue
        if partial or any(key[1] or str(key[2]).upper() != 'BINARY' for key in keys):
            raise RuntimeError('期初库存含非标准唯一索引，拒绝重建')
        if origin == 'c':
            obsolete_indexes.add(name)
        elif origin == 'u' and not removed_constraint:
            raise RuntimeError('期初库存旧唯一约束无法安全识别')
        elif origin not in ('c', 'u'):
            raise RuntimeError('期初库存旧唯一键属于主键，不能安全移除')
    if not removed_constraint and not obsolete_indexes:
        raise RuntimeError('期初库存旧唯一约束无法安全识别')

    columns = cursor.execute('PRAGMA main.table_xinfo(opening_stock)').fetchall()
    if not columns or any(row[6] == 1 for row in columns):
        raise RuntimeError('期初库存包含无法复制的隐藏列')
    copied_columns = ['"' + row[1].replace('"', '""') + '"' for row in columns if row[6] == 0]
    if not copied_columns:
        raise RuntimeError('期初库存没有可复制的列')
    if not re.search(r'\bWITHOUT\s+ROWID\b', suffix, flags=re.IGNORECASE):
        # 隐式 rowid 可能被其他数据引用，必须保留；三个别名都被用户列遮蔽时拒绝。
        names = {row[1].lower() for row in columns}
        rowid = next((name for name in ('rowid', '_rowid_', 'oid') if name not in names), None)
        if rowid is None:
            raise RuntimeError('期初库存隐式 rowid 无法安全读取')
        copied_columns.insert(0, '"' + rowid + '"')
    column_list = ', '.join(copied_columns)

    # AUTOINCREMENT 的已删除 ID 也受 sqlite_sequence 保护；复制现存行不能恢复该高水位。
    sequence_table = cursor.execute(
        "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name='sqlite_sequence'"
    ).fetchone()
    old_sequences = (cursor.execute(
        "SELECT seq FROM main.sqlite_sequence WHERE name=?", ('opening_stock',)
    ).fetchall() if sequence_table else [])
    if len(old_sequences) > 1 or any(type(row[0]) is not int or row[0] < 0 for row in old_sequences):
        raise RuntimeError('期初库存自增序列无效，拒绝重建')
    cursor.execute('CREATE TABLE main.opening_stock_new (' + ','.join(kept) + ')'
                   + (' ' + suffix if suffix else ''))
    cursor.execute('INSERT INTO main.opening_stock_new (' + column_list + ') SELECT '
                   + column_list + ' FROM main.opening_stock')
    cursor.execute("DROP TABLE main.opening_stock")
    cursor.execute("ALTER TABLE main.opening_stock_new RENAME TO opening_stock")
    if old_sequences:
        new_sequences = cursor.execute(
            "SELECT seq FROM main.sqlite_sequence WHERE name=?", ('opening_stock',)
        ).fetchall()
        if len(new_sequences) > 1 or any(type(row[0]) is not int or row[0] < 0 for row in new_sequences):
            raise RuntimeError('期初库存重建后的自增序列无效')
        old_sequence = old_sequences[0][0]
        if new_sequences:
            cursor.execute("UPDATE main.sqlite_sequence SET seq=? WHERE name=?",
                           (max(old_sequence, new_sequences[0][0]), 'opening_stock'))
        elif re.search(r'\bAUTOINCREMENT\b', ddl, flags=re.IGNORECASE):
            cursor.execute("INSERT INTO main.sqlite_sequence(name, seq) VALUES (?, ?)",
                           ('opening_stock', old_sequence))
        else:
            raise RuntimeError('期初库存自增序列无法安全保留')
    for _kind, name, sql in definitions:
        if name not in obsolete_indexes:
            cursor.execute(sql)


def _location_inventory_rebuild_table(cursor):
    """SQLite 下重建 location_inventory 表以移除 UNIQUE(material_id, location)。

    SQLite 不支持 ALTER TABLE DROP CONSTRAINT，只能走官方 12 步重建。
    调用前置条件（调用方已保证）：
      1. 已在 BEGIN EXCLUSIVE 事务内（本函数不自行提交）；
      2. 连接未开启 PRAGMA foreign_keys（本项目的 sqlite3.connect 未开），
         因此 DROP/RENAME 不会触发外键级联破坏 stock_transaction 等表。
    失败由调用方回滚保存点；未知约束先保留原表，等待人工核对。
    """
    if not cursor.connection.in_transaction:
        raise RuntimeError('库位库存重建缺少外层事务，拒绝执行')
    if not cursor.execute(
        "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=? COLLATE NOCASE",
        ('location_inventory',),
    ).fetchone():
        raise RuntimeError('主库缺少库位库存表，拒绝重建')
    # TEMP 对象可以遮蔽主库表；不能把已有对象当成本次迁移的临时表。
    if cursor.execute(
        "SELECT 1 FROM sqlite_master WHERE name=? COLLATE NOCASE "
        "UNION ALL SELECT 1 FROM sqlite_temp_master WHERE name COLLATE NOCASE IN (?, ?) LIMIT 1",
        ('location_inventory_rebuild_tmp', 'location_inventory_rebuild_tmp', 'location_inventory'),
    ).fetchone():
        raise RuntimeError('库位库存重建对象已存在或被临时对象遮蔽，请先人工核对')
    if cursor.execute('PRAGMA foreign_keys').fetchone()[0]:
        raise RuntimeError('外键约束已启用，拒绝重建库位库存表')
    # DROP 主表也会移除附着其上的 TEMP 触发器；无法证明其安全重建时保留原表。
    if cursor.execute(
        "SELECT 1 FROM sqlite_temp_master WHERE type='trigger' AND tbl_name=? COLLATE NOCASE LIMIT 1",
        ('location_inventory',),
    ).fetchone():
        raise RuntimeError('库位库存存在临时触发器，拒绝重建')
    # SQLite 不支持 DROP CONSTRAINT。保留原 CREATE TABLE 的列、默认值、
    # CHECK、外键与表选项，只移除能明确识别的旧双列 UNIQUE。
    # 任何无法识别的定义均拒绝重建，由调用方回滚。
    import re

    ddl_row = cursor.execute(
        "SELECT sql FROM main.sqlite_master WHERE type='table' AND name='location_inventory'"
    ).fetchone()
    ddl = ddl_row[0] if ddl_row else None
    if not isinstance(ddl, str):
        raise RuntimeError('无法读取库位库存表定义')
    # 未知列约束保守拒绝；模型的两项外键可验证并随原 DDL 保留。
    if re.search(r'\b(?:DEFAULT|CHECK)\b', ddl, flags=re.IGNORECASE):
        raise RuntimeError('库位库存包含复杂列约束，拒绝重建')
    foreign_keys = cursor.execute('PRAGMA main.foreign_key_list(location_inventory)').fetchall()
    expected_foreign_keys = {('material_id', 'material', 'id'),
                             ('warehouse_id', 'warehouse', 'id')}
    seen_foreign_keys = set()
    for fk in foreign_keys:
        mapping = (str(fk[3]).lower(), str(fk[2]).lower(), str(fk[4]).lower())
        if (fk[1] != 0 or mapping not in expected_foreign_keys or mapping in seen_foreign_keys
                or str(fk[5]).upper() != 'NO ACTION' or str(fk[6]).upper() != 'NO ACTION'
                or str(fk[7]).upper() != 'NONE'):
            raise RuntimeError('库位库存包含未知外键，拒绝重建')
        seen_foreign_keys.add(mapping)
    if not foreign_keys and re.search(r'\b(?:REFERENCES|FOREIGN)\b', ddl, flags=re.IGNORECASE):
        raise RuntimeError('库位库存外键定义无法安全识别')
    opening = ddl.find('(')
    identifier = r'(?:"location_inventory"|`location_inventory`|\[location_inventory\]|location_inventory)'
    if opening < 0 or not re.fullmatch(
            r'\s*CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?' + identifier + r'\s*',
            ddl[:opening], flags=re.IGNORECASE):
        raise RuntimeError('库位库存表定义无法安全识别')

    parts = []
    start = opening + 1
    depth = 1
    i = start
    quote = None
    while i < len(ddl) and depth:
        ch = ddl[i]
        if quote:
            if ch == quote:
                if quote != ']' and i + 1 < len(ddl) and ddl[i + 1] == quote:
                    i += 2
                    continue
                quote = None
        elif ddl.startswith('--', i):
            end = ddl.find('\n', i + 2)
            i = len(ddl) if end < 0 else end + 1
            continue
        elif ddl.startswith('/*', i):
            end = ddl.find('*/', i + 2)
            if end < 0:
                raise RuntimeError('库位库存表定义注释不完整')
            i = end + 2
            continue
        elif ch in ("'", '"', '`', '['):
            quote = ']' if ch == '[' else ch
        elif ch == '(':
            depth += 1
        elif ch == ')':
            depth -= 1
            if depth == 0:
                parts.append(ddl[start:i])
                break
        elif ch == ',' and depth == 1:
            parts.append(ddl[start:i])
            start = i + 1
        i += 1
    if depth or quote:
        raise RuntimeError('库位库存表定义括号或引号不完整')
    suffix = ddl[i + 1:].strip().rstrip(';').strip()
    if suffix and not re.fullmatch(
            r'(?:WITHOUT\s+ROWID|STRICT)(?:\s*,\s*(?:WITHOUT\s+ROWID|STRICT))?',
            suffix, flags=re.IGNORECASE):
        raise RuntimeError('库位库存表选项无法安全识别')

    column_name = r'(?:{0}|"{0}"|`{0}`|\[{0}\])'
    legacy_constraint = re.compile(
        r'^\s*(?:CONSTRAINT\s+(?:"[^"]+"|`[^`]+`|\[[^\]]+\]|[A-Za-z_][\w$]*)\s+)?'
        r'UNIQUE\s*\(\s*' + column_name.format('material_id') + r'\s*,\s*'
        + column_name.format('location') + r'\s*\)'
        r'(?:\s+ON\s+CONFLICT\s+(?:ROLLBACK|ABORT|FAIL|IGNORE|REPLACE))?\s*$',
        re.IGNORECASE,
    )
    kept = [part for part in parts if not legacy_constraint.fullmatch(part)]
    removed_constraint = len(parts) - len(kept)

    # 显式索引与触发器会随 DROP TABLE 被删除，迁移后必须原样重建。
    definitions = cursor.execute(
        "SELECT type, name, sql FROM main.sqlite_master "
        "WHERE tbl_name='location_inventory' AND type IN ('index','trigger') AND sql IS NOT NULL "
        "ORDER BY CASE type WHEN 'index' THEN 0 ELSE 1 END, name"
    ).fetchall()
    obsolete_indexes = set()
    has_target_unique = False
    for index in cursor.execute('PRAGMA main.index_list(location_inventory)').fetchall():
        name, unique, origin, partial = index[1], index[2], index[3], index[4]
        if not unique:
            continue
        keys = cursor.execute(
            'SELECT name, "desc", coll FROM pragma_index_xinfo(?, \'main\') WHERE "key"=1 ORDER BY seqno',
            (name,),
        ).fetchall()
        key_names = [key[0] for key in keys]
        if key_names not in (['material_id', 'location'],
                             ['material_id', 'warehouse_id', 'location']):
            continue
        if partial or any(key[1] or str(key[2]).upper() != 'BINARY' for key in keys):
            raise RuntimeError('库位库存含非标准唯一索引，拒绝重建')
        if key_names == ['material_id', 'warehouse_id', 'location']:
            has_target_unique = True
            continue
        if origin == 'c':
            obsolete_indexes.add(name)
        elif origin == 'u' and not removed_constraint:
            raise RuntimeError('库位库存旧唯一约束无法安全识别')
        elif origin not in ('c', 'u'):
            raise RuntimeError('库位库存旧唯一键属于主键，不能安全移除')
    if not removed_constraint and not obsolete_indexes:
        raise RuntimeError('库位库存旧唯一约束无法安全识别')
    if not has_target_unique:
        kept.append(' UNIQUE (material_id, warehouse_id, location)')

    columns = cursor.execute('PRAGMA main.table_xinfo(location_inventory)').fetchall()
    if not columns or any(row[6] == 1 for row in columns):
        raise RuntimeError('库位库存包含无法复制的隐藏列')
    copied_columns = ['"' + row[1].replace('"', '""') + '"' for row in columns if row[6] == 0]
    if not copied_columns:
        raise RuntimeError('库位库存没有可复制的列')
    if not re.search(r'\bWITHOUT\s+ROWID\b', suffix, flags=re.IGNORECASE):
        # 隐式 rowid 可能被其他数据引用，必须保留；三个别名都被用户列遮蔽时拒绝。
        names = {row[1].lower() for row in columns}
        rowid = next((name for name in ('rowid', '_rowid_', 'oid') if name not in names), None)
        if rowid is None:
            raise RuntimeError('库位库存隐式 rowid 无法安全读取')
        copied_columns.insert(0, '"' + rowid + '"')
    column_list = ', '.join(copied_columns)

    # AUTOINCREMENT 的已删除 ID 也受 sqlite_sequence 保护；复制现存行不能恢复该高水位。
    sequence_table = cursor.execute(
        "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name='sqlite_sequence'"
    ).fetchone()
    old_sequences = (cursor.execute(
        "SELECT seq FROM main.sqlite_sequence WHERE name=?", ('location_inventory',)
    ).fetchall() if sequence_table else [])
    if len(old_sequences) > 1 or any(type(row[0]) is not int or row[0] < 0 for row in old_sequences):
        raise RuntimeError('库位库存自增序列无效，拒绝重建')
    cursor.execute('CREATE TABLE main.location_inventory_rebuild_tmp (' + ','.join(kept) + ')'
                   + (' ' + suffix if suffix else ''))
    cursor.execute('INSERT INTO main.location_inventory_rebuild_tmp (' + column_list + ') SELECT '
                   + column_list + ' FROM main.location_inventory')
    cursor.execute("DROP TABLE main.location_inventory")
    cursor.execute("ALTER TABLE main.location_inventory_rebuild_tmp RENAME TO location_inventory")
    if old_sequences:
        new_sequences = cursor.execute(
            "SELECT seq FROM main.sqlite_sequence WHERE name=?", ('location_inventory',)
        ).fetchall()
        if len(new_sequences) > 1 or any(type(row[0]) is not int or row[0] < 0 for row in new_sequences):
            raise RuntimeError('库位库存重建后的自增序列无效')
        old_sequence = old_sequences[0][0]
        if new_sequences:
            cursor.execute("UPDATE main.sqlite_sequence SET seq=? WHERE name=?",
                           (max(old_sequence, new_sequences[0][0]), 'location_inventory'))
        elif re.search(r'\bAUTOINCREMENT\b', ddl, flags=re.IGNORECASE):
            cursor.execute("INSERT INTO main.sqlite_sequence(name, seq) VALUES (?, ?)",
                           ('location_inventory', old_sequence))
        else:
            raise RuntimeError('库位库存自增序列无法安全保留')
    for _kind, name, sql in definitions:
        if name not in obsolete_indexes:
            cursor.execute(sql)


def _next_opening_stock_doc_no(cursor, group_date):
    """迁移期裸 SQL 取号：QS + YYMM + 至少 4 位序号。

    auto_migrate_database 跑在 sqlite3 连接上，不能走 ORM 的 generate_order_no，
    这里用同一套编号规则保证与运行期生成的单号风格一致。
    """
    ym = group_date.strftime('%y%m') if group_date else datetime.now().strftime('%y%m')
    prefix = f'QS{ym}'
    cursor.execute('SELECT doc_no FROM opening_stock_doc WHERE doc_no LIKE ?', (f'{prefix}%',))
    highest = 0
    for (value,) in cursor:
        number = str(value or '')
        suffix = number[len(prefix):] if number.startswith(prefix) else ''
        if suffix and suffix.isdecimal():
            # Do not silently fall back to 0001 when an oversized numeric value
            # cannot be parsed; abort migration instead of allocating a duplicate.
            highest = max(highest, int(suffix))
    return f'{prefix}{highest + 1:04d}'


def _create_opening_stock_doc_table(cursor):
    """建期初库存单据头表 opening_stock_doc + 4 个索引（幂等）。

    ARCH-OS-DOC-01 的建表 DDL 公共实现：``auto_migrate_database()`` Step 1 与
    启动兜底 ``ensure_opening_stock_doc_table()``（BUG-2026-09-16-006）共用，
    避免两处表结构各自漂移（R6）。列定义与 ``OpeningStockDoc`` 模型一致。
    CREATE TABLE/INDEX IF NOT EXISTS，已有表与数据一律不动。
    """
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS opening_stock_doc (
            id INTEGER NOT NULL PRIMARY KEY,
            doc_no VARCHAR(50) NOT NULL UNIQUE,
            date DATE,
            warehouse_id INTEGER,
            status VARCHAR(20) NOT NULL DEFAULT 'active',
            remark VARCHAR(500),
            operator_id INTEGER,
            created_at DATETIME,
            updated_at DATETIME
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_opening_stock_doc_no ON opening_stock_doc(doc_no)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_opening_stock_doc_date ON opening_stock_doc(date)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_opening_stock_doc_warehouse ON opening_stock_doc(warehouse_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_opening_stock_doc_created ON opening_stock_doc(created_at)")


def _backfill_opening_stock_docs(cursor):
    """按 (建账日期, 仓库) 把 doc_id 为空的历史 opening_stock 行归集成单据（幂等）。

    ARCH-OS-DOC-01 Step 5 的公共实现：``auto_migrate_database()`` 与启动兜底
    ``ensure_opening_stock_doc_table()``（BUG-2026-09-16-006）共用，避免两处
    回填口径漂移（R6）。用户确认口径：同一天同一仓库的历史记录归成一张单；
    同一天不同仓库各自一张（单据头有 warehouse_id，"一个仓库一张单"更符合
    直觉）。缺日期或非标准日期留待人工核对，doc_id 保持为空。
    只加"归属"，不改任何 quantity/price/amount，Material.stock 不变。

    前提：opening_stock 表存在且有 doc_id 列、opening_stock_doc 表存在。
    返回本次新建的单据数；没有待归单行时返回 0。
    """
    cursor.execute(
        "SELECT date, warehouse_id FROM opening_stock "
        "WHERE doc_id IS NULL AND date IS NOT NULL "
        "GROUP BY date, warehouse_id ORDER BY date ASC, warehouse_id ASC"
    )
    groups = cursor.fetchall()
    if not groups:
        return 0
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    backfilled = 0
    invalid_groups = 0
    for grp_date, grp_wh in groups:
        # 回写按原始日期精确匹配。仅给可原样匹配的日期取号，避免每次重试新增空单。
        try:
            grp_date_obj = datetime.strptime(str(grp_date), '%Y-%m-%d').date()
        except (ValueError, TypeError):
            invalid_groups += 1
            continue
        if str(grp_date) != grp_date_obj.isoformat():
            invalid_groups += 1
            continue
        doc_no = _next_opening_stock_doc_no(cursor, grp_date_obj)
        cursor.execute(
            "INSERT INTO opening_stock_doc "
            "(doc_no, date, warehouse_id, status, remark, operator_id, created_at, updated_at) "
            "VALUES (?, ?, ?, 'active', ?, NULL, ?, ?)",
            (
                doc_no, grp_date_obj.isoformat(), grp_wh,
                f'历史期初库存（按建账日期 {grp_date_obj.isoformat()} 自动归集）',
                now, now,
            ),
        )
        doc_id = cursor.lastrowid
        if grp_wh is None:
            cursor.execute(
                "UPDATE opening_stock SET doc_id = ? "
                "WHERE doc_id IS NULL AND date = ? AND warehouse_id IS NULL",
                (doc_id, grp_date_obj.isoformat()),
            )
        else:
            cursor.execute(
                "UPDATE opening_stock SET doc_id = ? "
                "WHERE doc_id IS NULL AND date = ? AND warehouse_id = ?",
                (doc_id, grp_date_obj.isoformat(), grp_wh),
            )
        backfilled += 1
    if invalid_groups:
        logging.getLogger(__name__).warning(
            '[DB] %s 组期初日期格式异常，已保留原始明细，未自动归单，请人工核对', invalid_groups)
    return backfilled
