import sys
from pathlib import Path
from typing import List
from PyQt6.QtCore import Qt, QUrl, QTimer, pyqtSignal, QPoint
from PyQt6.QtGui import QAction, QColor, QFont, QKeySequence, QShortcut, QMouseEvent, QPainter, QLinearGradient, QPen
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QFileDialog, QMessageBox, QMenu
)
from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
from PyQt6.QtMultimediaWidgets import QVideoWidget

from src.models import VideoClip
from src.engine import VideoEngine


class CustomTitleBar(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.parent_window = parent
        self.drag_start_position = QPoint()
        self.setFixedHeight(36)
        
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 0, 8, 0)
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
        self.btn_max.clicked.connect(self.parent_window.toggle_fullscreen)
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
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_start_position = event.globalPosition().toPoint() - self.parent_window.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent):
        if event.buttons() == Qt.MouseButton.LeftButton and not self.parent_window.isFullScreen():
            self.parent_window.move(event.globalPosition().toPoint() - self.drag_start_position)
            event.accept()

    def mouseDoubleClickEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            self.parent_window.toggle_fullscreen()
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
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Narsil")
        self.resize(1024, 600)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint)
        self.setAcceptDrops(True)

        self.clips: List[VideoClip] = []
        self.current_idx = -1

        self.player = QMediaPlayer()
        self.audio = QAudioOutput()
        self.player.setAudioOutput(self.audio)

        self._build_ui()
        self._setup_shortcuts()
        self._bind_events()

    def _build_ui(self):
        self.main_container = QWidget(self)
        self.main_layout = QVBoxLayout(self.main_container)
        self.main_layout.setContentsMargins(0, 0, 0, 0)
        self.main_layout.setSpacing(0)

        self.title_bar = CustomTitleBar(self)
        self.main_layout.addWidget(self.title_bar)

        self.video_widget = VideoSurface(self)
        self.player.setVideoOutput(self.video_widget)
        self.main_layout.addWidget(self.video_widget, stretch=1)

        self.hud = QLabel(self.video_widget)
        self.hud.setStyleSheet("""
            background-color: rgba(5, 19, 41, 0.85);
            color: #64dfdf;
            border: 1px solid #144272;
            border-radius: 4px;
            padding: 6px 14px;
            font-size: 13px;
        """)
        self.hud.setText("Trage videoclipurile aici")
        self.hud.move(20, 20)
        self.hud.show()

        self.hud_timer = QTimer(self)
        self.hud_timer.setSingleShot(True)
        self.hud_timer.timeout.connect(self._fade_hud)

        self.setCentralWidget(self.main_container)

    def _setup_shortcuts(self):
        QShortcut(QKeySequence(Qt.Key.Key_Space), self, self._toggle_playback)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, self.exit_fullscreen)
        QShortcut(QKeySequence("F"), self, self.toggle_fullscreen)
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

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.exit_fullscreen()
        else:
            self.title_bar.hide()
            self.showFullScreen()
            self._show_hud("Fullscreen (Apasă ESC sau Dublu-Click pentru a ieși)")

    def exit_fullscreen(self):
        if self.isFullScreen():
            self.title_bar.show()
            self.showNormal()
            self._show_hud("Fereastră")

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        event.acceptProposedAction()

    def dropEvent(self, event):
        valid_exts = ('.mp4', '.mkv', '.avi', '.mov', '.webm', '.m4v')
        new_paths = [
            u.toLocalFile() for u in event.mimeData().urls()
            if u.toLocalFile().lower().endswith(valid_exts)
        ]
        if not new_paths:
            return

        first_load = len(self.clips) == 0
        for p in new_paths:
            self.clips.append(VideoClip(p))

        if first_load:
            self.current_idx = 0
            self._load_current_clip()
        
        self._show_hud(f"+{len(new_paths)} clipuri adăugate | Total: {len(self.clips)}")
        event.acceptProposedAction()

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

        is_playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        menu.addAction("Pauză" if is_playing else "Redare", self._toggle_playback)
        menu.addSeparator()

        menu.addAction("Set In (Început)", self._set_in_point)
        menu.addAction("Set Out (Sfârșit)", self._set_out_point)
        menu.addAction("Resetează Tăietura", self._reset_cut)
        menu.addSeparator()

        menu.addAction("Clipul Următor", self._next_clip)
        menu.addAction("Clipul Anterior", self._prev_clip)
        menu.addAction("Șterge Clipul Curent", self._remove_current_clip)
        menu.addSeparator()

        menu.addAction("Exportă Timeline...", self._export)
        menu.addAction("Fullscreen / Windowed", self.toggle_fullscreen)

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
            self._show_hud("Pauză")
        else:
            self.player.play()
            self._show_hud("Redare")

    def _next_clip(self):
        if self.current_idx + 1 < len(self.clips):
            self.current_idx += 1
            self._load_current_clip()
        else:
            self._show_hud("Ultimul clip din listă")

    def _prev_clip(self):
        if self.current_idx > 0:
            self.current_idx -= 1
            self._load_current_clip()
        else:
            self._show_hud("Primul clip din listă")

    def _remove_current_clip(self):
        if 0 <= self.current_idx < len(self.clips):
            self.clips.pop(self.current_idx)
            if self.current_idx >= len(self.clips):
                self.current_idx = len(self.clips) - 1
            if self.current_idx >= 0:
                self._load_current_clip()
            else:
                self.player.stop()
                self._show_hud("Niciun clip în listă")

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
        self._show_hud(f"[{self.current_idx + 1}/{len(self.clips)}] {name}  |  {start_str} - {end_str}")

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
            QMessageBox.warning(self, "Atenție", "Nu ai adăugat niciun clip.")
            return

        out_path, _ = QFileDialog.getSaveFileName(self, "Exportă Video Final", "", "MP4 Video (*.mp4)")
        if not out_path:
            return

        self.player.pause()
        self._show_hud("Exportare în curs...")
        QApplication.processEvents()

        try:
            VideoEngine.export_timeline(self.clips, out_path)
            self._show_hud("Export finalizat!")
            QMessageBox.information(self, "Succes", "Videoclipul a fost generat.")
        except Exception as e:
            QMessageBox.critical(self, "Eroare", f"Eroare FFmpeg: {e}")
            self._show_hud("Eroare la export")
