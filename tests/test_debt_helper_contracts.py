"""只运行助手真实函数体；不导入 Windows DLL，不操作桌面、网络或剪贴板。"""
import ast
import io
import ipaddress
from email.parser import BytesParser
from email.policy import default as default_email_policy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urljoin, urlparse, urlsplit

import pytest


@pytest.fixture
def helper():
    path = Path(__file__).resolve().parents[1] / 'app/wechat_helper.py'
    source = ast.parse(path.read_text(encoding='utf-8-sig'))
    names = {
        'press_key', 'hotkey', 'type_text', 'set_clipboard_dib', 'enum_windows',
        'find_wechat_window', 'helper_headers', '_wms_origin', 'absolute_wms_url',
        'poll_loop', 'parse_multipart', 'do_GET', 'do_POST', 'log_message',
    }
    nodes = [n for n in ast.walk(source) if isinstance(n, ast.FunctionDef) and n.name in names]
    assert len(nodes) == len(names) and {n.name for n in nodes} == names
    ctx = {
        '_send_input': Mock(), '_key_input': lambda key, up=False: (key, up),
        'time': Mock(), 'user32': Mock(), 'kernel32': Mock(), 'logger': Mock(),
        'WMS_HELPER_TOKEN': 'unit', 'WMS_BASE_URL': 'https://wms.invalid',
        'urljoin': urljoin, 'urlsplit': urlsplit, 'urlparse': urlparse, 'ipaddress': ipaddress,
        'BytesParser': BytesParser, 'default_email_policy': default_email_policy,
        'BaseHTTPRequestHandler': object, 'io': io,
    }
    exec(compile(ast.Module(nodes, type_ignores=[]), str(path), 'exec'), ctx)
    return ctx


def test_press_key(helper):
    helper['press_key'](65)
    helper['_send_input'].assert_called_once_with((65, False), (65, True))


def test_hotkey(helper):
    helper['hotkey'](17, 16, 65)
    helper['_send_input'].assert_called_once_with(
        (17, False), (16, False), (65, False), (65, True), (16, True), (17, True))


def test_type_text(helper):
    helper.update(INPUT=SimpleNamespace, INPUTUNION=SimpleNamespace, INPUT_KEYBOARD=1,
                  KEYBDINPUT=lambda *args: args, KEYEVENTF_UNICODE=4, KEYEVENTF_KEYUP=2)
    helper['type_text']('中' + 'a' * 16)
    calls = helper['_send_input'].call_args_list
    assert [len(c.args) for c in calls] == [32, 2]
    assert [s.union.ki[1:3] for s in calls[0].args[:2]] == [(ord('中'), 4), (ord('中'), 6)]


def test_set_clipboard_dib(helper):
    helper.update(Image=Mock(), GMEM_MOVEABLE=2)
    helper['kernel32'].GlobalAlloc.return_value = 0
    with pytest.raises(RuntimeError, match='GlobalAlloc'):
        helper['set_clipboard_dib'](b'image')
    helper['user32'].CloseClipboard.assert_called_once()
    helper['user32'].SetClipboardData.assert_not_called()


def _simulate_windows(helper, handles):
    helper.update(
        ctypes=SimpleNamespace(WINFUNCTYPE=lambda *_: lambda fn: fn),
        wintypes=Mock(), _window_pid=lambda hwnd: hwnd + 100,
        _window_class=lambda hwnd: 'Qt', _window_title=lambda hwnd: '窗口' + str(hwnd),
        _window_rect=lambda hwnd: (0, 0, 800, 600, 800, 600),
    )
    seen = []

    def _foreach(callback, arg):
        for handle in handles:
            seen.append(callback(handle, arg))

    helper['user32'].EnumWindows.side_effect = _foreach
    return seen


def test_enum_windows(helper):
    _simulate_windows(helper, [7, 9])
    rows = helper['enum_windows']()
    assert [row[:4] for row in rows] == [(7, 107, 'Qt', '窗口7'), (9, 109, 'Qt', '窗口9')]


def test_callback(helper):
    seen = _simulate_windows(helper, [11, 12])
    assert len(helper['enum_windows']()) == 2
    assert seen == [True, True]  # 必须继续枚举，否则第一个隐藏窗口会截断检索。


def test_find_wechat_window(helper):
    rect = (0, 0, 800, 600, 800, 600)
    helper.update(enum_windows=lambda: [(1, 10, 'IME', '微信', rect),
                                        (2, 20, 'WeChatMainWndForPC', '微信', rect),
                                        (3, 30, 'Qt', '登录', rect)],
                  _process_name=lambda pid: 'weixin.exe')
    assert helper['find_wechat_window']() == 2


def test_helper_headers(helper):
    assert helper['helper_headers']() == {'X-Wechat-Helper-Token': 'unit'}
    helper['WMS_HELPER_TOKEN'] = ''
    with pytest.raises(RuntimeError):
        helper['helper_headers']()


def test_absolute_wms_url(helper):
    absolute = helper['absolute_wms_url']
    assert absolute('/image') == 'https://wms.invalid/image'
    assert absolute('https://wms.invalid:443/tasks').endswith(':443/tasks')
    with pytest.raises(ValueError):
        absolute('https://another.invalid/tasks')


def test_poll_loop(helper):
    class Uncertain(Exception):
        pass

    poll = Mock(side_effect=Uncertain('待核对'))
    helper.update(_WmsReportUncertain=Uncertain, poll_once=poll, POLL_ENABLED=True)
    helper['poll_loop']()
    poll.assert_called_once()
    assert helper['POLL_ENABLED'] is False
    helper['time'].sleep.assert_not_called()


def test_parse_multipart(helper):
    data = ('--form\r\nContent-Disposition: form-data; name="receiver_name"\r\n\r\n'
            '演示\r\n--form\r\nContent-Disposition: form-data; name="image"; '
            'filename="a.png"\r\n\r\n').encode() + b'\x00\xfe\r\n--form--\r\n'
    req = SimpleNamespace(headers={'content-type': 'multipart/form-data; boundary=form',
                                   'content-length': str(len(data))}, rfile=io.BytesIO(data))
    assert helper['parse_multipart'](req) == ({'receiver_name': '演示'}, b'\x00\xfe')


def test_do_GET(helper):
    handler = Mock(path='/health')
    helper.update(POLL_ENABLED=True, POLL_INTERVAL=3, find_wechat_window=lambda: None)
    helper['do_GET'](handler)
    status, data = handler._json.call_args.args
    assert status == 200 and data['wechat_window_found'] is False
    assert data['auto_send_default'] is False and data['poll_enabled'] is True


def test_do_POST(helper):
    handler = Mock(path='/send')
    handler._check_auth.return_value = False
    helper.update(parse_multipart=Mock(return_value=({'receiver_name': '演示'}, b'fake')),
                  send_image_task=Mock(return_value=('ok', 'preview', '已准备')))
    helper['do_POST'](handler)
    assert handler._json.call_args.args[0] == 403
    helper['parse_multipart'].assert_not_called()
    handler._check_auth.return_value = True
    helper['do_POST'](handler)
    assert handler._json.call_args.args[0] == 200
    image, arguments = helper['send_image_task'].call_args.args
    assert image == b'fake' and arguments['auto_send'] is False


def test_log_message(helper):
    helper.update(sys=SimpleNamespace(stdout=io.StringIO()))
    helper['time'].strftime.return_value = '12:00'
    helper['log_message'](None, 'status=%s', 200)
    assert helper['sys'].stdout.getvalue() == '[12:00] status=200\n'
