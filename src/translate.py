"""Translating dialogue with a language model that runs on this computer.

Unlike a web translator fed one line at a time, the model sees whole
exchanges: a sentence spread over several subtitles is translated as one
sentence, and what was said just before decides things like "tu" or "vous".
Nothing leaves the computer.
"""
import re
import threading
import time
from bisect import bisect_left
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from src import llm
from src.downloads import fetch
from src.store import cache_dir, log

HAS_ENGINE = llm.SUPPORTED

Cue = Dict[str, Any]
Exchange = Tuple[List[str], List[str]]      # what was said, and how it was translated

MODEL_FILE = "translategemma-4b-it.Q4_K_M.gguf"
MODEL_URL = f"https://huggingface.co/mradermacher/translategemma-4b-it-GGUF/resolve/main/{MODEL_FILE}"
MODEL_SIZE = 2489909760
MODEL_SHA256 = "81200d03e843d2ec1ece6eeafe7d13cb6e5211e1fcd336ade55790b683a08330"

_NUMBERED = re.compile(r"^\s*(\d+)\s*[.)]\s*(.*)$")


def model_path():
    return cache_dir("models") / MODEL_FILE


def is_ready() -> bool:
    path = model_path()
    return HAS_ENGINE and path.exists() and path.stat().st_size == MODEL_SIZE and llm.program() is not None


def download_model(on_progress: Callable[[float], None], cancelled: Callable[[], bool]):
    llm.install(lambda f: on_progress(f * 0.01), cancelled)
    fetch(MODEL_URL, model_path(), MODEL_SIZE, MODEL_SHA256, lambda f: on_progress(0.01 + f * 0.99), cancelled)


class Engine:
    """TranslateGemma, asked to work as a subtitler."""

    _shared: Optional["Engine"] = None

    def __init__(self, server: Any):
        self.server = server

    @classmethod
    def shared(cls) -> "Engine":
        if cls._shared is None:
            cls._shared = cls(llm.Server(model_path()))
        return cls._shared

    @staticmethod
    def _request(lines: List[str], source: Tuple[str, str], target: Tuple[str, str]) -> str:
        # Asked like a subtitler, the model writes the way people talk. The wording it was trained
        # with gives stiff, literal lines and strangers' politeness between mother and child.
        return (f"Translate these consecutive film subtitles from {source[1]} into natural spoken {target[1]}, as a "
                "professional subtitler would. Keep each line short and idiomatic. Use the familiar form of address "
                "between family, friends and children, the polite one between strangers, and stay consistent. Never "
                "put alternatives in brackets. Answer with the same numbered lines and nothing else.\n\n"
                + "\n".join(f"{i}. {line}" for i, line in enumerate(lines, 1)))

    def translate(self, lines: List[str], source: Tuple[str, str], target: Tuple[str, str],
                  before: Optional[Exchange] = None,
                  cancelled: Callable[[], bool] = lambda: False) -> Iterator[Tuple[int, str]]:
        """Yields (line index, translation) as soon as each line is written."""
        prompt = ""
        for said, answer in ([before] if before else []) + [(lines, None)]:
            prompt += f"<start_of_turn>user\n{self._request(said, source, target)}<end_of_turn>\n<start_of_turn>model\n"
            if answer is not None:
                prompt += "\n".join(f"{i}. {t}" for i, t in enumerate(answer, 1)) + "<end_of_turn>\n"
        room = 60 + 4 * sum(len(line) // 3 + 6 for line in lines)
        text = ""
        for part in self.server.complete(prompt, min(room, 1400), ["<end_of_turn>"], cancelled):
            text += part
            while "\n" in text:
                line, text = text.split("\n", 1)
                yield from self._numbered(line, len(lines))
        yield from self._numbered(text, len(lines))

    @staticmethod
    def _numbered(line: str, count: int) -> Iterator[Tuple[int, str]]:
        m = _NUMBERED.match(line)
        if m and 1 <= int(m[1]) <= count and m[2].strip():
            yield int(m[1]) - 1, m[2].strip()


class DialogueTranslator:
    """Translates cues on a background thread, always the ones the viewer reaches next."""

    FIRST_BATCH = 4         # little to read before the first line appears
    BATCH = 14
    CONTEXT = 8
    NEAR_MS = 90000         # lines this close to the viewer go before any more listening
    BREAK_MS = 20000        # after a silence this long, earlier dialogue no longer matters

    def __init__(self, target: Tuple[str, str], playhead_ms: Callable[[], int], cancelled: Callable[[], bool],
                 on_cues: Callable[[List[Cue]], None], engine: Callable[[], Any] = Engine.shared):
        self.target, self.playhead_ms, self.cancelled, self.on_cues = target, playhead_ms, cancelled, on_cues
        self.engine = engine
        self.waiting: List[Cue] = []
        self.results: List[Cue] = []
        self.source: Tuple[str, str] = ("en", "English")
        self.untranslated = 0
        self.error: Optional[Exception] = None
        self._said: Dict[int, Tuple[str, str]] = {}     # start -> (original, translation)
        self._changed = threading.Condition()
        self._closed = False
        self._turn = threading.Lock()
        self._busy = False
        self._thread = threading.Thread(target=self._run, name="translate", daemon=True)
        self._thread.start()

    def submit(self, cues: List[Cue], source: Optional[Tuple[str, str]] = None):
        with self._changed:
            if source:
                self.source = source
            if any(not c.get("draft") for c in cues):       # the proper lines have arrived
                self.waiting = [c for c in self.waiting if not c.get("draft")]
            self.waiting = sorted(self.waiting + cues, key=lambda c: c["start"])
            self._changed.notify_all()

    def finish(self) -> List[Cue]:
        """Wait for everything submitted. Raises if the model could not be used at all."""
        with self._changed:
            self._closed = True
            self._changed.notify_all()
        self._thread.join()
        if self.error:
            raise RuntimeError(f"Translation failed ({self.error})")
        return sorted(self.results, key=lambda c: c["start"])

    def abandon(self):
        with self._changed:
            self._closed = True
            self.waiting.clear()
            self._changed.notify_all()

    def _near(self) -> bool:
        at = self.playhead_ms()
        return self._busy or any(at - 4000 <= c["start"] < at + self.NEAR_MS for c in list(self.waiting))

    @contextmanager
    def turn_for_others(self):
        """Holds the computer for the speech model, once nothing needs translating soon."""
        while self._near() and self._thread.is_alive() and not self.cancelled():
            time.sleep(0.05)
        with self._turn:
            yield

    def _viewer_left(self, batch: List[Cue]) -> bool:
        at = self.playhead_ms()
        return not batch[0]["start"] - self.NEAR_MS < at < batch[-1]["end"] + 5000 and self._near_waiting(at)

    def _near_waiting(self, at: int) -> bool:
        return any(at - 4000 <= c["start"] < at + 20000 for c in list(self.waiting))

    # ---- background thread ----
    def _next_batch(self) -> List[Cue]:
        """Lines from the viewer's position on, or from the start once those are done."""
        with self._changed:
            while not self.waiting and not self._closed:
                self._changed.wait(0.5)
                if self.cancelled():
                    return []
            if not self.waiting:
                return []
            starts = [c["start"] for c in self.waiting]
            at = bisect_left(starts, self.playhead_ms() - 4000)
            if at == len(starts):
                at = 0
            urgent = starts[at] - self.playhead_ms() < 15000
            self._busy = starts[at] - self.playhead_ms() < self.NEAR_MS
            batch = self.waiting[at:at + (self.FIRST_BATCH if urgent else self.BATCH)]
            for i, (a, b) in enumerate(zip(batch, batch[1:]), 1):
                if b["start"] - a["end"] > self.BREAK_MS:
                    batch = batch[:i]
                    break
            # Don't stop in the middle of a sentence if its end is already known.
            end = at + len(batch)
            while end < len(self.waiting) and len(batch) < self.BATCH + 4 and \
                    not batch[-1]["text"].rstrip().endswith((".", "!", "?", "…", "。", "！", "？", '"', "♪")):
                batch.append(self.waiting[end])
                end += 1
            del self.waiting[at:end]
            return batch

    def _before(self, batch: List[Cue]) -> Optional[Exchange]:
        starts = sorted(s for s in self._said if batch[0]["start"] - 60000 < s < batch[0]["start"])[-self.CONTEXT:]
        if not starts or batch[0]["start"] - starts[-1] > self.BREAK_MS:
            return None
        return [self._said[s][0] for s in starts], [self._said[s][1] for s in starts]

    def _run(self):
        try:
            engine = self.engine()
            while not self.cancelled():
                batch = self._next_batch()
                if not batch:
                    break
                with self._turn:
                    self._translate(engine, batch)
                self._busy = False
        except Exception as e:
            log(f"translation stopped: {e!r}")
            self.error = e

    def _translate(self, engine, batch: List[Cue]):
        left = dict(enumerate(batch))
        for attempt in range(2):
            todo = list(left.items())
            lines = [" ".join(c["text"].split()) for _, c in todo]
            begun_near = not self._viewer_left(batch)
            gone = lambda: self.cancelled() or (begun_near and self._viewer_left(batch))
            for i, text in engine.translate(lines, self.source, self.target, self._before(batch), gone):
                key, cue = todo[i]
                if left.pop(key, None) is None:
                    continue
                if not cue.get("draft"):
                    self._said[cue["start"]] = (lines[i], text)
                self._deliver(cue, text)
            if not left or self.cancelled():
                return
            if gone():
                self.submit(list(left.values()))        # later; something else is on screen now
                return
        for cue in left.values():           # rather the original than a hole in the conversation
            self.untranslated += 1
            self._deliver(cue, cue["text"])

    def _deliver(self, cue: Cue, text: str):
        done = dict(cue, text=text)
        if not cue.get("draft"):
            self.results.append(done)
        self.on_cues([done])
