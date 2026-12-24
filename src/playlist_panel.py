"""The playlist beside the picture: the clips that play, or get joined, in order."""
import os
from typing import Dict, List

from PyQt6.QtCore import QObject, QRect, QRectF, QRunnable, QSize, Qt, QThreadPool, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPainterPath, QPixmap
from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                             QMenu, QPushButton, QStyle, QStyledItemDelegate, QVBoxLayout)

from src import theme
from src.media import format_ms, grab_frame
from src.models import VideoClip

ROLE = Qt.ItemDataRole.UserRole


class _Signals(QObject):
    ready = pyqtSignal(str, QImage)


class _StillJob(QRunnable):
    def __init__(self, path: str, signals: _Signals):
        super().__init__()
        self.path, self.signals = path, signals

    def run(self):
        still = grab_frame(self.path, 192, (0.2, 0.4))
        if still:
            w, h, rgb = still
            try:
                self.signals.ready.emit(self.path, QImage(rgb, w, h, w * 3, QImage.Format.Format_RGB888).copy())
            except RuntimeError:
                pass        # window closed meanwhile


class ClipDelegate(QStyledItemDelegate):
    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel

    def sizeHint(self, option, index):
        return QSize(200, 62)

    def paint(self, p, option, index):
        clip: VideoClip = index.data(ROLE)
        if clip is None:
            return
        current = clip is self.panel.current
        r = option.rect.adjusted(2, 2, -2, -2)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        if option.state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver):
            p.setBrush(QColor(theme.HOVER if option.state & QStyle.StateFlag.State_Selected else theme.RAISED))
            p.drawRoundedRect(QRectF(r), 7, 7)
        thumb = QRect(r.left() + 8, r.top() + 7, 78, 44)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(thumb), 4, 4)
        p.fillPath(shape, QColor("#0c0c0e"))
        still = self.panel.stills.get(clip.path)
        if still:
            fit = still.scaled(thumb.size() * 2, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                               Qt.TransformationMode.SmoothTransformation)
            p.setClipPath(shape)
            p.drawPixmap(thumb, fit, QRect((fit.width() - thumb.width() * 2) // 2, (fit.height() - thumb.height() * 2) // 2,
                                           thumb.width() * 2, thumb.height() * 2))
            p.setClipping(False)
        if current:
            p.setBrush(QColor(theme.ACCENT))
            p.drawRoundedRect(QRectF(r.left(), r.top() + 8, 3, r.height() - 16), 1.5, 1.5)
        x = thumb.right() + 11
        width = r.right() - x - 6
        font = QFont(option.font)
        font.setPixelSize(13)
        font.setWeight(QFont.Weight.DemiBold if current else QFont.Weight.Normal)
        p.setFont(font)
        p.setPen(QColor(theme.ACCENT if current else theme.TEXT))
        p.drawText(QRect(x, r.top() + 9, width, 20), Qt.AlignmentFlag.AlignLeft,
                   QFontMetrics(font).elidedText(clip.display_name(), Qt.TextElideMode.ElideRight, width))
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.Normal)
        p.setFont(font)
        p.setPen(QColor(theme.DIM))
        text = format_ms(clip.duration_ms) if clip.duration_ms else ""
        if clip.is_cut:
            text = f"{format_ms(clip.start_ms)} – {format_ms(clip.end_ms)}  ·  {format_ms(clip.trimmed_ms)} kept"
        p.drawText(QRect(x, r.top() + 30, width, 18), Qt.AlignmentFlag.AlignLeft,
                   QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, width))
        p.restore()


class PlaylistPanel(QFrame):
    play_requested = pyqtSignal(int)
    remove_requested = pyqtSignal(int)
    reordered = pyqtSignal(list)
    add_requested = pyqtSignal()
    export_requested = pyqtSignal()
    joined_toggled = pyqtSignal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("panel")
        self.setStyleSheet(f"QFrame#panel {{ background: {theme.PANEL}; }}")
        self.setMinimumWidth(250)
        self.current = None
        self.stills: Dict[str, QPixmap] = {}
        self._asked = set()
        self._signals = _Signals()
        self._signals.ready.connect(self._still_ready)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(2)

        box = QVBoxLayout(self)
        box.setContentsMargins(10, 12, 10, 10)
        self.title = QLabel("Playlist")
        self.title.setStyleSheet("font-size: 15px; font-weight: 600; padding-left: 4px;")
        self.facts = QLabel("")
        self.facts.setStyleSheet(f"color: {theme.DIM}; font-size: 12px; padding-left: 4px;")
        self.list = QListWidget()
        self.list.setItemDelegate(ClipDelegate(self))
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list.setMouseTracking(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.itemDoubleClicked.connect(lambda item: self.play_requested.emit(self.list.row(item)))
        self.list.model().rowsMoved.connect(lambda *_: self.reordered.emit(self._order()))
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._menu)
        self.joined = QCheckBox("Play as one continuous film")
        self.joined.setToolTip("Puts all clips on one timeline. Turn off to give each its own.")
        self.joined.toggled.connect(self.joined_toggled)
        add = QPushButton(" Add…")
        add.setIcon(theme.icon("plus"))
        add.setToolTip("Add videos to the playlist")
        add.clicked.connect(self.add_requested)
        self.export = QPushButton(" Join into a file…")
        self.export.setObjectName("primary")
        self.export.setIcon(theme.icon("join", "#1a0f00"))
        self.export.clicked.connect(self.export_requested)
        row = QHBoxLayout()
        row.addWidget(add)
        row.addWidget(self.export, 1)
        box.addWidget(self.title)
        box.addWidget(self.facts)
        box.addWidget(self.list, 1)
        box.addWidget(self.joined)
        box.addLayout(row)

    def _order(self) -> List[VideoClip]:
        return [self.list.item(i).data(ROLE) for i in range(self.list.count())]

    def sync(self, clips: List[VideoClip], current, joined: bool):
        self.current = current
        if self._order() != clips:
            self.list.clear()
            for c in clips:
                item = QListWidgetItem()
                item.setData(ROLE, c)
                item.setData(Qt.ItemDataRole.AccessibleTextRole, c.display_name())
                item.setToolTip(os.path.basename(c.path))
                self.list.addItem(item)
        if self.isVisible():
            self._ask_for_stills()
        n = len(clips)
        kept = sum(c.trimmed_ms for c in clips)
        self.facts.setText(f"{n} {'clip' if n == 1 else 'clips'}  ·  {format_ms(kept)}" if n else "Drop videos here to join them")
        self.joined.blockSignals(True)
        self.joined.setChecked(joined)
        self.joined.setVisible(n > 1)
        self.joined.blockSignals(False)
        self.export.setText(" Join into a file…" if n > 1 else " Save the cut…")
        self.export.setEnabled(n > 0)
        self.list.viewport().update()

    def showEvent(self, e):
        super().showEvent(e)
        self._ask_for_stills()

    def _ask_for_stills(self):
        for clip in self._order():
            if clip.path not in self._asked:
                self._asked.add(clip.path)
                self._pool.start(_StillJob(clip.path, self._signals))

    def _still_ready(self, path: str, image: QImage):
        self.stills[path] = QPixmap.fromImage(image)
        self.list.viewport().update()

    def shutdown(self):
        self._pool.clear()
        self._pool.waitForDone(2000)

    def keyPressEvent(self, e):
        row = self.list.currentRow()
        if e.key() == Qt.Key.Key_Delete and row >= 0:
            self.remove_requested.emit(row)
        elif e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and row >= 0:
            self.play_requested.emit(row)
        else:
            super().keyPressEvent(e)

    def _menu(self, pos):
        item = self.list.itemAt(pos)
        if item is None:
            return
        row = self.list.row(item)
        menu = QMenu(self)
        menu.addAction("Play", lambda: self.play_requested.emit(row))
        menu.addAction("Remove from playlist", lambda: self.remove_requested.emit(row))
        menu.exec(self.list.viewport().mapToGlobal(pos))
