"""Draws assets/narsil.ico and narsil.png:  python tools/make_icon.py

A play button cut by the sword that was broken. Small sizes drop the fine
detail so the shape still reads in the taskbar.
"""
import os
import struct
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, Qt        # noqa: E402
from PyQt6.QtGui import QGuiApplication, QImage, QPainter           # noqa: E402
from PyQt6.QtSvg import QSvgRenderer                                # noqa: E402

DEFS = """<defs>
<linearGradient id="tile" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#34343e"/><stop offset="1" stop-color="#131317"/></linearGradient>
<linearGradient id="fire" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#ffb347"/><stop offset=".55" stop-color="#ff8a1f"/><stop offset="1" stop-color="#e05a00"/></linearGradient>
<linearGradient id="steelA" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#ffffff"/><stop offset=".5" stop-color="#e3e9f2"/><stop offset=".5" stop-color="#9aa7ba"/><stop offset="1" stop-color="#c3cddb"/></linearGradient>
<linearGradient id="gold" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#ffe2a0"/><stop offset="1" stop-color="#b9771f"/></linearGradient>
</defs>"""

TILE = '<rect x="8" y="8" width="240" height="240" rx="54" fill="url(#tile)"/>' \
       '<rect x="10" y="10" width="236" height="236" rx="52" fill="none" stroke="#ffffff" stroke-opacity=".10" stroke-width="3"/>'
PLAY = '<path d="M84 62c0-13 14-21 25-14l98 63c10 6 10 21 0 27l-98 63c-11 7-25-1-25-14z" fill="url(#fire)"/>'

# Drawn upright around x=0, then laid across the button.
SWORD = """<g transform="translate(128 128) rotate(45)">
<g stroke="#131317" stroke-width="9" stroke-linejoin="round">
<path d="M-11 60V-22l8 9 5-12 9 8V60z" fill="#131317"/><path d="M-11 -40l7 7 6-11 9 7V-92L0 -116l-11 24z" fill="#131317"/>
<rect x="-36" y="56" width="72" height="13" rx="6" fill="#131317"/><rect x="-7" y="68" width="14" height="34" rx="5" fill="#131317"/><circle cx="0" cy="108" r="11" fill="#131317"/></g>
<path d="M-11 60V-22l8 9 5-12 9 8V60z" fill="url(#steelA)"/>
<path d="M-11 -40l7 7 6-11 9 7V-92L0 -116l-11 24z" fill="url(#steelA)"/>
<rect x="-36" y="56" width="72" height="13" rx="6" fill="url(#gold)"/><rect x="-7" y="68" width="14" height="34" rx="5" fill="#6b4320"/>
<circle cx="0" cy="108" r="11" fill="url(#gold)"/></g>"""

SMALL_PLAY = '<path d="M70 50c0-16 17-25 30-17l122 79c12 8 12 25 0 33l-122 79c-13 8-30-1-30-17z" fill="url(#fire)"/>'
SMALL_SWORD = """<g transform="translate(124 128) rotate(45)"><g fill="#131317"><rect x="-26" y="-140" width="52" height="280"/></g>
<path d="M-13 62V-18l26 -14V62z" fill="#f2f5fa"/><path d="M-13 -44l26 -14V-94L0 -122l-13 28z" fill="#f2f5fa"/>
<rect x="-44" y="60" width="88" height="22" rx="6" fill="#ffd07a"/><rect x="-11" y="80" width="22" height="42" rx="6" fill="#ffd07a"/></g>"""


def svg(small: bool) -> str:
    body = (SMALL_PLAY + SMALL_SWORD) if small else (PLAY + SWORD)
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">{DEFS}{TILE}{body}</svg>'


def render(size: int) -> QImage:
    big = QImage(size * 4, size * 4, QImage.Format.Format_ARGB32_Premultiplied)
    big.fill(Qt.GlobalColor.transparent)
    p = QPainter(big)
    QSvgRenderer(QByteArray(svg(size <= 32).encode())).render(p)
    p.end()
    return big.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)


def png(image: QImage) -> bytes:
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(data)


def main():
    QGuiApplication.instance() or QGuiApplication([])
    assets = Path(__file__).resolve().parent.parent / "assets"
    assets.mkdir(exist_ok=True)
    images = [(s, png(render(s))) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)]
    offset = 6 + 16 * len(images)
    header, body = struct.pack("<HHH", 0, 1, len(images)), b""
    for size, data in images:
        header += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset + len(body))
        body += data
    (assets / "narsil.ico").write_bytes(header + body)
    (assets / "narsil.png").write_bytes(images[-1][1])


if __name__ == "__main__":
    main()
