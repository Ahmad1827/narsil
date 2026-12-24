"""Where Narsil keeps things: settings, caches and the log.

Everything lives in the same places older versions used, so existing resume
positions and generated subtitles keep working. NARSIL_DATA_DIR redirects all
of it to one folder, which the tests use to stay away from real data.
"""
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

_OVERRIDE = os.environ.get("NARSIL_DATA_DIR", "")


def cache_root() -> Path:
    root = Path(_OVERRIDE) if _OVERRIDE else Path.home() / ".cache"
    root.mkdir(parents=True, exist_ok=True)
    return root


def cache_dir(name: str) -> Path:
    path = cache_root() / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def models_dir() -> Path:
    return cache_dir("narsil/models")


def settings():
    from PyQt6.QtCore import QSettings
    if _OVERRIDE:
        return QSettings(str(cache_root() / "settings.ini"), QSettings.Format.IniFormat)
    return QSettings("Narsil", "NarsilPlayer")


def file_key(path: str) -> str:
    """Stable id for a media file, used for resume points and subtitle caches."""
    return hashlib.sha256(os.path.abspath(path).lower().encode("utf-8")).hexdigest()


def read_json(path: Path, default: Any = None) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path: Path, data: Any) -> bool:
    """Write through a temp file so a crash never leaves half a cache behind."""
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except OSError as e:
        log(f"could not write {path.name}: {e}")
        return False


def log(msg: str):
    try:
        print(f"[narsil] {msg}", file=sys.stderr, flush=True)
    except Exception:
        pass
