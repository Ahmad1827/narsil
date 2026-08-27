import sys
import os
import re
import json
import struct
import hashlib
import subprocess
import traceback
import time
from urllib.parse import unquote
from pathlib import Path
from typing import List, Dict, Any, Tuple
from enum import Enum, auto
from PyQt6.QtCore import (
    Qt, QUrl, QTimer, pyqtSignal, QPoint, QRect, QObject, QEvent,
    QPropertyAnimation, QEasingCurve, QThread, QSettings
)
from PyQt6.QtGui import (
    QColor, QKeySequence, QShortcut, QMouseEvent, QDragEnterEvent,
    QDropEvent, QPainter, QLinearGradient, QPen, QCursor, QGuiApplication,
    QPainterPath, QFont, QBitmap, QAction, QActionGroup
)
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QFileDialog, QMessageBox, QMenu,
    QGraphicsOpacityEffect
)
from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
from PyQt6.QtMultimediaWidgets import QVideoWidget

from src.models import VideoClip
from src.engine import VideoEngine

try:
    from faster_whisper import WhisperModel
    HAS_WHISPER = True
except ImportError:
    HAS_WHISPER = False

try:
    from deep_translator import GoogleTranslator
    HAS_TRANSLATOR = True
except ImportError:
    HAS_TRANSLATOR = False


LANG_DISPLAY_NAMES = {"en": "English", "ro": "Romanian", "original": "Original Language"}


def resolve_video_path(path_str: str) -> str:
    if not path_str:
        return ""
    path_str = unquote(path_str.strip().strip("'\""))
    if path_str.startswith("file://localhost/"):
        path_str = path_str[16:]
    elif path_str.startswith("file:///"):
        path_str = path_str[8:]
    elif path_str.startswith("file://"):
        path_str = path_str[7:]

    if path_str.startswith('/') and len(path_str) >= 3 and path_str[2] == ':':
        path_str = path_str[1:]

    if sys.platform != "win32":
        match = re.match(r'^([a-zA-Z]):[\\/](.*)', path_str)
        if match:
            drive = match.group(1).lower()
            rest = match.group(2).replace('\\', '/')
            return f"/mnt/{drive}/{rest}"
        else:
            path_str = path_str.replace('\\', '/')
    else:
        path_str = path_str.replace('/', '\\')

    return path_str


def get_subtitle_cache_path(video_path: str, target_lang: str = "original") -> Path:
    cache_dir = Path.home() / ".cache" / "narsil_subs"
    cache_dir.mkdir(parents=True, exist_ok=True)
    norm_path = os.path.abspath(video_path).lower()
    h = hashlib.sha256(norm_path.encode('utf-8')).hexdigest()
    return cache_dir / f"{h}_{target_lang}.json"


def load_cached_subtitles(video_path: str, target_lang: str = "original") -> List[Dict[str, Any]]:
    cp = get_subtitle_cache_path(video_path, target_lang)
    if cp.exists():
        try:
            with open(cp, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            pass
    return []


def save_cached_subtitles(video_path: str, subs: List[Dict[str, Any]], target_lang: str = "original"):
    cp = get_subtitle_cache_path(video_path, target_lang)
    try:
        with open(cp, 'w', encoding='utf-8') as f:
            json.dump(subs, f, ensure_ascii=False)
    except Exception:
        pass


def parse_srt_time(time_str: str) -> int:
    time_str = time_str.strip().replace(',', '.')
    parts = time_str.split(':')
    if len(parts) == 3:
        h = int(parts[0])
        m = int(parts[1])
        s = float(parts[2])
        return int((h * 3600 + m * 60 + s) * 1000)
    return 0


def parse_subtitle_file(file_path: str) -> List[Dict[str, Any]]:
    path = Path(file_path)
    if not path.exists():
        return []

    if path.suffix.lower() == '.json':
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
                if isinstance(data, list):
                    return data
        except Exception:
            return []

    subs = []
    try:
        with open(path, 'r', encoding='utf-8', errors='ignore') as f:
            content = f.read()

        blocks = re.split(r'\n\s*\n', content.strip())
        for block in blocks:
            lines = [line.strip() for line in block.splitlines() if line.strip()]
            if not lines:
                continue
            time_line_idx = -1
            for i, line in enumerate(lines):
                if '-->' in line:
                    time_line_idx = i
                    break
            if time_line_idx != -1:
                time_parts = lines[time_line_idx].split('-->')
                if len(time_parts) == 2:
                    start_ms = parse_srt_time(time_parts[0])
                    end_ms = parse_srt_time(time_parts[1].split()[0])
                    text = " ".join(lines[time_line_idx + 1:])
                    text = re.sub(r'<[^>]+>', '', text).strip()
                    if text:
                        subs.append({"start": start_ms, "end": end_ms, "text": text})
    except Exception:
        pass

    return subs


def parse_mp4_duration_ms(filepath: str) -> int:
    try:
        with open(filepath, 'rb') as f:
            while True:
                header = f.read(8)
                if len(header) < 8:
                    break
                size, name = struct.unpack('>I4s', header)
                if size == 1:
                    size_data = f.read(8)
                    size = struct.unpack('>Q', size_data)[0]
                    box_data_size = size - 16
                elif size == 0:
                    break
                else:
                    box_data_size = size - 8

                if name == b'moov':
                    moov_data = f.read(box_data_size)
                    pos = 0
                    while pos + 8 <= len(moov_data):
                        csize, cname = struct.unpack('>I4s', moov_data[pos:pos+8])
                        if csize == 0:
                            csize = len(moov_data) - pos
                        if cname == b'mvhd':
                            mvhd_payload = moov_data[pos+8:pos+csize]
                            version = mvhd_payload[0]
                            if version == 0 and len(mvhd_payload) >= 20:
                                timescale, duration = struct.unpack('>II', mvhd_payload[12:20])
                            elif version == 1 and len(mvhd_payload) >= 32:
                                timescale, duration = struct.unpack('>IQ', mvhd_payload[20:32])
                            else:
                                break
                            if timescale > 0:
                                return int((duration / timescale) * 1000)
                            break
                        pos += csize if csize > 0 else 8
                    break
                else:
                    if box_data_size > 0:
                        f.seek(box_data_size, 1)
                    else:
                        break
    except Exception:
        pass
    return 0


def probe_duration_ms(path_str: str) -> int:
    if not path_str or not os.path.exists(path_str):
        return 0

    if path_str.lower().endswith(('.mp4', '.mov', '.m4v')):
        dur = parse_mp4_duration_ms(path_str)
        if dur > 0:
            return dur

    creation_flags = 0x08000000 if sys.platform == "win32" else 0

    try:
        cmd = [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", path_str
        ]
        res = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, timeout=3, creationflags=creation_flags
        )
        if res.returncode == 0 and res.stdout.strip():
            val = float(res.stdout.strip())
            return int(val * 1000)
    except Exception:
        pass

    try:
        cmd = ["ffmpeg", "-i", path_str]
        res = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, timeout=3, creationflags=creation_flags
        )
        output = (res.stderr or "") + (res.stdout or "")
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", output)
        if m:
            hours = int(m.group(1))
            mins = int(m.group(2))
            secs = float(m.group(3))
            return int((hours * 3600 + mins * 60 + secs) * 1000)
    except Exception:
        pass

    return 0


SENTENCE_END_CHARS = ('.', '!', '?', '…', '。', '！', '？')
CUE_MAX_CHARS = 84        # ~2 subtitle lines at ~42 chars/line (broadcast norm)
CUE_SOFT_MIN_CHARS = 24   # don't cut a cue right after it starts on weak punctuation
CUE_MAX_DURATION_MS = 6000
CUE_MIN_DURATION_MS = 1000
CUE_MAX_GAP_MS = 700      # a pause this long on its own starts a new cue


def build_subtitle_cues(words: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Re-chunk word-level timestamps into short, well-timed subtitle cues.

    Whisper's raw segments can span many seconds of continuous speech, which
    both dumps too much text on screen at once and shows text before it is
    actually said. This rebuilds cues word-by-word so each cue's start/end
    come from the words it actually contains, following modern subtitle
    conventions (short lines, ~1-6s on screen, cut on pauses/punctuation).
    """
    cues: List[Dict[str, Any]] = []
    if not words:
        return cues

    current: List[Dict[str, Any]] = []
    cue_start = None
    prev_end = None

    def flush():
        nonlocal current, cue_start
        if not current:
            return
        text = " ".join(w["word"] for w in current).strip()
        text = re.sub(r'\s+([,.!?;:…])', r'\1', text)
        text = re.sub(r'\s{2,}', ' ', text).strip()
        start_ms = int(cue_start * 1000)
        end_ms = int(current[-1]["end"] * 1000)
        if end_ms - start_ms < CUE_MIN_DURATION_MS:
            end_ms = start_ms + CUE_MIN_DURATION_MS
        if text:
            cues.append({"start": start_ms, "end": end_ms, "text": text})
        current = []
        cue_start = None

    for w in words:
        gap_ms = (w["start"] - prev_end) * 1000 if prev_end is not None else 0
        if current and gap_ms > CUE_MAX_GAP_MS:
            flush()

        if cue_start is None:
            cue_start = w["start"]
        current.append(w)
        prev_end = w["end"]

        text_so_far = " ".join(x["word"] for x in current)
        duration_ms = (w["end"] - cue_start) * 1000
        ends_sentence = text_so_far.rstrip().endswith(SENTENCE_END_CHARS)

        if len(text_so_far) >= CUE_MAX_CHARS or duration_ms >= CUE_MAX_DURATION_MS:
            flush()
        elif ends_sentence and len(text_so_far) >= CUE_SOFT_MIN_CHARS:
            flush()

    flush()

    for i in range(len(cues) - 1):
        if cues[i]["end"] > cues[i + 1]["start"]:
            cues[i]["end"] = cues[i + 1]["start"]

    return cues


def make_blank_cursor() -> QCursor:
    bm = QBitmap(16, 16)
    bm.clear()
    return QCursor(bm, bm)


class SubtitleWorker(QThread):
    status_updated = pyqtSignal(str, str)
    segment_ready = pyqtSignal(str, dict, str)
    finished = pyqtSignal(str, list, str, str)

    def __init__(self, video_path: str, target_lang: str = "ro"):
        super().__init__()
        self.video_path = video_path
        self.target_lang = target_lang

    def _safe_translate_batch(self, texts: List[str], translator) -> List[str]:
        if not texts or not translator:
            return texts
        joined = "\n__DELIM__\n".join(texts)
        try:
            translated_joined = translator.translate(joined)
            if translated_joined and "Error 500" not in translated_joined and "That's an error" not in translated_joined:
                parts = [p.strip() for p in translated_joined.split("__DELIM__")]
                if len(parts) == len(texts):
                    return parts
        except Exception:
            pass

        out = []
        for t in texts:
            try:
                res = translator.translate(t)
                if res and "Error 500" not in res and "That's an error" not in res:
                    out.append(res.strip())
                else:
                    out.append(t)
                time.sleep(0.08)
            except Exception:
                out.append(t)
        return out

    def run(self):
        if not HAS_WHISPER:
            self.finished.emit(self.video_path, [], "faster-whisper is not installed.", self.target_lang)
            return

        try:
            self.status_updated.emit(self.video_path, "Loading AI model...")
            model = WhisperModel("base", device="cpu", compute_type="int8")

            task_mode = "translate" if self.target_lang == "en" else "transcribe"
            self.status_updated.emit(self.video_path, "Processing speech...")
            segments_gen, info = model.transcribe(
                self.video_path, beam_size=1, vad_filter=True,
                task=task_mode, word_timestamps=True
            )

            words: List[Dict[str, Any]] = []
            total_duration = info.duration if info and info.duration else 1.0

            for s in segments_gen:
                seg_words = getattr(s, "words", None)
                if seg_words:
                    for w in seg_words:
                        token = (w.word or "").strip()
                        if token:
                            words.append({"word": token, "start": w.start, "end": w.end})
                else:
                    token = s.text.strip()
                    if token:
                        words.append({"word": token, "start": s.start, "end": s.end})
                pct = min(85, int((s.end / total_duration) * 85))
                self.status_updated.emit(self.video_path, f"Speech recognition ({pct}%)...")

            raw_segments = build_subtitle_cues(words)

            results = []
            if self.target_lang == "ro" and HAS_TRANSLATOR and raw_segments:
                self.status_updated.emit(self.video_path, "Translating to Romanian...")
                try:
                    translator = GoogleTranslator(source='auto', target='ro')
                except Exception:
                    translator = None

                batch_size = 15
                for i in range(0, len(raw_segments), batch_size):
                    chunk = raw_segments[i:i + batch_size]
                    texts = [c["text"] for c in chunk]
                    translated_texts = self._safe_translate_batch(texts, translator)

                    for j, item in enumerate(chunk):
                        trans_text = translated_texts[j] if j < len(translated_texts) else item["text"]
                        seg_item = {
                            "start": item["start"],
                            "end": item["end"],
                            "text": trans_text
                        }
                        results.append(seg_item)
                        self.segment_ready.emit(self.video_path, seg_item, self.target_lang)

                    pct = 85 + int(((i + len(chunk)) / len(raw_segments)) * 14)
                    self.status_updated.emit(self.video_path, f"Translating ({min(99, pct)}%)...")
                    time.sleep(0.15)
            else:
                for item in raw_segments:
                    results.append(item)
                    self.segment_ready.emit(self.video_path, item, self.target_lang)

            save_cached_subtitles(self.video_path, results, self.target_lang)
            self.finished.emit(self.video_path, results, "", self.target_lang)
        except Exception as e:
            traceback.print_exc()
            self.finished.emit(self.video_path, [], str(e), self.target_lang)


class Edge(Enum):
    NONE = auto()
    LEFT = auto()
    RIGHT = auto()
    TOP = auto()
    BOTTOM = auto()
    TOP_LEFT = auto()
    TOP_RIGHT = auto()
    BOTTOM_LEFT = auto()
    BOTTOM_RIGHT = auto()


class OverlayWindow(QWidget):
    def __init__(self, parent=None):
        super().__init__(
            parent,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)


class SubtitleOverlay(OverlayWindow):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.label = QLabel(self)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setWordWrap(True)
        self.label.setStyleSheet("""
            QLabel {
                background-color: rgba(4, 15, 30, 0.90);
                color: #ffffff;
                border: 1px solid #1b4965;
                border-radius: 4px;
                padding: 6px 14px;
                font-family: 'Segoe UI', 'Arial', sans-serif;
                font-size: 15px;
                font-weight: bold;
                letter-spacing: 0.5px;
            }
        """)
        self.layout.addWidget(self.label)
        self.current_text = ""
        self.enabled = True
        self.allowed = True
        self.hide()

    def set_text(self, text: str):
        if not self.enabled or not self.allowed:
            if self.isVisible():
                self.hide()
            return

        text = text.strip()
        if "Error 500" in text or "That's an error" in text:
            text = ""

        if text == self.current_text and self.isVisible():
            return

        self.current_text = text
        if text:
            self.label.setText(text)
            self.adjustSize()
            self.show()
        else:
            self.hide()


class CustomTitleBar(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.parent_window = parent
        self.drag_start_pos = QPoint()
        self.setFixedHeight(34)
        
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 0, 8, 0)
        layout.setSpacing(6)

        self.title_label = QLabel("🏛  NARSIL")
        self.title_label.setStyleSheet("""
            background-color: transparent;
            color: #72efdd;
            font-family: 'Consolas', 'Courier New', monospace;
            font-size: 11px;
            font-weight: bold;
            letter-spacing: 2px;
            border: none;
        """)
        layout.addWidget(self.title_label)

        layout.addStretch()

        btn_style = """
            QPushButton {
                background-color: #0b223d;
                color: #72efdd;
                border: 1px solid #1b4965;
                border-radius: 2px;
                font-family: 'Consolas', monospace;
                font-size: 10px;
                font-weight: bold;
                width: 24px;
                height: 18px;
            }
            QPushButton:hover {
                background-color: #144272;
                border: 1px solid #64dfdf;
                color: #ffffff;
            }
        """

        self.btn_min = QPushButton("—")
        self.btn_min.setStyleSheet(btn_style)
        self.btn_min.clicked.connect(self.parent_window.showMinimized)
        layout.addWidget(self.btn_min)

        self.btn_max = QPushButton("◻")
        self.btn_max.setStyleSheet(btn_style)
        self.btn_max.clicked.connect(self.parent_window.toggle_maximize)
        layout.addWidget(self.btn_max)

        self.btn_close = QPushButton("✕")
        self.btn_close.setStyleSheet(btn_style + """
            QPushButton:hover {
                background-color: #9d0208;
                border: 1px solid #d90429;
                color: #ffffff;
            }
        """)
        self.btn_close.clicked.connect(self.parent_window.close)
        layout.addWidget(self.btn_close)

    def paintEvent(self, event):
        painter = QPainter(self)
        grad = QLinearGradient(0, 0, self.width(), self.height())
        grad.setColorAt(0.0, QColor("#06162a"))
        grad.setColorAt(0.5, QColor("#0a223f"))
        grad.setColorAt(1.0, QColor("#113359"))
        painter.fillRect(self.rect(), grad)

        painter.setPen(QPen(QColor("#1b4965"), 1))
        painter.drawLine(0, self.height() - 1, self.width(), self.height() - 1)

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton and not self.parent_window.isFullScreen():
            self.drag_start_pos = event.globalPosition().toPoint() - self.parent_window.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent):
        if event.buttons() == Qt.MouseButton.LeftButton and not self.parent_window.isFullScreen():
            if self.parent_window.is_maximized_workarea:
                self.parent_window.toggle_maximize()
            self.parent_window.move(event.globalPosition().toPoint() - self.drag_start_pos)
            event.accept()

    def mouseDoubleClickEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            self.parent_window.toggle_maximize()
            event.accept()


class GreekTimelineWidget(OverlayWindow):
    seek_requested = pyqtSignal(int)

    def __init__(self, bounds_provider, parent=None):
        super().__init__(parent)
        self.bounds_provider = bounds_provider

        self.position_ms = 0
        self.duration_ms = 0
        self.cut_in_ms = 0
        self.cut_out_ms = 0
        self.is_seeking = False
        self.is_dragging_box = False
        self.drag_offset = QPoint()
        self.custom_moved = False
        self.custom_offset = QPoint(0, 0)
        self.setMouseTracking(True)
        self.setFixedHeight(38)
        self.setFixedWidth(420)

    def set_position(self, pos: int):
        self.position_ms = pos
        self.update()

    def set_duration(self, dur: int):
        self.duration_ms = dur
        self.update()

    def set_cuts(self, cut_in: int, cut_out: int):
        self.cut_in_ms = cut_in
        self.cut_out_ms = cut_out
        self.update()

    def _format_time(self, ms: int) -> str:
        s = max(0, ms // 1000)
        m = s // 60
        h = m // 60
        if h > 0:
            return f"{h:02}:{m % 60:02}:{s % 60:02}"
        return f"{m:02}:{s % 60:02}"

    def mousePressEvent(self, event: QMouseEvent):
        pad = 56
        x = int(event.position().x())
        if event.button() == Qt.MouseButton.LeftButton:
            if pad <= x <= self.width() - pad and self.duration_ms > 0:
                self.is_seeking = True
                self._seek_from_pos(x)
            else:
                self.is_dragging_box = True
                self.drag_offset = event.position().toPoint()
            event.accept()
        elif event.button() == Qt.MouseButton.RightButton:
            self.is_dragging_box = True
            self.drag_offset = event.position().toPoint()
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent):
        if self.is_seeking and self.duration_ms > 0:
            self._seek_from_pos(int(event.position().x()))
            event.accept()
        elif self.is_dragging_box:
            self.custom_moved = True
            bounds = self.bounds_provider()
            g_pos = event.globalPosition().toPoint()
            target_pos = g_pos - self.drag_offset
            max_x = bounds.left() + max(0, bounds.width() - self.width())
            max_y = bounds.top() + max(0, bounds.height() - self.height())
            nx = max(bounds.left(), min(max_x, target_pos.x()))
            ny = max(bounds.top(), min(max_y, target_pos.y()))
            self.move(nx, ny)
            self.custom_offset = QPoint(nx - bounds.left(), ny - bounds.top())
            event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent):
        self.is_seeking = False
        self.is_dragging_box = False
        event.accept()

    def _seek_from_pos(self, x: int):
        pad = 56
        track_w = self.width() - (2 * pad)
        if track_w <= 0:
            return
        rel_x = max(0, min(x - pad, track_w))
        ratio = rel_x / track_w
        target_ms = int(ratio * self.duration_ms)
        self.position_ms = target_ms
        self.update()
        self.seek_requested.emit(target_ms)

    def _build_greek_wave(self, start_x: float, width: float, base_y: float, wave_w: float, wave_h: float) -> QPainterPath:
        path = QPainterPath()
        if width <= 0:
            return path

        path.moveTo(start_x, base_y)
        curr_x = start_x
        end_x = start_x + width

        while curr_x < end_x:
            seg_w = min(wave_w, end_x - curr_x)
            r = seg_w / wave_w
            
            c1x = curr_x + (wave_w * 0.32 * r)
            c1y = base_y + (wave_h * 0.12)
            c2x = curr_x + (wave_w * 0.62 * r)
            c2y = base_y - (wave_h * 1.1)
            cx = curr_x + (wave_w * 0.86 * r)
            cy = base_y - (wave_h * 0.98)
            path.cubicTo(c1x, c1y, c2x, c2y, cx, cy)

            h1x = curr_x + (wave_w * 1.0 * r)
            h1y = base_y - (wave_h * 0.88)
            h2x = curr_x + (wave_w * 0.92 * r)
            h2y = base_y - (wave_h * 0.32)
            sx = curr_x + (wave_w * 0.76 * r)
            sy = base_y - (wave_h * 0.38)
            path.cubicTo(h1x, h1y, h2x, h2y, sx, sy)

            rc1x = curr_x + (wave_w * 0.66 * r)
            rc1y = base_y - (wave_h * 0.42)
            rc2x = curr_x + (wave_w * 0.74 * r)
            rc2y = base_y
            tx = curr_x + seg_w
            ty = base_y
            path.cubicTo(rc1x, rc1y, rc2x, rc2y, tx, ty)

            curr_x += wave_w

        return path

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = self.width()
        h = self.height()

        container_path = QPainterPath()
        container_path.addRoundedRect(1, 1, w - 2, h - 2, 4, 4)
        
        grad = QLinearGradient(0, 0, w, h)
        grad.setColorAt(0.0, QColor(6, 22, 42, 245))
        grad.setColorAt(0.5, QColor(10, 34, 63, 245))
        grad.setColorAt(1.0, QColor(17, 51, 89, 245))
        painter.fillPath(container_path, grad)

        painter.strokePath(container_path, QPen(QColor("#64dfdf"), 1.2))

        pad = 56
        track_w = w - (2 * pad)
        if track_w <= 0:
            return

        cur_text = self._format_time(self.position_ms)
        tot_text = self._format_time(self.duration_ms)

        num_font = QFont("Consolas", 9, QFont.Weight.Bold)
        num_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.5)
        painter.setFont(num_font)

        painter.setPen(QColor("#72efdd"))
        painter.drawText(QRect(6, 0, pad - 8, h), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, cur_text)
        painter.setPen(QColor("#e29578"))
        painter.drawText(QRect(w - pad + 4, 0, pad - 8, h), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, tot_text)

        wave_w = 18.0
        wave_h = 8.5
        base_y = h - 10.0

        painter.setPen(QPen(QColor(20, 55, 95, 140), 1, Qt.PenStyle.DotLine))
        painter.drawLine(pad, int(base_y - 8), pad + track_w, int(base_y - 8))
        painter.drawLine(pad, int(base_y), pad + track_w, int(base_y))

        bg_wave = self._build_greek_wave(pad, track_w, base_y, wave_w, wave_h)
        painter.strokePath(bg_wave, QPen(QColor("#143e68"), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))

        ratio = 0.0
        if self.duration_ms > 0:
            ratio = max(0.0, min(1.0, self.position_ms / self.duration_ms))
        
        active_w = track_w * ratio

        if active_w > 0:
            fg_wave = self._build_greek_wave(pad, active_w, base_y, wave_w, wave_h)
            
            fg_grad = QLinearGradient(pad, 0, pad + track_w, 0)
            fg_grad.setColorAt(0.0, QColor("#48cae4"))
            fg_grad.setColorAt(0.7, QColor("#64dfdf"))
            fg_grad.setColorAt(1.0, QColor("#72efdd"))
            
            painter.strokePath(fg_wave, QPen(fg_grad, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))

            head_x = pad + active_w
            painter.setBrush(QColor("#e76f51"))
            painter.setPen(QPen(QColor("#ffffff"), 1))
            
            pointer = QPainterPath()
            pointer.moveTo(head_x, base_y - wave_h - 3)
            pointer.lineTo(head_x + 3, base_y - wave_h + 2)
            pointer.lineTo(head_x - 3, base_y - wave_h + 2)
            pointer.closeSubpath()
            painter.drawPath(pointer)

        if self.duration_ms > 0:
            if self.cut_in_ms > 0:
                in_x = pad + int(track_w * (self.cut_in_ms / self.duration_ms))
                painter.setPen(QPen(QColor("#e76f51"), 1.5, Qt.PenStyle.DashLine))
                painter.drawLine(in_x, 4, in_x, h - 4)

            if self.cut_out_ms > 0 and self.cut_out_ms < self.duration_ms:
                out_x = pad + int(track_w * (self.cut_out_ms / self.duration_ms))
                painter.setPen(QPen(QColor("#f4a261"), 1.5, Qt.PenStyle.DashLine))
                painter.drawLine(out_x, 4, out_x, h - 4)


class VideoSurface(QVideoWidget):
    double_clicked = pyqtSignal()
    clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(False)
        self.setMouseTracking(True)
        self.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
        
        self.click_timer = QTimer(self)
        self.click_timer.setSingleShot(True)
        self.click_timer.setInterval(220)
        self.click_timer.timeout.connect(self._emit_single_click)

    def _emit_single_click(self):
        self.clicked.emit()

    def mouseDoubleClickEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            self.click_timer.stop()
            self.double_clicked.emit()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            if self.click_timer.isActive():
                self.click_timer.stop()
            else:
                self.click_timer.start()
            event.accept()
        else:
            super().mousePressEvent(event)


class MainWindow(QMainWindow):
    BORDER_SIZE = 4

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Narsil")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint)
        self.setAcceptDrops(True)
        self.setMouseTracking(True)

        self.clips: List[VideoClip] = []
        self.current_idx = -1
        self.pending_seek_pos = 0
        self.active_edge = Edge.NONE
        self.resizing = False
        self.drag_origin = QPoint()
        self.initial_geom = QRect()
        self.restore_geom = QRect(100, 100, 1024, 600)
        self.is_maximized_workarea = True
        self.last_mouse_pos = QPoint()
        self.is_idle = False
        self.blank_cursor = make_blank_cursor()
        self.volume_level = 100
        self.overlays_allowed = True
        self._advancing = False

        self.settings = QSettings("Narsil", "NarsilPlayer")
        saved_lang = self.settings.value("default_sub_lang", "en")
        self.default_sub_lang = saved_lang if saved_lang in ("en", "ro", "original") else "en"

        self.subtitles: Dict[str, List[Dict[str, Any]]] = {}
        self.sub_queue: List[Tuple[str, str]] = []
        self.active_sub_worker = None

        self.player = QMediaPlayer()
        self.audio = QAudioOutput()
        self.player.setAudioOutput(self.audio)
        self.audio.setVolume(1.0)

        self._build_ui()
        self._setup_shortcuts()
        self._bind_events()
        self._setup_idle_system()
        self._fit_to_work_area()

        QApplication.instance().installEventFilter(self)

    def _fit_to_work_area(self):
        screen = QGuiApplication.primaryScreen()
        if screen:
            self.setGeometry(screen.availableGeometry())
            self.is_maximized_workarea = True
            self._reposition_overlays()

    def _get_overlay_bounds(self) -> QRect:
        top_left = self.central_widget.mapToGlobal(QPoint(0, 0))
        return QRect(top_left, self.central_widget.size())

    def _build_ui(self):
        self.central_widget = QWidget(self)
        self.central_widget.setMouseTracking(True)
        self.central_widget.setAcceptDrops(True)
        self.central_widget.setStyleSheet("background-color: #000000;")
        self.setCentralWidget(self.central_widget)

        self.main_layout = QVBoxLayout(self.central_widget)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.setSpacing(0)

        self.title_bar = CustomTitleBar(self)
        self.main_layout.addWidget(self.title_bar)

        self.video_widget = VideoSurface(self.central_widget)
        self.player.setVideoOutput(self.video_widget)
        self.main_layout.addWidget(self.video_widget, stretch=1)

        self.timeline = GreekTimelineWidget(self._get_overlay_bounds, parent=self)
        self.timeline_opacity = QGraphicsOpacityEffect(self.timeline)
        self.timeline_opacity.setOpacity(1.0)
        self.timeline.setGraphicsEffect(self.timeline_opacity)

        self.fade_anim = QPropertyAnimation(self.timeline_opacity, b"opacity")
        self.fade_anim.setDuration(120)
        self.fade_anim.setEasingCurve(QEasingCurve.Type.InOutQuad)
        self.fade_anim.finished.connect(self._on_fade_finished)

        self.subtitle_overlay = SubtitleOverlay(parent=self)

        self.hud = QLabel(self)
        self.hud.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.hud.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.hud.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.hud.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hud.setStyleSheet("""
            background-color: rgba(3, 11, 20, 0.92);
            color: #64dfdf;
            border: 1px solid #184674;
            border-radius: 2px;
            padding: 5px 12px;
            font-family: 'Consolas', 'Lucida Console', monospace;
            font-size: 11px;
            font-weight: bold;
            letter-spacing: 1px;
        """)

        self.hud_timer = QTimer(self)
        self.hud_timer.setSingleShot(True)
        self.hud_timer.timeout.connect(self._fade_hud)

    def _setup_shortcuts(self):
        QShortcut(QKeySequence(Qt.Key.Key_Space), self, self._toggle_playback)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, self.exit_fullscreen)
        QShortcut(QKeySequence("F"), self, self.toggle_fullscreen)
        QShortcut(QKeySequence("M"), self, self.toggle_maximize)
        QShortcut(QKeySequence("A"), self, self._toggle_aspect_ratio)
        QShortcut(QKeySequence("Ctrl+O"), self, self._open_files_dialog)
        QShortcut(QKeySequence(Qt.Key.Key_Left), self, self._seek_backward_5s)
        QShortcut(QKeySequence(Qt.Key.Key_Right), self, self._seek_forward_5s)
        QShortcut(QKeySequence(Qt.Key.Key_Up), self, self._volume_up)
        QShortcut(QKeySequence(Qt.Key.Key_Down), self, self._volume_down)
        QShortcut(QKeySequence("I"), self, self._set_in_point)
        QShortcut(QKeySequence("O"), self, self._set_out_point)
        QShortcut(QKeySequence("R"), self, self._reset_cut)
        QShortcut(QKeySequence("N"), self, self._next_clip)
        QShortcut(QKeySequence("P"), self, self._prev_clip)
        QShortcut(QKeySequence("Ctrl+E"), self, self._export)

    def _bind_events(self):
        self.video_widget.double_clicked.connect(self.toggle_fullscreen)
        self.video_widget.clicked.connect(self._toggle_playback)
        self.timeline.seek_requested.connect(self._on_seek_requested)
        self.player.durationChanged.connect(self._on_duration_changed)
        self.player.positionChanged.connect(self._on_position_changed)
        self.player.mediaStatusChanged.connect(self._on_media_status_changed)

    def _setup_idle_system(self):
        self.idle_timer = QTimer(self)
        self.idle_timer.setInterval(1000)
        self.idle_timer.timeout.connect(self._on_idle_timeout)
        self.idle_timer.start()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reposition_overlays()

    def moveEvent(self, event):
        super().moveEvent(event)
        self._reposition_overlays()

    def showEvent(self, event):
        super().showEvent(event)
        handle = self.windowHandle()
        if handle is not None:
            try:
                handle.screenChanged.disconnect(self._on_main_screen_changed)
            except TypeError:
                pass
            handle.screenChanged.connect(self._on_main_screen_changed)
        self._reposition_overlays()
        if not self.timeline.isVisible():
            self.timeline.show()

    def _on_main_screen_changed(self, screen):
        self._reposition_overlays()

    def _sync_overlay_screens(self):
        screen = self.screen()
        if screen is None:
            return
        for w in (self.timeline, self.subtitle_overlay, self.hud):
            w.winId()
            handle = w.windowHandle()
            if handle is not None and handle.screen() is not screen:
                handle.setScreen(screen)

    def _clamp_to_screen(self, widget: QWidget, x: int, y: int) -> Tuple[int, int]:
        """Hard safety clamp: never let an overlay's geometry fall outside the
        physical bounds of the screen it's on, regardless of what the caller
        computed (protects against stale/mid-transition bounds, mixed-DPI
        multi-monitor setups, etc.)."""
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            return x, y
        geo = screen.availableGeometry()
        w = max(1, widget.width())
        h = max(1, widget.height())
        cx = max(geo.left(), min(x, geo.right() - w + 1))
        cy = max(geo.top(), min(y, geo.bottom() - h + 1))
        return cx, cy

    def _position_subtitle_overlay(self):
        if not self.overlays_allowed:
            if self.subtitle_overlay.isVisible():
                self.subtitle_overlay.hide()
            return
        if not self.subtitle_overlay.isVisible():
            return
        bounds = self._get_overlay_bounds()
        cw = self.central_widget.width()
        ch = self.central_widget.height()
        sw = self.subtitle_overlay.width()
        sh = self.subtitle_overlay.height()
        sx = bounds.left() + max(0, min(bounds.width() - sw, (cw - sw) // 2))
        sy = bounds.top() + max(0, min(bounds.height() - sh - 10, ch - sh - 75))
        sx, sy = self._clamp_to_screen(self.subtitle_overlay, sx, sy)
        self.subtitle_overlay.move(sx, sy)
        self.subtitle_overlay.raise_()

    def _should_show_overlays(self) -> bool:
        """Overlays are frameless always-on-top tool windows: they must only ever
        be visible while the main window itself is genuinely on screen and
        focused. Otherwise they float over whatever app the user switched to."""
        return (
            self.isVisible()
            and not self.isMinimized()
            and self.isActiveWindow()
        )

    def _set_overlays_allowed(self, allowed: bool):
        self.overlays_allowed = allowed
        self.subtitle_overlay.allowed = allowed
        if allowed:
            self._reposition_overlays()
            self.timeline.show()
            self._refresh_current_subtitle_display()
        else:
            self.timeline.hide()
            self.hud.hide()
            self.hud_timer.stop()
            self.subtitle_overlay.hide()

    def _sync_overlay_visibility(self):
        should = self._should_show_overlays()
        if should != self.overlays_allowed:
            self._set_overlays_allowed(should)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.WindowStateChange, QEvent.Type.ActivationChange):
            self._sync_overlay_visibility()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._set_overlays_allowed(False)

    def closeEvent(self, event):
        if self.active_sub_worker:
            try:
                self.active_sub_worker.terminate()
                self.active_sub_worker.wait(200)
            except Exception:
                pass
        self.timeline.hide()
        self.timeline.close()
        self.hud.hide()
        self.hud.close()
        self.subtitle_overlay.hide()
        self.subtitle_overlay.close()
        super().closeEvent(event)

    def _reposition_overlays(self):
        self._sync_overlay_screens()
        cw = self.central_widget.width()
        ch = self.central_widget.height()
        if cw <= 0 or ch <= 0:
            return

        bounds = self._get_overlay_bounds()

        if not self.timeline.custom_moved:
            tw = self.timeline.width()
            th = self.timeline.height()
            tx = bounds.left() + (cw - tw) // 2
            ty = bounds.top() + max(0, ch - th - 24)
        else:
            max_x = bounds.left() + max(0, bounds.width() - self.timeline.width())
            max_y = bounds.top() + max(0, bounds.height() - self.timeline.height())
            tx = max(bounds.left(), min(max_x, bounds.left() + self.timeline.custom_offset.x()))
            ty = max(bounds.top(), min(max_y, bounds.top() + self.timeline.custom_offset.y()))
        tx, ty = self._clamp_to_screen(self.timeline, tx, ty)
        self.timeline.move(tx, ty)

        top_offset = self.title_bar.height() + 14 if not self.isFullScreen() else 16
        hx, hy = self._clamp_to_screen(self.hud, bounds.left() + 16, bounds.top() + top_offset)
        self.hud.move(hx, hy)

        self._position_subtitle_overlay()

        self.timeline.raise_()
        self.subtitle_overlay.raise_()
        self.hud.raise_()

    def _volume_up(self):
        self.volume_level = min(201, self.volume_level + 5)
        self.audio.setVolume(min(1.0, self.volume_level / 100.0))
        self._show_hud(f"Volume: {self.volume_level}%")

    def _volume_down(self):
        self.volume_level = max(0, self.volume_level - 5)
        self.audio.setVolume(min(1.0, self.volume_level / 100.0))
        self._show_hud(f"Volume: {self.volume_level}%")

    def _show_hud(self, text: str):
        if not self.overlays_allowed:
            return
        self.hud.setText(text)
        self.hud.adjustSize()
        self.hud.show()
        self._reposition_overlays()
        self.hud_timer.start(2500)

    def _fade_hud(self):
        self.hud.hide()

    def _toggle_aspect_ratio(self):
        current_mode = self.video_widget.aspectRatioMode()
        if current_mode == Qt.AspectRatioMode.KeepAspectRatio:
            self.video_widget.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatioByExpanding)
        elif current_mode == Qt.AspectRatioMode.KeepAspectRatioByExpanding:
            self.video_widget.setAspectRatioMode(Qt.AspectRatioMode.IgnoreAspectRatio)
        else:
            self.video_widget.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)

    def _set_cursor_hidden(self, hide: bool):
        while QApplication.overrideCursor():
            QApplication.restoreOverrideCursor()

        if hide:
            QApplication.setOverrideCursor(self.blank_cursor)
            self.setCursor(self.blank_cursor)
            for w in self.findChildren(QWidget):
                w.setCursor(self.blank_cursor)
            self.timeline.setCursor(self.blank_cursor)
            self.hud.setCursor(self.blank_cursor)
        else:
            self.unsetCursor()
            for w in self.findChildren(QWidget):
                w.unsetCursor()
            self.timeline.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            self.hud.unsetCursor()

    def _on_fade_finished(self):
        if self.is_idle and self.timeline_opacity.opacity() == 0.0:
            self._set_cursor_hidden(True)

    def _extract_dropped_paths(self, mime_data) -> List[str]:
        raw_candidates = []
        if mime_data.hasUrls():
            for url in mime_data.urls():
                raw = url.toLocalFile() or url.path() or url.toString()
                if raw:
                    raw_candidates.append(raw)
        if mime_data.hasText():
            for line in mime_data.text().splitlines():
                if line.strip():
                    raw_candidates.append(line.strip())
        if mime_data.hasFormat("text/uri-list"):
            data = bytes(mime_data.data("text/uri-list")).decode('utf-8', errors='ignore')
            for line in data.splitlines():
                if line.strip():
                    raw_candidates.append(line.strip())

        valid_exts = ('.mp4', '.mkv', '.avi', '.mov', '.webm', '.m4v', '.wmv', '.flv')
        parsed_paths = []
        for raw in raw_candidates:
            conv = resolve_video_path(raw)
            if conv and conv.lower().endswith(valid_exts):
                if conv not in parsed_paths:
                    parsed_paths.append(conv)
        return parsed_paths

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
            d_event = event
            if d_event.mimeData().hasUrls() or d_event.mimeData().hasText() or d_event.mimeData().hasFormat("text/uri-list"):
                d_event.acceptProposedAction()
                return True
        elif event.type() == QEvent.Type.Drop:
            d_event = event
            paths = self._extract_dropped_paths(d_event.mimeData())
            if paths:
                self._handle_files_added(paths)
                d_event.acceptProposedAction()
                return True

        if not event.spontaneous():
            return super().eventFilter(watched, event)

        if event.type() in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            if event.key() == Qt.Key.Key_Space:
                return super().eventFilter(watched, event)

        if event.type() in (
            QEvent.Type.MouseMove,
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonRelease,
            QEvent.Type.KeyPress,
            QEvent.Type.KeyRelease,
            QEvent.Type.Wheel
        ):
            if event.type() == QEvent.Type.MouseMove:
                pos = QCursor.pos()
                if (pos - self.last_mouse_pos).manhattanLength() >= 3:
                    self.last_mouse_pos = pos
                    self._wake_ui()
            else:
                self._wake_ui()

        return super().eventFilter(watched, event)

    def _wake_ui(self):
        if self.is_idle or self.timeline_opacity.opacity() < 1.0:
            self.is_idle = False
            self._set_cursor_hidden(False)
            self.timeline.raise_()
            
            self.fade_anim.stop()
            self.fade_anim.setStartValue(self.timeline_opacity.opacity())
            self.fade_anim.setEndValue(1.0)
            self.fade_anim.start()

        self.idle_timer.start(1000)

    def _on_idle_timeout(self):
        self._sync_overlay_visibility()
        self._check_stalled_playback()
        if not self.is_idle:
            self.is_idle = True
            self.fade_anim.stop()
            self.fade_anim.setStartValue(self.timeline_opacity.opacity())
            self.fade_anim.setEndValue(0.0)
            self.fade_anim.start()

    def _get_global_duration(self) -> int:
        return sum(c.duration_ms for c in self.clips)

    def _get_global_position(self) -> int:
        if not self.clips or self.current_idx < 0:
            return 0
        accum = sum(self.clips[i].duration_ms for i in range(self.current_idx))
        return accum + self.player.position()

    def _update_global_timeline(self):
        tot = self._get_global_duration()
        cur = self._get_global_position()
        self.timeline.set_duration(tot)
        self.timeline.set_position(cur)

    def _on_seek_requested(self, global_target_ms: int):
        if not self.clips:
            return
        self.timeline.set_position(global_target_ms)
        accum = 0
        target_idx = len(self.clips) - 1
        local_pos = 0
        for i, clip in enumerate(self.clips):
            dur = clip.duration_ms if clip.duration_ms > 0 else (self.player.duration() if i == self.current_idx else 0)
            if accum + dur > global_target_ms or i == len(self.clips) - 1:
                target_idx = i
                local_pos = max(0, global_target_ms - accum)
                break
            accum += dur

        if target_idx != self.current_idx:
            self.current_idx = target_idx
            self._load_current_clip(seek_pos=local_pos)
        else:
            self.player.setPosition(local_pos)
        self._update_global_timeline()
        self._wake_ui()

    def _seek_backward_5s(self):
        self._seek_relative(-5000)

    def _seek_forward_5s(self):
        self._seek_relative(5000)

    def _seek_relative(self, delta_ms: int):
        if not self.clips or self.current_idx < 0:
            return
        cur_pos = self._get_global_position()
        dur = self._get_global_duration()
        target = max(0, min(dur, cur_pos + delta_ms))
        self._on_seek_requested(target)

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls() or event.mimeData().hasText() or event.mimeData().hasFormat("text/uri-list"):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls() or event.mimeData().hasText() or event.mimeData().hasFormat("text/uri-list"):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent):
        paths = self._extract_dropped_paths(event.mimeData())
        if paths:
            self._handle_files_added(paths)
            event.acceptProposedAction()
        else:
            event.ignore()

    def _open_files_dialog(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "Select Video Files", "", "Videos (*.mp4 *.mkv *.avi *.mov *.webm *.m4v *.wmv *.flv)"
        )
        if files:
            self._handle_files_added(files)

    def _handle_files_added(self, paths: List[str]):
        if not paths:
            return
        should_play = (len(self.clips) == 0 or self.current_idx < 0)
        for p in paths:
            dur = probe_duration_ms(p)
            clip = VideoClip(p)
            if dur > 0:
                clip.duration_ms = dur
                clip.end_ms = dur
            self.clips.append(clip)

            cached = load_cached_subtitles(p, self.default_sub_lang)
            if cached:
                self.subtitles[p] = cached
            else:
                job = (p, self.default_sub_lang)
                if job not in self.sub_queue:
                    self.sub_queue.append(job)

        if should_play:
            self.current_idx = 0
            self._load_current_clip()

        self._update_global_timeline()
        self._sync_clip_timeline_cuts()
        self._start_next_subtitle_job()
        self._reposition_overlays()
        self._wake_ui()

    def _load_subtitle_dialog(self):
        if not (0 <= self.current_idx < len(self.clips)):
            return
        file_path, _ = QFileDialog.getOpenFileName(
            self, "Select Subtitle File", "", "Subtitles (*.srt *.vtt *.json);;All Files (*.*)"
        )
        if file_path:
            parsed = parse_subtitle_file(file_path)
            if parsed:
                cur_clip_path = self.clips[self.current_idx].path
                self.subtitles[cur_clip_path] = parsed
                save_cached_subtitles(cur_clip_path, parsed, "custom")
                self._show_hud("Subtitles Loaded")
                self._refresh_current_subtitle_display()
            else:
                self._show_hud("Failed to parse subtitle file")

    def _generate_subtitles_for_current(self, target_lang: str = None):
        if not (0 <= self.current_idx < len(self.clips)):
            return
        if not HAS_WHISPER:
            self._show_hud("Error: faster-whisper not installed")
            return
        if target_lang is None:
            target_lang = self.default_sub_lang
        cur_clip_path = self.clips[self.current_idx].path
        job = (cur_clip_path, target_lang)
        self.sub_queue = [j for j in self.sub_queue if j[0] != cur_clip_path]
        self.sub_queue.insert(0, job)

        self._show_hud(f"AI: Generating {LANG_DISPLAY_NAMES.get(target_lang, target_lang)} Subtitles...")
        self._start_next_subtitle_job(force=True)

    def _set_default_sub_lang(self, lang: str):
        if lang not in ("en", "ro", "original"):
            return
        self.default_sub_lang = lang
        self.settings.setValue("default_sub_lang", lang)
        if 0 <= self.current_idx < len(self.clips):
            self._generate_subtitles_for_current(lang)
        else:
            self._show_hud(f"Default subtitle language: {LANG_DISPLAY_NAMES.get(lang, lang)}")

    def _toggle_subtitles(self):
        self.subtitle_overlay.enabled = not self.subtitle_overlay.enabled
        status = "ON" if self.subtitle_overlay.enabled else "OFF"
        if not self.subtitle_overlay.enabled:
            self.subtitle_overlay.hide()
        else:
            self._refresh_current_subtitle_display()
        self._show_hud(f"Subtitles: {status}")

    def _start_next_subtitle_job(self, force: bool = False):
        if self.active_sub_worker:
            if not force:
                return
            else:
                try:
                    self.active_sub_worker.terminate()
                except Exception:
                    pass
        if not self.sub_queue:
            return
        next_path, target_lang = self.sub_queue.pop(0)
        self.active_sub_worker = SubtitleWorker(next_path, target_lang)
        self.active_sub_worker.status_updated.connect(self._on_sub_status_updated)
        self.active_sub_worker.segment_ready.connect(self._on_sub_segment_ready)
        self.active_sub_worker.finished.connect(self._on_subtitles_finished)
        self.active_sub_worker.start()

    def _on_sub_status_updated(self, video_path: str, status_text: str):
        if 0 <= self.current_idx < len(self.clips) and self.clips[self.current_idx].path == video_path:
            self._show_hud(f"AI: {status_text}")

    def _on_sub_segment_ready(self, video_path: str, segment: dict, target_lang: str):
        if video_path not in self.subtitles:
            self.subtitles[video_path] = []
        self.subtitles[video_path].append(segment)
        if 0 <= self.current_idx < len(self.clips) and self.clips[self.current_idx].path == video_path:
            self._refresh_current_subtitle_display()

    def _on_subtitles_finished(self, video_path: str, subs: list, error_msg: str, target_lang: str):
        self.active_sub_worker = None
        if subs:
            self.subtitles[video_path] = subs
            if 0 <= self.current_idx < len(self.clips) and self.clips[self.current_idx].path == video_path:
                self._show_hud(f"AI Subtitles ({LANG_DISPLAY_NAMES.get(target_lang, target_lang)}): Ready")
                self._refresh_current_subtitle_display()
        else:
            if error_msg:
                self._show_hud(f"Subtitle error: {error_msg[:28]}")

        self._start_next_subtitle_job()

    def _refresh_current_subtitle_display(self):
        if 0 <= self.current_idx < len(self.clips):
            clip = self.clips[self.current_idx]
            pos = self.player.position()
            subs = self.subtitles.get(clip.path, [])
            current_sub_text = ""
            for s in subs:
                if s["start"] <= pos <= s["end"]:
                    current_sub_text = s["text"]
                    break
            self.subtitle_overlay.set_text(current_sub_text)
            self._position_subtitle_overlay()

    def _get_edge(self, pos: QPoint) -> Edge:
        if self.isFullScreen() or self.is_maximized_workarea:
            return Edge.NONE
        
        x, y = pos.x(), pos.y()
        w, h = self.width(), self.height()
        b = self.BORDER_SIZE

        left = x <= b
        right = x >= w - b
        top = y <= b
        bottom = y >= h - b

        if top and left: return Edge.TOP_LEFT
        if top and right: return Edge.TOP_RIGHT
        if bottom and left: return Edge.BOTTOM_LEFT
        if bottom and right: return Edge.BOTTOM_RIGHT
        if left: return Edge.LEFT
        if right: return Edge.RIGHT
        if top: return Edge.TOP
        if bottom: return Edge.BOTTOM
        return Edge.NONE

    def _update_cursor(self, edge: Edge):
        if self.is_idle:
            return
        cursors = {
            Edge.LEFT: Qt.CursorShape.SizeHorCursor,
            Edge.RIGHT: Qt.CursorShape.SizeHorCursor,
            Edge.TOP: Qt.CursorShape.SizeVerCursor,
            Edge.BOTTOM: Qt.CursorShape.SizeVerCursor,
            Edge.TOP_LEFT: Qt.CursorShape.SizeFDiagCursor,
            Edge.BOTTOM_RIGHT: Qt.CursorShape.SizeFDiagCursor,
            Edge.TOP_RIGHT: Qt.CursorShape.SizeBDiagCursor,
            Edge.BOTTOM_LEFT: Qt.CursorShape.SizeBDiagCursor,
            Edge.NONE: Qt.CursorShape.ArrowCursor
        }
        self.setCursor(QCursor(cursors[edge]))

    def mousePressEvent(self, event: QMouseEvent):
        self._wake_ui()
        if event.button() == Qt.MouseButton.LeftButton and not self.isFullScreen() and not self.is_maximized_workarea:
            edge = self._get_edge(event.pos())
            if edge != Edge.NONE:
                self.resizing = True
                self.active_edge = edge
                self.drag_origin = event.globalPosition().toPoint()
                self.initial_geom = self.geometry()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent):
        if self.is_resize_action():
            return
        self._wake_ui()
        if self.resizing and not self.isFullScreen() and not self.is_maximized_workarea:
            cur_pos = event.globalPosition().toPoint()
            dx = cur_pos.x() - self.drag_origin.x()
            dy = cur_pos.y() - self.drag_origin.y()
            
            x = self.initial_geom.x()
            y = self.initial_geom.y()
            w = self.initial_geom.width()
            h = self.initial_geom.height()
            
            min_w, min_h = 360, 240

            if self.active_edge in (Edge.LEFT, Edge.TOP_LEFT, Edge.BOTTOM_LEFT):
                new_w = max(min_w, w - dx)
                x = x + (w - new_w)
                w = new_w

            if self.active_edge in (Edge.RIGHT, Edge.TOP_RIGHT, Edge.BOTTOM_RIGHT):
                w = max(min_w, w + dx)

            if self.active_edge in (Edge.TOP, Edge.TOP_LEFT, Edge.TOP_RIGHT):
                new_h = max(min_h, h - dy)
                y = y + (h - new_h)
                h = new_h

            if self.active_edge in (Edge.BOTTOM, Edge.BOTTOM_LEFT, Edge.BOTTOM_RIGHT):
                h = max(min_h, h + dy)

            self.setGeometry(x, y, w, h)
            self._reposition_overlays()
            event.accept()
        else:
            edge = self._get_edge(event.pos())
            self._update_cursor(edge)
            super().mouseMoveEvent(event)

    def is_resize_action(self) -> bool:
        return False

    def mouseReleaseEvent(self, event: QMouseEvent):
        self.resizing = False
        self.active_edge = Edge.NONE
        self._update_cursor(Edge.NONE)
        super().mouseReleaseEvent(event)

    def toggle_maximize(self):
        if self.isFullScreen():
            self.exit_fullscreen()
            return

        if self.is_maximized_workarea:
            self.setGeometry(self.restore_geom)
            self.is_maximized_workarea = False
        else:
            self.restore_geom = self.geometry()
            self._fit_to_work_area()
        self._reposition_overlays()
        self._wake_ui()

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.exit_fullscreen()
        else:
            self.title_bar.hide()
            self.showFullScreen()
        self._reposition_overlays()
        self._wake_ui()

    def exit_fullscreen(self):
        if self.isFullScreen():
            self.title_bar.show()
            self.showNormal()
            if self.is_maximized_workarea:
                self._fit_to_work_area()
            else:
                self.setGeometry(self.restore_geom)
        self._reposition_overlays()
        self._wake_ui()

    def contextMenuEvent(self, event):
        self._wake_ui()
        menu = QMenu(self)
        menu.setStyleSheet("""
            QMenu {
                background-color: #040f1e;
                color: #e0f2fe;
                border: 1px solid #1b436e;
                border-radius: 4px;
                padding: 4px 0px;
                font-family: 'Consolas', monospace;
                font-size: 11px;
                font-weight: bold;
            }
            QMenu::item {
                padding: 6px 20px;
            }
            QMenu::item:selected {
                background-color: #113254;
                color: #72efdd;
            }
            QMenu::separator {
                height: 1px;
                background-color: #1b436e;
                margin: 4px 6px;
            }
        """)

        menu.addAction("Add Video Files... [Ctrl+O]", self._open_files_dialog)
        menu.addSeparator()

        is_playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        menu.addAction("Pause" if is_playing else "Play [Space]", self._toggle_playback)
        menu.addSeparator()

        menu.addAction("Seek -5 Sec [Left Arrow]", self._seek_backward_5s)
        menu.addAction("Seek +5 Sec [Right Arrow]", self._seek_forward_5s)
        menu.addAction("Volume Up [Up Arrow]", self._volume_up)
        menu.addAction("Volume Down [Down Arrow]", self._volume_down)
        menu.addSeparator()

        sub_menu = menu.addMenu("Translate Into")
        sub_menu.setStyleSheet(menu.styleSheet())
        lang_group = QActionGroup(sub_menu)
        lang_group.setExclusive(True)
        for lang_code, label in (("en", "English"), ("ro", "Romanian"), ("original", "Original Language")):
            lang_action = QAction(label, sub_menu)
            lang_action.setCheckable(True)
            lang_action.setChecked(self.default_sub_lang == lang_code)
            lang_action.triggered.connect(lambda checked, lc=lang_code: self._set_default_sub_lang(lc))
            lang_group.addAction(lang_action)
            sub_menu.addAction(lang_action)
        menu.addAction("Load Subtitles File (.srt, .vtt, .json)...", self._load_subtitle_dialog)
        menu.addAction("Toggle Subtitles", self._toggle_subtitles)
        menu.addSeparator()

        menu.addAction("Cycle Aspect Ratio (Fill / Stretch / Fit) [A]", self._toggle_aspect_ratio)
        menu.addSeparator()

        menu.addAction("Set Start (Cut In) [I]", self._set_in_point)
        menu.addAction("Set End (Cut Out) [O]", self._set_out_point)
        menu.addAction("Reset Cut [R]", self._reset_cut)
        menu.addSeparator()

        menu.addAction("Next Clip [N]", self._next_clip)
        menu.addAction("Previous Clip [P]", self._prev_clip)
        menu.addAction("Remove Current Clip", self._remove_current_clip)
        menu.addSeparator()

        menu.addAction("Maximize / Restore [M]", self.toggle_maximize)
        menu.addAction("Toggle Fullscreen [F]", self.toggle_fullscreen)
        menu.addSeparator()

        menu.addAction("Export Final Video... [Ctrl+E]", self._export)

        menu.exec(event.globalPos())

    def _load_current_clip(self, seek_pos: int = 0):
        if 0 <= self.current_idx < len(self.clips):
            clip = self.clips[self.current_idx]
            self.pending_seek_pos = seek_pos
            self.player.setSource(QUrl.fromLocalFile(clip.path))
            self.player.play()
            if seek_pos > 0:
                self.player.setPosition(seek_pos)
            self._sync_clip_timeline_cuts()
            self._update_global_timeline()
            self._refresh_current_subtitle_display()

    def _advance_after_clip_end(self):
        """A clip reached its end. Never call setSource() directly from inside a
        mediaStatusChanged/positionChanged slot — the backend is mid-transition
        and the new source can be silently dropped, which leaves playback frozen
        on the last frame. Defer to the next event-loop cycle instead."""
        if not self.clips or self.current_idx < 0:
            return
        if self._advancing:
            return
        self._advancing = True
        QTimer.singleShot(0, self._do_advance)

    def _do_advance(self):
        try:
            if not self.clips or self.current_idx < 0:
                return
            if self.current_idx + 1 < len(self.clips):
                self.current_idx += 1
                self._load_current_clip()
            else:
                clip = self.clips[self.current_idx]
                self.player.setPosition(clip.start_ms)
                self.player.play()
        finally:
            self._advancing = False

    def _check_stalled_playback(self):
        """Safety net: if a status signal was missed and we are parked at the end
        of a clip with more clips queued, move on anyway."""
        if self._advancing or not self.clips or self.current_idx < 0:
            return
        if self.current_idx + 1 >= len(self.clips):
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            return
        if self.player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia:
            self._advance_after_clip_end()

    def _on_media_status_changed(self, status):
        if status in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia):
            if self.pending_seek_pos > 0:
                self.player.setPosition(self.pending_seek_pos)
                self.pending_seek_pos = 0
        elif status == QMediaPlayer.MediaStatus.EndOfMedia:
            self._advance_after_clip_end()

    def _sync_clip_timeline_cuts(self):
        if 0 <= self.current_idx < len(self.clips):
            clip = self.clips[self.current_idx]
            accum = sum(self.clips[i].duration_ms for i in range(self.current_idx))
            in_global = accum + clip.start_ms if clip.start_ms > 0 else 0
            out_global = accum + clip.end_ms if (clip.end_ms > 0 and clip.end_ms < clip.duration_ms) else 0
            self.timeline.set_cuts(in_global, out_global)

    def _toggle_playback(self):
        if not self.clips:
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def _next_clip(self):
        if self.current_idx + 1 < len(self.clips):
            self.current_idx += 1
            self._load_current_clip()
        self._wake_ui()

    def _prev_clip(self):
        if self.current_idx > 0:
            self.current_idx -= 1
            self._load_current_clip()
        self._wake_ui()

    def _remove_current_clip(self):
        if 0 <= self.current_idx < len(self.clips):
            self.clips.pop(self.current_idx)
            if self.current_idx >= len(self.clips):
                self.current_idx = len(self.clips) - 1
            if self.current_idx >= 0:
                self._load_current_clip()
            else:
                self.player.stop()
                self._update_global_timeline()
                self.timeline.set_cuts(0, 0)
                self.subtitle_overlay.set_text("")
        self._wake_ui()

    def _set_in_point(self):
        if 0 <= self.current_idx < len(self.clips):
            pos = self.player.position()
            clip = self.clips[self.current_idx]
            if pos < clip.end_ms:
                clip.start_ms = pos
                self._sync_clip_timeline_cuts()
        self._wake_ui()

    def _set_out_point(self):
        if 0 <= self.current_idx < len(self.clips):
            pos = self.player.position()
            clip = self.clips[self.current_idx]
            if pos > clip.start_ms:
                clip.end_ms = pos
                self._sync_clip_timeline_cuts()
        self._wake_ui()

    def _reset_cut(self):
        if 0 <= self.current_idx < len(self.clips):
            clip = self.clips[self.current_idx]
            clip.start_ms = 0
            clip.end_ms = clip.duration_ms
            self._sync_clip_timeline_cuts()
        self._wake_ui()

    def _on_duration_changed(self, duration):
        if 0 <= self.current_idx < len(self.clips):
            clip = self.clips[self.current_idx]
            if clip.duration_ms == 0 or abs(clip.duration_ms - duration) > 200:
                clip.duration_ms = duration
                if clip.end_ms == 0 or clip.end_ms > duration:
                    clip.end_ms = duration
                self._sync_clip_timeline_cuts()
                self._update_global_timeline()

        if self.pending_seek_pos > 0:
            self.player.setPosition(self.pending_seek_pos)
            self.pending_seek_pos = 0

    def _on_position_changed(self, pos):
        if 0 <= self.current_idx < len(self.clips):
            clip = self.clips[self.current_idx]
            if clip.end_ms > 0 and pos >= clip.end_ms:
                self._advance_after_clip_end()
                return

            subs = self.subtitles.get(clip.path, [])
            current_sub_text = ""
            for s in subs:
                if s["start"] <= pos <= s["end"]:
                    current_sub_text = s["text"]
                    break
            self.subtitle_overlay.set_text(current_sub_text)
            self._position_subtitle_overlay()

        self._update_global_timeline()

    def _format_ms(self, ms: int) -> str:
        s = max(0, ms // 1000)
        m = s // 60
        h = m // 60
        if h > 0:
            return f"{h:02}:{m % 60:02}:{s % 60:02}"
        return f"{m:02}:{s % 60:02}"

    def _export(self):
        if not self.clips:
            QMessageBox.warning(self, "Warning", "No video clips have been added.")
            return

        out_path, _ = QFileDialog.getSaveFileName(self, "Export Final Video", "", "MP4 Video (*.mp4)")
        if not out_path:
            return

        self.player.pause()
        QApplication.processEvents()

        try:
            VideoEngine.export_timeline(self.clips, out_path)
            QMessageBox.information(self, "Success", "Video exported successfully.")
        except Exception as e:
            QMessageBox.critical(self, "Error", f"FFmpeg processing error: {e}")