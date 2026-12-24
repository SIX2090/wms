"""Copy a verified SQLite snapshot and its private shipment photos into a new directory."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import re
import sqlite3
import stat
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
try:
    from sqlite_snapshot import create_snapshot
finally:
    sys.path.pop(0)


def shipment_snapshot(database, photos, destination):
    """Use the same checks for backup and for restoring into a fresh location."""
    target = Path(destination).absolute()
    if target.exists() or target.is_symlink():
        raise FileExistsError('请选择不存在的独立目录，禁止覆盖已有文件')
    source = Path(photos).resolve()
    if not source.is_dir() or target.resolve().is_relative_to(source):
        raise ValueError('原图目录与备份目标必须分开')
    with TemporaryDirectory(dir=target.parent, prefix='.shipment-') as tmp:
        bundle = Path(tmp) / 'bundle'
        images = bundle / 'receipts'
        images.mkdir(parents=True, mode=0o700)
        snapshot = bundle / 'inventory.db'
        create_snapshot(database, snapshot)
        count = 0
        with closing(sqlite3.connect(snapshot.as_uri() + '?mode=ro', uri=True)) as db:
            for key, size, digest in db.execute('SELECT storage_key, size, digest FROM shipment_receipt'):
                if not re.fullmatch('[a-f0-9]{32}', key) or not 0 < size <= 8 * 1024 * 1024:
                    raise ValueError('回单元数据异常')
                original = source / key
                info = original.lstat()
                if (not stat.S_ISREG(info.st_mode)
                        or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    raise ValueError('回单路径异常')
                with original.open('rb') as src:
                    raw = src.read(size + 1)
                if len(raw) != size or sha256(raw).hexdigest() != digest:
                    raise ValueError('回单原图与数据库记录不一致')
                copied = images / key
                with copied.open('xb') as out:
                    out.write(raw)
                if sha256(copied.read_bytes()).hexdigest() != digest:
                    raise ValueError('回单副本校验失败')
                count += 1
        if target.exists() or target.is_symlink():
            raise FileExistsError('备份目标已存在')
        bundle.rename(target)
    return count


if __name__ == '__main__':
    if len(sys.argv) != 4:
        sys.exit('用法：python scripts/shipment_snapshot.py 数据库 私有回单目录 新目录')
    try:
        total = shipment_snapshot(*sys.argv[1:])
    except (OSError, ValueError, sqlite3.Error, TypeError) as exc:
        sys.exit(f'成套复制失败，请检查数据库、回单目录和目标权限（{type(exc).__name__}）')
    print(f'数据库与 {total} 份回单已核对并复制')
