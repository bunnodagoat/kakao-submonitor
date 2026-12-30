"""Large, sleek, stackable notification overlay card for the secondary monitor."""

from __future__ import annotations

import threading
import tkinter as tk
from dataclasses import dataclass
from typing import Callable, Optional

from PIL import Image, ImageTk

from config import AppConfig
from kakao_monitor import IncomingMessage, current_korean_time
from win32_utils import (
    MonitorInfo,
    allow_set_foreground,
    apply_windows11_rounded_corners,
    enumerate_monitors,
    focus_kakao_chatroom,
    force_activate_overlay,
    get_root_hwnd,
    position_window_topmost_no_activate,
    select_target_monitor,
    send_reply_to_chatroom,
    set_window_no_activate_style,
    show_window_no_activate,
)


def compute_overlay_position(
    mon: MonitorInfo,
    width: int,
    height: int,
    position_mode: str,
    custom_x: Optional[int] = None,
    custom_y: Optional[int] = None,
    margin: int = 28,
) -> tuple[int, int]:
    """Compute clamped (x, y) screen coordinates inside a monitor's work area."""
    if position_mode == "custom" and custom_x is not None and custom_y is not None:
        x = mon.work_left + int(custom_x)
        y = mon.work_top + int(custom_y)
    elif position_mode == "top_center":
        x = mon.work_left + (mon.work_width - width) // 2
        y = mon.work_top + margin
    elif position_mode == "bottom_center":
        x = mon.work_left + (mon.work_width - width) // 2
        y = mon.work_bottom - height - margin
    elif position_mode == "top_left":
        x = mon.work_left + margin
        y = mon.work_top + margin
    elif position_mode == "top_right":
        x = mon.work_right - width - margin
        y = mon.work_top + margin
    elif position_mode == "bottom_left":
        x = mon.work_left + margin
        y = mon.work_bottom - height - margin
    elif position_mode == "bottom_right":
        x = mon.work_right - width - margin
        y = mon.work_bottom - height - margin
    else:
        # "center" (default)
        x = mon.work_left + (mon.work_width - width) // 2
        y = mon.work_top + (mon.work_height - height) // 2

    max_x = max(mon.work_left, mon.work_right - width)
    max_y = max(mon.work_top, mon.work_bottom - height)
    x = max(mon.work_left, min(int(x), max_x))
    y = max(mon.work_top, min(int(y), max_y))
    return (x, y)


def compute_overlay_size(
    mon: MonitorInfo,
    card_width_ratio: float,
    card_height_ratio: float,
    custom_width: Optional[int],
    custom_height: Optional[int],
    desired_height: int,
) -> tuple[int, int]:
    """Compute clamped (width, height) for the overlay card inside a monitor's work area."""
    max_w = max(380, mon.work_width - 24)
    max_h_cap = max(240, mon.work_height - 24)

    if custom_width is not None:
        width = max(380, min(int(custom_width), max_w))
    else:
        width = max(380, min(int(mon.work_width * card_width_ratio), max_w))

    if custom_height is not None:
        height = max(240, min(int(custom_height), max_h_cap))
    else:
        ratio_max_h = max(260, int(mon.work_height * card_height_ratio))
        height = min(ratio_max_h, max_h_cap, max(260, int(desired_height)))

    return (width, height)

THEMES: dict[str, dict[str, str]] = {
    "kakao_dark": {
        "bg": "#1A1B1E",
        "surface": "#25262B",
        "card_in": "#2F3138",
        "card_in_border": "#434650",
        "card_out": "#FEE500",
        "card_out_fg": "#191600",
        "card_out_meta": "#594F00",
        "accent": "#FEE500",
        "accent_flash": "#FFF58A",
        "fg": "#FFFFFF",
        "fg_muted": "#AEB3BE",
        "btn_bg": "#373A42",
        "btn_fg": "#F4F5F7",
        "btn_hover": "#494D58",
        "entry_bg": "#141518",
        "entry_fg": "#FFFFFF",
        "entry_placeholder": "#7C828E",
        "border": "#FEE500",
        "ok": "#6CE5A0",
        "err": "#FF8080",
        "bar_track": "#2D2F36",
        "tab_strip": "#101114",
        "tab_inactive": "#1B1C21",
        "tab_inactive_hover": "#23252C",
    },
    "slate_dark": {
        "bg": "#141820",
        "surface": "#1E2430",
        "card_in": "#262E3D",
        "card_in_border": "#384459",
        "card_out": "#FEE500",
        "card_out_fg": "#191600",
        "card_out_meta": "#594F00",
        "accent": "#4DA3FF",
        "accent_flash": "#8BC2FF",
        "fg": "#F8FAFC",
        "fg_muted": "#9AA8BE",
        "btn_bg": "#2E384A",
        "btn_fg": "#F1F5F9",
        "btn_hover": "#3D4A61",
        "entry_bg": "#0F131A",
        "entry_fg": "#F8FAFC",
        "entry_placeholder": "#6B7A90",
        "border": "#4DA3FF",
        "ok": "#6CE5A0",
        "err": "#FF8080",
        "bar_track": "#252D3B",
        "tab_strip": "#0B0E14",
        "tab_inactive": "#161B25",
        "tab_inactive_hover": "#1C2330",
    },
    "clean_light": {
        "bg": "#F8FAFC",
        "surface": "#FFFFFF",
        "card_in": "#EEF2F6",
        "card_in_border": "#CBD5E1",
        "card_out": "#FEE500",
        "card_out_fg": "#191600",
        "card_out_meta": "#665B00",
        "accent": "#2563EB",
        "accent_flash": "#60A5FA",
        "fg": "#0F172A",
        "fg_muted": "#64748B",
        "btn_bg": "#E2E8F0",
        "btn_fg": "#1E293B",
        "btn_hover": "#CBD5E1",
        "entry_bg": "#F1F5F9",
        "entry_fg": "#0F172A",
        "entry_placeholder": "#94A3B8",
        "border": "#2563EB",
        "ok": "#15803D",
        "err": "#DC2626",
        "bar_track": "#DCE4EE",
        "tab_strip": "#DCE4EE",
        "tab_inactive": "#E8EEF5",
        "tab_inactive_hover": "#F1F5F9",
    },
}

FONT_FAMILY = "Malgun Gothic"
PLACEHOLDER_TEXT = "답장을 입력하고 Enter..."


@dataclass
class OverlayItem:
    sender: str
    text: str
    timestamp: str
    is_self: bool = False
    image: Optional[Image.Image] = None
    is_emoticon: bool = False
    is_photo: bool = False
    room_name: str = ""


class OverlayWindow:
    """Borderless, non-focus-stealing stacked message overlay on the secondary monitor."""

    def __init__(
        self,
        root: tk.Tk,
        config: AppConfig,
        on_self_reply: Optional[Callable[[str], None]] = None,
        on_status: Optional[Callable[[str], None]] = None,
        on_position_changed: Optional[Callable[[str, int, int], None]] = None,
        on_size_changed: Optional[Callable[[int, int], None]] = None,
    ) -> None:
        self.root = root
        self.config = AppConfig.from_dict(config.to_dict())
        self.on_self_reply = on_self_reply
        self.on_status = on_status
        self.on_position_changed = on_position_changed
        self.on_size_changed = on_size_changed

        self._items: list[OverlayItem] = []
        self._room_items: dict[str, list[OverlayItem]] = {}
        self._last_room_items: dict[str, list[OverlayItem]] = {}
        self._room_unread: dict[str, int] = {}
        self._room_drafts: dict[str, str] = {}
        self._active_room: str = ""
        self._last_active_room: str = ""
        self._tab_bar_visible: bool = False
        self._tab_widgets: dict[str, tk.Frame] = {}
        self._active_tab_accent: Optional[tk.Frame] = None
        self._photo_refs: list[ImageTk.PhotoImage] = []
        self._visible = False
        self._hwnd = 0
        self._hovering = False
        self._entry_focused = False
        self._has_placeholder = True
        self._sending = False

        # Drag-to-move state
        self._dragging = False
        self._drag_moved = False
        self._drag_start_root = (0, 0)
        self._drag_start_win = (0, 0)

        # Drag-to-resize state
        self._resizing = False
        self._resize_mode = ""
        self._resize_start_root = (0, 0)
        self._resize_start_geom = (0, 0, 0, 0)

        # Auto-dismiss state
        self._dismiss_remaining_ms = 0
        self._dismiss_total_ms = 12000
        self._dismiss_after_id: Optional[str] = None
        self._flash_after_id: Optional[str] = None
        self._status_clear_after_id: Optional[str] = None

        self._build_window()
        self.apply_config(self.config)

    @property
    def theme(self) -> dict[str, str]:
        return THEMES.get(self.config.theme, THEMES["kakao_dark"])

    def _build_window(self) -> None:
        self.win = tk.Toplevel(self.root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.bind("<Escape>", lambda e: self.dismiss())
        self.win.bind("<Control-Tab>", lambda e: self._cycle_tab(1))
        self.win.bind("<Control-Shift-Tab>", lambda e: self._cycle_tab(-1))

        # Outer border frame
        self.outer = tk.Frame(self.win, bd=0, highlightthickness=2)
        self.outer.pack(fill="both", expand=True)

        # Top accent pulse bar
        self.accent_bar = tk.Frame(self.outer, height=7)
        self.accent_bar.pack(fill="x", side="top")
        self.accent_bar.pack_propagate(False)

        # Header
        self.header = tk.Frame(self.outer, padx=26, pady=16)
        self.header.pack(fill="x", side="top")

        self.header_left = tk.Frame(self.header)
        self.header_left.pack(side="left", fill="x", expand=True)

        self.title_lbl = tk.Label(
            self.header_left,
            text="● 메시지",
            font=(FONT_FAMILY, 20, "bold"),
            anchor="w",
        )
        self.title_lbl.pack(side="left")

        self.count_badge = tk.Label(
            self.header_left,
            text="",
            font=(FONT_FAMILY, 11, "bold"),
            padx=10,
            pady=3,
        )
        self.count_badge.pack(side="left", padx=(12, 0))

        self.drag_hint_lbl = tk.Label(
            self.header_left,
            text="⠿ 드래그 이동",
            font=(FONT_FAMILY, 9),
        )
        self.drag_hint_lbl.pack(side="left", padx=(14, 0))

        self.header_right = tk.Frame(self.header)
        self.header_right.pack(side="right")

        self.open_btn = tk.Button(
            self.header_right,
            text="카톡 열기",
            font=(FONT_FAMILY, 11, "bold"),
            bd=0,
            padx=14,
            pady=7,
            cursor="hand2",
            command=self._on_open_kakao,
        )
        self.open_btn.pack(side="left", padx=(0, 8))

        self.close_btn = tk.Button(
            self.header_right,
            text="닫기 (Esc)",
            font=(FONT_FAMILY, 11, "bold"),
            bd=0,
            padx=14,
            pady=7,
            cursor="hand2",
            command=self.dismiss,
        )
        self.close_btn.pack(side="left")

        # Double-click header jumps to KakaoTalk; drag moves overlay and saves position
        self._drag_widgets = (
            self.accent_bar,
            self.header,
            self.header_left,
            self.title_lbl,
            self.count_badge,
            self.drag_hint_lbl,
        )
        for w in self._drag_widgets:
            w.configure(cursor="fleur")
            w.bind("<ButtonPress-1>", self._on_drag_start)
            w.bind("<B1-Motion>", self._on_drag_motion)
            w.bind("<ButtonRelease-1>", self._on_drag_end)
        for w in (self.header, self.header_left, self.title_lbl, self.count_badge, self.drag_hint_lbl):
            w.bind("<Double-Button-1>", lambda e: self._on_open_kakao())

        # Separator
        self.header_sep = tk.Frame(self.outer, height=1)
        self.header_sep.pack(fill="x", side="top")

        # Browser-style top tab strip (mounted above self.header when 2+ chatrooms exist)
        self.tab_bar = tk.Frame(self.outer, height=40, padx=6, cursor="fleur")
        self.tab_bar.pack_propagate(False)

        self.tab_left_btn = tk.Button(
            self.tab_bar,
            text="◀",
            font=(FONT_FAMILY, 9, "bold"),
            bd=0,
            padx=6,
            pady=2,
            cursor="hand2",
            command=lambda: self._scroll_tabs(-1),
        )
        self.tab_canvas = tk.Canvas(
            self.tab_bar,
            height=40,
            bd=0,
            highlightthickness=0,
            takefocus=0,
            cursor="fleur",
        )
        self.tab_right_btn = tk.Button(
            self.tab_bar,
            text="▶",
            font=(FONT_FAMILY, 9, "bold"),
            bd=0,
            padx=6,
            pady=2,
            cursor="hand2",
            command=lambda: self._scroll_tabs(1),
        )
        self.tab_canvas.pack(side="left", fill="both", expand=True)

        self.tab_baseline_id = self.tab_canvas.create_line(0, 39, 2000, 39, width=1)
        self.tab_inner = tk.Frame(self.tab_canvas, cursor="fleur")
        self.tab_canvas_window_id = self.tab_canvas.create_window(
            (0, 0), window=self.tab_inner, anchor="nw", height=40
        )
        self.tab_inner.bind("<Configure>", lambda e: self._update_tab_scroll())
        self.tab_canvas.bind("<Configure>", lambda e: self._update_tab_scroll())
        self.tab_canvas.bind("<MouseWheel>", self._on_tab_mousewheel)
        self.tab_inner.bind("<MouseWheel>", self._on_tab_mousewheel)
        for tw in (self.tab_bar, self.tab_canvas, self.tab_inner):
            tw.bind("<ButtonPress-1>", self._on_drag_start)
            tw.bind("<B1-Motion>", self._on_drag_motion)
            tw.bind("<ButtonRelease-1>", self._on_drag_end)

        # Scrollable messages area
        self.msg_container = tk.Frame(self.outer)
        self.msg_container.pack(fill="both", expand=True, padx=22, pady=(14, 10))

        self.canvas = tk.Canvas(
            self.msg_container,
            bd=0,
            highlightthickness=0,
            takefocus=0,
        )
        self.scrollbar = tk.Scrollbar(
            self.msg_container,
            orient="vertical",
            command=self.canvas.yview,
            width=10,
        )
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)

        self.msg_list_frame = tk.Frame(self.canvas)
        self.canvas_window_id = self.canvas.create_window(
            (0, 0), window=self.msg_list_frame, anchor="nw"
        )
        self.msg_list_frame.bind("<Configure>", self._on_list_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)

        # Mouse wheel scrolling anywhere over overlay messages
        self.canvas.bind("<MouseWheel>", self._on_mousewheel)
        self.msg_list_frame.bind("<MouseWheel>", self._on_mousewheel)

        # Reply bar
        self.reply_sep = tk.Frame(self.outer, height=1)
        self.reply_sep.pack(fill="x", side="top")

        self.reply_frame = tk.Frame(self.outer, padx=22, pady=14)
        self.reply_frame.pack(fill="x", side="top")

        self.entry_wrap = tk.Frame(self.reply_frame, highlightthickness=1, bd=0, cursor="xterm")
        self.entry_wrap.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.entry_wrap.bind("<Button-1>", self._on_entry_click)

        self.reply_entry = tk.Entry(
            self.entry_wrap,
            font=(FONT_FAMILY, 15),
            bd=0,
            relief="flat",
        )
        self.reply_entry.pack(fill="x", expand=True, padx=14, pady=10)
        self.reply_entry.bind("<Button-1>", self._on_entry_click, add="+")
        self.reply_entry.bind("<FocusIn>", self._on_entry_focus_in)
        self.reply_entry.bind("<FocusOut>", self._on_entry_focus_out)
        self.reply_entry.bind("<Return>", self._on_send_reply)
        self.reply_entry.bind("<Escape>", lambda e: self.dismiss())
        self.reply_entry.bind("<KeyRelease>", self._on_entry_key)
        self.reply_entry.bind("<Control-Tab>", lambda e: self._cycle_tab(1))
        self.reply_entry.bind("<Control-Shift-Tab>", lambda e: self._cycle_tab(-1))

        self.send_btn = tk.Button(
            self.reply_frame,
            text="보내기",
            font=(FONT_FAMILY, 14, "bold"),
            bd=0,
            padx=22,
            pady=10,
            cursor="hand2",
            command=self._on_send_reply,
        )
        self.send_btn.pack(side="right")

        # Inline status line for reply feedback
        self.status_lbl = tk.Label(
            self.outer,
            text="",
            font=(FONT_FAMILY, 11),
            anchor="w",
            padx=24,
            pady=0,
        )
        self.status_lbl.pack(fill="x", side="top", pady=(0, 6))

        # Auto-dismiss progress bar
        self.progress_canvas = tk.Canvas(self.outer, height=5, bd=0, highlightthickness=0)
        self.progress_canvas.pack(fill="x", side="bottom")
        self.progress_rect = self.progress_canvas.create_rectangle(0, 0, 0, 5, width=0)

        # Interactive edge/corner resize handles
        self.resize_right = tk.Frame(self.outer, width=6, bd=0, cursor="size_we")
        self.resize_right.place(relx=1.0, y=10, anchor="ne", relheight=1.0, height=-30)
        self.resize_bottom = tk.Frame(self.outer, height=6, bd=0, cursor="size_ns")
        self.resize_bottom.place(x=10, rely=1.0, anchor="sw", relwidth=1.0, width=-30)
        self.resize_grip = tk.Label(
            self.outer,
            text="◢",
            font=(FONT_FAMILY, 10),
            bd=0,
            padx=1,
            pady=0,
            cursor="size_nw_se",
        )
        self.resize_grip.place(relx=1.0, rely=1.0, anchor="se", x=-3, y=-3)

        for handle, mode in (
            (self.resize_right, "e"),
            (self.resize_bottom, "s"),
            (self.resize_grip, "se"),
        ):
            handle.bind("<ButtonPress-1>", lambda e, m=mode: self._on_resize_start(e, m))
            handle.bind("<B1-Motion>", self._on_resize_motion)
            handle.bind("<ButtonRelease-1>", self._on_resize_end)

        # Hover tracking to pause auto-dismiss
        self.win.bind("<Enter>", self._on_enter)
        self.win.bind("<Leave>", self._on_leave)

        # Set initial placeholder
        self._show_placeholder()

    def _ensure_hwnd(self) -> int:
        if not self._hwnd:
            self.win.update_idletasks()
            self._hwnd = get_root_hwnd(self.win)
            apply_windows11_rounded_corners(self._hwnd)
        return self._hwnd

    def apply_config(self, config: AppConfig) -> None:
        self.config = AppConfig.from_dict(config.to_dict())
        t = self.theme

        self.win.attributes("-alpha", self.config.opacity)
        self.outer.configure(bg=t["bg"], highlightbackground=t["border"], highlightcolor=t["border"])
        self.accent_bar.configure(bg=t["accent"])
        self.header.configure(bg=t["surface"])
        self.header_left.configure(bg=t["surface"])
        self.header_right.configure(bg=t["surface"])
        self.title_lbl.configure(bg=t["surface"], fg=t["fg"])
        self.count_badge.configure(bg=t["accent"], fg="#191016" if self.config.theme == "kakao_dark" else "#FFFFFF")
        self.drag_hint_lbl.configure(bg=t["surface"], fg=t["fg_muted"])
        self.open_btn.configure(bg=t["btn_bg"], fg=t["btn_fg"], activebackground=t["btn_hover"], activeforeground=t["btn_fg"])
        self.close_btn.configure(bg=t["btn_bg"], fg=t["btn_fg"], activebackground=t["btn_hover"], activeforeground=t["btn_fg"])
        self.header_sep.configure(bg=t["card_in_border"])
        self.tab_bar.configure(bg=t["tab_strip"])
        self.tab_canvas.configure(bg=t["tab_strip"])
        self.tab_inner.configure(bg=t["tab_strip"])
        self.tab_left_btn.configure(
            bg=t["tab_inactive"],
            fg=t["fg_muted"],
            activebackground=t["tab_inactive_hover"],
            activeforeground=t["fg"],
        )
        self.tab_right_btn.configure(
            bg=t["tab_inactive"],
            fg=t["fg_muted"],
            activebackground=t["tab_inactive_hover"],
            activeforeground=t["fg"],
        )
        self.tab_canvas.itemconfigure(self.tab_baseline_id, fill=t["card_in_border"])

        self.msg_container.configure(bg=t["bg"])
        self.canvas.configure(bg=t["bg"])
        self.msg_list_frame.configure(bg=t["bg"])

        self.reply_sep.configure(bg=t["card_in_border"])
        self.reply_frame.configure(bg=t["surface"])
        self.entry_wrap.configure(bg=t["entry_bg"], highlightbackground=t["card_in_border"], highlightcolor=t["accent"])
        self.reply_entry.configure(bg=t["entry_bg"], insertbackground=t["fg"])
        self.reply_entry.configure(fg=t["entry_placeholder"] if self._has_placeholder else t["entry_fg"])

        send_fg = "#191016" if self.config.theme == "kakao_dark" else "#FFFFFF"
        self.send_btn.configure(bg=t["accent"], fg=send_fg, activebackground=t["accent_flash"], activeforeground=send_fg)

        self.status_lbl.configure(bg=t["surface"] if self.status_lbl.cget("text") else t["bg"], fg=t["fg_muted"])
        self.progress_canvas.configure(bg=t["bar_track"])
        self.progress_canvas.itemconfigure(self.progress_rect, fill=t["accent"])
        self.resize_right.configure(bg=t["bg"])
        self.resize_bottom.configure(bg=t["bg"])
        self.resize_grip.configure(bg=t["bg"], fg=t["fg_muted"])
        self.resize_right.lift()
        self.resize_bottom.lift()
        self.resize_grip.lift()

        if self.config.dismiss_mode == "auto":
            self.progress_canvas.pack(fill="x", side="bottom")
        else:
            self.progress_canvas.pack_forget()
            self._cancel_dismiss_timer()

        if not self._active_room and self.config.target_name:
            self._active_room = self.config.target_name
        self._rebuild_tab_bar()

        if self._visible:
            self._update_header(self._active_room or self.config.target_name or "메시지")
            self._rebuild_message_cards()
            self._layout_on_target_monitor(show=False)

    # ------------------------------------------------------------------
    # Per-Room Tabs & Public API
    # ------------------------------------------------------------------
    def _tab_rooms(self) -> list[str]:
        rooms: list[str] = []
        seen: set[str] = set()
        candidates = list(self.config.target_names) + list(self._room_items.keys())
        if self._active_room:
            candidates.append(self._active_room)
        for name in candidates:
            clean = (name or "").strip()
            if not clean or clean in seen:
                continue
            seen.add(clean)
            rooms.append(clean)
        return rooms

    def _active_items(self) -> list[OverlayItem]:
        items = self._room_items.get(self._active_room, [])
        self._items = list(items)
        return items

    def _save_current_draft(self) -> None:
        if not self._active_room:
            return
        if self._has_placeholder:
            self._room_drafts[self._active_room] = ""
        else:
            raw = self.reply_entry.get()
            self._room_drafts[self._active_room] = raw if raw.strip() else ""

    def _restore_draft(self, room_name: str) -> None:
        draft = self._room_drafts.get(room_name, "")
        if draft:
            self._has_placeholder = False
            self.reply_entry.delete(0, "end")
            self.reply_entry.insert(0, draft)
            self.reply_entry.configure(fg=self.theme["entry_fg"])
        else:
            self._show_placeholder()

    def _scroll_tabs(self, direction: int) -> None:
        self.tab_canvas.xview_scroll(direction * 4, "units")

    def _on_tab_mousewheel(self, event) -> None:
        if self.tab_inner.winfo_reqwidth() > self.tab_canvas.winfo_width() + 2:
            delta = -1 if event.delta > 0 else 1
            self.tab_canvas.xview_scroll(delta * 3, "units")

    def _update_tab_scroll(self) -> None:
        self.tab_inner.update_idletasks()
        req_w = self.tab_inner.winfo_reqwidth()
        vis_w = self.tab_canvas.winfo_width()
        self.tab_canvas.coords(self.tab_baseline_id, 0, 39, max(vis_w, req_w) + 200, 39)
        self.tab_canvas.tag_lower(self.tab_baseline_id)
        self.tab_canvas.configure(scrollregion=(0, 0, max(req_w, vis_w), 40))
        overflow = req_w > vis_w + 2 and vis_w > 10
        if overflow:
            if not self.tab_left_btn.winfo_ismapped():
                self.tab_left_btn.pack(side="left", before=self.tab_canvas, padx=(0, 4), pady=(6, 2))
            if not self.tab_right_btn.winfo_ismapped():
                self.tab_right_btn.pack(side="right", padx=(4, 0), pady=(6, 2))
        else:
            self.tab_left_btn.pack_forget()
            self.tab_right_btn.pack_forget()
            self.tab_canvas.xview_moveto(0.0)

    def _ensure_active_tab_visible(self) -> None:
        widget = self._tab_widgets.get(self._active_room)
        if widget is None:
            return
        self.tab_inner.update_idletasks()
        req_w = self.tab_inner.winfo_reqwidth()
        vis_w = self.tab_canvas.winfo_width()
        if req_w <= vis_w + 2 or vis_w <= 10:
            self.tab_canvas.xview_moveto(0.0)
            return
        wx = widget.winfo_x()
        ww = widget.winfo_width()
        left_frac, right_frac = self.tab_canvas.xview()
        view_l = left_frac * req_w
        view_r = right_frac * req_w
        if wx < view_l:
            self.tab_canvas.xview_moveto(max(0.0, (wx - 8) / req_w))
        elif wx + ww > view_r:
            target = (wx + ww + 8 - vis_w) / req_w
            self.tab_canvas.xview_moveto(max(0.0, min(1.0, target)))

    def _rebuild_tab_bar(self) -> None:
        rooms = self._tab_rooms()
        if len(rooms) <= 1:
            if self._tab_bar_visible:
                self.tab_bar.pack_forget()
                self.accent_bar.pack(fill="x", side="top", before=self.header)
                self._tab_bar_visible = False
            for child in self.tab_inner.winfo_children():
                child.destroy()
            self._tab_widgets.clear()
            self._active_tab_accent = None
            return

        if not self._tab_bar_visible:
            self.accent_bar.pack_forget()
            self.tab_bar.pack(fill="x", side="top", before=self.header)
            self._tab_bar_visible = True

        for child in self.tab_inner.winfo_children():
            child.destroy()
        self._tab_widgets.clear()
        self._active_tab_accent = None

        t = self.theme
        active_badge_fg = "#191016" if self.config.theme == "kakao_dark" else "#FFFFFF"

        for room in rooms:
            is_active = room == self._active_room
            unread = self._room_unread.get(room, 0)
            short_name = room if len(room) <= 12 else f"{room[:11]}…"

            wrapper = tk.Frame(self.tab_inner, bg=t["tab_strip"], height=40)
            wrapper.pack(side="left", padx=(2, 2), fill="y")

            if is_active:
                tk.Frame(wrapper, bg=t["tab_strip"], height=3).pack(side="top", fill="x")
                box = tk.Frame(wrapper, bg=t["surface"], cursor="hand2")
                box.pack(side="top", fill="both", expand=True)

                top_accent = tk.Frame(box, bg=t["accent"], height=3)
                top_accent.pack(side="top", fill="x")
                self._active_tab_accent = top_accent

                tk.Frame(box, bg=t["card_in_border"], width=1).pack(side="left", fill="y")
                tk.Frame(box, bg=t["card_in_border"], width=1).pack(side="right", fill="y")

                content = tk.Frame(box, bg=t["surface"], padx=12, cursor="hand2")
                content.pack(side="left", fill="both", expand=True)

                dot = tk.Label(
                    content,
                    text="●",
                    bg=t["surface"],
                    fg=t["accent"],
                    font=(FONT_FAMILY, 8),
                    cursor="hand2",
                )
                dot.pack(side="left", padx=(0, 6))

                lbl = tk.Label(
                    content,
                    text=short_name,
                    bg=t["surface"],
                    fg=t["fg"],
                    font=(FONT_FAMILY, 10, "bold"),
                    cursor="hand2",
                )
                lbl.pack(side="left")

                click_widgets: list[tk.Widget] = [wrapper, box, top_accent, content, dot, lbl]
                for cw in click_widgets:
                    cw.bind("<Button-1>", lambda _e, r=room: self.select_room(r))
                    cw.bind("<MouseWheel>", self._on_tab_mousewheel)
            else:
                tk.Frame(wrapper, bg=t["tab_strip"], height=6).pack(side="top", fill="x")
                tk.Frame(wrapper, bg=t["card_in_border"], height=1).pack(side="bottom", fill="x")

                box = tk.Frame(wrapper, bg=t["tab_inactive"], cursor="hand2")
                box.pack(side="top", fill="both", expand=True)

                tk.Frame(box, bg=t["card_in_border"], height=1).pack(side="top", fill="x")
                tk.Frame(box, bg=t["card_in_border"], width=1).pack(side="left", fill="y")
                tk.Frame(box, bg=t["card_in_border"], width=1).pack(side="right", fill="y")

                content = tk.Frame(box, bg=t["tab_inactive"], padx=11, cursor="hand2")
                content.pack(side="left", fill="both", expand=True)

                lbl = tk.Label(
                    content,
                    text=short_name,
                    bg=t["tab_inactive"],
                    fg=t["fg"] if unread > 0 else t["fg_muted"],
                    font=(FONT_FAMILY, 10, "bold" if unread > 0 else "normal"),
                    cursor="hand2",
                )
                lbl.pack(side="left")

                click_widgets = [wrapper, box, content, lbl]
                if unread > 0:
                    badge = tk.Label(
                        content,
                        text=str(unread),
                        bg=t["accent"],
                        fg=active_badge_fg,
                        font=(FONT_FAMILY, 8, "bold"),
                        padx=5,
                        pady=0,
                        cursor="hand2",
                    )
                    badge.pack(side="left", padx=(6, 0))
                    click_widgets.append(badge)

                def _bind_inactive(
                    target_room: str,
                    b: tk.Frame,
                    c: tk.Frame,
                    l: tk.Label,
                    widgets: list[tk.Widget],
                ) -> None:
                    def _on_enter(_e: object) -> None:
                        b.configure(bg=t["tab_inactive_hover"])
                        c.configure(bg=t["tab_inactive_hover"])
                        l.configure(bg=t["tab_inactive_hover"])

                    def _on_leave(_e: object) -> None:
                        b.configure(bg=t["tab_inactive"])
                        c.configure(bg=t["tab_inactive"])
                        l.configure(bg=t["tab_inactive"])

                    for w in widgets:
                        w.bind("<Button-1>", lambda _e: self.select_room(target_room))
                        w.bind("<MouseWheel>", self._on_tab_mousewheel)
                        w.bind("<Enter>", _on_enter)
                        w.bind("<Leave>", _on_leave)

                _bind_inactive(room, box, content, lbl, click_widgets)

            self._tab_widgets[room] = wrapper

        self._update_tab_scroll()
        self._ensure_active_tab_visible()

    def _cycle_tab(self, step: int) -> str:
        rooms = self._tab_rooms()
        if len(rooms) <= 1:
            return "break"
        try:
            idx = rooms.index(self._active_room)
        except ValueError:
            idx = 0
        next_room = rooms[(idx + step) % len(rooms)]
        self.select_room(next_room)
        return "break"

    def select_room(self, room_name: str) -> None:
        if not room_name:
            return
        if room_name != self._active_room:
            self._save_current_draft()
            self._active_room = room_name
            self._restore_draft(room_name)
        self._room_unread[room_name] = 0
        self._update_header(room_name)
        self._rebuild_tab_bar()
        self._rebuild_message_cards()
        if self._visible:
            self._layout_on_target_monitor(show=False)
            self._reset_auto_dismiss()

    def add_message(self, msg: IncomingMessage) -> None:
        room = msg.room_name or self.config.target_name or msg.sender or "알림"
        item = OverlayItem(
            sender=msg.sender or room,
            text=msg.text,
            timestamp=msg.timestamp or current_korean_time(),
            is_self=False,
            image=msg.image,
            is_emoticon=msg.is_emoticon,
            is_photo=msg.is_photo,
            room_name=room,
        )
        if not self._visible:
            self._room_items = {room: [item]}
            self._room_unread = {room: 0}
            self._room_drafts.clear()
            self._active_room = room
            self._restore_draft(room)
        else:
            bucket = self._room_items.setdefault(room, [])
            bucket.append(item)
            # Keep memory tidy for huge bursts
            if len(bucket) > 40:
                self._room_items[room] = bucket[-40:]

            busy_typing = self._sending or self._entry_focused or (
                not self._has_placeholder and bool(self.reply_entry.get().strip())
            )
            if room == self._active_room:
                self._room_unread[room] = 0
            elif busy_typing and self._active_room:
                self._room_unread[room] = self._room_unread.get(room, 0) + 1
            else:
                self._save_current_draft()
                self._active_room = room
                self._room_unread[room] = 0
                self._restore_draft(room)

        self._last_room_items = {k: list(v) for k, v in self._room_items.items()}
        self._last_active_room = self._active_room
        self._active_items()

        self._update_header(self._active_room)
        self._rebuild_tab_bar()
        self._rebuild_message_cards()
        self._layout_on_target_monitor(show=True)
        self._flash_accent()
        self._reset_auto_dismiss()

    def reopen_last(self) -> bool:
        if not self._last_room_items:
            return False
        self._room_items = {k: list(v) for k, v in self._last_room_items.items()}
        self._room_unread = {}
        if self._last_active_room and self._last_active_room in self._room_items:
            header_title = self._last_active_room
        else:
            header_title = next(
                iter(self._room_items.keys()),
                self.config.target_name or "메시지",
            )
        self._active_room = header_title
        self._restore_draft(header_title)
        self._active_items()
        self._update_header(header_title)
        self._rebuild_tab_bar()
        self._rebuild_message_cards()
        self._layout_on_target_monitor(show=True)
        self._reset_auto_dismiss()
        return True

    def dismiss(self) -> None:
        self._cancel_dismiss_timer()
        self._visible = False
        self._entry_focused = False
        self._hovering = False
        self.win.withdraw()

    def get_current_geometry(self) -> tuple[int, int, int, int]:
        return (
            self.win.winfo_x(),
            self.win.winfo_y(),
            self.win.winfo_width(),
            self.win.winfo_height(),
        )

    def destroy(self) -> None:
        self._cancel_dismiss_timer()
        if self._flash_after_id:
            try:
                self.root.after_cancel(self._flash_after_id)
            except Exception:
                pass
        if self._status_clear_after_id:
            try:
                self.root.after_cancel(self._status_clear_after_id)
            except Exception:
                pass
        self._photo_refs.clear()
        try:
            self.win.destroy()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Rendering & Monitor Placement
    # ------------------------------------------------------------------
    def _update_header(self, sender_name: str) -> None:
        self.title_lbl.configure(text=f"● {sender_name}")
        incoming_count = sum(1 for x in self._active_items() if not x.is_self)
        if incoming_count > 1:
            self.count_badge.configure(text=f"{incoming_count}개의 메시지")
            self.count_badge.pack(side="left", padx=(12, 0))
        else:
            self.count_badge.pack_forget()

    def _compute_card_width(self) -> int:
        monitors = enumerate_monitors()
        mon = select_target_monitor(monitors, self.config.monitor_device)
        width, _ = compute_overlay_size(
            mon,
            self.config.card_width_ratio,
            self.config.card_height_ratio,
            self.config.custom_width,
            self.config.custom_height,
            desired_height=300,
        )
        return width

    def _rebuild_message_cards(self) -> None:
        t = self.theme
        for child in self.msg_list_frame.winfo_children():
            child.destroy()
        self._photo_refs.clear()

        card_w = self._compute_card_width()
        wrap_in = max(180, card_w - 220)
        wrap_out = max(160, card_w - 230)
        font_sz = self.config.font_size
        out_font_sz = max(16, int(font_sz * 0.78))

        items = self._active_items()
        if not items:
            empty_lbl = tk.Label(
                self.msg_list_frame,
                text="아직 도착한 메시지가 없어요.\n아래 입력창에서 바로 메시지를 보낼 수도 있어요.",
                bg=t["bg"],
                fg=t["fg_muted"],
                font=(FONT_FAMILY, 12),
                justify="center",
                pady=36,
            )
            empty_lbl.pack(fill="both", expand=True)
            self.msg_list_frame.update_idletasks()
            self.canvas.configure(scrollregion=self.canvas.bbox("all"))
            self.canvas.yview_moveto(0.0)
            return

        for item in items:
            row = tk.Frame(self.msg_list_frame, bg=t["bg"])
            row.pack(fill="x", pady=7, padx=4)
            row.bind("<MouseWheel>", self._on_mousewheel)

            if item.is_self:
                # KakaoTalk-style right-aligned outgoing: "나" above, [timestamp] [bubble]
                sender_lbl = tk.Label(
                    row,
                    text="나",
                    bg=t["bg"],
                    fg=t["fg_muted"],
                    font=(FONT_FAMILY, 11, "bold"),
                    anchor="e",
                )
                sender_lbl.pack(fill="x", padx=(0, 6), pady=(0, 3))

                content_row = tk.Frame(row, bg=t["bg"])
                content_row.pack(fill="x")

                bubble = tk.Frame(content_row, bg=t["card_out"], padx=20, pady=12)
                bubble.pack(side="right", padx=(0, 4))

                body = tk.Label(
                    bubble,
                    text=item.text,
                    bg=t["card_out"],
                    fg=t["card_out_fg"],
                    font=(FONT_FAMILY, out_font_sz, "bold"),
                    justify="left",
                    wraplength=wrap_out,
                    anchor="w",
                )
                body.pack(anchor="w")

                time_lbl = tk.Label(
                    content_row,
                    text=item.timestamp,
                    bg=t["bg"],
                    fg=t["fg_muted"],
                    font=(FONT_FAMILY, 10),
                )
                time_lbl.pack(side="right", anchor="s", padx=(0, 10), pady=(0, 2))

                for w in (sender_lbl, content_row, bubble, body, time_lbl):
                    w.bind("<MouseWheel>", self._on_mousewheel)
            else:
                # KakaoTalk-style left-aligned incoming: sender (and room when tab bar hidden), [bubble] [timestamp]
                meta_sender = (
                    item.sender
                    if self._tab_bar_visible or not item.room_name or item.room_name == item.sender
                    else f"{item.sender}  ·  {item.room_name}"
                )
                sender_lbl = tk.Label(
                    row,
                    text=meta_sender,
                    bg=t["bg"],
                    fg=t["accent"],
                    font=(FONT_FAMILY, 12, "bold"),
                    anchor="w",
                )
                sender_lbl.pack(fill="x", padx=(6, 0), pady=(0, 3))

                content_row = tk.Frame(row, bg=t["bg"])
                content_row.pack(fill="x")

                bubble = tk.Frame(
                    content_row,
                    bg=t["card_in"],
                    highlightbackground=t["card_in_border"],
                    highlightthickness=1,
                    padx=22,
                    pady=14,
                )
                bubble.pack(side="left", padx=(4, 0))

                if item.image is not None:
                    media = item.image
                    ew, eh = media.size
                    if item.is_photo:
                        max_w = max(240, min(520, card_w - 220))
                        max_h = 360
                        if ew > max_w or eh > max_h:
                            scale = min(max_w / max(ew, 1), max_h / max(eh, 1))
                            media = media.resize(
                                (max(1, int(round(ew * scale))), max(1, int(round(eh * scale)))),
                                Image.Resampling.LANCZOS,
                            )
                        elif max(ew, eh) < 160:
                            scale = min(
                                220.0 / max(ew, eh, 1),
                                max_w / max(ew, 1),
                                max_h / max(eh, 1),
                            )
                            media = media.resize(
                                (max(1, int(round(ew * scale))), max(1, int(round(eh * scale)))),
                                Image.Resampling.LANCZOS,
                            )
                        photo = ImageTk.PhotoImage(media)
                        self._photo_refs.append(photo)
                        body = tk.Label(
                            bubble,
                            image=photo,
                            bg=t["card_in"],
                            bd=0,
                            cursor="hand2",
                        )
                        body.bind("<Button-1>", lambda _e: self._on_open_kakao())
                        body.pack(anchor="w")
                        photo_label = item.text if (item.text and item.text.startswith("사진")) else "사진"
                        time_text = f"{photo_label} · 클릭\n{item.timestamp}"
                    else:
                        max_side = max(ew, eh, 1)
                        if max_side > 220:
                            scale = 220.0 / max_side
                            media = media.resize(
                                (max(1, int(round(ew * scale))), max(1, int(round(eh * scale)))),
                                Image.Resampling.LANCZOS,
                            )
                        elif max_side < 140:
                            scale = 160.0 / max_side
                            media = media.resize(
                                (max(1, int(round(ew * scale))), max(1, int(round(eh * scale)))),
                                Image.Resampling.LANCZOS,
                            )
                        photo = ImageTk.PhotoImage(media)
                        self._photo_refs.append(photo)
                        body = tk.Label(
                            bubble,
                            image=photo,
                            bg=t["card_in"],
                            bd=0,
                        )
                        body.pack(anchor="w")
                        time_text = f"이모티콘\n{item.timestamp}"
                else:
                    if item.is_photo:
                        display_text = (
                            f"📷 {item.text}"
                            if (item.text and "장" in item.text)
                            else "📷 사진을 보냈어요"
                        )
                    elif item.is_emoticon:
                        display_text = "😊 이모티콘을 보냈어요"
                    else:
                        display_text = item.text
                    body = tk.Label(
                        bubble,
                        text=display_text,
                        bg=t["card_in"],
                        fg=t["fg"],
                        font=(FONT_FAMILY, font_sz, "bold"),
                        justify="left",
                        wraplength=wrap_in,
                        anchor="w",
                    )
                    body.pack(anchor="w")
                    time_text = item.timestamp

                time_lbl = tk.Label(
                    content_row,
                    text=time_text,
                    bg=t["bg"],
                    fg=t["fg_muted"],
                    font=(FONT_FAMILY, 10),
                    justify="left",
                )
                time_lbl.pack(side="left", anchor="s", padx=(10, 0), pady=(0, 2))

                for w in (sender_lbl, content_row, bubble, body, time_lbl):
                    w.bind("<MouseWheel>", self._on_mousewheel)

        self.msg_list_frame.update_idletasks()
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self.canvas.yview_moveto(1.0)

    def _layout_on_target_monitor(self, show: bool = True) -> None:
        monitors = enumerate_monitors()
        mon = select_target_monitor(monitors, self.config.monitor_device)

        self.win.update_idletasks()
        list_req_h = self.msg_list_frame.winfo_reqheight()
        chrome_h = (
            (self.tab_bar.winfo_reqheight() if self._tab_bar_visible else self.accent_bar.winfo_reqheight())
            + self.header.winfo_reqheight()
            + self.reply_frame.winfo_reqheight()
            + self.status_lbl.winfo_reqheight()
            + 52
        )
        if self.config.dismiss_mode == "auto":
            chrome_h += 8

        desired_h = chrome_h + max(110, list_req_h + 12)
        width, height = compute_overlay_size(
            mon,
            self.config.card_width_ratio,
            self.config.card_height_ratio,
            self.config.custom_width,
            self.config.custom_height,
            desired_height=desired_h,
        )

        # Show scrollbar only when content exceeds available area
        avail_msg_h = max(80, height - chrome_h)
        if list_req_h > avail_msg_h:
            self.scrollbar.pack(side="right", fill="y")
        else:
            self.scrollbar.pack_forget()

        x, y = compute_overlay_position(
            mon,
            width,
            height,
            self.config.position_mode,
            self.config.custom_x,
            self.config.custom_y,
        )

        self.win.geometry(f"{width}x{height}+{x}+{y}")
        hwnd = self._ensure_hwnd()

        if show and not self._visible:
            self._visible = True
            set_window_no_activate_style(hwnd, True)
            self.win.deiconify()
            self.win.geometry(f"{width}x{height}+{x}+{y}")
            show_window_no_activate(hwnd, x, y, width, height)
            set_window_no_activate_style(hwnd, False)
        else:
            position_window_topmost_no_activate(hwnd, x, y, width, height)

        self.win.update_idletasks()
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self.canvas.yview_moveto(1.0)
        self._draw_progress_bar()
        self.resize_right.lift()
        self.resize_bottom.lift()
        self.resize_grip.lift()

    def _on_list_configure(self, event) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas_configure(self, event) -> None:
        self.canvas.itemconfigure(self.canvas_window_id, width=event.width)

    def _on_mousewheel(self, event) -> None:
        if self.msg_list_frame.winfo_reqheight() > self.canvas.winfo_height():
            delta = -1 if event.delta > 0 else 1
            self.canvas.yview_scroll(delta * 2, "units")

    # ------------------------------------------------------------------
    # Flash & Auto-Dismiss
    # ------------------------------------------------------------------
    def _flash_accent(self) -> None:
        t = self.theme
        if self._flash_after_id:
            try:
                self.root.after_cancel(self._flash_after_id)
            except Exception:
                pass

        steps = [t["accent_flash"], t["accent"], t["accent_flash"], t["accent"]]

        def _step(idx: int) -> None:
            if not self._visible or idx >= len(steps):
                self._flash_after_id = None
                return
            color = steps[idx]
            if (
                self._tab_bar_visible
                and self._active_tab_accent is not None
                and self._active_tab_accent.winfo_exists()
            ):
                self._active_tab_accent.configure(bg=color)
            else:
                self.accent_bar.configure(bg=color)
            self.outer.configure(highlightbackground=color)
            self._flash_after_id = self.root.after(140, _step, idx + 1)

        _step(0)

    def _reset_auto_dismiss(self) -> None:
        self._cancel_dismiss_timer()
        if self.config.dismiss_mode != "auto":
            return
        self._dismiss_total_ms = max(3000, self.config.auto_dismiss_seconds * 1000)
        self._dismiss_remaining_ms = self._dismiss_total_ms
        self._draw_progress_bar()
        self._tick_auto_dismiss()

    def _cancel_dismiss_timer(self) -> None:
        if self._dismiss_after_id:
            try:
                self.root.after_cancel(self._dismiss_after_id)
            except Exception:
                pass
            self._dismiss_after_id = None

    def _is_dismiss_paused(self) -> bool:
        if self._hovering or self._entry_focused or self._sending or self._dragging or self._resizing:
            return True
        if not self._has_placeholder and self.reply_entry.get().strip():
            return True
        return False

    # ------------------------------------------------------------------
    # Drag-to-resize handles
    # ------------------------------------------------------------------
    def _on_resize_start(self, event, mode: str) -> None:
        self._resizing = True
        self._resize_mode = mode
        self._resize_start_root = (int(event.x_root), int(event.y_root))
        self._resize_start_geom = (
            int(self.win.winfo_x()),
            int(self.win.winfo_y()),
            int(self.win.winfo_width()),
            int(self.win.winfo_height()),
        )

    def _on_resize_motion(self, event) -> None:
        if not self._resizing:
            return
        dx = int(event.x_root) - self._resize_start_root[0]
        dy = int(event.y_root) - self._resize_start_root[1]
        wx, wy, sw, sh = self._resize_start_geom
        cx, cy = wx + sw // 2, wy + sh // 2

        monitors = enumerate_monitors()
        mon = next((m for m in monitors if m.left <= cx < m.right and m.top <= cy < m.bottom), None)
        if mon is None:
            mon = select_target_monitor(monitors, self.config.monitor_device)

        max_w = max(380, mon.work_right - wx)
        max_h = max(240, mon.work_bottom - wy)
        new_w = max(380, min(sw + dx, max_w)) if "e" in self._resize_mode else sw
        new_h = max(240, min(sh + dy, max_h)) if "s" in self._resize_mode else sh

        self.win.geometry(f"{new_w}x{new_h}+{wx}+{wy}")
        self._draw_progress_bar()

    def _on_resize_end(self, event) -> None:
        if not self._resizing:
            return
        self._resizing = False
        self._resize_mode = ""

        self.win.update_idletasks()
        final_w = max(380, int(self.win.winfo_width()))
        final_h = max(240, int(self.win.winfo_height()))

        self.config.custom_width = final_w
        self.config.custom_height = final_h

        self._rebuild_message_cards()
        chrome_h = (
            (self.tab_bar.winfo_reqheight() if self._tab_bar_visible else self.accent_bar.winfo_reqheight())
            + self.header.winfo_reqheight()
            + self.reply_frame.winfo_reqheight()
            + self.status_lbl.winfo_reqheight()
            + 52
        )
        avail_msg_h = max(80, final_h - chrome_h)
        if self.msg_list_frame.winfo_reqheight() > avail_msg_h:
            self.scrollbar.pack(side="right", fill="y")
        else:
            self.scrollbar.pack_forget()
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self.canvas.yview_moveto(1.0)
        self._draw_progress_bar()
        self._update_tab_scroll()
        self._ensure_active_tab_visible()
        self.resize_right.lift()
        self.resize_bottom.lift()
        self.resize_grip.lift()

        if self.on_size_changed:
            self.on_size_changed(final_w, final_h)

        self._set_inline_status(f"크기가 저장됐어요 ({final_w}×{final_h}) ✓", kind="ok", auto_clear_ms=3000)

    # ------------------------------------------------------------------
    # Drag-to-move positioning
    # ------------------------------------------------------------------
    def _on_drag_start(self, event) -> None:
        self._drag_start_root = (int(event.x_root), int(event.y_root))
        self._drag_start_win = (int(self.win.winfo_x()), int(self.win.winfo_y()))
        self._dragging = False
        self._drag_moved = False

    def _on_drag_motion(self, event) -> None:
        dx = int(event.x_root) - self._drag_start_root[0]
        dy = int(event.y_root) - self._drag_start_root[1]
        if not self._drag_moved and abs(dx) < 4 and abs(dy) < 4:
            return
        self._dragging = True
        self._drag_moved = True
        new_x = self._drag_start_win[0] + dx
        new_y = self._drag_start_win[1] + dy
        self.win.geometry(f"+{new_x}+{new_y}")

    def _on_drag_end(self, event) -> None:
        if not self._drag_moved:
            self._dragging = False
            return
        self._dragging = False
        self._drag_moved = False

        self.win.update_idletasks()
        cur_x = int(self.win.winfo_x())
        cur_y = int(self.win.winfo_y())
        w = int(self.win.winfo_width())
        h = int(self.win.winfo_height())
        cx = cur_x + w // 2
        cy = cur_y + h // 2

        monitors = enumerate_monitors()
        mon = None
        for m in monitors:
            if m.left <= cx < m.right and m.top <= cy < m.bottom:
                mon = m
                break
        if mon is None:
            mon = select_target_monitor(monitors, self.config.monitor_device)

        rel_x = max(0, min(cur_x - mon.work_left, max(0, mon.work_width - w)))
        rel_y = max(0, min(cur_y - mon.work_top, max(0, mon.work_height - h)))
        abs_x = mon.work_left + rel_x
        abs_y = mon.work_top + rel_y

        hwnd = self._ensure_hwnd()
        self.win.geometry(f"{w}x{h}+{abs_x}+{abs_y}")
        position_window_topmost_no_activate(hwnd, abs_x, abs_y, w, h)

        self.config.monitor_device = mon.device
        self.config.position_mode = "custom"
        self.config.custom_x = rel_x
        self.config.custom_y = rel_y

        if self.on_position_changed:
            self.on_position_changed(mon.device, rel_x, rel_y)

        self._set_inline_status("현재 위치가 저장됐어요 ✓", kind="ok", auto_clear_ms=3000)

    def _tick_auto_dismiss(self) -> None:
        if not self._visible or self.config.dismiss_mode != "auto":
            self._dismiss_after_id = None
            return
        if not self._is_dismiss_paused():
            self._dismiss_remaining_ms -= 50
            self._draw_progress_bar()
            if self._dismiss_remaining_ms <= 0:
                self.dismiss()
                return
        self._dismiss_after_id = self.root.after(50, self._tick_auto_dismiss)

    def _draw_progress_bar(self) -> None:
        if self.config.dismiss_mode != "auto":
            return
        w = self.progress_canvas.winfo_width()
        if w <= 2 or self._dismiss_total_ms <= 0:
            return
        ratio = max(0.0, min(1.0, self._dismiss_remaining_ms / self._dismiss_total_ms))
        self.progress_canvas.coords(self.progress_rect, 0, 0, int(w * ratio), 5)

    def _on_enter(self, event) -> None:
        self._hovering = True

    def _on_leave(self, event) -> None:
        x, y = self.win.winfo_pointerxy()
        wx, wy = self.win.winfo_rootx(), self.win.winfo_rooty()
        ww, wh = self.win.winfo_width(), self.win.winfo_height()
        if not (wx <= x <= wx + ww and wy <= y <= wy + wh):
            self._hovering = False

    # ------------------------------------------------------------------
    # Placeholder, Reply & Open KakaoTalk
    # ------------------------------------------------------------------
    def _show_placeholder(self) -> None:
        self._has_placeholder = True
        self.reply_entry.delete(0, "end")
        self.reply_entry.insert(0, PLACEHOLDER_TEXT)
        self.reply_entry.configure(fg=self.theme["entry_placeholder"])

    def _clear_placeholder(self) -> None:
        if self._has_placeholder:
            self._has_placeholder = False
            self.reply_entry.delete(0, "end")
            self.reply_entry.configure(fg=self.theme["entry_fg"])

    def _on_entry_click(self, event) -> None:
        hwnd = self._ensure_hwnd()
        force_activate_overlay(hwnd)
        self._clear_placeholder()
        self.win.focus_force()
        self.reply_entry.focus_force()
        self.root.after(10, lambda: self._visible and self.reply_entry.focus_force())

    def _on_entry_focus_in(self, event) -> None:
        self._entry_focused = True
        self._clear_placeholder()
        self.entry_wrap.configure(highlightbackground=self.theme["accent"])

    def _on_entry_focus_out(self, event) -> None:
        self._entry_focused = False
        self.entry_wrap.configure(highlightbackground=self.theme["card_in_border"])
        if not self.reply_entry.get().strip():
            self._show_placeholder()

    def _on_entry_key(self, event) -> None:
        if self._visible and self.config.dismiss_mode == "auto":
            self._dismiss_remaining_ms = self._dismiss_total_ms
            self._draw_progress_bar()

    def _set_inline_status(self, text: str, kind: str = "muted", auto_clear_ms: int = 4000) -> None:
        t = self.theme
        color = t["ok"] if kind == "ok" else (t["err"] if kind == "err" else t["fg_muted"])
        self.status_lbl.configure(text=text, fg=color, bg=t["bg"])
        if self._status_clear_after_id:
            try:
                self.root.after_cancel(self._status_clear_after_id)
            except Exception:
                pass
        if auto_clear_ms > 0:
            self._status_clear_after_id = self.root.after(
                auto_clear_ms, lambda: self.status_lbl.configure(text="")
            )

    def _on_open_kakao(self) -> None:
        target = self._active_room or self.config.target_name
        ok, msg = focus_kakao_chatroom(target)
        self._set_inline_status(msg, kind="ok" if ok else "err", auto_clear_ms=4500)

    def _on_send_reply(self, event=None) -> None:
        if self._sending or self._has_placeholder:
            return
        text = self.reply_entry.get().strip()
        if not text:
            return
        target = self._active_room or self.config.target_name or (self._items[-1].room_name if self._items else "")
        if not target:
            self._set_inline_status("설정에서 감시할 채팅방 이름을 먼저 추가해 주세요.", kind="err")
            return

        self._sending = True
        self.send_btn.configure(state="disabled", text="전송 중...")

        # Notify monitor before sending so our own reply never triggers an incoming alert
        if self.on_self_reply:
            try:
                self.on_self_reply(text, target)
            except TypeError:
                self.on_self_reply(text)

        # Grant foreground transfer permission on the UI thread before spawning the worker
        allow_set_foreground()

        def _worker() -> None:
            ok, message = send_reply_to_chatroom(target, text)
            self.root.after(0, lambda: self._finish_send_reply(text, ok, message, target_room=target))

        threading.Thread(target=_worker, daemon=True).start()

    def _finish_send_reply(
        self, text: str, ok: bool, message: str, target_room: Optional[str] = None
    ) -> None:
        self._sending = False
        self.send_btn.configure(state="normal", text="보내기")
        room = target_room or self._active_room or self.config.target_name or "알림"
        if ok:
            if self._active_room == room:
                self.reply_entry.delete(0, "end")
            self._room_drafts[room] = ""
            self.append_self_reply(text, room_name=room)
            self._set_inline_status(message, kind="ok", auto_clear_ms=3000)
            self._reset_auto_dismiss()
            if self._visible and self._active_room == room:
                self.reply_entry.focus_force()
        else:
            self._set_inline_status(message, kind="err", auto_clear_ms=6000)

    def append_self_reply(self, text: str, room_name: Optional[str] = None) -> None:
        room = room_name or self._active_room or self.config.target_name or "알림"
        item = OverlayItem(
            sender="나",
            text=text,
            timestamp=current_korean_time(),
            is_self=True,
            room_name=room,
        )
        bucket = self._room_items.setdefault(room, [])
        bucket.append(item)
        if len(bucket) > 40:
            self._room_items[room] = bucket[-40:]
        self._last_room_items = {k: list(v) for k, v in self._room_items.items()}
        self._last_active_room = self._active_room
        if room == self._active_room:
            self._active_items()
            self._update_header(room)
            self._rebuild_message_cards()
            if self._visible:
                self._layout_on_target_monitor(show=False)
