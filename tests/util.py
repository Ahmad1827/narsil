"""Shared test setup: an isolated data folder and small generated videos."""
import os
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["NARSIL_DATA_DIR"] = tempfile.mkdtemp(prefix="narsil-test-")


def make_video(path, seconds=3.0, size=(320, 180), fps=25, color=(200, 60, 30), tone=440,
               codec="libx264", audio=True, rate=48000, gop=25, preset="ultrafast"):
    """A flat-coloured clip with a steady tone, so a frame or sample can be traced to its source."""
    import av
    import numpy as np
    with av.open(str(path), "w") as out:
        v = out.add_stream(codec, rate=fps)
        v.width, v.height, v.pix_fmt, v.gop_size = size[0], size[1], "yuv420p", gop
        v.options = {"preset": preset} if codec == "libx264" else {}
        a = out.add_stream("aac", rate=rate, layout="stereo") if audio else None
        image = np.zeros((size[1], size[0], 3), np.uint8)
        image[:] = color
        frames = int(seconds * fps)
        for i in range(frames):
            frame = av.VideoFrame.from_ndarray(image, format="rgb24")
            frame.pts = i
            out.mux(v.encode(frame))
        out.mux(v.encode(None))
        if a:
            n = int(seconds * rate)
            wave = (0.3 * np.sin(2 * np.pi * tone * np.arange(n) / rate)).astype(np.float32)
            for start in range(0, n, 1024):
                part = np.repeat(wave[None, start:start + 1024], 2, axis=0)
                frame = av.AudioFrame.from_ndarray(np.ascontiguousarray(part), format="fltp", layout="stereo")
                frame.sample_rate, frame.pts = rate, start
                out.mux(a.encode(frame))
            out.mux(a.encode(None))
    return str(path)
