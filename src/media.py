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


def decode_tolerant(container, stream):
    """Decode a stream, stepping over unreadable packets instead of stopping at the first.

    Seeking into old AVI rips routinely lands in the middle of an audio frame,
    so the first packet or two are garbage while everything after is fine.
    """
    import av
    bad = 0
    for packet in container.demux(stream):
        try:
            frames = packet.decode()
        except av.error.FFmpegError:
            bad += 1
            continue
        yield from frames
    if bad:
        log(f"skipped {bad} unreadable packets in {os.path.basename(container.name)}")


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
                frame = next(decode_tolerant(c, stream), None)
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


class AudioReader:
    """Decodes any stretch of a file's audio to float samples, cheaply when read in order."""

    def __init__(self, path: str, rate: int, layout: str = "mono", track: int = 0):
        import numpy
        self.np = numpy
        self.rate, self.layout = rate, layout
        self.channels = 1 if layout == "mono" else 2
        self.container = open_media(path)
        tracks = self.container.streams.audio
        if not tracks:
            self.container.close()
            raise RuntimeError("This video has no sound to transcribe")
        self.stream = tracks[track if track < len(tracks) else 0]
        self.offset = max(0.0, (self.container.start_time or 0) / 1e6)
        self._frames = None
        self._buf = numpy.zeros((self.channels, 0), numpy.float32)
        self._buf_start = 0.0

    def close(self):
        self.container.close()

    def _seek(self, at: float):
        import av
        self.container.seek(int((max(0.0, at - 0.5) + self.offset) * 1e6), backward=True)
        self._resampler = av.AudioResampler("fltp", self.layout, self.rate)
        self._frames = decode_tolerant(self.container, self.stream)
        self._buf = self._buf[:, :0]
        self._buf_start = at

    def read(self, start: float, end: float):
        """Samples for [start, end) as (channels, n), shorter only at the end of the file."""
        np = self.np
        buf_end = self._buf_start + self._buf.shape[1] / self.rate
        if self._frames is None or not self._buf_start - 0.001 <= start <= buf_end + 0.001:
            self._seek(start)
        chunks, have = [self._buf], self._buf.shape[1]
        need = int(round((end - self._buf_start) * self.rate))
        while have < need:
            frame = next(self._frames, None)
            if frame is None:
                break
            t = frame.time - self.offset if frame.time is not None else self._buf_start + have / self.rate
            if t + frame.samples / frame.sample_rate <= self._buf_start:
                continue
            for part in self._resampler.resample(frame):
                samples = part.to_ndarray()
                drift = int((t - self._buf_start) * self.rate) - have
                if drift < 0 and have == 0:
                    samples = samples[:, -drift:]
                elif drift > self.rate // 5:       # a hole in the track must not pull later sound early
                    pad = min(drift, 600 * self.rate)
                    chunks.append(np.zeros((self.channels, pad), np.float32))
                    have += pad
                chunks.append(samples)
                have += samples.shape[1]
                t += samples.shape[1] / self.rate
        self._buf = np.concatenate(chunks, axis=1)
        lo = max(0, int(round((start - self._buf_start) * self.rate)))
        out = self._buf[:, lo:max(lo, need)]
        self._buf = self._buf[:, lo:]
        self._buf_start = start
        return out


def natural_key(text: str) -> List:
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", text)]


def format_ms(ms: int) -> str:
    s = max(0, int(ms) // 1000)
    h, m = s // 3600, (s // 60) % 60
    return f"{h}:{m:02}:{s % 60:02}" if h else f"{m:02}:{s % 60:02}"
