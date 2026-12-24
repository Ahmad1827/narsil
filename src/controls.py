"""The control bar under the picture: seek bar, buttons and volume wedge."""
from typing import List, Tuple

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QToolButton, QToolTip, QVBoxLayout, QWidget

from src import theme
from src.media import format_ms


class SeekBar(QWidget):
    """One track for the whole timeline, split where clips join and dimmed where they are cut."""

    seek_requested = pyqtSignal(int)
    PAD = 8

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFixedHeight(24)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Position")
        self.position = 0
        self.length = 0
        self.segments: List[Tuple[int, int, int, int]] = []
        self.names: List[str] = []
        self._drag = None
        self._hover = None

    def set_timeline(self, length: int, segments, names):
        self.length, self.segments, self.names = length, segments, names
        self.update()

    def set_position(self, ms: int):
        if self._drag is None and ms != self.position:
            self.position = ms
            self.update()

    def _x(self, ms: int) -> float:
        return self.PAD + (self.width() - 2 * self.PAD) * ms / self.length if self.length else self.PAD

    def _ms(self, x: float) -> int:
        share = (x - self.PAD) / max(1, self.width() - 2 * self.PAD)
        return int(max(0.0, min(1.0, share)) * self.length)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.length:
            self._drag = self._ms(e.position().x())
            self.position = self._drag
            self.seek_requested.emit(self._drag)
            self.update()

    def mouseMoveEvent(self, e):
        x = e.position().x()
        self._hover = x
        if self.length:
            ms = self._ms(x)
            text = format_ms(ms)
            if len(self.segments) > 1:
                i = max((k for k, s in enumerate(self.segments) if s[0] <= ms), default=0)
                text = f"{self.names[i]}\n{format_ms(ms - self.segments[i][0])}  ({text} in total)"
            QToolTip.showText(e.globalPosition().toPoint(), text, self)
            if self._drag is not None and abs(self._x(ms) - self._x(self._drag)) >= 2:
                self._drag = self.position = ms
                self.seek_requested.emit(ms)
        self.update()

    def mouseReleaseEvent(self, e):
        self._drag = None
        self.update()

    def leaveEvent(self, e):
        self._hover = None
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        thick = 7 if self._hover is not None or self._drag is not None else 5
        y = (self.height() - thick) / 2
        p.setPen(Qt.PenStyle.NoPen)
        segments = self.segments if self.length else []
        if not segments:
            p.setBrush(QColor("#45454e"))
            p.drawRoundedRect(QRectF(self.PAD, y, self.width() - 2 * self.PAD, thick), 2.5, 2.5)
            return
        gap = 1.5 if len(segments) > 1 else 0
        played = self._x(self.position)
        for start, length, cut_in, cut_out in segments:
            x0, x1 = self._x(start) + gap, self._x(start + length) - gap
            whole = QPainterPath()
            whole.addRoundedRect(QRectF(x0, y, max(1.0, x1 - x0), thick), 2.5, 2.5)
            p.fillPath(whole, QColor("#45454e"))
            if self._hover is not None and self._hover > x0:
                p.save()
                p.setClipRect(QRectF(0, 0, self._hover, self.height()))
                p.fillPath(whole, QColor("#5b5b66"))
                p.restore()
            p.save()
            p.setClipRect(QRectF(0, 0, played, self.height()))
            fill = QLinearGradient(0, 0, self.width(), 0)
            fill.setColorAt(0, QColor(theme.ACCENT_DARK))
            fill.setColorAt(1, QColor(theme.ACCENT))
            p.fillPath(whole, fill)
            p.restore()
            if cut_in > 0 or cut_out < length:
                p.setBrush(QColor(23, 23, 26, 190))
                a, b = self._x(start + cut_in), self._x(start + cut_out)
                p.drawRect(QRectF(x0, y, a - x0, thick))
                p.drawRect(QRectF(b, y, x1 - b, thick))
                p.setPen(QPen(QColor("#ffd2a3"), 2))
                for x, side, on in ((a, 1, cut_in > 0), (b, -1, cut_out < length)):
                    if on:
                        p.drawPolyline(QPolygonF([QPointF(x + 4 * side, y - 4), QPointF(x, y - 4),
                                                  QPointF(x, y + thick + 4), QPointF(x + 4 * side, y + thick + 4)]))
                p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#ffffff"))
        r = 7 if self._hover is not None or self._drag is not None else 5
        p.drawEllipse(QPointF(played, self.height() / 2), r, r)


class VolumeWedge(QWidget):
    """Volume as a rising wedge, orange turning red above 100%."""

    volume_requested = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(QSize(104, 26))
        self.setAccessibleName("Volume")
        self.level, self.maximum, self.muted = 100, 100, False

    def set_volume(self, level: int, maximum: int, muted: bool):
        self.level, self.maximum, self.muted = level, maximum, muted
        self.setToolTip("Muted" if muted else f"Volume {level}%")
        self.update()

    def _from_x(self, x: float):
        level = round(max(0.0, min(1.0, (x - 2) / (self.width() - 4))) * self.maximum)
        self.volume_requested.emit(100 if self.maximum > 100 and abs(level - 100) < 6 else level)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._from_x(e.position().x())

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.MouseButton.LeftButton:
            self._from_x(e.position().x())

    def wheelEvent(self, e):
        self.volume_requested.emit(self.level + (5 if e.angleDelta().y() > 0 else -5))
        e.accept()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        wedge = QPainterPath()
        wedge.addPolygon(QPolygonF([QPointF(2, h - 5), QPointF(w - 2, 4), QPointF(w - 2, h - 5)]))
        wedge.closeSubpath()
        p.fillPath(wedge, QColor("#45454e"))
        p.setClipRect(QRectF(0, 0, 2 + (w - 4) * self.level / self.maximum, h))
        fill = QLinearGradient(2, 0, w - 2, 0)
        full = min(1.0, 100 / self.maximum)
        fill.setColorAt(0, QColor(theme.ACCENT_DARK))
        fill.setColorAt(full * 0.999, QColor(theme.ACCENT))
        if self.maximum > 100:
            fill.setColorAt(1, QColor("#e23b2e"))
        p.fillPath(wedge, QColor("#77777f") if self.muted else fill)
        p.setClipping(False)
        font = p.font()
        font.setPixelSize(10)
        p.setFont(font)
        p.setPen(QColor(theme.DIM))
        p.drawText(QRectF(2, 0, 44, 13), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   "Muted" if self.muted else f"{self.level}%")


class ControlBar(QFrame):
    """Emits what was pressed by name; the main window decides what it means."""

    action = pyqtSignal(str)

    LAYOUT = (
        ("play", "Play / pause  (Space)"), None,
        ("previous", "Previous  (P)"), ("stop", "Stop and return to the library"), ("next", "Next  (N)"), None,
        ("fullscreen", "Full screen  (F)"), ("playlist", "Playlist  (Ctrl+L)"), ("loop", "Repeat: off  (L)"), None,
        ("cut_in", "Start the clip here  (I)"), ("cut_out", "End the clip here  (O)"),
        ("join", "Join the playlist into one video  (Ctrl+E)"),
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("bar")
        self.setStyleSheet(f"QFrame#bar {{ background: {theme.BAR}; border-top: 1px solid {theme.LINE}; }}")
        box = QVBoxLayout(self)
        box.setContentsMargins(10, 4, 10, 6)
        box.setSpacing(1)

        top = QHBoxLayout()
        top.setSpacing(6)
        self.elapsed = QLabel("--:--")
        self.total = QLabel("--:--")
        for label, side in ((self.elapsed, Qt.AlignmentFlag.AlignRight), (self.total, Qt.AlignmentFlag.AlignLeft)):
            label.setMinimumWidth(52)
            label.setAlignment(side | Qt.AlignmentFlag.AlignVCenter)
            label.setStyleSheet(f"color: {theme.DIM}; font-size: 12px;")
        self.total.setToolTip("Click to switch between total and remaining time")
        self.total.setCursor(Qt.CursorShape.PointingHandCursor)
        self.total.mousePressEvent = lambda e: self._flip_total()
        self.seek = SeekBar()
        top.addWidget(self.elapsed)
        top.addWidget(self.seek, 1)
        top.addWidget(self.total)
        box.addLayout(top)

        row = QHBoxLayout()
        row.setSpacing(2)
        self.buttons = {}
        for item in self.LAYOUT:
            if item is None:
                row.addSpacing(12)
                continue
            row.addWidget(self._button(*item))
        row.addStretch(1)
        self.status = QLabel("")
        self.status.setStyleSheet(f"color: {theme.DIM}; font-size: 12px; padding-right: 6px;")
        row.addWidget(self.status)
        row.addWidget(self._button("subtitles", "Subtitles  (V: show or hide)"))
        row.addSpacing(8)
        row.addWidget(self._button("volume", "Mute  (M)"))
        self.volume = VolumeWedge()
        row.addWidget(self.volume)
        box.addLayout(row)
        self._remaining = False
        self._times = (0, 0)

    def _button(self, name: str, tip: str) -> QToolButton:
        b = QToolButton()
        big = name == "play"
        b.setIcon(theme.icon(name))
        b.setIconSize(QSize(26, 26) if big else QSize(20, 20))
        b.setToolTip(tip)
        b.setAccessibleName(tip.split("  (")[0])
        b.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        b.clicked.connect(lambda: self.action.emit(name))
        self.buttons[name] = b
        return b

    def _flip_total(self):
        self._remaining = not self._remaining
        self.set_times(*self._times)

    def set_times(self, position: int, length: int):
        self._times = (position, length)
        self.elapsed.setText(format_ms(position) if length else "--:--")
        shown = f"-{format_ms(length - position)}" if self._remaining else format_ms(length)
        self.total.setText(shown if length else "--:--")
        self.seek.set_position(position)

    def set_playing(self, playing: bool):
        self.buttons["play"].setIcon(theme.icon("pause" if playing else "play"))

    def set_loop(self, mode: str):
        b = self.buttons["loop"]
        b.setIcon(theme.icon("loop_one" if mode == "one" else "loop", theme.TEXT if mode == "none" else theme.ACCENT))
        b.setToolTip({"none": "Repeat: off  (L)", "all": "Repeat: whole playlist  (L)", "one": "Repeat: this clip  (L)"}[mode])

    def set_checked(self, name: str, on: bool):
        self.buttons[name].setIcon(theme.icon(name, theme.ACCENT if on else theme.TEXT))

    def set_volume(self, level: int, maximum: int, muted: bool):
        self.volume.set_volume(level, maximum, muted)
        self.buttons["volume"].setIcon(theme.icon("muted" if muted or level == 0 else "volume"))
