import tempfile
import unittest
from pathlib import Path

from tests.util import make_video
from src import subtitles as S


def words(*items):
    return [{"word": w, "start": a, "end": b} for w, a, b in items]


class Parsing(unittest.TestCase):
    def test_srt_and_vtt_times(self):
        self.assertEqual(S.parse_srt_time("01:02:03,450"), 3723450)
        self.assertEqual(S.parse_srt_time("02:03.450"), 123450)

    def write(self, data, name="a.srt"):
        path = Path(tempfile.mkdtemp()) / name
        path.write_bytes(data)
        return str(path)

    def test_srt_file(self):
        cues = S.parse_subtitle_file(self.write(
            "1\r\n00:00:01,000 --> 00:00:02,000\r\n<i>Hello</i>\r\nthere\r\n\r\n2\r\n00:00:03,000 --> 00:00:04,000 X1:0\r\nBye\r\n"
            .encode("utf-8-sig")))
        self.assertEqual(cues, [{"start": 1000, "end": 2000, "text": "Hello\nthere"},
                                {"start": 3000, "end": 4000, "text": "Bye"}])

    def test_old_code_page_keeps_accents(self):
        for page, line in (("cp1252", "C'est très différent à l'été, et je ne sais pas que vous avez déjà arrêté"),
                           ("cp1250", "Nu ştiu ce să fac cu asta, dar este foarte bună pentru că nu mai sunt pe aici"),
                           ("cp1251", "Я не знаю, что это такое и почему")):
            cues = S.parse_subtitle_file(self.write(f"1\n00:00:01,000 --> 00:00:02,000\n{line}\n".encode(page)))
            self.assertEqual(cues[0]["text"], line)

    def test_broken_block_is_skipped(self):
        cues = S.parse_subtitle_file(self.write(b"1\nxx --> yy\nbad\n\n2\n00:00:03,000 --> 00:00:04,000\ngood\n"))
        self.assertEqual([c["text"] for c in cues], ["good"])


class Track(unittest.TestCase):
    def test_out_of_order_arrival(self):
        t = S.SubtitleTrack()
        t.add([{"start": 5000, "end": 6000, "text": "b"}])
        t.add([{"start": 1000, "end": 2000, "text": "a"}])
        self.assertEqual([t.text_at(ms) for ms in (0, 1500, 3000, 5500, 7000)], ["", "a", "", "b", ""])

    def test_drafts_give_way_to_proper_lines(self):
        t = S.SubtitleTrack()
        t.add([{"start": 0, "end": 2000, "text": "bamous", "draft": True},
               {"start": 9000, "end": 9900, "text": "later", "draft": True}])
        self.assertEqual(t.text_at(500), "bamous")
        t.add([{"start": 100, "end": 1900, "text": "vamoose"}])
        self.assertEqual((t.text_at(500), t.text_at(9500), len(t)), ("vamoose", "later", 2))
        t.add([{"start": 0, "end": 2000, "text": "too late", "draft": True}])
        self.assertEqual(t.text_at(500), "vamoose")

    def test_overlapping_speakers_both_show(self):
        t = S.SubtitleTrack([{"start": 0, "end": 3000, "text": "a"}, {"start": 1000, "end": 2000, "text": "b"}])
        self.assertEqual(t.text_at(1500), "a\nb")


class Cues(unittest.TestCase):
    def test_pause_starts_new_cue_and_punctuation_attaches(self):
        cues = S.build_subtitle_cues(words(("Hi", 0, .3), (",", .3, .4), ("you", .5, .8), ("Late", 3, 3.4)))
        self.assertEqual([c["text"] for c in cues], ["Hi, you", "Late"])
        self.assertEqual(cues[1]["start"], 3000)

    def test_hyphenated_words_stay_whole(self):
        w = words(("on", 0, .2), ("pro", .2, .4), ("-zac", .4, .6), ("now.", .6, .8))
        w[2]["glued"] = True
        self.assertEqual(S.build_subtitle_cues(w)[0]["text"], "on pro-zac now.")

    def test_long_sentence_is_cut_where_a_reader_pauses(self):
        text = ("And then he goes around town and tells everybody what a smart guy he is, "
                "but nobody in this family ever believed a single word of it.").split()
        cues = S.build_subtitle_cues(words(*[(t, i * .3, i * .3 + .28) for i, t in enumerate(text)]))
        self.assertEqual(" ".join(c["text"] for c in cues), " ".join(text))
        self.assertTrue(any(c["text"].endswith("he is,") for c in cues), [c["text"] for c in cues])
        self.assertTrue(all(len(c["text"].split()) >= 3 for c in cues), [c["text"] for c in cues])

    def test_cues_never_overlap(self):
        cues = S.build_subtitle_cues(words(*[(f"w{i}.", i * .4, i * .4 + .3) for i in range(80)]))
        self.assertTrue(all(a["end"] <= b["start"] for a, b in zip(cues, cues[1:])))

    def test_japanese_is_not_spaced(self):
        cues = S.build_subtitle_cues(words(("私", 0, .3), ("は", .3, .5), ("行く", .5, 1)))
        self.assertEqual(cues[0]["text"], "私は行く")

    def test_looping_line_is_dropped(self):
        cues = [{"start": i, "end": i + 1, "text": "Thank you."} for i in range(9)]
        self.assertEqual(len(S.drop_repeats(cues)), 2)


class CoverageTest(unittest.TestCase):
    def test_starts_at_viewer_then_wraps(self):
        c = S.Coverage(100)
        self.assertEqual(c.next_gap(40), (40, 100))
        c.add(40, 100)
        self.assertEqual(c.next_gap(50), (0, 40))
        c.add(0, 40)
        self.assertIsNone(c.next_gap(50))
        self.assertEqual(c.fraction, 1.0)

    def test_gap_stops_at_finished_part(self):
        c = S.Coverage(100)
        c.add(30, 50)
        self.assertEqual(c.next_gap(10), (10, 30))
        self.assertEqual(c.next_gap(35), (50, 100))


class Discovery(unittest.TestCase):
    EN = "1\n00:00:01,000 --> 00:00:02,000\nThis is what you have to do and it was not that\n\n" * 12

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def test_language_guess(self):
        self.assertEqual(S.guess_language("This is what you have and that was it for the day"), "en")
        self.assertEqual(S.guess_language("Je ne sais pas ce que vous avez dans la maison mais c'est bon"), "fr")
        self.assertEqual(S.guess_language("Я не знаю что это такое"), "ru")

    def test_name_tokens(self):
        self.assertEqual(S._lang_from_name(".French.forced"), "fr")
        self.assertEqual(S._lang_from_name("3_English"), "en")
        self.assertEqual(S._lang_from_name("_dut"), "nl")

    def test_sidecars_for_one_movie(self):
        video = make_video(self.dir / "Film.2001.mp4", 1)
        (self.dir / "Film.2001.srt").write_text(self.EN)
        (self.dir / "Subs").mkdir()
        (self.dir / "Subs" / "2_French.srt").write_text(self.EN)
        found = {s.lang: s for s in S.find_subtitle_sources(video)}
        self.assertEqual(set(found), {"en", "fr"})
        self.assertEqual(S.load_best(list(found.values()), "fr")[0].lang, "fr")
        self.assertEqual(S.load_best(list(found.values()))[0].lang, "en")

    def test_advert_file_is_ignored(self):
        video = make_video(self.dir / "Film.mp4", 1)
        (self.dir / "Film.srt").write_text("1\n00:00:02,000 --> 00:00:06,000\nProvided by some.site\n")
        self.assertEqual(S.find_subtitle_sources(video), [])

    def test_episode_only_gets_its_own_file(self):
        big = 51 * 1024 * 1024
        for n in (1, 2):
            with open(self.dir / f"Show.S01E0{n}.mkv", "wb") as f:
                f.truncate(big)
            (self.dir / f"show 1x0{n} en.srt").write_text(self.EN)
        found = S._sidecar_files(self.dir / "Show.S01E02.mkv")
        self.assertEqual([p.name for p, _ in found], ["show 1x02 en.srt"])


class Batching(unittest.TestCase):
    def test_batches_respect_limits_and_keep_everything(self):
        cues = [{"start": i, "end": i, "text": "x" * 100} for i in range(95)]
        batches = S.Translator.batches(cues)
        self.assertEqual(sum(map(len, batches)), 95)
        self.assertTrue(all(len(b) <= S.Translator.BATCH_CUES for b in batches))
        self.assertEqual(S.Translator.batches([]), [])

    def test_mismatched_reply_is_split_until_it_lines_up(self):
        original = S._google_translate
        S._google_translate = lambda text, lang, attempts=4: "merged" if "\n" in text else text.upper()
        try:
            self.assertEqual(S._translate_lines(["a", "b", "c"], "fr", lambda: False), ["A", "B", "C"])
        finally:
            S._google_translate = original


class Audio(unittest.TestCase):
    def test_reads_line_up_and_continue(self):
        video = make_video(Path(tempfile.mkdtemp()) / "a.mp4", 6)
        r = S.AudioReader(video, 16000)
        first, second, again = r.read(0, 2)[0], r.read(2, 4)[0], r.read(1, 2)[0]
        r.close()
        self.assertEqual((len(first), len(second), len(again)), (32000, 32000, 16000))
        corr = float((again * first[16000:]).sum() / ((again ** 2).sum() * (first[16000:] ** 2).sum()) ** .5)
        self.assertGreater(corr, 0.9)

    def test_silent_video_is_reported(self):
        video = make_video(Path(tempfile.mkdtemp()) / "a.mp4", 1, audio=False)
        with self.assertRaisesRegex(RuntimeError, "no sound"):
            S.AudioReader(video, 16000)


if __name__ == "__main__":
    unittest.main()
