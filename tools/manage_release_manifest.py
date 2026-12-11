"""Create/verify the complete artifact receipt; never import WMS or open a database."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from services.release_manifest import (
    MANIFEST_NAME, PRINT_AGENT_ASSET, _checked, build_release_manifest, verify_release_manifest,
)


def stage_print_agent(root, application_root, source_repo, source_sha, includes):
    # Use the exact committed download asset for flat and nested artifacts.
    if not isinstance(source_sha, str) or not re.fullmatch(r'[0-9a-f]{40}', source_sha):
        raise ValueError('复制打印代理时须提供完整40位Git SHA')
    root = Path(os.path.abspath(root))
    app_dir = _checked(root, application_root)
    asset = app_dir.parent / PRINT_AGENT_ASSET
    relative = asset.relative_to(root).as_posix()
    git = ['git', '-C', str(source_repo)]
    entry = subprocess.check_output([*git, 'ls-tree', source_sha, '--', PRINT_AGENT_ASSET])
    if not entry.startswith((b'100644 blob ', b'100755 blob ')):
        raise ValueError('来源提交未提供打印代理普通文件')
    data = subprocess.check_output([*git, 'show', f'{source_sha}:{PRINT_AGENT_ASSET}'])
    if not data:
        raise ValueError('来源提交中的打印代理文件为空')
    for directory in (asset.parent.parent, asset.parent):
        directory.mkdir(exist_ok=True)
        _checked(root, directory.relative_to(root).as_posix())
    try:
        existing = _checked(root, relative)
    except FileNotFoundError:
        with asset.open('xb') as output:
            output.write(data)
    else:
        if not existing.is_file() or existing.read_bytes() != data:
            raise ValueError('已有打印代理与来源提交不一致，拒绝覆盖')
    if not any(relative == name or relative.startswith(name + '/') for name in includes):
        includes.append(relative)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['create', 'verify'])
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--source-sha')
    parser.add_argument('--ui-sha')
    parser.add_argument('--include', action='append', default=[])
    parser.add_argument('--overlay-root', action='append', default=[])
    parser.add_argument('--application-root', default='app')
    parser.add_argument('--runtime-report', type=Path)
    parser.add_argument('--source-repo', type=Path, help='从此 Git 仓库的来源提交收集打印代理')
    parser.add_argument('--external-operations-paused', action='store_true')
    args = parser.parse_args(argv)
    target = args.root / MANIFEST_NAME
    try:
        if args.action == 'create':
            if target.exists():
                raise ValueError('发布清单已存在，拒绝覆盖')
            if not args.runtime_report:
                raise ValueError('缺少实际运行依赖检查回执')
            if args.source_repo is not None:
                stage_print_agent(args.root, args.application_root, args.source_repo, args.source_sha, args.include)
            manifest = build_release_manifest(args.root, source_sha=args.source_sha,
                ui_sha=args.ui_sha or args.source_sha, includes=args.include,
                application_root=args.application_root, overlay_roots=args.overlay_root,
                runtime_report=json.loads(args.runtime_report.read_text(encoding='utf-8-sig')),
                external_operations_paused=args.external_operations_paused)
            with target.open('x', encoding='utf-8') as stream:
                json.dump(manifest, stream, ensure_ascii=False, indent=2)
        else:
            manifest = verify_release_manifest(args.root,
                json.loads(target.read_text(encoding='utf-8-sig')))
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        print(f'[release] Refused: {error}', file=sys.stderr)
        return 1
    print(json.dumps({'success': True, 'artifact_id': manifest['artifact_id'],
                      'source_sha': manifest['source_sha'], 'files': len(manifest['files'])}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
