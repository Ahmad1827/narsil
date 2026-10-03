import sys
import os
from PyQt6.QtWidgets import QApplication
from src.ui import MainWindow, resolve_video_path


def _setup_logging():
    import os
    from pathlib import Path
    log_path = Path.home() / ".cache" / "narsil.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(log_path, "a", encoding="utf-8", buffering=1)

    def hook(exc_type, exc, tb):
        import traceback
        traceback.print_exception(exc_type, exc, tb)
    sys.excepthook = hook


def main():
    _setup_logging()
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    args = [a for a in sys.argv[1:] if os.path.isfile(a)]
    if args:
        window._handle_files_added(args)

    if len(sys.argv) > 1:
        file_path = resolve_video_path(sys.argv[1])
        if file_path:
            window._handle_files_added([file_path])

    sys.exit(app.exec())


if __name__ == "__main__":
    main()