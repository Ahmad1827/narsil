"""Runs a language model on this computer, as a small separate program.

llama.cpp's own server does the work. Keeping it outside Narsil means that a
crash in it cannot take the film down, it can run at low priority so the video
stays smooth, and its memory is given back when nobody needs it any more.
"""
import atexit
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Callable, Iterator, Optional

from src.downloads import fetch
from src.store import cache_dir, log

VERSION = "b13683"
_RELEASE = f"https://github.com/ggml-org/llama.cpp/releases/download/{VERSION}/"
_BUILDS = {     # platform: (file, bytes, sha256). These pick the right code for the processor by themselves.
    "win32": (f"llama-{VERSION}-bin-win-vulkan-x64.zip", 31161518,
              "1ead5466700663b7229ec90b5634e68352a88eb206726462352778610ce95f3a"),
    "linux": (f"llama-{VERSION}-bin-ubuntu-vulkan-x64.tar.gz", 29504928,
              "73d78f3a5e5808b915a7e66f33e19a928196e54f0a74067049f5a9d4e27aaacc"),
}
SUPPORTED = sys.platform in _BUILDS


def _folder() -> Path:
    return cache_dir("models") / f"llama-{VERSION}"


def program() -> Optional[Path]:
    name = "llama-server.exe" if sys.platform == "win32" else "llama-server"
    return next(iter(sorted(_folder().rglob(name))), None) if _folder().exists() else None


def install(on_progress: Callable[[float], None], cancelled: Callable[[], bool]):
    if program():
        return
    name, size, sha = _BUILDS[sys.platform]
    archive = fetch(_RELEASE + name, cache_dir("models") / name, size, sha, on_progress, cancelled)
    unpacked = _folder().with_name(_folder().name + ".new")
    shutil.rmtree(unpacked, ignore_errors=True)
    if name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            z.extractall(unpacked)
    else:
        with tarfile.open(archive) as t:
            t.extractall(unpacked, filter="data")
    unpacked.rename(_folder())
    archive.unlink()


def _tie_to_this_process(child: subprocess.Popen):
    """Have Windows close the model when Narsil ends, even if Narsil is killed."""
    import ctypes
    from ctypes import wintypes

    class Limits(ctypes.Structure):
        _fields_ = [("times", ctypes.c_int64 * 2), ("flags", wintypes.DWORD), ("sizes", ctypes.c_size_t * 2),
                    ("active", wintypes.DWORD), ("affinity", ctypes.c_size_t), ("classes", wintypes.DWORD * 2),
                    ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    limits = Limits(flags=0x2000)                   # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not (job and kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
            and kernel.AssignProcessToJobObject(job, int(child._handle))):
        log(f"the language model is not tied to Narsil: error {ctypes.get_last_error()}")
    return job                                      # the handle must stay open as long as we run


class Server:
    """One model, started when first asked something and stopped after a while of quiet."""

    IDLE_SECONDS = 90

    def __init__(self, model: Path, context: int = 4096, threads: int = 6, gpu_layers: int = 99):
        self.model, self.context, self.threads, self.gpu_layers = Path(model), context, threads, gpu_layers
        self.process: Optional[subprocess.Popen] = None
        self._job = None
        self._url = self._key = ""
        self._lock = threading.RLock()
        self._timer: Optional[threading.Timer] = None
        atexit.register(self.stop)

    def _start(self, cancelled: Callable[[], bool]):
        if self.process and self.process.poll() is None:
            return
        try:
            self._launch(cancelled)
        except RuntimeError as e:
            if not self.gpu_layers:
                raise
            log(f"{e}; trying without the graphics chip")
            self.gpu_layers = 0
            self._launch(cancelled)

    def _launch(self, cancelled: Callable[[], bool]):
        import requests
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self._key, self._url = secrets.token_hex(16), f"http://127.0.0.1:{port}"
        command = [str(program()), "-m", str(self.model), "--host", "127.0.0.1", "--port", str(port),
                   "-c", str(self.context), "-np", "1", "-t", str(self.threads), "-ngl", str(self.gpu_layers)] + \
            ([] if self.gpu_layers else ["--device", "none"])
        output = open(cache_dir("narsil") / "translator.log", "wb")
        extra = {}
        if sys.platform == "win32":
            extra["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
        # The key goes in the environment, where other users of this computer cannot read it.
        self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                                        env=dict(os.environ, LLAMA_API_KEY=self._key), **extra)
        output.close()
        if sys.platform == "win32":
            self._job = _tie_to_this_process(self.process)
        begun = time.monotonic()
        while time.monotonic() - begun < 120 and not cancelled():
            if self.process.poll() is not None:
                raise RuntimeError(f"the translation engine stopped (code {self.process.returncode & 0xffffffff:#x})")
            try:
                if requests.get(self._url + "/health", timeout=2).status_code == 200:
                    log(f"translation engine ready in {time.monotonic() - begun:.1f}s")
                    return
            except requests.RequestException:
                pass
            time.sleep(0.1)
        self.stop()
        if not cancelled():
            raise RuntimeError("the translation engine did not start")

    def complete(self, prompt: str, limit: int, stop: list, cancelled: Callable[[], bool]) -> Iterator[str]:
        """Yields the continuation of `prompt` bit by bit."""
        import requests
        with self._lock:
            if self._timer:
                self._timer.cancel()
            try:
                self._start(cancelled)
                if cancelled():
                    return
                body = {"prompt": prompt, "n_predict": limit, "temperature": 0, "stop": stop, "stream": True,
                        "cache_prompt": True}
                with requests.post(self._url + "/completion", json=body, stream=True, timeout=(5, 120),
                                   headers={"Authorization": f"Bearer {self._key}"}) as r:
                    r.raise_for_status()
                    finished = False
                    for line in r.iter_lines():
                        if cancelled():
                            return
                        if line.startswith(b"data: ") and line != b"data: [DONE]":
                            data = json.loads(line[6:])
                            if "error" in data:
                                raise RuntimeError(str(data["error"])[:200])
                            finished = finished or bool(data.get("stop"))
                            if data.get("content"):
                                yield data["content"]
                    if not finished:
                        raise RuntimeError("the translation engine stopped in the middle of an answer")
            finally:
                self._timer = threading.Timer(self.IDLE_SECONDS, self._stop_if_idle)
                self._timer.daemon = True
                self._timer.start()

    def _stop_if_idle(self):
        if self._lock.acquire(blocking=False):
            try:
                self.stop()
            finally:
                self._lock.release()

    def stop(self):
        process, self.process = self.process, None
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                process.kill()
        if self._job and sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(self._job))
            self._job = None
