import hashlib
import http.server
import tempfile
import threading
import unittest
from pathlib import Path

from src import downloads as D

DATA = bytes(range(256)) * 4096 * 3 + b"end"       # about 3 MB
SHA = hashlib.sha256(DATA).hexdigest()


class Server(http.server.BaseHTTPRequestHandler):
    flaky = 0
    served = 0

    def do_GET(self):
        a, b = map(int, self.headers["Range"][6:].split("-"))
        body = DATA[a:b + 1]
        self.send_response(206)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if Server.flaky > 0:
            Server.flaky -= 1
            body = body[:len(body) // 3]            # the connection drops part way
        Server.served += len(body)
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class Fetching(unittest.TestCase):
    def setUp(self):
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/x"
        self.target = Path(tempfile.mkdtemp()) / "sub" / "model.bin"
        self.piece, self.sleep = D.PIECE, D.time.sleep
        D.PIECE = 256 * 1024
        D.time.sleep = lambda s: None
        Server.flaky = Server.served = 0

    def tearDown(self):
        D.PIECE, D.time.sleep = self.piece, self.sleep
        self.server.shutdown()
        self.server.server_close()

    def test_whole_file_arrives_despite_dropped_connections(self):
        Server.flaky = 5
        seen = []
        D.fetch(self.url, self.target, len(DATA), SHA, seen.append)
        self.assertEqual(self.target.read_bytes(), DATA)
        self.assertAlmostEqual(max(seen), 1.0)
        self.assertEqual([p.name for p in self.target.parent.iterdir()], ["model.bin"])

    def test_continues_where_it_stopped(self):
        progress = []
        with self.assertRaises(D.Cancelled):
            D.fetch(self.url, self.target, len(DATA), SHA, progress.append,
                    lambda: bool(progress) and progress[-1] > 0.5)
        self.assertFalse(self.target.exists())
        Server.served = 0
        D.fetch(self.url, self.target, len(DATA), SHA)
        self.assertEqual(self.target.read_bytes(), DATA)
        self.assertLess(Server.served, len(DATA) * 0.8)

    def test_damaged_download_is_refused(self):
        with self.assertRaisesRegex(OSError, "damaged"):
            D.fetch(self.url, self.target, len(DATA), "0" * 64)
        self.assertFalse(self.target.exists())


if __name__ == "__main__":
    unittest.main()
