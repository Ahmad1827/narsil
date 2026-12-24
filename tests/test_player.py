import tempfile
import time
import unittest
from pathlib import Path

from tests.util import make_video
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QStackedWidget

from src.media import probe
from src.models import VideoClip
from src.player import PlayerCore

app = QApplication.instance() or QApplication([])


def wait_for(condition, seconds=8.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        QTest.qWait(10)
    return False


class Playback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        d = Path(tempfile.mkdtemp())
        cls.paths = [make_video(d / f"{n}.mp4", 2, color=c)
                     for n, c in (("a", (220, 30, 30)), ("b", (30, 220, 30)), ("c", (30, 30, 220)))]

    def setUp(self):
        self.view = QStackedWidget()
        self.view.show()
        self.core = PlayerCore(self.view)
        self.core.set_muted(True)
        self.events = []
        self.core.clip_changed.connect(lambda: self.events.append((time.monotonic(), self.core.index)))
        self.done = []
        self.core.finished.connect(lambda: self.done.append(time.monotonic()))

    def tearDown(self):
        self.core.clear()

    def clips(self):
        out = []
        for p in self.paths:
            c = VideoClip(p)
            c.set_duration(probe(p).duration_ms)
            out.append(c)
        return out

    def test_joined_clips_run_together(self):
        self.core.set_clips(self.clips())
        self.assertEqual(self.core.timeline_length(), sum(c.duration_ms for c in self.core.clips))
        swapped = []
        self.core.clip_changed.connect(lambda: swapped.append(self.core.deck.is_ready))
        self.assertTrue(wait_for(lambda: self.done, 12))
        self.assertEqual([i for _, i in self.events], [0, 1, 2])
        self.assertEqual(swapped, [True, True], "next clip should already be open when it is needed")
        # Six seconds of film should take about six seconds, without a pause at each join.
        self.assertLess(self.done[0] - self.events[0][0], 7.0)

    def test_playback_respects_cuts(self):
        clips = self.clips()[:2]
        clips[0].start_ms, clips[0].end_ms = 500, 1200
        clips[1].start_ms = 1000
        self.core.set_clips(clips)
        self.assertGreaterEqual(self.core.position(), 500)
        self.assertTrue(wait_for(lambda: self.core.index == 1))
        self.assertGreaterEqual(self.core.position(), 900)
        self.assertTrue(wait_for(lambda: self.done))
        self.assertLess(self.done[0] - self.events[0][0], 3.0)

    def test_seek_lands_in_the_right_clip(self):
        self.core.set_clips(self.clips())
        wait_for(lambda: self.core.is_playing() and self.core.deck.is_ready)
        first = self.core.clips[0].duration_ms
        self.core.seek_timeline(first + 700)
        self.assertEqual(self.core.index, 1)
        self.assertTrue(wait_for(lambda: self.core.deck.player.position() >= 650))
        self.assertLess(self.core.deck.player.position(), 1500)
        self.core.pause()
        self.core.seek_timeline(300)
        self.assertEqual(self.core.index, 0)
        QTest.qWait(200)
        self.assertFalse(self.core.is_playing(), "seeking while paused must stay paused")

    def test_setting_cut_out_does_not_jump_away(self):
        self.core.set_clips(self.clips()[:2])
        wait_for(lambda: self.core.position() > 600)
        self.assertTrue(self.core.set_cut_out())
        QTest.qWait(300)
        self.assertEqual(self.core.index, 0)
        self.core.reset_cuts()
        self.assertFalse(self.core.clip.is_cut)

    def test_separate_episodes_have_their_own_timeline(self):
        self.core.set_clips(self.clips(), index=1, joined=False)
        self.assertEqual(self.core.timeline_origin(), 0)
        self.assertEqual(self.core.timeline_length(), self.core.clips[1].duration_ms)

    def test_reorder_and_remove_keep_the_current_clip(self):
        self.core.set_clips(self.clips(), index=1)
        current = self.core.clip
        a, b, c = self.core.clips
        self.core.reorder([c, a, b])
        self.assertIs(self.core.clip, current)
        self.core.remove(0)
        self.assertIs(self.core.clip, current)
        self.core.remove(self.core.index)
        self.assertIs(self.core.clip, a)
        self.core.remove(0)
        self.assertIsNone(self.core.clip)

    def test_can_play_again_after_the_end(self):
        self.core.set_clips(self.clips()[:1], position=1500)
        self.assertTrue(wait_for(lambda: self.done))
        self.core.play()
        self.assertTrue(wait_for(lambda: 100 < self.core.position() < 1000))

    def test_missing_file_reports_an_error(self):
        errors = []
        self.core.failed.connect(errors.append)
        self.core.set_clips([VideoClip("/nowhere/x.mp4")])
        self.assertTrue(wait_for(lambda: errors, 4))


if __name__ == "__main__":
    unittest.main()
