# -*- coding: utf-8 -*-
"""桌面启动器（WMS.exe）专用轻量助手：手机访问二维码生成与 SQLite 安全在线热备份。

不导入 WMS Flask 应用，不修改业务表结构，仅对显式传入的安装目录生效。
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import socket
import sqlite3
import sys
import urllib.error
import urllib.request

PORT_CONFIG_REL = Path('app') / 'instance' / 'wms_port.txt'


def _validate_port(port: int) -> int:
    value = int(port)
    if not 1 <= value <= 65535:
        raise ValueError(f'无效端口号：{port}')
    return value


def is_tcp_port_open(port: int, host: str = '127.0.0.1', timeout: float = 0.3) -> bool:
    port = _validate_port(port)
    for bind_host in (host, '0.0.0.0'):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((bind_host, port))
            except OSError:
                return True
    return False


def looks_like_wms_endpoint(port: int, timeout: float = 1.0) -> bool:
    port = _validate_port(port)
    url = f'http://127.0.0.1:{port}/login'
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, method='GET')
    try:
        with opener.open(req, timeout=timeout) as resp:
            code = getattr(resp, 'status', 200)
            if code < 200 or code >= 400:
                return False
            for key in resp.headers.keys():
                if key.lower().startswith('x-wms-'):
                    return True
            body = resp.read(16384).decode('utf-8', errors='replace')
    except (urllib.error.URLError, OSError, ValueError):
        return False
    lower = body.lower()
    return (
        'ok1949-2024' in lower
        or '仓库管理' in body
        or ('wms' in lower and 'login' in lower)
    )


def read_configured_port(install_root: Path, default: int | None = 8080) -> int | None:
    path = Path(install_root).resolve() / PORT_CONFIG_REL
    if not path.is_file():
        return default
    try:
        raw = path.read_text(encoding='utf-8').strip()
        value = int(raw)
        if 1 <= value <= 65535:
            return value
    except (OSError, ValueError):
        pass
    return default


def write_configured_port(install_root: Path, port: int) -> Path:
    port = _validate_port(port)
    path = Path(install_root).resolve() / PORT_CONFIG_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'{port}\n', encoding='ascii')
    return path


def choose_install_port(install_root: Path, preferred: int = 8080, fallback: int = 8081) -> dict:
    preferred = _validate_port(preferred)
    fallback = _validate_port(fallback)
    root = Path(install_root).resolve()

    def _port_usable(port: int) -> bool:
        if not is_tcp_port_open(port):
            return True
        return looks_like_wms_endpoint(port)

    existing = read_configured_port(root, default=None)
    if existing is not None and _port_usable(existing):
        write_configured_port(root, existing)
        return {
            'ok': True,
            'port': existing,
            'fallback_used': existing != preferred,
            'reused': True,
        }

    candidates = [preferred] if fallback == preferred else [preferred, fallback]
    for candidate in candidates:
        if _port_usable(candidate):
            write_configured_port(root, candidate)
            return {
                'ok': True,
                'port': candidate,
                'fallback_used': candidate != preferred,
                'reused': False,
            }

    return {
        'ok': False,
        'port': fallback,
        'error': f'端口 {preferred} 与 {fallback} 均已被其他程序占用',
    }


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

    p_port = sub.add_parser('choose-port', help='检测并选择可用服务端口（默认 8080，占用则回退 8081）')
    p_port.add_argument('--root', required=True, type=Path)
    p_port.add_argument('--preferred', type=int, default=8080)
    p_port.add_argument('--fallback', type=int, default=8081)

    args = parser.parse_args(argv)
    try:
        if args.action == 'qr':
            out = generate_qr_png(args.url, args.out)
            print(json.dumps({'ok': True, 'path': str(out)}, ensure_ascii=False))
        elif args.action == 'choose-port':
            result = choose_install_port(args.root, preferred=args.preferred, fallback=args.fallback)
            print(json.dumps(result, ensure_ascii=False))
            return 0 if result.get('ok') else 1
        else:
            result = backup_sqlite_database(args.root)
            print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
