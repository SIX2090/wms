# -*- coding: utf-8 -*-
"""桌面启动器（WMS.exe）专用轻量助手：手机访问二维码生成与 SQLite 安全在线热备份。

不导入 WMS Flask 应用，不修改业务表结构，仅对显式传入的安装目录生效。
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import sys


def generate_qr_png(url: str, output_path: Path) -> Path:
    url = (url or '').strip()
    if not url or not (url.startswith('http://') or url.startswith('https://')):
        raise ValueError('无效的访问地址')
    import qrcode  # noqa: PLC0415

    output_path = Path(output_path).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color='#1f2d3d', back_color='white')
    img.save(str(output_path))
    return output_path


def backup_sqlite_database(install_root: Path) -> dict:
    root = Path(install_root).resolve()
    db_path = root / 'app' / 'instance' / 'inventory.db'
    if not db_path.is_file():
        raise FileNotFoundError(f'未找到数据库文件：{db_path}')

    backups_dir = root / 'app' / 'backups'
    backups_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    target = backups_dir / f'wms_manual_{stamp}.db'
    suffix = 1
    while target.exists():
        target = backups_dir / f'wms_manual_{stamp}_{suffix}.db'
        suffix += 1

    # 使用 SQLite 官方在线热备份 API，运行期安全拷贝不损坏 WAL 事务
    src_conn = sqlite3.connect(f'file:{db_path.as_posix()}?mode=ro', uri=True, timeout=15.0)
    try:
        dst_conn = sqlite3.connect(str(target), timeout=15.0)
        try:
            src_conn.backup(dst_conn)
            dst_conn.commit()
        finally:
            dst_conn.close()
    finally:
        src_conn.close()

    return {
        'ok': True,
        'path': str(target),
        'directory': str(backups_dir),
        'size': target.stat().st_size,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)

    p_qr = sub.add_parser('qr', help='生成局域网访问二维码 PNG')
    p_qr.add_argument('--url', required=True)
    p_qr.add_argument('--out', required=True, type=Path)

    p_bak = sub.add_parser('backup', help='在线安全热备份数据库')
    p_bak.add_argument('--root', required=True, type=Path)

    args = parser.parse_args(argv)
    try:
        if args.action == 'qr':
            out = generate_qr_png(args.url, args.out)
            print(json.dumps({'ok': True, 'path': str(out)}, ensure_ascii=False))
        else:
            result = backup_sqlite_database(args.root)
            print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
