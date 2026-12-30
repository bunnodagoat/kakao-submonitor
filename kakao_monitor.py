"""KakaoTalk message detection, OCR bubble parsing, copy-mode parser, and deduplication."""

from __future__ import annotations

import hashlib
import math
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Optional

import cv2
import numpy as np
from PIL import Image

from config import AppConfig, is_in_dnd_window, matches_keyword_filter
from ocr_engine import OcrLine, OcrResult, WindowsOcrEngine
from uia_reader import WindowsUiaReader, extract_messages_from_uia
from win32_utils import (
    capture_window_image,
    find_kakao_chatroom,
    find_kakao_popups,
    get_foreground_hwnd,
    get_window_rect,
    is_conflicting_modifier_held,
    is_window_minimized,
    is_window_valid,
    read_chatroom_text_via_copy,
)

# Regex patterns for Korean KakaoTalk metadata (colon-optional for OCR noise like "1, 오전 1201")
_TIME_ONLY_RE = re.compile(
    r"^(?:(?:\d{1,2}\s*[,.;]?\s*)?(?:오전|오후)\s*(?:1[0-2]|0?[1-9])\s*[:.;,]?\s*[0-5]\d)$"
)
_INLINE_TIME_RE = re.compile(
    r"(?:오전|오후)\s*(?:1[0-2]|0?[1-9])\s*[:.;,]?\s*[0-5]\d"
)
_TRAILING_TIME_RE = re.compile(
    r"(?:\s+\d{1,2}\s*[,.;]?)?\s*(?:오전|오후)\s*(?:1[0-2]|0?[1-9])\s*[:.;,]?\s*[0-5]\d\s*$"
)
_LEADING_TIME_RE = re.compile(
    r"^(?:\d{1,2}\s*[,.;]?\s*)?(?:오전|오후)\s*(?:1[0-2]|0?[1-9])\s*[:.;,]?\s*[0-5]\d\s*"
)
_DATE_DIVIDER_RE = re.compile(
    r"\d{4}\s*년\s*\d{1,2}\s*월\s*\d{1,2}\s*일"
    r"(?:\s*[월화수목금토일]요일)?"
)
_UNREAD_NUM_RE = re.compile(r"^\d{1,3}$")
_COPIED_MSG_RE = re.compile(
    r"^\[(?P<sender>[^\]]+)\]\s*\[(?P<time>(?:오전|오후)\s*\d{1,2}:\d{2})\]\s*(?P<text>.*)$"
)
_COPIED_DATE_RE = re.compile(r"^-+\s*\d{4}년\s*\d{1,2}월\s*\d{1,2}일.*-+$")
_PHOTO_COUNT_RE = re.compile(r"^사진\s*\d+\s*장$")
_PUNCT_SPACE_RE = re.compile(r"[\s\W_]+", re.UNICODE)


@dataclass(frozen=True)
class IncomingMessage:
    sender: str
    text: str
    timestamp: str
    source: str  # "chat_ocr", "chat_copy", "popup", "test"
    image: Optional[Image.Image] = None
    is_emoticon: bool = False
    is_photo: bool = False
    room_name: str = ""


def is_emoticon_message(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False
    t_clean = t.strip("()[] ")
    if t_clean in ("이모티콘", "이모티콘을 보냈습니다.", "이모티콘을 보냈습니다"):
        return True
    first_line = t.splitlines()[0].strip("()[] ")
    if first_line == "이모티콘":
        return True
    return t_clean.startswith("이모티콘") and len(t_clean) <= 14


def is_photo_message(text: str) -> bool:
    t = (text or "").strip()
    if t in ("사진", "사진을 보냈습니다.", "사진을 보냈습니다"):
        return True
    return bool(_PHOTO_COUNT_RE.match(t))


_LAST_MEDIA_DIAG = ""


def get_last_media_diag() -> str:
    """Return the last recorded photo/emoticon detection diagnostic line."""
    return _LAST_MEDIA_DIAG


def _record_media_diag(text: str) -> None:
    global _LAST_MEDIA_DIAG
    _LAST_MEDIA_DIAG = str(text or "")


def _image_digest(img: Optional[Image.Image]) -> str:
    if img is None:
        return ""
    thumb = np.asarray(img.convert("L").resize((32, 32)), dtype=np.uint8)
    return hashlib.md5(thumb.tobytes()).hexdigest()


def _is_uniform_image(img: Optional[Image.Image]) -> bool:
    if img is None:
        return True
    arr = np.asarray(img)
    if arr.size == 0:
        return True
    if arr.max() < 6:
        return True
    if float(arr.std()) < 0.8:
        return True
    return False


def _is_photo_loading_placeholder(img: Optional[Image.Image]) -> bool:
    """Detect KakaoTalk's solid gray or [mountain icon] photo loading placeholder box."""
    if img is None or img.width < 20 or img.height < 20:
        return True
    arr = np.asarray(img.convert("RGB"))
    if float(arr.std()) < 12.0:
        return True
    h, w = arr.shape[:2]
    y0 = int(h * 0.12)
    y1 = max(y0 + 8, int(h * 0.88))
    x0 = int(w * 0.12)
    x1 = max(x0 + 8, int(w * 0.88))
    inner = arr[y0:y1, x0:x1]
    med = np.median(inner.reshape(-1, 3), axis=0)
    flat_ratio = float(
        np.mean(np.max(np.abs(inner.astype(np.int16) - med.astype(np.int16)), axis=2) <= 12)
    )
    chroma = float(
        np.mean(
            np.max(inner, axis=2).astype(np.int16) - np.min(inner, axis=2).astype(np.int16)
        )
    )
    return bool(flat_ratio >= 0.78 and chroma < 10.0)


def _capture_chat_list(chat_hwnd: int, list_hwnd: int) -> Optional[Image.Image]:
    """Capture list_hwnd, falling back to cropping chat_hwnd if list_hwnd renders black/uniform."""
    img = capture_window_image(list_hwnd, allow_screen_fallback=False)
    if img is not None and img.width >= 40 and img.height >= 60 and not _is_uniform_image(img):
        return img
    if chat_hwnd and is_window_valid(chat_hwnd) and not is_window_minimized(chat_hwnd):
        parent_img = capture_window_image(chat_hwnd, allow_screen_fallback=False)
        if parent_img is not None and parent_img.width >= 80 and parent_img.height >= 80:
            cl, ct, cr, cb = get_window_rect(chat_hwnd)
            ll, lt, lr, lb = get_window_rect(list_hwnd)
            x0 = max(0, ll - cl)
            y0 = max(0, lt - ct)
            x1 = min(parent_img.width, lr - cl)
            y1 = min(parent_img.height, lb - ct)
            if (x1 - x0) >= 40 and (y1 - y0) >= 60:
                cropped = parent_img.crop((x0, y0, x1, y1))
                if not _is_uniform_image(cropped):
                    return cropped
    return img


def extract_media_crop(
    img: Optional[Image.Image],
    kind: str = "emoticon",
    allow_right_fallback: bool = False,
    prev_img: Optional[Image.Image] = None,
    force_fallback: bool = False,
) -> Optional[Image.Image]:
    """Crop the bottom-most KakaoTalk emoticon or photo thumbnail (solid bg, custom wallpaper diff, or fallback)."""
    if img is None or img.width < 120 or img.height < 100:
        return None

    is_photo = kind == "photo"
    arr = np.asarray(img.convert("RGB"))
    h, w = arr.shape[:2]
    if is_photo:
        crop_top = max(0, h - min(int(h * 0.85), 620))
    else:
        crop_top = max(0, h - min(int(h * 0.62), 420))
    right_trim = max(8, int(w * 0.03))
    region_w = max(60, w - right_trim)
    region = arr[crop_top:h, 0:region_w]
    rh, rw = region.shape[:2]
    if rh < 60 or rw < 100:
        return None

    # Multi-strip background sampling so right-aligned photos never corrupt bg_rgb/bg_mad
    strips = [
        region[:, 0:min(10, rw)],
        region[:, max(0, rw - 10):rw],
        region[max(0, rh - 8):rh, :],
        region[:, int(rw * 0.86):rw],
    ]
    bg_rgb = None
    bg_mad = float("inf")
    for strip in strips:
        if strip.size == 0:
            continue
        rgb = np.median(strip.reshape(-1, 3), axis=0)
        mad = float(np.median(np.abs(strip.astype(np.float32) - rgb.astype(np.float32))))
        if mad < bg_mad:
            bg_mad = mad
            bg_rgb = rgb
    assert bg_rgb is not None

    min_side = 48 if is_photo else 42
    max_x_ratio = 0.30 if is_photo else 0.48
    max_cx_ratio = 0.62 if is_photo else 0.66

    def _extract_from_fg(
        fg_mask: np.ndarray,
        ksize: int,
        w_ratio: float,
        min_side_override: Optional[int] = None,
    ) -> Optional[Image.Image]:
        # Remove full-width horizontal Ctrl+A selection / divider bands so rows never weld together
        work = fg_mask.copy()
        full_rows = np.mean(work > 0, axis=1) >= 0.94
        if np.any(full_rows):
            work[full_rows, :] = 0

        if ksize <= 1:
            closed_raw = work
        else:
            kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ksize, ksize))
            closed_raw = cv2.morphologyEx(work, cv2.MORPH_CLOSE, kernel)

        # Dynamically exclude the far-left profile avatar column for left-side candidates
        fg_left = work.copy()
        scan_w = min(84, int(rw * 0.22))
        col_active = np.sum(fg_left[:, :scan_w] > 0, axis=0) > max(2, int(rh * 0.015))
        avatar_cut = min(46, int(rw * 0.12)) if rw >= 260 else 0
        in_run = False
        gap_start = -1
        for cx in range(scan_w):
            if col_active[cx]:
                if cx < 56:
                    in_run = True
                elif in_run and gap_start >= 0 and (cx - gap_start) >= 4:
                    avatar_cut = cx
                    break
                gap_start = -1
            else:
                if in_run and gap_start < 0:
                    gap_start = cx
        if in_run and gap_start >= 0 and (scan_w - gap_start) >= 4:
            avatar_cut = gap_start + 4
        if avatar_cut > 0:
            fg_left[:, :avatar_cut] = 0

        if ksize <= 1:
            closed_left = fg_left
        else:
            kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ksize, ksize))
            closed_left = cv2.morphologyEx(fg_left, cv2.MORPH_CLOSE, kernel)

        eff_min = min_side_override if min_side_override is not None else min_side

        def _valid_size(cw: int, ch: int) -> bool:
            if cw >= rw * w_ratio:
                return False
            return (cw >= eff_min and ch >= eff_min) or (is_photo and cw >= 100 and ch >= 28)

        num_l, _, stats_l, _ = cv2.connectedComponentsWithStats(closed_left, connectivity=8)
        all_left_pool: list[tuple[int, int, int, int, int]] = []
        left_candidates: list[tuple[int, int, int, int, int]] = []
        for lbl in range(1, num_l):
            x = int(stats_l[lbl, cv2.CC_STAT_LEFT])
            y = int(stats_l[lbl, cv2.CC_STAT_TOP])
            cw = int(stats_l[lbl, cv2.CC_STAT_WIDTH])
            ch = int(stats_l[lbl, cv2.CC_STAT_HEIGHT])
            if not _valid_size(cw, ch):
                continue
            item = (y + ch, x, y, cw, ch)
            all_left_pool.append(item)
            center_x = x + cw / 2.0
            if x <= rw * max_x_ratio and center_x <= rw * max_cx_ratio:
                left_candidates.append(item)
        left_candidates.sort(key=lambda item: item[0], reverse=True)

        all_right_pool: list[tuple[int, int, int, int, int]] = []
        right_candidates: list[tuple[int, int, int, int, int]] = []
        if allow_right_fallback:
            num_r, _, stats_r, _ = cv2.connectedComponentsWithStats(closed_raw, connectivity=8)
            for lbl in range(1, num_r):
                x = int(stats_r[lbl, cv2.CC_STAT_LEFT])
                y = int(stats_r[lbl, cv2.CC_STAT_TOP])
                cw = int(stats_r[lbl, cv2.CC_STAT_WIDTH])
                ch = int(stats_r[lbl, cv2.CC_STAT_HEIGHT])
                if not _valid_size(cw, ch):
                    continue
                item = (y + ch, x, y, cw, ch)
                all_right_pool.append(item)
                center_x = x + cw / 2.0
                if (x + cw) >= rw * 0.68 and center_x >= rw * 0.38:
                    right_candidates.append(item)
            right_candidates.sort(key=lambda item: item[0], reverse=True)

        use_right = False
        if left_candidates:
            if (
                allow_right_fallback
                and right_candidates
                and right_candidates[0][0] > left_candidates[0][0] + 40
            ):
                use_right = True
        elif allow_right_fallback and right_candidates:
            use_right = True
        else:
            return None

        chosen = right_candidates if use_right else left_candidates
        merge_pool = all_right_pool if use_right else all_left_pool
        anchor = chosen[0]
        _, x, y, cw, ch = anchor
        mx0, my0, mx1, my1 = x, y, x + cw, y + ch

        if is_photo and len(merge_pool) > 1:
            gap = 10
            used = {anchor}
            merged = True
            while merged:
                merged = False
                for cand in merge_pool:
                    if cand in used:
                        continue
                    _, ox, oy, ocw, och = cand
                    ox1, oy1 = ox + ocw, oy + och
                    if ox <= mx1 + gap and ox1 >= mx0 - gap and oy <= my1 + gap and oy1 >= my0 - gap:
                        nx0 = min(mx0, ox)
                        ny0 = min(my0, oy)
                        nx1 = max(mx1, ox1)
                        ny1 = max(my1, oy1)
                        side_ok = (nx1 >= rw * 0.68) if use_right else (nx0 <= rw * max_x_ratio)
                        if (nx1 - nx0) < rw * w_ratio and side_ok:
                            mx0, my0, mx1, my1 = nx0, ny0, nx1, ny1
                            used.add(cand)
                            merged = True
        elif not is_photo and len(merge_pool) > 1:
            gap = 12
            max_emo_w = min(240, int(rw * w_ratio))
            max_emo_h = 240
            used = {anchor}
            merged = True
            while merged:
                merged = False
                for cand in merge_pool:
                    if cand in used:
                        continue
                    _, ox, oy, ocw, och = cand
                    ox1, oy1 = ox + ocw, oy + och
                    if ox <= mx1 + gap and ox1 >= mx0 - gap and oy <= my1 + gap and oy1 >= my0 - gap:
                        nx0 = min(mx0, ox)
                        ny0 = min(my0, oy)
                        nx1 = max(mx1, ox1)
                        ny1 = max(my1, oy1)
                        side_ok = (nx1 >= rw * 0.68) if use_right else (nx0 <= rw * max_x_ratio)
                        if (nx1 - nx0) <= max_emo_w and (ny1 - ny0) <= max_emo_h and side_ok:
                            mx0, my0, mx1, my1 = nx0, ny0, nx1, ny1
                            used.add(cand)
                            merged = True

        pad = 8
        x0 = max(0, mx0 - pad)
        y0 = max(0, my0 - pad)
        x1 = min(rw, mx1 + pad)
        y1 = min(rh, my1 + pad)
        return Image.fromarray(region[y0:y1, x0:x1].copy(), mode="RGB")

    # Compute solid-bg foreground ratio once so custom wallpapers with uniform edge strips are detected
    fg: Optional[np.ndarray] = None
    diff_solid: Optional[np.ndarray] = None
    fg_ratio = 1.0
    if bg_mad <= 18.0:
        diff_solid = np.max(np.abs(region.astype(np.int16) - bg_rgb.astype(np.int16)), axis=2)
        fg = (diff_solid > 16).astype(np.uint8) * 255
        fg_ratio = float(np.mean(fg > 0))
        col_l_fg = float(np.mean(fg[:, int(rw * 0.14):int(rw * 0.34)] > 0))
        col_r_fg = float(np.mean(fg[:, int(rw * 0.66):int(rw * 0.86)] > 0))
        row_top_fg = float(np.mean(fg[:max(20, int(rh * 0.25)), :] > 0))
        is_custom_wallpaper = (fg_ratio >= 0.72) or (
            fg_ratio >= 0.35 and col_l_fg >= 0.35 and col_r_fg >= 0.35 and row_top_fg >= 0.35
        )
    else:
        is_custom_wallpaper = True

    # Layer B (priority ONLY on custom/busy wallpapers): Static custom wallpaper frame-diff segmentation
    if prev_img is not None and prev_img.size == img.size and is_custom_wallpaper:
        prev_arr = np.asarray(prev_img.convert("RGB"))
        prev_region = prev_arr[crop_top:h, 0:region_w]
        diff_prev = np.max(np.abs(region.astype(np.int16) - prev_region.astype(np.int16)), axis=2)
        fg_diff = (diff_prev > 18).astype(np.uint8) * 255
        if float(np.mean(fg_diff > 0)) < 0.60:
            if is_photo:
                for ks, wr in ((1, 0.92), (7, 0.94), (15, 0.97)):
                    res_diff = _extract_from_fg(fg_diff, ks, wr)
                    if res_diff is not None:
                        return res_diff
            else:
                res_diff = _extract_from_fg(fg_diff, 9, 0.92, 24 if force_fallback else None)
                if res_diff is not None:
                    return res_diff

    # Layer A: Solid-background segmentation (always runs first on solid-theme KakaoTalk rooms)
    if fg is not None and not is_custom_wallpaper:
        if is_photo:
            for ks, wr in ((1, 0.92), (5, 0.92), (15, 0.97)):
                res = _extract_from_fg(fg, ks, wr)
                if res is not None:
                    return res
        else:
            for ks, wr, ms in ((9, 0.92, None), (13, 0.94, 24)):
                res = _extract_from_fg(fg, ks, wr, ms)
                if res is not None:
                    return res
            if force_fallback and diff_solid is not None:
                fg_soft = (diff_solid > 10).astype(np.uint8) * 255
                res_soft = _extract_from_fg(fg_soft, 13, 0.96, 24)
                if res_soft is not None:
                    return res_soft
        if not allow_right_fallback and not force_fallback:
            return None

    # Fallback frame-diff if Layer A returned nothing on a solid-theme frame
    if prev_img is not None and prev_img.size == img.size and not is_custom_wallpaper:
        prev_arr = np.asarray(prev_img.convert("RGB"))
        prev_region = prev_arr[crop_top:h, 0:region_w]
        diff_prev = np.max(np.abs(region.astype(np.int16) - prev_region.astype(np.int16)), axis=2)
        fg_diff = (diff_prev > 18).astype(np.uint8) * 255
        if is_photo:
            for ks, wr in ((1, 0.92), (7, 0.94), (15, 0.97)):
                res_diff = _extract_from_fg(fg_diff, ks, wr)
                if res_diff is not None:
                    return res_diff
        else:
            res_diff = _extract_from_fg(fg_diff, 9, 0.92, 24 if force_fallback else None)
            if res_diff is not None:
                return res_diff

    # Layer C: Single-frame custom wallpaper or forced media fallback
    if is_custom_wallpaper or ((force_fallback or allow_right_fallback) and not _is_uniform_image(img)):
        if is_photo:
            y0 = max(0, rh - min(340, int(rh * 0.75)))
            y1 = max(y0 + 100, rh - 6)
            lx0 = min(50, int(rw * 0.13))
            lx1 = min(rw - 16, max(lx0 + 180, int(rw * 0.76)))
            left_patch = region[y0:y1, lx0:lx1]
            if allow_right_fallback:
                rx0 = int(rw * 0.24)
                rx1 = max(rx0 + 120, rw - 10)
                right_patch = region[y0:y1, rx0:rx1]
                if float(right_patch.std()) > float(left_patch.std()):
                    return Image.fromarray(right_patch.copy(), mode="RGB")
            return Image.fromarray(left_patch.copy(), mode="RGB")

        x0 = min(50, int(rw * 0.13))
        x1 = min(rw - 20, max(x0 + 140, int(rw * 0.62)))
        y0 = max(0, rh - min(210, int(rh * 0.60)))
        y1 = max(y0 + 80, rh - 6)
        left_patch = region[y0:y1, x0:x1]
        if allow_right_fallback:
            rx0 = int(rw * 0.38)
            rx1 = max(rx0 + 120, rw - 10)
            right_patch = region[y0:y1, rx0:rx1]
            if float(right_patch.std()) > float(left_patch.std()):
                return Image.fromarray(right_patch.copy(), mode="RGB")
        return Image.fromarray(left_patch.copy(), mode="RGB")

    return None


def extract_emoticon_crop(
    img: Optional[Image.Image],
    allow_right_fallback: bool = False,
    prev_img: Optional[Image.Image] = None,
    force_fallback: bool = False,
) -> Optional[Image.Image]:
    """Crop the bottom-most KakaoTalk emoticon sticker from a chatroom image."""
    return extract_media_crop(
        img,
        kind="emoticon",
        allow_right_fallback=allow_right_fallback,
        prev_img=prev_img,
        force_fallback=force_fallback,
    )


def extract_photo_crop(
    img: Optional[Image.Image],
    allow_right_fallback: bool = False,
    prev_img: Optional[Image.Image] = None,
    force_fallback: bool = False,
) -> Optional[Image.Image]:
    """Crop the bottom-most KakaoTalk photo or photo grid from a chatroom image."""
    return extract_media_crop(
        img,
        kind="photo",
        allow_right_fallback=allow_right_fallback,
        prev_img=prev_img,
        force_fallback=force_fallback,
    )


def has_visual_change(prev_arr: np.ndarray, curr_arr: np.ndarray) -> bool:
    """Detect even tiny 1-character message bubbles without firing on idle frames."""
    abs_diff = np.abs(curr_arr - prev_arr)
    return bool(float(np.mean(abs_diff)) > 0.8 or int(np.sum(abs_diff > 15)) >= 120)


def should_accept_copied_sender(
    sender: str,
    target_name: str,
    all_parsed: list[tuple[str, str, str]],
) -> bool:
    """Accept incoming messages for both 1:1 chats (exact target match) and group/renamed chats."""
    s = (sender or "").strip()
    if not s or s == "나":
        return False
    has_target_sender = any(names_match(p_sender, target_name) for p_sender, _, _ in all_parsed)
    if has_target_sender:
        return names_match(s, target_name)
    # Group chat (e.g. "MBTI 아지트🧩") or renamed room where sender names differ from room title
    return True


def compute_diff_copied_entries(
    prev_tail: Optional[list[tuple[str, str, str]]],
    prev_total_len: int,
    full_parsed: list[tuple[str, str, str]],
    tail_size: int = 25,
) -> list[tuple[str, str, str]]:
    """Compute newly appended copied-chat entries without losing consecutive identical emoticons."""
    curr_tail = full_parsed[-tail_size:]
    if prev_tail is None or not curr_tail:
        return []

    curr_total = len(full_parsed)
    # Exact count delta handles > tail_size history AND identical consecutive emoticons accurately
    if prev_total_len > 0 and curr_total > prev_total_len:
        delta = curr_total - prev_total_len
        if delta <= len(full_parsed):
            # Verify tail prefix sanity when overlap is available
            if delta < tail_size:
                overlap = tail_size - delta
                prev_keys = [f"{s}|{tm}|{tx}" for s, tm, tx in prev_tail[-overlap:]]
                curr_keys = [f"{s}|{tm}|{tx}" for s, tm, tx in full_parsed[-(overlap + delta):-delta]]
                if prev_keys == curr_keys:
                    return full_parsed[-delta:]
            else:
                return curr_tail[-min(delta, 5):]

    prev_keys = [f"{s}|{tm}|{tx}" for s, tm, tx in prev_tail]
    curr_keys = [f"{s}|{tm}|{tx}" for s, tm, tx in curr_tail]
    if prev_keys == curr_keys:
        return []

    max_ov = min(len(prev_keys), len(curr_keys))
    overlap = 0
    for k in range(max_ov, 0, -1):
        if prev_keys[-k:] == curr_keys[:k]:
            overlap = k
            break
    return curr_tail[overlap:] if overlap > 0 else curr_tail[-2:]


def current_korean_time() -> str:
    now = datetime.now()
    period = "오전" if now.hour < 12 else "오후"
    hour12 = now.hour % 12 or 12
    return f"{period} {hour12}:{now.minute:02d}"


def normalize_name(name: str) -> str:
    return _PUNCT_SPACE_RE.sub("", (name or "").strip()).lower()


def normalize_text_for_match(text: str) -> str:
    return re.sub(r"\s+", "", (text or "").strip()).lower()


def _edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        curr = [i]
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[-1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def names_match(candidate: str, target: str) -> bool:
    c_compact = re.sub(r"\s+", "", (candidate or "").strip()).lower()
    t_compact = re.sub(r"\s+", "", (target or "").strip()).lower()
    if not c_compact or not t_compact:
        return False
    if c_compact == t_compact or t_compact in c_compact:
        return True

    c = normalize_name(c_compact)
    t = normalize_name(t_compact)
    if not c or not t:
        return False
    if c == t or t in c:
        return True
    # Only allow reverse substring if candidate is reasonably long (avoids matching "김" to "김민지")
    if len(c) >= 2 and len(c) >= max(2, int(len(t) * 0.7)) and c in t:
        return True
    # Tolerate 1-character OCR confusion (e.g. "단톡방" -> "단독방") for names >= 3 chars
    if len(t) >= 3 and len(c) == len(t) and _edit_distance(c, t) <= 1:
        return True
    return False


def is_noise_line(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return True
    # Remove spaces when checking timestamp/number noise
    if _TIME_ONLY_RE.match(t):
        return True
    if _DATE_DIVIDER_RE.fullmatch(t):
        return True
    # Standalone unread badge digits (e.g. "1", "2")
    if _UNREAD_NUM_RE.match(t):
        return True
    # Lone punctuation
    if not any(ch.isalnum() for ch in t):
        return True
    return False


def _strip_trailing_inline_time(text: str) -> str:
    """Remove trailing/leading KakaoTalk timestamp (and unread digit) if OCR merged it onto a bubble line."""
    cleaned = _TRAILING_TIME_RE.sub("", text).strip()
    cleaned = _LEADING_TIME_RE.sub("", cleaned).strip()
    return cleaned


def _estimate_solid_bg(arr: np.ndarray) -> Optional[np.ndarray]:
    """Return per-channel median bg RGB if the right margin is a solid KakaoTalk theme color."""
    if arr.ndim != 3 or arr.shape[1] < 60 or arr.shape[0] < 20:
        return None
    rw = arr.shape[1]
    margin = arr[:, int(rw * 0.80):max(int(rw * 0.80) + 1, rw - max(4, int(rw * 0.03)))]
    if margin.size == 0:
        return None
    bg_rgb = np.median(margin.reshape(-1, 3), axis=0)
    bg_mad = float(np.median(np.abs(margin.astype(np.float32) - bg_rgb.astype(np.float32))))
    if bg_mad <= 18.0:
        return bg_rgb
    return None


def _find_clean_crop_top(img: Image.Image, target_ratio: float = 0.45) -> int:
    """Pick a background-only horizontal row near target_ratio so OCR never slices a bubble in half."""
    h, w = img.height, img.width
    default_top = int(h * target_ratio)
    if h < 120 or w < 100:
        return default_top

    arr = np.asarray(img.convert("RGB"))
    bg_rgb = _estimate_solid_bg(arr)
    if bg_rgb is None:
        return default_top

    y_lo = max(0, int(h * 0.32))
    y_hi = min(h - 40, int(h * 0.58))
    if y_hi <= y_lo:
        return default_top

    x_lo = max(0, int(w * 0.12))
    x_hi = max(x_lo + 20, w - max(8, int(w * 0.04)))
    band = arr[y_lo:y_hi, x_lo:x_hi].astype(np.int16)
    is_bg = np.max(np.abs(band - bg_rgb.astype(np.int16)), axis=2) <= 18
    row_bg_ratio = np.mean(is_bg, axis=1)

    best_y = default_top
    best_dist = h
    for offset, ratio in enumerate(row_bg_ratio):
        if ratio >= 0.96:
            y = y_lo + offset
            dist = abs(y - default_top)
            if dist < best_dist:
                best_dist = dist
                best_y = y
    return best_y


def _group_lines_into_bubbles(
    lines: list[OcrLine],
    img_w: int,
    has_bg_gap: Optional[Callable[[int, int, int, int], bool]] = None,
) -> list[list[OcrLine]]:
    """Group OCR lines belonging to the same KakaoTalk message bubble."""
    if not lines:
        return []

    # Sort top-to-bottom, left-to-right
    sorted_lines = sorted(lines, key=lambda ln: (ln.y, ln.x))

    # First filter out obvious isolated timestamp/unread lines that sit beside a bubble
    content_lines: list[OcrLine] = []
    for ln in sorted_lines:
        t = ln.text.strip()
        if _TIME_ONLY_RE.match(t) or _UNREAD_NUM_RE.match(t):
            continue
        if _DATE_DIVIDER_RE.search(t) and len(t) <= 24:
            continue
        content_lines.append(ln)

    if not content_lines:
        return []

    # Merge lines sitting on the exact same horizontal row (e.g. OCR split a bubble row)
    rows: list[list[OcrLine]] = []
    for ln in content_lines:
        placed = False
        for row in rows:
            ref = row[0]
            v_overlap = min(ln.bottom, ref.bottom) - max(ln.y, ref.y)
            min_h = max(1, min(ln.h, ref.h))
            if v_overlap > min_h * 0.45:
                # Only merge on same row if horizontally close (not separate bubbles)
                row_right = max(x.right for x in row)
                row_left = min(x.x for x in row)
                h_gap = max(ln.x - row_right, row_left - ln.right)
                if h_gap < max(45, img_w * 0.12):
                    row.append(ln)
                    placed = True
                    break
        if not placed:
            rows.append([ln])

    merged_lines: list[OcrLine] = []
    for row in rows:
        row.sort(key=lambda ln: ln.x)
        if len(row) == 1:
            merged_lines.append(row[0])
        else:
            x0 = min(ln.x for ln in row)
            y0 = min(ln.y for ln in row)
            x1 = max(ln.right for ln in row)
            y1 = max(ln.bottom for ln in row)
            text = " ".join(ln.text.strip() for ln in row if ln.text.strip())
            merged_lines.append(OcrLine(text=text, x=x0, y=y0, w=x1 - x0, h=y1 - y0))

    # Re-sort merged rows top-to-bottom
    merged_lines.sort(key=lambda ln: (ln.y, ln.x))

    bubbles: list[list[OcrLine]] = []
    for ln in merged_lines:
        if not bubbles:
            bubbles.append([ln])
            continue
        prev_bubble = bubbles[-1]
        prev = prev_bubble[-1]
        prev_left = min(p.x for p in prev_bubble)
        prev_right = max(p.right for p in prev_bubble)
        v_gap = ln.y - prev.bottom
        max_h = max(ln.h, prev.h, 14)

        same_side_left = (ln.x / max(1, img_w) <= 0.40) and (prev_left / max(1, img_w) <= 0.40)
        same_side_right = (ln.x / max(1, img_w) > 0.40) and (prev_left / max(1, img_w) > 0.40)
        x_close = abs(ln.x - prev_left) <= max(45, img_w * 0.14) or (
            same_side_right and abs(ln.right - prev_right) <= max(45, img_w * 0.14)
        )

        # Keep sender name glued to its immediate bubble below, but split separate bubbles if background separates them
        gap_limit = max(18, int(max_h * 1.15))
        separated_by_bg = False
        if has_bg_gap is not None and v_gap > 1:
            span_x0 = min(prev_left, ln.x)
            span_x1 = max(prev_right, ln.right)
            separated_by_bg = has_bg_gap(prev.bottom, ln.y, span_x0, span_x1)

        if (same_side_left or same_side_right) and x_close and -8 <= v_gap <= gap_limit and not separated_by_bg:
            prev_bubble.append(ln)
        else:
            bubbles.append([ln])

    return bubbles


def extract_incoming_messages_from_chat_ocr(
    ocr_result: OcrResult,
    target_name: str,
    recent_self_texts: Optional[set[str]] = None,
    source_image: Optional[Image.Image] = None,
    drop_top_clipped: bool = False,
) -> list[str]:
    """Extract only left-aligned incoming messages from a KakaoTalk chatroom OCR result."""
    if not ocr_result or not ocr_result.lines or ocr_result.width <= 0:
        return []

    img_w = ocr_result.width
    lines = ocr_result.lines
    if drop_top_clipped:
        lines = [ln for ln in lines if ln.y > 5]
        if not lines:
            return []

    has_bg_gap: Optional[Callable[[int, int, int, int], bool]] = None
    if source_image is not None and source_image.width >= 60 and source_image.height >= 20:
        src_arr = np.asarray(source_image.convert("RGB"))
        bg_rgb = _estimate_solid_bg(src_arr)
        if bg_rgb is not None:
            sh, sw = src_arr.shape[:2]
            bg_i16 = bg_rgb.astype(np.int16)

            def _has_bg_gap(y1: int, y2: int, x0: int, x1: int) -> bool:
                ry0 = max(0, min(sh, int(y1)))
                ry1 = max(0, min(sh, int(y2)))
                rx0 = max(0, min(sw, int(x0)))
                rx1 = max(0, min(sw, int(x1)))
                if ry1 <= ry0 or rx1 - rx0 < 10:
                    return False
                strip = src_arr[ry0:ry1, rx0:rx1].astype(np.int16)
                is_bg = np.max(np.abs(strip - bg_i16), axis=2) <= 18
                return bool(np.any(np.mean(is_bg, axis=1) >= 0.70))

            has_bg_gap = _has_bg_gap

    self_norm = {normalize_text_for_match(t) for t in (recent_self_texts or set()) if t.strip()}
    bubbles = _group_lines_into_bubbles(lines, img_w, has_bg_gap=has_bg_gap)
    incoming: list[str] = []

    for bubble in bubbles:
        min_x = min(ln.x for ln in bubble)
        max_x = max(ln.right for ln in bubble)
        x_ratio = min_x / img_w
        cx_ratio = ((min_x + max_x) / 2.0) / img_w

        # Right-aligned bubbles are my own outgoing messages -> skip!
        if x_ratio > 0.42 or cx_ratio > 0.62:
            continue

        # Centered short date divider -> skip!
        raw_joined = " ".join(ln.text.strip() for ln in bubble if ln.text.strip())
        if _DATE_DIVIDER_RE.search(raw_joined) and x_ratio > 0.22 and abs(cx_ratio - 0.5) < 0.18:
            continue

        cleaned_lines: list[str] = []
        for idx, ln in enumerate(bubble):
            t = _strip_trailing_inline_time(ln.text.strip())
            if not t or is_noise_line(t):
                continue
            # Strip sender name header line if it appears at the top of an incoming bubble
            if idx == 0 and target_name and names_match(t, target_name):
                continue
            cleaned_lines.append(t)

        if not cleaned_lines:
            continue

        msg_text = " ".join(cleaned_lines).strip()
        # Final check against inline date/time remnants
        if not msg_text or is_noise_line(msg_text):
            continue
        if normalize_text_for_match(msg_text) in self_norm:
            continue

        incoming.append(msg_text)

    return incoming


def parse_kakao_copied_chat(raw_text: str) -> list[tuple[str, str, str]]:
    """Parse KakaoTalk Ctrl+C copied conversation into (sender, time_str, text) tuples."""
    if not raw_text:
        return []
    messages: list[tuple[str, str, str]] = []
    cur_sender: Optional[str] = None
    cur_time = ""
    cur_lines: list[str] = []

    def _flush() -> None:
        nonlocal cur_sender, cur_time, cur_lines
        if cur_sender is not None:
            body = "\n".join(cur_lines).strip()
            cleaned_pua = "".join(ch for ch in body if not (0xE000 <= ord(ch) <= 0xF8FF)).strip()
            if not body or not cleaned_pua:
                messages.append((cur_sender, cur_time, "이모티콘"))
            else:
                messages.append((cur_sender, cur_time, body))
        cur_sender = None
        cur_time = ""
        cur_lines = []

    for raw_line in raw_text.splitlines():
        line = raw_line.rstrip("\r")
        stripped = line.strip()
        if _COPIED_DATE_RE.match(stripped):
            _flush()
            continue
        m = _COPIED_MSG_RE.match(line)
        if m:
            _flush()
            cur_sender = m.group("sender").strip()
            cur_time = m.group("time").strip()
            cur_lines = [m.group("text").strip()]
        elif cur_sender is not None and stripped:
            cur_lines.append(stripped)

    _flush()
    return messages


def parse_popup_ocr(ocr_result: OcrResult, target_name: str) -> Optional[str]:
    """Return message preview if a KakaoTalk notification popup OCR matches target_name."""
    if not ocr_result or not ocr_result.lines or not target_name.strip():
        return None

    sorted_lines = sorted(ocr_result.lines, key=lambda ln: (ln.y, ln.x))
    matched_idx = -1
    for i, ln in enumerate(sorted_lines[:3]):
        if names_match(ln.text, target_name):
            matched_idx = i
            break

    if matched_idx < 0:
        return None

    body_lines: list[str] = []
    for ln in sorted_lines[matched_idx + 1:]:
        t = _strip_trailing_inline_time(ln.text.strip())
        if not t or is_noise_line(t):
            continue
        # Ignore common UI labels inside KakaoTalk popup
        if t in ("카카오톡", "KakaoTalk", "닫기", "확인", "읽음", "답장"):
            continue
        body_lines.append(t)

    if not body_lines:
        return None
    return " ".join(body_lines).strip()


def diff_new_tail(prev_items: list[str], curr_items: list[str]) -> list[str]:
    """Find newly appended items in curr_items compared to prev_items using suffix-prefix overlap."""
    if not curr_items:
        return []
    if not prev_items:
        return curr_items[-3:]

    prev_norm = [normalize_text_for_match(x) for x in prev_items]
    curr_norm = [normalize_text_for_match(x) for x in curr_items]

    # Exact equality -> nothing new
    if prev_norm == curr_norm:
        return []

    # Check largest suffix of prev matching a prefix of curr
    max_overlap = min(len(prev_norm), len(curr_norm))
    for k in range(max_overlap, 0, -1):
        if prev_norm[-k:] == curr_norm[:k]:
            return curr_items[k:]

    # Fallback: check if the last prev item appears inside curr (e.g. slight scroll)
    last_prev = prev_norm[-1]
    for i in range(len(curr_norm) - 1, -1, -1):
        if curr_norm[i] == last_prev:
            return curr_items[i + 1:]

    # If the bottom view completely shifted, only emit the last item to avoid spam
    if curr_norm[-1] != last_prev:
        return [curr_items[-1]]
    return []


class MessageDeduplicator:
    """Suppresses duplicate messages seen across different watchers without dropping consecutive copy-mode emoticons."""

    def __init__(self, ttl_seconds: float = 6.0) -> None:
        self.ttl_seconds = ttl_seconds
        self._recent: deque[tuple[float, str, str]] = deque()
        self._lock = threading.Lock()

    def is_duplicate(
        self,
        text: str,
        source: str = "",
        now: Optional[float] = None,
        has_image: bool = False,
    ) -> bool:
        norm = normalize_text_for_match(text)
        if not norm:
            return True
        ts = time.monotonic() if now is None else now
        cutoff = ts - self.ttl_seconds
        with self._lock:
            while self._recent and self._recent[0][0] < cutoff:
                self._recent.popleft()
            for _, seen_source, seen_norm in self._recent:
                if seen_norm != norm:
                    continue
                # chat_copy diffs by message count/tail so identical consecutive emoticons are genuine
                if source == "chat_copy" and seen_source == "chat_copy":
                    continue
                # Allow chat_copy real media (photo/emoticon) to supersede image-less popup alerts
                if source == "chat_copy" and has_image and seen_source == "popup":
                    continue
                return True
            self._recent.append((ts, source, norm))
            return False

    def clear(self) -> None:
        with self._lock:
            self._recent.clear()


# ---------------------------------------------------------------------------
# Background KakaoTalk Monitor
# ---------------------------------------------------------------------------
@dataclass
class _RoomWatchState:
    room_name: str
    chat_hwnd: int = 0
    prev_chat_frame: Optional[np.ndarray] = None
    prev_chat_rgb: Optional[Image.Image] = None
    prev_incoming_ocr: Optional[list[str]] = None
    prev_uia_msgs: Optional[list[str]] = None
    prev_copy_tail: Optional[list[tuple[str, str, str]]] = None
    prev_copy_total_len: int = 0
    prev_emoticon_hash: str = ""
    last_copy_poll: float = 0.0
    last_uia_poll: float = 0.0
    modifier_defer_since: Optional[float] = None
    need_baseline_refresh: bool = True
    copy_active: bool = False

    def reset_baseline(self) -> None:
        self.chat_hwnd = 0
        self.prev_chat_frame = None
        self.prev_chat_rgb = None
        self.prev_incoming_ocr = None
        self.prev_uia_msgs = None
        self.prev_copy_tail = None
        self.prev_copy_total_len = 0
        self.prev_emoticon_hash = ""
        self.modifier_defer_since = None
        self.need_baseline_refresh = True
        self.copy_active = False


class KakaoMonitor:
    """Polls multiple open KakaoTalk chatrooms and notification popups with snooze/DND/keyword filtering."""

    def __init__(
        self,
        config: AppConfig,
        ocr_engine: WindowsOcrEngine,
        on_message: Callable[[IncomingMessage], None],
        on_status: Optional[Callable[[str], None]] = None,
        uia_reader: Optional[WindowsUiaReader] = None,
    ) -> None:
        self._config_lock = threading.Lock()
        self._config = AppConfig.from_dict(config.to_dict())
        self._ocr = ocr_engine
        self._uia = uia_reader
        self._on_message = on_message
        self._on_status = on_status

        self._dedup = MessageDeduplicator(ttl_seconds=6.0)
        self._self_replies: deque[tuple[float, str]] = deque()
        self._self_lock = threading.Lock()

        self._stop_event = threading.Event()
        self._paused = False
        self._snooze_until: Optional[float] = None
        self._thread: Optional[threading.Thread] = None

        # Per-room watch states
        self._room_states: dict[str, _RoomWatchState] = {}

        # Popup state
        self._popup_hashes: dict[int, tuple[str, float]] = {}

        self._last_status = ""

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="KakaoMonitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.5)
            self._thread = None

    def pause(self) -> None:
        self._paused = True
        self._emit_status("감시 일시 정지됨")

    def resume(self) -> None:
        self._paused = False
        for st in self._room_states.values():
            st.need_baseline_refresh = True
        self._emit_status("감시 재개됨")

    def snooze(self, minutes: int = 60) -> None:
        mins = max(1, int(minutes))
        self._snooze_until = time.monotonic() + mins * 60.0
        self._emit_status(f"알림 음소거 중 ({mins}분)")

    def cancel_snooze(self) -> None:
        self._snooze_until = None
        self._emit_status("알림 음소거 해제됨")

    @property
    def is_snoozed(self) -> bool:
        if self._snooze_until is None:
            return False
        if time.monotonic() >= self._snooze_until:
            self._snooze_until = None
            return False
        return True

    @property
    def snooze_remaining_minutes(self) -> int:
        if not self.is_snoozed or self._snooze_until is None:
            return 0
        rem = self._snooze_until - time.monotonic()
        return max(1, int(math.ceil(rem / 60.0)))

    @property
    def is_paused(self) -> bool:
        return self._paused

    def update_config(self, config: AppConfig) -> None:
        with self._config_lock:
            old_targets = set(self._config.target_names)
            old_mode = self._config.chatroom_read_mode
            self._config = AppConfig.from_dict(config.to_dict())
            new_targets = set(self._config.target_names)
            if old_mode != self._config.chatroom_read_mode:
                self._room_states.clear()
                self._popup_hashes.clear()
            elif old_targets != new_targets:
                for removed in list(self._room_states.keys()):
                    if removed not in new_targets:
                        del self._room_states[removed]

    def notify_self_reply(self, text: str, room_name: str = "") -> None:
        """Record a reply sent from our overlay so it won't trigger an incoming alert."""
        ts = time.monotonic()
        with self._self_lock:
            self._self_replies.append((ts, text.strip()))
        if room_name and room_name in self._room_states:
            self._room_states[room_name].need_baseline_refresh = True
        else:
            for st in self._room_states.values():
                st.need_baseline_refresh = True

    def _get_recent_self_texts(self) -> set[str]:
        cutoff = time.monotonic() - 15.0
        with self._self_lock:
            while self._self_replies and self._self_replies[0][0] < cutoff:
                self._self_replies.popleft()
            return {t for _, t in self._self_replies if t}

    def _get_room_state(self, room_name: str) -> _RoomWatchState:
        st = self._room_states.get(room_name)
        if st is None:
            st = _RoomWatchState(room_name=room_name)
            self._room_states[room_name] = st
        return st

    def _dispatch_message(self, cfg: AppConfig, msg: IncomingMessage) -> bool:
        """Deliver an alert unless suppressed by snooze, DND schedule, or keyword filter."""
        if self.is_snoozed:
            return False
        if cfg.dnd_enabled and is_in_dnd_window(cfg.dnd_start, cfg.dnd_end):
            return False
        if not matches_keyword_filter(msg.text, cfg.keyword_filter):
            return False
        self._on_message(msg)
        return True

    def _emit_status(self, msg: str) -> None:
        if msg != self._last_status:
            self._last_status = msg
            if self._on_status:
                try:
                    self._on_status(msg)
                except Exception:
                    pass

    def _get_config(self) -> AppConfig:
        with self._config_lock:
            return AppConfig.from_dict(self._config.to_dict())

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            cfg = self._get_config()
            interval = max(0.25, cfg.poll_interval_ms / 1000.0)

            if self._paused:
                self._stop_event.wait(0.4)
                continue

            if not cfg.target_names:
                self._emit_status("설정에서 감시할 채팅방을 추가해 주세요")
                self._stop_event.wait(0.8)
                continue

            try:
                open_count = 0
                if cfg.watch_open_chatroom:
                    for room_name in cfg.target_names:
                        if self._stop_event.is_set():
                            break
                        if self._poll_open_chatroom(cfg, room_name):
                            open_count += 1
                if cfg.watch_popup:
                    self._poll_popups(cfg)

                if self.is_snoozed:
                    self._emit_status(f"알림 음소거 중 (남은 {self.snooze_remaining_minutes}분)")
                elif cfg.dnd_enabled and is_in_dnd_window(cfg.dnd_start, cfg.dnd_end):
                    self._emit_status(f"방해 금지 시간 ({cfg.dnd_start}~{cfg.dnd_end})")
                elif open_count > 0:
                    self._emit_status(f"{len(cfg.target_names)}개 중 {open_count}개 열린 채팅방 감시 중")
                elif cfg.watch_popup:
                    self._emit_status(f"{len(cfg.target_names)}개 채팅방 대기 중 (팝업 감시 활성)")
                else:
                    self._emit_status(f"{len(cfg.target_names)}개 채팅방이 닫혀 있음")
            except Exception as exc:
                self._emit_status(f"감지 오류: {exc}")

            self._stop_event.wait(interval)

    def _is_suppressed_by_focus(self, cfg: AppConfig, chat_hwnd: int) -> bool:
        if not cfg.suppress_when_focused or not chat_hwnd:
            return False
        return get_foreground_hwnd() == chat_hwnd

    def _poll_open_chatroom(self, cfg: AppConfig, room_name: str) -> bool:
        st = self._get_room_state(room_name)
        st.copy_active = False
        chat_hwnd, list_hwnd, _ = find_kakao_chatroom(room_name)
        if not chat_hwnd or not list_hwnd:
            if st.chat_hwnd:
                st.reset_baseline()
            return False

        if chat_hwnd != st.chat_hwnd:
            st.reset_baseline()
            st.chat_hwnd = chat_hwnd

        if cfg.chatroom_read_mode == "copy":
            self._poll_chatroom_copy(cfg, st, chat_hwnd, list_hwnd)
        elif cfg.chatroom_read_mode == "uia":
            self._poll_chatroom_uia(cfg, st, chat_hwnd, list_hwnd)
        else:
            self._poll_chatroom_ocr(cfg, st, chat_hwnd, list_hwnd)
        return True

    def _poll_chatroom_uia(
        self, cfg: AppConfig, st: _RoomWatchState, chat_hwnd: int, list_hwnd: int
    ) -> None:
        if self._uia is None:
            self._poll_chatroom_ocr(cfg, st, chat_hwnd, list_hwnd)
            return

        now = time.monotonic()
        img = _capture_chat_list(chat_hwnd, list_hwnd)
        should_read = False
        if img is not None and img.width >= 40 and img.height >= 60:
            diff_top = int(img.height * 0.45)
            diff_arr = np.asarray(
                img.crop((0, diff_top, img.width, img.height)).convert("L"),
                dtype=np.int16,
            )
            if (
                st.prev_chat_frame is None
                or st.prev_chat_frame.shape != diff_arr.shape
                or st.need_baseline_refresh
            ):
                should_read = True
            elif has_visual_change(st.prev_chat_frame, diff_arr):
                should_read = True
            st.prev_chat_frame = diff_arr
        elif now - st.last_uia_poll >= 1.2:
            should_read = True

        if not should_read:
            return
        st.last_uia_poll = now

        res = self._uia.read_window(list_hwnd)
        rect = get_window_rect(list_hwnd)
        if not res.ok or not res.items:
            res = self._uia.read_window(chat_hwnd)
            rect = get_window_rect(chat_hwnd)

        if not res.ok or not res.items:
            self._emit_status("UIA가 카톡 대화 텍스트를 노출하지 않음 → 원문 복사 모드를 권장합니다")
            return

        msgs = extract_messages_from_uia(res, st.room_name, rect)
        if st.prev_uia_msgs is None or st.need_baseline_refresh:
            st.prev_uia_msgs = msgs
            st.need_baseline_refresh = False
            return

        new_msgs = diff_new_tail(st.prev_uia_msgs, msgs)
        st.prev_uia_msgs = msgs
        if not new_msgs or self._is_suppressed_by_focus(cfg, chat_hwnd):
            return

        ts = current_korean_time()
        for text in new_msgs:
            if not self._dedup.is_duplicate(f"{st.room_name}|{text}", source="chat_uia"):
                self._dispatch_message(
                    cfg,
                    IncomingMessage(
                        sender=st.room_name,
                        text=text,
                        timestamp=ts,
                        source="chat_uia",
                        room_name=st.room_name,
                    ),
                )

    def _poll_chatroom_ocr(
        self, cfg: AppConfig, st: _RoomWatchState, chat_hwnd: int, list_hwnd: int
    ) -> None:
        img = _capture_chat_list(chat_hwnd, list_hwnd)
        if img is None or img.width < 40 or img.height < 60:
            return

        diff_top = int(img.height * 0.40)
        diff_crop = img.crop((0, diff_top, img.width, img.height))
        diff_arr = np.asarray(diff_crop.convert("L"), dtype=np.int16)

        if (
            st.prev_chat_frame is not None
            and st.prev_chat_frame.shape == diff_arr.shape
            and not st.need_baseline_refresh
        ):
            if not has_visual_change(st.prev_chat_frame, diff_arr):
                return
            time.sleep(0.25)
            settled = _capture_chat_list(chat_hwnd, list_hwnd)
            if settled is not None and settled.width >= 40 and settled.height >= 60:
                img = settled
                diff_top = int(img.height * 0.40)
                diff_crop = img.crop((0, diff_top, img.width, img.height))
                diff_arr = np.asarray(diff_crop.convert("L"), dtype=np.int16)

        st.prev_chat_frame = diff_arr
        self._poll_chatroom_ocr_once(cfg, st, chat_hwnd, img, baseline_only=False)

    def _poll_chatroom_ocr_once(
        self,
        cfg: AppConfig,
        st: _RoomWatchState,
        chat_hwnd: int,
        img: Optional[Image.Image],
        baseline_only: bool = False,
    ) -> None:
        if img is None or img.width < 40 or img.height < 60:
            return
        ocr_top = _find_clean_crop_top(img, target_ratio=0.45)
        ocr_crop = img.crop((0, ocr_top, img.width, img.height))
        ocr_res = self._ocr.recognize_korean(ocr_crop)
        incoming = extract_incoming_messages_from_chat_ocr(
            ocr_res,
            st.room_name,
            self._get_recent_self_texts(),
            source_image=ocr_crop,
            drop_top_clipped=(ocr_top > 0),
        )

        if baseline_only or st.prev_incoming_ocr is None or st.need_baseline_refresh:
            st.prev_incoming_ocr = incoming
            base_media = extract_emoticon_crop(img) or extract_photo_crop(img)
            st.prev_emoticon_hash = _image_digest(base_media)
            st.need_baseline_refresh = False
            return

        new_msgs = diff_new_tail(st.prev_incoming_ocr, incoming)
        st.prev_incoming_ocr = incoming

        if self._is_suppressed_by_focus(cfg, chat_hwnd):
            base_media = extract_emoticon_crop(img) or extract_photo_crop(img)
            st.prev_emoticon_hash = _image_digest(base_media)
            return

        if not new_msgs:
            emo_img = extract_emoticon_crop(img)
            media_img = emo_img if emo_img is not None else extract_photo_crop(img)
            media_hash = _image_digest(media_img)
            if media_img is not None and media_hash and media_hash != st.prev_emoticon_hash:
                st.prev_emoticon_hash = media_hash
                treat_as_photo = (emo_img is None) or (max(media_img.width, media_img.height) >= 195)
                msg_label = "사진" if treat_as_photo else "이모티콘"
                if not self._dedup.is_duplicate(f"{st.room_name}|{msg_label}", source="chat_ocr"):
                    self._dispatch_message(
                        cfg,
                        IncomingMessage(
                            sender=st.room_name,
                            text=msg_label,
                            timestamp=current_korean_time(),
                            source="chat_ocr",
                            image=media_img,
                            is_emoticon=not treat_as_photo,
                            is_photo=treat_as_photo,
                            room_name=st.room_name,
                        ),
                    )
            return

        base_media = extract_emoticon_crop(img) or extract_photo_crop(img)
        st.prev_emoticon_hash = _image_digest(base_media)
        ts = current_korean_time()
        for text in new_msgs:
            if not self._dedup.is_duplicate(f"{st.room_name}|{text}", source="chat_ocr"):
                self._dispatch_message(
                    cfg,
                    IncomingMessage(
                        sender=st.room_name,
                        text=text,
                        timestamp=ts,
                        source="chat_ocr",
                        room_name=st.room_name,
                    ),
                )

    def _poll_chatroom_copy(
        self, cfg: AppConfig, st: _RoomWatchState, chat_hwnd: int, list_hwnd: int
    ) -> None:
        now = time.monotonic()
        img = _capture_chat_list(chat_hwnd, list_hwnd)
        prev_rgb = st.prev_chat_rgb

        # NEVER run Ctrl+A/C or AttachThreadInput while the user is actively focused in this chatroom!
        if get_foreground_hwnd() == chat_hwnd:
            if img is not None and img.width >= 40 and img.height >= 60:
                diff_top = int(img.height * 0.45)
                st.prev_chat_frame = np.asarray(
                    img.crop((0, diff_top, img.width, img.height)).convert("L"),
                    dtype=np.int16,
                )
                if not _is_uniform_image(img):
                    st.prev_chat_rgb = img
            st.need_baseline_refresh = True
            st.copy_active = True
            if not cfg.suppress_when_focused and img is not None:
                self._poll_chatroom_ocr_once(cfg, st, chat_hwnd, img, baseline_only=False)
            return

        should_read = False
        prev_frame_backup = st.prev_chat_frame

        if img is not None and img.width >= 40 and img.height >= 60:
            diff_top = int(img.height * 0.45)
            diff_arr = np.asarray(
                img.crop((0, diff_top, img.width, img.height)).convert("L"),
                dtype=np.int16,
            )
            if (
                st.prev_chat_frame is None
                or st.prev_chat_frame.shape != diff_arr.shape
                or st.need_baseline_refresh
            ):
                should_read = True
                st.prev_chat_frame = diff_arr
            else:
                changed = has_visual_change(st.prev_chat_frame, diff_arr)
                if changed:
                    if (now - st.last_copy_poll) >= 1.0:
                        if is_conflicting_modifier_held():
                            if st.modifier_defer_since is None:
                                st.modifier_defer_since = now
                            if (now - st.modifier_defer_since) >= 2.0:
                                st.prev_chat_frame = diff_arr
                                st.need_baseline_refresh = True
                                self._poll_chatroom_ocr_once(cfg, st, chat_hwnd, img, baseline_only=False)
                            elif st.prev_copy_tail is not None:
                                st.copy_active = True
                            return
                        time.sleep(0.22)
                        settled = _capture_chat_list(chat_hwnd, list_hwnd)
                        if settled is not None and settled.width >= 40 and settled.height >= 60:
                            img = settled
                            diff_top = int(img.height * 0.45)
                            diff_arr = np.asarray(
                                img.crop((0, diff_top, img.width, img.height)).convert("L"),
                                dtype=np.int16,
                            )
                        should_read = True
                        st.prev_chat_frame = diff_arr
                else:
                    st.prev_chat_frame = diff_arr
                    if not _is_uniform_image(img):
                        st.prev_chat_rgb = img
        elif now - st.last_copy_poll >= 1.5:
            should_read = True

        if not should_read:
            if st.prev_copy_tail is not None:
                st.copy_active = True
            return

        if is_conflicting_modifier_held():
            if st.modifier_defer_since is None:
                st.modifier_defer_since = now
            if (now - st.modifier_defer_since) < 2.0:
                st.prev_chat_frame = prev_frame_backup
                return
            st.need_baseline_refresh = True
            self._poll_chatroom_ocr_once(cfg, st, chat_hwnd, img, baseline_only=False)
            return

        st.modifier_defer_since = None
        st.last_copy_poll = now
        raw_text = read_chatroom_text_via_copy(chat_hwnd, list_hwnd)

        time.sleep(0.06)
        after_img = _capture_chat_list(chat_hwnd, list_hwnd)
        if after_img is not None and after_img.width >= 40 and after_img.height >= 60:
            diff_top = int(after_img.height * 0.45)
            st.prev_chat_frame = np.asarray(
                after_img.crop((0, diff_top, after_img.width, after_img.height)).convert("L"),
                dtype=np.int16,
            )
            if not _is_uniform_image(after_img):
                st.prev_chat_rgb = after_img
        elif img is not None and not _is_uniform_image(img):
            st.prev_chat_rgb = img

        if not raw_text:
            st.copy_active = False
            self._poll_chatroom_ocr_once(cfg, st, chat_hwnd, after_img or img, baseline_only=False)
            return

        st.copy_active = True
        parsed = parse_kakao_copied_chat(raw_text)
        tail = parsed[-25:]

        if st.prev_copy_tail is None or st.need_baseline_refresh:
            st.prev_copy_tail = tail
            st.prev_copy_total_len = len(parsed)
            st.need_baseline_refresh = False
            return

        new_entries = compute_diff_copied_entries(
            st.prev_copy_tail, st.prev_copy_total_len, parsed, tail_size=25
        )
        st.prev_copy_tail = tail
        st.prev_copy_total_len = len(parsed)

        if not new_entries or self._is_suppressed_by_focus(cfg, chat_hwnd):
            return

        def _emo_ready(im: Optional[Image.Image]) -> bool:
            return im is not None and float(np.asarray(im).std()) >= 8.0

        unique_senders = {p_s.strip() for p_s, _, _ in parsed if p_s.strip()}
        has_target_sender = any(names_match(p_s, st.room_name) for p_s, _, _ in parsed)
        allow_right = (len(unique_senders) <= 1) or (not has_target_sender)

        self_norm = {normalize_text_for_match(t) for t in self._get_recent_self_texts()}
        for sender, tm, text in new_entries:
            if not should_accept_copied_sender(sender, st.room_name, parsed):
                continue
            if normalize_text_for_match(text) in self_norm:
                continue
            is_emo = is_emoticon_message(text)
            is_photo = is_photo_message(text)
            if not self._dedup.is_duplicate(
                f"{st.room_name}|{text}", source="chat_copy", has_image=(is_emo or is_photo)
            ):
                media_img: Optional[Image.Image] = None
                if is_emo:
                    media_img = extract_emoticon_crop(
                        img, allow_right_fallback=allow_right, prev_img=prev_rgb, force_fallback=True
                    )
                    if not _emo_ready(media_img) and after_img is not None:
                        cand = extract_emoticon_crop(
                            after_img, allow_right_fallback=allow_right, prev_img=prev_rgb, force_fallback=True
                        )
                        if _emo_ready(cand) or (media_img is None and cand is not None):
                            media_img = cand
                    for _ in range(4):
                        if _emo_ready(media_img):
                            break
                        if self._stop_event.is_set():
                            break
                        time.sleep(0.35)
                        settled_media = _capture_chat_list(chat_hwnd, list_hwnd)
                        if settled_media is not None and settled_media.width >= 40 and settled_media.height >= 60:
                            diff_top = int(settled_media.height * 0.45)
                            st.prev_chat_frame = np.asarray(
                                settled_media.crop((0, diff_top, settled_media.width, settled_media.height)).convert("L"),
                                dtype=np.int16,
                            )
                            if not _is_uniform_image(settled_media):
                                st.prev_chat_rgb = settled_media
                            cand = extract_emoticon_crop(
                                settled_media, allow_right_fallback=allow_right, prev_img=prev_rgb, force_fallback=True
                            )
                            if _emo_ready(cand) or (media_img is None and cand is not None):
                                media_img = cand
                elif is_photo:
                    media_img = extract_photo_crop(
                        img, allow_right_fallback=allow_right, prev_img=prev_rgb, force_fallback=True
                    )
                    if _is_photo_loading_placeholder(media_img) and after_img is not None:
                        cand = extract_photo_crop(
                            after_img, allow_right_fallback=allow_right, prev_img=prev_rgb, force_fallback=True
                        )
                        if cand is not None:
                            if not _is_photo_loading_placeholder(cand) or media_img is None:
                                media_img = cand
                            elif float(np.asarray(cand).std()) > float(np.asarray(media_img).std()):
                                media_img = cand
                    for _ in range(8):
                        if media_img is not None and not _is_photo_loading_placeholder(media_img):
                            break
                        if self._stop_event.is_set():
                            break
                        time.sleep(0.40)
                        settled_media = _capture_chat_list(chat_hwnd, list_hwnd)
                        if settled_media is not None and settled_media.width >= 40 and settled_media.height >= 60:
                            diff_top = int(settled_media.height * 0.45)
                            st.prev_chat_frame = np.asarray(
                                settled_media.crop((0, diff_top, settled_media.width, settled_media.height)).convert("L"),
                                dtype=np.int16,
                            )
                            if not _is_uniform_image(settled_media):
                                st.prev_chat_rgb = settled_media
                            cand = extract_photo_crop(
                                settled_media, allow_right_fallback=allow_right, prev_img=prev_rgb, force_fallback=True
                            )
                            if cand is not None:
                                if not _is_photo_loading_placeholder(cand) or media_img is None:
                                    media_img = cand
                                elif float(np.asarray(cand).std()) > float(np.asarray(media_img).std()):
                                    media_img = cand
                if is_emo or is_photo:
                    _record_media_diag(
                        f"종류={'이모티콘' if is_emo else '사진'}, 출처=chat_copy, "
                        f"원본={img.size if img else None}, 결과={media_img.size if media_img else None}, "
                        f"allow_right={allow_right}"
                    )
                self._dispatch_message(
                    cfg,
                    IncomingMessage(
                        sender=sender,
                        text=text,
                        timestamp=tm or current_korean_time(),
                        source="chat_copy",
                        image=media_img,
                        is_emoticon=is_emo,
                        is_photo=is_photo,
                        room_name=st.room_name,
                    ),
                )

    def _poll_popups(self, cfg: AppConfig) -> None:
        now = time.monotonic()
        stale = [h for h, (_, ts) in self._popup_hashes.items() if now - ts > 10.0]
        for h in stale:
            del self._popup_hashes[h]

        popup_targets = [
            r for r in cfg.target_names if not self._get_room_state(r).copy_active
        ]
        if not popup_targets:
            return

        popups = find_kakao_popups()
        for win in popups:
            img = capture_window_image(win.hwnd, allow_screen_fallback=True)
            if img is None or img.width < 120 or img.height < 45:
                continue
            thumb = np.asarray(img.convert("L").resize((64, 24)), dtype=np.uint8)
            digest = hashlib.md5(thumb.tobytes()).hexdigest()
            prev = self._popup_hashes.get(win.hwnd)
            if prev and prev[0] == digest:
                continue
            self._popup_hashes[win.hwnd] = (digest, now)

            ocr_res = self._ocr.recognize_korean(img)
            for target_name in popup_targets:
                body = parse_popup_ocr(ocr_res, target_name)
                if not body:
                    continue
                if not self._dedup.is_duplicate(f"{target_name}|{body}", source="popup"):
                    is_emo = is_emoticon_message(body)
                    is_photo = is_photo_message(body)
                    if is_emo or is_photo:
                        _record_media_diag(
                            f"종류={'이모티콘' if is_emo else '사진'}, 출처=popup, 원본=None, 결과=None"
                        )
                    self._dispatch_message(
                        cfg,
                        IncomingMessage(
                            sender=target_name,
                            text=body,
                            timestamp=current_korean_time(),
                            source="popup",
                            is_emoticon=is_emo,
                            is_photo=is_photo,
                            room_name=target_name,
                        ),
                    )
                break
