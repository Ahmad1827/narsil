"""The shelf of posters shown when Narsil starts, and the episode list behind a series."""
from typing import Dict, List, Optional

from PyQt6.QtCore import QAbstractListModel, QModelIndex, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import (QAbstractItemView, QButtonGroup, QFrame, QHBoxLayout, QLabel, QLineEdit, QListView,
                             QPushButton, QStackedWidget, QStyle, QStyledItemDelegate, QToolButton, QVBoxLayout, QWidget)

from src import theme
from src.library import Movie
from src.progress import Progress

ROLE = Qt.ItemDataRole.UserRole


class PosterCache:
    """Posters scaled to the size they are drawn at, so scrolling stays smooth."""

    def __init__(self):
        self._made: Dict[tuple, QPixmap] = {}

    def get(self, path: str, size: QSize, ratio: float) -> Optional[QPixmap]:
        key = (path, size.width(), size.height(), ratio)
        if key not in self._made:
            source = QPixmap(path)
            if source.isNull():
                return None
            want = QSize(round(size.width() * ratio), round(size.height() * ratio))
            scaled = source.scaled(want, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                   Qt.TransformationMode.SmoothTransformation)
            crop = scaled.copy(QRect((scaled.width() - want.width()) // 2, (scaled.height() - want.height()) // 2,
                                     want.width(), want.height()))
            crop.setDevicePixelRatio(ratio)
            if len(self._made) > 600:
                self._made.clear()
            self._made[key] = crop
        return self._made[key]

    def forget(self, path: str):
        for key in [k for k in self._made if k[0] == path]:
            del self._made[key]


class MovieModel(QAbstractListModel):
    def __init__(self, progress: Progress):
        super().__init__()
        self.progress = progress
        self.everything: List[Movie] = []
        self.shown: List[Movie] = []
        self.tab, self.search = "all", ""

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.shown)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        movie = self.shown[index.row()]
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
            return movie.title
        if role == Qt.ItemDataRole.ToolTipRole:
            same = movie.search_title.lower() == movie.title.lower()
            return movie.title if same else f"{movie.title}\n{movie.search_title}"
        return movie if role == ROLE else None

    def set_movies(self, movies: List[Movie]):
        self.everything = movies
        self.refilter()

    def refilter(self):
        def visible(m: Movie) -> bool:
            if self.search and not all(w in f"{m.title} {m.search_title} {m.year}".lower() for w in self.search.lower().split()):
                return False
            if self.tab == "continue":
                return self.progress.in_progress(m)
            return self.tab == "all" or (self.tab == "series") == (m.kind == "series")
        shown = [m for m in self.everything if visible(m)]
        if self.tab == "continue":
            shown.sort(key=lambda m: -self.progress.last_watched(m))
        self.beginResetModel()
        self.shown = shown
        self.endResetModel()

    def movie_changed(self, movie: Movie):
        if movie in self.shown:
            i = self.index(self.shown.index(movie))
            self.dataChanged.emit(i, i)


class PosterDelegate(QStyledItemDelegate):
    TEXT_HEIGHT = 58
    MARGIN = 9

    def __init__(self, posters: PosterCache, progress: Progress, parent=None):
        super().__init__(parent)
        self.posters, self.progress = posters, progress
        self.cell = QSize(180, 330)

    def sizeHint(self, option, index):
        return self.cell

    def paint(self, p, option, index):
        movie: Movie = index.data(ROLE)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        focused = bool(option.state & QStyle.StateFlag.State_HasFocus)
        cell = option.rect.adjusted(self.MARGIN, self.MARGIN, -self.MARGIN, 0)
        art = QRect(cell.left(), cell.top(), cell.width(), cell.height() - self.TEXT_HEIGHT)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(art), 7, 7)
        p.setClipPath(shape)
        pixmap = self.posters.get(movie.poster, art.size(), p.device().devicePixelRatioF()) if movie.poster else None
        if pixmap:
            p.drawPixmap(art.topLeft(), pixmap)
        else:
            self._blank(p, art, movie)
        if hover:
            p.fillRect(art, QColor(0, 0, 0, 90))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.ACCENT))
            c = art.center()
            p.drawEllipse(c, 27, 27)
            p.drawPixmap(c.x() - 14, c.y() - 15, theme.pixmap("play", 30, "#1a0f00"))
        self._badges(p, art, movie)
        p.setClipping(False)
        if selected or focused:
            p.setPen(QPen(QColor(theme.ACCENT), 3 if selected else 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(art).adjusted(-2, -2, 2, 2), 9, 9)

        font = QFont(option.font)
        font.setPixelSize(13)
        font.setWeight(QFont.Weight.DemiBold)
        p.setFont(font)
        p.setPen(QColor(theme.TEXT))
        text = QRect(art.left() + 1, art.bottom() + 8, art.width() - 2, 18)
        p.drawText(text, Qt.AlignmentFlag.AlignLeft, QFontMetrics(font).elidedText(
            movie.title, Qt.TextElideMode.ElideRight, text.width()))
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.Normal)
        p.setFont(font)
        p.setPen(QColor(theme.DIM))
        p.drawText(text.translated(0, 19), Qt.AlignmentFlag.AlignLeft, QFontMetrics(font).elidedText(
            movie.subtitle, Qt.TextElideMode.ElideRight, text.width()))
        p.restore()

    def _blank(self, p, art, movie):
        shade = QLinearGradient(0, art.top(), 0, art.bottom())
        shade.setColorAt(0, QColor("#34343c"))
        shade.setColorAt(1, QColor("#222228"))
        p.fillRect(art, shade)
        font = QFont(p.font())
        font.setPixelSize(17)
        font.setWeight(QFont.Weight.DemiBold)
        p.setFont(font)
        p.setPen(QColor("#c9c9d1"))
        p.drawText(art.adjusted(12, 12, -12, -12), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, movie.title)

    def _badges(self, p, art, movie):
        text = "Downloading" if not movie.ready else f"{len(movie.files)} parts" if movie.kind == "parts" else ""
        if text:
            font = QFont(p.font())
            font.setPixelSize(11)
            font.setWeight(QFont.Weight.DemiBold)
            p.setFont(font)
            w = QFontMetrics(font).horizontalAdvance(text) + 14
            box = QRectF(art.right() - w - 7, art.top() + 8, w, 20)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(20, 20, 23, 215))
            p.drawRoundedRect(box, 5, 5)
            p.setPen(QColor(theme.TEXT))
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, text)
        share = self.progress.fraction(movie)
        if share > 0:
            track = QRectF(art.left(), art.bottom() - 4, art.width(), 5)
            p.fillRect(track, QColor(0, 0, 0, 170))
            track.setWidth(max(5.0, art.width() * share))
            p.fillRect(track, QColor(theme.ACCENT))


class PosterGrid(QListView):
    """A single click plays; Ctrl+click picks several to join."""

    play = pyqtSignal(object)
    menu = pyqtSignal(object, object)
    WANTED = 176

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setUniformItemSizes(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.verticalScrollBar().setSingleStep(40)
        self.setMouseTracking(True)
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)

    def resizeEvent(self, e):
        room = self.viewport().width() - 2
        columns = max(2, room // self.WANTED)
        width = room // columns
        art = width - 2 * PosterDelegate.MARGIN
        cell = QSize(width, art * 3 // 2 + PosterDelegate.TEXT_HEIGHT + PosterDelegate.MARGIN)
        delegate = self.itemDelegate()
        if isinstance(delegate, PosterDelegate) and delegate.cell != cell:
            delegate.cell = cell
            self.setGridSize(cell)
        super().resizeEvent(e)

    def mousePressEvent(self, e):
        self._pressed = self.indexAt(e.pos())
        plain = not e.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
        if e.button() == Qt.MouseButton.LeftButton and plain:
            if not self._pressed.isValid():
                self.clearSelection()
            return
        if e.button() == Qt.MouseButton.LeftButton:
            super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if not e.buttons():
            super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        index = self.indexAt(e.pos())
        plain = not e.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
        if e.button() == Qt.MouseButton.LeftButton and plain and index.isValid() and index == self._pressed:
            self.play.emit(index.data(ROLE))
            return
        super().mouseReleaseEvent(e)

    def mouseDoubleClickEvent(self, e):
        e.accept()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.currentIndex().isValid():
            self.play.emit(self.currentIndex().data(ROLE))
        elif e.key() == Qt.Key.Key_Escape and self.selectedIndexes():
            self.clearSelection()
        else:
            super().keyPressEvent(e)

    def _menu(self, pos):
        index = self.indexAt(pos)
        if index.isValid():
            self.menu.emit(index.data(ROLE), self.viewport().mapToGlobal(pos))


class EpisodeRow(QFrame):
    clicked = pyqtSignal(int)

    def __init__(self, i: int, label: str, note: str, share: float, seen: bool, is_next: bool):
        super().__init__()
        self.i = i
        self.setObjectName("row")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(label)
        self.setStyleSheet(f"QFrame#row {{ border-radius: 8px; background: {theme.PANEL if is_next else 'transparent'}; }}"
                           f"QFrame#row:hover {{ background: {theme.RAISED}; }}"
                           f"QFrame#row:focus {{ border: 1px solid {theme.ACCENT}; }}")
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 10, 14, 10)
        mark = QLabel()
        mark.setFixedWidth(26)
        mark.setPixmap(theme.pixmap("check" if seen else "play", 18, theme.DIM if seen else theme.ACCENT))
        name = QLabel(label)
        name.setStyleSheet(f"font-size: 14px; color: {theme.DIM if seen else theme.TEXT};")
        extra = QLabel(note)
        extra.setStyleSheet(f"color: {theme.ACCENT if share else theme.DIM};")
        row.addWidget(mark)
        row.addWidget(name, 1)
        row.addWidget(extra)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.pos()):
            self.clicked.emit(self.i)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.clicked.emit(self.i)
        else:
            super().keyPressEvent(e)


class SeriesPage(QWidget):
    play = pyqtSignal(object, int)
    back = pyqtSignal()

    def __init__(self, posters: PosterCache, progress: Progress):
        super().__init__()
        from PyQt6.QtWidgets import QScrollArea
        self.posters, self.progress, self.movie = posters, progress, None
        page = QHBoxLayout(self)
        page.setContentsMargins(28, 18, 16, 0)
        page.setSpacing(28)
        side = QVBoxLayout()
        self.back_button = QPushButton("  Library")
        self.back_button.setObjectName("tab")
        self.back_button.setIcon(theme.icon("back"))
        self.back_button.clicked.connect(self.back)
        self.art = QLabel()
        self.art.setFixedSize(220, 330)
        self.resume = QPushButton()
        self.resume.setObjectName("primary")
        self.resume.clicked.connect(lambda: self.play.emit(self.movie, self.next_up))
        side.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignLeft)
        side.addSpacing(8)
        side.addWidget(self.art)
        side.addSpacing(10)
        side.addWidget(self.resume)
        side.addStretch(1)
        page.addLayout(side)
        main = QVBoxLayout()
        main.setSpacing(4)
        self.title = QLabel()
        self.title.setStyleSheet("font-size: 26px; font-weight: 600;")
        self.facts = QLabel()
        self.facts.setStyleSheet(f"color: {theme.DIM}; font-size: 14px;")
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        main.addSpacing(46)
        main.addWidget(self.title)
        main.addWidget(self.facts)
        main.addSpacing(10)
        main.addWidget(self.scroll, 1)
        page.addLayout(main, 1)
        self.next_up = 0

    def show_movie(self, movie: Movie):
        from src.media import format_ms
        self.movie = movie
        self.title.setText(movie.title)
        self.facts.setText(movie.subtitle)
        pixmap = self.posters.get(movie.poster, self.art.size(), self.devicePixelRatioF()) if movie.poster else None
        self.art.setPixmap(pixmap or QPixmap())
        self.next_up = self.progress.next_episode(movie)
        name = (movie.labels[self.next_up].split(" · ")[0] if movie.labels else f"episode {self.next_up + 1}")
        started = self.progress.started(movie)
        self.resume.setText(f"{'Continue' if started else 'Play'}  {name}")
        body = QWidget()
        rows = QVBoxLayout(body)
        rows.setContentsMargins(0, 0, 8, 16)
        rows.setSpacing(3)
        for i, path in enumerate(movie.files):
            pos, seen = self.progress.position(path), self.progress.seen(path)
            row = EpisodeRow(i, movie.labels[i] if i < len(movie.labels) else f"Episode {i + 1}",
                             f"Stopped at {format_ms(pos)}" if pos else "Watched" if seen else "", float(pos > 0), seen,
                             started and i == self.next_up)
            row.clicked.connect(lambda n: self.play.emit(self.movie, n))
            rows.addWidget(row)
        rows.addStretch(1)
        self.scroll.setWidget(body)


class LibraryPage(QStackedWidget):
    play_movie = pyqtSignal(object, int)            # movie, file index (-1: wherever it was left)
    play_joined = pyqtSignal(list)
    export_joined = pyqtSignal(list)
    movie_menu = pyqtSignal(object, object)
    refresh_requested = pyqtSignal()
    open_requested = pyqtSignal()

    TABS = (("all", "All"), ("continue", "Continue watching"), ("movies", "Movies"), ("series", "Series"))

    def __init__(self, progress: Progress):
        super().__init__()
        self.progress = progress
        self.posters = PosterCache()
        self.model = MovieModel(progress)
        self.loaded = False

        shelf = QWidget()
        box = QVBoxLayout(shelf)
        box.setContentsMargins(20, 14, 6, 0)
        box.setSpacing(6)
        head = QHBoxLayout()
        head.setContentsMargins(4, 0, 16, 0)
        self.tabs = QButtonGroup(self)
        self.tab_buttons = {}
        for name, text in self.TABS:
            b = QPushButton(text)
            b.setObjectName("tab")
            b.setCheckable(True)
            b.clicked.connect(lambda _, n=name: self.set_tab(n))
            self.tabs.addButton(b)
            self.tab_buttons[name] = b
            head.addWidget(b)
        self.tab_buttons["all"].setChecked(True)
        head.addStretch(1)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search your movies")
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(260)
        self.search.textChanged.connect(self._search)
        head.addWidget(self.search)
        again = QToolButton()
        again.setIcon(theme.icon("refresh"))
        again.setIconSize(QSize(18, 18))
        again.setToolTip("Look for new downloads  (F5)")
        again.setAccessibleName("Look for new downloads")
        again.clicked.connect(self.refresh_requested)
        head.addWidget(again)
        box.addLayout(head)

        self.grid = PosterGrid()
        self.grid.setModel(self.model)
        self.grid.setItemDelegate(PosterDelegate(self.posters, progress, self.grid))
        self.grid.play.connect(self._clicked)
        self.grid.menu.connect(self.movie_menu)
        self.grid.selectionModel().selectionChanged.connect(self._selection_changed)
        box.addWidget(self.grid, 1)

        self.empty = QWidget()
        lines = QVBoxLayout(self.empty)
        lines.addStretch(2)
        self.empty_title, self.empty_text = QLabel(), QLabel()
        self.empty_title.setStyleSheet("font-size: 19px; font-weight: 600;")
        self.empty_text.setStyleSheet(f"color: {theme.DIM}; font-size: 14px;")
        self.empty_open = QPushButton("Open a video…")
        self.empty_open.clicked.connect(self.open_requested)
        for w in (self.empty_title, self.empty_text, self.empty_open):
            lines.addWidget(w, 0, Qt.AlignmentFlag.AlignHCenter)
            lines.addSpacing(6)
        lines.addStretch(3)
        box.addWidget(self.empty, 1)

        self.tray = QFrame()
        self.tray.setObjectName("tray")
        self.tray.setStyleSheet(f"QFrame#tray {{ background: {theme.BAR}; border: 1px solid {theme.LINE}; border-radius: 10px; }}")
        row = QHBoxLayout(self.tray)
        row.setContentsMargins(16, 9, 10, 9)
        self.tray_text = QLabel()
        row.addWidget(self.tray_text, 1)
        for text, handler, primary in (("Play as one film", lambda: self.play_joined.emit(self.selected()), True),
                                       ("Join into a file…", lambda: self.export_joined.emit(self.selected()), False),
                                       ("Clear", self.grid.clearSelection, False)):
            b = QPushButton(text)
            if primary:
                b.setObjectName("primary")
            b.clicked.connect(handler)
            row.addWidget(b)
        holder = QHBoxLayout()
        holder.setContentsMargins(4, 0, 18, 10)
        holder.addWidget(self.tray)
        box.addLayout(holder)
        self.tray.hide()

        self.addWidget(shelf)
        self.series = SeriesPage(self.posters, progress)
        self.series.back.connect(self.show_shelf)
        self.series.play.connect(self.play_movie)
        self.addWidget(self.series)
        self._pick_order: List[Movie] = []
        self._refresh_empty()

    # ---- content --------------------------------------------------------

    def set_movies(self, movies: List[Movie]):
        self.loaded = True
        self.model.set_movies(movies)
        self._refresh_empty()

    def movie_updated(self, movie: Movie):
        self.posters.forget(movie.poster)
        self.model.movie_changed(movie)
        if self.currentWidget() is self.series and self.series.movie is movie:
            self.series.show_movie(movie)

    def refresh_progress(self):
        if self.model.tab == "continue":
            self.model.refilter()
        self._refresh_empty()
        self.grid.viewport().update()
        if self.currentWidget() is self.series and self.series.movie:
            self.series.show_movie(self.series.movie)

    def set_tab(self, name: str):
        self.model.tab = name
        self.tab_buttons[name].setChecked(True)
        self.model.refilter()
        self._refresh_empty()

    def _search(self, text: str):
        self.model.search = text.strip()
        self.model.refilter()
        self._refresh_empty()

    def _refresh_empty(self):
        nothing = not self.model.shown
        self.grid.setVisible(not nothing)
        self.empty.setVisible(nothing)
        self.empty_open.setVisible(self.loaded and not self.model.everything)
        if not self.loaded:
            title, text = "Looking for your movies…", ""
        elif not self.model.everything:
            title, text = "No movies found in uTorrent", "Movies you download with uTorrent appear here by themselves."
        elif self.model.search:
            title, text = f"Nothing matches “{self.model.search}”", "Check the spelling or look in another tab."
        elif self.model.tab == "continue":
            title, text = "Nothing half-watched", "Films you stop partway through wait for you here."
        else:
            title, text = "Nothing here yet", ""
        self.empty_title.setText(title)
        self.empty_text.setText(text)

    # ---- choosing -------------------------------------------------------

    def _clicked(self, movie: Movie):
        if movie.kind == "series":
            self.series.show_movie(movie)
            self.setCurrentWidget(self.series)
            self.series.resume.setFocus()
        else:
            self.play_movie.emit(movie, -1)

    def show_shelf(self):
        self.setCurrentIndex(0)
        self.grid.setFocus()

    def selected(self) -> List[Movie]:
        """In the order they were picked, because that is the order they will play in."""
        return list(self._pick_order)

    def _selection_changed(self, *_):
        now = [i.data(ROLE) for i in self.grid.selectedIndexes()]
        self._pick_order = [m for m in self._pick_order if m in now] + [m for m in now if m not in self._pick_order]
        n = len(self._pick_order)
        self.tray.setVisible(n > 0)
        names = "  →  ".join(m.title for m in self._pick_order[:3]) + (f"  and {n - 3} more" if n > 3 else "")
        self.tray_text.setText(f"{n} selected:  {names}" if n > 1 else f"{names}  ·  Ctrl+click more to join them")
        QTimer.singleShot(0, self.grid.doItemsLayout)
