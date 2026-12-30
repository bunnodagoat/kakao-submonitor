"""Persistent Python wrapper around Windows UI Automation (uia_worker.ps1)."""

from __future__ import annotations

import json
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from paths import resource_path

UIA_WORKER_SCRIPT = resource_path("uia_worker.ps1")
CREATE_NO_WINDOW = 0x08000000

_UI_BUTTON_NOISE = {
    "닫기",
    "최소화",
    "최대화",
    "이전 크기로 복원",
    "전송",
    "보내기",
    "검색",
    "메뉴",
    "알림",
    "설정",
    "파일",
    "캡처",
    "톡캘린더",
    "톡서랍",
    "이모티콘",
    "선물하기",
    "송금",
    "보이스톡",
    "페이스톡",
    "채팅방 서랍",
    "메시지 입력",
}


@dataclass(frozen=True)
class UiaItem:
    control_type: str
    name: str
    value: str
    text: str
    x: int
    y: int
    w: int
    h: int

    @property
    def best_text(self) -> str:
        for cand in (self.text, self.value, self.name):
            s = (cand or "").strip()
            if s:
                return s
        return ""


@dataclass
class UiaResult:
    ok: bool
    total: int = 0
    items: list[UiaItem] = field(default_factory=list)
    error: str = ""


class WindowsUiaReader:
    """Thread-safe persistent PowerShell worker for System.Windows.Automation."""

    def __init__(self, script_path: Path | str | None = None) -> None:
        self.script_path = Path(script_path) if script_path is not None else resource_path("uia_worker.ps1")
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self.last_error: str = ""

    def _start_locked(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        self._stop_locked()
        try:
            self._proc = subprocess.Popen(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-STA",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(self.script_path),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=CREATE_NO_WINDOW,
            )
            assert self._proc.stdout is not None
            ready_line = self._proc.stdout.readline()
            if not ready_line:
                err = ""
                if self._proc.stderr is not None:
                    err = self._proc.stderr.read().strip()
                self.last_error = f"UIA worker exited during startup: {err}"
                self._stop_locked()
                return False
            data = json.loads(ready_line)
            if not data.get("ready"):
                self.last_error = str(data.get("error") or "UIA worker not ready")
                self._stop_locked()
                return False
            self.last_error = ""
            return True
        except Exception as exc:
            self.last_error = str(exc)
            self._stop_locked()
            return False

    def _stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                try:
                    proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                    proc.stdin.flush()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=1.5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        finally:
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except Exception:
                        pass

    def read_window(self, hwnd: int, max_items: int = 120) -> UiaResult:
        if not hwnd:
            return UiaResult(ok=False, error="Invalid HWND")
        with self._lock:
            for attempt in range(2):
                if not self._start_locked():
                    return UiaResult(ok=False, error=self.last_error or "Failed to start UIA worker")
                assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
                try:
                    payload = json.dumps({"hwnd": int(hwnd), "max_items": int(max_items)})
                    self._proc.stdin.write(payload + "\n")
                    self._proc.stdin.flush()
                    resp_line = self._proc.stdout.readline()
                    if not resp_line:
                        self._stop_locked()
                        if attempt == 0:
                            continue
                        return UiaResult(ok=False, error="UIA worker closed stdout unexpectedly")
                    resp = json.loads(resp_line)
                    items = [
                        UiaItem(
                            control_type=str(it.get("control_type", "")),
                            name=str(it.get("name", "")),
                            value=str(it.get("value", "")),
                            text=str(it.get("text", "")),
                            x=int(it.get("x", 0)),
                            y=int(it.get("y", 0)),
                            w=int(it.get("w", 0)),
                            h=int(it.get("h", 0)),
                        )
                        for it in resp.get("items", [])
                    ]
                    return UiaResult(
                        ok=bool(resp.get("ok")),
                        total=int(resp.get("total", 0)),
                        items=items,
                        error=str(resp.get("error", "")),
                    )
                except (OSError, json.JSONDecodeError) as exc:
                    self.last_error = str(exc)
                    self._stop_locked()
                    if attempt == 1:
                        return UiaResult(ok=False, error=str(exc))
            return UiaResult(ok=False, error="UIA read failed")

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()


def extract_messages_from_uia(
    uia_result: UiaResult,
    target_name: str,
    win_rect: tuple[int, int, int, int] = (0, 0, 0, 0),
) -> list[str]:
    """Extract incoming message strings from a UIAutomation result."""
    if not uia_result or not uia_result.ok or not uia_result.items:
        return []

    # Import lazily to avoid circular imports with kakao_monitor
    from kakao_monitor import (
        is_noise_line,
        names_match,
        parse_kakao_copied_chat,
    )

    # First check if any item exposes full KakaoTalk '[sender] [오전/오후 H:MM] text' log
    for it in uia_result.items:
        raw = it.best_text
        if "[" in raw and "]" in raw and ("오전" in raw or "오후" in raw):
            parsed = parse_kakao_copied_chat(raw)
            if parsed:
                return [
                    body for sender, _, body in parsed
                    if names_match(sender, target_name) and body.strip()
                ]

    w_left, _, w_right, _ = win_rect
    win_w = w_right - w_left

    results: list[str] = []
    for it in uia_result.items:
        # Skip button chrome unless it's explicitly text/document/listitem content
        ctype = it.control_type.lower()
        if ctype.endswith(".button") or ctype.endswith(".scrollbar") or ctype.endswith(".titlebar"):
            continue
        t = it.best_text
        if not t or t in _UI_BUTTON_NOISE or is_noise_line(t):
            continue
        if target_name and names_match(t, target_name) and len(t) <= len(target_name) + 2:
            continue
        # Filter right-aligned outgoing bubbles when valid window & element bounds exist
        if win_w > 120 and it.w > 0 and it.x >= w_left:
            x_ratio = (it.x - w_left) / win_w
            cx_ratio = ((it.x - w_left) + it.w / 2.0) / win_w
            if x_ratio > 0.44 or cx_ratio > 0.64:
                continue
        results.append(t)

    return results
