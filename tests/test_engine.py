import os
import tempfile
import unittest
from pathlib import Path

from tests.util import make_video
from src import engine as E
from src.media import decode_tolerant, open_media, probe
from src.models import VideoClip


def clip(path, start=0, end=None):
    c = VideoClip(path)
    c.set_duration(probe(path).duration_ms)
    c.start_ms = start
    if end:
        c.end_ms = end
    return c


def look(path):
    """[(time, mean RGB)] for every frame, plus audio length and dominant tone per second."""
    import numpy as np
    with open_media(path) as c:
        frames = [(f.time, tuple(f.to_ndarray(format="rgb24")[80:100, 150:170].mean((0, 1)))) for f in c.decode(video=0)]
    with open_media(path) as c:
        sound = np.concatenate([f.to_ndarray()[0] for f in c.decode(audio=0)])
        rate = c.streams.audio[0].rate
    tones = []
    for s in range(len(sound) // rate):
        spectrum = abs(np.fft.rfft(sound[s * rate:(s + 1) * rate]))
        tones.append(int(spectrum.argmax()) if spectrum.max() > 50 else 0)
    return frames, len(sound) / rate, tones


def is_red(rgb):
    return rgb[0] > 150 and rgb[2] < 100


class Export(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["NARSIL_SOFTWARE_ENCODER"] = "1"
        cls.dir = Path(tempfile.mkdtemp())
        cls.red = make_video(cls.dir / "red.mp4", 4, color=(220, 30, 30), tone=440)
        cls.blue = make_video(cls.dir / "blue.mp4", 4, color=(30, 30, 220), tone=880)
        cls.big = make_video(cls.dir / "big.mp4", 3, size=(480, 360), fps=30, color=(30, 30, 220), tone=880, rate=44100)
        cls.mute = make_video(cls.dir / "mute.mp4", 2, color=(30, 220, 30), audio=False)

    def out(self):
        return str(Path(tempfile.mkdtemp()) / "out.mp4")

    def test_same_format_is_copied_without_reencoding(self):
        clips = [clip(self.red), clip(self.blue)]
        self.assertTrue(E.can_join_losslessly(clips) and E.cuts_fall_on_keyframes(clips))
        out = self.out()
        starts = E.export(clips, out, lossless=True)
        frames, sound, tones = look(out)
        self.assertEqual(len(frames), 200)
        self.assertAlmostEqual(starts[1], 4.0, delta=0.1)
        times = [t for t, _ in frames]
        self.assertEqual(times, sorted(set(times)))
        self.assertTrue(is_red(frames[99][1]) and not is_red(frames[100][1]))
        self.assertEqual((tones[1], tones[6]), (440, 880))

    def test_copy_with_cuts_on_keyframes(self):
        clips = [clip(self.red, 1000, 3000), clip(self.blue, 2000, 4000)]
        self.assertTrue(E.cuts_fall_on_keyframes(clips))
        out = self.out()
        E.export(clips, out, lossless=True)
        frames, _, _ = look(out)
        self.assertAlmostEqual(len(frames), 100, delta=2)

    def test_exact_cut_between_keyframes(self):
        clips = [clip(self.red, 1400, 2400), clip(self.blue, 520, 1520)]
        self.assertFalse(E.cuts_fall_on_keyframes(clips))
        out = self.out()
        starts = E.export(clips, out, lossless=False)
        frames, sound, tones = look(out)
        self.assertEqual((len(frames), starts), (50, [0.0, 1.0]))
        self.assertTrue(is_red(frames[24][1]) and not is_red(frames[25][1]))
        self.assertAlmostEqual(sound, 2.0, delta=0.05)
        self.assertEqual(tones[0], 440)

    def test_mixed_formats_get_one_size_and_rate(self):
        clips = [clip(self.red), clip(self.big), clip(self.mute)]
        self.assertFalse(E.can_join_losslessly(clips))
        out = self.out()
        E.export(clips, out, lossless=False)
        info = probe(out)
        frames, sound, tones = look(out)
        self.assertEqual((info.width, info.height, round(info.fps)), (480, 360, 30))
        self.assertAlmostEqual(info.duration_ms, 9000, delta=80)
        self.assertAlmostEqual(sound, 9.0, delta=0.1)
        self.assertEqual((tones[1], tones[5], tones[8]), (440, 880, 0))

    def test_unreadable_packets_are_stepped_over(self):
        import av
        from types import SimpleNamespace as Fake

        def packet(result):
            def decode():
                if result is None:
                    raise av.error.InvalidDataError(1, "Invalid data")
                return [result]
            return Fake(decode=decode)
        source = Fake(name="rip.avi", demux=lambda stream: map(packet, [None, "a", None, None, "b"]))
        self.assertEqual(list(decode_tolerant(source, None)), ["a", "b"])

    def test_never_overwrites_a_source(self):
        with self.assertRaisesRegex(RuntimeError, "different name"):
            E.export([clip(self.red)], self.red, lossless=True)

    def test_cancel_leaves_nothing_behind(self):
        out = self.out()
        with self.assertRaises(E.ExportCancelled):
            E.export([clip(self.red)], out, False, cancelled=lambda: True)
        self.assertEqual(os.listdir(os.path.dirname(out)), [])

    def test_subtitles_move_with_their_clips(self):
        a, b = clip(self.red, 1000, 3000), clip(self.blue, 500, 2500)
        cues = [{"start": 600, "end": 900, "text": "x"}, {"start": 1500, "end": 1900, "text": "y"}]
        joined = E.joined_cues([a, b], [0.0, 2.0], lambda c: cues)
        self.assertEqual([(c["start"], c["end"], c["text"]) for c in joined],
                         [(500, 900, "y"), (2100, 2400, "x"), (3000, 3400, "y")])


if __name__ == "__main__":
    unittest.main()
