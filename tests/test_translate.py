import threading
import time
import unittest

from tests.util import make_video     # noqa: F401  (sets up the isolated environment)
from src import translate as T

FR = ("fr", "French")


def cue(second, text):
    return {"start": second * 1000, "end": second * 1000 + 900, "text": text}


class FakeEngine:
    """Upper-cases instead of translating, and remembers what it was asked."""

    def __init__(self, skip=(), delay=0.0):
        self.asked, self.context, self.skip, self.delay = [], [], set(skip), delay

    def translate(self, lines, source, target, before=None, cancelled=lambda: False):
        self.asked.append(list(lines))
        self.context.append(before)
        for i, line in enumerate(lines):
            time.sleep(self.delay)
            if line not in self.skip:
                yield i, line.upper()


class Dialogue(unittest.TestCase):
    def run_all(self, cues, playhead=0, engine=None):
        engine = engine or FakeEngine()
        seen = []
        t = T.DialogueTranslator(FR, lambda: playhead, lambda: False, seen.extend, lambda: engine)
        t.submit(cues)
        return t.finish(), seen, engine, t

    def test_everything_is_translated_once_and_in_order(self):
        cues = [cue(i * 2, f"line {i}.") for i in range(60)]
        out, seen, _, _ = self.run_all(cues)
        self.assertEqual([c["text"] for c in out], [f"LINE {i}." for i in range(60)])
        self.assertEqual(len(seen), 60)

    def test_starts_with_what_the_viewer_sees_next(self):
        cues = [cue(i * 2, f"line {i}.") for i in range(60)]
        _, seen, engine, _ = self.run_all(cues, playhead=80_000)
        self.assertGreaterEqual(seen[0]["start"], 76_000)
        self.assertLessEqual(len(engine.asked[0]), T.DialogueTranslator.FIRST_BATCH)
        self.assertEqual(seen[-1]["start"] < 76_000, True)

    def test_sentence_is_not_split_between_requests(self):
        cues = [cue(i, "it goes on") for i in range(6)] + [cue(6, "and ends.")] + [cue(7, "Next one.")]
        _, _, engine, _ = self.run_all(cues)
        self.assertEqual(engine.asked[0][-1], "and ends.")

    def test_earlier_dialogue_is_given_as_context_but_not_across_scenes(self):
        near = [cue(i * 2, f"a{i}.") for i in range(10)]
        far = [cue(500 + i * 2, f"b{i}.") for i in range(2)]
        _, _, engine, _ = self.run_all(near + far)
        self.assertIsNone(engine.context[0])
        said, answer = engine.context[1]
        self.assertEqual([s.upper() for s in said], answer)
        self.assertIsNone(engine.context[[a[0] for a in engine.asked].index("b0.")])

    def test_a_line_the_model_leaves_out_keeps_its_original_text(self):
        out, _, engine, t = self.run_all([cue(0, "one."), cue(2, "two.")], engine=FakeEngine(skip=["two."]))
        self.assertEqual([c["text"] for c in out], ["ONE.", "two."])
        self.assertEqual(t.untranslated, 1)
        self.assertEqual(engine.asked[1], ["two."])     # asked again on its own first

    def test_drafts_are_shown_but_not_kept(self):
        engine, seen = FakeEngine(delay=0.05), []
        t = T.DialogueTranslator(FR, lambda: 0, lambda: False, seen.extend, lambda: engine)
        t.submit([dict(cue(i, f"rough {i}."), draft=True) for i in range(8)])
        time.sleep(0.1)
        t.submit([cue(i, f"good {i}.") for i in range(8)])
        self.assertEqual([c["text"] for c in t.finish()], [f"GOOD {i}." for i in range(8)])
        drafts = [c for c in seen if c.get("draft")]
        self.assertTrue(0 < len(drafts) < 8, len(drafts))

    def test_failure_to_load_is_reported(self):
        def broken():
            raise OSError("no model")
        t = T.DialogueTranslator(FR, lambda: 0, lambda: False, lambda c: None, broken)
        t.submit([cue(0, "x")])
        with self.assertRaisesRegex(RuntimeError, "no model"):
            t.finish()

    def test_stops_quickly_when_cancelled(self):
        stop = threading.Event()
        seen = []
        t = T.DialogueTranslator(FR, lambda: 0, stop.is_set, seen.extend, lambda: FakeEngine(delay=0.02))
        t.submit([cue(i, f"{i}.") for i in range(500)])
        time.sleep(0.2)
        stop.set()
        t.abandon()
        t._thread.join(2)
        self.assertFalse(t._thread.is_alive())
        self.assertLess(len(seen), 100)


class Reply(unittest.TestCase):
    def test_only_numbered_lines_count(self):
        read = lambda line: list(T.Engine._numbered(line, 3))
        self.assertEqual(read("2. Bonjour."), [(1, "Bonjour.")])
        self.assertEqual(read("3) 1984 était bien."), [(2, "1984 était bien.")])
        self.assertEqual(read("Voici la traduction :") + read("9. trop") + read("1. "), [])


if __name__ == "__main__":
    unittest.main()
