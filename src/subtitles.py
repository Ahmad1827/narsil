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
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
import importlib.util

from PyQt6.QtCore import QThread, pyqtSignal

from src import translate
from src.downloads import Cancelled, fetch
from src.media import AudioReader, natural_key, open_media
from src.store import cache_dir, file_key, log, models_dir, read_json, write_json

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
    """Cues kept in time order while they arrive in any order.

    A cue marked "draft" is a quick first attempt; it goes as soon as a proper one covers its time.
    """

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
        cues = list(cues)
        proper = [c for c in cues if not c.get("draft")]
        if proper and any(c.get("draft") for c in self.cues):
            start, end = min(c["start"] for c in proper), max(c["end"] for c in proper)
            self.replace([c for c in self.cues if not (c.get("draft") and c["start"] < end and c["end"] > start)])
        for cue in cues:
            if cue.get("draft") and any(c["start"] < cue["end"] and c["end"] > cue["start"] for c in self.cues):
                continue
            i = bisect_right(self._starts, cue["start"])
            self._starts.insert(i, cue["start"])
            self.cues.insert(i, cue)

    def text_at(self, ms: int) -> str:
        i = bisect_right(self._starts, ms)
        live = [c["text"] for c in self.cues[max(0, i - 3):i] if c["end"] >= ms]
        return "\n".join(live[-2:])


def language_pair(code: str) -> Tuple[str, str]:
    """('zh-CN', 'Chinese (Simplified)'): how the translation model wants a language named."""
    return code, lang_name(code)


def same_language(a: str, b: str) -> bool:
    return a.split("-")[0] == b.split("-")[0]


# --------------------------------------------------------------------------
# Cache of finished subtitles
# --------------------------------------------------------------------------

def _cache_path(video_path: str, lang: str) -> Path:
    return cache_dir("narsil_subs") / f"{file_key(video_path)}_{lang}.json"


def load_cached_subtitles(video_path: str, lang: str = "original", quality: int = 0) -> List[Cue]:
    """Finished subtitles for this film, unless they were made with lesser tools than `quality`."""
    data = read_json(_cache_path(video_path, lang), [])
    if isinstance(data, list):              # how versions before the on-computer translator saved them
        return data if quality == 0 else []
    return data.get("cues", []) if data.get("quality", 0) >= quality else []


def save_cached_subtitles(video_path: str, cues: List[Cue], lang: str = "original", quality: int = 0):
    write_json(_cache_path(video_path, lang), {"quality": quality, "cues": cues})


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


def _join_words(words: List[Dict[str, Any]]) -> str:
    joined = "".join(w["word"] if w.get("glued") else " " + w["word"] for w in words).strip()
    if _UNSPACED.search(joined):
        return "".join(w["word"] for w in words)
    return re.sub(r"\s{2,}", " ", re.sub(r"\s+([,.!?;:…])", r"\1", joined))


# A line reads best when it breaks before one of these rather than after it.
_BREAK_BEFORE = frozenset(
    "and but or so because if when while that which who where what than as to for with in on at from of "
    "et mais ou donc car si quand que qui où pour avec dans sur de".split())


def _split_sentence(words: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """Cut a sentence that is too long for one cue where a reader would pause, in even pieces."""
    text = _join_words(words)
    limit = CUE_MAX_CHARS // 2 if _UNSPACED.search(text) else CUE_MAX_CHARS
    seconds = words[-1]["end"] - words[0]["start"]
    if len(words) < 2 or (len(text) <= limit and seconds * 1000 <= CUE_MAX_DURATION_MS):
        return [words]
    sizes = [len(w["word"]) + 1 for w in words]
    total, before = sum(sizes), 0
    best, best_cost = None, None
    for i in range(1, len(words)):
        before += sizes[i - 1]
        if words[i].get("glued") and not _UNSPACED.search(words[i]["word"]):
            continue                                        # inside "pro-zac"
        previous = words[i - 1]["word"]
        cost = abs(2 * before - total) / total              # 0 in the middle, 1 at the ends
        if previous[-1] in SENTENCE_END_CHARS:
            cost -= 0.6
        elif previous[-1] in ",;:，、—":
            cost -= 0.45
        elif words[i]["word"].lower() in _BREAK_BEFORE:
            cost -= 0.2
        cost -= min(0.4, max(0.0, words[i]["start"] - words[i - 1]["end"]))
        if best is None or cost < best_cost:
            best, best_cost = i, cost
    if best is None:
        return [words]
    return _split_sentence(words[:best]) + _split_sentence(words[best:])


def build_subtitle_cues(words: List[Dict[str, Any]]) -> List[Cue]:
    """Turn word timings into short, well-timed subtitle lines.

    Whisper's own segments can span many seconds, which puts too much text on
    screen and shows it before it is said. Words are gathered into sentences
    (ended by punctuation or a pause); short ones share a line, and long ones
    are cut at a comma, a pause or before a linking word.
    """
    sentences: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    for w in words:
        if current and (w["start"] - current[-1]["end"]) * 1000 > CUE_MAX_GAP_MS:
            sentences.append(current)
            current = []
        current.append(w)
        if w["word"].endswith(SENTENCE_END_CHARS) and len(_join_words(current)) >= CUE_SOFT_MIN_CHARS:
            sentences.append(current)
            current = []
    if current:
        sentences.append(current)

    cues: List[Cue] = []
    for sentence in sentences:
        for part in _split_sentence(sentence):
            text = _join_words(part)
            if text:
                start = int(part[0]["start"] * 1000)
                cues.append({"start": start, "end": max(int(part[-1]["end"] * 1000), start + CUE_MIN_DURATION_MS),
                             "text": text})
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

WHISPER_MODELS = {"turbo": "Best", "base": "Fast"}
_TURBO = "https://huggingface.co/Zoont/faster-whisper-large-v3-turbo-int8-ct2/resolve/main/"
_TURBO_FILES = {        # name: (bytes, sha256); the big one last, so the folder is complete once it exists
    "config.json": (2487, ""), "preprocessor_config.json": (340, ""), "tokenizer.json": (2710337, ""),
    "vocabulary.json": (1119981, ""),
    "model.bin": (814054531, "7482f978f9493b93b3d0bf68a148a1a62ca02547e8ee981358ff8ef2de8a9418"),
}
_whisper_lock = threading.Lock()
_whisper: Dict[str, Any] = {}


def get_whisper_model(name: str = "base", on_status: Callable[[str], None] = lambda text: None,
                      cancelled: Callable[[], bool] = lambda: False):
    with _whisper_lock:
        if name not in _whisper:
            from faster_whisper import WhisperModel
            options = dict(device="cpu", compute_type="int8", cpu_threads=min(8, max(4, (os.cpu_count() or 8) // 2)))
            if name == "turbo":
                folder = models_dir() / "whisper-large-v3-turbo"
                for file, (size, sha) in _TURBO_FILES.items():
                    fetch(_TURBO + file, folder / file, size, sha, cancelled=cancelled, on_progress=lambda f:
                          on_status(f"Downloading the speech model (only once) {int(f * 100)}%"))
                on_status("Loading the speech model...")
                model = WhisperModel(str(folder), **options)
            else:
                try:
                    # Skips a network round trip to the model hub on every start.
                    model = WhisperModel(name, local_files_only=True, **options)
                except Exception:
                    on_status("Downloading the speech model (only once)...")
                    model = WhisperModel(name, **options)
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


def quiet_cut(audio, rate: int, search: float) -> int:
    """Sample index of the quietest spot in the last `search` seconds, so no word is split."""
    import numpy as np
    step = rate // 10
    tail = audio[-int(search * rate):]
    frames = len(tail) // step
    if frames < 5:
        return len(audio)
    power = (tail[:frames * step].reshape(frames, step) ** 2).mean(axis=1)
    smooth = np.convolve(power, np.ones(3) / 3, mode="valid")
    return len(audio) - len(tail) + (int(smooth.argmin()) + 1) * step + step // 2


class Transcriber:
    """Transcribes a film in windows, always working on the one the viewer needs next.

    The large model hears far better but needs several seconds before its first
    line. So wherever the viewer lands, the small one puts up a draft at once
    (and tells which language is spoken), and the large one replaces it.
    """

    RATE = 16000
    FIRST_WINDOW = 24.0
    MAX_WINDOW = 240.0
    LARGE_WINDOW = 60.0     # the large model gains nothing from more, and others wait for their turn
    DRAFT_AHEAD = 90.0      # until the large model has got ahead of the viewer

    def __init__(self, path: str, translate: bool, model_name: str,
                 playhead: Callable[[], float], cancelled: Callable[[], bool],
                 lead: float = 8.0, wait_for_turn: Callable[[], Any] = nullcontext):
        """`lead`: how far past the viewer the large model starts, given that its lines take a while;
        `wait_for_turn`: returns a context to hold while using the whole processor."""
        self.path, self.translate, self.model_name = path, translate, model_name
        self.playhead, self.cancelled = playhead, cancelled
        self.lead, self.wait_for_turn = lead, wait_for_turn
        self.drafts = model_name != "base"
        self.language: Optional[str] = None     # once certain
        self.heard = "en"                       # in the latest window
        self._votes: Dict[str, int] = {}

    def _pipeline(self, name: str, on_status: Callable[[str], None] = lambda text: None):
        from faster_whisper import BatchedInferencePipeline
        return BatchedInferencePipeline(model=get_whisper_model(name, on_status, self.cancelled))

    def run(self, on_cues: Callable[[List[Cue]], None], on_status: Callable[[str], None]) -> List[Cue]:
        on_status("Loading the speech model...")
        quick = self._pipeline("base", on_status)
        careful = None if self.drafts else quick
        reader = AudioReader(self.path, self.RATE)
        try:
            total = (reader.container.duration or 0) / 1e6
            if total <= 0:
                raise RuntimeError("Could not read the length of this video")
            done, planned = Coverage(total), Coverage(total)    # planned: also what is left for the end
            everything: List[Cue] = []
            window, expected = self.FIRST_WINDOW, None
            on_status("Transcribing 0%")
            while not self.cancelled():
                gap = planned.next_gap(self.playhead() - 1.0)
                if gap is None:
                    if planned.spans == done.spans:
                        break
                    planned.spans = list(done.spans)            # now the stretches that had only a draft
                    continue
                start, gap_end = gap
                if expected is None or abs(start - expected) > 0.5:
                    window = self.FIRST_WINDOW      # the viewer jumped: get a line up quickly again
                    if self.drafts:
                        self._draft_from(quick, reader, start, gap_end, on_cues)
                        # What plays within the next seconds would come too late; do it at the very end.
                        ahead = min(self.playhead() + self.lead, gap_end - 1.0)
                        if ahead > start + 1:
                            planned.add(start, ahead)
                            start = ahead
                        if careful is None:
                            careful = self._pipeline(self.model_name, on_status)
                    expected = start
                with self.wait_for_turn():
                    if self.cancelled():
                        break
                    if self._left(start, start + window):
                        continue
                    end = min(gap_end, start + window)
                    audio = reader.read(start, end)[0]
                    if end < gap_end and len(audio) >= (end - start - 0.1) * self.RATE:
                        audio = audio[:quiet_cut(audio, self.RATE, min(8.0, (end - start) / 3))]
                        end = start + len(audio) / self.RATE
                    cues: List[Cue] = []
                    if len(audio) > self.RATE // 4:
                        language = self._listen_for_language(quick, audio) if self.drafts else self.language
                        cues, end = self._window(careful, audio, start, end, language)
                        if self.cancelled():
                            break
                if cues:
                    everything += cues
                    on_cues(cues)
                done.add(start, end)
                planned.add(start, end)
                expected = end
                window = min(window * 2, self.LARGE_WINDOW if self.drafts else self.MAX_WINDOW)
                on_status(f"Transcribing {min(99, int(done.fraction * 100))}%")
            return drop_repeats(sorted(everything, key=lambda c: c["start"]))
        finally:
            reader.close()

    def _draft_from(self, quick, reader, start: float, gap_end: float, on_cues):
        """A quick version of what comes next: a short piece at once, then a longer one."""
        language = None
        for end in (start + self.FIRST_WINDOW, start + self.DRAFT_AHEAD):
            end = min(end, gap_end)
            if end - start < 1 or self.cancelled():
                break
            audio = reader.read(start, end)[0]
            language = self._listen_for_language(quick, audio) or language
            self._draft(quick, audio, start, end, language, on_cues)
            start = end

    def _draft(self, quick, audio, start: float, end: float, language: Optional[str], on_cues):
        cues, _ = self._window(quick, audio, start, end, language)
        if cues and not self.cancelled():
            on_cues([dict(c, draft=True) for c in cues])

    def _listen_for_language(self, quick, audio) -> Optional[str]:
        """What this stretch is spoken in; when it is hard to tell, what the film mostly is."""
        language, sure, _ = quick.model.detect_language(audio[:30 * self.RATE], vad_filter=True)
        if sure > 0.8:
            self._votes[language] = self._votes.get(language, 0) + 1
            return language
        if self._votes:
            return max(self._votes, key=self._votes.get)
        return language if sure > 0.5 else None

    def _left(self, start: float, end: float) -> bool:
        """Has the viewer gone to a part this window has nothing to do with?"""
        at = self.playhead()
        return at > end + 5 or at < start - 90

    def _window(self, pipeline, audio, offset: float, end: float, language: Optional[str]) -> Tuple[List[Cue], float]:
        """The cues, and how far they reach: less than `end` if the viewer left meanwhile."""
        task = "translate" if self.translate and language != "en" else "transcribe"
        large = self.drafts and pipeline.model is _whisper.get(self.model_name)
        segments, info = pipeline.transcribe(
            audio, task=task, language=language, beam_size=1, batch_size=2 if large else 8,
            word_timestamps=True, vad_filter=True)
        self.heard = info.language
        words, reached, stay = [], end, not self._left(offset, end)
        for s in segments:
            if self.cancelled():
                return [], end
            if stay and self._left(offset, end):
                reached = offset + s.start
                break
            if s.compression_ratio > 2.6 or (s.no_speech_prob > 0.7 and s.avg_logprob < -1.0):
                continue
            for i, w in enumerate(s.words or []):
                token = w.word.strip()
                if token:
                    # Whisper gives "pro" + "-zac": only a leading space means a new word.
                    words.append({"word": token, "glued": i > 0 and not w.word.startswith(" "),
                                  "start": offset + w.start, "end": min(end, offset + w.end)})
        if not self.drafts and self.language is None and len(words) >= 8:
            self._settle_language(info)
        words.sort(key=lambda w: w["start"])
        return drop_repeats(build_subtitle_cues(words)), reached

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

    def abandon(self):
        self.pool.shutdown(wait=False, cancel_futures=True)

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

TRANSLATORS = {"local": "On this computer (understands the conversation)", "google": "Google Translate (quick, online)"}


class SubtitleWorker(QThread):
    """Gets subtitles for one video in one language by the cheapest good route available."""

    status_updated = pyqtSignal(str)
    cues_ready = pyqtSignal(list)
    done = pyqtSignal(list, str)        # cues, error message

    def __init__(self, video_path: str, target_lang: str = "en", playhead_ms: int = 0,
                 model_name: str = "turbo", reuse_existing: bool = True, translator: str = "local"):
        super().__init__()
        self.video_path = video_path
        self.target_lang = target_lang
        self.model_name = model_name
        self.reuse_existing = reuse_existing
        self.translator = translator if translate.HAS_ENGINE else "google"
        self._playhead = playhead_ms / 1000.0
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def set_playhead(self, ms: int):
        self._playhead = ms / 1000.0

    def _cancelled(self) -> bool:
        return self._cancel

    @property
    def speech_quality(self) -> int:
        return 2 if self.model_name == "turbo" else 1

    @property
    def quality(self) -> int:
        """How good subtitles made with these settings are; better ones replace saved ones."""
        return self.speech_quality + (4 if self.translator == "local" else 0)

    TRANSLATION_LEAD = 20.0     # seconds of film that pass before the first proper lines are translated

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
        except Cancelled:
            pass
        except Exception as e:
            if not self._cancel:
                traceback.print_exc()
                self.done.emit([], str(e) or type(e).__name__)

    def _produce(self) -> List[Cue]:
        lang = self.target_lang
        if self.reuse_existing:
            cached = load_cached_subtitles(self.video_path, lang,
                                           self.speech_quality if lang == "original" else self.quality)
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

    def _make_translator(self, on_cues: Callable[[List[Cue]], None]):
        if self.translator == "google":
            if not HAS_TRANSLATOR:
                raise RuntimeError("requests is not installed")
            return Translator(self.target_lang, self._cancelled, on_cues)
        if not translate.is_ready():
            translate.download_model(
                lambda f: self.status_updated.emit(f"Downloading the translation model (only once) {int(f * 100)}%"),
                self._cancelled)
        return translate.DialogueTranslator(
            language_pair(self.target_lang), lambda: int(self._playhead * 1000), self._cancelled, on_cues)

    def _from_existing_text(self, sources: List[SubtitleSource]) -> List[Cue]:
        """Translate text we already have, which saves listening to the whole film."""
        source, text = load_best(sources)
        spoken = source.lang if source else ""
        if not text:
            text = load_cached_subtitles(self.video_path, "original", self.speech_quality)
        if not text or self._cancel:
            return []
        spoken = spoken or guess_language(" ".join(c["text"] for c in text[:400])) or "en"
        name = lang_name(self.target_lang)
        done = 0

        def on_cues(cues):
            nonlocal done
            done += len(cues)
            self._emit_cues(cues)
            self.status_updated.emit(f"Translating to {name} {min(99, done * 100 // len(text))}%")

        self.status_updated.emit(f"Translating to {name} 0%")
        translator = self._make_translator(on_cues)
        if self.translator == "google":
            at = bisect_left([c["start"] for c in text], int(self._playhead * 1000) - 5000)
            for part in (text[at:at + 8], text[at + 8:], text[:at]):    # a small batch first, for a quick line
                translator.submit(part)
        else:
            translator.submit(text, language_pair(spoken))
        cues = translator.finish()
        if not self._cancel:
            # Written subtitles beat any recognised speech, whichever speech model is chosen.
            save_cached_subtitles(self.video_path, cues, self.target_lang, self.quality + (0 if source is None else 1))
        return cues

    def _from_audio(self) -> List[Cue]:
        if not HAS_WHISPER:
            raise RuntimeError("faster-whisper is not installed")
        lang = self.target_lang
        # Only the small speech model can translate to English by itself, and only roughly.
        by_whisper = lang == "en" and self.translator == "google" and self.model_name == "base"
        translator = None
        understood: List[Cue] = []          # lines spoken in the wanted language already
        # Side by side, the speech and the translation model slow each other to a crawl, so they take turns.
        turns = lambda: translator.turn_for_others() if hasattr(translator, "turn_for_others") else nullcontext()
        local = self.translator == "local" and lang != "original"
        transcriber = Transcriber(self.video_path, translate=by_whisper, model_name=self.model_name,
                                  playhead=lambda: self._playhead, cancelled=self._cancelled,
                                  lead=self.TRANSLATION_LEAD if local else 8.0, wait_for_turn=turns)

        def on_cues(cues: List[Cue]):
            nonlocal translator
            draft = bool(cues[0].get("draft"))
            if lang == "original" or by_whisper or same_language(transcriber.heard, lang):
                if not draft:
                    understood.extend(cues)
                self._emit_cues(cues)
                return
            if draft:
                if self.translator == "google":
                    return
                # Only what will be on screen before the proper lines are ready is worth translating twice.
                now = self._playhead * 1000
                cues = [c for c in cues if c["end"] > now and c["start"] < now + (self.TRANSLATION_LEAD + 6) * 1000]
                if not cues:
                    return
            if translator is None:
                translator = self._make_translator(self._emit_cues)
            if self.translator == "google":
                translator.submit(cues)
            else:
                translator.submit(cues, language_pair(transcriber.heard))

        try:
            cues = transcriber.run(on_cues, self.status_updated.emit)
        except BaseException:
            if translator:
                translator.abandon()
            raise
        if self._cancel:
            if translator:
                translator.abandon()
            return []
        if not by_whisper:
            save_cached_subtitles(self.video_path, cues, "original", self.speech_quality)
        if translator:
            self.status_updated.emit(f"Finishing the {lang_name(lang)} translation...")
            cues = sorted(understood + translator.finish(), key=lambda c: c["start"])
        if not self._cancel and lang != "original":
            save_cached_subtitles(self.video_path, cues, lang, self.quality)
        return cues
