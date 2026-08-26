import sys
from pathlib import Path
from typing import List, Optional
from PyQt6.QtCore import Qt, QUrl, QTime, QTimer, pyqtSignal, QPoint
from PyQt6.QtGui import QAction, QColor, QFont, QKeySequence, QShortcut, QMouseEvent, QPainter, QLinearGradient, QPen
from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QLabel,
    QFileDialog, QMessageBox, QMenu, QGraphicsDropShadowEffect
)
from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
from PyQt6.QtMultimediaWidgets import QVideoWidget

from src.models import VideoClip
from src.engine import VideoEngine


NAUTICAL_STYLESHEET = """
QMainWindow {
    background-color: #050d18;
}

QMenu {
    background-color: #0b1a2e;
    color: #e0f2fe;
    border: 1px solid #144272;
    border-radius: 6px;
    padding: 6px 0px;
    font-family: 'Segoe UI', sans-serif;
    font-size: 13px;
}

QMenu::item {
    padding: 7px 24px 7px 20px;
    margin: 1px 4px;
    border-radius: 4px;
}

QMenu::item:selected {
    background-color: #1b4965;
    color: #64dfdf;
}

QMenu::separator {
    height: 1px;
    background-color: #144272;
    margin: 5px 8px;
}
"""


class OceanicFrame(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.zen_mode = False

    def set_zen_mode(self, enabled: bool):
        self.zen_mode = enabled
        self.update()

    def paintEvent(self, event):
        if self.zen_mode:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = self.rect().adjusted(1, 1, -1, -1)
        
        grad = QLinearGradient(0, 0, self.width(), self.height())
        grad.setColorAt(0.0, QColor("#144272"))
        grad.setColorAt(0.5, QColor("#0a2647"))
        grad.setColorAt(1.0, QColor("#205295"))
        
        pen = QPen(grad, 3)
        painter.setPen(pen)
        painter.drawRoundedRect(rect, 10, 10)

        inner_rect = rect.adjusted(4, 4, -4, -4)
        inner_pen = QPen(QColor(100, 223, 223, 60), 1)
        painter.setPen(inner_pen)
        painter.drawRoundedRect(inner_rect, 7, 7)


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
        self.setAcceptDrops(True)
        self.setStyleSheet(NAUTICAL_STYLESHEET)

        self.clips: List[VideoClip] = []
        self.current_idx = -1
        self.is_zen = False

        self.player = QMediaPlayer()
        self.audio = QAudioOutput()
        self.player.setAudioOutput(self.audio)

        self._build_ui()
        self._setup_shortcuts()
        self._bind_events()

    def _build_ui(self):
        self.frame_container = OceanicFrame(self)
        self.frame_layout = QVBoxLayout(self.frame_container)
        self.frame_layout.setContentsMargins(10, 10, 10, 10)

        self.video_widget = VideoSurface(self)
        self.player.setVideoOutput(self.video_widget)
        self.frame_layout.addWidget(self.video_widget)

        self.hud = QLabel(self.video_widget)
        self.hud.setStyleSheet("""
            background-color: rgba(5, 13, 24, 0.78);
            color: #64dfdf;
            border: 1px solid rgba(100, 223, 223, 0.35);
            border-radius: 5px;
            padding: 6px 12px;
            font-size: 12px;
            font-weight: 500;
        """)
        self.hud.setText("Trage fisiere video aici")
        self.hud.move(18, 18)
        self.hud.show()

        self.hud_timer = QTimer(self)
        self.hud_timer.setSingleShot(True)
        self.hud_timer.timeout.connect(self._fade_hud)

        self.setCentralWidget(self.frame_container)

    def _setup_shortcuts(self):
        QShortcut(QKeySequence(Qt.Key.Key_Space), self, self._toggle_playback)
        QShortcut(QKeySequence("I"), self, self._set_in_point)
        QShortcut(QKeySequence("O"), self, self._set_out_point)
        QShortcut(QKeySequence("R"), self, self._reset_cut)
        QShortcut(QKeySequence("N"), self, self._next_clip)
        QShortcut(QKeySequence("P"), self, self._prev_clip)
        QShortcut(QKeySequence("Ctrl+E"), self, self._export)
        QShortcut(QKeySequence("F"), self, self._toggle_zen_mode)

    def _bind_events(self):
        self.video_widget.double_clicked.connect(self._toggle_zen_mode)
        self.video_widget.clicked.connect(self._toggle_playback)
        self.player.durationChanged.connect(self._on_duration_changed)
        self.player.positionChanged.connect(self._on_position_changed)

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
        
        self._show_hud(f"Adaugat {len(new_paths)} clipuri | Total: {len(self.clips)}")
        event.acceptProposedAction()

    def contextMenuEvent(self, event):
        menu = QMenu(self)

        is_playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        act_play = menu.addAction("Pauză" if is_playing else "Redare")
        act_play.setShortcut("Space")
        act_play.triggered.connect(self._toggle_playback)

        menu.addSeparator()

        act_in = menu.addAction("Setează Start (Cut In)")
        act_in.setShortcut("I")
        act_in.triggered.connect(self._set_in_point)

        act_out = menu.addAction("Setează Sfârșit (Cut Out)")
        act_out.setShortcut("O")
        act_out.triggered.connect(self._set_out_point)

        act_reset = menu.addAction("Resetează Tăietura")
        act_reset.setShortcut("R")
        act_reset.triggered.connect(self._reset_cut)

        menu.addSeparator()

        act_prev = menu.addAction("Clipul Anterior")
        act_prev.setShortcut("P")
        act_prev.triggered.connect(self._prev_clip)

        act_next = menu.addAction("Clipul Următor")
        act_next.setShortcut("N")
        act_next.triggered.connect(self._next_clip)

        act_del = menu.addAction("Elimină Clipul Curent")
        act_del.triggered.connect(self._remove_current_clip)

        menu.addSeparator()

        act_export = menu.addAction("Exportă Video...")
        act_export.setShortcut("Ctrl+E")
        act_export.triggered.connect(self._export)

        act_zen = menu.addAction("Ieși din Zen Mode" if self.is_zen else "Zen Mode (Fără Ramă)")
        act_zen.setShortcut("F")
        act_zen.triggered.connect(self._toggle_zen_mode)

        menu.exec(event.globalPos())

    def _toggle_zen_mode(self):
        self.is_zen = not self.is_zen
        if self.is_zen:
            self.frame_layout.setContentsMargins(0, 0, 0, 0)
            self.frame_container.set_zen_mode(True)
            self._show_hud("Zen Mode Activat (Dublu-click pentru restaurare)")
        else:
            self.frame_layout.setContentsMargins(10, 10, 10, 10)
            self.frame_container.set_zen_mode(False)
            self._show_hud("Mod Standard")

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
            self._show_hud("Ai ajuns la ultimul clip")

    def _prev_clip(self):
        if self.current_idx > 0:
            self.current_idx -= 1
            self._load_current_clip()
        else:
            self._show_hud("Ești la primul clip")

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
        info = f"[{self.current_idx + 1}/{len(self.clips)}] {name}  |  Cut: {start_str} - {end_str}"
        self._show_hud(info)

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
            QMessageBox.warning(self, "Atenție", "Nu ai adăugat niciun videoclip.")
            return

        out_path, _ = QFileDialog.getSaveFileName(self, "Exportă Video Final", "", "MP4 Video (*.mp4)")
        if not out_path:
            return

        self.player.pause()
        self._show_hud("Exportare în curs...")
        QApplication.processEvents()

        try:
            VideoEngine.export_timeline(self.clips, out_path)
            self._show_hud("Export finalizat cu succes!")
            QMessageBox.information(self, "Succes", "Videoclipul a fost generat.")
        except Exception as e:
            QMessageBox.critical(self, "Eroare", f"Eroare FFmpeg: {e}")
            self._show_hud("Eroare la export")
