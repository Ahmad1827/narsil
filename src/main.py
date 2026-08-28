import sys
from PyQt6.QtWidgets import QApplication
from src.ui import MainWindow, resolve_video_path


def main():
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()

    if len(sys.argv) > 1:
        file_path = resolve_video_path(sys.argv[1])
        if file_path:
            window._handle_files_added([file_path])

    sys.exit(app.exec())


if __name__ == "__main__":
    main()