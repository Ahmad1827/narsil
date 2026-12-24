"""Asks how to join the playlist, then shows it happening."""
import os
from pathlib import Path
from typing import Callable, List

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import (QCheckBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QProgressBar, QPushButton,
                             QRadioButton, QVBoxLayout)

from src import theme
from src.engine import ExportWorker, can_join_losslessly, cuts_fall_on_keyframes
from src.media import format_ms
from src.models import VideoClip


class _Check(QThread):
    checked = pyqtSignal(bool, bool)

    def __init__(self, clips):
        super().__init__()
        self.clips = clips

    def run(self):
        can = can_join_losslessly(self.clips)
        self.checked.emit(can, can and cuts_fall_on_keyframes(self.clips))


class ExportDialog(QDialog):
    def __init__(self, clips: List[VideoClip], cues_for: Callable[[VideoClip], list], parent=None):
        super().__init__(parent)
        self.clips, self.cues_for = list(clips), cues_for
        self.worker = None
        self.result_path = ""
        many = len(clips) > 1
        self.setWindowTitle("Join clips" if many else "Save the cut")
        self.setMinimumWidth(520)
        box = QVBoxLayout(self)
        box.setContentsMargins(22, 20, 22, 18)
        box.setSpacing(10)

        head = QLabel(f"Join {len(clips)} clips into one video" if many else f"Save {clips[0].display_name()}")
        head.setStyleSheet("font-size: 17px; font-weight: 600;")
        head.setWordWrap(True)
        facts = QLabel(f"{format_ms(sum(c.trimmed_ms for c in clips))} long")
        facts.setStyleSheet(f"color: {theme.DIM};")
        box.addWidget(head)
        box.addWidget(facts)
        box.addSpacing(6)

        row = QHBoxLayout()
        name = "Joined video" if many else f"{clips[0].display_name()} (cut)"
        folder = next((p for p in (Path.home() / "Videos", Path.home() / "Desktop") if p.is_dir()), Path.home())
        name = "".join(ch for ch in name if ch not in '\\/:*?"<>|')
        self.path = QLineEdit(str(self._free_name(folder / f"{name}.mp4")))
        self.path.setAccessibleName("Save as")
        self.browse = QPushButton("Choose…")
        self.browse.clicked.connect(self._browse)
        row.addWidget(self.path, 1)
        row.addWidget(self.browse)
        box.addLayout(row)
        box.addSpacing(4)

        self.fast = QRadioButton("Fast: keep the original quality")
        self.exact = QRadioButton("Exact: re-encode the video")
        self.note = QLabel("Checking the clips…")
        self.note.setWordWrap(True)
        self.note.setStyleSheet(f"color: {theme.DIM};")
        self.exact.setChecked(True)
        self.fast.setEnabled(False)
        self.with_subs = QCheckBox("Also save the subtitles beside it (.srt)")
        self.with_subs.setChecked(any(cues_for(c) for c in clips))
        self.with_subs.setEnabled(self.with_subs.isChecked())
        for w in (self.fast, self.exact, self.note, self.with_subs):
            box.addWidget(w)

        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.bar.hide()
        box.addSpacing(4)
        box.addWidget(self.bar)
        box.addWidget(self.status)
        row = QHBoxLayout()
        row.addStretch(1)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        self.go = QPushButton("Join" if many else "Save")
        self.go.setObjectName("primary")
        self.go.setDefault(True)
        self.go.clicked.connect(self.start)
        row.addWidget(self.cancel_button)
        row.addWidget(self.go)
        box.addLayout(row)

        self._check = _Check(self.clips)
        self._check.checked.connect(self._checked)
        self._check.start()

    @staticmethod
    def _free_name(path: Path) -> Path:
        n, candidate = 2, path
        while candidate.exists():
            candidate = path.with_name(f"{path.stem} {n}{path.suffix}")
            n += 1
        return candidate

    def _checked(self, possible: bool, on_keyframes: bool):
        self.fast.setEnabled(possible)
        if not possible:
            self.note.setText("These clips have different formats, so they need re-encoding to fit in one video.")
        elif on_keyframes:
            self.fast.setChecked(True)
            self.note.setText("These clips fit together as they are. Fast takes seconds and loses nothing.")
        else:
            self.note.setText("Fast can only start a clip on certain pictures, so a cut may begin a few seconds "
                              "early. Exact starts precisely where you cut.")

    def _browse(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save as", self.path.text(), "MP4 video (*.mp4)")
        if path:
            self.path.setText(path)

    def start(self):
        path = self.path.text().strip()
        if not path:
            self.status.setText("Choose where to save the video first.")
            return
        if not path.lower().endswith(".mp4"):
            path += ".mp4"
        if not os.path.isdir(os.path.dirname(path)):
            self.status.setText("That folder does not exist. Choose another one.")
            return
        self.result_path = path
        for w in (self.path, self.browse, self.fast, self.exact, self.with_subs, self.go):
            w.setEnabled(False)
        self.bar.setValue(0)
        self.bar.show()
        self.status.setText("Working…")
        self.worker = ExportWorker(self.clips, path, self.fast.isChecked(),
                                   self.cues_for if self.with_subs.isChecked() else None)
        self.worker.progress.connect(self._progress)
        self.worker.done.connect(self._done)
        self.worker.start()

    def _progress(self, pct: int, left: str):
        self.bar.setValue(pct)
        self.status.setText(f"{pct}%" + (f"  ·  {left}" if left else ""))

    def _done(self, error: str):
        self.worker.wait()
        self.worker = None
        if not error:
            self.accept()
        elif error == "cancelled":
            super().reject()
        else:
            self.bar.hide()
            self.status.setText(f"Could not save the video: {error}")
            for w in (self.path, self.browse, self.exact, self.go):
                w.setEnabled(True)
            self.with_subs.setEnabled(any(self.cues_for(c) for c in self.clips))
            self._check.start()

    def reject(self):
        """Also reached through Esc and the close button: stop the work before leaving."""
        if self.worker:
            self.status.setText("Stopping…")
            self.worker.cancel()
            return
        self._check.wait()
        super().reject()

    def accept(self):
        self._check.wait()
        super().accept()
