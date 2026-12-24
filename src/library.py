"""The movie shelf: what uTorrent has downloaded, cleaned-up names and posters."""
import glob
import os
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from PyQt6.QtCore import QThread, pyqtSignal

from src.media import VIDEO_EXTS, grab_frame, natural_key, probe, resolve_video_path
from src.store import cache_dir, file_key, log, read_json, write_json

MIN_VIDEO_BYTES = 40 * 1024 * 1024      # smaller ones are samples and trailers


# --------------------------------------------------------------------------
# Reading uTorrent's own list of downloads
# --------------------------------------------------------------------------

def bdecode(data: bytes) -> Any:
    """Decode the bencoding used by .torrent files and uTorrent's resume.dat."""
    def item(i):
        c = data[i:i + 1]
        if c == b"i":
            end = data.index(b"e", i)
            return int(data[i + 1:end]), end + 1
        if c == b"l":
            out, i = [], i + 1
            while data[i:i + 1] != b"e":
                value, i = item(i)
                out.append(value)
            return out, i + 1
        if c == b"d":
            out, i = {}, i + 1
            while data[i:i + 1] != b"e":
                key, i = item(i)
                out[key], i = item(i)
            return out, i + 1
        colon = data.index(b":", i)
        size = int(data[i:colon])
        if size < 0 or colon + 1 + size > len(data):
            raise ValueError("truncated data")
        return data[colon + 1:colon + 1 + size], colon + 1 + size
    return item(0)[0]


def torrent_client_files() -> List[Path]:
    """resume.dat of every uTorrent-family client installed for this user."""
    override = os.environ.get("NARSIL_UTORRENT_DIR")
    if override:
        roots = [Path(override)]
    elif sys.platform == "win32":
        appdata = Path(os.environ.get("APPDATA", ""))
        roots = [appdata / "uTorrent", appdata / "BitTorrent"]
    else:       # developing under WSL
        roots = [Path(p) for name in ("uTorrent", "BitTorrent")
                 for p in glob.glob(f"/mnt/c/Users/*/AppData/Roaming/{name}")]
    return [r / "resume.dat" for r in roots if (r / "resume.dat").is_file()]


@dataclass
class Torrent:
    path: str
    name: str
    added: int
    finished: bool


def read_torrents() -> List[Torrent]:
    found = []
    for resume in torrent_client_files():
        data = None
        # uTorrent rewrites the file while running; the .old copy covers a half-written moment.
        for candidate in (resume, resume.with_name("resume.dat.old")):
            try:
                data = bdecode(candidate.read_bytes())
                break
            except (OSError, ValueError, IndexError, RecursionError) as e:
                log(f"could not read {candidate.name}: {e}")
        for entry in (data or {}).values():
            if not isinstance(entry, dict) or b"path" not in entry:
                continue
            path = entry[b"path"].decode("utf-8", "replace")
            found.append(Torrent(
                path=resolve_video_path(path), name=re.split(r"[\\/]", path)[-1],
                added=int(entry.get(b"added_on") or 0), finished=bool(entry.get(b"completed_on"))))
    return found


# --------------------------------------------------------------------------
# From release names to titles
# --------------------------------------------------------------------------

_JUNK = re.compile(
    r"\b(?:\d{3,4}p|4k|uhd|hdr\d*|x26[45]|h ?26[45]|hevc|avc|xvid|divx|dvdivx|dvd(?:rip|scr)?|b[rd]rip|blu ?ray|web ?rip|"
    r"web ?dl|web|hdtv(?:rip)?|hdrip|aac\d*|ac3|eac3|dts|ddp?\d*|10bit|8bit|remastered|extended|unrated|uncut|proper|repack|"
    r"complete|multi|dual audio|criterion|imax|yify|yts|rarbg|season \d+|s\d{1,2}(?:e\d{1,3})?|\d+(?:mb|gb)|\d+th anniversary|"
    r"director'?s cut|limited|internal|hq|mkvcage|galaxyrg|ensub)\b", re.I)
_SITE = re.compile(r"^\W*(?:www[. ])?[\w-]+\.(?:com|org|net|to|cc|me)\b[\s\-–_]*", re.I)
_EPISODE = re.compile(r"\bs(\d{1,2})[ ._-]*e(\d{1,3})\b|\b(\d{1,2})x(\d{2})\b", re.I)
_SEASON = re.compile(r"\bseason[ ._-]*(\d{1,2})\b|\bs(\d{1,2})(?:e\d+)?\b", re.I)
_PART = re.compile(r"\b(?:cd|disc|disk|part|pt)[ ._-]?(\d{1,2})\b", re.I)


@dataclass
class ParsedName:
    title: str
    year: int = 0
    season: int = 0


def parse_release_name(name: str) -> ParsedName:
    """'The.Lighthouse.2019.1080p.BluRay...' -> title 'The Lighthouse', year 2019."""
    if name.lower().endswith(VIDEO_EXTS):
        name = name.rsplit(".", 1)[0]
    text = _SITE.sub("", name)
    if " " not in text.strip() or text.count(".") > text.count(" "):
        text = text.replace(".", " ")
    text = text.replace("_", " ")

    season = 0
    m = _SEASON.search(text)
    if m:
        season = int(m.group(1) or m.group(2))

    ends, year = [len(text)], 0
    years = [m for m in re.finditer(r"[\[(]?\b(19[1-9]\d|20[0-4]\d)\b[\])]?", text) if m.start() > 0]
    # '1917 2019' and 'Blade Runner 2049 2017': the release year is the last one before the tech tags.
    junk = _JUNK.search(text)
    before_junk = [m for m in years if not junk or m.start() < junk.start()] or years
    if before_junk:
        year = int(before_junk[-1].group(1))
        ends.append(before_junk[-1].start())
    if junk and junk.start() > 0:
        ends.append(junk.start())
    bracket = re.search(r"\s[\[(]|[\[(](?=[A-Z0-9])", text[1:])
    if bracket:
        ends.append(bracket.start() + 1)

    title = re.sub(r"\s+", " ", text[:min(ends)]).strip(" -–_.,[(")
    return ParsedName(title or text.strip(), year, season)


def episode_label(path: str, index: int) -> str:
    """'S01E02 · Habeas Corpus' from a file name, or a tidy version of whatever is there."""
    stem = Path(path).stem
    m = _EPISODE.search(stem)
    if not m:
        text = re.sub(r"^\W*(\d+(?:\s*-\s*\d+)?)\W+", r"\1 · ", stem)
        return re.sub(r"\s+", " ", text.replace("_", " ")).strip() or f"Part {index + 1}"
    season, episode = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
    rest = re.sub(r"[._]", " ", stem[m.end():])
    junk = _JUNK.search(rest)
    rest = (rest[:junk.start()] if junk else rest).strip(" -[(")
    return f"S{int(season):02}E{int(episode):02}" + (f" · {rest}" if rest else "")


# --------------------------------------------------------------------------
# Library entries
# --------------------------------------------------------------------------

@dataclass
class Movie:
    key: str                    # stable across runs: hash of the download's path
    title: str
    year: int
    files: List[str]
    kind: str                   # "movie", "parts" (one film in several files) or "series"
    added: int = 0
    ready: bool = True          # False while still downloading
    search_title: str = ""
    season: int = 0
    poster: str = ""
    duration_ms: int = 0
    folder: str = ""
    labels: List[str] = field(default_factory=list)

    @property
    def subtitle(self) -> str:
        bits = [str(self.year)] if self.year else []
        if self.kind == "series":
            if self.season:
                bits.append(f"Season {self.season}")
            bits.append(f"{len(self.files)} episodes")
        elif self.duration_ms:
            minutes = self.duration_ms // 60000
            bits.append(f"{minutes // 60}h {minutes % 60:02}m" if minutes >= 60 else f"{minutes} min")
        return "  ·  ".join(bits)


def _videos_in(root: str) -> List[str]:
    """Playable videos in a download, or nothing if it is a program or game that merely contains some."""
    if os.path.isfile(root):
        return [root] if root.lower().endswith(VIDEO_EXTS) else []
    videos, video_bytes, all_bytes = [], 0, 0
    for folder, _, names in os.walk(root):
        for name in names:
            path = os.path.join(folder, name)
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            all_bytes += size
            if name.lower().endswith(VIDEO_EXTS):
                video_bytes += size
                if size >= MIN_VIDEO_BYTES and not re.search(r"\bsample\b", name, re.I):
                    videos.append(path)
    if video_bytes < all_bytes * 0.5:
        return []
    return sorted(videos, key=lambda p: natural_key(os.path.relpath(p, root)))


def scan() -> List[Movie]:
    """Everything watchable that uTorrent currently lists, newest first."""
    movies, seen = [], set()
    for t in read_torrents():
        key = file_key(t.path)
        if key in seen or not os.path.exists(t.path):
            continue
        files = _videos_in(t.path)
        if not files:
            continue
        seen.add(key)
        parsed = parse_release_name(t.name)
        kind, labels = "movie", []
        if len(files) > 1:
            parts = [_PART.search(Path(f).stem) for f in files]
            kind = "parts" if all(parts) else "series"
            if kind == "parts":
                files = [f for _, f in sorted(zip((int(m.group(1)) for m in parts), files))]
            labels = [f"Part {i + 1}" if kind == "parts" else episode_label(f, i) for i, f in enumerate(files)]
        movies.append(Movie(
            key=key, title=parsed.title, year=parsed.year, files=files, kind=kind, added=t.added,
            ready=t.finished, search_title=parsed.title, season=parsed.season if kind == "series" else 0,
            folder=t.path if os.path.isdir(t.path) else os.path.dirname(t.path), labels=labels))
    return sorted(movies, key=lambda m: -m.added)


# --------------------------------------------------------------------------
# Posters
# --------------------------------------------------------------------------

_IMDB = "https://v3.sg.media-imdb.com/suggestion/x/{}.json"
_ITUNES = "https://itunes.apple.com/search"
_HEADERS = {"User-Agent": "Mozilla/5.0"}
_SERIES_KINDS = {"tvSeries", "tvMiniSeries"}
_FILM_KINDS = {"movie", "tvMovie", "short", "video", "tvSpecial"}
POSTER_WIDTH = 480


def _words(text: str) -> set:
    return set(re.findall(r"\w+", text.lower().replace("'", "")))


def choose_match(results: List[Dict], title: str, year: int, series: bool) -> Optional[Dict]:
    """The search result that is this film, or None rather than a wrong poster."""
    wanted = _SERIES_KINDS if series else _FILM_KINDS
    best = None
    for rank, r in enumerate(results):
        kind = r.get("qid")
        if kind not in _SERIES_KINDS | _FILM_KINDS or not r.get("l"):
            continue
        same_title = _words(r["l"]) == _words(title)
        gap = abs(int(r.get("y") or 0) - year) if year and r.get("y") else None
        if gap is not None and gap > 1 and not series:
            continue
        if not same_title and gap is None and rank > 0:
            continue
        score = ((kind in wanted) * 4 + (kind in ("movie", "tvSeries", "tvMiniSeries")) * 2
                 + same_title * 3 + (gap == 0) * 2 + (gap == 1) + bool(r.get("i")) - rank * 0.5)
        if best is None or score > best[0]:
            best = (score, r)
    return best[1] if best else None


def _get(url: str, **params):
    import requests
    r = requests.get(url, params=params or None, headers=_HEADERS, timeout=12)
    r.raise_for_status()
    return r


def find_online(movie: Movie) -> Tuple[Dict, bytes]:
    """(facts, poster bytes) from IMDb, or Apple's catalogue when IMDb has no picture."""
    series, title, year = movie.kind == "series", movie.search_title, movie.year
    # 'Mononoke hime - Princess Mononoke' or "Andrei Tarkovsky's Stalker": also try the pieces.
    halves = [title] + [h.strip() for h in re.split(r"\s+-\s+|^\w+ \w+'s\s+", title)
                        if len(h.strip()) > 3 and h.strip() != title]
    match = None
    for query in dict.fromkeys(q for h in halves for q in ((f"{h} {year}", h) if year else (h,))):
        found = _get(_IMDB.format(quote(query.lower()[:80], safe=""))).json().get("d") or []
        match = choose_match(found, query if not year else re.sub(rf"\s{year}$", "", query), year, series)
        if match:
            break
    facts = {"title": match["l"], "year": int(match.get("y") or 0)} if match else {}
    image = (match or {}).get("i", {}).get("imageUrl", "")
    if image:
        return facts, _get(re.sub(r"\._V1_.*\.jpg$", f"._V1_QL80_UX{POSTER_WIDTH}_.jpg", image)).content
    if not series:
        for r in _get(_ITUNES, term=title, media="movie", limit=8).json().get("results", []):
            released = int((r.get("releaseDate") or "0")[:4])
            if _words(r.get("trackName", "")) == _words(title) and (not year or abs(released - year) <= 1):
                art = r.get("artworkUrl100", "").replace("100x100", "600x900")
                if art:
                    return facts or {"title": r["trackName"], "year": released}, _get(art).content
    return facts, b""


def display_title(from_file: str, from_web: str) -> str:
    """Prefer the catalogue's spelling, but not a different English name than the one on the file."""
    looks_english = re.search(r"\b(?:the|of|and|a|in|my|to|for|with)\b|'s\b", from_file, re.I)
    if looks_english and not _words(from_file) & _words(from_web) - {"the", "a", "of", "and"}:
        return from_file
    return from_web


def _local_artwork(movie: Movie) -> str:
    """A cover the release itself came with; files named after a website are adverts."""
    try:
        for p in sorted(Path(movie.folder).iterdir()):
            if p.stem.lower() in ("poster", "cover", "folder", "movie") and p.suffix.lower() in (".jpg", ".jpeg", ".png"):
                return str(p)
    except OSError:
        pass
    return ""


def _decode_image(data: bytes):
    from PyQt6.QtGui import QImage
    image = QImage()
    return image if image.loadFromData(data) and image.width() > 50 else None


class LibraryLoader(QThread):
    """Finds the movies, then fills in lengths and posters one by one."""

    found = pyqtSignal(list)            # list of Movie, sent as soon as the names are known
    updated = pyqtSignal(object)        # one Movie whose title, length or poster changed
    finished_all = pyqtSignal()

    def __init__(self):
        super().__init__()
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def stop(self):
        self._stop.set()

    def run(self):
        index_path = cache_dir("narsil") / "library.json"
        index = read_json(index_path, {}) or {}
        try:
            movies = scan()
        except Exception as e:
            log(f"library scan failed: {e}")
            movies = []
        for m in movies:
            known = index.get(m.key, {})
            m.title = known.get("title") or m.title
            m.year = known.get("year") or m.year
            m.duration_ms = known.get("duration_ms", 0)
            poster = known.get("poster", "")
            m.poster = poster if poster and os.path.exists(poster) else ""
        self.found.emit(movies)

        def fill(movie):
            if self._stop.is_set():
                return
            try:
                changed = self._fill(movie, index.setdefault(movie.key, {}))
            except Exception as e:
                log(f"{movie.title}: {e}")
                return
            if changed and not self._stop.is_set():
                with self._lock:
                    write_json(index_path, index)
                self.updated.emit(movie)

        with ThreadPoolExecutor(max_workers=6, thread_name_prefix="poster") as pool:
            list(pool.map(fill, movies))
        self.finished_all.emit()

    def _fill(self, movie: Movie, entry: Dict) -> bool:
        changed = False
        if not movie.duration_ms and movie.ready:
            movie.duration_ms = sum(probe(f).duration_ms for f in movie.files[:1 if movie.kind == "series" else None])
            entry["duration_ms"] = movie.duration_ms
            changed = True
        if movie.poster and entry.get("source") in ("web", "custom"):
            return changed

        image, source = None, ""
        try:
            facts, data = find_online(movie)
            if facts:
                movie.title = display_title(movie.search_title, facts["title"])
                movie.year = facts["year"] or movie.year
                entry.update(title=movie.title, year=movie.year)
                changed = True
            image, source = (_decode_image(data), "web") if data else (None, "")
        except Exception as e:      # offline: use a still now, look online again next time
            log(f"no online poster for {movie.title}: {type(e).__name__}")
        if image is None:
            if movie.poster:
                return changed
            art = _local_artwork(movie)
            if art:
                image, source = _decode_image(Path(art).read_bytes()), "local"
        if image is None and movie.ready:
            still = grab_frame(movie.files[0])
            if still:
                from PyQt6.QtGui import QImage
                w, h, rgb = still
                image, source = QImage(rgb, w, h, w * 3, QImage.Format.Format_RGB888).copy(), "still"
        if image is None:
            return changed
        save_poster(movie, image)
        entry.update(poster=movie.poster, source=source)
        return True


def save_poster(movie: Movie, image):
    from PyQt6.QtCore import Qt
    if image.width() > POSTER_WIDTH:
        image = image.scaledToWidth(POSTER_WIDTH, Qt.TransformationMode.SmoothTransformation)
    path = cache_dir("narsil") / "posters"
    path.mkdir(exist_ok=True)
    target = path / f"{movie.key}.jpg"
    image.save(str(target), "JPG", 88)
    movie.poster = str(target)


def set_custom_poster(movie: Movie, image_path: str) -> bool:
    image = _decode_image(Path(image_path).read_bytes())
    if image is None:
        return False
    save_poster(movie, image)
    index_path = cache_dir("narsil") / "library.json"
    index = read_json(index_path, {}) or {}
    index.setdefault(movie.key, {}).update(poster=movie.poster, source="custom")
    return write_json(index_path, index)
