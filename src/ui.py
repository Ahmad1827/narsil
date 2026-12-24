"""The main window: connects the library, the player, subtitles and joining."""
import os
import sys
import time
from typing import Dict, List, Optional

from PyQt6.QtCore import (QEvent, QFileSystemWatcher, QObject, QPoint, QRect, QRunnable, Qt, QThread, QThreadPool, QTimer,
                          QUrl, pyqtSignal)
from PyQt6.QtGui import QAction, QActionGroup, QBitmap, QCursor, QDesktopServices, QIcon, QKeySequence, QShortcut
from PyQt6.QtWidgets import (QApplication, QDialog, QFileDialog, QMainWindow, QMenu, QMessageBox, QSplitter,
                             QStackedWidget, QVBoxLayout, QWidget)

from src import store, theme
from src import subtitles as subs
from src.controls import ControlBar
from src.export_dialog import ExportDialog
from src.library import LibraryLoader, Movie, set_custom_poster, torrent_client_files
from src.library_view import LibraryPage
from src.media import SUBTITLE_EXTS, VIDEO_EXTS, VIDEO_FILTER, format_ms, probe, resolve_video_path
from src.models import VideoClip
from src.overlays import FullscreenControls, Hud, SubtitleOverlay
from src.player import PlayerCore
from src.playlist_panel import PlaylistPanel
from src.progress import Progress
from src.store import log

ASPECTS = ((Qt.AspectRatioMode.KeepAspectRatio, "Fit"), (Qt.AspectRatioMode.KeepAspectRatioByExpanding, "Fill"),
           (Qt.AspectRatioMode.IgnoreAspectRatio, "Stretch"))
SPEEDS = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0)


class _Later(QRunnable):
    """Runs a function on a background thread and hands its result back to the window's thread."""

    class Signals(QObject):
        done = pyqtSignal(object)

    def __init__(self, work, then):
        super().__init__()
        self.setAutoDelete(False)
        self.work, self.signals = work, self.Signals()
        self.signals.done.connect(then)

    def run(self):
        try:
            result = self.work()
        except Exception as e:
            log(f"background task failed: {type(e).__name__}: {e}")
            result = None
        try:
            self.signals.done.emit(result)
        except RuntimeError:
            pass        # window closed meanwhile


class MainWindow(QMainWindow):
    def __init__(self, icon: Optional[QIcon] = None, load_library: bool = True):
        super().__init__()
        self.setWindowTitle("Narsil")
        if icon:
            self.setWindowIcon(icon)
        self.setAcceptDrops(True)
        self.settings = store.settings()
        self.progress = Progress(self.settings)
        lang = self.settings.value("default_sub_lang", "en")
        self.default_sub_lang = lang if lang in subs.LANG_DISPLAY_NAMES else "en"
        self.subs_on = self._setting("subs_on", True)
        self.auto_generate = self._setting("subs_auto_generate", False)
        self.sub_model = self.settings.value("subs_model", "turbo")
        if self.sub_model not in subs.WHISPER_MODELS:
            self.sub_model = "turbo"
        self.sub_translator = self.settings.value("subs_translator", "local")
        if self.sub_translator not in subs.TRANSLATORS:
            self.sub_translator = "local"

        self.tracks: Dict[str, subs.SubtitleTrack] = {}     # by video path
        self.sources: Dict[str, List[subs.SubtitleSource]] = {}
        self.sub_choice: Optional[str] = None               # language asked for in this playlist
        self.sub_delay = 0
        self.worker: Optional[subs.SubtitleWorker] = None
        self._workers = set()
        self._background = QThreadPool(self)
        self._jobs = set()
        self._last_saved = 0.0
        self._last_volume = 100
        self._loader: Optional[LibraryLoader] = None
        self._blank = QCursor(QBitmap(16, 16), QBitmap(16, 16))
        self._cursor_hidden = False
        self._mouse = QCursor.pos()
        self._mouse_moved = time.monotonic()

        self._build()
        self._connect()
        self._build_menus()
        self._shortcuts()
        try:
            volume = int(self.settings.value("volume", 100))
        except (TypeError, ValueError):
            volume = 100
        self.core.set_volume(volume)
        self._show_volume(quiet=True)
        self._sync_playlist()
        self._restore_window()
        self.show_library(load=load_library)
        QApplication.instance().installEventFilter(self)

    def _setting(self, name: str, default: bool) -> bool:
        return str(self.settings.value(name, default)).lower() in ("true", "1")

    # ---------------------------------------------------------------------
    # Building
    # ---------------------------------------------------------------------

    def _build(self):
        self.pages = QStackedWidget()
        self.setCentralWidget(self.pages)
        self.library = LibraryPage(self.progress)
        self.pages.addWidget(self.library)

        self.player_page = QWidget()
        box = QVBoxLayout(self.player_page)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        self.video = QStackedWidget()
        self.video.setStyleSheet("background: black;")
        self.video.setMinimumSize(320, 180)
        self.core = PlayerCore(self.video, self)
        self.playlist = PlaylistPanel()
        self.playlist.hide()
        self.split = QSplitter(Qt.Orientation.Horizontal)
        self.split.setHandleWidth(1)
        self.split.addWidget(self.video)
        self.split.addWidget(self.playlist)
        self.split.setStretchFactor(0, 1)
        self.split.setCollapsible(0, False)
        self.split.setCollapsible(1, False)
        self.split.setSizes([1000, 310])
        box.addWidget(self.split, 1)
        self.bar = ControlBar()
        self.bar_home = QVBoxLayout()
        self.bar_home.addWidget(self.bar)
        box.addLayout(self.bar_home)
        self.pages.addWidget(self.player_page)

        self.subtitle_view = SubtitleOverlay(self._video_area, self.settings, self)
        self.hud = Hud(self._video_area, self)
        self.fs_controls = FullscreenControls(self._video_area, self)

        self._tick = QTimer(self, interval=200)
        self._tick.timeout.connect(self._on_tick)
        self._tick.start()
        self._rescan = QTimer(self, singleShot=True, interval=1500)
        self._rescan.timeout.connect(self.refresh_library)
        self._watcher = QFileSystemWatcher([str(p) for p in torrent_client_files()], self)
        self._watcher.fileChanged.connect(self._downloads_changed)

    def _connect(self):
        c = self.core
        c.position_changed.connect(self._on_position)
        c.clip_changed.connect(self._on_clip)
        c.clips_changed.connect(self._sync_playlist)
        c.state_changed.connect(self._on_state)
        c.leaving_clip.connect(self._save_position)
        c.finished.connect(self._on_finished)
        c.failed.connect(self._on_failed)
        for deck in c.decks:
            deck.surface.clicked.connect(c.toggle)
            deck.surface.double_clicked.connect(self.toggle_fullscreen)
            deck.surface.wheel.connect(lambda d: self.change_volume(5 * d))
            deck.surface.menu_requested.connect(self._context_menu)
        b = self.bar
        b.seek.seek_requested.connect(c.seek_timeline)
        b.volume.volume_requested.connect(self.set_volume)
        b.action.connect(self._on_bar)
        p = self.playlist
        p.play_requested.connect(c.load)
        p.remove_requested.connect(c.remove)
        p.reordered.connect(c.reorder)
        p.add_requested.connect(self.add_files_dialog)
        p.export_requested.connect(self.export)
        p.joined_toggled.connect(self._set_joined)
        lib = self.library
        lib.play_movie.connect(self.play_movie)
        lib.play_joined.connect(self.play_joined)
        lib.export_joined.connect(self._export_movies)
        lib.movie_menu.connect(self._movie_menu)
        lib.refresh_requested.connect(self.refresh_library)
        lib.open_requested.connect(self.open_files_dialog)

    def _on_bar(self, name: str):
        {
            "play": self.core.toggle, "previous": self.core.previous, "next": self.core.next,
            "stop": self.show_library, "fullscreen": self.toggle_fullscreen, "playlist": self.toggle_playlist,
            "loop": self.cycle_loop, "cut_in": self.cut_in, "cut_out": self.cut_out, "join": self.export,
            "volume": self.toggle_mute, "subtitles": self._subtitle_button,
        }[name]()

    def _build_menus(self):
        """One set of menus serves the menu bar and the right-click menu."""
        def act(menu, text, slot, keys="", needs_clip=True):
            a = QAction(text, self)
            a.triggered.connect(lambda *_: slot())
            if keys:
                a.setText(f"{text}\t{keys}")
            menu.addAction(a)
            if needs_clip:
                self._clip_actions.append(a)
            return a

        self._clip_actions: List[QAction] = []
        bar = self.menuBar()
        m = self.menu_media = bar.addMenu("&Media")
        act(m, "Open videos…", self.open_files_dialog, "Ctrl+O", False)
        act(m, "Add videos to the playlist…", self.add_files_dialog, "Ctrl+Shift+O", False)
        m.addSeparator()
        act(m, "Library", self.show_library, "Backspace", False)
        act(m, "Look for new downloads", self.refresh_library, "F5", False)
        m.addSeparator()
        act(m, "Quit", self.close, "Ctrl+Q", False)

        m = self.menu_playback = bar.addMenu("&Playback")
        act(m, "Play / pause", self.core.toggle, "Space")
        act(m, "Back 5 seconds", lambda: self.core.skip(-5000), "Left")
        act(m, "Forward 5 seconds", lambda: self.core.skip(5000), "Right")
        act(m, "Back 1 minute", lambda: self.core.skip(-60000), "Ctrl+Left")
        act(m, "Forward 1 minute", lambda: self.core.skip(60000), "Ctrl+Right")
        m.addSeparator()
        act(m, "Previous", self.core.previous, "P")
        act(m, "Next", self.core.next, "N")
        speed = m.addMenu("Speed")
        self._speed_group = QActionGroup(self)
        for s in SPEEDS:
            a = QAction("Normal" if s == 1 else f"{s:g}×", self, checkable=True, checked=s == 1)
            a.setData(s)
            a.triggered.connect(lambda _, s=s: self.set_speed(s))
            self._speed_group.addAction(a)
            speed.addAction(a)
        act(m, "Change repeat", self.cycle_loop, "L", False)

        m = self.menu_audio = bar.addMenu("&Audio")
        act(m, "Volume up", lambda: self.change_volume(5), "Up", False)
        act(m, "Volume down", lambda: self.change_volume(-5), "Down", False)
        act(m, "Mute", self.toggle_mute, "M", False)
        m.addSeparator()
        self.menu_tracks = m.addMenu("Audio track")
        self.menu_tracks.aboutToShow.connect(self._fill_tracks)

        m = self.menu_video = bar.addMenu("&Video")
        act(m, "Full screen", self.toggle_fullscreen, "F")
        act(m, "Change picture fit (fit, fill, stretch)", self.cycle_aspect, "A")

        self.menu_subs = bar.addMenu("&Subtitles")
        self.menu_subs.aboutToShow.connect(self._fill_subtitles)

        m = self.menu_clips = bar.addMenu("&Clips")
        act(m, "Start the clip here", self.cut_in, "I")
        act(m, "End the clip here", self.cut_out, "O")
        act(m, "Remove the cut", self.reset_cut, "R")
        m.addSeparator()
        act(m, "Remove this clip from the playlist", lambda: self.core.remove(self.core.index))
        act(m, "Join the playlist into one video…", self.export, "Ctrl+E")

        m = self.menu_view = bar.addMenu("V&iew")
        act(m, "Playlist", self.toggle_playlist, "Ctrl+L")

    def _shortcuts(self):
        c = self.core
        playing = {
            "Space": c.toggle, "F": self.toggle_fullscreen, "A": self.cycle_aspect, "Left": lambda: c.skip(-5000),
            "Right": lambda: c.skip(5000), "Ctrl+Left": lambda: c.skip(-60000), "Ctrl+Right": lambda: c.skip(60000),
            "Up": lambda: self.change_volume(5), "Down": lambda: self.change_volume(-5), "M": self.toggle_mute,
            "I": self.cut_in, "O": self.cut_out, "R": self.reset_cut, "N": c.next, "P": c.previous,
            "L": self.cycle_loop, "V": self.toggle_subtitles, "S": self.stop_generating,
            "G": lambda: self.shift_subtitles(-50), "H": lambda: self.shift_subtitles(50),
            "[": lambda: self.set_speed(c.rate - 0.25), "]": lambda: self.set_speed(c.rate + 0.25),
            "Ctrl+E": self.export, "Ctrl+L": self.toggle_playlist, "Escape": self._escape,
            "Backspace": self.show_library, "Home": lambda: c.seek_timeline(0),
        }
        # Window-wide, because clicking the picture can move the focus into the native video
        # window. On the library these keys belong to the search box and the grid.
        player_keys = [QShortcut(QKeySequence(keys), self, slot) for keys, slot in playing.items()]
        repeating = {QKeySequence(k) for k in ("Left", "Right", "Ctrl+Left", "Ctrl+Right", "Up", "Down", "G", "H")}
        for s in player_keys:
            # Holding M must not mute, unmute and mute again; only seeking and the like may repeat.
            s.setAutoRepeat(s.key() in repeating)

        def switch(*_):
            for s in player_keys:
                s.setEnabled(self.pages.currentWidget() is self.player_page)
            for a in self._clip_actions:
                a.setEnabled(self.pages.currentWidget() is self.player_page)
        self.pages.currentChanged.connect(switch)
        switch()
        for keys, slot in {"Ctrl+O": self.open_files_dialog, "Ctrl+Shift+O": self.add_files_dialog,
                           "Ctrl+Q": self.close, "F5": self.refresh_library,
                           "Ctrl+F": self._focus_search}.items():
            QShortcut(QKeySequence(keys), self, slot)

    def _restore_window(self):
        geometry = self.settings.value("window_geometry")
        if not (geometry and self.restoreGeometry(geometry)):
            area = self.screen().availableGeometry()
            size = area.size() * 0.86
            self.setGeometry(QRect(area.center() - QPoint(size.width() // 2, size.height() // 2), size))

    # ---------------------------------------------------------------------
    # Library
    # ---------------------------------------------------------------------

    def show_library(self, load: bool = True):
        if self.isFullScreen():
            self.toggle_fullscreen()
        self.core.clear()
        self._stop_worker()
        self.sub_choice = None
        self.subtitle_view.set_text("")
        self.hud.hide()
        self.pages.setCurrentWidget(self.library)
        self.setWindowTitle("Narsil")
        self.library.refresh_progress()
        if load and not self.library.loaded:
            self.refresh_library()
        (self.library.series.resume if self.library.currentIndex() == 1 else self.library.grid).setFocus()

    def refresh_library(self):
        if self._loader is not None:
            return
        self._loader = LibraryLoader()
        self._loader.found.connect(self.library.set_movies)
        self._loader.updated.connect(self.library.movie_updated)
        self._loader.finished.connect(self._library_done)
        self._loader.start()

    def _library_done(self):
        self._loader.deleteLater()
        self._loader = None

    def _downloads_changed(self, path: str):
        # uTorrent replaces the file, which ends the watch on it.
        if path not in self._watcher.files() and os.path.exists(path):
            self._watcher.addPath(path)
        self._rescan.start()

    def _focus_search(self):
        if self.pages.currentWidget() is self.library:
            self.library.show_shelf()
            self.library.search.setFocus()

    def _movie_menu(self, movie: Movie, at: QPoint):
        menu = QMenu(self)
        if movie.kind == "series":
            menu.addAction("Show episodes", lambda: self.library._clicked(movie))
        else:
            left = any(self.progress.position(f) for f in movie.files)
            menu.addAction("Continue" if left else "Play", lambda: self.play_movie(movie, -1))
            if left:
                menu.addAction("Play from the beginning", lambda: self._play_from_start(movie))
        menu.addSeparator()
        seen = self.progress.started(movie) and not self.progress.in_progress(movie)
        menu.addAction("Mark as not watched" if seen else "Mark as watched",
                       lambda: (self.progress.set_seen(movie, not seen), self.library.refresh_progress()))
        menu.addAction("Change poster…", lambda: self._change_poster(movie))
        menu.addAction("Open folder", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(movie.folder)))
        menu.exec(at)

    def _play_from_start(self, movie: Movie):
        for f in movie.files:
            self.progress.forget(f)
        self.play_movie(movie, 0)

    def _change_poster(self, movie: Movie):
        path, _ = QFileDialog.getOpenFileName(self, "Choose a poster", movie.folder, "Pictures (*.jpg *.jpeg *.png *.webp)")
        if path and set_custom_poster(movie, path):
            self.library.movie_updated(movie)

    # ---------------------------------------------------------------------
    # Starting playback
    # ---------------------------------------------------------------------

    def _clips_of(self, movie: Movie) -> List[VideoClip]:
        clips = []
        for i, path in enumerate(movie.files):
            title = movie.title if len(movie.files) == 1 else f"{movie.labels[i]} · {movie.title}"
            clip = VideoClip(path, title)
            clip.set_duration(probe(path).duration_ms)
            clips.append(clip)
        return clips

    def play_movie(self, movie: Movie, index: int = -1):
        if not movie.ready:
            QMessageBox.information(self, "Narsil", f"{movie.title} is still downloading in uTorrent.")
            return
        if index < 0:
            index = self.progress.next_episode(movie)
        self._start(self._clips_of(movie), index, joined=movie.kind != "series")

    def play_joined(self, movies: List[Movie]):
        clips = [c for m in movies if m.ready for c in self._clips_of(m)]
        if clips:
            self.library.grid.clearSelection()
            self._start(clips, 0, joined=True, resume=False)
            self.playlist.show()
            self._sync_playlist()

    def open_files(self, paths: List[str], add: bool = False):
        clips = []
        for p in paths:
            clip = VideoClip(p)
            clip.set_duration(probe(p).duration_ms)
            clips.append(clip)
        if not clips:
            return
        if add and self.core.clips:
            self.core.joined = True
            self.core.append(clips)
            self.playlist.show()
            self._sync_playlist()
            self.hud.say(f"Added {clips[0].display_name()}" if len(clips) == 1 else f"Added {len(clips)} clips")
        else:
            self._start(clips, 0, joined=True)
            if len(clips) > 1:
                self.playlist.show()
                self._sync_playlist()

    def _start(self, clips: List[VideoClip], index: int, joined: bool, resume: bool = True):
        index = max(0, min(index, len(clips) - 1))
        at = self.progress.position(clips[index].path) if resume else 0
        self._stop_worker()
        self.sub_choice = None
        self.pages.setCurrentWidget(self.player_page)
        self.player_page.setFocus()
        self.video.setFocus()
        self.core.set_clips(clips, index, at, joined)
        if at:
            self.hud.say(f"Continuing from {format_ms(at)}", 7000, "Start over", self._start_over)

    def _start_over(self):
        if self.core.clip:
            self.progress.forget(self.core.clip.path)
            self.core.seek_timeline(0) if self.core.joined else self.core.seek(0)

    def open_files_dialog(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Open videos", "", VIDEO_FILTER)
        self.open_files(files)

    def add_files_dialog(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Add videos to the playlist", "", VIDEO_FILTER)
        self.open_files(files, add=True)

    # ---------------------------------------------------------------------
    # Playback events
    # ---------------------------------------------------------------------

    def _on_position(self, pos: int):
        self._show_subtitle(pos)
        self.bar.set_times(self.core.timeline_origin() + pos, self.core.timeline_length())
        if self.worker and self.core.clip and self.worker.video_path == self.core.clip.path:
            self.worker.set_playhead(pos)
        now = time.monotonic()
        if now - self._last_saved > 5:
            self._last_saved = now
            self._save_position()

    def _save_position(self):
        clip = self.core.clip
        if clip and self.core.deck.is_ready:
            self.progress.record(clip.path, self.core.position(), clip.duration_ms)

    def _on_clip(self):
        clip = self.core.clip
        self._sync_playlist()
        if clip is None:
            self.subtitle_view.set_text("")
            self.bar.set_times(0, 0)
            return
        self._last_saved = time.monotonic()
        self.setWindowTitle(f"{clip.display_name()} - Narsil")
        self._find_subtitles(clip)
        self._show_subtitle(self.core.position())

    def _on_state(self, playing: bool):
        self.bar.set_playing(playing)
        self._keep_awake(playing)
        if playing:
            self._mouse_moved = time.monotonic()

    def _on_finished(self):
        self._save_position()
        if self.core.loop == "none":
            self.show_library()

    def _on_failed(self, text: str):
        clip = self.core.clip
        self.hud.say(f"Cannot play {clip.display_name() if clip else 'this file'}: {text}", 8000)

    @staticmethod
    def _keep_awake(on: bool):
        """Stops Windows from dimming or locking the screen during a film."""
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | (0x3 if on else 0))

    # ---------------------------------------------------------------------
    # Controls
    # ---------------------------------------------------------------------

    def set_volume(self, level: int):
        self.core.set_muted(False)
        self.core.set_volume(level)
        self.settings.setValue("volume", self.core.volume)
        self._show_volume()

    def change_volume(self, delta: int):
        self.set_volume(self.core.volume + delta)

    def toggle_mute(self):
        self.core.set_muted(not self.core.muted)
        self._show_volume()

    def _show_volume(self, quiet: bool = False):
        c = self.core
        self.bar.set_volume(c.volume, c.max_volume, c.muted)
        if not quiet and c.clip:
            self.hud.say("Muted" if c.muted else f"Volume {c.volume}%", 1200)

    def set_speed(self, rate: float):
        self.core.set_rate(rate)
        for a in self._speed_group.actions():
            a.setChecked(a.data() == self.core.rate)
        self.hud.say(f"Speed {self.core.rate:g}×", 1200)

    def cycle_loop(self):
        modes = ["none", "all", "one"]
        self.core.loop = modes[(modes.index(self.core.loop) + 1) % 3]
        self.bar.set_loop(self.core.loop)

    def cycle_aspect(self):
        modes = [m for m, _ in ASPECTS]
        mode, name = ASPECTS[(modes.index(self.core.deck.surface.aspectRatioMode()) + 1) % 3]
        self.core.set_aspect_mode(mode)
        self.hud.say(f"Picture: {name}", 1200)

    def _fill_tracks(self):
        self.menu_tracks.clear()
        names = self.core.audio_tracks() if self.core.clip else []
        active = self.core.deck.player.activeAudioTrack()
        for i, name in enumerate(names):
            a = self.menu_tracks.addAction(name, lambda i=i: self.core.set_audio_track(i))
            a.setCheckable(True)
            a.setChecked(i == active)
        if not names:
            self.menu_tracks.addAction("No audio tracks").setEnabled(False)

    def toggle_playlist(self):
        self.playlist.setVisible(not self.playlist.isVisible())
        self._sync_playlist()

    def _sync_playlist(self):
        c = self.core
        self.playlist.sync(c.clips, c.clip, c.joined)
        self.bar.seek.set_timeline(c.timeline_length(), c.timeline_segments(),
                                   [x.display_name() for x in (c.clips if c.joined else [c.clip] if c.clip else [])])
        if c.clip:
            self.bar.set_times(c.timeline_origin() + c.position(), c.timeline_length())
        self.bar.set_checked("playlist", self.playlist.isVisible())
        for name in ("cut_in", "cut_out"):
            self.bar.set_checked(name, bool(c.clip and (c.clip.start_ms > 0 if name == "cut_in"
                                                        else 0 < c.clip.end_ms < c.clip.duration_ms)))

    def _set_joined(self, joined: bool):
        self.core.joined = joined
        self._sync_playlist()

    def cut_in(self):
        if self.core.set_cut_in():
            self.hud.say(f"Clip starts at {format_ms(self.core.clip.start_ms)}")

    def cut_out(self):
        if self.core.set_cut_out():
            self.hud.say(f"Clip ends at {format_ms(self.core.clip.end_ms)}")

    def reset_cut(self):
        if self.core.clip:
            self.core.reset_cuts()
            self.hud.say("Cut removed")

    # ---------------------------------------------------------------------
    # Joining
    # ---------------------------------------------------------------------

    def _cues_for(self, clip: VideoClip) -> list:
        track = self.tracks.get(clip.path)
        return track.cues if track else []

    def export(self):
        if self.core.clips:
            self.core.pause()
            self._run_export(self.core.clips)

    def _export_movies(self, movies: List[Movie]):
        clips = [c for m in movies if m.ready for c in self._clips_of(m)]
        if clips:
            self._run_export(clips)

    def _run_export(self, clips: List[VideoClip]):
        if self.isFullScreen():
            self.toggle_fullscreen()
        dialog = ExportDialog(clips, self._cues_for, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            box = QMessageBox(self)
            box.setWindowTitle("Narsil")
            box.setText(f"Saved {os.path.basename(dialog.result_path)}")
            show = box.addButton("Open folder", QMessageBox.ButtonRole.ActionRole)
            box.addButton("Close", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() is show:
                QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(dialog.result_path)))

    # ---------------------------------------------------------------------
    # Subtitles
    # ---------------------------------------------------------------------

    def _later(self, work, then):
        job = _Later(work, lambda result: (self._jobs.discard(job), then(result)))
        self._jobs.add(job)         # Qt would drop the job, and its answer, as soon as it has run
        self._background.start(job)

    def _show_subtitle(self, pos: int):
        clip = self.core.clip
        track = self.tracks.get(clip.path) if clip and self.subs_on else None
        self.subtitle_view.set_text(track.text_at(pos - self.sub_delay) if track else "")

    def _find_subtitles(self, clip: VideoClip):
        """Put up whatever subtitles already exist, without making the viewer ask."""
        path = clip.path
        if self.sub_choice:
            self.request_subtitles(self.sub_choice, quiet=True)
            return
        if path in self.tracks:
            self._subtitles_changed()
            return
        lang = self.default_sub_lang

        def look():
            sources = subs.find_subtitle_sources(path)
            for name in ("custom", lang):
                cues = subs.load_cached_subtitles(path, name)
                if cues:
                    return sources, "Your file" if name == "custom" else subs.lang_name(lang), cues
            source, cues = subs.load_best(sources, lang)
            if not cues:
                source, cues = subs.load_best(sources)
            return sources, source.label if source else "", cues

        def show(result):
            if result is None:
                return
            self.sources[path], label, cues = result
            if cues and path not in self.tracks:
                self.tracks[path] = subs.SubtitleTrack(cues, label)
                if self.core.clip and self.core.clip.path == path and self.subs_on:
                    self.hud.say(f"Subtitles: {label}", 2500) if not self.hud.button.isVisible() else None
            elif self.auto_generate and self.core.clip and self.core.clip.path == path and not self.worker:
                self.request_subtitles(lang)
            self._subtitles_changed()
        self._later(look, show)

    def _subtitles_changed(self):
        clip = self.core.clip
        self.bar.set_checked("subtitles", bool(clip and self.subs_on and self.tracks.get(clip.path)))
        if clip:
            self._show_subtitle(self.core.position())

    def request_subtitles(self, lang: str, quiet: bool = False, regenerate: bool = False):
        clip = self.core.clip
        if clip:
            self.sub_choice = lang
            self._set_subs_on(True)
            self._start_worker(clip.path, lang, self.core.position(), regenerate)
            if not quiet:
                self.hud.say(f"Getting {subs.lang_name(lang)} subtitles…")

    def _start_worker(self, path: str, lang: str, playhead: int, regenerate: bool = False):
        self._stop_worker()
        track = subs.SubtitleTrack(label=subs.lang_name(lang))
        w = subs.SubtitleWorker(path, lang, playhead, self.sub_model, reuse_existing=not regenerate,
                                translator=self.sub_translator)
        w.status_updated.connect(lambda text: w is self.worker and self._sub_status(text))
        w.cues_ready.connect(lambda cues: w is self.worker and self._sub_cues(path, track, cues))
        w.done.connect(lambda cues, error: w is self.worker and self._sub_done(path, lang, track, cues, error))
        w.finished.connect(lambda: self._workers.discard(w))
        self._workers.add(w)
        self.worker = w
        w.start(QThread.Priority.LowPriority)

    def _stop_worker(self):
        if self.worker:
            self.worker.cancel()
            self.worker = None
        self._sub_status("")

    def _sub_status(self, text: str):
        current = self.worker and self.core.clip and self.worker.video_path == self.core.clip.path
        self.bar.status.setText(text if current or not text else f"Next clip: {text[0].lower()}{text[1:]}")

    def _sub_cues(self, path: str, track: subs.SubtitleTrack, cues: list):
        track.add(cues)
        self.tracks[path] = track       # replaces what was showing only once there is something to show
        self._subtitles_changed()

    def _sub_done(self, path: str, lang: str, track: subs.SubtitleTrack, cues: list, error: str):
        self.worker = None
        self._sub_status("")
        here = self.core.clip and self.core.clip.path == path
        if error:
            if here:
                self.hud.say(f"No subtitles: {error[:120]}", 7000)
            return
        if cues:
            track.replace(cues)
            self.tracks[path] = track
        elif here:
            self.hud.say("No speech found in this video", 4000)
        self._subtitles_changed()
        # A joined film should not lose its subtitles at the next clip: have them ready.
        later = self.core.index + 1
        if here and self.sub_choice == lang and later < len(self.core.clips):
            following = self.core.clips[later]
            done = self.tracks.get(following.path)
            if not done or done.label != track.label:
                self._start_worker(following.path, lang, following.start_ms)

    def stop_generating(self):
        if self.worker:
            self._stop_worker()
            self.sub_choice = None
            self.hud.say("Stopped making subtitles")

    def _set_subs_on(self, on: bool):
        self.subs_on = on
        self.settings.setValue("subs_on", on)
        self._subtitles_changed()

    def toggle_subtitles(self):
        self._set_subs_on(not self.subs_on)
        self.hud.say(f"Subtitles {'on' if self.subs_on else 'off'}", 1200)

    def shift_subtitles(self, delta: int):
        self.sub_delay = self.sub_delay + delta if delta else 0
        self._subtitles_changed()
        self.hud.say(f"Subtitle delay {self.sub_delay:+d} ms" if self.sub_delay else "Subtitles in sync", 1500)

    def _subtitle_button(self):
        self._fill_subtitles()
        b = self.bar.buttons["subtitles"]
        size = self.menu_subs.sizeHint()
        self.menu_subs.exec(b.mapToGlobal(QPoint(b.width() - size.width(), -size.height() - 4)))

    def _fill_subtitles(self):
        m = self.menu_subs
        m.clear()
        clip = self.core.clip

        def item(menu, text, slot, checked=None, enabled=True):
            a = menu.addAction(text, slot)
            if checked is not None:
                a.setCheckable(True)
                a.setChecked(checked)
            a.setEnabled(enabled)
            return a

        track = self.tracks.get(clip.path) if clip else None
        item(m, "Show subtitles\tV", self.toggle_subtitles, self.subs_on, bool(track))
        found = [s for s in self.sources.get(clip.path, []) if not s.forced] if clip else []
        if found:
            m.addSeparator()
            for s in found[:14]:
                item(m, s.label, lambda s=s: self._use_source(s), bool(track and track.label == s.label))
        m.addSeparator()
        if self.worker:
            item(m, "Stop making subtitles\tS", self.stop_generating)
        first = self.default_sub_lang
        item(m, f"Get {subs.lang_name(first)} subtitles", lambda: self.request_subtitles(first), None, bool(clip))
        more = m.addMenu("Get subtitles in")
        more.setEnabled(bool(clip))
        item(more, "Original language", lambda: self._choose_language("original"))
        more.addSeparator()
        for name, code in subs.TRANSLATE_LANGUAGES.items():
            item(more, name, lambda code=code: self._choose_language(code), code == first)
        item(m, "Make them again from the sound", lambda: self.request_subtitles(self.sub_choice or first, regenerate=True),
             None, bool(clip))
        m.addSeparator()
        item(m, "Load a subtitle file…", self._load_subtitle_dialog, None, bool(clip))
        item(m, "Save these subtitles…", self._save_subtitle_dialog, None, bool(track))
        m.addSeparator()
        item(m, "Make subtitles automatically when there are none", self._toggle_auto, self.auto_generate)
        quality = m.addMenu("Speech recognition")
        for name, label in (("turbo", "Best"), ("base", "Fast (for slow computers, mishears more)")):
            item(quality, label, lambda name=name: self._set_model(name), self.sub_model == name)
        translation = m.addMenu("Translation")
        for name, label in subs.TRANSLATORS.items():
            item(translation, label, lambda name=name: self._set_translator(name), self.sub_translator == name)
        size = m.addMenu("Text size")
        for scale, label in ((0.75, "Small"), (1.0, "Normal"), (1.3, "Large"), (1.6, "Very large")):
            item(size, label, lambda s=scale: self.subtitle_view.set_scale(s), abs(self.subtitle_view.scale - scale) < 0.01)
        sync = m.addMenu("Timing")
        item(sync, "Show earlier\tG", lambda: self.shift_subtitles(-50))
        item(sync, "Show later\tH", lambda: self.shift_subtitles(50))
        item(sync, "Back in sync", lambda: self.shift_subtitles(0))
        item(m, "Put text back at the bottom", self.subtitle_view.reset_position)

    def _choose_language(self, code: str):
        if code != "original":
            self.default_sub_lang = code
            self.settings.setValue("default_sub_lang", code)
        self.request_subtitles(code)

    def _toggle_auto(self):
        self.auto_generate = not self.auto_generate
        self.settings.setValue("subs_auto_generate", self.auto_generate)
        clip = self.core.clip
        if self.auto_generate and clip and not self.tracks.get(clip.path) and not self.worker:
            self.request_subtitles(self.default_sub_lang)

    def _set_model(self, name: str):
        self.sub_model = name
        self.settings.setValue("subs_model", name)

    def _set_translator(self, name: str):
        self.sub_translator = name
        self.settings.setValue("subs_translator", name)

    def _use_source(self, source: subs.SubtitleSource):
        clip = self.core.clip
        self._stop_worker()
        self.sub_choice = None
        self._set_subs_on(True)

        def show(cues):
            if cues:
                self.tracks[clip.path] = subs.SubtitleTrack(cues, source.label)
                self._subtitles_changed()
                self.hud.say(f"Subtitles: {source.label}")
            else:
                self.hud.say("That subtitle track is empty", 4000)
        self._later(source.load, show)

    def _load_subtitle_dialog(self):
        path, _ = QFileDialog.getOpenFileName(self, "Load a subtitle file", os.path.dirname(self.core.clip.path),
                                              "Subtitles (*.srt *.vtt *.json);;All files (*.*)")
        if path:
            self.load_subtitle_file(path)

    def load_subtitle_file(self, path: str):
        clip = self.core.clip
        cues = subs.parse_subtitle_file(path)
        if not cues:
            self.hud.say(f"No subtitles in {os.path.basename(path)}", 4000)
            return
        self._stop_worker()
        self.sub_choice = None
        self.tracks[clip.path] = subs.SubtitleTrack(cues, "Your file")
        subs.save_cached_subtitles(clip.path, cues, "custom")
        self._set_subs_on(True)
        self.hud.say("Subtitles loaded")

    def _save_subtitle_dialog(self):
        from src.engine import write_srt
        clip = self.core.clip
        path, _ = QFileDialog.getSaveFileName(self, "Save these subtitles", os.path.splitext(clip.path)[0] + ".srt",
                                              "SubRip (*.srt)")
        if path:
            try:
                write_srt(self.tracks[clip.path].cues, path)
                self.hud.say("Subtitles saved")
            except OSError as e:
                self.hud.say(f"Could not save: {e.strerror}", 5000)

    # ---------------------------------------------------------------------
    # Window, full screen, mouse
    # ---------------------------------------------------------------------

    def _video_area(self) -> QRect:
        return QRect(self.video.mapToGlobal(QPoint(0, 0)), self.video.size())

    def _place_overlays(self):
        self.subtitle_view.place()
        for w in (self.hud, self.fs_controls):
            if w.isVisible():
                w.place()

    def moveEvent(self, e):
        super().moveEvent(e)
        self._place_overlays()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        QTimer.singleShot(0, self._place_overlays)

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.fs_controls.hide()
            self.bar_home.addWidget(self.bar)
            self.bar.show()
            self.menuBar().show()
            self.playlist.setVisible(self._playlist_was_open)
            self.showMaximized() if self._was_maximized else self.showNormal()
        elif self.core.clip:
            self._was_maximized = self.isMaximized()
            self._playlist_was_open = self.playlist.isVisible()
            self.playlist.hide()
            self.menuBar().hide()
            self.fs_controls.box.addWidget(self.bar)
            self.showFullScreen()
            self._mouse_moved = time.monotonic()
        full = self.isFullScreen()
        self.bar.buttons["fullscreen"].setIcon(theme.icon("windowed" if full else "fullscreen"))
        self._sync_playlist()
        self._hide_cursor(False)
        self.subtitle_view.raised = 0
        QTimer.singleShot(0, self._place_overlays)
        QTimer.singleShot(200, self._place_overlays)     # after the window animation has settled

    def _escape(self):
        if self.isFullScreen():
            self.toggle_fullscreen()

    def _hide_cursor(self, hide: bool):
        if hide != self._cursor_hidden:
            self._cursor_hidden = hide
            QApplication.setOverrideCursor(self._blank) if hide else QApplication.restoreOverrideCursor()

    def _on_tick(self):
        """Shows the full-screen controls while the mouse moves, and hides them when it rests."""
        now, at = time.monotonic(), QCursor.pos()
        if (at - self._mouse).manhattanLength() > 3:
            self._mouse, self._mouse_moved = at, now
        if not self.isFullScreen():
            if self._cursor_hidden:
                self._hide_cursor(False)
            return
        busy = (QApplication.activePopupWidget() is not None or not self.core.is_playing()
                or (self.fs_controls.isVisible() and self.fs_controls.geometry().contains(at)))
        show = busy or now - self._mouse_moved < 2.0
        if show != self.fs_controls.isVisible():
            if show:
                self.fs_controls.show()
                self.fs_controls.place()
                self.fs_controls.raise_()
            else:
                self.fs_controls.hide()
            self.subtitle_view.raised = self.fs_controls.height() + 30 if show else 0
            self.subtitle_view.place()
        self._hide_cursor(not show and QApplication.activeWindow() is not None)

    def contextMenuEvent(self, e):
        if self.pages.currentWidget() is self.player_page:
            self._context_menu(e.globalPos())

    def _context_menu(self, at: QPoint):
        menu = QMenu(self)
        playing = self.core.is_playing()
        menu.addAction("Pause" if playing else "Play", self.core.toggle)
        menu.addAction("Leave full screen" if self.isFullScreen() else "Full screen", self.toggle_fullscreen)
        menu.addSeparator()
        for sub in (self.menu_subs, self.menu_audio, self.menu_video, self.menu_playback, self.menu_clips):
            menu.addMenu(sub)
        menu.addSeparator()
        menu.addAction("Back to the library", self.show_library)
        menu.exec(at)

    # ---- files dropped on the window ------------------------------------

    @staticmethod
    def _dropped(mime) -> List[str]:
        found = [u.toLocalFile() or u.toString() for u in mime.urls()] if mime.hasUrls() else []
        if not found and mime.hasText():
            found = mime.text().splitlines()
        paths = [resolve_video_path(p) for p in found if p.strip()]
        return [p for p in dict.fromkeys(paths) if p.lower().endswith(VIDEO_EXTS + SUBTITLE_EXTS)]

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """The video window swallows drops, so they are caught for the whole program here."""
        kind = event.type()
        if kind in (QEvent.Type.DragEnter, QEvent.Type.DragMove, QEvent.Type.Drop):
            if event.source() is None and self._dropped(event.mimeData()):
                event.acceptProposedAction()
                if kind == QEvent.Type.Drop:
                    paths = self._dropped(event.mimeData())
                    QTimer.singleShot(0, lambda: self._take_drop(paths))
                return True
        return super().eventFilter(watched, event)

    def _take_drop(self, paths: List[str]):
        videos = [p for p in paths if p.lower().endswith(VIDEO_EXTS)]
        if videos:
            self.open_files(videos, add=self.core.clip is not None)
        elif self.core.clip:
            self.load_subtitle_file(paths[0])

    def closeEvent(self, e):
        self._save_position()
        if not self.isFullScreen():
            self.settings.setValue("window_geometry", self.saveGeometry())
        self.settings.sync()
        self._keep_awake(False)
        self._tick.stop()
        self._hide_cursor(False)
        self._stop_worker()
        if self._loader:
            self._loader.stop()
            self._loader.wait(4000)
        for w in list(self._workers):
            w.wait(8000)
        self.playlist.shutdown()
        self._background.waitForDone(3000)
        self.core.shutdown()
        for w in (self.subtitle_view, self.hud, self.fs_controls):
            w.close()
        super().closeEvent(e)

