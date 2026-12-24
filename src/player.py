"""Playback of a list of clips, optionally as one continuous film.

Two players take turns. While one plays the end of a clip, the other already
has the next clip open and paused on its first picture, so moving from one
clip to the next is a swap instead of a load.
"""
import time
from typing import List, Optional, Tuple

from PyQt6.QtCore import QObject, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtMultimedia import QAudioOutput, QMediaMetaData, QMediaPlayer
from PyQt6.QtMultimediaWidgets import QVideoWidget
from PyQt6.QtWidgets import QStackedWidget

from src.boost import create_boost
from src.models import VideoClip
from src.store import log

Status = QMediaPlayer.MediaStatus
State = QMediaPlayer.PlaybackState


class VideoSurface(QVideoWidget):
    clicked = pyqtSignal()
    double_clicked = pyqtSignal()
    wheel = pyqtSignal(int)
    menu_requested = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setAcceptDrops(False)
        self.setStyleSheet("background: black;")
        self._click = QTimer(self, singleShot=True, interval=220)
        self._click.timeout.connect(self.clicked)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._click.start()
            e.accept()
        elif e.button() == Qt.MouseButton.RightButton:
            self.menu_requested.emit(e.globalPosition().toPoint())
            e.accept()

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._click.stop()
            self.double_clicked.emit()
            e.accept()

    def wheelEvent(self, e):
        self.wheel.emit(1 if e.angleDelta().y() > 0 else -1)
        e.accept()


class Deck(QObject):
    """One media player with its own sound output and picture."""

    ready = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.surface = VideoSurface()
        self.audio = QAudioOutput(self)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.surface)
        self.player.mediaStatusChanged.connect(self._on_status)
        self.player.positionChanged.connect(self._on_position)
        self.clip: Optional[VideoClip] = None
        self.is_ready = False
        self._play_when_ready = False
        self._seek_to = 0
        self._tries = 0
        self._last_try = 0.0
        self._tap = None

    def send_sound_to(self, amplifier):
        """Hand the decoded sound to an amplifier as well, or stop doing so with None."""
        if (amplifier is not None) == (self._tap is not None):
            return
        if amplifier is not None:
            from PyQt6.QtMultimedia import QAudioBufferOutput
            from src.boost import BufferBoost
            amplifier.device = self.audio.device()
            self._tap = QAudioBufferOutput(BufferBoost.buffer_format(self.audio.device()), self)
            self._tap.audioBufferReceived.connect(amplifier.receive)
            self.player.setAudioBufferOutput(self._tap)
        else:
            self.player.setAudioBufferOutput(None)
            self._tap.audioBufferReceived.disconnect()
            self._tap.deleteLater()
            self._tap = None

    def open(self, clip: VideoClip, position: int, play: bool):
        url = QUrl.fromLocalFile(clip.path)
        self.clip = None
        self.player.stop()      # announces the old file as "loaded" again, so before the new clip is set
        self.clip, self.is_ready = clip, False
        self._play_when_ready, self._seek_to, self._tries = play, position, 0
        if self.player.source() == url:
            self._start()
        else:
            self.player.setSource(url)

    def close(self):
        self.clip, self.is_ready, self._seek_to = None, False, 0
        self.player.stop()
        self.player.setSource(QUrl())

    @property
    def seeking_to(self) -> int:
        return self._seek_to

    def is_playing(self) -> bool:
        """What the viewer asked for: while a file is still opening, Qt reports the previous one."""
        return self.player.playbackState() == State.PlayingState if self.is_ready else self._play_when_ready

    def position(self) -> int:
        """Where the clip is, or is about to be while a seek is still landing."""
        return self._seek_to or self.player.position()

    def seek(self, ms: int):
        if self.is_ready:
            self._seek_to = 0
            self.player.setPosition(ms)
        else:
            self._seek_to = ms

    def _start(self):
        if self._seek_to:
            self._last_try = time.monotonic()
            self.player.setPosition(self._seek_to)
        self.is_ready = True
        if self._play_when_ready:
            self.player.play()
        else:
            self.player.pause()
        track = self.clip.audio_track if self.clip else 0
        if track:
            self.player.setActiveAudioTrack(track)
        self.ready.emit()

    def _on_status(self, status):
        if status in (Status.LoadedMedia, Status.BufferedMedia) and self.clip and not self.is_ready:
            self._start()

    def _on_position(self, pos: int):
        """Some files ignore a seek made right after opening; repeat it until it sticks."""
        if not self._seek_to or not self.is_ready:
            return
        if abs(pos - self._seek_to) < 3000:
            self._seek_to = 0
        elif self._tries < 6 and time.monotonic() - self._last_try > 0.4:
            self._tries += 1
            self._last_try = time.monotonic()
            self.player.setPosition(self._seek_to)
        elif self._tries >= 6:
            self._seek_to = 0


class PlayerCore(QObject):
    position_changed = pyqtSignal(int)      # inside the current clip, ms
    clip_changed = pyqtSignal()             # another clip started, or none is left
    clips_changed = pyqtSignal()            # list, order, lengths or cuts
    state_changed = pyqtSignal(bool)
    tracks_changed = pyqtSignal()
    finished = pyqtSignal()
    leaving_clip = pyqtSignal()             # last chance to read the current position
    failed = pyqtSignal(str)

    PRELOAD_MS = 10000

    def __init__(self, view: QStackedWidget, parent=None):
        super().__init__(parent)
        self.view = view
        self.clips: List[VideoClip] = []
        self.index = -1
        self.joined = True
        self.loop = "none"
        self.volume, self.muted, self.rate = 100, False, 1.0
        self.boost = create_boost()
        self.max_volume = 300 if self.boost else 100
        self._ignore_out = False
        self._advancing = False
        self.decks = [Deck(self), Deck(self)]
        for deck in self.decks:
            view.addWidget(deck.surface)
            p = deck.player
            p.positionChanged.connect(lambda pos, d=deck: self._on_position(d, pos))
            p.durationChanged.connect(lambda ms, d=deck: self._on_duration(d, ms))
            p.mediaStatusChanged.connect(lambda s, d=deck: self._on_status(d, s))
            p.playbackStateChanged.connect(lambda s, d=deck: self._on_state(d))
            p.tracksChanged.connect(lambda d=deck: d is self.deck and self.tracks_changed.emit())
            p.errorOccurred.connect(lambda e, text, d=deck: self._on_error(d, text))
        self.deck, self.spare = self.decks
        self._cut_timer = QTimer(self, singleShot=True, timerType=Qt.TimerType.PreciseTimer)
        self._cut_timer.timeout.connect(self._check_cut_out)

    # ---- the list -------------------------------------------------------

    @property
    def clip(self) -> Optional[VideoClip]:
        return self.clips[self.index] if 0 <= self.index < len(self.clips) else None

    def set_clips(self, clips: List[VideoClip], index: int = 0, position: int = 0, joined: bool = True):
        if self.clip:
            self.leaving_clip.emit()
        self.clips, self.joined, self.index = list(clips), joined, -1
        self.clips_changed.emit()
        self.load(index, position)

    def append(self, clips: List[VideoClip]):
        self.clips += clips
        self.clips_changed.emit()
        if self.index < 0 and self.clips:
            self.load(0)

    def reorder(self, clips: List[VideoClip]):
        current = self.clip
        self.clips = list(clips)
        self.index = self.clips.index(current) if current in self.clips else -1
        self.clips_changed.emit()

    def remove(self, i: int):
        if not 0 <= i < len(self.clips):
            return
        was_current = i == self.index
        if was_current:
            self.leaving_clip.emit()
        self.clips.pop(i)
        if i < self.index:
            self.index -= 1
        if not self.clips:
            self.index = -1
            self._close_decks()
            self.clip_changed.emit()
        elif was_current:
            i = min(i, len(self.clips) - 1)
            self.index = -1
            self.load(i)
        self.clips_changed.emit()

    def clear(self):
        if self.clip:
            self.leaving_clip.emit()
        self.clips, self.index = [], -1
        self._close_decks()
        self.clips_changed.emit()
        self.clip_changed.emit()

    def _close_decks(self):
        self._cut_timer.stop()
        for d in self.decks:
            d.close()
        self.state_changed.emit(False)

    # ---- moving around --------------------------------------------------

    def load(self, index: int, position: int = 0, play: bool = True):
        if not 0 <= index < len(self.clips):
            return
        if self.clip and index != self.index:
            self.leaving_clip.emit()
        self.index = index
        clip = self.clips[index]
        self._ignore_out = bool(clip.is_cut and position >= clip.end_ms)
        position = position or clip.start_ms
        if self.spare.clip is clip and self.spare.is_ready and position == clip.start_ms:
            old, self.deck, self.spare = self.deck, self.spare, self.deck
            if play:
                self.deck.player.play()
            self.view.setCurrentWidget(self.deck.surface)
            old.close()
        else:
            self.deck.open(clip, position, play)
            self.view.setCurrentWidget(self.deck.surface)
        if self.boost:
            self.boost.new_clip()
        self._apply_sound()
        self.set_rate(self.rate)
        self.clip_changed.emit()
        self.tracks_changed.emit()
        self.position_changed.emit(position)

    def next(self):
        if self.index + 1 < len(self.clips):
            self.load(self.index + 1)

    def previous(self):
        clip = self.clip
        if clip and (self.position() - clip.start_ms > 4000 or self.index == 0):
            self.seek(clip.start_ms)
        elif self.index > 0:
            self.load(self.index - 1)

    def position(self) -> int:
        return self.deck.position() if self.clip else 0

    def seek(self, ms: int):
        clip = self.clip
        if not clip:
            return
        ms = max(0, min(ms, max(0, clip.duration_ms - 200)) if clip.duration_ms else ms)
        # Someone looking for a better cut point must be able to watch past the current one.
        self._ignore_out = bool(clip.is_cut and ms >= clip.end_ms)
        self.deck.seek(ms)
        self.position_changed.emit(ms)

    def skip(self, delta_ms: int):
        if self.clip:
            start, length = self.timeline_origin(), self.timeline_length()
            self.seek_timeline(max(0, min(length - 200, start + self.position() + delta_ms)))

    # ---- the timeline: every clip end to end when joined, else just this one ----

    def timeline_origin(self) -> int:
        return sum(c.duration_ms for c in self.clips[:self.index]) if self.joined and self.index > 0 else 0

    def timeline_length(self) -> int:
        if self.joined:
            return sum(c.duration_ms for c in self.clips)
        return self.clip.duration_ms if self.clip else 0

    def timeline_segments(self) -> List[Tuple[int, int, int, int]]:
        """(start, length, cut in, cut out) of each clip on the timeline."""
        out, at = [], 0
        for c in self.clips if self.joined else [self.clip] if self.clip else []:
            out.append((at, c.duration_ms, c.start_ms, c.end_ms or c.duration_ms))
            at += c.duration_ms
        return out

    def seek_timeline(self, ms: int):
        if not self.clip:
            return
        if not self.joined:
            self.seek(ms)
            return
        at = 0
        for i, c in enumerate(self.clips):
            if ms < at + c.duration_ms or i == len(self.clips) - 1:
                local = max(0, ms - at)
                if i == self.index:
                    self.seek(local)
                else:
                    self.load(i, max(1, local), play=self.is_playing())
                return
            at += c.duration_ms

    # ---- controls -------------------------------------------------------

    def is_playing(self) -> bool:
        return bool(self.clip) and self.deck.is_playing()

    def play(self):
        if self.clip:
            if self.deck.clip is None or self.deck.player.mediaStatus() == Status.EndOfMedia:
                self.load(self.index)
            elif not self.deck.is_ready:
                self.deck._play_when_ready = True
            else:
                self.deck.player.play()

    def pause(self):
        if not self.deck.is_ready:
            self.deck._play_when_ready = False
        elif self.clip:
            self.deck.player.pause()

    def toggle(self):
        self.pause() if self.is_playing() else self.play()

    def set_volume(self, level: int):
        self.volume = max(0, min(self.max_volume, level))
        self._apply_sound()

    def set_muted(self, muted: bool):
        self.muted = muted
        self._apply_sound()

    def _apply_sound(self):
        level = self.volume / 100.0
        amplified = bool(self.boost) and self.boost.takes_over(0.0 if self.muted else level)
        for d in self.decks:
            d.audio.setVolume(0.0 if amplified else min(1.0, level))
            d.audio.setMuted(self.muted)
            d.send_sound_to(self.boost.amplifier if amplified and d is self.deck else None)

    def set_rate(self, rate: float):
        self.rate = max(0.25, min(3.0, rate))
        self.deck.player.setPlaybackRate(self.rate)
        if self.boost and hasattr(self.boost, "amplifier"):
            self.boost.amplifier.speed = self.rate

    def shutdown(self):
        self.clear()
        for d in self.decks:
            d.send_sound_to(None)
        if self.boost:
            self.boost.close()

    def set_aspect_mode(self, mode):
        for d in self.decks:
            d.surface.setAspectRatioMode(mode)

    def audio_tracks(self) -> List[str]:
        names = []
        for i, meta in enumerate(self.deck.player.audioTracks()):
            language = meta.stringValue(QMediaMetaData.Key.Language)
            title = meta.stringValue(QMediaMetaData.Key.Title)
            names.append(" · ".join(x for x in (language, title) if x) or f"Track {i + 1}")
        return names

    def set_audio_track(self, i: int):
        if self.clip:
            self.clip.audio_track = i
            self.deck.player.setActiveAudioTrack(i)

    # ---- cuts -----------------------------------------------------------

    def set_cut_in(self) -> bool:
        clip, pos = self.clip, self.position()
        if not clip or pos >= clip.end_ms:
            return False
        clip.start_ms = pos
        self.clips_changed.emit()
        return True

    def set_cut_out(self) -> bool:
        clip, pos = self.clip, self.position()
        if not clip or pos <= clip.start_ms:
            return False
        clip.end_ms = pos
        self._ignore_out = True      # stay here instead of jumping away from the point just chosen
        self.clips_changed.emit()
        return True

    def reset_cuts(self):
        if self.clip:
            self.clip.start_ms, self.clip.end_ms = 0, self.clip.duration_ms
            self.clips_changed.emit()

    # ---- events from the players ----------------------------------------

    def _on_state(self, deck):
        if deck is self.deck:
            self.state_changed.emit(self.is_playing())

    def _on_duration(self, deck, ms: int):
        clip = deck.clip
        if clip and ms > 0 and abs(clip.duration_ms - ms) > 200:
            clip.set_duration(ms)
            self.clips_changed.emit()

    def _on_position(self, deck, pos: int):
        if deck is not self.deck or not self.clip or not deck.is_ready:
            return
        if deck.seeking_to and abs(pos - deck.seeking_to) > 3000:
            return      # still showing the old place while the seek lands
        self.position_changed.emit(pos)
        clip = self.clip
        left = (clip.end_ms or clip.duration_ms) - pos
        if clip.is_cut and clip.end_ms < clip.duration_ms and not self._ignore_out:
            if left <= 0:
                self._advance()
                return
            if left < 400 and self.is_playing() and not self._cut_timer.isActive():
                self._cut_timer.start(max(1, int(left / self.rate)))
        if left < self.PRELOAD_MS and self.is_playing():
            self._prepare_next()

    def _prepare_next(self):
        if self.loop == "one" or self.index + 1 >= len(self.clips):
            return
        upcoming = self.clips[self.index + 1]
        if self.spare.clip is not upcoming:
            self.spare.open(upcoming, upcoming.start_ms, play=False)

    def _check_cut_out(self):
        clip = self.clip
        if clip and self.is_playing() and clip.end_ms < clip.duration_ms and not self._ignore_out:
            left = clip.end_ms - self.deck.player.position()
            if left <= 60:
                self._advance()

    def _on_status(self, deck, status):
        if deck is self.deck and status == Status.EndOfMedia and deck.is_ready:
            self._advance()

    def _advance(self):
        """The clip is over. Never open the next one from inside a player signal: the
        backend is mid-transition and can silently drop it, freezing on the last frame."""
        if not self._advancing:
            self._advancing = True
            QTimer.singleShot(0, self._do_advance)

    def _do_advance(self):
        self._advancing = False
        if not self.clip:
            return
        if self.loop == "one":
            self.load(self.index)
        elif self.index + 1 < len(self.clips):
            self.load(self.index + 1)
        elif self.loop == "all":
            self.load(0)
        else:
            self.leaving_clip.emit()
            if self.deck.player.playbackState() == State.PlayingState:
                self.deck.player.pause()
            self.state_changed.emit(False)
            self.finished.emit()

    def _on_error(self, deck, text: str):
        if deck.clip and text:
            log(f"playback: {text}")
            if deck is self.deck:
                self.failed.emit(text)
