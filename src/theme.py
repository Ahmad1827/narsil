"""Colours, style sheet and icons."""
from functools import lru_cache

from PyQt6.QtCore import QByteArray, QRectF, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPalette, QPixmap
from PyQt6.QtSvg import QSvgRenderer

BG = "#17171a"
PANEL = "#212125"
BAR = "#26262b"
RAISED = "#303036"
HOVER = "#3b3b43"
LINE = "#38383f"
TEXT = "#ececf0"
DIM = "#a0a0aa"
ACCENT = "#ff8a1f"
ACCENT_DARK = "#c85f00"

STYLE = f"""
* {{ font-family: 'Segoe UI', 'Noto Sans', sans-serif; font-size: 13px; color: {TEXT}; }}
QMainWindow, QDialog, QMessageBox, QStackedWidget {{ background: {BG}; }}
QMenuBar {{ background: {BAR}; border-bottom: 1px solid {LINE}; padding: 1px 4px; }}
QMenuBar::item {{ background: transparent; padding: 5px 10px; border-radius: 4px; }}
QMenuBar::item:selected {{ background: {HOVER}; }}
QMenu {{ background: {PANEL}; border: 1px solid {LINE}; padding: 5px; }}
QMenu::item {{ padding: 6px 28px 6px 24px; border-radius: 4px; }}
QMenu::item:selected {{ background: {HOVER}; }}
QMenu::item:disabled {{ color: #6b6b75; }}
QMenu::separator {{ height: 1px; background: {LINE}; margin: 5px 8px; }}
QMenu::indicator {{ width: 12px; height: 12px; left: 7px; }}
QMenu::indicator:checked {{ background: {ACCENT}; border-radius: 6px; }}
QToolTip {{ background: {RAISED}; color: {TEXT}; border: 1px solid {LINE}; padding: 4px 7px; }}
QLineEdit {{ background: {RAISED}; border: 1px solid {LINE}; border-radius: 6px; padding: 7px 10px;
             selection-background-color: {ACCENT_DARK}; }}
QLineEdit:focus {{ border-color: {ACCENT}; }}
QPushButton {{ background: {RAISED}; border: 1px solid {LINE}; border-radius: 6px; padding: 7px 14px; }}
QPushButton:hover {{ background: {HOVER}; }}
QPushButton:focus {{ border-color: {ACCENT}; }}
QPushButton:disabled {{ color: #6b6b75; }}
QPushButton#primary {{ background: {ACCENT}; border-color: {ACCENT}; color: #1a0f00; font-weight: 600; }}
QPushButton#primary:hover {{ background: #ff9d42; }}
QPushButton#tab {{ background: transparent; border: none; border-radius: 6px; padding: 7px 12px; color: {DIM}; }}
QPushButton#tab:hover {{ color: {TEXT}; background: {PANEL}; }}
QPushButton#tab:checked {{ color: {ACCENT}; font-weight: 600; }}
QPushButton#tab:focus {{ background: {PANEL}; }}
QToolButton {{ background: transparent; border: 1px solid transparent; border-radius: 5px; padding: 5px; }}
QToolButton:hover {{ background: {HOVER}; }}
QToolButton:pressed {{ background: {LINE}; }}
QToolButton:focus {{ border-color: {ACCENT}; }}
QToolButton::menu-indicator {{ image: none; }}
QCheckBox, QRadioButton {{ spacing: 8px; padding: 3px 0; }}
QCheckBox::indicator, QRadioButton::indicator {{ width: 15px; height: 15px; border: 1px solid #5a5a64; background: {RAISED}; }}
QCheckBox::indicator {{ border-radius: 4px; }}
QRadioButton::indicator {{ border-radius: 8px; }}
QCheckBox::indicator:checked, QRadioButton::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QCheckBox::indicator:focus, QRadioButton::indicator:focus {{ border-color: {ACCENT}; }}
QProgressBar {{ background: {RAISED}; border: none; border-radius: 4px; height: 8px; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 4px; }}
QListView {{ background: transparent; border: none; outline: none; }}
QScrollBar:vertical {{ background: transparent; width: 11px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #4a4a53; border-radius: 3px; min-height: 40px; }}
QScrollBar::handle:vertical:hover {{ background: #62626d; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none; height: 0; }}
QSplitter::handle {{ background: {LINE}; }}
"""

_STROKE = 'fill="none" stroke="{c}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"'
_ICONS = {
    "play": '<path d="M7.5 4.6c0-.8.9-1.3 1.6-.9l11 7.4c.6.4.6 1.3 0 1.7l-11 7.4c-.7.5-1.6 0-1.6-.8z" fill="{c}"/>',
    "pause": '<rect x="6" y="4.5" width="4.2" height="15" rx="1.1" fill="{c}"/><rect x="13.8" y="4.5" width="4.2" height="15" rx="1.1" fill="{c}"/>',
    "stop": '<rect x="5.8" y="5.8" width="12.4" height="12.4" rx="1.6" fill="{c}"/>',
    "previous": '<rect x="5" y="5.2" width="2.4" height="13.6" rx=".9" fill="{c}"/><path d="M19 6.4v11.2c0 .8-.9 1.2-1.5.8L9.2 12.8a1 1 0 0 1 0-1.6l8.3-5.6c.6-.4 1.5 0 1.5.8z" fill="{c}"/>',
    "next": '<rect x="16.6" y="5.2" width="2.4" height="13.6" rx=".9" fill="{c}"/><path d="M5 6.4v11.2c0 .8.9 1.2 1.5.8l8.3-5.6a1 1 0 0 0 0-1.6L6.5 5.6C5.900 5.200 5 5.600 5 6.400z" fill="{c}"/>',
    "fullscreen": f'<path d="M4.500 9V4.500H9M15 4.500h4.500V9M19.500 15v4.500H15M9 19.500H4.500V15" {_STROKE}/>',
    "windowed": f'<path d="M9 4.500V9H4.500M19.500 9H15V4.500M15 19.500V15h4.500M4.500 15H9v4.500" {_STROKE}/>',
    "playlist": f'<path d="M4 6.500h12M4 11.500h12M4 16.500h7" {_STROKE}/><path d="M15 14.200v6l5-3z" fill="{{c}}"/>',
    "loop": f'<path d="M5 11V9.500a3 3 0 0 1 3-3h10M15.500 3.800l2.700 2.700-2.700 2.700M19 13v1.500a3 3 0 0 1-3 3H6M8.500 20.200l-2.700-2.700 2.700-2.700" {_STROKE}/>',
    "loop_one": f'<path d="M5 11V9.500a3 3 0 0 1 3-3h10M15.500 3.800l2.700 2.700-2.700 2.700M19 13v1.500a3 3 0 0 1-3 3H6M8.500 20.200l-2.700-2.700 2.700-2.700" {_STROKE}/><path d="M11 10.700l1.300-.7v4.300" {_STROKE}/>',
    "cut_in": f'<path d="M10 4.500H6v15h4" {_STROKE}/><path d="M11.500 7.800v8.400l6.500-4.200z" fill="{{c}}"/>',
    "cut_out": f'<path d="M14 4.500h4v15h-4" {_STROKE}/><path d="M12.500 7.800v8.400L6 12z" fill="{{c}}"/>',
    "join": f'<rect x="3" y="6.500" width="7" height="11" rx="1.500" {_STROKE}/><rect x="14" y="6.500" width="7" height="11" rx="1.500" {_STROKE}/><path d="M8 12h8M13.500 9.700l2.500 2.300-2.500 2.300" {_STROKE}/>',
    "subtitles": f'<rect x="3" y="5" width="18" height="14" rx="2.500" {_STROKE}/><path d="M6.500 11.500h4M13.500 11.500h4M6.500 15h7M16.500 15h1" {_STROKE}/>',
    "volume": f'<path d="M4 9.500v5h3.200l4.300 3.700V5.800L7.200 9.500z" fill="{{c}}"/><path d="M14.800 9a4.200 4.200 0 0 1 0 6M17.300 6.500a7.800 7.800 0 0 1 0 11" {_STROKE}/>',
    "muted": f'<path d="M4 9.500v5h3.200l4.300 3.700V5.800L7.200 9.500z" fill="{{c}}"/><path d="M15 9.700l4.600 4.600M19.600 9.700L15 14.300" {_STROKE}/>',
    "library": f'<rect x="4" y="4" width="6.500" height="7" rx="1.300" {_STROKE}/><rect x="13.500" y="4" width="6.500" height="7" rx="1.300" {_STROKE}/><rect x="4" y="14" width="6.500" height="6" rx="1.300" {_STROKE}/><rect x="13.500" y="14" width="6.500" height="6" rx="1.300" {_STROKE}/>',
    "refresh": f'<path d="M19 12a7 7 0 1 1-2.200-5.100M19.200 4v3.600h-3.600" {_STROKE}/>',
    "back": f'<path d="M14.500 5.500L8 12l6.500 6.500" {_STROKE}/>',
    "plus": f'<path d="M12 5v14M5 12h14" {_STROKE}/>',
    "remove": f'<path d="M6 6l12 12M18 6L6 18" {_STROKE}/>',
    "check": f'<path d="M5 12.500l4.500 4.500L19 7.500" {_STROKE}/>',
}


@lru_cache(maxsize=256)
def pixmap(name: str, size: int, color: str = TEXT, scale: float = 2.0) -> QPixmap:
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{_ICONS[name].replace("{c}", color)}</svg>'
    px = QPixmap(int(size * scale), int(size * scale))
    px.fill(Qt.GlobalColor.transparent)
    painter = QPainter(px)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    QSvgRenderer(QByteArray(svg.encode())).render(painter, QRectF(0, 0, px.width(), px.height()))
    painter.end()
    px.setDevicePixelRatio(scale)
    return px


@lru_cache(maxsize=256)
def icon(name: str, color: str = TEXT) -> QIcon:
    result = QIcon()
    result.addPixmap(pixmap(name, 48, color, 1.0))
    result.addPixmap(pixmap(name, 48, "#6b6b75", 1.0), QIcon.Mode.Disabled)
    return result


def apply(app):
    app.setStyle("Fusion")
    try:
        app.styleHints().setColorScheme(Qt.ColorScheme.Dark)      # dark native title bar
    except AttributeError:
        pass
    palette = QPalette()
    for role, color in ((QPalette.ColorRole.Window, BG), (QPalette.ColorRole.Base, PANEL),
                        (QPalette.ColorRole.AlternateBase, RAISED), (QPalette.ColorRole.Button, RAISED),
                        (QPalette.ColorRole.Text, TEXT), (QPalette.ColorRole.WindowText, TEXT),
                        (QPalette.ColorRole.ButtonText, TEXT), (QPalette.ColorRole.Highlight, ACCENT_DARK),
                        (QPalette.ColorRole.PlaceholderText, DIM), (QPalette.ColorRole.HighlightedText, "#ffffff")):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    app.setStyleSheet(STYLE)
