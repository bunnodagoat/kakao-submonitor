"""Automated unit, integration, and release tests for KakaoSubMonitor."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from unittest.mock import call, patch

import numpy as np
from PIL import Image, ImageDraw, ImageFont

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import paths
from config import (
    MAX_TARGET_ROOMS,
    AppConfig,
    is_in_dnd_window,
    matches_keyword_filter,
    parse_hhmm,
)
from kakao_monitor import (
    IncomingMessage,
    KakaoMonitor,
    MessageDeduplicator,
    _is_photo_loading_placeholder,
    compute_diff_copied_entries,
    extract_emoticon_crop,
    extract_incoming_messages_from_chat_ocr,
    extract_photo_crop,
    has_visual_change,
    is_emoticon_message,
    is_photo_message,
    names_match,
    parse_kakao_copied_chat,
    parse_popup_ocr,
    should_accept_copied_sender,
)
from ocr_engine import WindowsOcrEngine
from overlay_ui import OverlayWindow, compute_overlay_position, compute_overlay_size
from settings_ui import SettingsWindow
from tray_icon import ensure_app_icon
from uia_reader import UiaItem, UiaResult, WindowsUiaReader, extract_messages_from_uia
from win32_utils import (
    BM_CLICK,
    GUITHREADINFO,
    INPUT,
    VK_CONTROL,
    VK_RETURN,
    WM_KEYDOWN,
    WM_KEYUP,
    WM_PASTE,
    MonitorInfo,
    _find_send_button,
    _is_edit_cleared,
    _post_key_ex,
    enable_per_monitor_dpi_awareness,
    enumerate_monitors,
    get_root_hwnd,
    get_windows_autostart,
    select_target_monitor,
    send_reply_to_chatroom,
    set_windows_autostart,
    user32,
)


def _load_korean_font(size: int) -> ImageFont.FreeTypeFont:
    for path in (
        r"C:\Windows\Fonts\malgun.ttf",
        r"C:\Windows\Fonts\malgunbd.ttf",
        r"C:\Windows\Fonts\gulim.ttc",
    ):
        if os.path.exists(path):
            return ImageFont.truetype(path, size=size)
    raise FileNotFoundError("No Korean TTF font found")


def _render_synthetic_chatroom() -> Image.Image:
    w, h = 640, 560
    img = Image.new("RGB", (w, h), (178, 199, 217))
    draw = ImageDraw.Draw(img)
    f_name = _load_korean_font(18)
    f_msg = _load_korean_font(22)
    f_meta = _load_korean_font(14)

    draw.rounded_rectangle([195, 22, 445, 56], radius=16, fill=(148, 170, 190))
    draw.text((220, 29), "2026년 12월 29일 화요일", fill=(255, 255, 255), font=f_meta)

    draw.ellipse([18, 86, 66, 134], fill=(120, 180, 240))
    draw.text((80, 82), "홍길동", fill=(30, 30, 30), font=f_name)
    draw.rounded_rectangle([80, 112, 415, 166], radius=12, fill=(255, 255, 255))
    draw.text((98, 126), "오늘 회의 자료 공유드렸습니다", fill=(20, 20, 20), font=f_msg)
    draw.text((425, 144), "오후 2:25", fill=(70, 80, 90), font=f_meta)

    draw.rounded_rectangle([420, 208, 616, 262], radius=12, fill=(254, 229, 0))
    draw.text((442, 222), "확인했어요!", fill=(20, 20, 20), font=f_msg)
    draw.text((336, 240), "오후 2:26", fill=(70, 80, 90), font=f_meta)

    draw.ellipse([18, 306, 66, 354], fill=(120, 180, 240))
    draw.text((80, 302), "홍길동", fill=(30, 30, 30), font=f_name)
    draw.rounded_rectangle([80, 332, 395, 386], radius=12, fill=(255, 255, 255))
    draw.text((98, 346), "3시에 바로 시작할게요", fill=(20, 20, 20), font=f_msg)
    draw.text((405, 364), "오후 2:26", fill=(70, 80, 90), font=f_meta)
    return img


def _render_synthetic_popup() -> Image.Image:
    w, h = 480, 140
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, w - 1, h - 1], outline=(210, 210, 210), width=2)
    draw.ellipse([22, 34, 92, 104], fill=(140, 190, 245))
    draw.text((112, 30), "개발팀", fill=(20, 20, 20), font=_load_korean_font(24))
    draw.text((112, 72), "배포 일정 확인 부탁드립니다", fill=(60, 60, 60), font=_load_korean_font(22))
    return img


def _render_photo_chatroom(dark: bool = False, grid: bool = False, outgoing_only: bool = False) -> Image.Image:
    w, h = 480, 560
    bg = (30, 31, 34) if dark else (178, 199, 217)
    meta_fg = (150, 152, 160) if dark else (70, 80, 90)
    img = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(img)
    f_meta = _load_korean_font(11)

    if outgoing_only:
        px, py, pw, ph = 185, 280, 260, 210
        draw.rounded_rectangle([px, py, px + pw, py + ph], radius=12, fill=(40, 120, 210))
        draw.ellipse([px + 40, py + 40, px + 140, py + 140], fill=(255, 210, 90))
        draw.text((px - 62, py + ph - 16), "오후 3:12", fill=meta_fg, font=f_meta)
        return img

    draw.ellipse([14, 256, 48, 290], fill=(130, 180, 235))
    px, py = 60, 280
    if grid:
        tw, th, gap = 115, 95, 6
        colors = [(235, 95, 115), (65, 145, 225), (60, 175, 115), (155, 95, 215)]
        for idx, c in enumerate(colors):
            tx = px + (idx % 2) * (tw + gap)
            ty = py + (idx // 2) * (th + gap)
            draw.rounded_rectangle([tx, ty, tx + tw, ty + th], radius=6, fill=c)
            draw.ellipse([tx + 18, ty + 18, tx + tw - 18, ty + th - 18], fill=(255, 240, 180))
    else:
        pw, ph = 260, 210
        draw.rounded_rectangle([px, py, px + pw, py + ph], radius=12, fill=(55, 130, 215))
        draw.ellipse([px + 30, py + 26, px + 96, py + 92], fill=(255, 220, 95))
    return img


class TestReleaseFeatures(unittest.TestCase):
    def test_neutral_branding_no_personal_strings(self) -> None:
        forbidden = ("여자친구", "자기야", "♥")
        files = [
            "main.py",
            "settings_ui.py",
            "overlay_ui.py",
            "tray_icon.py",
            "kakao_monitor.py",
            "config.py",
            "README.md",
        ]
        for rel in files:
            content = (APP_DIR / rel).read_text(encoding="utf-8")
            for term in forbidden:
                self.assertNotIn(term, content, f"Found personal string {term!r} in {rel}")

    def test_multi_room_config_and_legacy_migration(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_file = Path(td) / "config.json"
            # Legacy single target_name + rose_dark migration
            legacy = AppConfig.from_dict(
                {
                    "target_name": "프로젝트팀",
                    "theme": "rose_dark",
                    "keyword_filter": "긴급, 배포, 긴급",
                    "dnd_enabled": True,
                    "dnd_start": "23:5",  # invalid -> fallback 23:00
                    "dnd_end": "07:30",
                }
            )
            self.assertEqual(legacy.target_names, ["프로젝트팀"])
            self.assertEqual(legacy.target_name, "프로젝트팀")
            self.assertEqual(legacy.theme, "slate_dark")
            self.assertEqual(legacy.keyword_filter, ["긴급", "배포"])
            self.assertEqual(legacy.dnd_start, "23:00")
            self.assertEqual(legacy.dnd_end, "07:30")

            # Max room cap + dedup
            many = [f"방{i}" for i in range(15)] + ["방0", "  "]
            legacy.target_names = many
            legacy.save(cfg_file)
            loaded = AppConfig.load(cfg_file)
            self.assertEqual(len(loaded.target_names), MAX_TARGET_ROOMS)
            self.assertEqual(loaded.theme, "slate_dark")

    def test_keyword_filter_dnd_and_snooze(self) -> None:
        self.assertTrue(matches_keyword_filter("아무 메시지", []))
        self.assertTrue(matches_keyword_filter("오늘 긴급 배포 있습니다", ["긴급", "장애"]))
        self.assertFalse(matches_keyword_filter("점심 뭐 드세요", ["긴급", "장애"]))

        self.assertEqual(parse_hhmm("23:30"), (23, 30))
        self.assertIsNone(parse_hhmm("25:00"))
        # Overnight window: 23:00 ~ 08:00
        self.assertTrue(is_in_dnd_window("23:00", "08:00", datetime(2026, 12, 30, 23, 30)))
        self.assertTrue(is_in_dnd_window("23:00", "08:00", datetime(2026, 12, 30, 6, 15)))
        self.assertFalse(is_in_dnd_window("23:00", "08:00", datetime(2026, 12, 30, 14, 0)))
        # Daytime window: 13:00 ~ 14:00
        self.assertTrue(is_in_dnd_window("13:00", "14:00", datetime(2026, 12, 30, 13, 30)))
        self.assertFalse(is_in_dnd_window("13:00", "14:00", datetime(2026, 12, 30, 14, 0)))

        emitted: list[IncomingMessage] = []
        cfg = AppConfig(target_names=["개발팀"], keyword_filter=["긴급"])
        mon = KakaoMonitor(cfg, WindowsOcrEngine(), on_message=emitted.append)

        # Keyword filter blocks non-matching message
        self.assertFalse(mon._dispatch_message(cfg, IncomingMessage("민수", "안녕하세요", "오후 1:00", "chat_copy", room_name="개발팀")))
        self.assertTrue(mon._dispatch_message(cfg, IncomingMessage("민수", "긴급 점검 안내", "오후 1:01", "chat_copy", room_name="개발팀")))
        self.assertEqual(len(emitted), 1)

        # Snooze suppresses alerts cleanly
        mon.snooze(60)
        self.assertTrue(mon.is_snoozed)
        self.assertGreaterEqual(mon.snooze_remaining_minutes, 59)
        self.assertFalse(mon._dispatch_message(cfg, IncomingMessage("민수", "긴급 또 발생", "오후 1:02", "chat_copy", room_name="개발팀")))
        self.assertEqual(len(emitted), 1)
        mon.cancel_snooze()
        self.assertFalse(mon.is_snoozed)
        self.assertTrue(mon._dispatch_message(cfg, IncomingMessage("민수", "긴급 복구", "오후 1:03", "chat_copy", room_name="개발팀")))
        self.assertEqual(len(emitted), 2)

    def test_multi_room_monitor_polls_two_rooms_independently(self) -> None:
        emitted: list[IncomingMessage] = []
        cfg = AppConfig(target_names=["개발팀", "디자인팀"], chatroom_read_mode="copy", suppress_when_focused=True)
        mon = KakaoMonitor(cfg, WindowsOcrEngine(), on_message=emitted.append)

        room_map = {
            "개발팀": (101, 201, 301),
            "디자인팀": (102, 202, 302),
        }
        copies = {
            201: "[민수] [오후 2:00] 배포 완료\n",
            202: "[영희] [오후 2:00] 시안 업로드\n",
        }
        with (
            patch("kakao_monitor.find_kakao_chatroom", side_effect=lambda name: room_map.get(name, (0, 0, 0))),
            patch("kakao_monitor.get_foreground_hwnd", return_value=9999),
            patch("kakao_monitor._capture_chat_list", return_value=None),
            patch("kakao_monitor.read_chatroom_text_via_copy", side_effect=lambda ch, lh: copies[lh]),
            patch("kakao_monitor.is_conflicting_modifier_held", return_value=False),
            patch("kakao_monitor.time.sleep"),
        ):
            # Seed baselines for both rooms
            mon._poll_open_chatroom(cfg, "개발팀")
            mon._poll_open_chatroom(cfg, "디자인팀")
            self.assertEqual(emitted, [])

            # Both rooms receive new messages
            copies[201] += "[민수] [오후 2:01] 서버 정상\n"
            copies[202] += "[영희] [오후 2:01] 피드백 요청\n"
            mon._room_states["개발팀"].last_copy_poll = time.monotonic() - 3.0
            mon._room_states["디자인팀"].last_copy_poll = time.monotonic() - 3.0
            mon._poll_open_chatroom(cfg, "개발팀")
            mon._poll_open_chatroom(cfg, "디자인팀")

        self.assertEqual([(m.room_name, m.sender, m.text) for m in emitted], [
            ("개발팀", "민수", "서버 정상"),
            ("디자인팀", "영희", "피드백 요청"),
        ])

    def test_paths_and_autostart_helper(self) -> None:
        self.assertTrue(paths.resource_path("ocr_worker.ps1").exists())
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with patch.object(paths, "app_root_dir", return_value=root):
                (root / "portable.flag").write_text("", encoding="utf-8")
                self.assertEqual(paths.user_data_dir(), root / "data")
                (root / "portable.flag").unlink()
                with patch.dict(os.environ, {"APPDATA": td}):
                    self.assertEqual(paths.user_data_dir(), Path(td) / "KakaoSubMonitor")

        store: dict[str, str] = {}

        class _FakeKey:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        import winreg

        with (
            patch.object(winreg, "OpenKey", return_value=_FakeKey()),
            patch.object(winreg, "SetValueEx", side_effect=lambda k, name, r, t, val: store.__setitem__(name, val)),
            patch.object(winreg, "QueryValueEx", side_effect=lambda k, name: (store[name], winreg.REG_SZ) if name in store else (_ for _ in ()).throw(FileNotFoundError())),
            patch.object(winreg, "DeleteValue", side_effect=lambda k, name: store.pop(name, None)),
        ):
            ok, _ = set_windows_autostart(True, "KakaoSubMonitor", '"C:\\App\\KakaoSubMonitor.exe"')
            self.assertTrue(ok)
            self.assertTrue(get_windows_autostart("KakaoSubMonitor"))
            ok, _ = set_windows_autostart(False, "KakaoSubMonitor")
            self.assertTrue(ok)
            self.assertFalse(get_windows_autostart("KakaoSubMonitor"))


class TestCoreDetection(unittest.TestCase):
    def test_emoticon_white_lineart_pua_and_no_none_overwrite(self) -> None:
        self.assertTrue(is_emoticon_message("(이모티콘)"))
        self.assertTrue(is_emoticon_message("[이모티콘]"))
        self.assertTrue(is_emoticon_message("이모티콘\n안녕"))
        self.assertEqual(parse_kakao_copied_chat("[홍길동] [오전 6:05] \n"), [("홍길동", "오전 6:05", "이모티콘")])
        self.assertEqual(parse_kakao_copied_chat("[홍길동] [오전 6:06] \ue001\n"), [("홍길동", "오전 6:06", "이모티콘")])

        bg = (178, 199, 217)
        base_img = Image.new("RGB", (480, 560), bg)
        sticker_img = base_img.copy()
        d = ImageDraw.Draw(sticker_img)
        d.ellipse([14, 340, 48, 374], fill=(120, 180, 240))
        d.ellipse([80, 350, 200, 490], fill=(252, 252, 252), outline=(45, 45, 48), width=3)
        d.ellipse([96, 300, 124, 366], fill=(252, 252, 252), outline=(45, 45, 48), width=3)
        d.ellipse([156, 300, 184, 366], fill=(252, 252, 252), outline=(45, 45, 48), width=3)
        d.ellipse([118, 404, 128, 414], fill=(35, 35, 38))
        d.ellipse([152, 404, 162, 414], fill=(35, 35, 38))

        emitted: list[IncomingMessage] = []
        cfg = AppConfig(target_names=["홍길동"], chatroom_read_mode="copy", suppress_when_focused=True)
        mon = KakaoMonitor(cfg, WindowsOcrEngine(), on_message=emitted.append)
        st = mon._get_room_state("홍길동")
        diff_top = int(base_img.height * 0.45)
        st.prev_copy_tail = parse_kakao_copied_chat("[홍길동] [오전 6:04] 안녕\n[나] [오전 6:04] 응!\n")
        st.prev_copy_total_len = 2
        st.need_baseline_refresh = False
        st.prev_chat_frame = np.asarray(base_img.crop((0, diff_top, base_img.width, base_img.height)).convert("L"), dtype=np.int16)
        st.last_copy_poll = time.monotonic() - 2.0

        raw_new = "[홍길동] [오전 6:04] 안녕\n[나] [오전 6:04] 응!\n[홍길동] [오전 6:05] \n"
        seq = iter([sticker_img, sticker_img, base_img])
        with (
            patch("kakao_monitor.get_foreground_hwnd", return_value=99999),
            patch("kakao_monitor._capture_chat_list", side_effect=lambda *a: next(seq, base_img)),
            patch("kakao_monitor.read_chatroom_text_via_copy", return_value=raw_new),
            patch("kakao_monitor.is_conflicting_modifier_held", return_value=False),
            patch("kakao_monitor.time.sleep"),
        ):
            mon._poll_chatroom_copy(cfg, st, chat_hwnd=111, list_hwnd=222)

        self.assertEqual(len(emitted), 1)
        self.assertTrue(emitted[0].is_emoticon)
        self.assertIsNotNone(emitted[0].image)

    def test_emoticon_mini_big_and_pastel_stickers(self) -> None:
        bg = (178, 199, 217)
        mini_img = Image.new("RGB", (480, 560), bg)
        md = ImageDraw.Draw(mini_img)
        md.ellipse([14, 420, 48, 454], fill=(255, 190, 210))
        md.ellipse([70, 422, 100, 452], fill=(255, 210, 60), outline=(220, 90, 30), width=2)
        self.assertIsNotNone(extract_emoticon_crop(mini_img, allow_right_fallback=False, force_fallback=True))

        big_img = Image.new("RGB", (480, 560), bg)
        ImageDraw.Draw(big_img).rounded_rectangle([54, 340, 454, 520], radius=16, fill=(255, 195, 210), outline=(210, 90, 120), width=3)
        big_crop = extract_emoticon_crop(big_img, allow_right_fallback=False, force_fallback=True)
        self.assertIsNotNone(big_crop)
        assert big_crop is not None
        self.assertGreaterEqual(big_crop.width, 350)

        pastel_img = Image.new("RGB", (480, 560), bg)
        ImageDraw.Draw(pastel_img).ellipse([66, 360, 186, 480], fill=(191, 211, 229))
        self.assertIsNotNone(extract_emoticon_crop(pastel_img, allow_right_fallback=False, force_fallback=True))

        self.assertIsNone(extract_photo_crop(_render_photo_chatroom(dark=False, outgoing_only=True)))

    def test_photo_detection_grid_placeholder_and_right_fallback(self) -> None:
        self.assertTrue(is_photo_message("사진"))
        self.assertTrue(is_photo_message("사진 3장"))
        self.assertFalse(is_photo_message("사진 찍었어?"))

        for dark, grid in ((False, False), (True, False), (False, True)):
            crop = extract_photo_crop(_render_photo_chatroom(dark=dark, grid=grid))
            self.assertIsNotNone(crop)
            assert crop is not None
            self.assertGreaterEqual(crop.width, 200)

        out_img = _render_photo_chatroom(dark=True, outgoing_only=True)
        self.assertIsNone(extract_photo_crop(out_img))
        self.assertIsNotNone(extract_photo_crop(out_img, allow_right_fallback=True))

        ph = Image.new("RGB", (180, 260), (232, 232, 234))
        pd = ImageDraw.Draw(ph)
        pd.rectangle([68, 114, 112, 146], outline=(110, 110, 115), width=2)
        self.assertTrue(_is_photo_loading_placeholder(ph))

    def test_position_size_copy_diff_and_send_reply(self) -> None:
        mon = MonitorInfo("\\\\.\\DISPLAY1", 2560, 0, 4480, 1200, 2560, 0, 4480, 1140, False)
        self.assertEqual(compute_overlay_position(mon, 800, 400, "center"), (3120, 370))
        self.assertEqual(compute_overlay_size(mon, 0.5, 0.6, None, None, 900), (960, 684))
        self.assertTrue(names_match("🩷", "🩷"))
        self.assertTrue(should_accept_copied_sender("민수", "개발팀", [("민수", "오후 2:00", "안녕")]))
        self.assertFalse(should_accept_copied_sender("나", "개발팀", [("나", "오후 2:00", "안녕")]))

        prev = parse_kakao_copied_chat("[민수] [오후 2:00] 이모티콘\n")
        curr = parse_kakao_copied_chat("[민수] [오후 2:00] 이모티콘\n[민수] [오후 2:00] 이모티콘\n")
        self.assertEqual(len(compute_diff_copied_entries(prev, 1, curr)), 1)

        base = np.full((460, 480), 185, dtype=np.int16)
        tiny = base.copy()
        tiny[380:408, 60:96] = 255
        self.assertTrue(has_visual_change(base, tiny))

        if ctypes_size := __import__("ctypes").sizeof(INPUT):
            if __import__("ctypes").sizeof(__import__("ctypes").c_void_p) == 8:
                self.assertEqual(ctypes_size, 40)
                self.assertEqual(__import__("ctypes").sizeof(GUITHREADINFO), 72)

        with patch("win32_utils._get_edit_text", return_value="메시지 입력"):
            self.assertTrue(_is_edit_cleared(333, "테스트"))

        state = {"text": "메시지 입력"}

        def _fake_send(hwnd, msg_id, wp, lp):
            if msg_id == WM_PASTE:
                state["text"] = "확인!"
            elif msg_id == BM_CLICK and hwnd == 444:
                state["text"] = ""
            return 0

        with ExitStack() as stack:
            stack.enter_context(patch("win32_utils.find_kakao_chatroom", return_value=(111, 222, 333)))
            stack.enter_context(patch("win32_utils.get_foreground_hwnd", return_value=999))
            stack.enter_context(patch("win32_utils._find_non_topmost_window_above", return_value=888))
            stack.enter_context(patch("win32_utils.backup_clipboard_snapshot", return_value=[]))
            stack.enter_context(patch("win32_utils.restore_clipboard_snapshot"))
            stack.enter_context(patch("win32_utils.set_clipboard_text", return_value=True))
            stack.enter_context(patch("win32_utils._get_edit_text", side_effect=lambda h: state["text"]))
            stack.enter_context(patch("win32_utils._find_send_button", return_value=444))
            stack.enter_context(patch("win32_utils.user32.SendMessageW", side_effect=_fake_send))
            stack.enter_context(patch("win32_utils.user32.PostMessageW"))
            stack.enter_context(patch("win32_utils._post_key_ex"))
            stack.enter_context(patch("win32_utils._force_foreground"))
            stack.enter_context(patch("win32_utils.time.sleep"))
            ok, _ = send_reply_to_chatroom("개발팀", "확인!")
            self.assertTrue(ok)

    def test_post_key_ex_zeroed_state_and_dedup(self) -> None:
        captured: list[list[int]] = []
        with (
            patch("win32_utils.is_window_valid", return_value=True),
            patch("win32_utils.user32.SendMessageW"),
            patch("win32_utils.user32.PostMessageW"),
            patch("win32_utils.user32.AttachThreadInput", return_value=False),
            patch("win32_utils.user32.GetWindowThreadProcessId", return_value=1),
            patch("win32_utils.kernel32.GetCurrentThreadId", return_value=1),
            patch("win32_utils.user32.GetKeyboardState", side_effect=lambda buf: (buf.__setitem__(0x10, 0x80), 1)[1]),
            patch("win32_utils.user32.SetKeyboardState", side_effect=lambda buf: (captured.append([int(b) for b in buf]), 1)[1]),
            patch("win32_utils.user32.GetAsyncKeyState", return_value=0),
            patch("win32_utils.user32.MapVirtualKeyW", return_value=0x2E),
            patch("win32_utils.time.sleep"),
        ):
            _post_key_ex(123, ord("C"), [VK_CONTROL])
        self.assertEqual(captured[0][0x10], 0)
        self.assertEqual(captured[0][VK_CONTROL], 0x80)

        dedup = MessageDeduplicator(ttl_seconds=6.0)
        self.assertFalse(dedup.is_duplicate("개발팀|사진", source="popup", now=1.0))
        self.assertFalse(dedup.is_duplicate("개발팀|사진", source="chat_copy", now=2.0, has_image=True))

    def test_monitor_enum_and_uia_extract(self) -> None:
        monitors = enumerate_monitors()
        self.assertGreaterEqual(len(monitors), 1)
        target = select_target_monitor(monitors, "")
        if any(not m.is_primary for m in monitors):
            self.assertFalse(target.is_primary)

        res = UiaResult(
            ok=True,
            total=1,
            items=[UiaItem("ControlType.Document", "", "", "[민수] [오후 2:00] 배포 완료\n[나] [오후 2:01] 확인", 0, 0, 400, 300)],
        )
        self.assertEqual(extract_messages_from_uia(res, "민수", (0, 0, 480, 600)), ["배포 완료"])


class TestOcrIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.engine = WindowsOcrEngine()
        assert cls.engine.ensure_started(), cls.engine.last_error

    @classmethod
    def tearDownClass(cls) -> None:
        cls.engine.stop()

    def test_chatroom_and_popup_ocr(self) -> None:
        res = self.engine.recognize_korean(_render_synthetic_chatroom())
        incoming = extract_incoming_messages_from_chat_ocr(res, "홍길동")
        joined = " | ".join(incoming)
        self.assertIn("회의", joined)
        self.assertNotIn("확인했어요", joined)

        pop_res = self.engine.recognize_korean(_render_synthetic_popup())
        body = parse_popup_ocr(pop_res, "개발팀")
        self.assertIsNotNone(body)
        assert body is not None
        self.assertIn("배포", body)


class TestUiSmoke(unittest.TestCase):
    def test_overlay_settings_and_icon_smoke(self) -> None:
        enable_per_monitor_dpi_awareness()
        with tempfile.TemporaryDirectory() as td:
            ico = ensure_app_icon(Path(td) / "app_icon.ico")
            self.assertTrue(ico.exists())

        root = tk.Tk()
        root.withdraw()
        cfg = AppConfig(target_names=["개발팀", "디자인팀"], theme="kakao_dark")
        ocr = WindowsOcrEngine()
        overlay = OverlayWindow(root, cfg)
        settings = SettingsWindow(root, cfg, ocr, on_save=lambda c: None, on_test_alert=lambda c: None)

        photo_crop = extract_photo_crop(_render_photo_chatroom(dark=True))
        overlay.add_message(IncomingMessage("민수", "배포 준비 완료", "오후 2:00", "chat_copy", room_name="개발팀"))
        overlay.add_message(IncomingMessage("영희", "사진", "오후 2:01", "chat_copy", image=photo_crop, is_photo=True, room_name="디자인팀"))
        overlay.append_self_reply("확인했습니다!")
        root.update()
        self.assertEqual(overlay._active_room, "디자인팀")
        self.assertGreaterEqual(len(overlay._photo_refs), 1)
        self.assertTrue(str(overlay.title_lbl.cget("text")).startswith("● "))

        settings.show()
        root.update()
        settings.hide()
        overlay.dismiss()
        overlay.destroy()
        settings.destroy()
        ocr.stop()
        root.destroy()

    def test_overlay_multi_room_tabs(self) -> None:
        enable_per_monitor_dpi_awareness()
        root = tk.Tk()
        root.withdraw()

        # 1. Single room -> accent_bar above header, tab_bar hidden
        single_cfg = AppConfig(target_names=["개발팀"], theme="kakao_dark")
        overlay = OverlayWindow(root, single_cfg)
        overlay.add_message(IncomingMessage("민수", "혼자 방 메시지", "오후 2:00", "chat_copy", room_name="개발팀"))
        root.update()
        self.assertFalse(overlay._tab_bar_visible)
        self.assertEqual(overlay._active_room, "개발팀")
        slaves_single = overlay.outer.pack_slaves()
        self.assertIn(overlay.accent_bar, slaves_single)
        self.assertNotIn(overlay.tab_bar, slaves_single)
        self.assertLess(slaves_single.index(overlay.accent_bar), slaves_single.index(overlay.header))

        # 2. Multi-room -> browser-style tab_bar ABOVE header, accent_bar hidden, messages isolated
        multi_cfg = AppConfig(target_names=["개발팀", "디자인팀", "가족"], theme="slate_dark")
        overlay.apply_config(multi_cfg)
        root.update()
        self.assertTrue(overlay._tab_bar_visible)
        self.assertEqual(set(overlay._tab_widgets.keys()), {"개발팀", "디자인팀", "가족"})
        slaves_multi = overlay.outer.pack_slaves()
        self.assertIn(overlay.tab_bar, slaves_multi)
        self.assertNotIn(overlay.accent_bar, slaves_multi)
        self.assertLess(slaves_multi.index(overlay.tab_bar), slaves_multi.index(overlay.header))

        # Incoming message while NOT typing auto-switches active tab
        overlay.add_message(IncomingMessage("영희", "시안 공유", "오후 2:01", "chat_copy", room_name="디자인팀"))
        root.update()
        self.assertEqual(overlay._active_room, "디자인팀")
        self.assertEqual([x.text for x in overlay._room_items["개발팀"]], ["혼자 방 메시지"])
        self.assertEqual([x.text for x in overlay._room_items["디자인팀"]], ["시안 공유"])

        # 3. Incoming message while typing keeps active tab and increments unread badge
        overlay._clear_placeholder()
        overlay.reply_entry.insert(0, "초안 작성 중")
        overlay._entry_focused = True
        overlay.add_message(IncomingMessage("철수", "저녁 식사?", "오후 2:02", "chat_copy", room_name="가족"))
        overlay.add_message(IncomingMessage("철수", "7시에!", "오후 2:03", "chat_copy", room_name="가족"))
        root.update()
        self.assertEqual(overlay._active_room, "디자인팀")
        self.assertEqual(overlay._room_unread["가족"], 2)

        # 4. Switching tabs clears unread and preserves/restores per-room reply drafts
        overlay._entry_focused = False
        overlay.select_room("가족")
        root.update()
        self.assertEqual(overlay._active_room, "가족")
        self.assertEqual(overlay._room_unread["가족"], 0)
        self.assertEqual([x.text for x in overlay._items], ["저녁 식사?", "7시에!"])
        self.assertTrue(overlay._has_placeholder)

        overlay.select_room("디자인팀")
        root.update()
        self.assertFalse(overlay._has_placeholder)
        self.assertEqual(overlay.reply_entry.get(), "초안 작성 중")

        # 5. append_self_reply with explicit room_name updates target room even when inactive
        overlay.append_self_reply("개발팀 확인 완료", room_name="개발팀")
        root.update()
        self.assertEqual(overlay._active_room, "디자인팀")
        self.assertEqual([x.text for x in overlay._room_items["개발팀"]], ["혼자 방 메시지", "개발팀 확인 완료"])

        # 6. dismiss + reopen_last restores all rooms and messages
        overlay.dismiss()
        self.assertTrue(overlay.reopen_last())
        root.update()
        self.assertEqual(set(overlay._room_items.keys()), {"개발팀", "디자인팀", "가족"})
        self.assertEqual(overlay._active_room, "디자인팀")
        self.assertEqual(len(overlay._room_items["가족"]), 2)

        # 7. Switching back to single room (with only one room in history) restores accent_bar above header
        overlay._room_items = {"개발팀": overlay._room_items["개발팀"]}
        overlay._active_room = "개발팀"
        overlay.apply_config(single_cfg)
        root.update()
        self.assertFalse(overlay._tab_bar_visible)
        slaves_back = overlay.outer.pack_slaves()
        self.assertIn(overlay.accent_bar, slaves_back)
        self.assertNotIn(overlay.tab_bar, slaves_back)
        self.assertLess(slaves_back.index(overlay.accent_bar), slaves_back.index(overlay.header))

        overlay.destroy()
        root.destroy()

    def test_uia_reader_live_window(self) -> None:
        import ctypes
        from ctypes import wintypes

        root = tk.Tk()
        root.withdraw()
        top = tk.Toplevel(root)
        top.geometry("320x120+40+40")
        root.update()
        parent_hwnd = get_root_hwnd(top)

        create_win = user32.CreateWindowExW
        create_win.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ]
        create_win.restype = ctypes.c_void_p
        destroy_win = user32.DestroyWindow
        destroy_win.argtypes = [ctypes.c_void_p]
        destroy_win.restype = wintypes.BOOL

        child_hwnd = create_win(0, "STATIC", "UIA 테스트 메시지", 0x40000000 | 0x10000000, 10, 10, 260, 40, parent_hwnd, None, None, None)
        root.update()

        reader = WindowsUiaReader()
        out: dict[str, object] = {}
        worker = threading.Thread(target=lambda: out.setdefault("res", reader.read_window(child_hwnd)), daemon=True)
        worker.start()
        deadline = time.monotonic() + 5.0
        while worker.is_alive() and time.monotonic() < deadline:
            root.update()
            time.sleep(0.02)
        try:
            res = out.get("res")
            self.assertIsNotNone(res)
            assert res is not None
            self.assertTrue(res.ok, res.error)
            self.assertTrue(any("UIA 테스트 메시지" in i.best_text for i in res.items))
        finally:
            reader.stop()
            if child_hwnd:
                destroy_win(child_hwnd)
            top.destroy()
            root.destroy()


if __name__ == "__main__":
    unittest.main(verbosity=2)
