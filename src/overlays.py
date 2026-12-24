"""Things drawn over the picture.

The video is a native window that ordinary widgets cannot cover, so each of
these is a small transparent window owned by the main one. Being owned, they
stay above the player but go behind other programs together with it.
"""
from typing import Callable, List

from PyQt6.QtCore import QEvent, QRect, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from src import theme


class OverlayWindow(QWidget):
    def __init__(self, bounds: Callable[[], QRect], parent=None):
        super().__init__(parent, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
                         | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.NoDropShadowWindowHint)
        self.bounds = bounds
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

    def place(self):
        raise NotImplementedError

    def follow_screen(self):
        """Take on the parent's screen, so sizes are right on monitors with different scaling."""
        handle, parent = self.windowHandle(), self.parentWidget()
        if handle is not None and parent is not None and handle.screen() is not parent.screen():
            handle.setScreen(parent.screen())


class SubtitleOverlay(OverlayWindow):
    """The current subtitle, outlined like in a cinema. Drag to move, double-click to put back."""

    DEFAULT_REL_X = 0.5
    DEFAULT_BOTTOM_GAP = 48

    def __init__(self, bounds, settings, parent=None):
        super().__init__(bounds, parent)
        self.store = settings
        try:
            self.rel_x = float(settings.value("sub_rel_x", self.DEFAULT_REL_X))
            self.bottom_gap = int(float(settings.value("sub_bottom_gap", self.DEFAULT_BOTTOM_GAP)))
            self.scale = float(settings.value("sub_scale", 1.0))
        except (TypeError, ValueError):
            self.rel_x, self.bottom_gap, self.scale = self.DEFAULT_REL_X, self.DEFAULT_BOTTOM_GAP, 1.0
        self.raised = 0         # extra room while the full-screen controls are showing
        self.text = ""
        self.lines: List[str] = []
        self._drag = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def set_scale(self, scale: float):
        self.scale = scale
        self.store.setValue("sub_scale", scale)
        self.place()

    def set_text(self, text: str):
        if text == self.text:
            return
        self.text = text
        if text:
            self.place()
            self.show()
        else:
            self.hide()

    def _font(self) -> QFont:
        font = QFont("Segoe UI")
        font.setWeight(QFont.Weight.DemiBold)
        font.setPixelSize(max(15, int(self.bounds().height() * 0.048 * self.scale)))
        return font

    def place(self):
        area = self.bounds()
        if not self.text or area.width() <= 0:
            return
        self.follow_screen()
        fm = QFontMetrics(self._font())
        widest = max(240, int(area.width() * 0.86))
        lines = []
        for part in self.text.split("\n"):
            current = ""
            for word in part.split() or [""]:
                trial = f"{current} {word}".strip()
                if current and fm.horizontalAdvance(trial) > widest:
                    lines.append(current)
                    trial = word
                current = trial
            lines.append(current)
        self.lines = lines[:4]
        w = max(fm.horizontalAdvance(ln) for ln in self.lines) + 28
        h = len(self.lines) * fm.lineSpacing() + 14
        if self._drag is None:
            x = area.left() + int(area.width() * self.rel_x) - w // 2
            y = area.top() + area.height() - max(self.bottom_gap, self.raised) - h
            self.setGeometry(max(area.left(), min(x, area.right() - w)), max(area.top(), min(y, area.bottom() - h)), w, h)
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.pos()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, e):
        if self._drag is None:
            return
        area, at = self.bounds(), e.globalPosition().toPoint() - self._drag
        x = max(area.left(), min(at.x(), area.right() - self.width()))
        y = max(area.top(), min(at.y(), area.bottom() - self.height()))
        self.move(x, y)
        self.rel_x = (x + self.width() / 2 - area.left()) / max(1, area.width())
        self.bottom_gap = area.top() + area.height() - y - self.height()

    def mouseReleaseEvent(self, e):
        if self._drag is not None:
            self._drag = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self._remember()

    def mouseDoubleClickEvent(self, e):
        self.reset_position()

    def reset_position(self):
        self._drag = None
        self.rel_x, self.bottom_gap = self.DEFAULT_REL_X, self.DEFAULT_BOTTOM_GAP
        self._remember()
        self.place()

    def _remember(self):
        self.store.setValue("sub_rel_x", self.rel_x)
        self.store.setValue("sub_bottom_gap", self.bottom_gap)

    def contextMenuEvent(self, e):
        self.parentWidget().contextMenuEvent(e)

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0, 1))     # fully clear pixels would let clicks through
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = self._font()
        fm = QFontMetrics(font)
        y = 7 + fm.ascent()
        outline = QPen(QColor(0, 0, 0, 235), max(3.0, font.pixelSize() / 7), Qt.PenStyle.SolidLine,
                       Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        for line in self.lines:
            path = QPainterPath()
            path.addText((self.width() - fm.horizontalAdvance(line)) / 2, y, font, line)
            p.strokePath(path, outline)
            p.fillPath(path, QColor("#ffffff"))
            y += fm.lineSpacing()


class Hud(OverlayWindow):
    """Short messages in the corner, with an optional button."""

    def __init__(self, bounds, parent=None):
        super().__init__(bounds, parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 8, 14, 8)
        row.setSpacing(12)
        self.label = QLabel()
        self.label.setStyleSheet("font-size: 14px; font-weight: 600; background: transparent;")
        self.button = QPushButton()
        self.button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.button.setStyleSheet(f"QPushButton {{ background: {theme.RAISED}; border: none; padding: 5px 12px; }}"
                                  f"QPushButton:hover {{ background: {theme.HOVER}; }}")
        self.button.clicked.connect(self._pressed)
        row.addWidget(self.label)
        row.addWidget(self.button)
        self._on_press = None
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self.hide)

    def say(self, text: str, ms: int = 2000, button: str = "", on_press=None):
        self.label.setText(text)
        self.button.setText(button)
        self.button.setVisible(bool(button))
        self._on_press = on_press
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not button)
        self.adjustSize()
        self.place()
        self.show()
        self.raise_()
        self._timer.start(ms)

    def _pressed(self):
        self.hide()
        if self._on_press:
            self._on_press()

    def place(self):
        self.follow_screen()
        area = self.bounds()
        self.move(area.right() - self.width() - 18, area.top() + 18)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(23, 23, 26, 225))
        p.drawRoundedRect(self.rect(), 8, 8)


class FullscreenControls(OverlayWindow):
    """Holds the control bar at the bottom of the screen while full screen."""

    entered = pyqtSignal()

    def __init__(self, bounds, parent=None):
        super().__init__(bounds, parent)
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(0, 0, 0, 0)

    def place(self):
        self.follow_screen()
        area = self.bounds()
        width = min(area.width() - 40, 1040)
        height = self.sizeHint().height()
        self.setGeometry(area.left() + (area.width() - width) // 2, area.bottom() - height - 18, width, height)

    def event(self, e):
        if e.type() == QEvent.Type.Enter:
            self.entered.emit()
        return super().event(e)
