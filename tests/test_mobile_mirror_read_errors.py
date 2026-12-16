"""使用隔离临时目录，绝不读取本机正式镜像。"""
import json
from pathlib import Path

import pytest


@pytest.mark.parametrize('failure', ['denied', 'missing', 'invalid', 'vanished', 'metadata', 'bad_tag', 'absent_meta', 'bad_meta', 'invalid_version', 'normal'])
def test_mirror_permission_error_does_not_break_download(tmp_path, monkeypatch, failure):
    from routes.mobile import _read_local_mirror_version_label
    pointer = tmp_path / 'channel.json'
    tag = 'android-mobile-stable-v123-' + 'a'*40 if failure != 'bad_tag' else 'android-mobile-stable-vbad'
    meta = tmp_path / tag / 'update.json'
    meta.parent.mkdir()
    meta.write_text(json.dumps({'versionName': '1.2.3', 'versionCode': 123}), encoding='utf8')
    if failure != 'missing':
        pointer.write_text('[' if failure == 'invalid' else json.dumps({'tag': tag}), encoding='utf8')
    if failure == 'absent_meta':
        meta.unlink()
    elif failure == 'bad_meta':
        meta.write_bytes(b'\xff')
    elif failure == 'invalid_version':
        meta.write_text('{"versionName": [1]}', encoding='utf8')
    original = Path.is_file
    def check(p):
        if (failure == 'denied' and p == pointer) or (failure == 'metadata' and p == meta):
            raise PermissionError('synthetic')
        if failure == 'vanished' and p == pointer:
            p.unlink(missing_ok=True)
            return True
        return original(p)
    monkeypatch.setattr(Path, 'is_file', check)
    with monkeypatch.context() as patch:
        patch.setattr('pathlib.Path', lambda *args: tmp_path)
        for _ in range(2):
            assert _read_local_mirror_version_label() == ('v1.2.3（build 123）' if failure == 'normal' else '')
        if failure in ('denied', 'metadata'):
            patch.setattr(Path, 'is_file', original)
            assert _read_local_mirror_version_label() == 'v1.2.3（build 123）'
    assert pointer.parent == tmp_path
