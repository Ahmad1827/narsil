from pathlib import Path

class VideoClip:
    def __init__(self, path: str):
        self.path = path
        self.start_ms = 0
        self.end_ms = 0
        self.duration_ms = 0

    def display_name(self) -> str:
        filename = Path(self.path).name
        s = self.start_ms / 1000.0
        e = self.end_ms / 1000.0
        return f"{filename} [{s:.1f}s - {e:.1f}s]"
