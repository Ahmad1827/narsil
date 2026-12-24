import os
import tempfile
import unittest
from pathlib import Path

from tests.util import make_video
from src import library as L


def bencode(v):
    if isinstance(v, int):
        return b"i%de" % v
    if isinstance(v, bytes):
        return b"%d:%s" % (len(v), v)
    if isinstance(v, list):
        return b"l" + b"".join(map(bencode, v)) + b"e"
    return b"d" + b"".join(bencode(k) + bencode(x) for k, x in v.items()) + b"e"


class Names(unittest.TestCase):
    def check(self, name, title, year=0, season=0):
        p = L.parse_release_name(name)
        self.assertEqual((p.title, p.year, p.season), (title, year, season), name)

    def test_release_names(self):
        self.check("The.Lighthouse.2019.1080p.BluRay.1400MB.DD5.1.x264-GalaxyRG[TGx]", "The Lighthouse", 2019)
        self.check("www.Torrenting.com   -    Anatomy Of A Fall (2023) FRENCH.ENSUB 720p WEBRip-WORLD", "Anatomy Of A Fall", 2023)
        self.check("Away from Her[2006]DvDrip[Eng]-FXG", "Away from Her", 2006)
        self.check("It's such a beautiful day.mkv", "It's such a beautiful day")
        self.check("Zero.Day.DVDrip.DivX-tant.avi", "Zero Day")
        self.check("Paris, Texas (1984) [1080p]", "Paris, Texas", 1984)
        self.check("Twin.Peaks.SEASON.01.S01.COMPLETE.1080p.10bit.BluRay-PSA", "Twin Peaks", season=1)

    def test_titles_that_contain_years(self):
        self.check("Blade.Runner.2049.2017.1080p.BluRay.x264", "Blade Runner 2049", 2017)
        self.check("1917.2019.1080p.BluRay", "1917", 2019)
        self.check("2001.A.Space.Odyssey.1968.1080p", "2001 A Space Odyssey", 1968)

    def test_episode_labels(self):
        self.assertEqual(L.episode_label("Castle Rock S01E02 Habeas Corpus.mkv", 1), "S01E02 · Habeas Corpus")
        self.assertEqual(L.episode_label("House.of.the.Dragon.S01E01.720p.HMAX.mkv", 0), "S01E01")


class Matching(unittest.TestCase):
    ZERO_DAY = [{"l": "Zero Day", "y": 2025, "qid": "tvMiniSeries", "i": {}},
                {"l": "Zero Day", "y": 2002, "qid": "movie", "i": {"imageUrl": "x"}}]

    def test_film_is_not_mistaken_for_series(self):
        self.assertEqual(L.choose_match(self.ZERO_DAY, "Zero Day", 0, False)["y"], 2002)
        self.assertEqual(L.choose_match(self.ZERO_DAY, "Zero Day", 0, True)["y"], 2025)

    def test_wrong_year_is_rejected(self):
        self.assertIsNone(L.choose_match(self.ZERO_DAY, "Zero Day", 1990, False))

    def test_foreign_title_found_by_year(self):
        r = [{"l": "Where Is the Friend's House?", "y": 1987, "qid": "movie", "i": {}}]
        self.assertTrue(L.choose_match(r, "Khane-ye doust kodjast", 1987, False))


    def test_name_on_the_file_wins_over_an_alternative_title(self):
        self.assertEqual(L.display_title("Archie's Final Project", "My Suicide"), "Archie's Final Project")
        self.assertEqual(L.display_title("Khane-ye doust kodjast", "Where Is the Friend's House?"), "Where Is the Friend's House?")
        self.assertEqual(L.display_title("The Wizard Of Oz", "The Wizard of Oz"), "The Wizard of Oz")


class Scan(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.client = self.root / "uTorrent"
        self.client.mkdir()
        os.environ["NARSIL_UTORRENT_DIR"] = str(self.client)
        self.addCleanup(os.environ.pop, "NARSIL_UTORRENT_DIR")

    def download(self, name, **files):
        folder = self.root / name
        folder.mkdir()
        for file, mb in files.items():
            with open(folder / file.replace("__", "."), "wb") as f:
                f.truncate(mb << 20)
        return str(folder)

    def resume(self, *entries, name="resume.dat"):
        data = {b".fileguard": b"X"}
        for i, (path, done) in enumerate(entries):
            data[b"%d.torrent" % i] = {b"path": path.encode(), b"added_on": 100 + i, b"completed_on": done}
        (self.client / name).write_bytes(bencode(data))

    def test_movies_series_parts_and_games(self):
        self.resume(
            (self.download("Film (2001)", film__mp4=60, sample__mp4=1), 5),
            (self.download("Show S02", s02e10__mkv=60, s02e2__mkv=60), 5),
            (self.download("Long Film 1999", CD2__avi=60, CD1__avi=60), 0),
            (self.download("Some Game", intro__mp4=60, game__exe=200), 5),
            (str(self.root / "deleted"), 5))
        found = {m.title: m for m in L.scan()}
        self.assertEqual(set(found), {"Film", "Show", "Long Film"})
        self.assertEqual([found[t].kind for t in ("Film", "Show", "Long Film")], ["movie", "series", "parts"])
        self.assertEqual([os.path.basename(f) for f in found["Show"].files], ["s02e2.mkv", "s02e10.mkv"])
        self.assertEqual([os.path.basename(f) for f in found["Long Film"].files], ["CD1.avi", "CD2.avi"])
        self.assertFalse(found["Long Film"].ready)

    def test_half_written_file_falls_back_to_backup(self):
        path = self.download("Film (2001)", film__mp4=60)
        self.resume((path, 5), name="resume.dat.old")
        (self.client / "resume.dat").write_bytes(b"d10:.filegu")
        self.assertEqual([m.title for m in L.scan()], ["Film"])

    def test_no_client_installed(self):
        self.assertEqual(L.scan(), [])

    def test_offline_uses_a_still_from_the_film(self):
        from PyQt6.QtGui import QGuiApplication
        app = QGuiApplication.instance() or QGuiApplication([])
        folder = Path(self.download("Film (2001)"))
        make_video(folder / "film.mp4", 3)
        movie = L.Movie("k", "Film", 2001, [str(folder / "film.mp4")], "movie", search_title="Film", folder=str(folder))
        original = L.find_online

        def offline(m):
            raise ConnectionError
        L.find_online = offline
        try:
            entry = {}
            self.assertTrue(L.LibraryLoader()._fill(movie, entry))
        finally:
            L.find_online = original
        self.assertEqual(entry["source"], "still")
        self.assertTrue(os.path.getsize(movie.poster) > 0)
        del app


if __name__ == "__main__":
    unittest.main()
