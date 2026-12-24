from pathlib import Path


class VideoClip:
    """One entry in the playlist, with optional cut points."""

    def __init__(self, path: str, title: str = ""):
        self.path = path
        self.title = title
        self.start_ms = 0
        self.end_ms = 0
        self.duration_ms = 0
        self.audio_track = 0

    def set_duration(self, duration_ms: int):
        """Learn the real length without disturbing a cut the user already made."""
        uncut_end = self.end_ms in (0, self.duration_ms)
        self.duration_ms = duration_ms
        if uncut_end or self.end_ms > duration_ms:
            self.end_ms = duration_ms

    @property
    def trimmed_ms(self) -> int:
        return max(0, self.end_ms - self.start_ms)

    @property
    def is_cut(self) -> bool:
        return self.start_ms > 0 or 0 < self.end_ms < self.duration_ms

    def display_name(self) -> str:
        return self.title or Path(self.path).stem
