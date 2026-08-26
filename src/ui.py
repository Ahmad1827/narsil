import sys
import re
from pathlib import Path
from typing import List
from enum import Enum, auto
from PyQt6.QtCore import Qt, QUrl, QTimer, pyqtSignal, QPoint, QRect, QObject, QEvent
from PyQt6.QtGui import (
    QColor, QKeySequence, QShortcut, QMouseEvent, QDragEnterEvent,
    QDropEvent, QPainter, QLinearGradient, QPen, QCursor, QGuiApplication
)
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QFileDialog, QMessageBox, QMenu
)
from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
from PyQt6.QtMultimediaWidgets import QVideoWidget

from src.models import VideoClip
from src.engine import VideoEngine


def convert_to_wsl_path(path_str: str) -> str:
    path_str = path_str.strip().strip("'\"")
    if path_str.startswith("file://"):
        path_str = path_str[7:]
        if len(path_str) >= 3 and path_str[0] == '/' and path_str[2] == ':':
            path_str = path_str[1:]

    match = re.match(r'^([a-zA-Z]):[\\/](.*)', path_str)
    if match:
        drive = match.group(1).lower()
        rest = match.group(2).replace('\\', '/')
        return f"/mnt/{drive}/{rest}"
    return path_str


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


class CustomTitleBar(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.parent_window = parent
        self.drag_start_pos = QPoint()
        self.setFixedHeight(34)
        
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 0, 8, 0)
        layout.setSpacing(8)

        self.title_label = QLabel("⚓ NARSIL")
        self.title_label.setStyleSheet("color: #64dfdf; font-weight: bold; font-size: 12px; letter-spacing: 1px;")
        layout.addWidget(self.title_label)

        layout.addStretch()

        btn_style = """
            QPushButton {
                background-color: transparent;
                color: #72efdd;
                border: 1px solid transparent;
                border-radius: 4px;
                font-size: 12px;
                font-weight: bold;
                width: 28px;
                height: 22px;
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
        grad.setColorAt(0.0, QColor("#051329"))
        grad.setColorAt(0.5, QColor("#0d2538"))
        grad.setColorAt(1.0, QColor("#144272"))
        painter.fillRect(self.rect(), grad)

        pen = QPen(QColor("#64dfdf"), 1)
        painter.setPen(pen)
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


class VideoSurface(QVideoWidget):
    double_clicked = pyqtSignal()
    clicked = pyqtSignal()

    def mouseDoubleClickEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
        else:
            super().mousePressEvent(event)


class MainWindow(QMainWindow):
    BORDER_SIZE = 8

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Narsil")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint)
        self.setAcceptDrops(True)
        self.setMouseTracking(True)

        self.clips: List[VideoClip] = []
        self.current_idx = -1
        self.active_edge = Edge.NONE
        self.resizing = False
        self.drag_origin = QPoint()
        self.initial_geom = QRect()
        self.restore_geom = QRect(100, 100, 1024, 600)
        self.is_maximized_workarea = True

        self.player = QMediaPlayer()
        self.audio = QAudioOutput()
        self.player.setAudioOutput(self.audio)

        self._build_ui()
        self._setup_shortcuts()
        self._bind_events()
        self._fit_to_work_area()

    def _fit_to_work_area(self):
        screen = QGuiApplication.primaryScreen()
        if screen:
            self.setGeometry(screen.availableGeometry())
            self.is_maximized_workarea = True

    def _build_ui(self):
        self.central_widget = QWidget(self)
        self.central_widget.setMouseTracking(True)
        self.central_widget.setAcceptDrops(True)
        
        self.main_layout = QVBoxLayout(self.central_widget)
        self.main_layout.setContentsMargins(self.BORDER_SIZE, self.BORDER_SIZE, self.BORDER_SIZE, self.BORDER_SIZE)
        self.main_layout.setSpacing(0)

        self.title_bar = CustomTitleBar(self)
        self.main_layout.addWidget(self.title_bar)

        self.video_widget = VideoSurface(self)
        self.video_widget.setMouseTracking(True)
        self.video_widget.setAcceptDrops(True)
        self.player.setVideoOutput(self.video_widget)
        self.main_layout.addWidget(self.video_widget, stretch=1)

        self.video_widget.installEventFilter(self)

        self.hud = QLabel(self.video_widget)
        self.hud.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hud.setStyleSheet("""
            background-color: rgba(5, 19, 41, 0.90);
            color: #64dfdf;
            border: 1px solid #144272;
            border-radius: 4px;
            padding: 6px 14px;
            font-size: 13px;
        """)
        self.hud.setText("Drag & drop video files here (or press Ctrl+O)")
        self.hud.move(20, 20)
        self.hud.show()

        self.hud_timer = QTimer(self)
        self.hud_timer.setSingleShot(True)
        self.hud_timer.timeout.connect(self._fade_hud)

        self.setCentralWidget(self.central_widget)

    def _setup_shortcuts(self):
        QShortcut(QKeySequence(Qt.Key.Key_Space), self, self._toggle_playback)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, self.exit_fullscreen)
        QShortcut(QKeySequence("F"), self, self.toggle_fullscreen)
        QShortcut(QKeySequence("M"), self, self.toggle_maximize)
        QShortcut(QKeySequence("Ctrl+O"), self, self._open_files_dialog)
        QShortcut(QKeySequence("I"), self, self._set_in_point)
        QShortcut(QKeySequence("O"), self, self._set_out_point)
        QShortcut(QKeySequence("R"), self, self._reset_cut)
        QShortcut(QKeySequence("N"), self, self._next_clip)
        QShortcut(QKeySequence("P"), self, self._prev_clip)
        QShortcut(QKeySequence("Ctrl+E"), self, self._export)

    def _bind_events(self):
        self.video_widget.double_clicked.connect(self.toggle_fullscreen)
        self.video_widget.clicked.connect(self._toggle_playback)
        self.player.durationChanged.connect(self._on_duration_changed)
        self.player.positionChanged.connect(self._on_position_changed)

    def paintEvent(self, event):
        if self.isFullScreen():
            return
        painter = QPainter(self)
        w, h = self.width(), self.height()

        grad = QLinearGradient(0, 0, w, h)
        grad.setColorAt(0.0, QColor("#144272"))
        grad.setColorAt(0.5, QColor("#0d2538"))
        grad.setColorAt(1.0, QColor("#205295"))

        painter.setPen(QPen(grad, 4))
        painter.drawRect(2, 2, w - 4, h - 4)

        painter.setPen(QPen(QColor(100, 223, 223, 140), 1))
        painter.drawRect(5, 5, w - 10, h - 10)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
            event.accept()
            return True
        if event.type() == QEvent.Type.Drop:
            self._process_drop_event(event)
            return True
        return super().eventFilter(watched, event)

    def dragEnterEvent(self, event: QDragEnterEvent):
        event.acceptProposedAction()

    def dragMoveEvent(self, event):
        event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent):
        self._process_drop_event(event)

    def _process_drop_event(self, event):
        mime = event.mimeData()
        valid_exts = ('.mp4', '.mkv', '.avi', '.mov', '.webm', '.m4v', '.wmv', '.flv')
        raw_candidates = []

        if mime.hasUrls():
            for url in mime.urls():
                raw = url.toLocalFile() or url.toString()
                raw_candidates.append(raw)
        
        if mime.hasText():
            for line in mime.text().splitlines():
                raw_candidates.append(line.strip())

        parsed_paths = []
        for raw in raw_candidates:
            conv = convert_to_wsl_path(raw)
            if conv.lower().endswith(valid_exts):
                parsed_paths.append(conv)

        if parsed_paths:
            self._handle_files_added(parsed_paths)
            event.acceptProposedAction()

    def _open_files_dialog(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "Select Video Files", "", "Videos (*.mp4 *.mkv *.avi *.mov *.webm *.m4v *.wmv *.flv)"
        )
        if files:
            self._handle_files_added(files)

    def _handle_files_added(self, paths: List[str]):
        first_load = len(self.clips) == 0
        for p in paths:
            self.clips.append(VideoClip(p))

        if first_load:
            self.current_idx = 0
            self._load_current_clip()
        
        self._show_hud(f"+{len(paths)} clip(s) added | Total: {len(self.clips)}")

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
            event.accept()
        else:
            edge = self._get_edge(event.pos())
            self._update_cursor(edge)
            super().mouseMoveEvent(event)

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
            self._show_hud("Windowed Mode")
        else:
            self.restore_geom = self.geometry()
            self._fit_to_work_area()
            self._show_hud("Maximized Mode")

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.exit_fullscreen()
        else:
            self.title_bar.hide()
            self.main_layout.setContentsMargins(0, 0, 0, 0)
            self.showFullScreen()
            self._show_hud("Fullscreen Mode (Double-click or ESC to restore)")

    def exit_fullscreen(self):
        if self.isFullScreen():
            self.title_bar.show()
            self.main_layout.setContentsMargins(self.BORDER_SIZE, self.BORDER_SIZE, self.BORDER_SIZE, self.BORDER_SIZE)
            self.showNormal()
            if self.is_maximized_workarea:
                self._fit_to_work_area()
            else:
                self.setGeometry(self.restore_geom)
            self._show_hud("Restored")

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        menu.setStyleSheet("""
            QMenu {
                background-color: #07192f;
                color: #e0f2fe;
                border: 1px solid #144272;
                border-radius: 4px;
                padding: 4px 0px;
                font-size: 13px;
            }
            QMenu::item {
                padding: 6px 20px;
            }
            QMenu::item:selected {
                background-color: #144272;
                color: #64dfdf;
            }
            QMenu::separator {
                height: 1px;
                background-color: #144272;
                margin: 4px 6px;
            }
        """)

        menu.addAction("Add Video Files... [Ctrl+O]", self._open_files_dialog)
        menu.addSeparator()

        is_playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        menu.addAction("Pause" if is_playing else "Play [Space]", self._toggle_playback)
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

    def _load_current_clip(self):
        if 0 <= self.current_idx < len(self.clips):
            clip = self.clips[self.current_idx]
            self.player.setSource(QUrl.fromLocalFile(clip.path))
            self.player.play()
            self._update_status_hud()

    def _toggle_playback(self):
        if not self.clips:
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
            self._show_hud("Paused")
        else:
            self.player.play()
            self._show_hud("Playing")

    def _next_clip(self):
        if self.current_idx + 1 < len(self.clips):
            self.current_idx += 1
            self._load_current_clip()
        else:
            self._show_hud("Reached the last clip")

    def _prev_clip(self):
        if self.current_idx > 0:
            self.current_idx -= 1
            self._load_current_clip()
        else:
            self._show_hud("Already at the first clip")

    def _remove_current_clip(self):
        if 0 <= self.current_idx < len(self.clips):
            self.clips.pop(self.current_idx)
            if self.current_idx >= len(self.clips):
                self.current_idx = len(self.clips) - 1
            if self.current_idx >= 0:
                self._load_current_clip()
            else:
                self.player.stop()
                self._show_hud("Playlist is empty")

    def _set_in_point(self):
        if 0 <= self.current_idx < len(self.clips):
            pos = self.player.position()
            clip = self.clips[self.current_idx]
            if pos < clip.end_ms:
                clip.start_ms = pos
                self._update_status_hud()

    def _set_out_point(self):
        if 0 <= self.current_idx < len(self.clips):
            pos = self.player.position()
            clip = self.clips[self.current_idx]
            if pos > clip.start_ms:
                clip.end_ms = pos
                self._update_status_hud()

    def _reset_cut(self):
        if 0 <= self.current_idx < len(self.clips):
            clip = self.clips[self.current_idx]
            clip.start_ms = 0
            clip.end_ms = clip.duration_ms
            self._update_status_hud()

    def _on_duration_changed(self, duration):
        if 0 <= self.current_idx < len(self.clips):
            clip = self.clips[self.current_idx]
            if clip.duration_ms == 0:
                clip.duration_ms = duration
                clip.end_ms = duration
                self._update_status_hud()

    def _on_position_changed(self, pos):
        if 0 <= self.current_idx < len(self.clips):
            clip = self.clips[self.current_idx]
            if clip.end_ms > 0 and pos >= clip.end_ms:
                if self.current_idx + 1 < len(self.clips):
                    self._next_clip()
                else:
                    self.player.setPosition(clip.start_ms)

    def _format_ms(self, ms: int) -> str:
        s = ms // 1000
        return f"{s // 60:02}:{s % 60:02}"

    def _update_status_hud(self):
        if not (0 <= self.current_idx < len(self.clips)):
            return
        clip = self.clips[self.current_idx]
        name = Path(clip.path).name
        start_str = self._format_ms(clip.start_ms)
        end_str = self._format_ms(clip.end_ms)
        self._show_hud(f"[{self.current_idx + 1}/{len(self.clips)}] {name}  |  Cut: {start_str} - {end_str}")

    def _show_hud(self, text: str):
        self.hud.setText(text)
        self.hud.adjustSize()
        self.hud.show()
        self.hud_timer.start(2500)

    def _fade_hud(self):
        if self.clips:
            self.hud.hide()

    def _export(self):
        if not self.clips:
            QMessageBox.warning(self, "Warning", "No video clips have been added.")
            return

        out_path, _ = QFileDialog.getSaveFileName(self, "Export Final Video", "", "MP4 Video (*.mp4)")
        if not out_path:
            return

        self.player.pause()
        self._show_hud("Exporting timeline...")
        QApplication.processEvents()

        try:
            VideoEngine.export_timeline(self.clips, out_path)
            self._show_hud("Export completed successfully!")
            QMessageBox.information(self, "Success", "Video exported successfully.")
        except Exception as e:
            QMessageBox.critical(self, "Error", f"FFmpeg processing error: {e}")
            self._show_hud("Export failed")
