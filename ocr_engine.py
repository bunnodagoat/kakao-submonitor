"""Persistent Python wrapper around Windows built-in Korean OCR (ocr_worker.ps1)."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import cv2
import numpy as np
from PIL import Image

from paths import resource_path

WORKER_SCRIPT = resource_path("ocr_worker.ps1")
CREATE_NO_WINDOW = 0x08000000


def preprocess_for_korean_ocr(image: Image.Image) -> tuple[Image.Image, float, int]:
    """Enhance small Korean UI text for Windows.Media.Ocr (grayscale, auto dark-mode invert, 2x LANCZOS)."""
    rgb = np.asarray(image.convert("RGB"))
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

    # Auto-invert dark mode so text is always dark on light background
    if float(np.median(gray)) < 128.0:
        gray = 255 - gray

    h, w = gray.shape[:2]
    scale = 2.0 if w < 1000 else 1.5
    proc = Image.fromarray(gray, mode="L").convert("RGB").resize(
        (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
        Image.Resampling.LANCZOS,
    )
    return proc, scale, 0


@dataclass(frozen=True)
class OcrLine:
    text: str
    x: int
    y: int
    w: int
    h: int

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    @property
    def center_x(self) -> float:
        return self.x + self.w / 2.0

    @property
    def center_y(self) -> float:
        return self.y + self.h / 2.0


@dataclass
class OcrResult:
    width: int
    height: int
    lines: list[OcrLine] = field(default_factory=list)


class WindowsOcrEngine:
    """Thread-safe persistent PowerShell worker for Windows.Media.Ocr (ko-KR)."""

    def __init__(self, script_path: Path | str | None = None) -> None:
        self.script_path = Path(script_path) if script_path is not None else resource_path("ocr_worker.ps1")
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self.language: str = ""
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
                self.last_error = f"OCR worker exited during startup: {err}"
                self._stop_locked()
                return False
            data = json.loads(ready_line)
            if not data.get("ready"):
                self.last_error = str(data.get("error") or "OCR engine not ready")
                self._stop_locked()
                return False
            self.language = str(data.get("lang") or "unknown")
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

    def ensure_started(self) -> bool:
        with self._lock:
            return self._start_locked()

    def recognize(self, image: Image.Image) -> OcrResult:
        """Recognize text and line bounding boxes from a PIL image."""
        if image is None or image.width < 8 or image.height < 8:
            return OcrResult(width=0, height=0, lines=[])

        fd, tmp_path = tempfile.mkstemp(prefix="kakao_ocr_", suffix=".png")
        os.close(fd)
        try:
            img = image.convert("RGB") if image.mode not in ("RGB", "RGBA") else image
            img.save(tmp_path, format="PNG")
            return self._recognize_file(tmp_path)
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    def recognize_korean(self, image: Image.Image) -> OcrResult:
        """Preprocess Korean UI screenshot and map OCR coordinates back to original image space."""
        if image is None or image.width < 8 or image.height < 8:
            return OcrResult(width=0, height=0, lines=[])
        orig_w, orig_h = image.width, image.height
        proc_img, scale, pad = preprocess_for_korean_ocr(image)
        raw = self.recognize(proc_img)
        if not raw.lines:
            return OcrResult(width=orig_w, height=orig_h, lines=[])

        mapped: list[OcrLine] = []
        for ln in raw.lines:
            x0 = max(0, int(round((ln.x - pad) / scale)))
            y0 = max(0, int(round((ln.y - pad) / scale)))
            x1 = min(orig_w, int(round((ln.right - pad) / scale)))
            y1 = min(orig_h, int(round((ln.bottom - pad) / scale)))
            mapped.append(
                OcrLine(
                    text=ln.text,
                    x=x0,
                    y=y0,
                    w=max(1, x1 - x0),
                    h=max(1, y1 - y0),
                )
            )
        return OcrResult(width=orig_w, height=orig_h, lines=mapped)

    def _recognize_file(self, path: str) -> OcrResult:
        with self._lock:
            for attempt in range(2):
                if not self._start_locked():
                    raise RuntimeError(self.last_error or "Failed to start OCR worker")
                assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
                try:
                    payload = json.dumps({"path": path}, ensure_ascii=False)
                    self._proc.stdin.write(payload + "\n")
                    self._proc.stdin.flush()
                    resp_line = self._proc.stdout.readline()
                    if not resp_line:
                        self._stop_locked()
                        if attempt == 0:
                            continue
                        raise RuntimeError("OCR worker closed stdout unexpectedly")
                    resp = json.loads(resp_line)
                    if not resp.get("ok"):
                        self.last_error = str(resp.get("error") or "OCR failed")
                        return OcrResult(width=0, height=0, lines=[])
                    lines = [
                        OcrLine(
                            text=str(item.get("text", "")),
                            x=int(item.get("x", 0)),
                            y=int(item.get("y", 0)),
                            w=int(item.get("w", 0)),
                            h=int(item.get("h", 0)),
                        )
                        for item in resp.get("lines", [])
                        if str(item.get("text", "")).strip()
                    ]
                    return OcrResult(
                        width=int(resp.get("width", 0)),
                        height=int(resp.get("height", 0)),
                        lines=lines,
                    )
                except (OSError, json.JSONDecodeError) as exc:
                    self.last_error = str(exc)
                    self._stop_locked()
                    if attempt == 1:
                        raise
            return OcrResult(width=0, height=0, lines=[])

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()
