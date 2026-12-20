"""Controller contracts using synthetic metadata only; no Docker/app/DB access."""
from copy import deepcopy
import os
from pathlib import Path
import runpy
import subprocess
import sys
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
runner = runpy.run_path(str(ROOT / 'scripts/run_ci_isolated.py'))


def record():
    return {'Id': 'a' * 64, 'Image': 'sha256:' + 'b' * 64,
            'Config': {'Labels': {'wms.synthetic.run': 'c' * 32}, 'User': '10001:10001'},
            'HostConfig': {'ReadonlyRootfs': True, 'Privileged': False, 'NetworkMode': 'none',
                           'IpcMode': 'private',
                           'CapDrop': ['ALL'], 'SecurityOpt': ['no-new-privileges=true'],
                           'Tmpfs': {name: 'rw' for name in runner['STATE_MOUNTS']}},
            'Mounts': [{'Type': 'bind', 'Destination': '/run/wms-proof',
                        'Source': str(Path('/synthetic/proof')), 'RW': False}]}


def validate(data):
    runner['validate_inspect'](data, container='a' * 64, image='sha256:' + 'b' * 64,
                               nonce='c' * 32, proof_dir=Path('/synthetic/proof'))


def test_exact_container_contract_is_accepted():
    validate(record())


@pytest.mark.parametrize(('field', 'value'), [
    ('NetworkMode', 'host'), ('NetworkMode', 'bridge'), ('ReadonlyRootfs', False),
    ('Privileged', True), ('PidMode', 'host'), ('IpcMode', 'host'),
    ('CapAdd', ['SYS_ADMIN']), ('CapDrop', []), ('SecurityOpt', []),
    ('SecurityOpt', ['no-new-privileges=true', 'seccomp=unconfined']),
    ('Devices', [{'PathOnHost': '/synthetic/device'}]), ('VolumesFrom', ['unowned']),
    ('PortBindings', {'8080/tcp': [{'HostPort': '8080'}]}), ('Tmpfs', {}),
])
def test_unsafe_container_configuration_is_rejected(field, value):
    data = record(); data['HostConfig'][field] = value
    with pytest.raises(ValueError):
        validate(data)


@pytest.mark.parametrize('change', ['id', 'image', 'label', 'user', 'writable', 'foreign', 'extra', 'volume'])
def test_mismatched_ownership_or_host_mount_is_rejected(change):
    data = record()
    if change == 'id': data['Id'] = 'd' * 64
    if change == 'image': data['Image'] = 'sha256:' + 'd' * 64
    if change == 'label': data['Config']['Labels']['wms.synthetic.run'] = 'other'
    if change == 'user': data['Config']['User'] = '0'
    if change == 'writable': data['Mounts'][0]['RW'] = True
    if change == 'foreign': data['Mounts'][0]['Source'] = '/synthetic/foreign'
    if change == 'extra': data['Mounts'].append({'Type': 'bind', 'Source': '/unowned', 'Destination': '/unowned', 'RW': False})
    if change == 'volume': data['Mounts'].append({'Type': 'volume', 'Destination': '/data'})
    with pytest.raises(ValueError):
        validate(data)


@pytest.mark.parametrize('name', ['app/instance/inventory.db', 'backups/copy.bak', 'app/logs/app.log',
                                  '.env', 'app/.env.production', 'outputs/private.xlsx',
                                  '.git/config', 'app/static/uploads/private.png', 'saved.sqlite3-wal',
                                  'app/__pycache__/app.cpython-311.pyc', 'app/models.pyc',
                                  'scripts/old.PYO'])
def test_non_source_names_are_excluded_before_blob_reads(name):
    assert not runner['source_member'](name)


@pytest.mark.parametrize('name', ['/absolute.py', '../outside.py', 'app/../../outside.py', 'app\\alias.py'])
def test_aliases_are_rejected(name):
    with pytest.raises(ValueError):
        runner['source_member'](name)


def test_source_files_and_test_fixtures_remain_selected():
    for name in ('app/app.py', 'tests/test_orders.py', 'app/static/templates/example.xlsx', 'scripts/ci-test.Dockerfile'):
        assert runner['source_member'](name)


def test_export_source_preserves_inventory_without_reading_excluded_blobs(tmp_path, monkeypatch):
    import io
    selected_oid, excluded_oid = 'a' * 40, 'b' * 40
    listing = (f'100644 blob {selected_oid}\tapp/app.py\0'
               f'100644 blob {excluded_oid}\tapk_source/private.db\0').encode()
    blob = b'# synthetic source only\n'
    requests = []
    class Input(io.BytesIO):
        def write(self, data):
            requests.append(data)
            return super().write(data)
    class GitBlobs:
        def __init__(self, command, **kwargs):
            assert command[-2:] == ['cat-file', '--batch']
            self.stdin = Input()
            self.stdout = io.BytesIO(f'{selected_oid} blob {len(blob)}\n'.encode() + blob + b'\n')
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            self.stdin.close()
            self.stdout.close()
        def wait(self):
            return 0
    def listing_only(command, **kwargs):
        assert command[-3:] == ['ls-tree', '-rz', 'c' * 40]
        return subprocess.CompletedProcess(command, 0, listing)
    monkeypatch.setitem(runner['export_source'].__globals__, 'run', listing_only)
    monkeypatch.setattr(subprocess, 'Popen', GitBlobs)
    count, names = runner['export_source'](tmp_path / 'synthetic-repo', 'c' * 40, tmp_path / 'source')
    assert count == 1 and names == ['app/app.py', 'apk_source/private.db']
    assert requests == [(selected_oid + '\n').encode()]
    assert (tmp_path / 'source/app/app.py').read_bytes() == blob
    assert not (tmp_path / 'source/apk_source').exists()


def test_empty_command_fails_before_engine_access():
    with mock.patch.dict(runner['main'].__globals__, {'docker_environment': lambda: pytest.fail('engine accessed')}):
        with pytest.raises(SystemExit) as error:
            runner['main']([])
        assert error.value.code != 0


def test_dispatch_positive_path_starts_explicit_synthetic_tests(tmp_path):
    # Unit-test the dispatch continuation separately from the real kernel probe.
    # No test app, network or subprocess is executed by these mock assertions.
    from scripts import linux_test_runtime
    sharded = runpy.run_path(str(ROOT / 'scripts/run_tests_sharded.py'))
    verify = runpy.run_path(str(ROOT / 'scripts/run_verify_parallel.py'))
    with mock.patch.object(linux_test_runtime, 'require_subprocess_boundary'), \
            mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(sys, 'argv', ['synthetic']), \
            mock.patch.dict(sharded['main'].__globals__, {'collect': lambda *_: ['tests/test_synthetic.py'], 'REPO_ROOT': tmp_path}), \
            mock.patch.object(subprocess, 'call', return_value=7) as execute:
        assert sharded['main']() == 7
        assert 'tests/test_synthetic.py' in execute.call_args.args[0]
        assert execute.call_args.kwargs['env']['DATABASE_URL'] == 'sqlite:///:memory:'
    with mock.patch.object(linux_test_runtime, 'require_subprocess_boundary'), \
            mock.patch.dict(os.environ, {}, clear=True), \
            mock.patch.dict(verify['_run_one'].__globals__, {'_is_pytest_style': lambda _: False}), \
            mock.patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 9, 'assertion failed', '')) as execute:
        result = verify['_run_one']('tests/verify_synthetic.py')
        assert result[1] == 9 and 'assertion failed' in result[3]
        assert execute.call_args.args[0][-1] == 'tests/verify_synthetic.py'


def test_kernel_capability_cannot_be_replaced_by_environment_only():
    from scripts.linux_test_runtime import require_linux_runtime
    with mock.patch.dict(os.environ, {'WMS_TEST_RUNTIME_PROOF': '/synthetic/forged-proof'}, clear=True):
        with pytest.raises(SystemExit, match='安全阻断'):
            require_linux_runtime()


def test_failed_assertions_are_preserved_in_the_exported_report(tmp_path, monkeypatch):
    verify = runpy.run_path(str(ROOT / 'scripts/run_verify_parallel.py'))
    monkeypatch.setitem(verify['_write_step_summary'].__globals__, 'REPO_ROOT', tmp_path)
    monkeypatch.delenv('GITHUB_STEP_SUMMARY', raising=False)
    verify['_write_step_summary']([('tests/verify_synthetic.py', 7, 0.2, 'assert 3 == 4')], 1, 0.2)
    report = (tmp_path / 'output/verify_failures_summary.md').read_text(encoding='utf-8')
    assert 'tests/verify_synthetic.py' in report and 'assert 3 == 4' in report and '7' in report


@pytest.mark.parametrize('exit_code', [0, 7, 124])
@pytest.mark.parametrize('marker', ['reports-exported', 'reports-export-failed'])
def test_container_parent_exports_reports_before_preserving_exit_code(tmp_path, monkeypatch, exit_code, marker):
    import json
    entry = runpy.run_path(str(ROOT / 'scripts/ci_test_entry.py'))
    scope = entry['main'].__globals__
    proof = tmp_path / 'proof/proof.json'; proof.parent.mkdir(); proof.write_text('{}')
    request = tmp_path / 'request.json'
    request.write_text(json.dumps({'command': ['python', 'scripts/run_tests_sharded.py']}))
    complete = tmp_path / 'test-complete'
    def mapped_path(value):
        return {'/opt/wms-ci-request.json': request, '/work/test-complete': complete}.get(str(value), Path(value))
    monkeypatch.setitem(scope, 'PROFILE', tmp_path / 'profile')
    monkeypatch.setitem(scope, 'PROOF', proof)
    monkeypatch.setitem(scope, 'Path', mapped_path)
    monkeypatch.setitem(scope, 'require_linux_runtime', lambda: None)
    calls = []
    def execute(command, **kwargs):
        calls.append(command)
        if len(calls) == 1:
            return subprocess.CompletedProcess(command, 0)
        assert not complete.exists()
        if exit_code == 124:
            raise subprocess.TimeoutExpired(command, 1500)
        return subprocess.CompletedProcess(command, exit_code)
    def exported(_delay):
        assert json.loads(complete.read_text()) == {'exit_code': exit_code}
        (proof.parent / marker).write_text('synthetic-export-complete')
    monkeypatch.setattr(subprocess, 'run', execute)
    monkeypatch.setattr(scope['time'], 'sleep', exported)
    assert entry['main']() == exit_code
    assert len(calls) == 2 and (proof.parent / marker).exists()


def test_build_image_command_optional_gha_cache_and_validation(tmp_path):
    build = runner['build_image_command']
    iid = tmp_path / 'iid'
    plain = build(tmp_path, iid, False, env={})
    assert plain[:3] == ['docker', 'build', '--build-arg']

    ro = build(tmp_path, iid, False, env={'WMS_DOCKER_GHA_CACHE_SCOPE': 'ci-python-base', 'WMS_DOCKER_GHA_CACHE_MODE': 'ro'})
    assert ro[:4] == ['docker', 'buildx', 'build', '--load']
    assert '--cache-from' in ro and 'type=gha,scope=ci-python-base' in ro
    assert '--cache-to' not in ro

    rw = build(tmp_path, iid, True, env={'WMS_DOCKER_GHA_CACHE_SCOPE': 'ci-browser', 'WMS_DOCKER_GHA_CACHE_MODE': 'rw'})
    assert '--cache-to' in rw and 'type=gha,mode=max,scope=ci-browser' in rw
    assert 'BROWSER=1' in rw

    for bad_env in (
        {'WMS_DOCKER_GHA_CACHE_SCOPE': 'bad scope!'},
        {'WMS_DOCKER_GHA_CACHE_SCOPE': 'ci-python-base', 'WMS_DOCKER_GHA_CACHE_MODE': 'write'},
    ):
        with pytest.raises(ValueError):
            build(tmp_path, iid, False, env=bad_env)


def test_run_changed_tests_whitelist_and_empty_noop(tmp_path):
    changed = runpy.run_path(str(ROOT / 'scripts/run_changed_tests.py'))
    tests_dir = tmp_path / 'tests'
    tests_dir.mkdir()
    (tests_dir / 'test_ok.py').write_text('def test_x(): pass\n', encoding='utf-8')
    (tests_dir / 'verify_skip.py').write_text('', encoding='utf-8')
    parsed = changed['parse_changed_test_files'](
        'tests/test_ok.py, ../escape.py, tests/verify_skip.py, tests/test_missing.py, tests/test_ok.py, app/app.py',
        repo_root=tmp_path,
    )
    assert parsed == ['tests/test_ok.py']

    with mock.patch.dict(os.environ, {'WMS_CHANGED_TEST_FILES': ''}, clear=False):
        assert changed['main']() == 0


def test_ci_dependency_download_timeout():
    # Only the dependency download gets a longer socket timeout. Do not export
    # a global timeout into the test environment or ignore installation errors.
    import shlex

    image = (ROOT / 'scripts/ci-test.Dockerfile').read_text(encoding='utf-8')
    installs = [shlex.split(line) for line in image.splitlines() if line.startswith('RUN pip install ')]
    assert installs == [[
        'RUN', 'pip', 'install', '--no-cache-dir', '-r',
        '/opt/requirements/requirements-test.txt', '--timeout=120',
    ]]
    assert 'PIP_DEFAULT_TIMEOUT' not in image


def test_ci_build_compiles_only_checked_source(tmp_path, monkeypatch):
    # Exercise a same-length edit with the original timestamp.
    import compileall
    from importlib.machinery import SourceFileLoader
    from importlib.util import cache_from_source
    import shlex

    image = (ROOT / 'scripts/ci-test.Dockerfile').read_text(encoding='utf-8')
    commands = [shlex.split(line) for line in image.splitlines()
                if line.startswith('RUN python ') and 'compileall' in line]
    assert commands == [['RUN', 'python', '-I', '-m', 'compileall', '-q', '-f',
                         '--invalidation-mode', 'checked-hash', '/opt/wms/app']]
    assert image.index('COPY source/ /opt/wms/') < image.index(' -m compileall ')
    src = tmp_path / 'synthetic.py'
    src.write_text('value = 1234\n', encoding='utf-8')
    stamp = src.stat().st_mtime_ns
    monkeypatch.setattr(sys, 'argv', [*commands[0][4:-1], str(tmp_path)])
    assert compileall.main()
    cache = Path(cache_from_source(str(src)))
    assert int.from_bytes(cache.read_bytes()[4:8], 'little') == 3
    loader = SourceFileLoader('synthetic', str(src))
    assert 1234 in loader.get_code('synthetic').co_consts
    src.write_text('value = 5678\n', encoding='utf-8')
    os.utime(src, ns=(stamp, stamp))
    assert 5678 in loader.get_code('synthetic').co_consts


def test_smoke_copies_image_cache_but_excludes_private_state():
    import ast
    import shutil

    tree = ast.parse((ROOT / 'scripts/run_smoke_in_ci.py').read_text(encoding='utf-8'))
    serve = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'serve_isolated')
    copy, = (n for n in ast.walk(serve) if isinstance(n, ast.Call)
             and ast.unparse(n.func) == 'shutil.copytree')
    ignore = next(kw.value for kw in copy.keywords if kw.arg == 'ignore')
    assert ast.unparse(ignore.func) == 'shutil.ignore_patterns'
    excluded = shutil.ignore_patterns(*(ast.literal_eval(arg) for arg in ignore.args))
    private = {'instance', 'logs', 'uploads', 'backups', 'a.db', 'a.db-wal', '.env.local',
               'android-native-wms', '.venv', 'venv'}
    assert excluded('.', private | {'app.py', '__pycache__'}) == private
    assert not runner['source_member']('app/__pycache__/fake.cpython-311.pyc')
    assert runner['source_member']('app/models/core.py')


@pytest.mark.parametrize('exit_code', [0, 7])
def test_controller_exports_live_tmpfs_before_ack(tmp_path, monkeypatch, exit_code):
    """docker cp can see an empty underlying directory even when the job wrote XML."""
    import io
    import json
    import tarfile

    scope = runner['main'].__globals__
    container, image, sha = 'a' * 64, 'sha256:' + 'b' * 64, 'd' * 40
    report = tmp_path / 'output/unit-shard-3.xml'
    xml = b'<testsuites><testsuite><testcase name="sample"/></testsuite></testsuites>'
    state = record()
    state['State'] = {'Running': True, 'ExitCode': exit_code}
    original = os.readlink

    def readlink(path, **kw):
        return 'namespace' if str(path).startswith('/proc/self/ns/') else original(path, **kw)

    def export(_root, revision, dest):
        assert revision == sha
        (dest / 'scripts').mkdir()
        (dest / 'scripts/ci-test.Dockerfile').write_text('FROM scratch')
        (dest / 'app').mkdir()
        (dest / 'app/app.py').write_bytes(b'')
        return 2, ['scripts/ci-test.Dockerfile', 'app/app.py']

    def execute(cmd, **kwargs):
        result = ''
        if cmd[0] == 'git':
            result = sha if 'rev-parse' in cmd else ''
        elif cmd[1] == 'build':
            Path(cmd[cmd.index('--iidfile') + 1]).write_text(image)
        elif cmd[1] == 'create':
            result = container
            state['Config']['Labels']['wms.synthetic.run'] = cmd[cmd.index('--label') + 1].split('=')[1]
            binding = cmd[cmd.index('--mount') + 1].split('src=')[1].split(',dst=')[0]
            state['Mounts'][0]['Source'] = binding
        elif cmd[1] == 'inspect':
            result = json.dumps([state])
        elif cmd[1] == 'exec' and '--identity' in cmd:
            result = '{}'
        elif cmd[1] == 'exec' and cmd[3] == 'tar':
            assert cmd[2] == container and '/opt/wms/output' in cmd
            with tarfile.open(fileobj=kwargs['stdout'], mode='w') as tar:
                entry = tarfile.TarInfo('./' + report.name)
                entry.size = len(xml)
                tar.addfile(entry, io.BytesIO(xml))
        else:
            assert cmd[1] in ('start', 'cp', 'rm')
        return subprocess.CompletedProcess(cmd, 0, result)

    def finish(timeout):
        proof = Path(state['Mounts'][0]['Source'])
        assert (proof / 'reports-exported').exists()
        assert report.is_file(), 'acknowledged an empty tmpfs export'
        assert report.read_bytes() == xml
        state['State']['Running'] = False
        return 0

    logs = mock.Mock(returncode=0)
    logs.wait.side_effect = finish
    monkeypatch.setenv('VERIFY_TEST_SHARD', '3')
    monkeypatch.setitem(scope, 'ROOT', tmp_path)
    monkeypatch.setitem(scope, 'docker_environment', lambda: None)
    monkeypatch.setitem(scope, 'export_source', export)
    monkeypatch.setitem(scope, 'run', execute)
    monkeypatch.setattr(subprocess, 'Popen', mock.Mock(return_value=logs))
    monkeypatch.setattr(subprocess, 'run', mock.Mock(return_value=subprocess.CompletedProcess([], 0)))
    monkeypatch.setattr(os, 'readlink', readlink)
    assert runner['main'](['python', 'scripts/run_tests_sharded.py']) == exit_code


@pytest.mark.parametrize('defect', ['none', 'missing', 'truncated', 'wrong_sha', 'link', 'no_cases'])
def test_export_reports_checks_browser_proof_and_junit(tmp_path, monkeypatch, defect):
    import base64
    import io
    import json
    import tarfile

    sha = 'c' * 40
    png = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')
    files = {'browser-material/' + name: png for name in (
        'material-current.png', 'h5-home-320.png', 'h5-home-375.png', 'h5-home-414.png')}
    files['browser-material/proof.json'] = json.dumps({'sha': '0' * 40 if defect == 'wrong_sha' else sha}).encode()
    files['../unexpected'] = b'ignore'
    files['changed-tests.xml'] = b'<testsuite><testcase name="a"/></testsuite>'
    if defect == 'missing':
        del files['browser-material/h5-home-414.png']
    if defect == 'truncated':
        files['browser-material/material-current.png'] = png[:-2]
    if defect == 'no_cases':
        files['changed-tests.xml'] = b'<testsuite/>'

    def execute(cmd, **kwargs):
        assert cmd[:4] == ['docker', 'exec', 'container', 'tar']
        with tarfile.open(fileobj=kwargs['stdout'], mode='w') as tar:
            for name, data in files.items():
                entry = tarfile.TarInfo(name)
                if defect == 'link' and name.endswith('320.png'):
                    entry.type = tarfile.SYMTYPE
                    entry.linkname = 'material-current.png'
                    tar.addfile(entry)
                else:
                    entry.size = len(data)
                    tar.addfile(entry, io.BytesIO(data))

    export = runner['export_reports']
    monkeypatch.setitem(export.__globals__, 'run', execute)
    output = tmp_path / 'output'
    command = ['node', 'tests/material_browser_check.cjs']
    if defect == 'none':
        export('container', output, command, sha)
        assert not (tmp_path / 'unexpected').exists()
        for name, data in files.items():
            if not name.startswith('..'):
                assert (output / name).read_bytes() == data
    else:
        with pytest.raises(ValueError):
            export('container', output, command, sha)


def test_report_failures_records_real_outcome_for_report_and_scan_class(tmp_path, capsys):
    sharded = runpy.run_path(str(ROOT / 'scripts/run_tests_sharded.py'))
    xml = tmp_path / 'unit-shard-0.xml'
    xml.write_text(
        '<testsuite>'
        '<testcase classname="tests.test_mobile_scan_draft_flow.TestScanDraftConfirm" '
        'name="test_confirm_in_moves_stock_and_prints"/>'
        '<testcase classname="tests.test_mobile_scan_draft_flow.TestScanDraftConfirm" '
        'name="test_confirm_out_deducts_stock"><skipped/></testcase>'
        '<testcase classname="tests.test_report_audit_batch1_20261209" '
        'name="test_b1_custom_template_price_off_no_500_and_no_leak"><failure/></testcase>'
        '</testsuite>', encoding='utf-8')
    assert not sharded['report_failures'](xml)
    lines = capsys.readouterr().out.splitlines()
    scan = 'tests/test_mobile_scan_draft_flow.py::TestScanDraftConfirm::'
    assert '[wms-linux-evidence] PASS ' + scan + 'test_confirm_in_moves_stock_and_prints' in lines
    assert '[wms-linux-evidence] SKIP ' + scan + 'test_confirm_out_deducts_stock' in lines
    assert ('[wms-linux-evidence] FAIL tests/test_report_audit_batch1_20261209.py::'
            'test_b1_custom_template_price_off_no_500_and_no_leak') in lines
