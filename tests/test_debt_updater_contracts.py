"""自动更新边界：只读临时目录、拦截全部子进程，不调用真 git/pip。"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def updater(tmp_path, monkeypatch):
    import auto_update as update

    app_dir = tmp_path / 'app'
    app_dir.mkdir()
    monkeypatch.setattr(update, 'ROOT_DIR', tmp_path)
    monkeypatch.setattr(update, 'APP_DIR', app_dir)
    monkeypatch.setattr(update, 'LOG_DIR', app_dir / 'logs')
    monkeypatch.setattr(update, 'LOG_FILE', update.LOG_DIR / 'auto_update.log')
    monkeypatch.setattr(update, '_GIT_EXE', None)
    done = SimpleNamespace(returncode=0, stdout='  synthetic  ', stderr='  ')
    proc = SimpleNamespace(run=Mock(return_value=done), DEVNULL=-3,
                           TimeoutExpired=update.subprocess.TimeoutExpired)
    monkeypatch.setattr(update, 'subprocess', proc)
    return update


def test_log(updater):
    updater.log('回归检查')
    updater.log('第二条')
    lines = updater.LOG_FILE.read_text(encoding='utf-8').splitlines()
    assert len(lines) == 2
    assert lines[0].endswith('] 回归检查') and lines[1].endswith('] 第二条')


def test_find_git(updater):
    assert updater.find_git() == updater.find_git() == 'git'
    updater.subprocess.run.assert_called_once()
    assert updater.subprocess.run.call_args.args[0] == ['git', '--version']
    assert updater.subprocess.run.call_args.kwargs['timeout'] > 0


def test_run_git(updater, monkeypatch):
    monkeypatch.setattr(updater, 'find_git', lambda: 'synthetic-git')
    assert updater.run_git('status', '--short') == (0, 'synthetic', '')
    args, kwargs = updater.subprocess.run.call_args
    assert args[0] == ['synthetic-git', 'status', '--short']
    assert kwargs['env']['GIT_TERMINAL_PROMPT'] == kwargs['env']['GCM_INTERACTIVE'] == '0'
    assert kwargs['cwd'] == str(updater.ROOT_DIR)
    monkeypatch.setattr(updater, 'find_git', lambda: None)
    assert updater.run_git('status')[0] == 127
    updater.subprocess.run.assert_called_once()


def test_find_python(updater):
    exe = updater.ROOT_DIR / 'python' / 'python.exe'
    exe.parent.mkdir()
    exe.touch()
    assert updater.find_python() == str(exe)
    updater.subprocess.run.assert_not_called()


def test_backup_database(updater):
    # 首次空安装：没有源库就不应创建空库，更不应覆盖上次备份。
    assert updater.backup_database() is True
    assert not (updater.APP_DIR / 'instance').exists()
    assert not (updater.ROOT_DIR / 'backups').exists()


def test_pip_install(updater, monkeypatch):
    monkeypatch.setattr(updater, 'PIP_REQUIRE_HASHES', True)
    monkeypatch.setattr(updater, 'log_pip_versions', Mock())
    updater.pip_install('unit-python')
    updater.subprocess.run.assert_not_called()
    (updater.APP_DIR / 'requirements.txt').touch()
    wheels = updater.ROOT_DIR / 'wheelhouse'
    wheels.mkdir()
    updater.pip_install('unit-python')
    cmd = updater.subprocess.run.call_args.args[0]
    assert cmd[:4] == ['unit-python', '-m', 'pip', 'install']
    assert '--no-index' in cmd and '--require-hashes' in cmd
    assert cmd[cmd.index('--find-links') + 1] == str(wheels)
    updater.log_pip_versions.assert_called_once_with('unit-python')


def test_count_commits(updater, monkeypatch):
    git = Mock(side_effect=[(0, 'notice\n7', ''), (0, 'unknown', ''), (1, '', 'failed')])
    monkeypatch.setattr(updater, 'run_git', git)
    assert updater.count_commits('HEAD..origin/main') == (True, 7, '7')
    git.assert_called_once_with('rev-list', '--count', 'HEAD..origin/main')
    assert updater.count_commits('invalid')[:2] == (False, 0)
    assert updater.count_commits('failed') == (False, 0, 'failed')
