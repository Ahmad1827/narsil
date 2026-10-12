import os
import sys
import ctypes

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


def create_boost():
    """Returns a PulseBoost, or None where amplification past 100% is unavailable."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        return PulseBoost()
    except Exception:
        return None
