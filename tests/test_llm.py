import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from tests.util import make_video     # noqa: F401  (sets up the isolated environment)
from src import llm

# Behaves like llama.cpp's server as far as Narsil can tell. The prompt says what to do.
STAND_IN = f'''#!{sys.executable}
import http.server, json, os, sys, time
port = int(sys.argv[sys.argv.index("--port") + 1])
if "broken" in sys.argv[sys.argv.index("-m") + 1]:
    sys.exit(3)
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
    def do_POST(self):
        if self.headers.get("Authorization") != "Bearer " + os.environ["LLAMA_API_KEY"]:
            self.send_response(401); self.end_headers(); return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(200); self.end_headers()
        if body["prompt"] == "crash":
            os._exit(1)
        for word in body["prompt"].split():
            self.wfile.write(b"data: " + json.dumps({{"content": word + " "}}).encode() + b"\\n\\n")
            self.wfile.flush()
            time.sleep(0.02)
        self.wfile.write(b'data: {{"content": "", "stop": true}}\\n\\n')
    def log_message(self, *a): pass
http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
'''


class ServerTest(unittest.TestCase):
    def setUp(self):
        script = Path(tempfile.mkdtemp()) / "stand-in"
        script.write_text(STAND_IN)
        script.chmod(0o755)
        self.real = llm.program
        llm.program = lambda: script
        self.server = llm.Server("model.gguf")

    def tearDown(self):
        self.server.stop()
        llm.program = self.real

    def ask(self, prompt, cancelled=lambda: False):
        return "".join(self.server.complete(prompt, 10, [], cancelled))

    def test_answers_and_is_reused(self):
        self.assertEqual(self.ask("bonjour tout le monde"), "bonjour tout le monde ")
        first = self.server.process.pid
        self.ask("encore")
        self.assertEqual(self.server.process.pid, first)

    def test_closes_when_not_needed(self):
        self.server.IDLE_SECONDS = 0.2
        self.ask("un")
        process = self.server.process
        time.sleep(0.8)
        self.assertIsNotNone(process.poll())
        self.assertEqual(self.ask("deux"), "deux ")         # and starts again

    def test_recovers_after_a_crash(self):
        with self.assertRaises(Exception):
            self.ask("crash")
        self.assertEqual(self.ask("ça va"), "ça va ")

    def test_a_program_that_will_not_start_is_reported(self):
        self.server.model = Path("broken.gguf")
        with self.assertRaisesRegex(RuntimeError, "engine stopped"):
            self.ask("un")

    def test_cancel_stops_the_answer(self):
        stop = threading.Event()
        threading.Timer(0.6, stop.set).start()
        begun = time.monotonic()
        self.ask("mot " * 500, stop.is_set)
        self.assertLess(time.monotonic() - begun, 3)


if __name__ == "__main__":
    unittest.main()
