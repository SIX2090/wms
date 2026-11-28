"""Restore only missing scheduled-operation program files from a pinned Git commit."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile


PROGRAM_FILES = (
    'app/runtime_guard.py',
    'app/sqlite_snapshot.py',
    'app/backup_scheduler.py',
    'tools/supervise_process.py',
    'tools/run_scheduled_backup.py',
)


def checked_info(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
        raise ValueError(f'拒绝链接或重解析点: {path}')
    return info


def matches_existing(path, data):
    info = checked_info(path)
    if info is None:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or path.read_bytes() != data:
        raise ValueError(f'现有程序文件与固定提交不符，拒绝覆盖: {path}')
    return True


def restore_operations(repository, source_sha, destination):
    if not re.fullmatch(r'[0-9a-f]{40}', source_sha):
        raise ValueError('必须指定完整的 40 位提交 SHA')
    destination = Path(destination).absolute()
    for parent in [*reversed(destination.parents), destination]:
        info = checked_info(parent)
        if info is None or not stat.S_ISDIR(info.st_mode):
            raise ValueError(f'目标必须是已创建的普通运维目录: {parent}')

    git = ['git', '--no-replace-objects', '-C', str(repository)]
    verified = subprocess.check_output([*git, 'rev-parse', '--verify', source_sha + '^{commit}'])
    if verified.decode().strip() != source_sha:
        raise ValueError('指定的 SHA 必须直接指向提交对象')
    contents = {
        name: subprocess.check_output([*git, 'show', f'{source_sha}:{name}'])
        for name in PROGRAM_FILES
    }

    missing = []
    for name, data in contents.items():
        path = destination / name
        parent_info = checked_info(path.parent)
        if parent_info is not None and not stat.S_ISDIR(parent_info.st_mode):
            raise ValueError(f'目标子路径不是目录: {path.parent}')
        if not matches_existing(path, data):
            missing.append(name)

    restored = []
    for name in missing:
        path = destination / name
        path.parent.mkdir(exist_ok=True)
        checked_info(path.parent)
        # Publish a complete file without overwriting content another deployer installed.
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(contents[name])
                stream.close()
                try:
                    os.link(temporary, path)
                except FileExistsError:
                    if not matches_existing(path, contents[name]):
                        raise
                else:
                    restored.append(name)
            finally:
                temporary.unlink()

    for name, data in contents.items():
        if not matches_existing(destination / name, data):
            raise ValueError(f'恢复后文件缺失: {name}')
    return {
        'source_sha': source_sha,
        'restored': restored,
        'files': {name: hashlib.sha256(data).hexdigest() for name, data in contents.items()},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repository', required=True, type=Path)
    parser.add_argument('--source-sha', required=True)
    parser.add_argument('--destination', required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = restore_operations(args.repository, args.source_sha, args.destination)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'恢复失败: {error}\n')
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
