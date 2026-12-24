"""The whole window, driven the way a person would, with generated films."""
import os
import tempfile
import time
import unittest
from pathlib import Path

from tests.util import make_video
from PyQt6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PyQt6.QtGui import QDropEvent, QShortcut
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

os.environ["NARSIL_UTORRENT_DIR"] = tempfile.mkdtemp()
os.environ["NARSIL_SOFTWARE_ENCODER"] = "1"
from src import theme                       # noqa: E402
from src import subtitles as subs           # noqa: E402
from src.export_dialog import ExportDialog  # noqa: E402
from src.library import Movie               # noqa: E402
from src.media import probe                 # noqa: E402
from src.store import file_key              # noqa: E402
from src.ui import MainWindow               # noqa: E402

app = QApplication.instance() or QApplication([])
theme.apply(app)


def wait_for(condition, seconds=8.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        QTest.qWait(10)
    return False


def srt(path, word, n=12):
    Path(path).write_text("".join(f"{i}\n00:00:{i // 2:02},{i % 2 * 500:03} --> 00:00:{i // 2:02},{i % 2 * 500 + 450:03}\n"
                                  f"{word} {i}\n\n" for i in range(n)))


class App(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.w = MainWindow(load_library=False)
        self.w.core.set_muted(True)
        self.w.resize(1200, 760)
        self.w.show()

    def tearDown(self):
        self.w.close()

    def film(self, name, seconds=3, **kw):
        folder = self.dir / name
        folder.mkdir(exist_ok=True)
        return make_video(folder / f"{name}.mp4", seconds, **kw)

    def movie(self, title, files, kind="movie"):
        return Movie(file_key(title), title, 2001, files, kind, search_title=title, folder=str(self.dir),
                     labels=[f"S01E0{i + 1}" for i in range(len(files))])

    def click(self, title, modifier=Qt.KeyboardModifier.NoModifier):
        grid, model = self.w.library.grid, self.w.library.model
        row = [m.title for m in model.shown].index(title)
        QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, modifier, grid.visualRect(model.index(row)).center())

    def playing(self):
        return self.w.core.is_playing() and self.w.core.deck.is_ready and self.w.core.position() > 0

    def test_click_plays_and_returns_when_finished(self):
        film = self.movie("Film", [self.film("Film", 2)])
        self.w.library.set_movies([film])
        self.click("Film")
        self.assertIs(self.w.pages.currentWidget(), self.w.player_page)
        self.assertTrue(wait_for(self.playing))
        self.assertTrue(wait_for(lambda: self.w.pages.currentWidget() is self.w.library))
        self.assertTrue(self.w.progress.seen(film.files[0]))
        self.assertEqual(self.w.progress.fraction(film), 0)

    def test_continue_where_left_off_and_start_over(self):
        path = self.film("Film", 60, fps=5)
        film = self.movie("Film", [path])
        self.w.library.set_movies([film])
        self.w.progress.record(path, 30000, probe(path).duration_ms)
        self.w.library.set_tab("continue")
        self.assertEqual(self.w.library.model.shown, [film])
        self.click("Film")
        self.assertTrue(wait_for(self.playing))
        self.assertTrue(wait_for(lambda: self.w.core.deck.player.position() >= 29000))
        self.assertIn("0:30", self.w.hud.label.text())
        self.w.hud.button.click()
        self.assertTrue(wait_for(lambda: 0 < self.w.core.deck.player.position() < 5000))

    def test_series_opens_episodes_and_plays_on(self):
        show = self.movie("Show", [self.film(f"e{i}", 2) for i in range(3)], "series")
        self.w.library.set_movies([show])
        self.click("Show")
        self.assertIs(self.w.library.currentWidget(), self.w.library.series)
        self.w.library.series.play.emit(show, 1)
        self.assertEqual((self.w.core.index, self.w.core.joined), (1, False))
        self.assertTrue(wait_for(lambda: self.w.core.index == 2))
        self.w.show_library()
        self.assertEqual(self.w.progress.next_episode(show), 2)

    def test_picked_films_join_in_the_order_picked(self):
        a, b = self.movie("A", [self.film("A")]), self.movie("B", [self.film("B")])
        self.w.library.set_movies([a, b])
        ctrl = Qt.KeyboardModifier.ControlModifier
        self.click("B", ctrl)
        self.click("A", ctrl)
        self.assertEqual([m.title for m in self.w.library.selected()], ["B", "A"])
        self.w.library.play_joined.emit(self.w.library.selected())
        self.assertEqual([c.title for c in self.w.core.clips], ["B", "A"])
        self.assertAlmostEqual(self.w.core.timeline_length(), 6000, delta=150)

    def test_existing_subtitles_appear_by_themselves(self):
        path = self.film("Film", 5)
        srt(path.replace(".mp4", ".en.srt"), "Hello")
        self.w.open_files([path])
        self.assertTrue(wait_for(lambda: self.w.subtitle_view.text.startswith("Hello")))
        self.w.toggle_subtitles()
        self.assertEqual(self.w.subtitle_view.text, "")
        self.w.toggle_subtitles()
        self.w._fill_subtitles()
        self.assertIn("English (file)", [a.text() for a in self.w.menu_subs.actions()])

    def test_chosen_language_carries_on_into_the_next_clip(self):
        paths = [self.film("one", 5), self.film("two", 5)]
        for p, word in zip(paths, ("Un", "Deux")):
            srt(p.replace(".mp4", ".fr.srt"), word)
            srt(p.replace(".mp4", ".en.srt"), "English")
        self.w.open_files(paths)
        self.assertTrue(wait_for(self.playing))
        self.w.request_subtitles("fr")
        self.assertTrue(wait_for(lambda: self.w.subtitle_view.text.startswith("Un")))
        self.assertTrue(wait_for(lambda: paths[1] in self.w.tracks), "next clip should be prepared early")
        self.w.core.seek_timeline(6000)
        self.assertTrue(wait_for(lambda: self.w.subtitle_view.text.startswith("Deux")))

    def test_lines_stream_in_while_generating(self):
        path = self.film("Film", 5)
        original = subs.SubtitleWorker._produce

        def produce(worker):
            for i in range(4):
                worker.cues_ready.emit([{"start": 0, "end": 5000, "text": "first"}] if i == 0 else [])
                time.sleep(0.15)
            return [{"start": 0, "end": 5000, "text": "final"}]
        subs.SubtitleWorker._produce = produce
        try:
            self.w.open_files([path])
            self.w.request_subtitles("en")
            self.assertTrue(wait_for(lambda: self.w.subtitle_view.text == "first"))
            self.assertIsNotNone(self.w.worker)
            self.assertTrue(wait_for(lambda: self.w.subtitle_view.text == "final"))
            self.w.request_subtitles("en")
            self.w.stop_generating()
            self.assertIsNone(self.w.worker)
        finally:
            subs.SubtitleWorker._produce = original

    def test_full_screen_moves_the_controls_and_back(self):
        self.w.open_files([self.film("Film", 5)])
        wait_for(self.playing)
        self.w.toggle_fullscreen()
        self.assertTrue(self.w.isFullScreen() and self.w.fs_controls.isAncestorOf(self.w.bar))
        self.w._mouse_moved = 0
        self.w._on_tick()
        self.assertFalse(self.w.fs_controls.isVisible())
        self.assertTrue(self.w._cursor_hidden)
        self.w._mouse_moved = time.monotonic()
        self.w._on_tick()
        self.assertTrue(self.w.fs_controls.isVisible())
        self.assertFalse(self.w._cursor_hidden)
        self.w._escape()
        self.assertFalse(self.w.isFullScreen())
        self.assertTrue(self.w.player_page.isAncestorOf(self.w.bar) and self.w.bar.isVisible())

    def test_dropping_files(self):
        a, b = self.film("A"), self.film("B")

        def drop(*paths):
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(p) for p in paths])
            event = QDropEvent(QPointF(50, 50), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                               Qt.KeyboardModifier.NoModifier)
            self.w.eventFilter(self.w, event)
            QTest.qWait(30)
        drop(a)
        drop(b)
        self.assertEqual([c.path for c in self.w.core.clips], [a, b])
        srt(self.dir / "x.srt", "Dropped")
        drop(str(self.dir / "x.srt"))
        self.assertEqual(self.w.tracks[a].label, "Your file")

    def test_join_dialog_saves_video_and_subtitles(self):
        self.w.open_files([self.film("A"), self.film("B")])
        for c in self.w.core.clips:
            self.w.tracks[c.path] = subs.SubtitleTrack([{"start": 500, "end": 900, "text": c.title or "x"}])
        d = ExportDialog(self.w.core.clips, self.w._cues_for, self.w)
        self.assertTrue(wait_for(d.fast.isChecked))
        d.path.setText(str(self.dir / "joined"))
        d.start()
        self.assertTrue(wait_for(lambda: d.result() == 1), d.status.text())
        self.assertAlmostEqual(probe(d.result_path).duration_ms, 6000, delta=150)
        saved = subs.parse_subtitle_file(str(self.dir / "joined.srt"))
        self.assertEqual(saved[0]["start"], 500)
        self.assertAlmostEqual(saved[1]["start"], 3500, delta=100)

    def test_keys(self):
        self.w.open_files([self.film("A", 5), self.film("B", 5)])
        wait_for(self.playing)
        page = self.w.player_page
        QTest.keyClick(page, Qt.Key.Key_Space)
        self.assertFalse(self.w.core.is_playing())
        QTest.keyClick(page, Qt.Key.Key_M)
        self.assertFalse(self.w.core.muted)
        QTest.keyClick(page, Qt.Key.Key_M)
        self.w.core.seek(1500)
        QTest.keyClick(page, Qt.Key.Key_I)
        self.assertEqual(self.w.core.clip.start_ms, 1500)
        QTest.keyClick(page, Qt.Key.Key_R)
        self.assertEqual(self.w.core.clip.start_ms, 0)
        QTest.keyClick(page, Qt.Key.Key_N)
        self.assertEqual(self.w.core.index, 1)
        QTest.keyClick(page, Qt.Key.Key_Backspace)
        self.assertIs(self.w.pages.currentWidget(), self.w.library)

    def test_m_only_mutes_and_only_once_per_press(self):
        self.w.open_files([self.film("A", 5)])
        wait_for(self.playing)
        before = (self.w.geometry(), self.w.windowState(), self.w.core.volume, self.w.core.is_playing())
        muted = self.w.core.muted
        QTest.keyClick(self.w.player_page, Qt.Key.Key_M)
        self.assertNotEqual(self.w.core.muted, muted)
        self.assertEqual((self.w.geometry(), self.w.windowState(), self.w.core.volume, self.w.core.is_playing()), before)
        keys = {s.key().toString(): s.autoRepeat() for s in self.w.findChildren(QShortcut)}
        self.assertFalse(keys["M"] or keys["Space"] or keys["F"])
        self.assertTrue(keys["Up"] and keys["Left"])

    def test_empty_library_explains_itself(self):
        self.w.library.set_movies([])
        self.assertTrue(self.w.library.empty.isVisible())
        self.assertIn("uTorrent", self.w.library.empty_title.text())
        self.assertEqual(self.w.library.mapToGlobal(QPoint(0, 0)).x(), self.w.pages.mapToGlobal(QPoint(0, 0)).x())


if __name__ == "__main__":
    unittest.main()
