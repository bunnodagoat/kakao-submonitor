"""Application configuration persistence, DND schedule, and keyword filter helpers."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from paths import config_path as default_config_path

MAX_TARGET_ROOMS = 10
VALID_THEMES = ("kakao_dark", "slate_dark", "clean_light")
VALID_DISMISS_MODES = ("manual", "auto")
VALID_READ_MODES = ("copy", "uia", "ocr")
VALID_POSITIONS = (
    "center",
    "top_center",
    "bottom_center",
    "top_left",
    "top_right",
    "bottom_left",
    "bottom_right",
    "custom",
)

_HHMM_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def _clamp_int(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        n = int(round(float(value)))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _clamp_float(value: Any, default: float, lo: float, hi: float) -> float:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, f))


def _dedupe_str_list(items: Any, limit: Optional[int] = None) -> list[str]:
    if isinstance(items, str):
        raw_list = [x.strip() for x in items.split(",")]
    elif isinstance(items, (list, tuple, set)):
        raw_list = [str(x or "").strip() for x in items]
    else:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for item in raw_list:
        if not item:
            continue
        key = item.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
        if limit is not None and len(out) >= limit:
            break
    return out


def parse_hhmm(value: str) -> Optional[tuple[int, int]]:
    """Parse an HH:MM 24-hour time string into (hour, minute), or None if invalid."""
    m = _HHMM_RE.match(str(value or "").strip())
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)))


def normalize_hhmm(value: Any, default: str) -> str:
    parsed = parse_hhmm(str(value or ""))
    if parsed is None:
        return default
    return f"{parsed[0]:02d}:{parsed[1]:02d}"


def is_in_dnd_window(
    start_hhmm: str,
    end_hhmm: str,
    now: Optional[datetime] = None,
) -> bool:
    """Return True if `now` falls inside the [start_hhmm, end_hhmm) Do-Not-Disturb window."""
    s = parse_hhmm(start_hhmm)
    e = parse_hhmm(end_hhmm)
    if s is None or e is None:
        return False
    cur = now or datetime.now()
    cur_min = cur.hour * 60 + cur.minute
    start_min = s[0] * 60 + s[1]
    end_min = e[0] * 60 + e[1]
    if start_min == end_min:
        return False
    if start_min < end_min:
        return start_min <= cur_min < end_min
    # Overnight window (e.g. 23:00 -> 08:00)
    return cur_min >= start_min or cur_min < end_min


def matches_keyword_filter(text: str, keywords: list[str]) -> bool:
    """Return True if keywords is empty or text contains any keyword (case-insensitive)."""
    cleaned = [str(k or "").strip().lower() for k in keywords if str(k or "").strip()]
    if not cleaned:
        return True
    hay = str(text or "").lower()
    return any(k in hay for k in cleaned)


@dataclass
class AppConfig:
    target_names: list[str] = field(default_factory=list)
    monitor_device: str = ""
    position_mode: str = "center"
    custom_x: Optional[int] = None
    custom_y: Optional[int] = None
    theme: str = "kakao_dark"
    font_size: int = 26
    card_width_ratio: float = 0.68
    card_height_ratio: float = 0.76
    custom_width: Optional[int] = None
    custom_height: Optional[int] = None
    opacity: float = 0.96
    dismiss_mode: str = "manual"
    auto_dismiss_seconds: int = 12
    watch_open_chatroom: bool = True
    watch_popup: bool = True
    chatroom_read_mode: str = "copy"
    suppress_when_focused: bool = True
    poll_interval_ms: int = 600
    keyword_filter: list[str] = field(default_factory=list)
    dnd_enabled: bool = False
    dnd_start: str = "23:00"
    dnd_end: str = "08:00"
    auto_start: bool = False

    @property
    def target_name(self) -> str:
        """Primary chatroom name (first entry of target_names) for backward compatibility."""
        return self.target_names[0] if self.target_names else ""

    def normalize(self) -> "AppConfig":
        self.target_names = _dedupe_str_list(self.target_names, limit=MAX_TARGET_ROOMS)
        self.monitor_device = str(self.monitor_device or "").strip()
        if self.position_mode not in VALID_POSITIONS:
            self.position_mode = "center"
        self.custom_x = self._normalize_opt_int(self.custom_x)
        self.custom_y = self._normalize_opt_int(self.custom_y)
        if self.position_mode == "custom" and (self.custom_x is None or self.custom_y is None):
            self.position_mode = "center"
        if self.theme == "rose_dark":
            self.theme = "slate_dark"
        if self.theme not in VALID_THEMES:
            self.theme = "kakao_dark"
        self.font_size = _clamp_int(self.font_size, 26, 18, 44)
        self.card_width_ratio = _clamp_float(self.card_width_ratio, 0.68, 0.25, 0.95)
        self.card_height_ratio = _clamp_float(self.card_height_ratio, 0.76, 0.25, 0.95)
        self.custom_width = self._normalize_opt_int(self.custom_width)
        if self.custom_width is not None:
            self.custom_width = max(380, min(3840, self.custom_width))
        self.custom_height = self._normalize_opt_int(self.custom_height)
        if self.custom_height is not None:
            self.custom_height = max(240, min(2160, self.custom_height))
        self.opacity = _clamp_float(self.opacity, 0.96, 0.75, 1.0)
        if self.dismiss_mode not in VALID_DISMISS_MODES:
            self.dismiss_mode = "manual"
        self.auto_dismiss_seconds = _clamp_int(self.auto_dismiss_seconds, 12, 3, 120)
        self.watch_open_chatroom = bool(self.watch_open_chatroom)
        self.watch_popup = bool(self.watch_popup)
        if self.chatroom_read_mode not in VALID_READ_MODES:
            self.chatroom_read_mode = "copy"
        self.suppress_when_focused = bool(self.suppress_when_focused)
        self.poll_interval_ms = _clamp_int(self.poll_interval_ms, 600, 250, 5000)
        self.keyword_filter = _dedupe_str_list(self.keyword_filter, limit=50)
        self.dnd_enabled = bool(self.dnd_enabled)
        self.dnd_start = normalize_hhmm(self.dnd_start, "23:00")
        self.dnd_end = normalize_hhmm(self.dnd_end, "08:00")
        self.auto_start = bool(self.auto_start)
        return self

    @staticmethod
    def _normalize_opt_int(value: Any) -> Optional[int]:
        if value is None or value == "":
            return None
        try:
            return int(round(float(value)))
        except (TypeError, ValueError):
            return None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppConfig":
        raw = dict(data or {})
        # Migrate legacy single target_name field
        if not raw.get("target_names") and raw.get("target_name"):
            raw["target_names"] = [str(raw["target_name"]).strip()]
        valid_keys = cls.__dataclass_fields__.keys()
        filtered = {k: v for k, v in raw.items() if k in valid_keys}
        return cls(**filtered).normalize()

    @classmethod
    def load(cls, path: Path | str | None = None) -> "AppConfig":
        p = Path(path) if path is not None else default_config_path()
        if not p.exists():
            return cls()
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return cls.from_dict(raw)
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            pass
        return cls()

    def save(self, path: Path | str | None = None) -> None:
        self.normalize()
        p = Path(path) if path is not None else default_config_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp.replace(p)
