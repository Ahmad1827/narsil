import os
import sys
from pathlib import Path

from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication

from src import store, theme
from src.media import resolve_video_path
from src.ui import MainWindow

ICON = Path(__file__).resolve().parent.parent / "assets" / "narsil.ico"


def _setup_logging():
    log_path = store.cache_root() / "narsil.log"
    if sys.stdout is None:      # started without a console (pythonw)
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(log_path, "a", encoding="utf-8", buffering=1)

    def hook(exc_type, exc, tb):
        import traceback
        traceback.print_exception(exc_type, exc, tb)
    sys.excepthook = hook


def main():
    _setup_logging()
    if sys.platform == "win32":
        import ctypes
        # Without its own id, the taskbar shows Python's icon instead of Narsil's.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Narsil.Player")
    app = QApplication(sys.argv)
    app.setApplicationName("Narsil")
    theme.apply(app)
    icon = QIcon(str(ICON))
    app.setWindowIcon(icon)

    paths = [resolve_video_path(a) for a in sys.argv[1:]]
    paths = [p for p in dict.fromkeys(paths) if os.path.isfile(p)]
    window = MainWindow(icon, load_library=not paths)
    window.show()
    if paths:
        window.open_files(paths)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
