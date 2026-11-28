#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Local Windows WeChat sender helper for WMS.

This helper intentionally binds to 127.0.0.1 only. It receives a PNG from WMS,
copies it to the Windows clipboard, uses the already-open WeChat window,
searches the configured contact/group, pastes the image, and by default leaves
the final send for manual confirmation.
"""

from __future__ import annotations

import ctypes
import io
import ipaddress
import json
import logging
import os
import sys
import threading
import time

logger = logging.getLogger(__name__)
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urljoin, urlparse, urlsplit
# cgi 模块在 Python 3.13 被移除，改用标准库 email 解析 multipart/form-data
from email.parser import BytesParser
from email.policy import default as default_email_policy

import requests

try:
    from PIL import Image
except Exception:  # pragma: no cover - reported in health check.
    Image = None


HOST = "127.0.0.1"
PORT = int(os.environ.get("WMS_WECHAT_HELPER_PORT", "8765"))
WMS_BASE_URL = os.environ.get("WMS_BASE_URL", "http://127.0.0.1:8080").rstrip("/")
WMS_HELPER_TOKEN = os.environ.get("WECHAT_HELPER_TOKEN")
POLL_ENABLED = os.environ.get("WMS_WECHAT_HELPER_POLL", "0").lower() in {"1", "true", "yes"}
POLL_INTERVAL = max(5, int(os.environ.get("WMS_WECHAT_HELPER_INTERVAL", "30")))

# BUG-2026-09-14-034：助手→WMS 的回环调用（拉取/回报任务）同样禁走系统/环境代理。
# 详见 WMS 侧 app.py 同名常量注释：代理软件"系统代理"会劫持 127.0.0.1 回环请求 → 502/超时。
_LOOPBACK_NO_PROXY = {"http": None, "https": None}


user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
gdi32 = ctypes.windll.gdi32
psapi = ctypes.windll.psapi

CF_DIB = 8
GMEM_MOVEABLE = 0x0002
SW_HIDE = 0
SW_SHOW = 5
SW_MINIMIZE = 6
SW_RESTORE = 9

# 发送前记录的窗口形态：用户常把微信缩到任务栏或右下角托盘，发完必须放回原样，
# 否则助手会把窗口一直摊在桌面上挡住其他工作（BUG-2026-11-11-005）。
WINDOW_STATE_NORMAL = "normal"
WINDOW_STATE_MINIMIZED = "minimized"
WINDOW_STATE_HIDDEN = "hidden"
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_VM_READ = 0x0010
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B
VK_TAB = 0x09
VK_DOWN = 0x28
VK_F = 0x46
VK_V = 0x56
VK_A = 0x41

# 微信 4.x 把主窗口缩到托盘后，窗口仍是 WS_VISIBLE 的"空壳"，ShowWindow(SW_RESTORE)
# 叫不出界面（真机实测：屏幕上一个像素都不画），只有微信自己的"显示/隐藏微信"
# 全局快捷键能真正唤出。默认 Ctrl+Alt+W，用户可在微信里改，故允许环境变量覆盖
# （BUG-2026-11-11-006）。
WECHAT_SHOW_HOTKEY_DEFAULT = "ctrl+alt+w"
_HOTKEY_TOKENS = {
    "ctrl": VK_CONTROL, "control": VK_CONTROL, "alt": VK_MENU, "shift": 0x10,
    "win": 0x5B, "tab": VK_TAB, "enter": VK_RETURN, "esc": VK_ESCAPE, "space": 0x20,
}

user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.OpenClipboard.restype = wintypes.BOOL
user32.EmptyClipboard.argtypes = []
user32.EmptyClipboard.restype = wintypes.BOOL
user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
user32.SetClipboardData.restype = wintypes.HANDLE
user32.CloseClipboard.argtypes = []
user32.CloseClipboard.restype = wintypes.BOOL
kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalUnlock.restype = wintypes.BOOL
# 显式声明 GlobalFree 签名，否则 ctypes 默认按 int 返回可能截断 64 位句柄
kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalFree.restype = wintypes.HGLOBAL
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
psapi.GetModuleBaseNameW.argtypes = [wintypes.HANDLE, wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
psapi.GetModuleBaseNameW.restype = wintypes.DWORD

ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong


class KEYBDINPUT(ctypes.Structure):
    _pack_ = 8
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MOUSEINPUT(ctypes.Structure):
    _pack_ = 8
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _pack_ = 8
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class INPUTUNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _pack_ = 8
    _fields_ = [("type", wintypes.DWORD), ("union", INPUTUNION)]


class WINDOWPLACEMENT(ctypes.Structure):
    """GetWindowPlacement 返回的窗口摆放信息。

    最小化窗口的 GetWindowRect 只有 160x28 左右且坐标固定在 -32000，
    真实尺寸只能从 rcNormalPosition（还原后的矩形）读到。
    """

    _fields_ = [
        ("length", wintypes.UINT),
        ("flags", wintypes.UINT),
        ("showCmd", wintypes.UINT),
        ("ptMinPosition", wintypes.POINT),
        ("ptMaxPosition", wintypes.POINT),
        ("rcNormalPosition", wintypes.RECT),
    ]


user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT
user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
user32.GetWindowPlacement.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL


class _SendError(RuntimeError):
    """带机器可读错误码的发送失败，供 WMS 主服务按 code 归类（替代脆弱的关键词匹配）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# 剪贴板 / 键盘输入 / 前台焦点是全局资源：ThreadingHTTPServer 每请求一线程，
# 并发 /send 会互相抢焦点、串剪贴板导致发错图发错人，必须全局串行化。
SEND_LOCK = threading.Lock()


def _send_input(*inputs: INPUT) -> None:
    array = (INPUT * len(inputs))(*inputs)
    sent = user32.SendInput(len(inputs), array, ctypes.sizeof(INPUT))
    if sent != len(inputs):
        raise RuntimeError(f"SendInput failed, sent={sent}, last_error={kernel32.GetLastError()}")


def _key_input(vk: int, keyup: bool = False) -> INPUT:
    flags = KEYEVENTF_KEYUP if keyup else 0
    return INPUT(type=INPUT_KEYBOARD, union=INPUTUNION(ki=KEYBDINPUT(vk, 0, flags, 0, 0)))


def press_key(vk: int) -> None:
    _send_input(_key_input(vk), _key_input(vk, True))


def hotkey(*keys: int) -> None:
    inputs = []
    for key in keys:
        inputs.append(_key_input(key))
    for key in reversed(keys):
        inputs.append(_key_input(key, True))
    _send_input(*inputs)
    time.sleep(0.15)


def type_text(text: str) -> None:
    inputs = []
    for char in text:
        code = ord(char)
        inputs.append(INPUT(type=INPUT_KEYBOARD, union=INPUTUNION(ki=KEYBDINPUT(0, code, KEYEVENTF_UNICODE, 0, 0))))
        inputs.append(INPUT(type=INPUT_KEYBOARD, union=INPUTUNION(ki=KEYBDINPUT(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0))))
    for index in range(0, len(inputs), 32):
        _send_input(*inputs[index:index + 32])
        time.sleep(0.02)


def set_clipboard_dib(image_bytes: bytes) -> None:
    if Image is None:
        raise RuntimeError("Pillow is not installed")
    image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    dib = io.BytesIO()
    image.save(dib, "BMP")
    data = dib.getvalue()[14:]

    if not user32.OpenClipboard(None):
        raise RuntimeError("OpenClipboard failed")
    handle = 0
    try:
        user32.EmptyClipboard()
        handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not handle:
            raise RuntimeError("GlobalAlloc failed")
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            # GlobalLock 失败必须立即释放 GlobalAlloc 出来的内存，否则泄漏
            kernel32.GlobalFree(handle)
            handle = 0
            raise RuntimeError("GlobalLock failed")
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            kernel32.GlobalUnlock(handle)
        # SetClipboardData 成功后系统接管该内存所有权，不能再 GlobalFree；
        # 失败时调用方负责释放，否则每次失败都会泄漏一次 GlobalAlloc 内存
        if not user32.SetClipboardData(CF_DIB, handle):
            kernel32.GlobalFree(handle)
            handle = 0
            raise RuntimeError("SetClipboardData failed")
        # 成功：交出所有权，避免 finally 再次释放
        handle = 0
    finally:
        user32.CloseClipboard()
        # 仅当异常路径或某步失败时，handle 才非 0，此时需要释放
        if handle:
            kernel32.GlobalFree(handle)


def _window_title(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    return buffer.value


def _window_class(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buffer, 256)
    return buffer.value


def _window_pid(hwnd: int) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _process_name(pid: int) -> str:
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ, False, pid)
    if not handle:
        return ""
    try:
        buffer = ctypes.create_unicode_buffer(260)
        if psapi.GetModuleBaseNameW(handle, None, buffer, len(buffer)):
            return buffer.value
    finally:
        kernel32.CloseHandle(handle)
    return ""


def _window_rect(hwnd: int) -> tuple[int, int, int, int, int, int]:
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    width = int(rect.right - rect.left)
    height = int(rect.bottom - rect.top)
    return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom), width, height


def _normal_window_size(hwnd: int) -> tuple[int, int] | None:
    """返回窗口还原后（非最小化）的宽高，读不到时返回 None。

    窗口一旦被最小化，GetWindowRect 只会给出 160x28 这类虚拟小矩形（坐标 -32000），
    拿它去比"主窗口要够大"的门禁会把微信误判成登录提示窗，导致"未找到微信主窗口"。
    """
    placement = WINDOWPLACEMENT()
    placement.length = ctypes.sizeof(WINDOWPLACEMENT)
    if not user32.GetWindowPlacement(hwnd, ctypes.byref(placement)):
        return None
    rect = placement.rcNormalPosition
    width = int(rect.right - rect.left)
    height = int(rect.bottom - rect.top)
    if width <= 0 or height <= 0:
        return None
    return width, height


def enum_windows() -> list[tuple[int, int, str, str, tuple[int, int, int, int, int, int]]]:
    items: list[tuple[int, int, str, str, tuple[int, int, int, int, int, int]]] = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    @callback_type
    def callback(hwnd: int, lparam: int) -> bool:
        items.append((int(hwnd), _window_pid(hwnd), _window_class(hwnd), _window_title(hwnd), _window_rect(hwnd)))
        return True

    user32.EnumWindows(callback, 0)
    return items


def find_wechat_window() -> int | None:
    candidates = []
    ignored_classes = {
        'Base_PowerMessageWindow',
        'Chrome_SystemMessageWindow',
        'DisplayICC_SystemMessageWindow',
        'IME',
        'MSCTFIME UI',
        'Qt51514WxTrayIconMessageWindowClass',
        'Sogou_TSF_UI',
        'SoWB_UI',
        'SoWB_Comp',
    }

    for hwnd, pid, class_name, title, rect in enum_windows():
        title_text = title or ""
        class_text = class_name or ""
        name = _process_name(pid).lower()
        is_wechat_process = "wechat" in name or "weixin" in name
        has_wechat_title = "微信" in title_text or "WeChat" in title_text or "Weixin" in title_text
        has_wechat_class = "WeChat" in class_text or "Weixin" in class_text or class_text.startswith("Qt")
        if not (is_wechat_process or has_wechat_title or has_wechat_class):
            continue

        left, top, right, bottom, width, height = rect
        if width <= 0 or height <= 0:
            continue
        if class_text in ignored_classes:
            continue
        # Ignore small login/tip windows such as "该账号已登录"; use the real main
        # chat window, which is large enough to contain the conversation list.
        # 最小化窗口当前矩形只有 160x28（坐标 -32000），先把门禁换成"还原后"的
        # 尺寸再判断，否则点过最小化的微信会被当成没打开。
        measured_width, measured_height = width, height
        if measured_width < 520 or measured_height < 420:
            normal_size = _normal_window_size(hwnd)
            if normal_size is None:
                continue
            measured_width, measured_height = normal_size
            if measured_width < 520 or measured_height < 420:
                continue

        score = measured_width * measured_height
        if class_text == "WeChatMainWndForPC":
            score += 10_000_000
        if name == "weixin.exe":
            score += 2_000_000
        if has_wechat_title:
            score += 1_000_000
        if "Chrome_WidgetWin" in class_text:
            score += 500_000
        candidates.append((score, hwnd))

    if not candidates:
        return None
    candidates.sort(reverse=True)
    return candidates[0][1]


def capture_window_state(hwnd: int) -> str:
    """记录唤醒前的窗口形态，供发送结束后原样还原。"""
    if not hwnd:
        raise _SendError("wechat_window_not_found", "未找到微信主窗口，无法记录窗口状态")
    # 先看可见性：最小化到任务栏的窗口 IsWindowVisible 仍为真，
    # 而缩到托盘的窗口是隐藏的，隐藏优先按隐藏还原才不会把它塞进任务栏。
    if not user32.IsWindowVisible(hwnd):
        return WINDOW_STATE_HIDDEN
    if user32.IsIconic(hwnd):
        return WINDOW_STATE_MINIMIZED
    return WINDOW_STATE_NORMAL


def restore_window_state(hwnd: int, state: str) -> None:
    """把窗口放回发送前的形态（最小化 / 托盘隐藏），正常态保持原样。

    还原失败只记日志：图片可能已经发出去了，不能让收尾动作改写发送结论。
    """
    if not hwnd:
        return
    try:
        if state == WINDOW_STATE_MINIMIZED:
            user32.ShowWindow(hwnd, SW_MINIMIZE)
        elif state == WINDOW_STATE_HIDDEN:
            user32.ShowWindow(hwnd, SW_HIDE)
    except Exception as exc:  # pragma: no cover - 仅防御 Win32 调用异常
        logger.warning("还原微信窗口状态失败：%s", exc)


def _show_hotkey_vks() -> tuple[int, ...]:
    """解析"显示/隐藏微信"快捷键，默认 ctrl+alt+w；显式关闭时返回空元组。"""
    raw = (os.environ.get("WECHAT_SHOW_HOTKEY") or WECHAT_SHOW_HOTKEY_DEFAULT).strip().lower()
    if raw in {"", "off", "none", "0", "false", "no"}:
        return ()
    keys: list[int] = []
    for token in raw.replace(" ", "").split("+"):
        if not token:
            continue
        if token in _HOTKEY_TOKENS:
            keys.append(_HOTKEY_TOKENS[token])
        elif len(token) == 1:
            keys.append(ord(token.upper()))
        else:
            logger.warning("无法识别的微信唤出快捷键片段 %r，已忽略整条快捷键", token)
            return ()
    return tuple(keys)


def _force_foreground(hwnd: int) -> str | None:
    """把窗口抢到前台，返回生效的手段名；三种手段都失败时返回 None。

    SetForegroundWindow 单独用并不可靠：助手是后台进程，Windows 前台锁会静默拒绝，
    真机上出现过"窗口已经唤出来、前台却仍是别的程序"，随后 _ensure_foreground 直接
    中止发送（BUG-2026-11-11-006）。这里按强度递进兜底，每一档都用
    GetForegroundWindow 实测确认，不靠返回值猜。
    """
    if user32.SetForegroundWindow(hwnd) and int(user32.GetForegroundWindow() or 0) == hwnd:
        return "SetForegroundWindow"

    attached = False
    tid_self = kernel32.GetCurrentThreadId()
    tid_target = user32.GetWindowThreadProcessId(hwnd, None)
    try:
        if tid_target and tid_target != tid_self:
            attached = bool(user32.AttachThreadInput(tid_self, tid_target, True))
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    except Exception as exc:  # pragma: no cover - 仅防御 Win32 调用异常
        logger.warning("挂线程抢前台失败：%s", exc)
    finally:
        if attached:
            try:
                user32.AttachThreadInput(tid_self, tid_target, False)
            except Exception:  # pragma: no cover
                pass
    if int(user32.GetForegroundWindow() or 0) == hwnd:
        return "AttachThreadInput"

    switch = getattr(user32, "SwitchToThisWindow", None)
    if switch is not None:
        try:
            switch(hwnd, True)
        except Exception as exc:  # pragma: no cover
            logger.warning("SwitchToThisWindow 失败：%s", exc)
        if int(user32.GetForegroundWindow() or 0) == hwnd:
            return "SwitchToThisWindow"
    return None


def _show_wechat_window(hwnd: int) -> str:
    """让微信主窗口真的出现在屏幕上，返回所走的分支名（便于日志与离线验证）。"""
    if user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
        return "already_visible"

    used = "restore"
    if not user32.IsWindowVisible(hwnd):
        # 托盘隐藏态：SW_RESTORE 只会得到一个"可见但空白"的空壳（真机实测），
        # 必须先用微信自己的全局快捷键把它真正唤出。
        keys = _show_hotkey_vks()
        if keys:
            used = "show_hotkey"
            try:
                hotkey(*keys)
            except Exception as exc:
                logger.warning("按微信唤出快捷键失败：%s", exc)
            time.sleep(1.0)
        if not user32.IsWindowVisible(hwnd):
            used = "show_window"
            user32.ShowWindow(hwnd, SW_SHOW)
            user32.ShowWindow(hwnd, SW_RESTORE)
            time.sleep(0.4)
    else:
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.2)

    _force_foreground(hwnd)
    time.sleep(0.4)
    return used


def activate_wechat() -> tuple[int, str]:
    """把微信主窗口唤到前台，返回 (hwnd, 唤醒前的窗口形态)。

    最小化到任务栏、缩到右下角托盘的微信都能被唤起；调用方必须在发送结束后
    用 restore_window_state() 还原，避免窗口一直挡在用户桌面上。
    """
    hwnd = find_wechat_window()
    if not hwnd:
        raise _SendError(
            "wechat_window_not_found",
            "未找到已打开的微信主窗口（最小化或缩到托盘都可以），请先登录微信，助手不会自动启动微信",
        )

    prior_state = capture_window_state(hwnd)
    via = _show_wechat_window(hwnd)
    if via != "already_visible":
        logger.info("唤出微信主窗口：%s（唤醒前形态 %s）", via, prior_state)
    return hwnd, prior_state


def _ensure_foreground(hwnd: int) -> None:
    """确认微信主窗口仍在前台，否则中止本次自动化。

    锁屏、远程桌面断开、弹窗抢焦点时 SendInput 会把 Ctrl+V/回车打进别的窗口，
    可能把入库单图片粘贴/发送到错误位置，必须在每个关键步骤前校验。
    """
    fg = int(user32.GetForegroundWindow() or 0)
    if not fg:
        raise _SendError("focus_lost", "无法获取前台窗口（可能已锁屏或会话断开），已中止发送")
    if fg != hwnd and _window_pid(fg) != _window_pid(hwnd):
        raise _SendError("focus_lost", "微信窗口不在前台（焦点被其他窗口抢走），已中止发送")


def _search_panel_open(hwnd: int, baseline_width: int) -> bool:
    """微信 4.x 的 Ctrl+F 在窗口右侧挂出独立搜索面板，窗口因此变宽。

    真机实测：正常窗口 896x648，面板打开后变 1340x648。宽度明显大于搜索前，
    说明面板还挂着——此时会话根本没切过去。
    """
    if not hwnd or baseline_width <= 0:
        return False
    _, _, _, _, width, _ = _window_rect(hwnd)
    return width - baseline_width > 40


def open_contact(receiver_search_key: str, hwnd: int | None = None) -> None:
    """搜索并打开微信会话；打不开就抛 contact_not_opened，绝不假装成功。

    微信 3.x 回车即打开会话；微信 4.x 的 Ctrl+F 是独立搜索面板，回车/下方向键
    都不会切会话（真机实测），必须把焦点移进结果列表再回车。老代码不校验结果，
    于是"搜索框里有名字、聊天区还停在原会话"，而调用方照样报'已发送'——
    静默丢单（BUG-2026-11-11-006）。这里逐级尝试并用窗口宽度实测确认。
    """
    receiver_search_key = (receiver_search_key or "").strip()
    if not receiver_search_key:
        raise RuntimeError("receiver_search_key is empty")

    target = hwnd if hwnd else find_wechat_window()
    baseline_width = _window_rect(target)[4] if target else 0

    hotkey(VK_CONTROL, VK_F)
    time.sleep(0.2)
    hotkey(VK_CONTROL, VK_A)
    type_text(receiver_search_key)
    time.sleep(0.8)

    # (按键序列, 适用版本)：3.x 回车直开；4.x 需要先 Tab/Down 把焦点移进结果。
    for keys in ((VK_RETURN,), (VK_TAB, VK_RETURN), (VK_DOWN, VK_RETURN)):
        for key in keys:
            press_key(key)
            time.sleep(0.45)
        time.sleep(0.5)
        if not target or not _search_panel_open(target, baseline_width):
            return

    # 打不开就收拾干净，别把搜索面板留给下一次发送。
    try:
        press_key(VK_ESCAPE)
    except Exception:  # pragma: no cover - 仅防御
        pass
    raise _SendError(
        "contact_not_opened",
        f"未能在微信里打开「{receiver_search_key}」的会话，已中止发送（微信 4.x 搜索面板需要手动点“前往”，或检查快捷键设置）",
    )


def paste_image_and_optionally_send(image_bytes: bytes, receiver_search_key: str, auto_send: bool) -> str:
    # 先校验接收人再激活微信窗口；剪贴板写入放到 Ctrl+V 紧邻之前，
    # 避免唤出窗口 + 打开会话的几秒内被其他进程覆盖剪贴板导致粘错内容。
    receiver_search_key = (receiver_search_key or "").strip()
    if not receiver_search_key:
        raise _SendError("no_receiver", "receiver_search_key is empty")
    hwnd, prior_state = activate_wechat()
    try:
        _ensure_foreground(hwnd)
        try:
            open_contact(receiver_search_key, hwnd)
        except _SendError:
            raise
        except Exception as exc:
            raise _SendError("open_contact_failed", f"打开微信会话失败：{exc}") from exc
        _ensure_foreground(hwnd)
        try:
            set_clipboard_dib(image_bytes)
        except Exception as exc:
            raise _SendError("clipboard_failed", f"写入剪贴板失败：{exc}") from exc
        try:
            hotkey(VK_CONTROL, VK_V)
        except Exception as exc:
            raise _SendError("paste_failed", f"粘贴图片失败：{exc}") from exc
        time.sleep(0.5)
        if auto_send:
            _ensure_foreground(hwnd)
            try:
                press_key(VK_RETURN)
            except Exception as exc:
                raise _SendError("send_key_failed", f"回车发送失败：{exc}") from exc
            return "sent"
        return "ready"
    finally:
        # 成功或失败都要收尾：用户原本把微缩在任务栏/托盘时，发完必须放回原样
        restore_window_state(hwnd, prior_state)


def send_image_task(image_bytes: bytes, task: dict) -> tuple[str, str, str]:
    """执行一次发送任务，返回 (status, code, message)。

    status: sent / ready / error；code 为机器可读错误码（成功时为 ok）。
    全程持有 SEND_LOCK，串行化剪贴板与键盘输入，避免并发任务互相串扰。
    """
    with SEND_LOCK:
        receiver_search_key = (
            task.get("receiver_search_key")
            or task.get("receiver_name")
            or task.get("receiver_wechat_id")
            or ""
        )
        auto_send = bool(task.get("auto_send"))
        try:
            status = paste_image_and_optionally_send(image_bytes, receiver_search_key, auto_send)
        except _SendError as exc:
            return "error", exc.code, str(exc)
        if status == "sent":
            return "sent", "ok", f"已发送给：{receiver_search_key}"
        return "ready", "ok", f"已粘贴到微信会话：{receiver_search_key}，请人工确认发送"


def helper_headers() -> dict[str, str]:
    # 未配置 token 时拒绝发起请求，避免使用弱默认值导致任意客户端可触发本机微信发送
    if not WMS_HELPER_TOKEN:
        raise RuntimeError("WECHAT_HELPER_TOKEN 未配置，拒绝以无认证方式调用 WMS 主服务")
    return {"X-Wechat-Helper-Token": WMS_HELPER_TOKEN}


def _wms_origin(url: str):
    """返回 URL 的规范来源；拒绝用户信息和无法验证的地址。"""
    if not isinstance(url, str) or any(ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise ValueError("微信助手拒绝无效的 WMS 地址")
    try:
        parsed = urlsplit(url)
        port = parsed.port
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or port == 0):
            raise ValueError
        host = parsed.hostname
        try:
            host = str(ipaddress.ip_address(host))
        except ValueError:
            pass
        return parsed.scheme, host, port or (80 if parsed.scheme == "http" else 443)
    except ValueError:
        raise ValueError("微信助手拒绝无效的 WMS 地址") from None


def absolute_wms_url(url: str) -> str:
    if not isinstance(url, str) or url.startswith("//"):
        raise ValueError("微信助手拒绝跨源任务地址")
    base_origin = _wms_origin(WMS_BASE_URL)
    if url.startswith("http://") or url.startswith("https://"):
        target = url
    else:
        target = urljoin(WMS_BASE_URL + "/", url.lstrip("/"))
    if _wms_origin(target) != base_origin:
        raise ValueError("微信助手拒绝跨源任务地址")
    return target


class _WmsSession(requests.Session):
    """认证令牌只发往配置的 WMS 来源，包括每一跳重定向。"""

    def send(self, request, **kwargs):
        if _wms_origin(request.url) != _wms_origin(WMS_BASE_URL):
            raise ValueError("微信助手拒绝跨源重定向")
        return super().send(request, **kwargs)


class _WmsReportUncertain(RuntimeError):
    """任务结果回报未确认，停止自动轮询并等待人工核对。"""


def _require_wms_response(response):
    if 300 <= response.status_code < 400:
        raise ValueError("微信助手拒绝未完成的重定向")
    response.raise_for_status()


def _require_wms_report_response(response):
    _require_wms_response(response)
    try:
        payload = response.json()
    except ValueError:
        raise ValueError("微信助手回报响应无效，请人工核对") from None
    if not isinstance(payload, dict) or payload.get("status") != "success":
        raise ValueError("微信助手回报未确认，请人工核对")


def poll_once() -> int:
    with _WmsSession() as session:
        tasks_url = f"{WMS_BASE_URL}/api/wechat_helper/tasks"
        poll_headers = {**helper_headers(), 'X-Wechat-Helper-Protocol': '2'}
        response = session.post(tasks_url, headers=poll_headers, params={"limit": 3}, timeout=20, proxies=_LOOPBACK_NO_PROXY, allow_redirects=False)
        _require_wms_response(response)
        payload = response.json()
        if payload.get("status") != "success":
            raise RuntimeError(payload.get("msg") or "task query failed")
        tasks = payload.get("tasks") or []
        processed = 0
        for task in tasks:
            task_id = task.get("id")
            token = task.get('claim_token')
            if (not isinstance(task_id, int) or isinstance(task_id, bool) or task_id <= 0
                    or not isinstance(token, str) or len(token) != 64
                    or any(ch not in '0123456789abcdef' for ch in token)):
                raise _WmsReportUncertain('任务领取证明无效，请人工核对')
            claim_headers = {**helper_headers(), 'X-Wechat-Task-Claim': token}
            report_url = absolute_wms_url(f"/api/wechat_helper/task/{task_id}/report")
            try:
                image_url = absolute_wms_url(f"/api/wechat_helper/task/{task_id}/image")
                image_response = session.post(image_url, headers=claim_headers, timeout=30, proxies=_LOOPBACK_NO_PROXY, allow_redirects=False)
                _require_wms_response(image_response)
                status, code, message = send_image_task(image_response.content, task)
            except Exception as exc:
                message = f"本机微信助手发送失败：{exc}"
                try:
                    report_response = session.post(report_url, headers=claim_headers, json={"status": "failed", "msg": message}, timeout=20, proxies=_LOOPBACK_NO_PROXY, allow_redirects=False)
                    _require_wms_report_response(report_response)
                except Exception as report_exc:
                    raise _WmsReportUncertain(f"任务 {task_id} 失败状态未确认，请人工核对") from report_exc
                logger.error("[poll] task %s failed: %s", task_id, exc)
                continue
            try:
                report_response = session.post(report_url, headers=claim_headers, json={"status": status, "code": code, "msg": message}, timeout=20, proxies=_LOOPBACK_NO_PROXY, allow_redirects=False)
                _require_wms_report_response(report_response)
            except Exception as exc:
                # 图片可能已发送，回报失败不能改报 failed 或进入下一轮自动重发。
                raise _WmsReportUncertain(f"任务 {task_id} 结果未确认，请人工核对") from exc
            processed += 1
            logger.info("[poll] task %s: %s(%s) %s", task_id, status, code, message)
        return processed


def poll_loop() -> None:
    global POLL_ENABLED
    while True:
        try:
            poll_once()
        except _WmsReportUncertain as exc:
            POLL_ENABLED = False
            logger.error("[poll] %s；已停止自动轮询，请人工核对后再启动", exc)
            return
        except Exception as exc:
            logger.error("[poll] %s", exc)
        time.sleep(POLL_INTERVAL)


def parse_multipart(handler: BaseHTTPRequestHandler) -> tuple[dict[str, str], bytes]:
    """解析 multipart/form-data 请求体。

    原实现依赖 cgi.FieldStorage，但 cgi 模块自 Python 3.13 起被移除。
    这里改用标准库 email 模块构造完整 MIME 消息后遍历 parts，行为与
    FieldStorage 等价：text 字段进入 fields，image 字段读取为 bytes。
    """
    ctype = handler.headers.get("content-type", "")
    if not ctype.startswith("multipart/form-data"):
        raise RuntimeError("Content-Type must be multipart/form-data")
    try:
        content_length = int(handler.headers.get("content-length", "0"))
    except ValueError:
        content_length = 0
    if content_length <= 0:
        raise RuntimeError("Content-Length missing or invalid")
    body = handler.rfile.read(content_length)
    # email 解析器需要完整的 RFC 822 消息（含头部），把 HTTP 头拼到 body 前
    raw = b"Content-Type: " + ctype.encode("ascii") + b"\r\n\r\n" + body
    message = BytesParser(policy=default_email_policy).parsebytes(raw)

    fields: dict[str, str] = {}
    image_bytes = b""
    for part in message.iter_parts():
        if not part.is_multipart():
            name = part.get_param("name", header="content-disposition")
            if not name:
                continue
            payload = part.get_payload(decode=True) or b""
            filename = part.get_filename()
            if filename is not None or name == "image":
                # 文件类型字段
                if name == "image":
                    image_bytes = payload
            else:
                # 普通文本字段，按 utf-8 解码
                try:
                    fields[name] = payload.decode("utf-8")
                except UnicodeDecodeError:
                    fields[name] = payload.decode("utf-8", errors="replace")
    if not image_bytes:
        raise RuntimeError("image file is required")
    return fields, image_bytes


class Handler(BaseHTTPRequestHandler):
    server_version = "WMSWeChatHelper/1.0"

    def _json(self, status_code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _check_auth(self) -> bool:
        """校验请求方是否持有正确的 helper token。

        /send 端点会触发本机微信发送图片，必须与 WMS 主服务→helper 的出站
        请求使用同一 token，避免本机任意进程（包括恶意软件）直接 POST 即可
        借助本助手向任意微信联系人发送图片。token 未配置时一律拒绝。
        """
        if not WMS_HELPER_TOKEN:
            return False
        incoming = self.headers.get("X-Wechat-Helper-Token", "")
        if not incoming:
            return False
        # 使用 hmac.compare_digest 避免时序攻击
        import hmac
        return hmac.compare_digest(incoming, WMS_HELPER_TOKEN)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            # /health 不触发发送，可放行无认证访问以便本地探活
            self._json(200, {
                "status": "ok",
                "wechat_window_found": bool(find_wechat_window()),
                "auto_send_default": False,
                "poll_enabled": POLL_ENABLED,
                "wms_base_url": WMS_BASE_URL,
                "poll_interval": POLL_INTERVAL,
            })
            return
        # 其它 GET 路径要求认证（与 POST /send 一致）
        if not self._check_auth():
            self._json(403, {"status": "error", "msg": "forbidden: missing or invalid X-Wechat-Helper-Token"})
            return
        self._json(404, {"status": "error", "msg": "not found"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/send":
            self._json(404, {"status": "error", "msg": "not found"})
            return
        # /send 会真实触发本机微信发送图片，必须校验 helper token
        if not self._check_auth():
            self._json(403, {"status": "error", "msg": "forbidden: missing or invalid X-Wechat-Helper-Token"})
            return
        try:
            fields, image_bytes = parse_multipart(self)
            task = {
                "receiver_search_key": fields.get("receiver_search_key") or "",
                "receiver_name": fields.get("receiver_name") or "",
                "receiver_wechat_id": fields.get("receiver_wechat_id") or "",
                "auto_send": str(fields.get("auto_send") or "0").lower() in {"1", "true", "yes", "on"},
            }
            status, code, message = send_image_task(image_bytes, task)
            self._json(200, {"status": status, "code": code, "msg": message})
        except Exception as exc:
            logger.warning("微信发送失败（%s），请检查微信窗口和剪贴板状态", type(exc).__name__)
            self._json(500, {"status": "error", "code": "send_failed", "msg": "微信发送失败，请检查微信窗口和剪贴板状态后重试"})

    def log_message(self, fmt: str, *args) -> None:
        sys.stdout.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), fmt % args))
        sys.stdout.flush()


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    if POLL_ENABLED:
        # poll 模式需要主动向 WMS 主服务认证拉取任务，未配置 token 时拒绝启动，
        # 避免使用弱默认 token 导致任意人可触发本机微信发送图片
        if not WMS_HELPER_TOKEN:
            logger.critical("[FATAL] 已启用轮询模式(POLL_ENABLED=1)但未配置 WECHAT_HELPER_TOKEN 环境变量，拒绝启动。")
            logger.critical("        请在启动前设置 WECHAT_HELPER_TOKEN（与 WMS 主服务 instance/wechat_helper_token 文件中的值一致）。")
            sys.exit(1)
        thread = threading.Thread(target=poll_loop, name="wechat-task-poller", daemon=True)
        thread.start()
        logger.info("Polling WMS tasks from %s every %ss", WMS_BASE_URL, POLL_INTERVAL)
    else:
        if not WMS_HELPER_TOKEN:
            logger.warning("[WARNING] 未配置 WECHAT_HELPER_TOKEN，/send 端点将拒绝所有请求。")
            logger.warning("          请设置 WECHAT_HELPER_TOKEN 后重启，或在 WMS 主服务启用轮询模式由其主动推送任务。")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    logger.info("WMS WeChat helper listening on http://%s:%s", HOST, PORT)
    logger.info("Default mode: use already-open WeChat, paste image, and wait for manual confirmation.")
    server.serve_forever()


if __name__ == "__main__":
    main()
