from pathlib import Path
from typing import List
from PyQt6.QtCore import Qt, QUrl, pyqtSignal
from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QListWidget, QListWidgetItem, QPushButton, QSlider, QLabel,
    QFileDialog, QMessageBox, QSplitter
)
from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
from PyQt6.QtMultimediaWidgets import QVideoWidget

from src.models import VideoClip
from src.engine import VideoEngine

class DropListWidget(QListWidget):
    files_dropped = pyqtSignal(list)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.setDragDropMode(QListWidget.DragDropMode.InternalMove)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() or event.source() == self:
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        event.acceptProposedAction()

    def dropEvent(self, event):
        if event.mimeData().hasUrls():
            paths = [
                u.toLocalFile() for u in event.mimeData().urls()
                if u.toLocalFile().lower().endswith(('.mp4', '.mkv', '.avi', '.mov', '.webm'))
            ]
            if paths:
                self.files_dropped.emit(paths)
            event.acceptProposedAction()
        else:
            super().dropEvent(event)

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Video Stitcher & Cutter")
        self.resize(1000, 650)

        self.clips: List[VideoClip] = []
        self.current_clip_index = -1

        self.player = QMediaPlayer()
        self.audio_output = QAudioOutput()
        self.player.setAudioOutput(self.audio_output)
        
        self.video_widget = QVideoWidget()
        self.player.setVideoOutput(self.video_widget)

        self._build_ui()
        self._bind_events()

    def _build_ui(self):
        main_layout = QHBoxLayout()
        splitter = QSplitter(Qt.Orientation.Horizontal)

        left_container = QWidget()
        left_layout = QVBoxLayout(left_container)
        
        self.list_widget = DropListWidget()
        left_layout.addWidget(QLabel("Lista Clipuri (Drag & Drop / Reordonare):"))
        left_layout.addWidget(self.list_widget)

        btn_remove = QPushButton("Sterge Clip")
        btn_remove.clicked.connect(self._remove_selected_clip)
        left_layout.addWidget(btn_remove)

        self.btn_export = QPushButton("Exporta Video Final")
        self.btn_export.clicked.connect(self._export)
        left_layout.addWidget(self.btn_export)

        right_container = QWidget()
        right_layout = QVBoxLayout(right_container)
        right_layout.addWidget(self.video_widget, stretch=5)

        controls_layout = QHBoxLayout()
        self.btn_play = QPushButton("Play")
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.lbl_time = QLabel("00:00 / 00:00")
        
        controls_layout.addWidget(self.btn_play)
        controls_layout.addWidget(self.slider)
        controls_layout.addWidget(self.lbl_time)
        right_layout.addLayout(controls_layout)

        cut_layout = QHBoxLayout()
        self.btn_set_in = QPushButton("Set Start (Cut In)")
        self.btn_set_out = QPushButton("Set End (Cut Out)")
        self.btn_reset_cut = QPushButton("Reseteaza Puncte")
        
        cut_layout.addWidget(self.btn_set_in)
        cut_layout.addWidget(self.btn_set_out)
        cut_layout.addWidget(self.btn_reset_cut)
        right_layout.addLayout(cut_layout)

        splitter.addWidget(left_container)
        splitter.addWidget(right_container)
        splitter.setSizes([320, 680])

        main_layout.addWidget(splitter)
        central_widget = QWidget()
        central_widget.setLayout(main_layout)
        self.setCentralWidget(central_widget)

    def _bind_events(self):
        self.list_widget.files_dropped.connect(self._add_files)
        self.list_widget.currentRowChanged.connect(self._on_clip_selected)
        self.btn_play.clicked.connect(self._toggle_playback)
        self.slider.sliderMoved.connect(self._set_position)
        self.player.positionChanged.connect(self._on_position_changed)
        self.player.durationChanged.connect(self._on_duration_changed)

        self.btn_set_in.clicked.connect(self._set_in_point)
        self.btn_set_out.clicked.connect(self._set_out_point)
        self.btn_reset_cut.clicked.connect(self._reset_cut_points)

    def _add_files(self, paths):
        for p in paths:
            clip = VideoClip(p)
            self.clips.append(clip)
            item = QListWidgetItem(clip.display_name())
            self.list_widget.addItem(item)

        if self.current_clip_index == -1 and self.clips:
            self.list_widget.setCurrentRow(0)

    def _remove_selected_clip(self):
        row = self.list_widget.currentRow()
        if row >= 0:
            self.player.stop()
            self.clips.pop(row)
            self.list_widget.takeItem(row)
            if not self.clips:
                self.current_clip_index = -1
                self.slider.setValue(0)
                self.lbl_time.setText("00:00 / 00:00")

    def _on_clip_selected(self, row):
        if row < 0 or row >= len(self.clips):
            return
        self.current_clip_index = row
        clip = self.clips[row]
        self.player.setSource(QUrl.fromLocalFile(clip.path))
        self.player.play()
        self.btn_play.setText("Pause")

    def _toggle_playback(self):
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
            self.btn_play.setText("Play")
        else:
            self.player.play()
            self.btn_play.setText("Pause")

    def _set_position(self, pos):
        self.player.setPosition(pos)

    def _on_position_changed(self, pos):
        if not self.slider.isSliderDown():
            self.slider.setValue(pos)
        self._update_time_label(pos, self.player.duration())

    def _on_duration_changed(self, duration):
        self.slider.setRange(0, duration)
        if self.current_clip_index >= 0:
            clip = self.clips[self.current_clip_index]
            if clip.duration_ms == 0:
                clip.duration_ms = duration
                clip.end_ms = duration
                self._update_current_item_text()

    def _update_time_label(self, current_ms, total_ms):
        c_sec = current_ms // 1000
        t_sec = total_ms // 1000
        self.lbl_time.setText(f"{c_sec // 60:02}:{c_sec % 60:02} / {t_sec // 60:02}:{t_sec % 60:02}")

    def _set_in_point(self):
        if self.current_clip_index < 0:
            return
        pos = self.player.position()
        clip = self.clips[self.current_clip_index]
        if pos < clip.end_ms:
            clip.start_ms = pos
            self._update_current_item_text()

    def _set_out_point(self):
        if self.current_clip_index < 0:
            return
        pos = self.player.position()
        clip = self.clips[self.current_clip_index]
        if pos > clip.start_ms:
            clip.end_ms = pos
            self._update_current_item_text()

    def _reset_cut_points(self):
        if self.current_clip_index < 0:
            return
        clip = self.clips[self.current_clip_index]
        clip.start_ms = 0
        clip.end_ms = clip.duration_ms
        self._update_current_item_text()

    def _update_current_item_text(self):
        row = self.current_clip_index
        if row >= 0:
            item = self.list_widget.item(row)
            item.setText(self.clips[row].display_name())

    def _export(self):
        if not self.clips:
            QMessageBox.warning(self, "Eroare", "Nu exista clipuri in lista.")
            return

        out_path, _ = QFileDialog.getSaveFileName(self, "Salveaza video", "", "MP4 Files (*.mp4)")
        if not out_path:
            return

        self.player.stop()

        ordered_clips = []
        for idx in range(self.list_widget.count()):
            item_text = self.list_widget.item(idx).text()
            clip = next(c for c in self.clips if c.display_name() == item_text)
            ordered_clips.append(clip)

        try:
            VideoEngine.export_timeline(ordered_clips, out_path)
            QMessageBox.information(self, "Succes", "Exportul a fost finalizat cu succes.")
        except Exception as e:
            QMessageBox.critical(self, "Eroare", f"Eroare la procesare: {e}")
