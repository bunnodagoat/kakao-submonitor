"""Neutral scrollable settings and diagnostics UI for KakaoSubMonitor."""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk
from typing import Callable, Optional

import numpy as np

from config import MAX_TARGET_ROOMS, AppConfig
from kakao_monitor import (
    _capture_chat_list,
    extract_emoticon_crop,
    extract_photo_crop,
    get_last_media_diag,
    parse_kakao_copied_chat,
)
from ocr_engine import WindowsOcrEngine
from paths import log_path
from uia_reader import WindowsUiaReader
from version import APP_DISPLAY_NAME, __version__
from win32_utils import (
    MonitorInfo,
    diagnose_chatroom_copy,
    enumerate_monitors,
    find_kakao_chatroom,
    is_window_minimized,
    list_kakao_windows,
    list_open_kakao_chatrooms,
    list_window_children,
    select_target_monitor,
)

FONT_FAMILY = "Malgun Gothic"

THEME_LABELS = [
    ("kakao_dark", "카카오 다크 (기본)"),
    ("slate_dark", "슬레이트 다크"),
    ("clean_light", "클린 라이트"),
]

POSITION_LABELS = [
    ("center", "중앙 (기본)"),
    ("top_center", "상단 중앙"),
    ("bottom_center", "하단 중앙"),
    ("top_left", "좌측 상단"),
    ("top_right", "우측 상단"),
    ("bottom_left", "좌측 하단"),
    ("bottom_right", "우측 하단"),
    ("custom", "직접 지정 (드래그)"),
]

BG = "#1A1B1E"
CARD = "#25262B"
INPUT_BG = "#141518"
FG = "#F4F5F7"
MUTED = "#AEB3BE"
ACCENT = "#FEE500"
BORDER = "#3B3E47"


class SettingsWindow:
    """Modern neutral Korean settings window that hides to the system tray on close."""

    def __init__(
        self,
        root: tk.Tk,
        config: AppConfig,
        ocr_engine: WindowsOcrEngine,
        on_save: Callable[[AppConfig], None],
        on_test_alert: Callable[[AppConfig], None],
        uia_reader: Optional[WindowsUiaReader] = None,
    ) -> None:
        self.root = root
        self.config = AppConfig.from_dict(config.to_dict())
        self.ocr_engine = ocr_engine
        self.uia_reader = uia_reader
        self.on_save = on_save
        self.on_test_alert = on_test_alert

        self._monitors: list[MonitorInfo] = []
        self._monitor_map: dict[str, str] = {}
        self._theme_label_to_key = {lbl: key for key, lbl in THEME_LABELS}
        self._theme_key_to_label = {key: lbl for key, lbl in THEME_LABELS}
        self._pos_label_to_key = {lbl: key for key, lbl in POSITION_LABELS}
        self._pos_key_to_label = {key: lbl for key, lbl in POSITION_LABELS}
        self._custom_x: Optional[int] = config.custom_x
        self._custom_y: Optional[int] = config.custom_y
        self._custom_width: Optional[int] = config.custom_width
        self._custom_height: Optional[int] = config.custom_height
        self._size_slider_dirty = False

        self._build_window()
        self._load_into_widgets(self.config)

    def _build_window(self) -> None:
        self.win = tk.Toplevel(self.root)
        self.win.title(f"{APP_DISPLAY_NAME} — 설정")
        self.win.geometry("640x780")
        self.win.minsize(590, 640)
        self.win.configure(bg=BG)
        self.win.protocol("WM_DELETE_WINDOW", self.hide)
        self.win.withdraw()

        style = ttk.Style(self.win)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(
            "App.TCombobox",
            fieldbackground="#2E3038",
            background="#3A3D47",
            foreground="#FFFFFF",
        )

        # Header banner
        banner = tk.Frame(self.win, bg="#22242A", padx=24, pady=15)
        banner.pack(fill="x")
        title_row = tk.Frame(banner, bg="#22242A")
        title_row.pack(fill="x")
        tk.Label(
            title_row,
            text=f"● {APP_DISPLAY_NAME}",
            font=(FONT_FAMILY, 16, "bold"),
            bg="#22242A",
            fg=ACCENT,
        ).pack(side="left")
        tk.Label(
            title_row,
            text=f"v{__version__}",
            font=(FONT_FAMILY, 9, "bold"),
            bg="#2F323B",
            fg=MUTED,
            padx=8,
            pady=2,
        ).pack(side="right")
        tk.Label(
            banner,
            text="지정한 카카오톡 채팅방의 메시지를 서브 모니터에 크게 띄우고 바로 답장할 수 있습니다.",
            font=(FONT_FAMILY, 9),
            bg="#22242A",
            fg=MUTED,
        ).pack(anchor="w", pady=(4, 0))

        self.status_banner = tk.Label(
            self.win,
            text="상태: 준비 중...",
            font=(FONT_FAMILY, 9),
            bg="#141518",
            fg=MUTED,
            anchor="w",
            padx=24,
            pady=6,
        )
        self.status_banner.pack(fill="x")

        # Footer (fixed at bottom)
        footer = tk.Frame(self.win, bg="#22242A", padx=22, pady=12)
        footer.pack(fill="x", side="bottom")
        self._make_small_btn(footer, "카카오톡 창 진단", self._open_diagnostics).pack(side="left")
        tk.Label(
            footer,
            text=f"v{__version__}",
            bg="#22242A",
            fg="#7A808D",
            font=(FONT_FAMILY, 9),
        ).pack(side="left", padx=(12, 0))
        tk.Button(
            footer,
            text="저장 및 적용",
            font=(FONT_FAMILY, 10, "bold"),
            bg=ACCENT,
            fg="#191600",
            activebackground="#FFF06A",
            activeforeground="#191600",
            bd=0,
            padx=18,
            pady=8,
            cursor="hand2",
            command=self._on_save_click,
        ).pack(side="right")
        tk.Button(
            footer,
            text="테스트 알림",
            font=(FONT_FAMILY, 10, "bold"),
            bg="#343741",
            fg=FG,
            activebackground="#444854",
            activeforeground="#FFFFFF",
            bd=0,
            padx=16,
            pady=8,
            cursor="hand2",
            command=self._on_test_click,
        ).pack(side="right", padx=(0, 8))

        # Scrollable main body
        scroll_wrap = tk.Frame(self.win, bg=BG)
        scroll_wrap.pack(fill="both", expand=True)

        self._canvas = tk.Canvas(scroll_wrap, bg=BG, bd=0, highlightthickness=0)
        vbar = tk.Scrollbar(scroll_wrap, orient="vertical", command=self._canvas.yview, width=10)
        self._canvas.configure(yscrollcommand=vbar.set)
        vbar.pack(side="right", fill="y")
        self._canvas.pack(side="left", fill="both", expand=True)

        body = tk.Frame(self._canvas, bg=BG, padx=20, pady=12)
        self._body_win_id = self._canvas.create_window((0, 0), window=body, anchor="nw")
        body.bind("<Configure>", lambda _e: self._canvas.configure(scrollregion=self._canvas.bbox("all")))
        self._canvas.bind(
            "<Configure>",
            lambda e: self._canvas.itemconfigure(self._body_win_id, width=e.width),
        )
        self.win.bind_all("<MouseWheel>", self._on_mousewheel, add="+")

        # ---- Section 1: Monitored Chatrooms ----
        sec1 = self._make_section(body, f"1. 알림 받을 채팅방 (최대 {MAX_TARGET_ROOMS}개)")

        row1 = tk.Frame(sec1, bg=CARD)
        row1.pack(fill="x", pady=(0, 6))
        self.target_var = tk.StringVar()
        self.target_entry = tk.Entry(
            row1,
            textvariable=self.target_var,
            font=(FONT_FAMILY, 10),
            bg=INPUT_BG,
            fg=FG,
            insertbackground="#FFFFFF",
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=ACCENT,
        )
        self.target_entry.pack(side="left", fill="x", expand=True, ipady=4, padx=(0, 8))
        self.target_entry.bind("<Return>", lambda _e: self._add_target_from_entry())
        self._make_small_btn(row1, "추가", self._add_target_from_entry).pack(side="right")

        row1b = tk.Frame(sec1, bg=CARD)
        row1b.pack(fill="x", pady=(0, 8))
        tk.Label(row1b, text="열린 카톡방", bg=CARD, fg=MUTED, font=(FONT_FAMILY, 9), width=10, anchor="w").pack(side="left")
        self.chatroom_combo = ttk.Combobox(row1b, state="readonly", font=(FONT_FAMILY, 9))
        self.chatroom_combo.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.chatroom_combo.bind("<<ComboboxSelected>>", self._on_chatroom_picked)
        self._make_small_btn(row1b, "불러오기", self._refresh_chatrooms).pack(side="right")

        list_row = tk.Frame(sec1, bg=CARD)
        list_row.pack(fill="x")
        self.rooms_listbox = tk.Listbox(
            list_row,
            height=4,
            bg=INPUT_BG,
            fg=FG,
            selectbackground="#3A4150",
            selectforeground="#FFFFFF",
            highlightthickness=1,
            highlightbackground=BORDER,
            relief="flat",
            font=(FONT_FAMILY, 10),
        )
        self.rooms_listbox.pack(side="left", fill="x", expand=True, padx=(0, 8))
        btn_col = tk.Frame(list_row, bg=CARD)
        btn_col.pack(side="right", fill="y")
        self._make_small_btn(btn_col, "선택 삭제", self._remove_selected_room).pack(fill="x", pady=(0, 6))
        self._make_small_btn(btn_col, "전체 비우기", self._clear_rooms).pack(fill="x")

        # ---- Section 2: Monitor & Display ----
        sec2 = self._make_section(body, "2. 모니터 & 표시 스타일")

        row_mon = tk.Frame(sec2, bg=CARD)
        row_mon.pack(fill="x", pady=(0, 8))
        tk.Label(row_mon, text="표시 모니터", bg=CARD, fg=FG, font=(FONT_FAMILY, 10, "bold"), width=12, anchor="w").pack(side="left")
        self.monitor_var = tk.StringVar()
        self.monitor_combo = ttk.Combobox(row_mon, textvariable=self.monitor_var, state="readonly", font=(FONT_FAMILY, 9))
        self.monitor_combo.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self._make_small_btn(row_mon, "새로고침", self._refresh_monitors).pack(side="right")

        row_pos = tk.Frame(sec2, bg=CARD)
        row_pos.pack(fill="x", pady=(0, 2))
        tk.Label(row_pos, text="표시 위치", bg=CARD, fg=FG, font=(FONT_FAMILY, 10, "bold"), width=12, anchor="w").pack(side="left")
        self.position_var = tk.StringVar()
        self.position_combo = ttk.Combobox(
            row_pos,
            textvariable=self.position_var,
            values=[lbl for _, lbl in POSITION_LABELS],
            state="readonly",
            font=(FONT_FAMILY, 10),
        )
        self.position_combo.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.position_combo.bind("<<ComboboxSelected>>", self._on_position_selected)
        self._make_small_btn(row_pos, "중앙 초기화", self._reset_position).pack(side="right")

        self.position_hint_lbl = tk.Label(
            sec2,
            text="※ 알림창 상단을 마우스로 드래그하면 원하는 위치에 고정됩니다",
            bg=CARD,
            fg=MUTED,
            font=(FONT_FAMILY, 9),
            anchor="w",
        )
        self.position_hint_lbl.pack(fill="x", pady=(0, 8))

        row_theme = tk.Frame(sec2, bg=CARD)
        row_theme.pack(fill="x", pady=(0, 8))
        tk.Label(row_theme, text="테마", bg=CARD, fg=FG, font=(FONT_FAMILY, 10, "bold"), width=12, anchor="w").pack(side="left")
        self.theme_var = tk.StringVar()
        self.theme_combo = ttk.Combobox(
            row_theme,
            textvariable=self.theme_var,
            values=[lbl for _, lbl in THEME_LABELS],
            state="readonly",
            font=(FONT_FAMILY, 10),
        )
        self.theme_combo.pack(side="left", fill="x", expand=True)

        self.font_size_var = tk.IntVar(value=26)
        self.font_lbl = self._make_slider_row(sec2, "글자 크기", self.font_size_var, 18, 44, "pt")

        self.width_pct_var = tk.IntVar(value=68)
        self.width_lbl = self._make_slider_row(
            sec2, "카드 너비", self.width_pct_var, 25, 95, "%",
            on_change=self._mark_size_slider_dirty,
        )

        self.height_pct_var = tk.IntVar(value=76)
        self.height_lbl = self._make_slider_row(
            sec2, "카드 최대 높이", self.height_pct_var, 25, 95, "%",
            on_change=self._mark_size_slider_dirty,
        )

        size_hint_row = tk.Frame(sec2, bg=CARD)
        size_hint_row.pack(fill="x", pady=(1, 4))
        self.size_hint_lbl = tk.Label(
            size_hint_row,
            text="※ 알림창 우측·하단 테두리나 모서리(◢)를 드래그해 크기를 조절할 수 있어요",
            bg=CARD,
            fg=MUTED,
            font=(FONT_FAMILY, 9),
            anchor="w",
        )
        self.size_hint_lbl.pack(side="left", fill="x", expand=True)
        self._make_small_btn(size_hint_row, "크기 초기화", self._reset_size).pack(side="right", padx=(8, 0))

        self.opacity_pct_var = tk.IntVar(value=96)
        self.opacity_lbl = self._make_slider_row(sec2, "투명도", self.opacity_pct_var, 75, 100, "%")

        # ---- Section 3: Dismiss, Keyword Filter, DND & Autostart ----
        sec3 = self._make_section(body, "3. 알림 닫힘 & 필터 / 방해 금지")

        self.dismiss_mode_var = tk.StringVar(value="manual")
        row_d = tk.Frame(sec3, bg=CARD)
        row_d.pack(fill="x", pady=(0, 8))
        tk.Radiobutton(
            row_d,
            text="직접 닫을 때까지 유지",
            variable=self.dismiss_mode_var,
            value="manual",
            bg=CARD, fg=FG, selectcolor=INPUT_BG,
            activebackground=CARD, activeforeground=FG,
            font=(FONT_FAMILY, 10),
            command=self._update_dismiss_state,
        ).pack(side="left", padx=(0, 14))
        tk.Radiobutton(
            row_d,
            text="자동 닫힘",
            variable=self.dismiss_mode_var,
            value="auto",
            bg=CARD, fg=FG, selectcolor=INPUT_BG,
            activebackground=CARD, activeforeground=FG,
            font=(FONT_FAMILY, 10),
            command=self._update_dismiss_state,
        ).pack(side="left", padx=(0, 6))
        self.auto_sec_var = tk.IntVar(value=12)
        self.auto_sec_spin = tk.Spinbox(
            row_d, from_=3, to=120, width=5,
            textvariable=self.auto_sec_var,
            font=(FONT_FAMILY, 10),
            bg=INPUT_BG, fg=FG, buttonbackground="#3A3D47",
            relief="flat",
        )
        self.auto_sec_spin.pack(side="left")
        tk.Label(row_d, text="초 후", bg=CARD, fg=MUTED, font=(FONT_FAMILY, 9)).pack(side="left", padx=(6, 0))

        row_kw = tk.Frame(sec3, bg=CARD)
        row_kw.pack(fill="x", pady=(0, 8))
        tk.Label(row_kw, text="키워드 필터", bg=CARD, fg=FG, font=(FONT_FAMILY, 10, "bold"), width=12, anchor="w").pack(side="left")
        self.keywords_var = tk.StringVar()
        tk.Entry(
            row_kw,
            textvariable=self.keywords_var,
            font=(FONT_FAMILY, 10),
            bg=INPUT_BG, fg=FG, insertbackground="#FFFFFF",
            relief="flat", highlightthickness=1,
            highlightbackground=BORDER, highlightcolor=ACCENT,
        ).pack(side="left", fill="x", expand=True, ipady=3)
        tk.Label(
            sec3,
            text="※ 쉼표(,)로 구분해 입력하면 해당 단어가 포함된 메시지만 알림이 뜹니다. 비워두면 전체 알림.",
            bg=CARD, fg=MUTED, font=(FONT_FAMILY, 8), anchor="w",
        ).pack(fill="x", pady=(0, 8))

        row_dnd = tk.Frame(sec3, bg=CARD)
        row_dnd.pack(fill="x", pady=(0, 6))
        self.dnd_enabled_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            row_dnd,
            text="방해 금지 시간",
            variable=self.dnd_enabled_var,
            bg=CARD, fg=FG, selectcolor=INPUT_BG,
            activebackground=CARD, activeforeground=FG,
            font=(FONT_FAMILY, 10),
            command=self._update_dnd_state,
        ).pack(side="left", padx=(0, 10))
        self.dnd_start_var = tk.StringVar(value="23:00")
        self.dnd_start_entry = tk.Entry(
            row_dnd, textvariable=self.dnd_start_var, width=7,
            font=(FONT_FAMILY, 10), justify="center",
            bg=INPUT_BG, fg=FG, insertbackground="#FFFFFF",
            relief="flat", highlightthickness=1, highlightbackground=BORDER,
        )
        self.dnd_start_entry.pack(side="left", ipady=2)
        tk.Label(row_dnd, text=" ~ ", bg=CARD, fg=MUTED, font=(FONT_FAMILY, 10)).pack(side="left")
        self.dnd_end_var = tk.StringVar(value="08:00")
        self.dnd_end_entry = tk.Entry(
            row_dnd, textvariable=self.dnd_end_var, width=7,
            font=(FONT_FAMILY, 10), justify="center",
            bg=INPUT_BG, fg=FG, insertbackground="#FFFFFF",
            relief="flat", highlightthickness=1, highlightbackground=BORDER,
        )
        self.dnd_end_entry.pack(side="left", ipady=2)
        tk.Label(row_dnd, text="(24시간 형식, 예: 23:00 ~ 08:00)", bg=CARD, fg=MUTED, font=(FONT_FAMILY, 8)).pack(side="left", padx=(8, 0))

        self.auto_start_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            sec3,
            text="Windows 시작 시 자동 실행 (로그인 후 트레이로 실행)",
            variable=self.auto_start_var,
            bg=CARD, fg=FG, selectcolor=INPUT_BG,
            activebackground=CARD, activeforeground=FG,
            font=(FONT_FAMILY, 10),
        ).pack(anchor="w", pady=(2, 0))

        # ---- Section 4: Detection ----
        sec4 = self._make_section(body, "4. 메시지 감지 방식")
        self.watch_chat_var = tk.BooleanVar(value=True)
        self.watch_popup_var = tk.BooleanVar(value=True)
        self.suppress_focus_var = tk.BooleanVar(value=True)
        self.read_mode_var = tk.StringVar(value="copy")

        for text, var in [
            ("열려있는 채팅방 감시 (추천 — 채팅방을 따로 열어둘 때)", self.watch_chat_var),
            ("카카오톡 알림 팝업 감시 (채팅방이 닫혀있어도 감지)", self.watch_popup_var),
            ("해당 채팅방을 직접 보고 있을 때는 알림 숨기기", self.suppress_focus_var),
        ]:
            tk.Checkbutton(
                sec4,
                text=text,
                variable=var,
                bg=CARD, fg=FG, selectcolor=INPUT_BG,
                activebackground=CARD, activeforeground=FG,
                font=(FONT_FAMILY, 10),
            ).pack(anchor="w", pady=2)

        row_rm = tk.Frame(sec4, bg=CARD)
        row_rm.pack(fill="x", pady=(6, 0))
        tk.Label(row_rm, text="채팅방 읽기 엔진:", bg=CARD, fg=MUTED, font=(FONT_FAMILY, 9)).pack(side="left", padx=(0, 8))
        for text, val in [
            ("원문 복사 (정확도 100%, 추천)", "copy"),
            ("접근성(UIA)", "uia"),
            ("OCR (비간섭)", "ocr"),
        ]:
            tk.Radiobutton(
                row_rm,
                text=text,
                variable=self.read_mode_var,
                value=val,
                bg=CARD, fg=FG, selectcolor=INPUT_BG,
                activebackground=CARD, activeforeground=FG,
                font=(FONT_FAMILY, 9),
            ).pack(side="left", padx=(0, 10))

    # ------------------------------------------------------------------
    # Widget builders & helpers
    # ------------------------------------------------------------------
    def _on_mousewheel(self, event) -> None:
        if not self.win.winfo_viewable():
            return
        w = self.win.winfo_containing(event.x_root, event.y_root)
        if w is not None and str(w).startswith(str(self.win)):
            self._canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _make_section(self, parent: tk.Widget, title: str) -> tk.Frame:
        wrap = tk.Frame(parent, bg=CARD, padx=16, pady=12, highlightthickness=1, highlightbackground=BORDER)
        wrap.pack(fill="x", pady=(0, 10))
        tk.Label(wrap, text=title, bg=CARD, fg=ACCENT, font=(FONT_FAMILY, 10, "bold"), anchor="w").pack(fill="x", pady=(0, 8))
        return wrap

    def _make_small_btn(self, parent: tk.Widget, text: str, command: Callable[[], None]) -> tk.Button:
        return tk.Button(
            parent,
            text=text,
            font=(FONT_FAMILY, 9),
            bg="#343741",
            fg=FG,
            activebackground="#444854",
            activeforeground="#FFFFFF",
            bd=0,
            padx=10,
            pady=5,
            cursor="hand2",
            command=command,
        )

    def _make_slider_row(
        self,
        parent: tk.Widget,
        label: str,
        var: tk.IntVar,
        lo: int,
        hi: int,
        unit: str,
        on_change: Optional[Callable[[], None]] = None,
    ) -> tk.Label:
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x", pady=2)
        tk.Label(row, text=label, bg=CARD, fg=FG, font=(FONT_FAMILY, 10), width=13, anchor="w").pack(side="left")
        val_lbl = tk.Label(row, text=f"{var.get()}{unit}", bg=CARD, fg=ACCENT, font=(FONT_FAMILY, 9, "bold"), width=6, anchor="e")

        def _on_scale(v: str) -> None:
            iv = int(round(float(v)))
            var.set(iv)
            val_lbl.configure(text=f"{iv}{unit}")
            if on_change is not None:
                on_change()

        scale = tk.Scale(
            row,
            from_=lo,
            to=hi,
            orient="horizontal",
            variable=var,
            showvalue=False,
            bg=CARD,
            fg=FG,
            troughcolor=INPUT_BG,
            activebackground=ACCENT,
            highlightthickness=0,
            bd=0,
            command=_on_scale,
        )
        scale.pack(side="left", fill="x", expand=True, padx=(4, 8))
        val_lbl.pack(side="right")
        return val_lbl

    # ------------------------------------------------------------------
    # Room list actions
    # ------------------------------------------------------------------
    def _current_rooms(self) -> list[str]:
        return [str(x).strip() for x in self.rooms_listbox.get(0, "end") if str(x).strip()]

    def _add_room(self, name: str) -> None:
        cleaned = (name or "").strip()
        if not cleaned:
            return
        existing = self._current_rooms()
        if any(r.lower() == cleaned.lower() for r in existing):
            self.set_status(f"'{cleaned}' 채팅방은 이미 목록에 있습니다.")
            return
        if len(existing) >= MAX_TARGET_ROOMS:
            messagebox.showwarning(
                "최대 개수 초과",
                f"채팅방은 최대 {MAX_TARGET_ROOMS}개까지 등록할 수 있습니다.",
                parent=self.win,
            )
            return
        self.rooms_listbox.insert("end", cleaned)
        self.set_status(f"'{cleaned}' 채팅방을 목록에 추가했습니다.")

    def _add_target_from_entry(self) -> None:
        name = self.target_var.get().strip()
        if not name:
            return
        self._add_room(name)
        self.target_var.set("")

    def _remove_selected_room(self) -> None:
        sel = list(self.rooms_listbox.curselection())
        for idx in reversed(sel):
            self.rooms_listbox.delete(idx)

    def _clear_rooms(self) -> None:
        self.rooms_listbox.delete(0, "end")

    # ------------------------------------------------------------------
    # Config load / collect
    # ------------------------------------------------------------------
    def _load_into_widgets(self, cfg: AppConfig) -> None:
        self.rooms_listbox.delete(0, "end")
        for r in cfg.target_names:
            self.rooms_listbox.insert("end", r)
        self._refresh_monitors(preferred_device=cfg.monitor_device)
        self._custom_x = cfg.custom_x
        self._custom_y = cfg.custom_y
        self._custom_width = cfg.custom_width
        self._custom_height = cfg.custom_height
        self._size_slider_dirty = False
        self.position_var.set(self._pos_key_to_label.get(cfg.position_mode, POSITION_LABELS[0][1]))
        self._update_position_hint()
        self._update_size_hint()
        self.theme_var.set(self._theme_key_to_label.get(cfg.theme, THEME_LABELS[0][1]))
        self.font_size_var.set(cfg.font_size)
        self.font_lbl.configure(text=f"{cfg.font_size}pt")
        w_pct = int(round(cfg.card_width_ratio * 100))
        h_pct = int(round(cfg.card_height_ratio * 100))
        self.width_pct_var.set(w_pct)
        self.width_lbl.configure(text=f"{w_pct}%")
        self.height_pct_var.set(h_pct)
        self.height_lbl.configure(text=f"{h_pct}%")
        o_pct = int(round(cfg.opacity * 100))
        self.opacity_pct_var.set(o_pct)
        self.opacity_lbl.configure(text=f"{o_pct}%")
        self.dismiss_mode_var.set(cfg.dismiss_mode)
        self.auto_sec_var.set(cfg.auto_dismiss_seconds)
        self._update_dismiss_state()
        self.keywords_var.set(", ".join(cfg.keyword_filter))
        self.dnd_enabled_var.set(cfg.dnd_enabled)
        self.dnd_start_var.set(cfg.dnd_start)
        self.dnd_end_var.set(cfg.dnd_end)
        self._update_dnd_state()
        self.auto_start_var.set(cfg.auto_start)
        self.watch_chat_var.set(cfg.watch_open_chatroom)
        self.watch_popup_var.set(cfg.watch_popup)
        self.suppress_focus_var.set(cfg.suppress_when_focused)
        self.read_mode_var.set(cfg.chatroom_read_mode)

    def _collect_config(self) -> AppConfig:
        rooms = self._current_rooms()
        pending = self.target_var.get().strip()
        if pending and not any(r.lower() == pending.lower() for r in rooms):
            rooms.append(pending)
        mon_label = self.monitor_var.get()
        mon_device = self._monitor_map.get(mon_label, self.config.monitor_device)
        pos_mode = self._pos_label_to_key.get(self.position_var.get(), "center")
        theme_key = self._theme_label_to_key.get(self.theme_var.get(), "kakao_dark")
        custom_w = None if self._size_slider_dirty else self._custom_width
        custom_h = None if self._size_slider_dirty else self._custom_height
        return AppConfig(
            target_names=rooms,
            monitor_device=mon_device,
            position_mode=pos_mode,
            custom_x=self._custom_x,
            custom_y=self._custom_y,
            theme=theme_key,
            font_size=int(self.font_size_var.get()),
            card_width_ratio=int(self.width_pct_var.get()) / 100.0,
            card_height_ratio=int(self.height_pct_var.get()) / 100.0,
            custom_width=custom_w,
            custom_height=custom_h,
            opacity=int(self.opacity_pct_var.get()) / 100.0,
            dismiss_mode=self.dismiss_mode_var.get(),
            auto_dismiss_seconds=int(self.auto_sec_var.get()),
            watch_open_chatroom=bool(self.watch_chat_var.get()),
            watch_popup=bool(self.watch_popup_var.get()),
            chatroom_read_mode=self.read_mode_var.get(),
            suppress_when_focused=bool(self.suppress_focus_var.get()),
            poll_interval_ms=self.config.poll_interval_ms,
            keyword_filter=[k.strip() for k in self.keywords_var.get().split(",") if k.strip()],
            dnd_enabled=bool(self.dnd_enabled_var.get()),
            dnd_start=self.dnd_start_var.get().strip(),
            dnd_end=self.dnd_end_var.get().strip(),
            auto_start=bool(self.auto_start_var.get()),
        ).normalize()

    def _refresh_monitors(self, preferred_device: str = "") -> None:
        self._monitors = enumerate_monitors()
        self._monitor_map = {m.label: m.device for m in self._monitors}
        labels = [m.label for m in self._monitors]
        self.monitor_combo.configure(values=labels)
        target = select_target_monitor(self._monitors, preferred_device or self.config.monitor_device)
        if target.label in labels:
            self.monitor_var.set(target.label)
        elif labels:
            self.monitor_var.set(labels[0])

    def _refresh_chatrooms(self) -> None:
        rooms = list_open_kakao_chatrooms()
        titles = [r.title for r in rooms]
        self.chatroom_combo.configure(values=titles)
        if titles:
            self.chatroom_combo.set(titles[0])
            self.set_status(f"열린 카카오톡 채팅방 {len(titles)}개를 찾았습니다.")
        else:
            self.chatroom_combo.set("")
            messagebox.showinfo(
                "열린 채팅방 없음",
                "현재 따로 열려있는 카카오톡 채팅방 창을 찾지 못했습니다.\n"
                "카카오톡에서 감시할 채팅방을 더블클릭해 열어두거나, 이름을 직접 입력해 주세요.",
                parent=self.win,
            )

    def _on_chatroom_picked(self, event=None) -> None:
        picked = self.chatroom_combo.get().strip()
        if picked:
            self._add_room(picked)

    def _update_dismiss_state(self) -> None:
        state = "normal" if self.dismiss_mode_var.get() == "auto" else "disabled"
        self.auto_sec_spin.configure(state=state)

    def _update_dnd_state(self) -> None:
        state = "normal" if self.dnd_enabled_var.get() else "disabled"
        self.dnd_start_entry.configure(state=state)
        self.dnd_end_entry.configure(state=state)

    def _update_position_hint(self) -> None:
        pos_mode = self._pos_label_to_key.get(self.position_var.get(), "center")
        if pos_mode == "custom" and self._custom_x is not None and self._custom_y is not None:
            self.position_hint_lbl.configure(
                text=f"저장된 위치: X={self._custom_x}, Y={self._custom_y} (알림창 상단을 드래그해 변경 가능)"
            )
        else:
            self.position_hint_lbl.configure(
                text="※ 알림창 상단을 마우스로 드래그하면 원하는 위치에 고정됩니다"
            )

    def _on_position_selected(self, event=None) -> None:
        self._update_position_hint()

    def _reset_position(self) -> None:
        self._custom_x = None
        self._custom_y = None
        self.position_var.set(self._pos_key_to_label["center"])
        self._update_position_hint()
        self._on_save_click()

    def sync_position(
        self,
        monitor_device: str,
        position_mode: str,
        custom_x: Optional[int],
        custom_y: Optional[int],
    ) -> None:
        self.config.monitor_device = monitor_device
        self.config.position_mode = position_mode
        self.config.custom_x = custom_x
        self.config.custom_y = custom_y
        self._custom_x = custom_x
        self._custom_y = custom_y
        self._refresh_monitors(preferred_device=monitor_device)
        self.position_var.set(self._pos_key_to_label.get(position_mode, POSITION_LABELS[0][1]))
        self._update_position_hint()

    def _mark_size_slider_dirty(self) -> None:
        self._size_slider_dirty = True

    def _update_size_hint(self) -> None:
        if self._custom_width is not None and self._custom_height is not None:
            self.size_hint_lbl.configure(
                text=f"저장된 크기: {self._custom_width}×{self._custom_height} (모서리 ◢ 드래그로 변경 가능)"
            )
        else:
            self.size_hint_lbl.configure(
                text="※ 알림창 우측·하단 테두리나 모서리(◢)를 드래그해 크기를 조절할 수 있어요"
            )

    def _reset_size(self) -> None:
        self._custom_width = None
        self._custom_height = None
        self._size_slider_dirty = False
        self.width_pct_var.set(68)
        self.width_lbl.configure(text="68%")
        self.height_pct_var.set(76)
        self.height_lbl.configure(text="76%")
        self._update_size_hint()
        self._on_save_click()

    def sync_size(self, custom_width: Optional[int], custom_height: Optional[int]) -> None:
        self.config.custom_width = custom_width
        self.config.custom_height = custom_height
        self._custom_width = custom_width
        self._custom_height = custom_height
        self._size_slider_dirty = False
        self._update_size_hint()

    def _on_save_click(self) -> None:
        cfg = self._collect_config()
        self.target_var.set("")
        self.rooms_listbox.delete(0, "end")
        for r in cfg.target_names:
            self.rooms_listbox.insert("end", r)
        self._custom_width = cfg.custom_width
        self._custom_height = cfg.custom_height
        self._size_slider_dirty = False
        self._update_size_hint()
        self.dnd_start_var.set(cfg.dnd_start)
        self.dnd_end_var.set(cfg.dnd_end)
        self.config = cfg
        self.on_save(cfg)
        self.set_status("설정을 저장하고 바로 적용했습니다 ✓")

    def _on_test_click(self) -> None:
        cfg = self._collect_config()
        self.config = cfg
        self.on_test_alert(cfg)

    def _open_diagnostics(self) -> None:
        dlg = tk.Toplevel(self.win)
        dlg.title("카카오톡 & 모니터 진단")
        dlg.geometry("700x540")
        dlg.configure(bg=BG)

        txt = scrolledtext.ScrolledText(
            dlg,
            font=("Consolas", 10),
            bg=INPUT_BG,
            fg=FG,
            insertbackground="#FFFFFF",
            padx=12,
            pady=12,
        )
        txt.pack(fill="both", expand=True, padx=14, pady=14)

        lines: list[str] = []
        lines.append(f"=== {APP_DISPLAY_NAME} v{__version__} ===")
        lines.append(f"  - 로그 경로: {log_path()}")
        lines.append("")
        lines.append("=== 감지된 모니터 ===")
        for m in enumerate_monitors():
            lines.append(
                f"  - {m.label} | 전체=({m.left},{m.top},{m.right},{m.bottom}) "
                f"작업영역=({m.work_left},{m.work_top},{m.work_right},{m.work_bottom})"
            )

        lines.append("")
        lines.append("=== Windows 한국어 OCR 엔진 ===")
        ocr_ok = self.ocr_engine.ensure_started()
        lines.append(f"  - 상태: {'정상' if ocr_ok else '오류'}")
        lines.append(f"  - 언어: {self.ocr_engine.language or '없음'}")
        if self.ocr_engine.last_error:
            lines.append(f"  - 마지막 메시지: {self.ocr_engine.last_error}")

        lines.append("")
        lines.append("=== 감지된 KakaoTalk.exe 창 ===")
        k_wins = list_kakao_windows(include_hidden=False)
        if not k_wins:
            lines.append("  (현재 보이는 카카오톡 창이 없습니다. 카카오톡이 실행 중인지 확인하세요.)")
        else:
            for w in k_wins:
                flags = []
                if w.has_chat_list:
                    flags.append("채팅목록OK")
                if w.has_richedit:
                    flags.append("답장입력창OK")
                if w.is_minimized:
                    flags.append("최소화")
                flag_str = ", ".join(flags) if flags else "일반창"
                lines.append(f'  - [{w.class_name}] "{w.title}" ({w.width}x{w.height}) | {flag_str}')

        rooms = self._current_rooms()
        if rooms:
            lines.append("")
            lines.append("=== 등록된 채팅방 상태 ===")
            first_open: tuple[str, int, int, int] | None = None
            for rname in rooms:
                ch, lh, eh = find_kakao_chatroom(rname)
                if ch and lh:
                    state = "최소화됨" if is_window_minimized(ch) else "열림"
                    lines.append(f"  - '{rname}': {state} (chat={ch}, list={lh}, edit={eh})")
                    if first_open is None:
                        first_open = (rname, ch, lh, eh)
                else:
                    lines.append(f"  - '{rname}': 닫혀 있음 (팝업 감시 대기)")

            if first_open is not None:
                rname, chat_hwnd, list_hwnd, edit_hwnd = first_open
                lines.append("")
                lines.append(f"=== 원문 복사 테스트 ('{rname}') ===")
                raw_text, reason = diagnose_chatroom_copy(chat_hwnd, list_hwnd)
                if not raw_text:
                    lines.append(f"  - 원문 읽기 실패: {reason}")
                else:
                    parsed = parse_kakao_copied_chat(raw_text)
                    lines.append(f"  - 결과: {reason} (파싱 {len(parsed)}건)")
                    for sender, tm, body in parsed[-2:]:
                        preview = body.replace("\n", " ")
                        if len(preview) > 60:
                            preview = preview[:60] + "..."
                        lines.append(f"  - [{sender}] [{tm}] {preview}")

                lines.append("")
                lines.append(f"=== 사진/이모티콘 캡처 진단 ('{rname}') ===")
                cap_img = _capture_chat_list(chat_hwnd, list_hwnd)
                if cap_img is None:
                    lines.append("  - 채팅목록 캡처: 실패 (None)")
                else:
                    cap_std = float(np.asarray(cap_img).std())
                    lines.append(f"  - 채팅목록 캡처: {cap_img.width}x{cap_img.height} | std={cap_std:.1f}")
                    p_crop = extract_photo_crop(cap_img, allow_right_fallback=True)
                    e_crop = extract_emoticon_crop(cap_img, allow_right_fallback=True)
                    lines.append(f"  - 사진 크롭: {f'성공 {p_crop.width}x{p_crop.height}' if p_crop else 'None'}")
                    lines.append(f"  - 이모티콘 크롭: {f'성공 {e_crop.width}x{e_crop.height}' if e_crop else 'None'}")
                last_diag = get_last_media_diag()
                if last_diag:
                    lines.append(f"  - 최근 미디어 감지 기록: {last_diag}")

                if self.uia_reader is not None:
                    lines.append("")
                    lines.append(f"=== Windows 접근성(UIA) 테스트 ('{rname}') ===")
                    uia_res = self.uia_reader.read_window(list_hwnd)
                    if not uia_res.ok or not uia_res.items:
                        uia_res = self.uia_reader.read_window(chat_hwnd)
                    if not uia_res.ok:
                        lines.append(f"  - UIA 오류: {uia_res.error}")
                    else:
                        lines.append(f"  - 전체 요소 {uia_res.total}개 | 텍스트 포함 {len(uia_res.items)}개")

                lines.append("")
                lines.append(f"=== 채팅방 내부 컨트롤 ('{rname}') ===")
                for ch_hwnd, ch_cls, ch_txt, (l, t, r, b), ch_vis in list_window_children(chat_hwnd):
                    if not ch_vis:
                        continue
                    mark = " ★입력창" if ch_hwnd == edit_hwnd else ""
                    txt_part = f' "{ch_txt[:24]}"' if ch_txt.strip() else ""
                    lines.append(f"  - [{ch_cls}]{txt_part} ({r-l}x{b-t} @ {l},{t}){mark}")

        txt.insert("1.0", "\n".join(lines))
        txt.configure(state="disabled")

    def set_status(self, text: str) -> None:
        self.status_banner.configure(text=f"상태: {text}")

    def show(self) -> None:
        self._refresh_monitors(preferred_device=self.config.monitor_device)
        self.win.deiconify()
        self.win.lift()
        self.win.focus_force()

    def hide(self) -> None:
        self.win.withdraw()

    def destroy(self) -> None:
        try:
            self.win.destroy()
        except Exception:
            pass
