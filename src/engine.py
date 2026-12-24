"""Joining and trimming clips into one file.

Runs entirely on PyAV's bundled FFmpeg libraries. When every clip has the same
format and no cut lands mid-picture, the compressed data is copied as it is,
which takes seconds and loses no quality. Otherwise everything is re-encoded
to one common picture size and frame rate, on the graphics chip if possible.
"""
import os
import time
import traceback
from fractions import Fraction
from pathlib import Path
from typing import Callable, List, Optional

from PyQt6.QtCore import QThread, pyqtSignal

from src.media import AudioReader, decode_tolerant, open_media
from src.models import VideoClip
from src.store import log

AUDIO_RATE = 48000
_COPY_VIDEO = {"h264", "hevc", "mpeg4"}
_COPY_AUDIO = {"aac", "ac3", "eac3", "mp3", "mp3float"}


class ExportCancelled(Exception):
    pass


def _signature(path: str, track: int):
    """Everything that must match for two files' compressed streams to sit in one file."""
    with open_media(path) as c:
        if not c.streams.video:
            raise RuntimeError(f"No picture in {os.path.basename(path)}")
        v = c.streams.video[0].codec_context
        sound = None
        if c.streams.audio:
            stream = c.streams.audio[track if track < len(c.streams.audio) else 0]
            a = stream.codec_context
            sound = (a.name, a.sample_rate, a.layout.name, bytes(a.extradata or b""))
        return (v.name, v.width, v.height, v.pix_fmt, bytes(v.extradata or b""), v.sample_aspect_ratio), sound


def _keyframe_at(path: str, start_ms: int) -> float:
    """Time in seconds of the last keyframe at or before start_ms."""
    with open_media(path) as c:
        stream = c.streams.video[0]
        offset = max(0.0, (c.start_time or 0) / 1e6)
        c.seek(int((start_ms / 1000 + offset + 0.001) * 1e6), backward=True)
        for packet in c.demux(stream):
            if packet.is_keyframe and packet.pts is not None:
                return float(packet.pts * packet.time_base) - offset
    return 0.0


def can_join_losslessly(clips: List[VideoClip]) -> bool:
    """True if the clips share one format, so copying is possible at all."""
    try:
        signatures = [_signature(c.path, c.audio_track) for c in clips]
    except Exception as e:
        log(f"cannot compare clips: {e}")
        return False
    video, audio = signatures[0]
    return (all(s == signatures[0] for s in signatures) and video[0] in _COPY_VIDEO
            and (audio is None or audio[0] in _COPY_AUDIO))


def cuts_fall_on_keyframes(clips: List[VideoClip]) -> bool:
    return all(c.start_ms == 0 or abs(_keyframe_at(c.path, c.start_ms) - c.start_ms / 1000) < 0.05 for c in clips)


def export(clips: List[VideoClip], output_path: str, lossless: bool,
           on_progress: Callable[[float], None] = lambda f: None,
           cancelled: Callable[[], bool] = lambda: False) -> List[float]:
    """Write the clips one after another. Returns where each clip starts in the result, in seconds."""
    target = os.path.abspath(output_path)
    if any(os.path.abspath(c.path).lower() == target.lower() for c in clips):
        raise RuntimeError("Choose a different name: that file is one of the clips being joined")
    part = str(Path(target).with_suffix(".part.mp4"))
    try:
        starts = (_copy if lossless else _encode)(clips, part, on_progress, cancelled)
        os.replace(part, target)
        return starts
    finally:
        if os.path.exists(part):
            os.unlink(part)


def _open_output(path: str):
    import av
    return av.open(path, "w", format="mp4", options={"movflags": "+faststart"})


def _copy(clips, path, on_progress, cancelled) -> List[float]:
    total = sum(c.trimmed_ms for c in clips) / 1000 or 1.0
    starts, clock = [], 0.0
    with _open_output(path) as out:
        streams, last_dts = {}, {}
        for clip in clips:
            starts.append(clock)
            with open_media(clip.path) as src:
                offset = max(0.0, (src.start_time or 0) / 1e6)
                video = src.streams.video[0]
                tracks = src.streams.audio
                chosen = [video] + ([tracks[clip.audio_track if clip.audio_track < len(tracks) else 0]] if tracks else [])
                if not streams:
                    streams = {s.type: out.add_stream_from_template(s) for s in chosen}
                begin = _keyframe_at(clip.path, clip.start_ms) + offset if clip.start_ms else offset
                stop = clip.end_ms / 1000 + offset
                src.seek(int((begin + 0.001) * 1e6), backward=True)
                clip_end, open_types = 0.0, {s.type for s in chosen}
                seen_key = False
                for packet in src.demux(chosen):
                    kind = packet.stream.type
                    if packet.dts is None or packet.pts is None or kind not in open_types:
                        continue
                    if cancelled():
                        raise ExportCancelled()
                    base = packet.time_base
                    at = float(packet.pts * base)
                    if float(packet.dts * base) >= stop:
                        open_types.discard(kind)
                        if not open_types:
                            break
                        continue
                    if kind == "video":
                        seen_key = seen_key or packet.is_keyframe
                        if not seen_key or at < begin - 0.001:
                            continue
                    elif at < begin:
                        continue
                    shift = round((clock - begin) / float(base))
                    packet.pts += shift
                    packet.dts = max(packet.dts + shift, last_dts.get(kind, (-1 << 62, base))[0] + 1)
                    packet.pts = max(packet.pts, packet.dts)
                    last_dts[kind] = (packet.dts, base)
                    clip_end = max(clip_end, at - begin + float((packet.duration or 0) * base))
                    packet.stream = streams[kind]
                    out.mux(packet)
                    on_progress(min(1.0, (clock + at - begin) / total))
                # The next file may count time in different units.
                clock += clip_end
                last_dts = {}
    return starts


def _pick_encoder(width: int, height: int, fps: Fraction):
    """The first H.264 encoder that really works here: Intel, NVIDIA, Windows, then software."""
    import av
    options = [
        ("h264_qsv", "nv12", {"global_quality": "22", "preset": "veryfast"}),
        ("h264_nvenc", "yuv420p", {"cq": "22", "preset": "p4"}),
        ("libx264", "yuv420p", {"crf": "20", "preset": "veryfast"}),
    ]
    if os.environ.get("NARSIL_SOFTWARE_ENCODER"):
        options = options[-1:]
    for name, pix_fmt, opts in options:
        try:
            ctx = av.CodecContext.create(name, "w")
            ctx.width, ctx.height, ctx.pix_fmt = width, height, pix_fmt
            ctx.framerate, ctx.time_base, ctx.options = fps, 1 / fps, dict(opts)
            blank = av.VideoFrame(width, height, pix_fmt)
            blank.pts = 0
            ctx.encode(blank)
            ctx.encode(None)
            return name, pix_fmt, opts
        except Exception:
            continue
    raise RuntimeError("No H.264 encoder is available")


class _Fitter:
    """Scales a clip's frames into the output picture, adding black bars rather than stretching."""

    def __init__(self, width: int, height: int, pix_fmt: str):
        self.width, self.height, self.pix_fmt = width, height, pix_fmt
        self._key, self._graph = None, None

    def __call__(self, frame):
        import av
        sar = frame.sample_aspect_ratio if hasattr(frame, "sample_aspect_ratio") else None
        sar = sar if sar and sar != 1 else None
        if not sar and (frame.width, frame.height, frame.format.name) == (self.width, self.height, self.pix_fmt):
            return frame
        key = (frame.width, frame.height, frame.format.name, sar)
        if key != self._key:
            g = av.filter.Graph()
            nodes = [g.add_buffer(width=frame.width, height=frame.height, format=frame.format,
                                  time_base=Fraction(1, 1000))]
            if sar:
                nodes.append(g.add("scale", f"trunc(iw*{sar.numerator}/{sar.denominator}/2)*2:ih"))
            size = f"{self.width}:{self.height}"
            nodes += [
                g.add("scale", f"{size}:force_original_aspect_ratio=decrease:force_divisible_by=2"),
                g.add("pad", f"{size}:(ow-iw)/2:(oh-ih)/2"),
                g.add("setsar", "1"),
                g.add("format", self.pix_fmt),
                g.add("buffersink"),
            ]
            g.link_nodes(*nodes).configure()
            self._key, self._graph = key, g
        self._graph.push(frame)
        return self._graph.pull()


def _encode(clips, path, on_progress, cancelled) -> List[float]:
    import av
    import numpy as np
    shapes = []
    for c in clips:
        with open_media(c.path) as src:
            if not src.streams.video:
                raise RuntimeError(f"No picture in {os.path.basename(c.path)}")
            v = src.streams.video[0]
            shapes.append((v.width * v.height, v.width, v.height, v.average_rate or Fraction(25)))
    _, width, height, _ = max(shapes)
    width, height = width // 2 * 2, height // 2 * 2
    fps = min(max(s[3] for s in shapes), Fraction(60)).limit_denominator(1001)
    name, pix_fmt, opts = _pick_encoder(width, height, fps)
    log(f"exporting {len(clips)} clips as {width}x{height} at {float(fps):.2f} fps with {name}")

    counts = [max(1, round(c.trimmed_ms / 1000 * fps)) for c in clips]
    total, done, starts = sum(counts), 0, []
    with _open_output(path) as out:
        video = out.add_stream(name, rate=fps, options=dict(opts))
        video.width, video.height, video.pix_fmt = width, height, pix_fmt
        video.codec_context.time_base = 1 / fps
        audio = out.add_stream("aac", rate=AUDIO_RATE, layout="stereo")
        audio.bit_rate = 192000
        sent = 0

        def add_sound(reader, clip_first: int, clip_start: float, upto: int):
            """Send this clip's audio up to output frame `upto`, silence where it has none."""
            nonlocal sent
            goal = round(Fraction(upto) / fps * AUDIO_RATE)
            if goal <= sent:
                return
            begin = clip_start + sent / AUDIO_RATE - float(Fraction(clip_first) / fps)
            n = goal - sent
            samples = reader.read(begin, begin + n / AUDIO_RATE)[:, :n] if reader else np.zeros((2, 0), np.float32)
            if samples.shape[1] < n:
                samples = np.concatenate([samples, np.zeros((2, n - samples.shape[1]), np.float32)], axis=1)
            frame = av.AudioFrame.from_ndarray(np.ascontiguousarray(samples), format="fltp", layout="stereo")
            frame.sample_rate, frame.pts, frame.time_base = AUDIO_RATE, sent, Fraction(1, AUDIO_RATE)
            out.mux(audio.encode(frame))
            sent = goal

        for clip, count in zip(clips, counts):
            first = done
            starts.append(float(first / fps))
            begin = clip.start_ms / 1000
            fit = _Fitter(width, height, pix_fmt)
            try:
                reader = AudioReader(clip.path, AUDIO_RATE, "stereo", clip.audio_track)
            except RuntimeError:
                reader = None
            try:
                for picture in _steady_frames(clip.path, begin, count, fps, cancelled):
                    frame = fit(picture)
                    frame.pts, frame.time_base = done, 1 / fps
                    frame.pict_type = 0
                    out.mux(video.encode(frame))
                    done += 1
                    if done % 12 == 0:
                        add_sound(reader, first, begin, done)
                        on_progress(done / total)
                add_sound(reader, first, begin, done)
            finally:
                if reader:
                    reader.close()
        out.mux(video.encode(None))
        out.mux(audio.encode(None))
    return starts


def _steady_frames(path: str, begin: float, count: int, fps: Fraction, cancelled):
    """Exactly `count` frames from `begin` at a constant rate, repeating or skipping source frames as needed."""
    made, current = 0, None
    with open_media(path) as src:
        stream = src.streams.video[0]
        stream.thread_type = "AUTO"
        offset = max(0.0, (src.start_time or 0) / 1e6)
        src.seek(int((begin + offset) * 1e6), backward=True)
        step = float(1 / fps)
        for frame in decode_tolerant(src, stream):
            if cancelled():
                raise ExportCancelled()
            t = (frame.time or 0.0) - offset - begin
            while current is not None and made < count and made * step + step / 2 < t:
                yield current
                made += 1
            if made >= count:
                return
            current = frame
        if current is None:
            raise RuntimeError(f"Could not read any picture from {os.path.basename(path)}")
        while made < count:
            yield current
            made += 1


def write_srt(cues: List[dict], path: str):
    def stamp(ms):
        ms = max(0, int(ms))
        return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"
    with open(path, "w", encoding="utf-8-sig") as f:
        for i, c in enumerate(cues, 1):
            f.write(f"{i}\n{stamp(c['start'])} --> {stamp(c['end'])}\n{c['text']}\n\n")


def joined_cues(clips: List[VideoClip], starts: List[float], cues_for: Callable[[VideoClip], List[dict]]) -> List[dict]:
    """The clips' subtitles moved to where each clip ended up in the joined video."""
    out = []
    for clip, start in zip(clips, starts):
        shift = int(start * 1000) - clip.start_ms
        for c in cues_for(clip):
            if c["end"] > clip.start_ms and c["start"] < clip.end_ms:
                out.append({"start": max(c["start"], clip.start_ms) + shift,
                            "end": min(c["end"], clip.end_ms) + shift, "text": c["text"]})
    return out


class ExportWorker(QThread):
    progress = pyqtSignal(int, str)
    done = pyqtSignal(str)      # error message, empty when it worked

    def __init__(self, clips: List[VideoClip], output_path: str, lossless: bool,
                 cues_for: Optional[Callable[[VideoClip], List[dict]]] = None):
        super().__init__()
        self.clips, self.output_path, self.lossless, self.cues_for = clips, output_path, lossless, cues_for
        self._cancel = False
        self._last = -1

    def cancel(self):
        self._cancel = True

    def _on_progress(self, fraction: float):
        pct = int(fraction * 100)
        if pct != self._last:
            self._last = pct
            elapsed = time.monotonic() - self._t0
            left = f"about {max(1, int(elapsed * (1 - fraction) / fraction))} s left" if fraction > 0.03 else ""
            self.progress.emit(pct, left)

    def run(self):
        self._t0 = time.monotonic()
        try:
            starts = export(self.clips, self.output_path, self.lossless, self._on_progress, lambda: self._cancel)
            if self.cues_for:
                cues = joined_cues(self.clips, starts, self.cues_for)
                if cues:
                    write_srt(cues, str(Path(self.output_path).with_suffix(".srt")))
            log(f"exported in {time.monotonic() - self._t0:.1f}s, copied={self.lossless}")
            self.done.emit("")
        except ExportCancelled:
            self.done.emit("cancelled")
        except Exception as e:
            traceback.print_exc()
            self.done.emit(str(e) or type(e).__name__)
