"""Fresh-install reservation must never overwrite existing user data."""
import importlib.util
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('portable_init', ROOT / 'tools/init_portable_database.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_existing_database_preserved_before_app_import(tmp_path):
    app_dir = tmp_path / 'app'
    (app_dir / 'instance').mkdir(parents=True)
    (app_dir / 'app.py').write_text("raise AssertionError('must not import application')")
    database = app_dir / 'instance/inventory.db'
    database.write_bytes(b'existing user data')
    with pytest.raises(FileExistsError):
        module.initialize_fresh(tmp_path)
    assert database.read_bytes() == b'existing user data'


def test_missing_app_does_not_create_database(tmp_path):
    with pytest.raises(ValueError):
        module.initialize_fresh(tmp_path)
    assert not (tmp_path / 'app').exists()


@pytest.mark.parametrize('failures', [2, 21])
def test_package_cleanup_retries_but_does_not_hide_persistent_lock(monkeypatch, failures):
    from unittest.mock import Mock
    runtime_spec = importlib.util.spec_from_file_location('portable_check', ROOT / 'tools/check_portable_runtime.py')
    runtime = importlib.util.module_from_spec(runtime_spec)
    runtime_spec.loader.exec_module(runtime)
    temporary = Mock(name='owned temporary directory')
    temporary.name = 'owned-temp'
    temporary.cleanup.side_effect = [PermissionError('locked')] * failures + [None]
    monkeypatch.setattr(runtime.tempfile, 'TemporaryDirectory', lambda **kwargs: temporary)
    monkeypatch.setattr(runtime.time, 'sleep', lambda seconds: None)
    if failures == 21:
        with pytest.raises(PermissionError):
            with runtime.disposable_directory():
                pass
        assert temporary.cleanup.call_count == 21
    else:
        with runtime.disposable_directory() as path:
            assert path == 'owned-temp'
        assert temporary.cleanup.call_count == 3


def test_verify_package_injects_ephemeral_bootstrap_password_for_initializer(tmp_path, monkeypatch):
    import json
    from unittest.mock import MagicMock

    runtime_spec = importlib.util.spec_from_file_location('portable_check_g10', ROOT / 'tools/check_portable_runtime.py')
    runtime = importlib.util.module_from_spec(runtime_spec)
    runtime_spec.loader.exec_module(runtime)

    package = tmp_path / 'pkg'
    (package / 'python').mkdir(parents=True)
    (package / 'python/python.exe').write_bytes(b'placeholder')
    (package / 'app/instance').mkdir(parents=True)
    (package / 'wms-release.json').write_text(
        json.dumps({'source_sha': 'a' * 40, 'artifact_id': 'b' * 64}),
        encoding='utf-8',
    )

    monkeypatch.setenv('WMS_BOOTSTRAP_PASSWORD', 'host-secret-must-not-leak')
    recorded_runs = []
    recorded_popen = []

    def fake_run(cmd, **kwargs):
        cmd_str = ' '.join(str(part) for part in cmd)
        recorded_runs.append((cmd_str, dict(kwargs.get('env') or {})))
        result = MagicMock(returncode=0)
        if 'init_portable_database.py' in cmd_str:
            db_path = Path(kwargs['cwd']) / 'app/instance/inventory.db'
            if db_path.exists():
                result.returncode = 1
            else:
                db_path.write_bytes(b'synthetic-initialized-db')
        return result

    class FakeProc:
        def poll(self):
            return None

        def terminate(self):
            return None

        def wait(self, timeout=None):
            return 0

    def fake_popen(cmd, **kwargs):
        recorded_popen.append((cmd, dict(kwargs.get('env') or {})))
        return FakeProc()

    class FakeResponse:
        def __init__(self, body, status=200):
            self._body = body
            self.status = status

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(url, timeout=None):
        if url.endswith('/login'):
            return FakeResponse('OK1949-2024 问题反馈 登录'.encode('utf-8'))
        return FakeResponse(b'body{}', status=200)

    monkeypatch.setattr(runtime.subprocess, 'run', fake_run)
    monkeypatch.setattr(runtime.subprocess, 'Popen', fake_popen)
    monkeypatch.setattr(runtime.urllib.request, 'urlopen', fake_urlopen)

    result = runtime.verify_package(package)
    assert result['success'] is True

    init_envs = [env for cmd, env in recorded_runs if 'init_portable_database.py' in cmd]
    assert len(init_envs) == 2
    for env in init_envs:
        pwd = env.get('WMS_BOOTSTRAP_PASSWORD', '')
        assert pwd and pwd != 'admin' and pwd != 'host-secret-must-not-leak'
        assert len(pwd) >= 16

    dep_envs = [env for cmd, env in recorded_runs if 'check_runtime_dependencies.py' in cmd]
    assert len(dep_envs) == 1 and 'WMS_BOOTSTRAP_PASSWORD' not in dep_envs[0]
    assert len(recorded_popen) == 1 and 'WMS_BOOTSTRAP_PASSWORD' not in recorded_popen[0][1]


def test_portable_first_run_launcher_enforces_g10_bootstrap_password():
    ps1 = (ROOT / 'tools/build_portable_dist.ps1').read_text(encoding='utf-8')
    readme = (ROOT / 'tools/PORTABLE_README.txt').read_text(encoding='utf-8')
    assert 'if not defined WMS_BOOTSTRAP_PASSWORD' in ps1
    assert 'set /p "WMS_BOOTSTRAP_PASSWORD=' in ps1
    assert 'password: admin unless explicitly configured' not in ps1
    assert '未配置时为 admin' not in readme
    assert 'WMS_BOOTSTRAP_PASSWORD' in readme
