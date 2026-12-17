"""Give Pedalboard's native top-level editor a movable title bar on Windows."""

import ctypes as c
import os
from ctypes import wintypes as w

CAPTION = 0x00C00000
SYSTEM_MENU = 0x00080000
GWL_STYLE = -16
GWL_EXSTYLE = -20


def prepare_desktop():
    """Call in the isolated editor process before a plugin creates any HWND."""
    if os.name == "nt":
        user = c.windll.user32
        per_monitor_v2 = c.c_void_p(-4)
        if hasattr(user, "SetProcessDpiAwarenessContext"):
            user.SetProcessDpiAwarenessContext(per_monitor_v2)
            user.SetThreadDpiAwarenessContext(per_monitor_v2)
        else:
            user.SetProcessDPIAware()


class Monitor(c.Structure):
    _fields_ = [("size", w.DWORD), ("screen", w.RECT), ("work", w.RECT), ("flags", w.DWORD)]


def position(work, left, top, width, height):
    # Even an oversized fixed-size sampler must leave its title bar reachable.
    return (
        max(work.left, min(left, work.right - width)),
        max(work.top, min(top, work.bottom - height)),
    )


def frame(hwnd, title):
    user = c.windll.user32
    user.MonitorFromWindow.restype = w.HANDLE
    hwnd = w.HWND(hwnd)
    monitor = Monitor(size=c.sizeof(Monitor))
    handle = user.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
    if not handle or not user.GetMonitorInfoW(w.HANDLE(handle), c.byref(monitor)):
        return False
    rect, client = w.RECT(), w.RECT()
    if not user.GetWindowRect(hwnd, c.byref(rect)) or not user.GetClientRect(hwnd, c.byref(client)):
        return False
    if client.right < 64 or client.bottom < 48:
        return False
    style = user.GetWindowLongW(hwnd, GWL_STYLE)
    extended = user.GetWindowLongW(hwnd, GWL_EXSTYLE)
    flags = 0x0014  # SWP_NOACTIVATE | SWP_NOZORDER
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if style & CAPTION != CAPTION:
        # Keep the plugin's original client size. Windows scales only the new chrome.
        style |= CAPTION | SYSTEM_MENU
        if hasattr(user, "AdjustWindowRectExForDpi"):
            dpi = user.GetDpiForWindow(hwnd) or 96
            ok = user.AdjustWindowRectExForDpi(c.byref(client), style, False, extended, dpi)
        else:
            ok = user.AdjustWindowRectEx(c.byref(client), style, False, extended)
        if not ok:
            return False
        width, height = client.right - client.left, client.bottom - client.top
        user.SetWindowLongW(hwnd, GWL_STYLE, style)
        flags |= 0x0020  # SWP_FRAMECHANGED
    x, y = position(monitor.work, rect.left, rect.top, width, height)
    user.SetWindowTextW(hwnd, title)
    return bool(user.SetWindowPos(hwnd, None, x, y, width, height, flags))


def show_editor(instance, title, *, on_open=None):
    if os.name != "nt":
        if on_open:
            on_open()
        return instance.show_editor()
    # A thread timer runs inside the native message loop. Only consider this
    # thread's newly created, visible, unowned windows. Leave dialogs alone.
    user = c.windll.user32
    tid = c.windll.kernel32.GetCurrentThreadId()
    enum = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    timer = c.WINFUNCTYPE(None, w.HWND, w.UINT, c.c_size_t, w.DWORD)
    user.SetTimer.restype = c.c_size_t
    user.GetWindow.restype = w.HWND
    previous = set()

    @enum
    def record(hwnd, _):
        if user.IsWindowVisible(w.HWND(hwnd)):
            previous.add(hwnd)
        return True

    user.EnumThreadWindows(tid, record, 0)

    @enum
    def locate(hwnd, _):
        handle = w.HWND(hwnd)
        if hwnd in previous or not user.IsWindowVisible(handle) or user.GetWindow(handle, 4):
            return True
        name = c.create_unicode_buffer(128)
        user.GetClassNameW(handle, name, len(name))
        if name.value in ("#32770", "#32768", "tooltips_class32"):
            return True
        return not frame(hwnd, title)

    @timer
    def tick(_hwnd, _msg, key, _time):
        if not user.EnumThreadWindows(tid, locate, 0):
            user.KillTimer(None, c.c_size_t(key))
            if on_open:
                on_open()

    key = user.SetTimer(None, 0, 100, tick)
    try:
        return instance.show_editor()
    finally:
        if key:
            user.KillTimer(None, c.c_size_t(key))
