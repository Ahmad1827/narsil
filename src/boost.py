"""Volume above 100%.

Qt stops at 100%, so anything louder has to happen outside it: on Linux the
sound server turns this program's stream up, on Windows the decoded sound is
taken from the player, amplified here and played by us.
"""
import ctypes
import math
import os
import sys

from PyQt6.QtCore import QObject, QThread, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtMultimedia import QAudio, QAudioBuffer, QAudioFormat, QAudioSink, QMediaDevices, QMediaPlayer

from src.store import log

PA_CONTEXT_READY = 4
PA_SUBSCRIPTION_MASK_SINK_INPUT = 0x0004
PA_SUBSCRIPTION_EVENT_SINK_INPUT = 0x0002
PA_SUBSCRIPTION_EVENT_FACILITY_MASK = 0x000F
PA_SUBSCRIPTION_EVENT_TYPE_MASK = 0x0030
PA_SUBSCRIPTION_EVENT_NEW = 0x0000
PA_CHANNELS_MAX = 32


class _SampleSpec(ctypes.Structure):
    _fields_ = [("format", ctypes.c_int), ("rate", ctypes.c_uint32), ("channels", ctypes.c_uint8)]


class _ChannelMap(ctypes.Structure):
    _fields_ = [("channels", ctypes.c_uint8), ("map", ctypes.c_int * PA_CHANNELS_MAX)]


class _CVolume(ctypes.Structure):
    _fields_ = [("channels", ctypes.c_uint8), ("values", ctypes.c_uint32 * PA_CHANNELS_MAX)]


class _SinkInputInfo(ctypes.Structure):
    _fields_ = [
        ("index", ctypes.c_uint32),
        ("name", ctypes.c_char_p),
        ("owner_module", ctypes.c_uint32),
        ("client", ctypes.c_uint32),
        ("sink", ctypes.c_uint32),
        ("sample_spec", _SampleSpec),
        ("channel_map", _ChannelMap),
        ("volume", _CVolume),
        ("buffer_usec", ctypes.c_uint64),
        ("sink_usec", ctypes.c_uint64),
        ("resample_method", ctypes.c_char_p),
        ("driver", ctypes.c_char_p),
        ("mute", ctypes.c_int),
        ("proplist", ctypes.c_void_p),
    ]


_STATE_CB = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)
_SUBSCRIBE_CB = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32, ctypes.c_void_p)
_SINK_INPUT_CB = ctypes.CFUNCTYPE(
    None, ctypes.c_void_p, ctypes.POINTER(_SinkInputInfo), ctypes.c_int, ctypes.c_void_p
)


class PulseBoost:
    """Amplifies this process's PulseAudio streams past 100%.

    QAudioOutput clamps its volume to 1.0, so anything louder has to be applied
    by the sound server on the stream itself.
    """

    def __init__(self):
        self._gain = 1.0
        self._pid = str(os.getpid()).encode()
        pa = self._pa = ctypes.CDLL("libpulse.so.0")

        vp = ctypes.c_void_p
        pa.pa_threaded_mainloop_new.restype = vp
        pa.pa_threaded_mainloop_get_api.restype = vp
        pa.pa_threaded_mainloop_get_api.argtypes = [vp]
        pa.pa_threaded_mainloop_start.argtypes = [vp]
        pa.pa_threaded_mainloop_lock.argtypes = [vp]
        pa.pa_threaded_mainloop_unlock.argtypes = [vp]
        pa.pa_context_new.restype = vp
        pa.pa_context_new.argtypes = [vp, ctypes.c_char_p]
        pa.pa_context_connect.argtypes = [vp, ctypes.c_char_p, ctypes.c_int, vp]
        pa.pa_context_get_state.argtypes = [vp]
        pa.pa_context_set_state_callback.argtypes = [vp, _STATE_CB, vp]
        pa.pa_context_set_subscribe_callback.argtypes = [vp, _SUBSCRIBE_CB, vp]
        pa.pa_context_subscribe.restype = vp
        pa.pa_context_subscribe.argtypes = [vp, ctypes.c_int, vp, vp]
        pa.pa_context_get_sink_input_info_list.restype = vp
        pa.pa_context_get_sink_input_info_list.argtypes = [vp, _SINK_INPUT_CB, vp]
        pa.pa_context_set_sink_input_volume.restype = vp
        pa.pa_context_set_sink_input_volume.argtypes = [
            vp, ctypes.c_uint32, ctypes.POINTER(_CVolume), vp, vp
        ]
        pa.pa_operation_unref.argtypes = [vp]
        pa.pa_proplist_gets.restype = ctypes.c_char_p
        pa.pa_proplist_gets.argtypes = [vp, ctypes.c_char_p]
        pa.pa_sw_volume_from_linear.restype = ctypes.c_uint32
        pa.pa_sw_volume_from_linear.argtypes = [ctypes.c_double]
        pa.pa_cvolume_set.restype = ctypes.POINTER(_CVolume)
        pa.pa_cvolume_set.argtypes = [ctypes.POINTER(_CVolume), ctypes.c_uint, ctypes.c_uint32]

        self._state_cb = _STATE_CB(self._on_state)
        self._subscribe_cb = _SUBSCRIBE_CB(self._on_event)
        self._sink_input_cb = _SINK_INPUT_CB(self._on_sink_input)

        self._loop = pa.pa_threaded_mainloop_new()
        if not self._loop:
            raise OSError("pa_threaded_mainloop_new failed")
        self._ctx = pa.pa_context_new(pa.pa_threaded_mainloop_get_api(self._loop), b"narsil-volume")
        if not self._ctx:
            raise OSError("pa_context_new failed")
        pa.pa_context_set_state_callback(self._ctx, self._state_cb, None)
        if pa.pa_context_connect(self._ctx, None, 0, None) < 0:
            raise OSError("pa_context_connect failed")
        if pa.pa_threaded_mainloop_start(self._loop) < 0:
            raise OSError("pa_threaded_mainloop_start failed")

    def takes_over(self, level: float) -> bool:
        """Applies what lies above 100%; Qt keeps playing the sound itself."""
        self.set_gain(max(1.0, level))
        return False

    def new_clip(self):
        pass

    def close(self):
        pass

    def set_gain(self, gain: float):
        self._gain = max(0.0, gain)
        pa = self._pa
        pa.pa_threaded_mainloop_lock(self._loop)
        try:
            self._apply()
        finally:
            pa.pa_threaded_mainloop_unlock(self._loop)

    def _unref(self, op):
        if op:
            self._pa.pa_operation_unref(op)

    def _apply(self):
        pa = self._pa
        if pa.pa_context_get_state(self._ctx) != PA_CONTEXT_READY:
            return
        self._unref(pa.pa_context_get_sink_input_info_list(self._ctx, self._sink_input_cb, None))

    def _on_state(self, ctx, _userdata):
        pa = self._pa
        if pa.pa_context_get_state(ctx) != PA_CONTEXT_READY:
            return
        pa.pa_context_set_subscribe_callback(ctx, self._subscribe_cb, None)
        self._unref(pa.pa_context_subscribe(ctx, PA_SUBSCRIPTION_MASK_SINK_INPUT, None, None))
        self._apply()

    def _on_event(self, _ctx, event, _index, _userdata):
        if (event & PA_SUBSCRIPTION_EVENT_FACILITY_MASK) != PA_SUBSCRIPTION_EVENT_SINK_INPUT:
            return
        if (event & PA_SUBSCRIPTION_EVENT_TYPE_MASK) == PA_SUBSCRIPTION_EVENT_NEW:
            self._apply()

    def _on_sink_input(self, ctx, info, eol, _userdata):
        if eol or not info:
            return
        i = info.contents
        pa = self._pa
        if not i.proplist or pa.pa_proplist_gets(i.proplist, b"application.process.id") != self._pid:
            return
        volume = _CVolume()
        pa.pa_cvolume_set(ctypes.byref(volume), i.volume.channels, pa.pa_sw_volume_from_linear(self._gain))
        self._unref(pa.pa_context_set_sink_input_volume(ctx, i.index, ctypes.byref(volume), None, None))


class Limiter:
    """Makes quiet sound louder without letting loud sound crackle.

    When a passage would go over full scale, it is turned down just enough and
    eased back up afterwards, so speech gets the whole boost and explosions don't distort.
    """

    CEILING = 0.95
    RELEASE_SECONDS = 0.3

    def __init__(self):
        self.gain = 1.0
        self.duck = 1.0

    def process(self, samples, gain: float, rate: int):
        """samples: float32 array (frames, channels). Returns the amplified copy."""
        import numpy as np
        frames = len(samples)
        if not frames:
            return samples
        peak = float(np.abs(samples).max()) * max(gain, self.gain)
        need = min(1.0, self.CEILING / peak) if peak > 0 else 1.0
        duck = need if need < self.duck else \
            self.duck + (need - self.duck) * (1 - math.exp(-frames / rate / self.RELEASE_SECONDS))
        before, after = self.gain * self.duck, gain * duck
        curve = np.full(frames, after, np.float32)
        ramp = min(frames, rate // 200)         # 5 ms: fast enough to catch a bang, slow enough not to click
        curve[:ramp] = np.linspace(before, after, ramp, dtype=np.float32)
        out = samples * curve[:, None]
        loud = np.abs(out)
        over = loud > self.CEILING              # only what slipped through during the ramp
        if over.any():
            room = 1.0 - self.CEILING
            out[over] = np.sign(out[over]) * (self.CEILING + room * np.tanh((loud[over] - self.CEILING) / room))
        self.gain, self.duck = gain, duck
        return out


class Tempo:
    """Keeps the pitch when playing faster or slower: Qt hands over the sound unstretched."""

    def __init__(self, speed: float, rate: int):
        import av
        self.speed, self.rate = speed, rate
        graph = self.graph = av.filter.Graph()
        nodes = [graph.add_abuffer(sample_rate=rate, format="flt", layout="stereo")]
        while speed < 0.5:
            nodes.append(graph.add("atempo", "0.5"))
            speed /= 0.5
        nodes += [graph.add("atempo", f"{speed:.4f}"), graph.add("aformat", "sample_fmts=flt:channel_layouts=stereo"),
                  graph.add("abuffersink")]
        graph.link_nodes(*nodes).configure()
        self._sent = 0

    def process(self, samples):
        import av
        import numpy as np
        frame = av.AudioFrame.from_ndarray(np.ascontiguousarray(samples).reshape(1, -1), format="flt", layout="stereo")
        frame.sample_rate, frame.pts = self.rate, self._sent
        self._sent += len(samples)
        self.graph.push(frame)
        out = []
        while True:
            try:
                out.append(self.graph.pull().to_ndarray().reshape(-1, 2))
            except (av.error.BlockingIOError, av.error.EOFError):
                return np.concatenate(out) if out else np.zeros((0, 2), np.float32)


class _Amplifier(QObject):
    """Receives sound on its own thread, so a busy window cannot interrupt it."""

    CUSHION_MS = 80         # about what Qt keeps queued itself, so speech stays as well in sync
    TOO_MUCH_MS = 170

    def __init__(self):
        super().__init__()
        self.gain = 1.0     # written by the window's thread, read here
        self.speed = 1.0
        self.device = None
        self._sink = self._out = self._timer = None
        self._limiter = Limiter()
        self._tempo = None
        self._held = []
        self._next_us = 0

    @pyqtSlot(QAudioBuffer)
    def receive(self, buffer: QAudioBuffer):
        self._guarded(self._take, buffer)

    def _guarded(self, step, *args):
        """An error that escapes a Qt slot closes the whole program; start the sound afresh instead."""
        try:
            step(*args)
        except Exception as e:
            log(f"boosted sound restarted: {e!r}")
            self._tempo = None
            self._stop()

    def _take(self, buffer: QAudioBuffer):
        import numpy as np
        frames = buffer.frameCount()
        if not frames:
            return
        form = buffer.format()
        if not self._ready(form):
            return
        rate = form.sampleRate()
        start = buffer.startTime()
        jumped = abs(start - self._next_us) > 40000
        self._next_us = start + buffer.duration()
        samples = np.frombuffer(buffer.constData().asarray(buffer.byteCount()), np.float32).reshape(-1, 2)
        if abs(self.speed - 1) > 0.01:
            if self._tempo is None or self._tempo.speed != self.speed or jumped:
                self._tempo = Tempo(self.speed, rate)
            samples = self._tempo.process(samples)
        else:
            self._tempo = None
        samples = self._limiter.process(samples, self.gain, rate)
        if jumped:
            # The little that is still queued plays out. Restarting the sink here instead would
            # now and then leave us holding an output that Qt has already deleted.
            self._held.clear()
        if self._held or jumped or self._queued_ms() < 4:
            # Starting, or after a pause or seek: Qt sends a small burst. Gather it, then
            # begin with enough in hand to ride out hiccups.
            self._held.append(samples)
            if not self._timer.isActive():
                self._timer.start(25)
        elif self._queued_ms() < self.TOO_MUCH_MS:
            self._write(samples)

    def _ready(self, form: QAudioFormat) -> bool:
        if self._sink is not None and self._sink.format() == form and self._sink.error() in (
                QAudio.Error.NoError, QAudio.Error.UnderrunError):
            return True
        if self._timer is None:
            self._timer = QTimer(self, singleShot=True)
            self._timer.timeout.connect(lambda: self._guarded(self._begin))
        self._stop()
        self._sink = QAudioSink(self.device or QMediaDevices.defaultAudioOutput(), form, self)
        self._sink.setBufferSize(form.bytesForDuration(300000))
        self._out = self._sink.start()
        if self._out is None:
            log(f"cannot play boosted sound: {self._sink.error()}")
            self._stop()
            return False
        return True

    def _queued_ms(self) -> float:
        if self._sink.state() == QAudio.State.IdleState:
            return 0.0
        return self._sink.format().durationForBytes(self._sink.bufferSize() - self._sink.bytesFree()) / 1000

    def _begin(self):
        import numpy as np
        held, self._held = self._held, []
        if not held or self._sink is None:
            return
        samples = np.concatenate(held)
        rate = self._sink.format().sampleRate()
        cushion = max(rate // 100, int((self.CUSHION_MS - self._queued_ms()) * rate / 1000))
        # Opening the sound device takes a moment; what piled up meanwhile is already late, so skip it.
        samples = samples[-cushion:]
        fade = min(len(samples), rate // 200)
        samples[:fade] *= np.linspace(0, 1, fade, dtype=np.float32)[:, None]
        if len(samples) < cushion:
            self._write(np.zeros((cushion - len(samples), 2), np.float32))
        self._write(samples)

    def _write(self, samples):
        self._out.write(samples.tobytes())

    def _stop(self):
        if self._sink is not None:
            self._sink.stop()
            self._sink.deleteLater()
        self._sink = self._out = None
        self._held.clear()

    @pyqtSlot()
    def close(self):
        if self._timer is not None:
            self._timer.stop()
        self._stop()
        QThread.currentThread().quit()


class BufferBoost(QObject):
    """Plays the sound itself while the volume is above 100%, muting Qt's own output."""

    _closing = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.thread_ = QThread()
        self.amplifier = _Amplifier()
        self.amplifier.moveToThread(self.thread_)
        self._closing.connect(self.amplifier.close)
        self.thread_.start(QThread.Priority.TimeCriticalPriority)
        self._engaged = False

    @staticmethod
    def buffer_format(device) -> QAudioFormat:
        form = device.preferredFormat()
        form.setSampleFormat(QAudioFormat.SampleFormat.Float)
        form.setChannelConfig(QAudioFormat.ChannelConfig.ChannelConfigStereo)
        return form

    def takes_over(self, level: float) -> bool:
        """Once engaged, stay so until the next clip: switching back and forth would leave tiny gaps."""
        self.amplifier.gain = level
        self._engaged = self._engaged or level > 1.0
        return self._engaged

    def new_clip(self):
        self._engaged = False

    def close(self):
        if self.thread_.isRunning():
            self._closing.emit()
            self.thread_.wait(3000)


def create_boost():
    """Whatever can go past 100% on this system, or None."""
    try:
        if sys.platform.startswith("linux"):
            return PulseBoost()
        if hasattr(QMediaPlayer, "setAudioBufferOutput"):
            return BufferBoost()
    except Exception as e:
        log(f"no volume above 100%: {e}")
    return None
