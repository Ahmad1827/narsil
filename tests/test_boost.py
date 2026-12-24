import unittest

from tests.util import make_video     # noqa: F401  (sets up the isolated environment)
import numpy as np

from PyQt6.QtCore import QByteArray
from PyQt6.QtMultimedia import QAudioBuffer, QAudioFormat, QMediaDevices
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from src.boost import Limiter, Tempo, _Amplifier

RATE = 48000


def tone(seconds, level, hz=440):
    t = np.arange(int(seconds * RATE)) / RATE
    return np.repeat((level * np.sin(2 * np.pi * hz * t)).astype(np.float32)[:, None], 2, axis=1)


def in_blocks(process, samples, size=1024):
    return np.concatenate([process(samples[i:i + size]) for i in range(0, len(samples), size)])


class LimiterTest(unittest.TestCase):
    def test_quiet_sound_gets_the_whole_boost(self):
        limiter = Limiter()
        out = in_blocks(lambda s: limiter.process(s, 3.0, RATE), tone(1, 0.1))
        self.assertAlmostEqual(float(np.abs(out[RATE // 2:]).max()), 0.3, delta=0.005)

    def test_loud_sound_never_goes_over_full_scale(self):
        limiter = Limiter()
        out = in_blocks(lambda s: limiter.process(s, 3.0, RATE), np.concatenate([tone(.5, .05), tone(.5, 1.0)]))
        self.assertLessEqual(float(np.abs(out).max()), 1.0)
        # Turned down as a whole rather than flattened: still a clean tone.
        spectrum = np.abs(np.fft.rfft(out[-RATE // 4:, 0]))
        fundamental = spectrum.argmax()
        self.assertLess(spectrum[fundamental * 3 - 2:fundamental * 3 + 3].max(), spectrum[fundamental] * 0.01)

    def test_boost_returns_after_a_bang(self):
        limiter = Limiter()
        out = in_blocks(lambda s: limiter.process(s, 2.0, RATE), np.concatenate([tone(.3, 1.0), tone(2, .1)]))
        self.assertAlmostEqual(float(np.abs(out[-RATE // 4:]).max()), 0.2, delta=0.01)

    def test_volume_changes_without_a_click(self):
        limiter = Limiter()
        steady = np.full((4096, 2), 0.2, np.float32)
        out = np.concatenate([limiter.process(steady, 1.0, RATE), limiter.process(steady, 3.0, RATE)])
        self.assertLess(float(np.abs(np.diff(out[:, 0])).max()), 0.01)

    def test_zero_is_silence(self):
        limiter = Limiter()
        limiter.process(tone(.1, .5), 0.0, RATE)
        self.assertEqual(float(np.abs(limiter.process(tone(.1, .5), 0.0, RATE)).max()), 0.0)


class AmplifierTest(unittest.TestCase):
    """Runs against the real sound device, silently."""

    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        if QMediaDevices.defaultAudioOutput().isNull():
            self.skipTest("no sound device")
        self.form = QAudioFormat()
        self.form.setSampleRate(RATE)
        self.form.setChannelCount(2)
        self.form.setSampleFormat(QAudioFormat.SampleFormat.Float)
        self.amplifier = _Amplifier()
        self.amplifier.gain = 0.0
        self.addCleanup(self.amplifier._stop)

    def buffer(self, start_ms):
        return QAudioBuffer(QByteArray(tone(1024 / RATE, 0.5).tobytes()), self.form, int(start_ms * 1000))

    def test_seeking_keeps_the_same_output(self):
        self.amplifier.receive(self.buffer(0))
        out = self.amplifier._out
        self.assertIsNotNone(out)
        for i in range(60):
            self.amplifier.receive(self.buffer(10000 * (i % 7) + 5000))
            QTest.qWait(5)
        self.assertIs(self.amplifier._out, out)
        self.assertLessEqual(self.amplifier._queued_ms(), self.amplifier.TOO_MUCH_MS + 25)

    def test_an_error_does_not_escape(self):
        self.amplifier.receive(self.buffer(0))
        self.amplifier._limiter = None
        self.amplifier.receive(self.buffer(22))
        self.assertIsNone(self.amplifier._sink)
        self.amplifier._limiter = Limiter()
        self.amplifier.receive(self.buffer(43))
        self.assertIsNotNone(self.amplifier._sink)


class TempoTest(unittest.TestCase):
    def test_changes_length_but_not_pitch(self):
        for speed in (0.25, 0.75, 1.5, 2.0):
            stretch = Tempo(speed, RATE)
            out = in_blocks(stretch.process, tone(4, 0.5))
            self.assertAlmostEqual(len(out) / RATE, 4 / speed, delta=0.25, msg=speed)
            middle = out[len(out) // 2:len(out) // 2 + RATE, 0]
            self.assertAlmostEqual(int(np.abs(np.fft.rfft(middle)).argmax()), 440, delta=4, msg=speed)


if __name__ == "__main__":
    unittest.main()
