"""Read-only preflight for isolated WMS snapshots. Never deletes or copies files."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat


def _check_entry(info):
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError('链接或重解析点，需人工核对')


def _measure(folder, fingerprint):
    """Hash relative names and file contents. Never follow links."""
    size = count = 0
    digest = hashlib.sha256()
    pending = [folder]
    while pending:
        path = pending.pop()
        info = path.lstat()
        _check_entry(info)
        if stat.S_ISDIR(info.st_mode):
            pending.extend(sorted(path.iterdir(), reverse=True))
            continue
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('非普通文件')
        size += info.st_size
        count += 1
        if fingerprint:
            if info.st_nlink != 1:
                raise ValueError('共享硬链接，无法独立估算')
            with path.open('rb') as stream:
                content = hashlib.file_digest(stream, 'sha256')
            after = path.lstat()
            if (info.st_size, info.st_mtime_ns, info.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
                raise ValueError('扫描期间文件变化')
            digest.update(os.fsencode(path.relative_to(folder).as_posix()) + b'\0' + content.digest())
    return {'bytes': size, 'files': count, 'sha256': digest.hexdigest() if fingerprint and count else None}


def audit_test_capacity(snapshots, reserve, requested=0):
    """Account only for named test folders. Identical runtimes are review leads, never deletion approvals."""
    if not snapshots or min(reserve, requested) < 0:
        raise ValueError('需提供测试目录及非负字节数')
    rows = []
    originals = {}
    seen = set()
    for root in snapshots:
        # LPAC can stat its own files but cannot open arbitrary ancestors
        # with GetFinalPathNameByHandle. Compare directory identities instead.
        info = root.lstat()
        _check_entry(info)
        path = root.absolute()
        identity = (info.st_dev, info.st_ino) if info.st_ino else path
        if not stat.S_ISDIR(info.st_mode) or identity in seen:
            raise ValueError('目录重复或不存在')
        seen.add(identity)
        free = shutil.disk_usage(path).free
        row = {'path': str(path), 'free': free, 'created_or_changed': info.st_ctime,
               'low_space': free < reserve + requested, 'parts': {}}
        for name in ('runtime', 'node-runtime', 'source', 'logs'):
            part = path / name
            try:
                info = part.lstat()
            except FileNotFoundError:
                continue
            _check_entry(info)
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError('预期测试子目录')
            data = _measure(part, name in ('runtime', 'node-runtime'))
            row['parts'][name] = data
            if data['sha256']:
                key = (name, data['sha256'])
                if key in originals:
                    data['identical_to'] = originals[key]
                else:
                    originals[key] = str(part)
        rows.append(row)
    return rows


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshots', type=Path, nargs='+')
    parser.add_argument('--reserve-mib', type=int, required=True, help='最低保留空间')
    parser.add_argument('--requested-mib', type=int, default=0, help='计划新增占用上界')
    args = parser.parse_args()
    result = audit_test_capacity(args.snapshots, args.reserve_mib << 20, args.requested_mib << 20)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if any(entry['low_space'] for entry in result):
        raise SystemExit('容量不足，请复用受保护的隔离环境或暂停新增快照')
