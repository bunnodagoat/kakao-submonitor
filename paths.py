"""Runtime path helpers separating bundled resources from writable user data."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from version import APP_NAME


def is_frozen() -> bool:
    """Return True when running inside a PyInstaller bundle."""
    return bool(getattr(sys, "frozen", False))


def app_root_dir() -> Path:
    """Return the executable directory when frozen, or the project source directory."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_path(rel: str) -> Path:
    """Resolve a read-only bundled resource path (compatible with PyInstaller _MEIPASS)."""
    base = Path(getattr(sys, "_MEIPASS", app_root_dir()))
    return base / rel


def user_data_dir() -> Path:
    """Return writable user-data directory (local data/ if portable.flag exists, else %APPDATA%)."""
    root = app_root_dir()
    if (root / "portable.flag").exists():
        return root / "data"
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / APP_NAME
    return Path.home() / f".{APP_NAME.lower()}"


def ensure_user_data_dir() -> Path:
    d = user_data_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def config_path() -> Path:
    return user_data_dir() / "config.json"


def log_path() -> Path:
    return user_data_dir() / "app.log"


def icon_path() -> Path:
    bundled = resource_path("app_icon.ico")
    if bundled.exists():
        return bundled
    return user_data_dir() / "app_icon.ico"
