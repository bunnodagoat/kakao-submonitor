"""Pure ctypes Win32 system tray icon with native popup menu and Pillow-generated .ico."""

from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes
from pathlib import Path
from typing import Callable, Optional

from PIL import Image, ImageDraw

from paths import icon_path as default_icon_path

shell32 = ctypes.WinDLL("shell32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

HWND = ctypes.c_void_p
HMENU = ctypes.c_void_p
HICON = ctypes.c_void_p
HCURSOR = ctypes.c_void_p
HBRUSH = ctypes.c_void_p
HINSTANCE = ctypes.c_void_p
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
LRESULT = ctypes.c_ssize_t

WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
WM_USER = 0x0400
WM_TRAY = WM_USER + 20
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040

MF_STRING = 0x0000
MF_SEPARATOR = 0x0800
TPM_BOTTOMALIGN = 0x0020
TPM_LEFTALIGN = 0x0000
TPM_RIGHTBUTTON = 0x0002

# Menu command IDs
CMD_SETTINGS = 1001
CMD_TEST = 1002
CMD_REOPEN = 1003
CMD_TOGGLE_PAUSE = 1004
CMD_QUIT = 1005
CMD_SNOOZE = 1006

ICON_PATH = default_icon_path()


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", HWND),
        ("message", wintypes.UINT),
        ("wParam", WPARAM),
        ("lParam", LPARAM),
        ("time", wintypes.DWORD),
        ("pt", POINT),
    ]


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", HICON),
    ]


WNDPROC = ctypes.WINFUNCTYPE(LRESULT, HWND, wintypes.UINT, WPARAM, LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", HINSTANCE),
        ("hIcon", HICON),
        ("hCursor", HCURSOR),
        ("hbrBackground", HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


# Explicit signatures
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = HINSTANCE

user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = wintypes.ATOM

user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, HINSTANCE]
user32.UnregisterClassW.restype = wintypes.BOOL

user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    HWND, HMENU, HINSTANCE, ctypes.c_void_p,
]
user32.CreateWindowExW.restype = HWND

user32.DestroyWindow.argtypes = [HWND]
user32.DestroyWindow.restype = wintypes.BOOL

user32.DefWindowProcW.argtypes = [HWND, wintypes.UINT, WPARAM, LPARAM]
user32.DefWindowProcW.restype = LRESULT

user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = ctypes.c_int

user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
user32.TranslateMessage.restype = wintypes.BOOL

user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
user32.DispatchMessageW.restype = LRESULT

user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.PostQuitMessage.restype = None

user32.PostMessageW.argtypes = [HWND, wintypes.UINT, WPARAM, LPARAM]
user32.PostMessageW.restype = wintypes.BOOL

user32.SetForegroundWindow.argtypes = [HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL

user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
user32.GetCursorPos.restype = wintypes.BOOL

user32.CreatePopupMenu.argtypes = []
user32.CreatePopupMenu.restype = HMENU

user32.DestroyMenu.argtypes = [HMENU]
user32.DestroyMenu.restype = wintypes.BOOL

user32.AppendMenuW.argtypes = [HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
user32.AppendMenuW.restype = wintypes.BOOL

user32.TrackPopupMenu.argtypes = [HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, HWND, ctypes.c_void_p]
user32.TrackPopupMenu.restype = wintypes.BOOL

user32.LoadImageW.argtypes = [HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.LoadImageW.restype = HICON

user32.DestroyIcon.argtypes = [HICON]
user32.DestroyIcon.restype = wintypes.BOOL

shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
shell32.Shell_NotifyIconW.restype = wintypes.BOOL


def ensure_app_icon(path: Path | None = None) -> Path:
    """Generate a neutral Kakao-inspired chat bubble icon with a notification badge dot."""
    target = Path(path) if path is not None else default_icon_path()
    if target.exists():
        return target
    size = 128
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded yellow speech bubble with subtle dark outline
    draw.rounded_rectangle(
        [10, 18, 114, 102],
        radius=30,
        fill=(254, 229, 0, 255),
        outline=(42, 44, 50, 255),
        width=4,
    )
    draw.polygon([(34, 98), (22, 120), (58, 100)], fill=(254, 229, 0, 255))
    draw.line([(34, 98), (22, 120), (58, 100)], fill=(42, 44, 50, 255), width=4)

    # Three minimal message dots
    dot_color = (38, 40, 46, 255)
    for dx in (42, 62, 82):
        draw.ellipse([dx - 7, 53, dx + 7, 67], fill=dot_color)

    # Clean blue notification badge dot at top-right
    draw.ellipse([88, 6, 122, 40], fill=(37, 99, 235, 255), outline=(255, 255, 255, 255), width=4)

    target.parent.mkdir(parents=True, exist_ok=True)
    img.save(target, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])
    return target


class TrayIcon:
    """Runs a Win32 notification area icon on a dedicated daemon thread."""

    def __init__(
        self,
        tooltip: str,
        on_open_settings: Callable[[], None],
        on_test_alert: Callable[[], None],
        on_reopen_last: Callable[[], None],
        on_toggle_pause: Callable[[], None],
        on_quit: Callable[[], None],
        is_paused_fn: Callable[[], bool],
        on_toggle_snooze: Optional[Callable[[], None]] = None,
        snooze_remaining_fn: Optional[Callable[[], int]] = None,
    ) -> None:
        self.tooltip = tooltip[:120]
        self.on_open_settings = on_open_settings
        self.on_test_alert = on_test_alert
        self.on_reopen_last = on_reopen_last
        self.on_toggle_pause = on_toggle_pause
        self.on_quit = on_quit
        self.is_paused_fn = is_paused_fn
        self.on_toggle_snooze = on_toggle_snooze
        self.snooze_remaining_fn = snooze_remaining_fn

        self._hwnd = 0
        self._hicon = 0
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._wndproc_ref = None
        self._class_name = "KakaoSubMonitorTrayClass"

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="TrayIcon", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)

    def stop(self) -> None:
        if self._hwnd:
            user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def update_tooltip(self, tooltip: str) -> None:
        self.tooltip = tooltip[:120]
        if not self._hwnd:
            return
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = 1
        nid.uFlags = NIF_TIP
        nid.szTip = self.tooltip
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def _show_menu(self, hwnd: int) -> None:
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        try:
            user32.AppendMenuW(menu, MF_STRING, CMD_SETTINGS, "설정 열기")
            user32.AppendMenuW(menu, MF_STRING, CMD_TEST, "테스트 알림 보내기")
            user32.AppendMenuW(menu, MF_STRING, CMD_REOPEN, "최근 알림 다시 보기")
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            if self.on_toggle_snooze is not None:
                rem = int(self.snooze_remaining_fn()) if self.snooze_remaining_fn else 0
                snooze_label = f"음소거 해제 (남은 {rem}분)" if rem > 0 else "1시간 음소거"
                user32.AppendMenuW(menu, MF_STRING, CMD_SNOOZE, snooze_label)
            pause_label = "감시 재개" if self.is_paused_fn() else "감시 일시 정지"
            user32.AppendMenuW(menu, MF_STRING, CMD_TOGGLE_PAUSE, pause_label)
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, CMD_QUIT, "종료")

            pt = POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            user32.TrackPopupMenu(
                menu,
                TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RIGHTBUTTON,
                pt.x,
                pt.y,
                0,
                hwnd,
                None,
            )
            user32.PostMessageW(hwnd, WM_NULL, 0, 0)
        finally:
            user32.DestroyMenu(menu)

    def _wndproc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_TRAY:
            event = lparam & 0xFFFF
            if event == WM_LBUTTONDBLCLK:
                self.on_open_settings()
            elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                self._show_menu(hwnd)
            return 0
        if msg == WM_COMMAND:
            cmd_id = wparam & 0xFFFF
            if cmd_id == CMD_SETTINGS:
                self.on_open_settings()
            elif cmd_id == CMD_TEST:
                self.on_test_alert()
            elif cmd_id == CMD_REOPEN:
                self.on_reopen_last()
            elif cmd_id == CMD_SNOOZE and self.on_toggle_snooze is not None:
                self.on_toggle_snooze()
            elif cmd_id == CMD_TOGGLE_PAUSE:
                self.on_toggle_pause()
            elif cmd_id == CMD_QUIT:
                self.on_quit()
            return 0
        if msg == WM_CLOSE:
            self._remove_icon(hwnd)
            user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _add_icon(self, hwnd: int) -> None:
        icon_file = ensure_app_icon()
        self._hicon = user32.LoadImageW(
            None, str(icon_file), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE
        )
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self._hicon
        nid.szTip = self.tooltip
        shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))

    def _remove_icon(self, hwnd: int) -> None:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
        if self._hicon:
            user32.DestroyIcon(self._hicon)
            self._hicon = 0

    def _run(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)
        self._wndproc_ref = WNDPROC(self._wndproc)

        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = self._class_name
        user32.RegisterClassW(ctypes.byref(wc))

        hwnd = user32.CreateWindowExW(
            0, self._class_name, "KakaoSubMonitorTray", 0,
            0, 0, 0, 0, None, None, hinst, None,
        )
        self._hwnd = int(hwnd or 0)
        if self._hwnd:
            self._add_icon(self._hwnd)
        self._ready.set()

        if not self._hwnd:
            return

        msg = MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        self._hwnd = 0
        user32.UnregisterClassW(self._class_name, hinst)
