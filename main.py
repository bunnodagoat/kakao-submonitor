"""Main entrypoint for KakaoSubMonitor (release edition)."""

from __future__ import annotations

import logging
import queue
import sys
import tkinter as tk
from logging.handlers import RotatingFileHandler
from tkinter import messagebox
from typing import Any

from config import AppConfig
from kakao_monitor import IncomingMessage, KakaoMonitor, current_korean_time
from ocr_engine import WindowsOcrEngine
from overlay_ui import OverlayWindow
from paths import ensure_user_data_dir, log_path
from settings_ui import SettingsWindow
from tray_icon import TrayIcon
from uia_reader import WindowsUiaReader
from version import APP_DISPLAY_NAME, __version__
from win32_utils import (
    acquire_single_instance_mutex,
    enable_per_monitor_dpi_awareness,
    set_windows_autostart,
)


def setup_logging() -> logging.Logger:
    logger = logging.getLogger("KakaoSubMonitor")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    try:
        ensure_user_data_dir()
        handler = RotatingFileHandler(
            log_path(),
            maxBytes=1_048_576,
            backupCount=2,
            encoding="utf-8",
        )
        formatter = logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    except OSError:
        pass
    return logger


class KakaoSubMonitorApp:
    def __init__(self, open_settings_on_start: bool = False) -> None:
        self.logger = setup_logging()
        self.logger.info("Starting %s v%s", APP_DISPLAY_NAME, __version__)

        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.config = AppConfig.load()
        self.ocr_engine = WindowsOcrEngine()
        self.uia_reader = WindowsUiaReader()

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("KakaoSubMonitorRoot")

        self.monitor = KakaoMonitor(
            config=self.config,
            ocr_engine=self.ocr_engine,
            on_message=lambda msg: self.events.put(("message", msg)),
            on_status=lambda status: self.events.put(("status", status)),
            uia_reader=self.uia_reader,
        )

        self.overlay = OverlayWindow(
            root=self.root,
            config=self.config,
            on_self_reply=self.monitor.notify_self_reply,
            on_status=lambda status: self.events.put(("status", status)),
            on_position_changed=self._on_overlay_position_changed,
            on_size_changed=self._on_overlay_size_changed,
        )

        self.settings = SettingsWindow(
            root=self.root,
            config=self.config,
            ocr_engine=self.ocr_engine,
            on_save=self._apply_and_save_config,
            on_test_alert=self._trigger_test_sequence,
            uia_reader=self.uia_reader,
        )

        self.tray = TrayIcon(
            tooltip=self._build_tooltip(self.config),
            on_open_settings=lambda: self.events.put(("open_settings", None)),
            on_test_alert=lambda: self.events.put(("test_alert", None)),
            on_reopen_last=lambda: self.events.put(("reopen_last", None)),
            on_toggle_pause=lambda: self.events.put(("toggle_pause", None)),
            on_quit=lambda: self.events.put(("quit", None)),
            is_paused_fn=lambda: self.monitor.is_paused,
            on_toggle_snooze=lambda: self.events.put(("toggle_snooze", None)),
            snooze_remaining_fn=lambda: self.monitor.snooze_remaining_minutes,
        )

        self._running = True
        self.tray.start()
        self.monitor.start()

        if open_settings_on_start or not self.config.target_names:
            self.settings.show()

        self.root.after(50, self._process_events)

    @staticmethod
    def _build_tooltip(cfg: AppConfig) -> str:
        if not cfg.target_names:
            return f"{APP_DISPLAY_NAME} (대상 미지정)"
        if len(cfg.target_names) == 1:
            return f"{APP_DISPLAY_NAME} ({cfg.target_names[0]})"
        return f"{APP_DISPLAY_NAME} ({len(cfg.target_names)}개 채팅방)"

    def _apply_and_save_config(self, cfg: AppConfig) -> None:
        old_auto = self.config.auto_start
        self.config = cfg
        self.config.save()
        self.overlay.apply_config(cfg)
        self.monitor.update_config(cfg)
        self.tray.update_tooltip(self._build_tooltip(cfg))
        if old_auto != cfg.auto_start:
            ok, msg = set_windows_autostart(cfg.auto_start)
            self.logger.info("Autostart=%s ok=%s msg=%s", cfg.auto_start, ok, msg)
            if not ok:
                self.settings.set_status(msg)

    def _on_overlay_position_changed(self, monitor_device: str, rel_x: int, rel_y: int) -> None:
        self.config.monitor_device = monitor_device
        self.config.position_mode = "custom"
        self.config.custom_x = rel_x
        self.config.custom_y = rel_y
        self.config.save()
        self.settings.sync_position(monitor_device, "custom", rel_x, rel_y)

    def _on_overlay_size_changed(self, width: int, height: int) -> None:
        self.config.custom_width = width
        self.config.custom_height = height
        self.config.save()
        self.settings.sync_size(width, height)

    def _trigger_test_sequence(self, cfg: AppConfig | None = None) -> None:
        if cfg is not None:
            self.overlay.apply_config(cfg)
        active = cfg or self.config
        if len(active.target_names) >= 2:
            room1, room2 = active.target_names[0], active.target_names[1]
            second_text = "여러 채팅방은 상단 탭으로 나뉘어 표시됩니다."
        else:
            room1 = active.target_name or "테스트 채팅방"
            room2 = room1
            second_text = "연속으로 메시지가 오면 카드가 자동으로 쌓입니다."
        now_t = current_korean_time()
        self.overlay.add_message(
            IncomingMessage(
                sender=room1,
                text="테스트 알림입니다. 서브 모니터에 이렇게 표시됩니다.",
                timestamp=now_t,
                source="test",
                room_name=room1,
            )
        )
        self.root.after(
            1200,
            lambda: self._running
            and self.overlay.add_message(
                IncomingMessage(
                    sender=room2,
                    text=second_text,
                    timestamp=current_korean_time(),
                    source="test",
                    room_name=room2,
                )
            ),
        )

    def _process_events(self) -> None:
        if not self._running:
            return
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "message":
                    self.overlay.add_message(payload)
                elif kind == "status":
                    self.settings.set_status(str(payload))
                elif kind == "open_settings":
                    self.settings.show()
                elif kind == "test_alert":
                    self._trigger_test_sequence(None)
                elif kind == "reopen_last":
                    if not self.overlay.reopen_last():
                        self._trigger_test_sequence(None)
                elif kind == "toggle_pause":
                    if self.monitor.is_paused:
                        self.monitor.resume()
                    else:
                        self.monitor.pause()
                elif kind == "toggle_snooze":
                    if self.monitor.is_snoozed:
                        self.monitor.cancel_snooze()
                    else:
                        self.monitor.snooze(60)
                elif kind == "quit":
                    self.shutdown()
                    return
        except queue.Empty:
            pass
        self.root.after(50, self._process_events)

    def shutdown(self) -> None:
        if not self._running:
            return
        self._running = False
        self.logger.info("Shutting down %s", APP_DISPLAY_NAME)
        for fn in (
            self.monitor.stop,
            self.tray.stop,
            self.ocr_engine.stop,
            self.uia_reader.stop,
            self.overlay.destroy,
            self.settings.destroy,
        ):
            try:
                fn()
            except Exception:
                pass
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass

    def run(self) -> None:
        try:
            self.root.mainloop()
        finally:
            self.shutdown()


def main() -> None:
    logger = setup_logging()

    def _excepthook(exc_type, exc_val, exc_tb) -> None:
        logger.critical("Unhandled exception", exc_info=(exc_type, exc_val, exc_tb))

    sys.excepthook = _excepthook
    enable_per_monitor_dpi_awareness()

    if not acquire_single_instance_mutex():
        temp_root = tk.Tk()
        temp_root.withdraw()
        messagebox.showinfo(
            "이미 실행 중",
            f"{APP_DISPLAY_NAME}가 이미 실행 중입니다.\n작업 표시줄 우측 하단 시스템 트레이 아이콘을 확인해 주세요.",
        )
        temp_root.destroy()
        return

    open_settings = "--settings" in sys.argv[1:]
    app = KakaoSubMonitorApp(open_settings_on_start=open_settings)
    app.run()


if __name__ == "__main__":
    main()
