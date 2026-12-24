"""Looking inside media files (duration, streams, still frames) through PyAV.

PyAV ships its own FFmpeg libraries, so none of this needs ffmpeg.exe on PATH.
"""
import os
import re
import sys
from dataclasses import dataclass
from typing import List, Optional, Tuple
from urllib.parse import unquote

from src.store import log

VIDEO_EXTS = (".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".wmv", ".flv", ".mpg", ".mpeg", ".ts", ".m2ts")
SUBTITLE_EXTS = (".srt", ".vtt", ".json")
VIDEO_FILTER = "Videos (" + " ".join(f"*{e}" for e in VIDEO_EXTS) + ")"


def resolve_video_path(path_str: str) -> str:
    """Turn whatever Explorer, a drag or a file:// URL hands us into a local path."""
    if not path_str:
        return ""
    path_str = path_str.strip().strip("'\"")
    if path_str.lower().startswith("file://"):
        path_str = unquote(path_str)
        if path_str.startswith("file://localhost/"):
            path_str = path_str[16:]
        else:
            path_str = path_str[7:]
    if re.match(r"^/[a-zA-Z]:", path_str):
        path_str = path_str[1:]

    if sys.platform == "win32":
        return path_str.replace("/", "\\")
    match = re.match(r"^([a-zA-Z]):[\\/](.*)", path_str)
    if match:
        return f"/mnt/{match.group(1).lower()}/" + match.group(2).replace("\\", "/")
    return path_str.replace("\\", "/")


def open_media(path: str):
    import av
    # Old rips carry tags in random code pages; strict decoding makes them unopenable.
    return av.open(path, metadata_errors="replace")


@dataclass
class MediaInfo:
    duration_ms: int = 0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    has_audio: bool = False


def probe(path: str) -> MediaInfo:
    info = MediaInfo()
    if not path or not os.path.exists(path):
        return info
    try:
        with open_media(path) as c:
            if c.duration:
                info.duration_ms = int(c.duration / 1000)
            info.has_audio = bool(c.streams.audio)
            if c.streams.video:
                v = c.streams.video[0]
                info.width, info.height = v.width or 0, v.height or 0
                info.fps = float(v.average_rate or 0)
                if not info.duration_ms and v.duration and v.time_base:
                    info.duration_ms = int(v.duration * v.time_base * 1000)
    except Exception as e:
        log(f"probe failed for {os.path.basename(path)}: {e}")
    return info


def grab_frame(path: str, max_width: int = 480,
               fractions: Tuple[float, ...] = (0.22, 0.4, 0.6)) -> Optional[Tuple[int, int, bytes]]:
    """A representative still as (width, height, RGB bytes), avoiding near-black frames."""
    best = None
    try:
        with open_media(path) as c:
            if not c.streams.video:
                return None
            stream = c.streams.video[0]
            stream.thread_type = "AUTO"
            for frac in fractions:
                if c.duration:
                    c.seek(int(c.duration * frac), backward=True)
                frame = next(c.decode(stream), None)
                if frame is None:
                    continue
                w = min(max_width, frame.width)
                h = max(2, int(frame.height * w / max(1, frame.width)))
                arr = frame.reformat(width=w, height=h, format="rgb24").to_ndarray()
                brightness = float(arr.mean())
                if best is None or brightness > best[0]:
                    best = (brightness, w, h, arr.tobytes())
                if brightness > 45:
                    break
    except Exception as e:
        log(f"no still from {os.path.basename(path)}: {e}")
    return best[1:] if best else None


def natural_key(text: str) -> List:
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", text)]


def format_ms(ms: int) -> str:
    s = max(0, int(ms) // 1000)
    h, m = s // 3600, (s // 60) % 60
    return f"{h}:{m:02}:{s % 60:02}" if h else f"{m:02}:{s % 60:02}"
