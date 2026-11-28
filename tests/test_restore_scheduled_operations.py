"""Protect the pinned program-only restoration of existing scheduled tasks."""
import hashlib
import subprocess

import pytest

from tools.restore_scheduled_operations import PROGRAM_FILES, restore_operations


@pytest.fixture
def pinned_source(tmp_path):
    repository = tmp_path / 'source'
    repository.mkdir()

    def git(*args):
        return subprocess.check_output(['git', '-C', str(repository), *args])

    git('init', '-b', 'main')
    files = {name: name.encode() + b'\n' for name in PROGRAM_FILES}
    for name, data in files.items():
        path = repository / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
    git('add', '--', *PROGRAM_FILES)
    git('-c', 'user.name=WMS Test', '-c', 'user.email=test@example.test', 'commit', '-m', 'Pinned programs')
    return repository, git('rev-parse', 'HEAD').decode().strip(), files


def test_restore_operations_uses_pinned_blobs_and_preserves_existing_files(tmp_path, pinned_source):
    repository, sha, files = pinned_source
    target = tmp_path / 'operations'
    target.mkdir()
    (target / 'app').mkdir()
    existing = target / 'app/runtime_guard.py'
    existing.write_bytes(files['app/runtime_guard.py'])
    original_timestamp = existing.stat().st_mtime_ns
    sentinel = target / 'existing-settings.json'
    sentinel.write_bytes(b'keep')
    (repository / 'tools/run_scheduled_backup.py').write_bytes(b'uncommitted edit')

    result = restore_operations(repository, sha, target)

    assert result['source_sha'] == sha
    assert result['restored'] == [name for name in PROGRAM_FILES if name != 'app/runtime_guard.py']
    assert result['files'] == {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    assert all((target / name).read_bytes() == data for name, data in files.items())
    assert existing.stat().st_mtime_ns == original_timestamp
    assert sentinel.read_bytes() == b'keep'
    assert restore_operations(repository, sha, target)['restored'] == []


def test_restore_operations_refuses_conflicting_program_before_writing(tmp_path, pinned_source):
    repository, sha, _ = pinned_source
    target = tmp_path / 'operations'
    (target / 'tools').mkdir(parents=True)
    conflicting = target / 'tools/run_scheduled_backup.py'
    conflicting.write_bytes(b'different deployed version')

    with pytest.raises(ValueError, match='拒绝覆盖'):
        restore_operations(repository, sha, target)

    assert conflicting.read_bytes() == b'different deployed version'
    assert not (target / 'app').exists()


def test_restore_operations_refuses_short_sha_and_linked_destination(tmp_path, pinned_source):
    repository, sha, _ = pinned_source
    target = tmp_path / 'operations'
    target.mkdir()
    with pytest.raises(ValueError, match='40 位'):
        restore_operations(repository, sha[:8], target)

    alias = tmp_path / 'alias'
    try:
        alias.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip('symbolic links unavailable')
    with pytest.raises(ValueError, match='重解析点'):
        restore_operations(repository, sha, alias)
    assert not list(target.iterdir())
