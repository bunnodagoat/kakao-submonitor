"""Pure ctypes Win32 helpers for monitors, KakaoTalk windows, capture, clipboard, and reply."""

from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np
from PIL import Image, ImageGrab

# ---------------------------------------------------------------------------
# Basic 64-bit safe types & DLLs
# ---------------------------------------------------------------------------
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
try:
    shcore = ctypes.WinDLL("shcore", use_last_error=True)
except OSError:
    shcore = None

HWND = ctypes.c_void_p
HDC = ctypes.c_void_p
HGDIOBJ = ctypes.c_void_p
HBITMAP = ctypes.c_void_p
HMONITOR = ctypes.c_void_p
HANDLE = ctypes.c_void_p
HGLOBAL = ctypes.c_void_p
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
LRESULT = ctypes.c_ssize_t

# Constants
MONITORINFOF_PRIMARY = 0x00000001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SW_RESTORE = 9
SW_SHOW = 5
SW_SHOWNOACTIVATE = 4
GA_ROOT = 2

WM_NULL = 0x0000
WM_ACTIVATE = 0x0006
WA_INACTIVE = 0
WA_ACTIVE = 1
WM_SETFOCUS = 0x0007
WM_SETTEXT = 0x000C
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_CHAR = 0x0102
WM_COMMAND = 0x0111
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
MK_LBUTTON = 0x0001
WM_PASTE = 0x0302
WM_COPY = 0x0301
EM_SETSEL = 0x00B1
EM_REPLACESEL = 0x00C2
BM_CLICK = 0x00F5
BN_CLICKED = 0

PM_NOREMOVE = 0x0000
ASFW_ANY = 0xFFFFFFFF

VK_BACK = 0x08
VK_RETURN = 0x0D
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_LCONTROL = 0xA2
VK_END = 0x23

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002

# Shift / Alt / Win modifiers that turn injected Ctrl+C into KakaoTalk hotkeys (e.g. Ctrl+Shift+C capture!)
_CONFLICTING_MODIFIER_VKS = (0x10, 0xA0, 0xA1, 0x12, 0xA4, 0xA5, 0x5B, 0x5C)

GW_HWNDPREV = 3
GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_NOACTIVATE = 0x08000000

PW_CLIENTONLY = 0x00000001
PW_RENDERFULLCONTENT = 0x00000002

SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0
BI_RGB = 0

CF_TEXT = 1
CF_BITMAP = 2
CF_OEMTEXT = 7
CF_DIB = 8
CF_UNICODETEXT = 13
CF_HDROP = 15
CF_DIBV5 = 17
GMEM_MOVEABLE = 0x0002
GMEM_INVALID_HANDLE = 0x8000

# GDI handle / synthesized / owner-drawn formats that must NOT be copied with GlobalLock
_NON_HGLOBAL_FORMATS = {2, 3, 9, 14, 0x80, 0x81, 0x82, 0x83, 0x8E}
_HISTORY_CONTROL_FORMAT_NAMES = (
    "ExcludeClipboardContentFromMonitorProcessing",
    "CanIncludeInClipboardHistory",
    "CanUploadToCloudClipboard",
)
_HISTORY_CONTROL_FORMATS: Optional[list[int]] = None

HWND_TOPMOST = ctypes.c_void_p(-1)
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040

DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_ROUND = 2


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("u", _INPUTUNION),
    ]


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hwndActive", HWND),
        ("hwndFocus", HWND),
        ("hwndCapture", HWND),
        ("hwndMenuOwner", HWND),
        ("hwndMoveSize", HWND),
        ("hwndCaret", HWND),
        ("rcCaret", RECT),
    ]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, HMONITOR, HDC, ctypes.POINTER(RECT), LPARAM
)
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, HWND, LPARAM)

# Function signatures (explicit for 64-bit pointer safety)
user32.EnumDisplayMonitors.argtypes = [HDC, ctypes.POINTER(RECT), MONITORENUMPROC, LPARAM]
user32.EnumDisplayMonitors.restype = wintypes.BOOL

user32.GetMonitorInfoW.argtypes = [HMONITOR, ctypes.POINTER(MONITORINFOEXW)]
user32.GetMonitorInfoW.restype = wintypes.BOOL

user32.EnumWindows.argtypes = [WNDENUMPROC, LPARAM]
user32.EnumWindows.restype = wintypes.BOOL

user32.EnumChildWindows.argtypes = [HWND, WNDENUMPROC, LPARAM]
user32.EnumChildWindows.restype = wintypes.BOOL

user32.GetWindowTextLengthW.argtypes = [HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int

user32.GetWindowTextW.argtypes = [HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int

user32.GetClassNameW.argtypes = [HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int

user32.GetWindowThreadProcessId.argtypes = [HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD

user32.GetWindow.argtypes = [HWND, wintypes.UINT]
user32.GetWindow.restype = HWND

user32.GetWindowLongW.argtypes = [HWND, ctypes.c_int]
user32.GetWindowLongW.restype = ctypes.c_long

user32.SetWindowLongW.argtypes = [HWND, ctypes.c_int, ctypes.c_long]
user32.SetWindowLongW.restype = ctypes.c_long

user32.GetWindowRect.argtypes = [HWND, ctypes.POINTER(RECT)]
user32.GetWindowRect.restype = wintypes.BOOL

user32.GetClientRect.argtypes = [HWND, ctypes.POINTER(RECT)]
user32.GetClientRect.restype = wintypes.BOOL

user32.IsWindow.argtypes = [HWND]
user32.IsWindow.restype = wintypes.BOOL

user32.IsWindowVisible.argtypes = [HWND]
user32.IsWindowVisible.restype = wintypes.BOOL

user32.IsIconic.argtypes = [HWND]
user32.IsIconic.restype = wintypes.BOOL

user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = HWND

user32.SetForegroundWindow.argtypes = [HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL

user32.BringWindowToTop.argtypes = [HWND]
user32.BringWindowToTop.restype = wintypes.BOOL

user32.ShowWindow.argtypes = [HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL

user32.SetWindowPos.argtypes = [HWND, HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.SetWindowPos.restype = wintypes.BOOL

user32.GetAncestor.argtypes = [HWND, wintypes.UINT]
user32.GetAncestor.restype = HWND

user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.AttachThreadInput.restype = wintypes.BOOL

user32.GetKeyboardState.argtypes = [ctypes.c_ubyte * 256]
user32.GetKeyboardState.restype = wintypes.BOOL

user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short

user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT

user32.SetKeyboardState.argtypes = [ctypes.c_ubyte * 256]
user32.SetKeyboardState.restype = wintypes.BOOL

user32.SendMessageW.argtypes = [HWND, wintypes.UINT, WPARAM, LPARAM]
user32.SendMessageW.restype = LRESULT

user32.PostMessageW.argtypes = [HWND, wintypes.UINT, WPARAM, LPARAM]
user32.PostMessageW.restype = wintypes.BOOL

user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
user32.PeekMessageW.restype = wintypes.BOOL

user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
user32.AllowSetForegroundWindow.restype = wintypes.BOOL

user32.GetDlgCtrlID.argtypes = [HWND]
user32.GetDlgCtrlID.restype = ctypes.c_int

user32.GetParent.argtypes = [HWND]
user32.GetParent.restype = HWND

user32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(GUITHREADINFO)]
user32.GetGUIThreadInfo.restype = wintypes.BOOL

user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
user32.MapVirtualKeyW.restype = wintypes.UINT

user32.PrintWindow.argtypes = [HWND, HDC, wintypes.UINT]
user32.PrintWindow.restype = wintypes.BOOL

user32.GetWindowDC.argtypes = [HWND]
user32.GetWindowDC.restype = HDC

user32.GetDC.argtypes = [HWND]
user32.GetDC.restype = HDC

user32.ReleaseDC.argtypes = [HWND, HDC]
user32.ReleaseDC.restype = ctypes.c_int

user32.OpenClipboard.argtypes = [HWND]
user32.OpenClipboard.restype = wintypes.BOOL

user32.CloseClipboard.argtypes = []
user32.CloseClipboard.restype = wintypes.BOOL

user32.EmptyClipboard.argtypes = []
user32.EmptyClipboard.restype = wintypes.BOOL

user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.GetClipboardData.restype = HANDLE

user32.SetClipboardData.argtypes = [wintypes.UINT, HANDLE]
user32.SetClipboardData.restype = HANDLE

user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
user32.IsClipboardFormatAvailable.restype = wintypes.BOOL

user32.EnumClipboardFormats.argtypes = [wintypes.UINT]
user32.EnumClipboardFormats.restype = wintypes.UINT

user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
user32.RegisterClipboardFormatW.restype = wintypes.UINT

user32.GetClipboardFormatNameW.argtypes = [wintypes.UINT, wintypes.LPWSTR, ctypes.c_int]
user32.GetClipboardFormatNameW.restype = ctypes.c_int

user32.SetFocus.argtypes = [HWND]
user32.SetFocus.restype = HWND

user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL

kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = HANDLE

kernel32.CloseHandle.argtypes = [HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL

kernel32.QueryFullProcessImageNameW.argtypes = [HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wintypes.DWORD

kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = HGLOBAL

kernel32.GlobalLock.argtypes = [HGLOBAL]
kernel32.GlobalLock.restype = ctypes.c_void_p

kernel32.GlobalUnlock.argtypes = [HGLOBAL]
kernel32.GlobalUnlock.restype = wintypes.BOOL

kernel32.GlobalFree.argtypes = [HGLOBAL]
kernel32.GlobalFree.restype = HGLOBAL

kernel32.GlobalSize.argtypes = [HGLOBAL]
kernel32.GlobalSize.restype = ctypes.c_size_t

kernel32.GlobalFlags.argtypes = [HGLOBAL]
kernel32.GlobalFlags.restype = wintypes.UINT

kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = HANDLE

kernel32.GetLastError.argtypes = []
kernel32.GetLastError.restype = wintypes.DWORD

gdi32.CreateCompatibleDC.argtypes = [HDC]
gdi32.CreateCompatibleDC.restype = HDC

gdi32.CreateCompatibleBitmap.argtypes = [HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = HBITMAP

gdi32.SelectObject.argtypes = [HDC, HGDIOBJ]
gdi32.SelectObject.restype = HGDIOBJ

gdi32.DeleteObject.argtypes = [HGDIOBJ]
gdi32.DeleteObject.restype = wintypes.BOOL

gdi32.DeleteDC.argtypes = [HDC]
gdi32.DeleteDC.restype = wintypes.BOOL

gdi32.GetDIBits.argtypes = [
    HDC, HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
    ctypes.POINTER(BITMAPINFO), wintypes.UINT,
]
gdi32.GetDIBits.restype = ctypes.c_int

dwmapi.DwmSetWindowAttribute.argtypes = [HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long


# ---------------------------------------------------------------------------
# DPI Awareness & Single Instance
# ---------------------------------------------------------------------------
def enable_per_monitor_dpi_awareness() -> None:
    """Enable Per-Monitor DPI Awareness V2 before creating any Tk windows."""
    try:
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except (OSError, AttributeError):
        pass
    if shcore is not None:
        try:
            shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
            shcore.SetProcessDpiAwareness.restype = ctypes.c_long
            shcore.SetProcessDpiAwareness(2)
            return
        except (OSError, AttributeError):
            pass
    try:
        user32.SetProcessDPIAware()
    except (OSError, AttributeError):
        pass


_MUTEX_HANDLE = None


def acquire_single_instance_mutex(name: str = "Local\\KakaoSubMonitor_SingleInstance") -> bool:
    """Return True if this process owns the mutex, False if another instance is running."""
    global _MUTEX_HANDLE
    ERROR_ALREADY_EXISTS = 183
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        return True
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return False
    _MUTEX_HANDLE = handle
    return True


# ---------------------------------------------------------------------------
# Monitors
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class MonitorInfo:
    device: str
    left: int
    top: int
    right: int
    bottom: int
    work_left: int
    work_top: int
    work_right: int
    work_bottom: int
    is_primary: bool

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top

    @property
    def work_width(self) -> int:
        return self.work_right - self.work_left

    @property
    def work_height(self) -> int:
        return self.work_bottom - self.work_top

    @property
    def label(self) -> str:
        role = "주 모니터" if self.is_primary else "서브 모니터"
        short_dev = self.device.replace("\\\\.\\", "")
        return f"{short_dev} - {self.width}x{self.height} ({role})"


def enumerate_monitors() -> list[MonitorInfo]:
    monitors: list[MonitorInfo] = []

    def _cb(hmon: int, hdc: int, lprect: object, lparam: int) -> bool:
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            monitors.append(
                MonitorInfo(
                    device=info.szDevice,
                    left=int(info.rcMonitor.left),
                    top=int(info.rcMonitor.top),
                    right=int(info.rcMonitor.right),
                    bottom=int(info.rcMonitor.bottom),
                    work_left=int(info.rcWork.left),
                    work_top=int(info.rcWork.top),
                    work_right=int(info.rcWork.right),
                    work_bottom=int(info.rcWork.bottom),
                    is_primary=bool(info.dwFlags & MONITORINFOF_PRIMARY),
                )
            )
        return True

    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(_cb), 0)
    # Sort so secondary monitors appear first in natural order
    monitors.sort(key=lambda m: (m.is_primary, m.left, m.top))
    return monitors


def select_target_monitor(
    monitors: list[MonitorInfo], preferred_device: str = ""
) -> MonitorInfo:
    if not monitors:
        return MonitorInfo(
            device="\\\\.\\DISPLAY_FALLBACK",
            left=0, top=0, right=1920, bottom=1080,
            work_left=0, work_top=0, work_right=1920, work_bottom=1040,
            is_primary=True,
        )
    if preferred_device:
        for m in monitors:
            if m.device.lower() == preferred_device.lower():
                return m
    for m in monitors:
        if not m.is_primary:
            return m
    return monitors[0]


# ---------------------------------------------------------------------------
# Window helpers & KakaoTalk inspection
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    class_name: str
    left: int
    top: int
    right: int
    bottom: int
    is_visible: bool
    is_minimized: bool
    has_chat_list: bool
    has_richedit: bool
    list_hwnd: int = 0
    edit_hwnd: int = 0

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)


def get_window_text(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def get_class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def get_window_rect(hwnd: int) -> tuple[int, int, int, int]:
    r = RECT()
    if user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return int(r.left), int(r.top), int(r.right), int(r.bottom)
    return (0, 0, 0, 0)


def get_foreground_hwnd() -> int:
    return int(user32.GetForegroundWindow() or 0)


def is_window_valid(hwnd: int) -> bool:
    return bool(hwnd and user32.IsWindow(hwnd))


def is_window_minimized(hwnd: int) -> bool:
    return bool(hwnd and is_window_valid(hwnd) and user32.IsIconic(hwnd))


def _get_process_basename(pid: int) -> str:
    if not pid:
        return ""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            path = buf.value
            sep = max(path.rfind("\\"), path.rfind("/"))
            return path[sep + 1:] if sep >= 0 else path
        return ""
    finally:
        kernel32.CloseHandle(handle)


def _find_kakao_children(parent_hwnd: int) -> tuple[int, int]:
    """Return (list_hwnd, edit_hwnd) inside a KakaoTalk window, choosing the bottom-most message input."""
    list_hwnd = 0
    edit_candidates: list[int] = []

    def _cb(hwnd: int, lparam: int) -> bool:
        nonlocal list_hwnd
        cls = get_class_name(hwnd)
        if cls == "EVA_VH_ListControl_Dblclk" and not list_hwnd:
            list_hwnd = int(hwnd)
        elif cls.upper() in ("RICHEDIT50W", "RICHEDIT20W"):
            edit_candidates.append(int(hwnd))
        return True

    user32.EnumChildWindows(parent_hwnd, WNDENUMPROC(_cb), 0)
    if not edit_candidates:
        return list_hwnd, 0

    visible_edits = [h for h in edit_candidates if user32.IsWindowVisible(h)]
    pool = visible_edits if visible_edits else edit_candidates
    # Choose the bottom-most RICHEDIT (actual message input, not top search bar)
    pool.sort(key=lambda h: get_window_rect(h)[3], reverse=True)
    return list_hwnd, pool[0]


def list_kakao_windows(include_hidden: bool = False) -> list[WindowInfo]:
    results: list[WindowInfo] = []
    pid_cache: dict[int, str] = {}

    def _cb(hwnd: int, lparam: int) -> bool:
        visible = bool(user32.IsWindowVisible(hwnd))
        if not visible and not include_hidden:
            return True
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        pid_val = int(pid.value)
        if pid_val not in pid_cache:
            pid_cache[pid_val] = _get_process_basename(pid_val).lower()
        if pid_cache[pid_val] != "kakaotalk.exe":
            return True

        cls = get_class_name(hwnd)
        title = get_window_text(hwnd)
        left, top, right, bottom = get_window_rect(hwnd)
        minimized = bool(user32.IsIconic(hwnd))
        list_hwnd, edit_hwnd = _find_kakao_children(hwnd)
        results.append(
            WindowInfo(
                hwnd=int(hwnd),
                title=title,
                class_name=cls,
                left=left,
                top=top,
                right=right,
                bottom=bottom,
                is_visible=visible,
                is_minimized=minimized,
                has_chat_list=bool(list_hwnd),
                has_richedit=bool(edit_hwnd),
                list_hwnd=list_hwnd,
                edit_hwnd=edit_hwnd,
            )
        )
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return results


def _is_main_kakao_title(title: str) -> bool:
    t = title.strip().lower()
    return t in ("카카오톡", "kakaotalk")


def is_chatroom_window(win: WindowInfo) -> bool:
    title = win.title.strip()
    if not title or _is_main_kakao_title(title):
        return False
    if win.has_richedit:
        return True
    if win.class_name == "#32770" and win.has_chat_list:
        return True
    return False


def list_open_kakao_chatrooms() -> list[WindowInfo]:
    rooms = [w for w in list_kakao_windows(include_hidden=False) if is_chatroom_window(w)]
    rooms.sort(key=lambda w: w.title.lower())
    return rooms


def find_kakao_chatroom(target_name: str) -> tuple[int, int, int]:
    """Return (chat_hwnd, list_hwnd, edit_hwnd) matching target_name, or (0, 0, 0)."""
    target = (target_name or "").strip()
    if not target:
        return (0, 0, 0)
    rooms = list_open_kakao_chatrooms()
    target_lower = target.lower()

    # Exact match first
    for r in rooms:
        if r.title.strip().lower() == target_lower:
            return (r.hwnd, r.list_hwnd, r.edit_hwnd)

    # Whitespace-insensitive match
    target_compact = "".join(target_lower.split())
    for r in rooms:
        if "".join(r.title.strip().lower().split()) == target_compact:
            return (r.hwnd, r.list_hwnd, r.edit_hwnd)

    # Substring match fallback
    for r in rooms:
        if target_lower in r.title.strip().lower():
            return (r.hwnd, r.list_hwnd, r.edit_hwnd)

    return (0, 0, 0)


def find_kakao_popups() -> list[WindowInfo]:
    """Find visible KakaoTalk toast/popup notification windows."""
    popups: list[WindowInfo] = []
    for w in list_kakao_windows(include_hidden=False):
        if is_chatroom_window(w):
            continue
        if _is_main_kakao_title(w.title):
            continue
        if w.is_minimized or w.has_richedit:
            continue
        if not w.class_name.startswith("EVA_Window"):
            continue
        if not (180 <= w.width <= 900 and 55 <= w.height <= 280):
            continue
        ratio = w.width / max(1, w.height)
        if not (1.8 <= ratio <= 6.5):
            continue
        popups.append(w)
    return popups


def find_main_kakao_window() -> int:
    for w in list_kakao_windows(include_hidden=True):
        if _is_main_kakao_title(w.title) and w.class_name.startswith("EVA_Window"):
            return w.hwnd
    return 0


# ---------------------------------------------------------------------------
# Window capture
# ---------------------------------------------------------------------------
def _is_image_uniform_or_black(img: Image.Image) -> bool:
    arr = np.asarray(img)
    if arr.size == 0:
        return True
    if arr.max() < 6:
        return True
    if float(arr.std()) < 0.8:
        return True
    return False


def _print_window_to_image(hwnd: int, flags: int) -> Optional[Image.Image]:
    left, top, right, bottom = get_window_rect(hwnd)
    width = right - left
    height = bottom - top
    if width <= 4 or height <= 4:
        return None

    hwnd_dc = None
    mem_dc = None
    bitmap = None
    old_obj = None
    try:
        hwnd_dc = user32.GetWindowDC(hwnd)
        if not hwnd_dc:
            return None
        mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
        if not mem_dc:
            return None
        bitmap = gdi32.CreateCompatibleBitmap(hwnd_dc, width, height)
        if not bitmap:
            return None
        old_obj = gdi32.SelectObject(mem_dc, bitmap)

        ok = user32.PrintWindow(hwnd, mem_dc, flags)
        if not ok:
            return None

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        buf_size = width * height * 4
        buf = (ctypes.c_ubyte * buf_size)()
        lines = gdi32.GetDIBits(mem_dc, bitmap, 0, height, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
        if lines <= 0:
            return None

        arr = np.frombuffer(buf, dtype=np.uint8).reshape((height, width, 4))
        rgb = arr[:, :, [2, 1, 0]].copy()  # BGRX -> RGB
        return Image.fromarray(rgb, mode="RGB")
    except Exception:
        return None
    finally:
        if mem_dc and old_obj:
            gdi32.SelectObject(mem_dc, old_obj)
        if bitmap:
            gdi32.DeleteObject(bitmap)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        if hwnd_dc:
            user32.ReleaseDC(hwnd, hwnd_dc)


def capture_window_image(hwnd: int, allow_screen_fallback: bool = False) -> Optional[Image.Image]:
    if not is_window_valid(hwnd):
        return None
    if user32.IsIconic(hwnd):
        return None

    img = _print_window_to_image(hwnd, PW_RENDERFULLCONTENT)
    if img is None or _is_image_uniform_or_black(img):
        img2 = _print_window_to_image(hwnd, PW_CLIENTONLY)
        if img2 is not None and not _is_image_uniform_or_black(img2):
            return img2
        if allow_screen_fallback:
            left, top, right, bottom = get_window_rect(hwnd)
            if right - left > 4 and bottom - top > 4:
                try:
                    return ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True).convert("RGB")
                except Exception:
                    pass
    return img


# ---------------------------------------------------------------------------
# Clipboard (retry-safe Win32 Unicode)
# ---------------------------------------------------------------------------
def clipboard_has_non_text_data() -> bool:
    """Return True if clipboard currently holds an image/file without Unicode text."""
    for _ in range(3):
        if user32.OpenClipboard(None):
            try:
                if user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
                    return False
                return bool(
                    user32.IsClipboardFormatAvailable(CF_BITMAP)
                    or user32.IsClipboardFormatAvailable(CF_DIB)
                    or user32.IsClipboardFormatAvailable(CF_HDROP)
                )
            finally:
                user32.CloseClipboard()
        time.sleep(0.02)
    return False


def get_clipboard_text() -> Optional[str]:
    for _ in range(3):
        if user32.OpenClipboard(None):
            try:
                if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
                    return None
                handle = user32.GetClipboardData(CF_UNICODETEXT)
                if not handle:
                    return None
                ptr = kernel32.GlobalLock(handle)
                if not ptr:
                    return None
                try:
                    return ctypes.wstring_at(ptr)
                finally:
                    kernel32.GlobalUnlock(handle)
            finally:
                user32.CloseClipboard()
        time.sleep(0.02)
    return None


def _get_history_control_formats() -> list[int]:
    """Register Windows 10/11 clipboard history exclusion formats once."""
    global _HISTORY_CONTROL_FORMATS
    if _HISTORY_CONTROL_FORMATS is None:
        fmts: list[int] = []
        for name in _HISTORY_CONTROL_FORMAT_NAMES:
            fid = int(user32.RegisterClipboardFormatW(name) or 0)
            if fid:
                fmts.append(fid)
        _HISTORY_CONTROL_FORMATS = fmts
    return _HISTORY_CONTROL_FORMATS


def _set_clipboard_private_flags_locked() -> None:
    """Exclude current clipboard update from Win+V clipboard history and cloud sync."""
    zero_dword = (ctypes.c_ubyte * 4)(0, 0, 0, 0)
    for fid in _get_history_control_formats():
        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, 4)
        if not hmem:
            continue
        ptr = kernel32.GlobalLock(hmem)
        if not ptr:
            kernel32.GlobalFree(hmem)
            continue
        ctypes.memmove(ptr, zero_dword, 4)
        kernel32.GlobalUnlock(hmem)
        if not user32.SetClipboardData(fid, hmem):
            kernel32.GlobalFree(hmem)


def backup_clipboard_snapshot(
    max_bytes_per_format: int = 32 * 1024 * 1024,
) -> Optional[list[tuple[int, bytes]]]:
    """Backup all safe clipboard formats (text, DIB images, PNG, HTML, files/HDROP).

    Returns a list of (format_id, raw_bytes) (empty if clipboard is empty),
    or None if the clipboard could not be opened.
    """
    ctrl_set = set(_get_history_control_formats())
    for _ in range(3):
        if user32.OpenClipboard(None):
            try:
                snapshot: list[tuple[int, bytes]] = []
                fmt = user32.EnumClipboardFormats(0)
                while fmt:
                    fmt_id = int(fmt)
                    if (
                        fmt_id not in _NON_HGLOBAL_FORMATS
                        and fmt_id not in ctrl_set
                        and not (0x0200 <= fmt_id <= 0x03FF)
                    ):
                        handle = user32.GetClipboardData(fmt_id)
                        if handle:
                            flags = kernel32.GlobalFlags(handle)
                            if flags != GMEM_INVALID_HANDLE:
                                size = int(kernel32.GlobalSize(handle))
                                if 0 < size <= max_bytes_per_format:
                                    ptr = kernel32.GlobalLock(handle)
                                    if ptr:
                                        try:
                                            raw = ctypes.string_at(ptr, size)
                                            snapshot.append((fmt_id, raw))
                                        finally:
                                            kernel32.GlobalUnlock(handle)
                    fmt = user32.EnumClipboardFormats(fmt)
                return snapshot
            finally:
                user32.CloseClipboard()
        time.sleep(0.02)
    return None


def restore_clipboard_snapshot(snapshot: Optional[list[tuple[int, bytes]]]) -> bool:
    """Restore a clipboard snapshot captured by backup_clipboard_snapshot()."""
    if snapshot is None:
        return False
    for _ in range(3):
        if user32.OpenClipboard(None):
            try:
                user32.EmptyClipboard()
                for fmt_id, raw in snapshot:
                    if not raw:
                        continue
                    hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(raw))
                    if not hmem:
                        continue
                    ptr = kernel32.GlobalLock(hmem)
                    if not ptr:
                        kernel32.GlobalFree(hmem)
                        continue
                    ctypes.memmove(ptr, raw, len(raw))
                    kernel32.GlobalUnlock(hmem)
                    if not user32.SetClipboardData(fmt_id, hmem):
                        kernel32.GlobalFree(hmem)
                _set_clipboard_private_flags_locked()
                return True
            finally:
                user32.CloseClipboard()
        time.sleep(0.02)
    return False


def set_clipboard_text(text: str, private: bool = False) -> bool:
    data = (text + "\x00").encode("utf-16-le")
    for _ in range(3):
        if user32.OpenClipboard(None):
            try:
                user32.EmptyClipboard()
                hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
                if not hmem:
                    return False
                ptr = kernel32.GlobalLock(hmem)
                if not ptr:
                    kernel32.GlobalFree(hmem)
                    return False
                ctypes.memmove(ptr, data, len(data))
                kernel32.GlobalUnlock(hmem)
                if not user32.SetClipboardData(CF_UNICODETEXT, hmem):
                    kernel32.GlobalFree(hmem)
                    return False
                if private:
                    _set_clipboard_private_flags_locked()
                return True
            finally:
                user32.CloseClipboard()
        time.sleep(0.02)
    return False


# ---------------------------------------------------------------------------
# Window activation, Reply sender, and optional Copy reader
# ---------------------------------------------------------------------------
def allow_set_foreground() -> None:
    """Allow worker threads/processes to transfer foreground focus (call from UI thread)."""
    try:
        user32.AllowSetForegroundWindow(ASFW_ANY)
    except Exception:
        pass


def _send_alt_tap() -> None:
    """Tap VK_MENU briefly via SendInput to release Windows' foreground lock."""
    scan = int(user32.MapVirtualKeyW(VK_MENU, 0))
    dn = INPUT(type=INPUT_KEYBOARD)
    dn.u.ki = KEYBDINPUT(wVk=VK_MENU, wScan=scan, dwFlags=0, time=0, dwExtraInfo=0)
    up = INPUT(type=INPUT_KEYBOARD)
    up.u.ki = KEYBDINPUT(wVk=VK_MENU, wScan=scan, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
    user32.SendInput(1, ctypes.byref(dn), ctypes.sizeof(INPUT))
    user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(INPUT))


def _force_foreground(hwnd: int, focus_child_hwnd: int = 0) -> bool:
    if not is_window_valid(hwnd):
        return False
    # Ensure calling worker thread has a Win32 message queue before AttachThreadInput
    dummy_msg = wintypes.MSG()
    user32.PeekMessageW(ctypes.byref(dummy_msg), None, 0, 0, PM_NOREMOVE)
    allow_set_foreground()

    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    else:
        user32.ShowWindow(hwnd, SW_SHOW)

    fg = user32.GetForegroundWindow()
    if fg == hwnd and not focus_child_hwnd:
        return True

    cur_tid = kernel32.GetCurrentThreadId()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    tgt_tid = user32.GetWindowThreadProcessId(hwnd, None)

    attached_fg = False
    attached_tgt = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        if tgt_tid and tgt_tid != cur_tid:
            attached_tgt = bool(user32.AttachThreadInput(cur_tid, tgt_tid, True))
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        if get_foreground_hwnd() != hwnd:
            _send_alt_tap()
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        if focus_child_hwnd and is_window_valid(focus_child_hwnd):
            user32.SetFocus(focus_child_hwnd)
        return bool(get_foreground_hwnd() == hwnd)
    finally:
        if attached_fg:
            user32.AttachThreadInput(cur_tid, fg_tid, False)
        if attached_tgt:
            user32.AttachThreadInput(cur_tid, tgt_tid, False)


def focus_kakao_chatroom(target_name: str) -> tuple[bool, str]:
    chat_hwnd, _, edit_hwnd = find_kakao_chatroom(target_name)
    if chat_hwnd:
        _force_foreground(chat_hwnd, focus_child_hwnd=edit_hwnd)
        if edit_hwnd:
            user32.PostMessageW(edit_hwnd, EM_SETSEL, -1, -1)
        return (True, "채팅방을 열었어요.")

    main_hwnd = find_main_kakao_window()
    if main_hwnd:
        _force_foreground(main_hwnd)
        return (False, f"'{target_name}' 채팅방이 따로 열려있지 않아 카카오톡 메인 창을 열었어요.")
    return (False, "실행 중인 카카오톡 창을 찾지 못했어요.")


def _post_enter(edit_hwnd: int) -> None:
    """Post VK_RETURN keydown + 50ms gap + keyup with scan code to RICHEDIT50W."""
    scan = user32.MapVirtualKeyW(VK_RETURN, 0)
    lparam_down = (scan << 16) | 1 if scan else 0x001C0001
    lparam_up = lparam_down | 0xC0000000
    user32.PostMessageW(edit_hwnd, WM_KEYDOWN, VK_RETURN, lparam_down)
    time.sleep(0.05)
    user32.PostMessageW(edit_hwnd, WM_KEYUP, VK_RETURN, lparam_up)


def _get_edit_text_length(edit_hwnd: int) -> int:
    """Cross-process safe text length check (GetWindowTextLengthW always returns 0 across processes!)."""
    if not edit_hwnd:
        return 0
    return int(user32.SendMessageW(edit_hwnd, WM_GETTEXTLENGTH, 0, 0))


def _get_control_text(hwnd: int) -> str:
    """Cross-process safe child control text read using WM_GETTEXTLENGTH + WM_GETTEXT."""
    length = _get_edit_text_length(hwnd)
    if length <= 0:
        return ""
    buf_len = min(length + 2, 4096)
    buf = ctypes.create_unicode_buffer(buf_len)
    user32.SendMessageW(hwnd, WM_GETTEXT, buf_len, ctypes.addressof(buf))
    return buf.value


def _get_edit_text(edit_hwnd: int) -> str:
    """Cross-process safe text read using WM_GETTEXT."""
    return _get_control_text(edit_hwnd)


def _edit_contains_msg(edit_hwnd: int, msg: str) -> bool:
    needle = (msg or "").strip()
    if not needle:
        return False
    return needle in _get_edit_text(edit_hwnd)


def _is_edit_cleared(edit_hwnd: int, sent_msg: str = "") -> bool:
    txt = _get_edit_text(edit_hwnd).strip()
    if not txt or txt == "메시지 입력":
        return True
    needle = (sent_msg or "").strip()
    if needle and needle not in txt:
        return True
    return False


def _wait_edit_cleared(edit_hwnd: int, sent_msg: str = "", timeout: float = 0.30) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _is_edit_cleared(edit_hwnd, sent_msg):
            return True
        time.sleep(0.03)
    return _is_edit_cleared(edit_hwnd, sent_msg)


def _get_thread_focus_hwnd(hwnd: int) -> int:
    """Return the child HWND currently holding keyboard focus in hwnd's thread."""
    if not is_window_valid(hwnd):
        return 0
    tgt_tid = user32.GetWindowThreadProcessId(hwnd, None)
    if not tgt_tid:
        return 0
    gui = GUITHREADINFO()
    gui.cbSize = ctypes.sizeof(GUITHREADINFO)
    if user32.GetGUIThreadInfo(tgt_tid, ctypes.byref(gui)):
        return int(gui.hwndFocus or 0)
    return 0


def _focus_child_window(chat_hwnd: int, child_hwnd: int) -> bool:
    """Explicitly set keyboard focus to child_hwnd inside chat_hwnd's thread and verify."""
    if not is_window_valid(chat_hwnd) or not is_window_valid(child_hwnd):
        return False
    dummy_msg = wintypes.MSG()
    user32.PeekMessageW(ctypes.byref(dummy_msg), None, 0, 0, PM_NOREMOVE)
    cur_tid = kernel32.GetCurrentThreadId()
    tgt_tid = user32.GetWindowThreadProcessId(chat_hwnd, None)
    attached = False
    try:
        if tgt_tid and tgt_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(cur_tid, tgt_tid, True))
        user32.SetFocus(child_hwnd)
        return bool(_get_thread_focus_hwnd(chat_hwnd) == child_hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(cur_tid, tgt_tid, False)


def _send_hardware_enter() -> int:
    """Send a real OS VK_RETURN keystroke via SendInput and return accepted event count."""
    scan = int(user32.MapVirtualKeyW(VK_RETURN, 0))
    inp_down = INPUT()
    inp_down.type = INPUT_KEYBOARD
    inp_down.u.ki = KEYBDINPUT(wVk=VK_RETURN, wScan=scan, dwFlags=0, time=0, dwExtraInfo=0)
    inp_up = INPUT()
    inp_up.type = INPUT_KEYBOARD
    inp_up.u.ki = KEYBDINPUT(wVk=VK_RETURN, wScan=scan, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
    c1 = int(user32.SendInput(1, ctypes.byref(inp_down), ctypes.sizeof(INPUT)))
    time.sleep(0.03)
    c2 = int(user32.SendInput(1, ctypes.byref(inp_up), ctypes.sizeof(INPUT)))
    return c1 + c2


def _send_hardware_ctrl_v() -> int:
    """Send a real OS Ctrl+V keystroke via SendInput and return accepted event count."""
    scan_ctrl = int(user32.MapVirtualKeyW(VK_CONTROL, 0))
    scan_v = int(user32.MapVirtualKeyW(ord("V"), 0))
    c_dn = INPUT(type=INPUT_KEYBOARD)
    c_dn.u.ki = KEYBDINPUT(wVk=VK_CONTROL, wScan=scan_ctrl, dwFlags=0, time=0, dwExtraInfo=0)
    v_dn = INPUT(type=INPUT_KEYBOARD)
    v_dn.u.ki = KEYBDINPUT(wVk=ord("V"), wScan=scan_v, dwFlags=0, time=0, dwExtraInfo=0)
    v_up = INPUT(type=INPUT_KEYBOARD)
    v_up.u.ki = KEYBDINPUT(wVk=ord("V"), wScan=scan_v, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
    c_up = INPUT(type=INPUT_KEYBOARD)
    c_up.u.ki = KEYBDINPUT(wVk=VK_CONTROL, wScan=scan_ctrl, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
    n = int(user32.SendInput(1, ctypes.byref(c_dn), ctypes.sizeof(INPUT)))
    n += int(user32.SendInput(1, ctypes.byref(v_dn), ctypes.sizeof(INPUT)))
    time.sleep(0.02)
    n += int(user32.SendInput(1, ctypes.byref(v_up), ctypes.sizeof(INPUT)))
    n += int(user32.SendInput(1, ctypes.byref(c_up), ctypes.sizeof(INPUT)))
    return n


def _send_hardware_ctrl_enter() -> int:
    """Send a real OS Ctrl+Enter keystroke via SendInput (for rooms using Ctrl+Enter send mode)."""
    scan_ctrl = int(user32.MapVirtualKeyW(VK_CONTROL, 0))
    scan_ret = int(user32.MapVirtualKeyW(VK_RETURN, 0))
    c_dn = INPUT(type=INPUT_KEYBOARD)
    c_dn.u.ki = KEYBDINPUT(wVk=VK_CONTROL, wScan=scan_ctrl, dwFlags=0, time=0, dwExtraInfo=0)
    r_dn = INPUT(type=INPUT_KEYBOARD)
    r_dn.u.ki = KEYBDINPUT(wVk=VK_RETURN, wScan=scan_ret, dwFlags=0, time=0, dwExtraInfo=0)
    r_up = INPUT(type=INPUT_KEYBOARD)
    r_up.u.ki = KEYBDINPUT(wVk=VK_RETURN, wScan=scan_ret, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
    c_up = INPUT(type=INPUT_KEYBOARD)
    c_up.u.ki = KEYBDINPUT(wVk=VK_CONTROL, wScan=scan_ctrl, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
    n = int(user32.SendInput(1, ctypes.byref(c_dn), ctypes.sizeof(INPUT)))
    n += int(user32.SendInput(1, ctypes.byref(r_dn), ctypes.sizeof(INPUT)))
    time.sleep(0.02)
    n += int(user32.SendInput(1, ctypes.byref(r_up), ctypes.sizeof(INPUT)))
    n += int(user32.SendInput(1, ctypes.byref(c_up), ctypes.sizeof(INPUT)))
    return n


def _click_control_center(hwnd: int) -> None:
    """Click the center of a control (used only in Stage 4 after chat_hwnd is foregrounded)."""
    r = RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(r)):
        return
    cx = max(2, (r.right - r.left) // 2)
    cy = max(2, (r.bottom - r.top) // 2)
    lp = (cy << 16) | (cx & 0xFFFF)
    user32.PostMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lp)
    time.sleep(0.02)
    user32.PostMessageW(hwnd, WM_LBUTTONUP, 0, lp)


def list_window_children(parent_hwnd: int) -> list[tuple[int, str, str, tuple[int, int, int, int], bool]]:
    """Return child windows as (hwnd, class_name, text, rect, is_visible) for Diagnostics."""
    children: list[tuple[int, str, str, tuple[int, int, int, int], bool]] = []

    def _cb(hwnd: int, lparam: int) -> bool:
        children.append(
            (
                int(hwnd),
                get_class_name(hwnd),
                _get_control_text(hwnd),
                get_window_rect(hwnd),
                bool(user32.IsWindowVisible(hwnd)),
            )
        )
        return True

    user32.EnumChildWindows(parent_hwnd, WNDENUMPROC(_cb), 0)
    return children


def _find_send_button(chat_hwnd: int, edit_hwnd: int = 0) -> int:
    """Locate a visible child button literally titled '전송' or 'Send' (never guess random controls)."""
    found = 0

    def _cb(hwnd: int, lparam: int) -> bool:
        nonlocal found
        if not user32.IsWindowVisible(hwnd):
            return True
        txt = _get_control_text(hwnd).strip().lower()
        if txt in ("전송", "send"):
            found = int(hwnd)
            return False
        return True

    user32.EnumChildWindows(chat_hwnd, WNDENUMPROC(_cb), 0)
    return found


# Shared lock so background copy-polling never collides with send_reply_to_chatroom on clipboard/focus
_KAKAO_IO_LOCK = threading.Lock()


def send_reply_to_chatroom(target_name: str, text: str) -> tuple[bool, str]:
    msg = (text or "").strip()
    if not msg:
        return (False, "보낼 내용을 입력해 주세요.")

    chat_hwnd, _, edit_hwnd = find_kakao_chatroom(target_name)
    if not chat_hwnd or not edit_hwnd:
        return (False, "카카오톡에서 해당 채팅방이 열려있지 않아요. '카톡 열기'로 먼저 열어주세요.")

    with _KAKAO_IO_LOCK:
        return _send_reply_to_chatroom_locked(chat_hwnd, edit_hwnd, msg)


def _send_reply_to_chatroom_locked(chat_hwnd: int, edit_hwnd: int, msg: str) -> tuple[bool, str]:

    prev_fg = get_foreground_hwnd()
    anchor_above = _find_non_topmost_window_above(chat_hwnd)
    snapshot = backup_clipboard_snapshot()

    try:
        # Always stage msg on clipboard (private) for fast WM_PASTE and Stage 4 Ctrl+V fallback
        clip_ok = set_clipboard_text(msg, private=True)

        # Step 1: Background insert verified via real WM_GETTEXT content check
        inserted = False
        if clip_ok:
            user32.SendMessageW(edit_hwnd, EM_SETSEL, 0, -1)
            user32.SendMessageW(edit_hwnd, WM_PASTE, 0, 0)
            time.sleep(0.05)
            inserted = _edit_contains_msg(edit_hwnd, msg)

        if not inserted and clip_ok and not is_conflicting_modifier_held():
            _post_key_ex(edit_hwnd, ord("V"), [VK_CONTROL])
            time.sleep(0.06)
            inserted = _edit_contains_msg(edit_hwnd, msg)

        if not inserted:
            buf = ctypes.create_unicode_buffer(msg)
            user32.SendMessageW(edit_hwnd, WM_SETTEXT, 0, ctypes.addressof(buf))
            user32.PostMessageW(edit_hwnd, WM_CHAR, ord(" "), 0)
            time.sleep(0.02)
            user32.PostMessageW(edit_hwnd, WM_KEYDOWN, VK_BACK, 0)
            user32.PostMessageW(edit_hwnd, WM_KEYUP, VK_BACK, 0)
            time.sleep(0.04)
            inserted = _edit_contains_msg(edit_hwnd, msg)

        send_btn = 0
        # Step 2: Silent background Send cascade (only if background insert actually put msg in edit_hwnd)
        if inserted:
            # Stage 1: Silent background VK_RETURN with proper scan code and 50ms gap
            _post_enter(edit_hwnd)
            if _wait_edit_cleared(edit_hwnd, msg, timeout=0.22):
                return (True, "전송 완료 ✓")

            # Stage 2: Silent background focus notify + clean keyboard state VK_RETURN
            # (Do NOT send WM_CHAR('\r'), which only inserts a newline in multiline RICHEDIT50W)
            user32.SendMessageW(chat_hwnd, WM_ACTIVATE, WA_ACTIVE, 0)
            user32.SendMessageW(edit_hwnd, WM_SETFOCUS, 0, 0)
            _post_key_ex(edit_hwnd, VK_RETURN, [])
            if _wait_edit_cleared(edit_hwnd, msg, timeout=0.22):
                return (True, "전송 완료 ✓")

            # Stage 3: Silent background '전송' button click cascade (BM_CLICK -> click -> WM_COMMAND)
            send_btn = _find_send_button(chat_hwnd, edit_hwnd=edit_hwnd)
            if send_btn:
                user32.SendMessageW(send_btn, BM_CLICK, 0, 0)
                if _wait_edit_cleared(edit_hwnd, msg, timeout=0.20):
                    return (True, "전송 완료 ✓")
                _click_control_center(send_btn)
                if _wait_edit_cleared(edit_hwnd, msg, timeout=0.20):
                    return (True, "전송 완료 ✓")
                parent = user32.GetParent(send_btn) or chat_hwnd
                ctrl_id = int(user32.GetDlgCtrlID(send_btn))
                if ctrl_id > 0:
                    wparam = (BN_CLICKED << 16) | (ctrl_id & 0xFFFF)
                    user32.SendMessageW(parent, WM_COMMAND, wparam, send_btn)
                    if _wait_edit_cleared(edit_hwnd, msg, timeout=0.20):
                        return (True, "전송 완료 ✓")
        else:
            send_btn = _find_send_button(chat_hwnd, edit_hwnd=edit_hwnd)

        # Step 3 (Stage 4): Verified foreground fallback — focus settle, re-focus edit, Enter/re-paste/Ctrl+Enter/btn
        wait_release = time.monotonic() + 0.25
        while time.monotonic() < wait_release and (user32.GetAsyncKeyState(VK_RETURN) & 0x8000) != 0:
            time.sleep(0.015)

        fg_ok = _force_foreground(chat_hwnd, focus_child_hwnd=edit_hwnd)
        time.sleep(0.07)
        foc_ok = _focus_child_window(chat_hwnd, edit_hwnd)
        _click_control_center(edit_hwnd)
        user32.SendMessageW(edit_hwnd, EM_SETSEL, -1, -1)
        time.sleep(0.04)
        if not foc_ok:
            foc_ok = bool(_get_thread_focus_hwnd(chat_hwnd) == edit_hwnd)

        si_cnt = 0
        # Only send hardware SendInput keystrokes when chat_hwnd is ACTUALLY the foreground window!
        if get_foreground_hwnd() == chat_hwnd:
            if not _edit_contains_msg(edit_hwnd, msg):
                set_clipboard_text(msg, private=True)
                _send_hardware_ctrl_v()
                time.sleep(0.06)

            # Attempt 4a: hardware Enter
            si_cnt = _send_hardware_enter()
            time.sleep(0.14)

            # Attempt 4b: re-paste while focused + hardware Enter (handles unfocused WM_PASTE ignored by KakaoTalk)
            if not _is_edit_cleared(edit_hwnd, msg) and get_foreground_hwnd() == chat_hwnd:
                user32.SendMessageW(edit_hwnd, EM_SETSEL, 0, -1)
                set_clipboard_text(msg, private=True)
                _send_hardware_ctrl_v()
                time.sleep(0.08)
                si_cnt = _send_hardware_enter()
                time.sleep(0.14)

            # Attempt 4c: Ctrl+Enter fallback
            if not _is_edit_cleared(edit_hwnd, msg) and get_foreground_hwnd() == chat_hwnd:
                _send_hardware_ctrl_enter()
                time.sleep(0.14)

        # Attempt 4d: click '전송' button if explicitly found by text
        if not _is_edit_cleared(edit_hwnd, msg) and send_btn:
            _click_control_center(send_btn)
            time.sleep(0.10)

        _restore_window_z_order(chat_hwnd, anchor_above, prev_fg)
        if prev_fg and prev_fg != chat_hwnd and is_window_valid(prev_fg):
            _force_foreground(prev_fg)
        if _wait_edit_cleared(edit_hwnd, msg, timeout=0.30):
            return (True, "전송 완료 ✓")

        rem_len = len(_get_edit_text(edit_hwnd).strip())
        fg_tag = "OK" if fg_ok else "FAIL"
        foc_tag = "OK" if foc_ok else "FAIL"
        btn_tag = "OK" if send_btn else "NONE"
        return (
            False,
            f"전송되지 않았어요 (남은 글자: {rem_len}자, fg={fg_tag}, foc={foc_tag}, si={si_cnt}, btn={btn_tag}). '카톡 열기'로 확인해 주세요.",
        )
    finally:
        _restore_window_z_order(chat_hwnd, anchor_above, prev_fg)
        if snapshot is not None:
            time.sleep(0.03)
            restore_clipboard_snapshot(snapshot)


def is_conflicting_modifier_held() -> bool:
    """Return True if Shift, Alt, or Win is physically held (prevents Ctrl+Shift+C KakaoTalk capture!)."""
    return any((user32.GetAsyncKeyState(vk) & 0x8000) != 0 for vk in _CONFLICTING_MODIFIER_VKS)


def _post_key_ex(hwnd: int, vk: int, modifiers: list[int]) -> None:
    """Send a modifier+key combo to a background window using a CLEAN keyboard state (never copies Shift/Alt!)."""
    if not is_window_valid(hwnd):
        return
    scan = user32.MapVirtualKeyW(vk, 0)
    lparam = (scan << 16) | 1
    tgt_tid = user32.GetWindowThreadProcessId(hwnd, None)
    cur_tid = kernel32.GetCurrentThreadId()
    orig_state = (ctypes.c_ubyte * 256)()
    # Clean zeroed state so Shift/Alt/Win held in a game can NEVER leak into our Ctrl+C!
    mod_state = (ctypes.c_ubyte * 256)()
    attached = False
    try:
        user32.SendMessageW(hwnd, WM_ACTIVATE, WA_ACTIVE, 0)
        if tgt_tid and tgt_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(cur_tid, tgt_tid, True))
        user32.GetKeyboardState(orig_state)
        for mod in modifiers:
            mod_state[mod] = 0x80
            if mod == VK_CONTROL:
                mod_state[VK_LCONTROL] = 0x80
        user32.SetKeyboardState(mod_state)
        time.sleep(0.02)

        user32.PostMessageW(hwnd, WM_KEYDOWN, vk, lparam)
        time.sleep(0.02)
        user32.PostMessageW(hwnd, WM_KEYUP, vk, lparam | 0xC0000000)
        time.sleep(0.06)
    finally:
        try:
            # Never leave an injected modifier (e.g. VK_CONTROL) stuck down in KakaoTalk
            for mod in modifiers:
                if (user32.GetAsyncKeyState(mod) & 0x8000) == 0:
                    orig_state[mod] &= 0x7F
                if mod == VK_CONTROL and (user32.GetAsyncKeyState(VK_LCONTROL) & 0x8000) == 0:
                    orig_state[VK_LCONTROL] &= 0x7F
            user32.SetKeyboardState(orig_state)
            time.sleep(0.01)
        except Exception:
            pass
        if attached:
            try:
                user32.AttachThreadInput(cur_tid, tgt_tid, False)
            except Exception:
                pass


def _find_non_topmost_window_above(hwnd: int) -> int:
    """Walk Z-order upward to find the nearest visible non-topmost window directly above hwnd."""
    if not is_window_valid(hwnd):
        return 0
    cur = user32.GetWindow(hwnd, GW_HWNDPREV)
    steps = 0
    while cur and steps < 200:
        steps += 1
        if user32.IsWindowVisible(cur):
            ex_style = user32.GetWindowLongW(cur, GWL_EXSTYLE)
            if (ex_style & WS_EX_TOPMOST) == 0:
                return int(cur)
        cur = user32.GetWindow(cur, GW_HWNDPREV)
    return 0


def _restore_window_z_order(hwnd: int, anchor_above: int, prev_fg: int) -> None:
    """Push chat_hwnd back behind whatever window was above it before copy."""
    if not is_window_valid(hwnd) or prev_fg == hwnd:
        return
    insert_after = 0
    if anchor_above and is_window_valid(anchor_above) and anchor_above != hwnd:
        insert_after = anchor_above
    elif prev_fg and is_window_valid(prev_fg):
        ex_style = user32.GetWindowLongW(prev_fg, GWL_EXSTYLE)
        if (ex_style & WS_EX_TOPMOST) == 0:
            insert_after = prev_fg
    if insert_after:
        user32.SetWindowPos(
            hwnd,
            insert_after,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )


def _deselect_chat_list(list_hwnd: int) -> None:
    """Clear the gray Ctrl+A selection using VK_END without clicking (no Z-order raise) or Esc."""
    if not is_window_valid(list_hwnd):
        return
    try:
        scan = user32.MapVirtualKeyW(VK_END, 0)
        lparam_down = (scan << 16) | 1
        lparam_up = lparam_down | 0xC0000000
        user32.PostMessageW(list_hwnd, WM_KEYDOWN, VK_END, lparam_down)
        time.sleep(0.02)
        user32.PostMessageW(list_hwnd, WM_KEYUP, VK_END, lparam_up)
        time.sleep(0.02)
        user32.SendMessageW(list_hwnd, WM_ACTIVATE, WA_INACTIVE, 0)
    except Exception:
        pass


def diagnose_chatroom_copy(chat_hwnd: int, list_hwnd: int) -> tuple[Optional[str], str]:
    """Read chatroom text using PostKeyEx Ctrl+A/C while preserving ALL clipboard formats (text/images/files)."""
    if not is_window_valid(chat_hwnd) or not is_window_valid(list_hwnd):
        return (None, "유효한 채팅방 핸들이 아닙니다.")

    if is_conflicting_modifier_held():
        return (None, "Shift/Alt/Win 키가 눌려 있어 원문 복사를 잠시 보류했습니다.")

    if not _KAKAO_IO_LOCK.acquire(blocking=False):
        return (None, "답장 전송 중이라 원문 복사를 잠시 건너뛰었습니다.")

    try:
        return _diagnose_chatroom_copy_locked(chat_hwnd, list_hwnd)
    finally:
        _KAKAO_IO_LOCK.release()


def _diagnose_chatroom_copy_locked(chat_hwnd: int, list_hwnd: int) -> tuple[Optional[str], str]:

    prev_fg = get_foreground_hwnd()
    anchor_above = _find_non_topmost_window_above(chat_hwnd)

    snapshot = backup_clipboard_snapshot()
    if snapshot is None:
        return (None, "클립보드를 열 수 없습니다.")

    sentinel = f"__KAKAO_SUBMON_SENTINEL_{time.time_ns()}__"
    if not set_clipboard_text(sentinel, private=True):
        restore_clipboard_snapshot(snapshot)
        return (None, "클립보드 임시 쓰기에 실패했습니다.")

    try:
        _post_key_ex(list_hwnd, ord("A"), [VK_CONTROL])
        time.sleep(0.15)
        # Re-check right before Ctrl+C so pressing Shift mid-way never triggers Ctrl+Shift+C capture!
        if is_conflicting_modifier_held():
            return (None, "복사 중 Shift/Alt/Win 키가 눌려 캡처 오동작 방지를 위해 중단했습니다.")
        _post_key_ex(list_hwnd, ord("C"), [VK_CONTROL])

        deadline = time.monotonic() + 0.45
        copied = None
        while time.monotonic() < deadline:
            time.sleep(0.025)
            val = get_clipboard_text()
            if val and val != sentinel:
                copied = val
                break
        if copied:
            return (copied, "성공 (기존 클립보드 원상 복구됨)")
        return (None, "채팅방 Ctrl+A/C 응답 없음")
    except Exception as exc:
        return (None, f"원문 복사 예외: {exc}")
    finally:
        _deselect_chat_list(list_hwnd)
        _restore_window_z_order(chat_hwnd, anchor_above, prev_fg)
        restore_clipboard_snapshot(snapshot)


def read_chatroom_text_via_copy(chat_hwnd: int, list_hwnd: int) -> Optional[str]:
    """Read chatroom text using Ctrl+A / Ctrl+C with clipboard backup and restore."""
    text, _ = diagnose_chatroom_copy(chat_hwnd, list_hwnd)
    return text


# ---------------------------------------------------------------------------
# Overlay window helpers
# ---------------------------------------------------------------------------
def get_root_hwnd(tk_window) -> int:
    try:
        inner = int(tk_window.winfo_id())
        root = user32.GetAncestor(inner, GA_ROOT)
        return int(root or inner)
    except Exception:
        return 0


def apply_windows11_rounded_corners(hwnd: int) -> None:
    if not hwnd:
        return
    try:
        pref = ctypes.c_int(DWMWCP_ROUND)
        dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(pref), ctypes.sizeof(pref)
        )
    except Exception:
        pass


def show_window_no_activate(hwnd: int, x: int, y: int, w: int, h: int) -> None:
    if not hwnd:
        return
    user32.SetWindowPos(
        hwnd,
        HWND_TOPMOST,
        int(x),
        int(y),
        int(w),
        int(h),
        SWP_NOACTIVATE | SWP_SHOWWINDOW,
    )
    user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)


def position_window_topmost_no_activate(hwnd: int, x: int, y: int, w: int, h: int) -> None:
    if not hwnd:
        return
    user32.SetWindowPos(
        hwnd,
        HWND_TOPMOST,
        int(x),
        int(y),
        int(w),
        int(h),
        SWP_NOACTIVATE,
    )


def set_window_no_activate_style(hwnd: int, enable: bool) -> None:
    """Temporarily add/remove WS_EX_NOACTIVATE so deiconify() never steals focus from a game."""
    if not hwnd:
        return
    try:
        ex_style = int(user32.GetWindowLongW(hwnd, GWL_EXSTYLE))
        new_style = (ex_style | WS_EX_NOACTIVATE) if enable else (ex_style & ~WS_EX_NOACTIVATE)
        if new_style != ex_style:
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_style)
    except Exception:
        pass


def force_activate_overlay(hwnd: int) -> None:
    if hwnd:
        _force_foreground(hwnd)


# ---------------------------------------------------------------------------
# Windows Startup (HKCU Run) helpers — no admin privilege required
# ---------------------------------------------------------------------------
_RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"


def get_autostart_command() -> str:
    """Return the command line registered in HKCU Run for Windows startup."""
    import sys
    from paths import is_frozen, resource_path

    if is_frozen():
        return f'"{sys.executable}"'
    vbs = resource_path("run_silent.vbs")
    return f'wscript.exe "{vbs}"'


def get_windows_autostart(app_name: str = "KakaoSubMonitor") -> bool:
    """Return True if app_name is registered under HKCU Run."""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, app_name)
            return bool(str(val).strip())
    except OSError:
        return False


def set_windows_autostart(
    enabled: bool,
    app_name: str = "KakaoSubMonitor",
    command: Optional[str] = None,
) -> tuple[bool, str]:
    """Enable or disable automatic startup at Windows sign-in (HKCU Run)."""
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, _RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE
        ) as key:
            if enabled:
                cmd = command or get_autostart_command()
                winreg.SetValueEx(key, app_name, 0, winreg.REG_SZ, cmd)
                return (True, "Windows 시작 시 자동 실행을 켰습니다.")
            try:
                winreg.DeleteValue(key, app_name)
            except FileNotFoundError:
                pass
            return (True, "Windows 시작 시 자동 실행을 껐습니다.")
    except OSError as exc:
        return (False, f"자동 실행 설정 오류: {exc}")
