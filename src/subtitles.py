"""Subtitles: finding them, reading them, and generating them with Whisper.

The rule is to do the least work that gives the viewer a line on screen:

1. anything already generated for this file is reused,
2. a subtitle file next to the video, or a text track inside it, is loaded,
3. existing text in another language is translated,
4. only then is the audio transcribed, starting from where the viewer is
   watching and streaming lines out as they are recognised.
"""
import os
import re
import threading
import time
import traceback
from bisect import bisect_left, bisect_right
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
import importlib.util

from PyQt6.QtCore import QThread, pyqtSignal

from src.media import natural_key, open_media
from src.store import cache_dir, file_key, log, read_json, write_json

HAS_WHISPER = importlib.util.find_spec("faster_whisper") is not None
HAS_TRANSLATOR = importlib.util.find_spec("requests") is not None

Cue = Dict[str, Any]

TRANSLATE_LANGUAGES = {
    "English": "en", "Romanian": "ro", "Spanish": "es", "French": "fr",
    "German": "de", "Italian": "it", "Portuguese": "pt", "Russian": "ru",
    "Turkish": "tr", "Arabic": "ar", "Hungarian": "hu", "Dutch": "nl",
    "Polish": "pl", "Greek": "el", "Japanese": "ja", "Korean": "ko",
    "Chinese (Simplified)": "zh-CN", "Hindi": "hi", "Ukrainian": "uk",
}
LANG_DISPLAY_NAMES = {code: name for name, code in TRANSLATE_LANGUAGES.items()}
LANG_DISPLAY_NAMES["original"] = "Original Language"

_LANG_ALIASES = {
    "en": "en eng english", "ro": "ro ron rum romanian", "es": "es spa esp spanish castellano",
    "fr": "fr fre fra french", "de": "de ger deu german", "it": "it ita italian",
    "pt": "pt por pob portuguese brazilian", "ru": "ru rus russian", "tr": "tr tur turkish",
    "ar": "ar ara arabic", "hu": "hu hun hungarian", "nl": "nl dut nld dutch",
    "pl": "pl pol polish", "el": "el gre ell greek", "ja": "ja jpn jp japanese",
    "ko": "ko kor korean", "zh-CN": "zh chi zho chs chinese", "hi": "hi hin hindi",
    "uk": "uk ukr ukrainian", "sv": "sv swe swedish", "da": "da dan danish",
    "no": "no nor nob norwegian", "fi": "fi fin finnish", "cs": "cs cze ces czech",
    "bg": "bg bul bulgarian", "hr": "hr hrv croatian", "sr": "sr srp serbian",
    "he": "he heb hebrew", "fa": "fa per fas persian",
}
_ALIAS_TO_LANG = {a: code for code, names in _LANG_ALIASES.items() for a in names.split()}
_EXTRA_NAMES = {code: names.split()[-1].title() for code, names in _LANG_ALIASES.items()}


def lang_name(code: str) -> str:
    return LANG_DISPLAY_NAMES.get(code) or _EXTRA_NAMES.get(code) or (code.upper() if code else "Unknown language")


# --------------------------------------------------------------------------
# Cues on a timeline
# --------------------------------------------------------------------------

class SubtitleTrack:
    """Cues kept in time order while they arrive in any order."""

    def __init__(self, cues: Iterable[Cue] = (), label: str = ""):
        self.label = label
        self.cues: List[Cue] = []
        self._starts: List[int] = []
        self.replace(cues)

    def __len__(self):
        return len(self.cues)

    def replace(self, cues: Iterable[Cue]):
        self.cues = sorted(cues, key=lambda c: c["start"])
        self._starts = [c["start"] for c in self.cues]

    def add(self, cues: Iterable[Cue]):
        for cue in cues:
            i = bisect_right(self._starts, cue["start"])
            self._starts.insert(i, cue["start"])
            self.cues.insert(i, cue)

    def text_at(self, ms: int) -> str:
        i = bisect_right(self._starts, ms)
        live = [c["text"] for c in self.cues[max(0, i - 3):i] if c["end"] >= ms]
        return "\n".join(live[-2:])


# --------------------------------------------------------------------------
# Cache of finished subtitles
# --------------------------------------------------------------------------

def _cache_path(video_path: str, lang: str) -> Path:
    return cache_dir("narsil_subs") / f"{file_key(video_path)}_{lang}.json"


def load_cached_subtitles(video_path: str, lang: str = "original") -> List[Cue]:
    data = read_json(_cache_path(video_path, lang), [])
    return data if isinstance(data, list) else []


def save_cached_subtitles(video_path: str, cues: List[Cue], lang: str = "original"):
    write_json(_cache_path(video_path, lang), cues)


# --------------------------------------------------------------------------
# Reading subtitle files
# --------------------------------------------------------------------------

def parse_srt_time(text: str) -> int:
    """'HH:MM:SS,mmm' from SRT or 'MM:SS.mmm' from WebVTT, in milliseconds."""
    seconds = 0.0
    for part in text.strip().replace(",", ".").split(":"):
        seconds = seconds * 60 + float(part)
    return int(round(seconds * 1000))


# Old subtitle files don't say which code page they use. The right one is the
# page under which the text reads as a language that page is actually used for.
_CODE_PAGES = {
    "cp1252": ("en", "fr", "es", "it", "de", "pt", "nl", "sv", "da"), "cp1250": ("ro", "pl", "hu"),
    "cp1251": ("ru", "uk"), "cp1253": ("el",), "cp1254": ("tr",), "cp1256": ("ar",), "cp1255": ("he",),
}


def decode_text(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    for page, languages in _CODE_PAGES.items():
        text = raw.decode(page, errors="replace")
        if guess_language(text) in languages:
            return text
    return raw.decode("cp1252", errors="replace")


def _clean_text(text: str) -> str:
    text = re.sub(r"<[^>]+>|\{\\[^}]*\}", "", text)
    lines = (re.sub(r"[ \t]+", " ", ln).strip() for ln in text.replace("\\N", "\n").splitlines())
    return "\n".join(ln for ln in lines if ln)


def parse_subtitle_file(file_path: str) -> List[Cue]:
    path = Path(file_path)
    if path.suffix.lower() == ".json":
        data = read_json(path, [])
        return data if isinstance(data, list) else []
    try:
        content = decode_text(path.read_bytes())
    except OSError:
        return []

    cues = []
    for block in re.split(r"\n\s*\n", content.replace("\r\n", "\n").replace("\r", "\n").strip()):
        lines = block.split("\n")
        at = next((i for i, ln in enumerate(lines) if "-->" in ln), -1)
        if at < 0:
            continue
        try:
            start, end = lines[at].split("-->")[:2]
            start_ms, end_ms = parse_srt_time(start), parse_srt_time(end.split()[0])
        except (ValueError, IndexError):
            continue
        text = _clean_text("\n".join(lines[at + 1:]))
        if text:
            cues.append({"start": start_ms, "end": end_ms, "text": text})
    return cues


_STOPWORDS = {
    "en": "the and you that what is of to it was have this not are with your don't",
    "fr": "le la les et est vous je que pas une des dans c'est pour mais avec qu'il",
    "es": "el la los que no de es una por qué con para pero está usted muy",
    "it": "il che di non la è per una sono mi ma con come cosa gli della",
    "de": "der die das und ist nicht ich sie ein zu wir mit was auf auch haben",
    "ro": "și să nu că este sunt pe cu în la ce mai asta dar pentru foarte",
    "pt": "o que não de uma você é para com os mas isso está ele muito",
    "nl": "de het een en ik je niet dat is van wat maar zijn hij voor",
    "sv": "och det att jag är inte som en på har för du vi med var",
    "da": "og det at jeg er ikke som en på har for du vi med hvad",
    "pl": "nie to się na że jest co jak tak ale czy mnie dla tego już",
    "hu": "a az és hogy nem egy ez van de mi csak már kell itt ha",
    "tr": "bir ve bu ne için ben var çok sen değil mi ama daha evet",
}


def guess_language(text: str) -> str:
    """Language of subtitle text, from its script or its most common words."""
    text = re.sub(r"[\d:,.>\s-]+", " ", text[:40000]).lower()
    for code, pattern in (("ja", r"[\u3040-\u30ff]"), ("ko", r"[\uac00-\ud7af]"), ("zh-CN", r"[\u4e00-\u9fff]"),
                          ("ar", r"[\u0600-\u06ff]"), ("el", r"[\u0370-\u03ff]"), ("he", r"[\u0590-\u05ff]"),
                          ("hi", r"[\u0900-\u097f]"), ("uk", r"[іїєґ]"), ("ru", r"[\u0400-\u04ff]")):
        if len(re.findall(pattern, text)) > len(text) * (0.01 if code == "uk" else 0.1):
            return code
    words = re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", text)
    scores = {code: sum(w in vocab for w in words)
              for code, vocab in ((c, set(v.split())) for c, v in _STOPWORDS.items())}
    best = max(scores, key=scores.get)
    return best if scores[best] > max(3, len(words) * 0.05) else ""


# --------------------------------------------------------------------------
# Finding subtitles that already exist
# --------------------------------------------------------------------------

MIN_REAL_CUES = 10      # fewer than this is a release group's advert, not subtitles


@dataclass
class SubtitleSource:
    lang: str
    label: str
    path: str
    stream_index: int = -1      # -1: a file of its own, otherwise a track inside `path`
    forced: bool = False        # only covers foreign dialogue or signs
    hearing_impaired: bool = False

    @property
    def embedded(self) -> bool:
        return self.stream_index >= 0

    def load(self) -> List[Cue]:
        if not self.embedded:
            return parse_subtitle_file(self.path)
        key = f"track{self.stream_index}"
        cues = load_cached_subtitles(self.path, key)
        if not cues:
            cues = read_embedded_track(self.path, self.stream_index)
            if cues:
                save_cached_subtitles(self.path, cues, key)
        return cues


def _lang_from_name(name: str) -> str:
    for token in reversed(re.split(r"[^a-zA-Z]+", name.lower())):
        if len(token) >= 2 and token in _ALIAS_TO_LANG:
            return _ALIAS_TO_LANG[token]
    return ""


def _episode_tag(name: str) -> str:
    m = re.search(r"s(\d{1,2})[ ._-]*e(\d{1,3})|\b(\d{1,2})x(\d{2})\b", name, re.I)
    if not m:
        return ""
    season, episode = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
    return f"{int(season)}x{int(episode)}"


def _sidecar_files(video: Path) -> List[Tuple[Path, str]]:
    """Subtitle files that belong to this video, with the name part that tells them apart."""
    from src.media import VIDEO_EXTS
    folder = video.parent
    try:
        entries = sorted(folder.iterdir(), key=lambda p: natural_key(p.name))
    except OSError:
        return []
    stem = video.stem.lower()
    big_enough = 50 * 1024 * 1024
    videos = [p for p in entries if p.suffix.lower() in VIDEO_EXTS and p != video]
    alone = not any(p.stat().st_size > big_enough for p in videos)
    tag = _episode_tag(video.name)

    folders = [folder] + [p for p in entries if p.is_dir() and p.name.lower() in
                          ("sub", "subs", "subtitle", "subtitles")]
    for sub in folders[1:]:
        folders += [p for p in sub.iterdir() if p.is_dir() and p.name.lower() == stem]

    found = []
    for place in folders:
        own_folder = place.name.lower() == stem and place != folder
        for p in sorted(place.iterdir(), key=lambda p: natural_key(p.name)):
            if p.suffix.lower() not in (".srt", ".vtt"):
                continue
            name = p.stem.lower()
            if name.startswith(stem):
                found.append((p, p.stem[len(stem):]))
            elif own_folder or alone or (tag and tag == _episode_tag(p.name)):
                found.append((p, p.stem))
    return found


def find_subtitle_sources(video_path: str) -> List[SubtitleSource]:
    """Subtitles that need no generating: files beside the video, then tracks inside it."""
    sources = []
    try:
        sidecars = _sidecar_files(Path(video_path))
    except OSError as e:
        log(f"could not look for subtitle files: {e}")
        sidecars = []
    for path, hint in sidecars:
        text = decode_text(path.read_bytes())
        if text.count("-->") < MIN_REAL_CUES:
            continue
        lang = _lang_from_name(hint) or guess_language(text)
        low = hint.lower()
        sources.append(SubtitleSource(
            lang=lang, label=f"{lang_name(lang)} (file)", path=str(path),
            forced="forced" in low, hearing_impaired=bool(re.search(r"sdh|\bhi\b|\bcc\b", low))))

    try:
        with open_media(video_path) as c:
            for s in c.streams.subtitles:
                codec = s.codec_context.name if s.codec_context else ""
                if codec not in ("srt", "subrip", "ass", "ssa", "mov_text", "webvtt", "text"):
                    continue    # picture-based tracks hold no text we could show or translate
                title = s.metadata.get("title", "")
                lang = _ALIAS_TO_LANG.get((s.metadata.get("language") or "").lower(), "") or _lang_from_name(title)
                low = title.lower()
                sources.append(SubtitleSource(
                    lang=lang, label=f"{lang_name(lang)} (in video)", path=video_path, stream_index=s.index,
                    forced="forced" in low or "sign" in low,
                    hearing_impaired=bool(re.search(r"sdh|\bcc\b|hearing", low))))
    except Exception as e:
        log(f"could not list subtitle tracks: {e}")
    return sources


def load_best(sources: List[SubtitleSource], lang: str = "") -> Tuple[Optional[SubtitleSource], List[Cue]]:
    """Best full subtitle in `lang`, or in any language (English first) when lang is ''."""
    usable = [s for s in sources if not s.forced and (not lang or s.lang == lang)]
    usable.sort(key=lambda s: (not lang and s.lang != "en", s.hearing_impaired, s.embedded))
    for source in usable:
        cues = source.load()
        if len(cues) >= MIN_REAL_CUES:
            return source, cues
    return None, []


def read_embedded_track(video_path: str, stream_index: int) -> List[Cue]:
    cues = []
    with open_media(video_path) as c:
        stream = next(s for s in c.streams.subtitles if s.index == stream_index)
        base = float(stream.time_base)
        for packet in c.demux(stream):
            if packet.pts is None:
                continue
            for sub in packet.decode():
                raw = getattr(sub, "dialogue", b"") or getattr(sub, "text", b"")
                text = _clean_text(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw)
                if text:
                    start = packet.pts * base
                    length = (packet.duration or 0) * base or 3.0
                    cues.append({"start": int(start * 1000), "end": int((start + length) * 1000), "text": text})
    return cues


# --------------------------------------------------------------------------
# Whisper output -> readable cues
# --------------------------------------------------------------------------

SENTENCE_END_CHARS = ('.', '!', '?', '…', '。', '！', '？')
CUE_MAX_CHARS = 84        # ~2 subtitle lines at ~42 chars/line (broadcast norm)
CUE_SOFT_MIN_CHARS = 24   # don't cut a cue right after it starts on weak punctuation
CUE_MAX_DURATION_MS = 6000
CUE_MIN_DURATION_MS = 1000
CUE_MAX_GAP_MS = 700      # a pause this long on its own starts a new cue
_UNSPACED = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")


def build_subtitle_cues(words: List[Dict[str, Any]]) -> List[Cue]:
    """Re-chunk word-level timestamps into short, well-timed subtitle cues.

    Whisper's raw segments can span many seconds of continuous speech, which
    both dumps too much text on screen at once and shows text before it is
    actually said. This rebuilds cues word-by-word so each cue's start/end
    come from the words it actually contains, following modern subtitle
    conventions (short lines, ~1-6s on screen, cut on pauses/punctuation).
    """
    cues: List[Cue] = []
    current: List[Dict[str, Any]] = []

    def text_of(ws):
        joined = " ".join(w["word"] for w in ws)
        if _UNSPACED.search(joined):
            return "".join(w["word"] for w in ws)
        joined = re.sub(r"\s+([,.!?;:…])", r"\1", joined)
        return re.sub(r"\s{2,}", " ", joined).strip()

    def flush():
        if current:
            start_ms = int(current[0]["start"] * 1000)
            end_ms = max(int(current[-1]["end"] * 1000), start_ms + CUE_MIN_DURATION_MS)
            text = text_of(current)
            if text:
                cues.append({"start": start_ms, "end": end_ms, "text": text})
            current.clear()

    for w in words:
        if current and (w["start"] - current[-1]["end"]) * 1000 > CUE_MAX_GAP_MS:
            flush()
        current.append(w)
        text = text_of(current)
        limit = CUE_MAX_CHARS // 2 if _UNSPACED.search(text) else CUE_MAX_CHARS
        duration_ms = (w["end"] - current[0]["start"]) * 1000
        if len(text) >= limit or duration_ms >= CUE_MAX_DURATION_MS:
            flush()
        elif text.endswith(SENTENCE_END_CHARS) and len(text) >= CUE_SOFT_MIN_CHARS:
            flush()
    flush()

    for a, b in zip(cues, cues[1:]):
        a["end"] = min(a["end"], b["start"])
    return cues


def drop_repeats(cues: List[Cue], keep: int = 2) -> List[Cue]:
    """Whisper loops on music and noise; a line repeated over and over is that, not dialogue."""
    out: List[Cue] = []
    for cue in cues:
        if len(out) >= keep and all(c["text"] == cue["text"] for c in out[-keep:]):
            continue
        out.append(cue)
    return out


# --------------------------------------------------------------------------
# Transcription
# --------------------------------------------------------------------------

WHISPER_MODELS = {"base": "Fast", "small": "Accurate"}
_whisper_lock = threading.Lock()
_whisper: Dict[str, Any] = {}


def get_whisper_model(name: str = "base", on_download: Callable[[], None] = lambda: None):
    with _whisper_lock:
        if name not in _whisper:
            from faster_whisper import WhisperModel
            options = dict(device="cpu", compute_type="int8", cpu_threads=min(8, max(4, (os.cpu_count() or 8) // 2)))
            try:
                # Skips a network round trip to the model hub on every start.
                model = WhisperModel(name, local_files_only=True, **options)
            except Exception:
                on_download()
                model = WhisperModel(name, **options)
            _whisper.clear()
            _whisper[name] = model
        return _whisper[name]


class Coverage:
    """Which parts of the film are transcribed, in seconds."""

    def __init__(self, total: float):
        self.total = total
        self.spans: List[Tuple[float, float]] = []

    def add(self, start: float, end: float):
        merged = []
        for a, b in sorted(self.spans + [(start, end)]):
            if merged and a <= merged[-1][1] + 0.01:
                merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
            else:
                merged.append((a, b))
        self.spans = merged

    @property
    def fraction(self) -> float:
        return min(1.0, sum(b - a for a, b in self.spans) / self.total) if self.total else 0.0

    def next_gap(self, position: float) -> Optional[Tuple[float, float]]:
        """First untranscribed stretch from `position` on, then from the beginning."""
        for origin in (position, 0.0):
            at = max(0.0, origin)
            for a, b in self.spans:
                if a <= at < b:
                    at = b
            end = min([a for a, _ in self.spans if a > at] + [self.total])
            if end - at > 0.3:
                return at, end
        return None


class AudioReader:
    """Decodes any stretch of a file's audio to 16 kHz mono, cheaply when read in order."""

    RATE = 16000

    def __init__(self, path: str):
        import numpy
        self.np = numpy
        self.container = open_media(path)
        if not self.container.streams.audio:
            self.container.close()
            raise RuntimeError("This video has no sound to transcribe")
        self.stream = self.container.streams.audio[0]
        self.offset = max(0.0, (self.container.start_time or 0) / 1e6)
        self._frames = None
        self._buf = numpy.zeros(0, numpy.float32)
        self._buf_start = 0.0

    def close(self):
        self.container.close()

    def _seek(self, at: float):
        import av
        self.container.seek(int((max(0.0, at - 0.5) + self.offset) * 1e6), backward=True)
        self._resampler = av.AudioResampler("s16", "mono", self.RATE)
        self._frames = self.container.decode(self.stream)
        self._buf = self.np.zeros(0, self.np.float32)
        self._buf_start = at

    def read(self, start: float, end: float):
        """Samples for [start, end), shorter only at the end of the file."""
        np = self.np
        buf_end = self._buf_start + len(self._buf) / self.RATE
        if self._frames is None or not self._buf_start - 0.001 <= start <= buf_end + 0.001:
            self._seek(start)
        chunks, have = [self._buf], len(self._buf)
        need = int((end - self._buf_start) * self.RATE)
        while have < need:
            try:
                frame = next(self._frames, None)
            except Exception as e:      # damaged stretch in an old rip: skip over it
                log(f"audio decode error near {start:.0f}s: {e}")
                break
            if frame is None:
                break
            t = frame.time - self.offset if frame.time is not None else self._buf_start + have / self.RATE
            if t + frame.samples / frame.sample_rate <= self._buf_start:
                continue
            for part in self._resampler.resample(frame):
                samples = part.to_ndarray()[0].astype(np.float32) / 32768.0
                drift = int((t - self._buf_start) * self.RATE) - have
                if drift < 0 and have == 0:
                    samples = samples[-drift:]
                elif drift > self.RATE // 5:       # a hole in the track must not pull later lines early
                    pad = min(drift, 600 * self.RATE)
                    chunks.append(np.zeros(pad, np.float32))
                    have += pad
                chunks.append(samples)
                have += len(samples)
                t += len(samples) / self.RATE
        self._buf = np.concatenate(chunks)
        lo = max(0, int((start - self._buf_start) * self.RATE))
        out = self._buf[lo:max(lo, need)]
        self._buf = self._buf[lo:]
        self._buf_start = start
        return out

    def quiet_cut(self, audio, search: float) -> int:
        """Sample index of the quietest spot in the last `search` seconds, so no word is split."""
        np = self.np
        step = self.RATE // 10
        tail = audio[-int(search * self.RATE):]
        frames = len(tail) // step
        if frames < 5:
            return len(audio)
        power = (tail[:frames * step].reshape(frames, step) ** 2).mean(axis=1)
        smooth = np.convolve(power, np.ones(3) / 3, mode="valid")
        return len(audio) - len(tail) + (int(smooth.argmin()) + 1) * step + step // 2


class Transcriber:
    """Transcribes a film in windows, always working on the one the viewer needs next."""

    FIRST_WINDOW = 24.0
    MAX_WINDOW = 240.0

    def __init__(self, path: str, translate: bool, model_name: str,
                 playhead: Callable[[], float], cancelled: Callable[[], bool]):
        self.path, self.translate, self.model_name = path, translate, model_name
        self.playhead, self.cancelled = playhead, cancelled
        self.language: Optional[str] = None
        self._votes: Dict[str, int] = {}

    def run(self, on_cues: Callable[[List[Cue]], None], on_status: Callable[[str], None]) -> List[Cue]:
        on_status("Loading speech model...")
        model = get_whisper_model(self.model_name, lambda: on_status("Downloading speech model (only once)..."))
        from faster_whisper import BatchedInferencePipeline
        pipeline = BatchedInferencePipeline(model=model)
        reader = AudioReader(self.path)
        try:
            total = (reader.container.duration or 0) / 1e6
            if total <= 0:
                raise RuntimeError("Could not read the length of this video")
            coverage = Coverage(total)
            everything: List[Cue] = []
            window, expected = self.FIRST_WINDOW, None
            on_status("Transcribing 0%")
            while not self.cancelled():
                gap = coverage.next_gap(self.playhead() - 1.0)
                if gap is None:
                    break
                start, gap_end = gap
                if expected is None or abs(start - expected) > 0.5:
                    window = self.FIRST_WINDOW      # the viewer jumped: get a line up quickly again
                end = min(gap_end, start + window)
                audio = reader.read(start, end)
                if end < gap_end and len(audio) >= (end - start - 0.1) * reader.RATE:
                    audio = audio[:reader.quiet_cut(audio, min(8.0, (end - start) / 3))]
                    end = start + len(audio) / reader.RATE
                if len(audio) > reader.RATE // 4:
                    cues = self._window(pipeline, audio, start, end)
                    if self.cancelled():
                        break
                    if cues:
                        everything += cues
                        on_cues(cues)
                coverage.add(start, end)
                expected = end
                window = min(window * 2, self.MAX_WINDOW)
                on_status(f"Transcribing {min(99, int(coverage.fraction * 100))}%")
            return drop_repeats(sorted(everything, key=lambda c: c["start"]))
        finally:
            reader.close()

    def _window(self, pipeline, audio, offset: float, end: float) -> List[Cue]:
        task = "translate" if self.translate and self.language != "en" else "transcribe"
        segments, info = pipeline.transcribe(
            audio, task=task, language=self.language, beam_size=1, batch_size=8,
            word_timestamps=True, vad_filter=True)
        words = []
        for s in segments:
            if self.cancelled():
                return []
            if s.compression_ratio > 2.6 or (s.no_speech_prob > 0.7 and s.avg_logprob < -1.0):
                continue
            for w in s.words or []:
                token = w.word.strip()
                if token:
                    words.append({"word": token, "start": offset + w.start, "end": min(end, offset + w.end)})
        if self.language is None and len(words) >= 8:
            self._settle_language(info)
        words.sort(key=lambda w: w["start"])
        return drop_repeats(build_subtitle_cues(words))

    def _settle_language(self, info):
        """Stop re-detecting once sure; opening credits or one foreign line must not decide alone."""
        self._votes[info.language] = self._votes.get(info.language, 0) + 1
        if info.language_probability > 0.85 or self._votes[info.language] >= 2:
            self.language = info.language
            log(f"audio language: {info.language} ({info.language_probability:.2f})")


# --------------------------------------------------------------------------
# Translation
# --------------------------------------------------------------------------

_GT_URL = "https://translate.googleapis.com/translate_a/single"


def _google_translate(text: str, target_lang: str, attempts: int = 4) -> str:
    """One request to Google's public JSON endpoint. Retries with backoff on
    rate limits (429) and server errors; raises with the real reason otherwise."""
    import requests
    last = "no response"
    for attempt in range(attempts):
        try:
            r = requests.post(
                _GT_URL,
                params={"client": "gtx", "sl": "auto", "tl": target_lang, "dt": "t"},
                data={"q": text}, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
            if r.status_code == 429 or r.status_code >= 500:
                last = f"HTTP {r.status_code}"
                time.sleep(2 * (attempt + 1))
                continue
            r.raise_for_status()
            return "".join(seg[0] for seg in r.json()[0] if seg and seg[0])
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
            time.sleep(1)
    raise RuntimeError(last)


def _translate_lines(lines: List[str], target_lang: str, cancelled: Callable[[], bool]) -> List[Optional[str]]:
    """Translate lines together so they share context. If the reply comes back with
    a different number of lines, halve the batch until the pieces line up."""
    if cancelled():
        return [None] * len(lines)
    reply = _google_translate("\n".join(lines), target_lang)
    parts = [p.strip() for p in reply.strip("\n").split("\n")]
    if len(parts) == len(lines) and all(parts):
        return parts
    if len(lines) == 1:
        return [" ".join(p for p in parts if p) or None]
    half = len(lines) // 2
    return (_translate_lines(lines[:half], target_lang, cancelled)
            + _translate_lines(lines[half:], target_lang, cancelled))


class Translator:
    """Translates cues a batch at a time on background threads, reporting each batch when done."""

    BATCH_CUES = 40
    BATCH_CHARS = 2500

    def __init__(self, target_lang: str, cancelled: Callable[[], bool], on_cues: Callable[[List[Cue]], None]):
        self.target_lang, self.cancelled, self.on_cues = target_lang, cancelled, on_cues
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="translate")
        self.lock = threading.Lock()
        self.jobs = []
        self.results: List[Cue] = []
        self.failed = 0
        self.error = ""

    @classmethod
    def batches(cls, cues: List[Cue]) -> List[List[Cue]]:
        out, cur, size = [], [], 0
        for c in cues:
            if cur and (len(cur) >= cls.BATCH_CUES or size + len(c["text"]) > cls.BATCH_CHARS):
                out.append(cur)
                cur, size = [], 0
            cur.append(c)
            size += len(c["text"]) + 1
        return out + [cur] if cur else out

    def submit(self, cues: List[Cue]):
        for batch in self.batches(cues):
            self.jobs.append(self.pool.submit(self._run, batch))

    def _run(self, batch: List[Cue]):
        if self.cancelled():
            return
        try:
            texts = _translate_lines([" ".join(c["text"].split()) for c in batch], self.target_lang, self.cancelled)
        except RuntimeError as e:
            texts = [None] * len(batch)
            self.error = str(e)
        if self.cancelled():
            return
        done = [{"start": c["start"], "end": c["end"], "text": t or c["text"]} for c, t in zip(batch, texts)]
        with self.lock:
            self.failed += sum(t is None for t in texts)
            self.results += done
        self.on_cues(done)

    def finish(self) -> List[Cue]:
        self.pool.shutdown(wait=True)
        for job in self.jobs:
            job.result()
        if self.results and self.failed > len(self.results) // 2:
            raise RuntimeError(f"Translation failed ({self.error or 'no response'})")
        return sorted(self.results, key=lambda c: c["start"])


# --------------------------------------------------------------------------
# The background job
# --------------------------------------------------------------------------

class SubtitleWorker(QThread):
    """Gets subtitles for one video in one language by the cheapest route available."""

    status_updated = pyqtSignal(str)
    cues_ready = pyqtSignal(list)
    done = pyqtSignal(list, str)        # cues, error message

    def __init__(self, video_path: str, target_lang: str = "en", playhead_ms: int = 0,
                 model_name: str = "base", reuse_existing: bool = True):
        super().__init__()
        self.video_path = video_path
        self.target_lang = target_lang
        self.model_name = model_name
        self.reuse_existing = reuse_existing
        self._playhead = playhead_ms / 1000.0
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def set_playhead(self, ms: int):
        self._playhead = ms / 1000.0

    def _cancelled(self) -> bool:
        return self._cancel

    def _emit_cues(self, cues: List[Cue]):
        if cues and not self._cancel:
            self.cues_ready.emit(cues)

    def run(self):
        t0 = time.monotonic()
        try:
            cues = self._produce()
            if self._cancel:
                return
            log(f"subtitles ({self.target_lang}): {len(cues)} lines in {time.monotonic() - t0:.1f}s")
            self.done.emit(cues, "")
        except Exception as e:
            if not self._cancel:
                traceback.print_exc()
                self.done.emit([], str(e) or type(e).__name__)

    def _produce(self) -> List[Cue]:
        lang = self.target_lang
        if self.reuse_existing:
            cached = load_cached_subtitles(self.video_path, lang)
            if cached:
                self._emit_cues(cached)
                return cached
            if lang != "original":
                self.status_updated.emit("Looking for subtitles...")
                sources = find_subtitle_sources(self.video_path)
                cues = load_best(sources, lang)[1]
                if cues:
                    self._emit_cues(cues)
                    return cues
                cues = self._from_existing_text(sources)
                if cues or self._cancel:
                    return cues
        return self._from_audio()

    def _from_existing_text(self, sources: List[SubtitleSource]) -> List[Cue]:
        """Translate text we already have, which takes seconds instead of minutes."""
        if not HAS_TRANSLATOR:
            return []
        text = load_best(sources)[1]
        if not text:
            text = load_cached_subtitles(self.video_path, "original") or load_cached_subtitles(self.video_path, "en")
        if not text or self._cancel:
            return []
        name = lang_name(self.target_lang)
        done = 0

        def on_cues(cues):
            nonlocal done
            done += len(cues)
            self._emit_cues(cues)
            self.status_updated.emit(f"Translating to {name} {min(99, done * 100 // len(text))}%")

        self.status_updated.emit(f"Translating to {name} 0%")
        translator = Translator(self.target_lang, self._cancelled, on_cues)
        at = bisect_left([c["start"] for c in text], int(self._playhead * 1000) - 5000)
        translator.submit(text[at:at + 8])      # a small batch first, so a line is up quickly
        translator.submit(text[at + 8:])
        translator.submit(text[:at])
        try:
            cues = translator.finish()
        except RuntimeError as e:
            if self.target_lang == "en" and HAS_WHISPER:
                log(f"falling back to Whisper: {e}")
                return []
            raise
        if not self._cancel:
            save_cached_subtitles(self.video_path, cues, self.target_lang)
        return cues

    def _from_audio(self) -> List[Cue]:
        if not HAS_WHISPER:
            raise RuntimeError("faster-whisper is not installed")
        lang = self.target_lang
        needs_translation = lang not in ("en", "original")
        if needs_translation and not HAS_TRANSLATOR:
            raise RuntimeError("requests is not installed")

        translator = Translator(lang, self._cancelled, self._emit_cues) if needs_translation else None
        transcriber = Transcriber(self.video_path, translate=lang == "en", model_name=self.model_name,
                                  playhead=lambda: self._playhead, cancelled=self._cancelled)
        cues = transcriber.run(translator.submit if translator else self._emit_cues, self.status_updated.emit)
        if self._cancel:
            if translator:
                translator.pool.shutdown(wait=False, cancel_futures=True)
            return []
        if translator:
            save_cached_subtitles(self.video_path, cues, "original")
            self.status_updated.emit(f"Finishing {lang_name(lang)} translation...")
            cues = translator.finish()
        save_cached_subtitles(self.video_path, cues, lang)
        if transcriber.language == "en" and lang in ("en", "original"):
            save_cached_subtitles(self.video_path, cues, "original" if lang == "en" else "en")
        return cues
