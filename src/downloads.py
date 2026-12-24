"""Fetches the large model files Narsil needs, once.

Several pieces are fetched at a time, which is much faster on ordinary Wi-Fi,
and finished pieces are remembered, so closing the app or losing the
connection never means starting over.
"""
import hashlib
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Optional

PIECE = 8 * 1024 * 1024         # at most; small files get smaller ones, so little is lost when interrupted
CONNECTIONS = 4


class Cancelled(Exception):
    pass


def _fetch_piece(url: str, file, lock, start: int, end: int, cancelled, count):
    """Bytes start..end-1 into the file, carrying on after a dropped connection."""
    import requests
    at, failures = start, 0
    while at < end:
        if cancelled():
            raise Cancelled()
        try:
            with requests.get(url, headers={"Range": f"bytes={at}-{end - 1}", "User-Agent": "Mozilla/5.0"},
                              stream=True, timeout=(10, 20)) as r:
                if r.status_code != 206:
                    r.raise_for_status()
                    raise OSError(f"the server ignored the range (HTTP {r.status_code})")
                for block in r.iter_content(256 * 1024):
                    if cancelled():
                        raise Cancelled()
                    block = block[:end - at]
                    with lock:
                        file.seek(at)
                        file.write(block)
                    at += len(block)
                    count(len(block))
                    failures = 0
        except Cancelled:
            raise
        except Exception:
            failures += 1
            if failures > 6:
                raise
            time.sleep(min(10, failures * 2))


def fetch(url: str, target: Path, size: int, sha256: str = "",
          on_progress: Callable[[float], None] = lambda fraction: None,
          cancelled: Callable[[], bool] = lambda: False) -> Path:
    """Download `url` to `target` unless it is already there. Raises Cancelled when told to stop."""
    target = Path(target)
    if target.exists() and target.stat().st_size == size:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    partial, notes = target.with_name(target.name + ".part"), target.with_name(target.name + ".part.json")
    step = min(PIECE, max(256 * 1024, size // 32))
    pieces = [(a, min(a + step, size)) for a in range(0, size, step)]
    try:
        noted = json.loads(notes.read_text())
        usable = noted["step"] == step and partial.stat().st_size == size
        finished = set(noted["finished"]) if usable else set()
    except (OSError, ValueError, KeyError, TypeError):
        finished = set()
    if not finished:
        with open(partial, "wb") as f:
            f.truncate(size)
    lock = threading.Lock()
    received = sum(b - a for a, b in pieces if a in finished)
    failed = threading.Event()

    def stop() -> bool:
        return cancelled() or failed.is_set()

    with open(partial, "r+b") as file:
        def count(n):
            nonlocal received
            received += n
            on_progress(min(1.0, received / size))

        def work(piece):
            try:
                _fetch_piece(url, file, lock, *piece, stop, count)
            except BaseException:
                failed.set()
                raise
            with lock:
                file.flush()
                finished.add(piece[0])
                notes.write_text(json.dumps({"step": step, "finished": sorted(finished)}))

        with ThreadPoolExecutor(CONNECTIONS, thread_name_prefix="download") as pool:
            jobs = [pool.submit(work, p) for p in pieces if p[0] not in finished]
        errors: list[Optional[BaseException]] = [j.exception() for j in jobs]
    if cancelled():
        raise Cancelled()
    real = [e for e in errors if e and not isinstance(e, Cancelled)]
    if real:
        raise real[0]
    if sha256:
        digest = hashlib.sha256()
        with open(partial, "rb") as f:
            while block := f.read(4 * 1024 * 1024):
                digest.update(block)
        if digest.hexdigest() != sha256:
            partial.unlink()
            notes.unlink(missing_ok=True)
            raise OSError("The download was damaged. Please try again.")
    os.replace(partial, target)
    notes.unlink(missing_ok=True)
    return target
