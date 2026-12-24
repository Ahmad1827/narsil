"""What has been watched, and up to where. Keeps the 'resume/' entries older versions wrote."""
import time

from src.library import Movie
from src.store import file_key


class Progress:
    END_MARGIN = 0.04       # closing credits count as finished

    def __init__(self, settings):
        self.settings = settings
        self._cache = {}

    def _get(self, kind: str, path: str) -> int:
        key = f"{kind}/{file_key(path)}"
        if key not in self._cache:
            try:
                self._cache[key] = int(self.settings.value(key, 0) or 0)
            except (TypeError, ValueError):
                self._cache[key] = 0
        return self._cache[key]

    def _set(self, kind: str, path: str, value: int):
        key = f"{kind}/{file_key(path)}"
        self._cache[key] = value
        if value:
            self.settings.setValue(key, value)
        else:
            self.settings.remove(key)

    def position(self, path: str) -> int:
        return self._get("resume", path)

    def seen(self, path: str) -> bool:
        return bool(self._get("seen", path))

    def record(self, path: str, position: int, duration: int):
        if duration <= 0:
            return
        self._set("length", path, duration)
        if position >= duration - max(10000, min(300000, duration * self.END_MARGIN)):
            self._set("resume", path, 0)
            self._set("seen", path, 1)
            self._set("last", path, int(time.time()))
        elif position > 5000:
            self._set("resume", path, position)
            self._set("last", path, int(time.time()))

    def forget(self, path: str):
        self._set("resume", path, 0)

    def set_seen(self, movie: Movie, seen: bool):
        for f in movie.files:
            self._set("resume", f, 0)
            self._set("seen", f, int(seen))
            self._set("last", f, int(time.time()) if seen else 0)

    def last_watched(self, movie: Movie) -> int:
        return max(self._get("last", f) for f in movie.files)

    def started(self, movie: Movie) -> bool:
        return any(self.position(f) or self.seen(f) for f in movie.files)

    def in_progress(self, movie: Movie) -> bool:
        return self.started(movie) and not all(self.seen(f) and not self.position(f) for f in movie.files)

    def next_episode(self, movie: Movie) -> int:
        """The file to continue with: the one last stopped in, or the one after the last finished."""
        last = max(range(len(movie.files)), key=lambda i: self._get("last", movie.files[i]))
        path = movie.files[last]
        if self._get("last", path) == 0:
            return next((i for i, f in enumerate(movie.files) if self.position(f)), 0)
        if self.position(path) or not self.seen(path):
            return last
        return last + 1 if last + 1 < len(movie.files) else 0

    def fraction(self, movie: Movie) -> float:
        """How much of the film, or how many of the episodes, are behind the viewer."""
        if not self.in_progress(movie):
            return 0.0
        done = 0.0
        for f in movie.files:
            position, length = self.position(f), self._get("length", f)
            if position:
                whole = length or (movie.duration_ms if len(movie.files) == 1 else 0)
                done += min(1.0, position / whole) if whole else 0.05
            elif self.seen(f):
                done += 1
        return done / len(movie.files)
