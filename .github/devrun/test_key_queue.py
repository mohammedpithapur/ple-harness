import concurrent.futures
import http.client
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from key_queue import Relay, Gate, ThreadingHTTPServer, keys, matrix, retry_delay


@contextmanager
def server(handler):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as s:
        thread = threading.Thread(target=s.serve_forever)
        thread.start()
        try:
            yield s
        finally:
            s.shutdown()
            thread.join()


class Fake(Relay):
    def do_POST(self):
        if self.headers["Authorization"] != "Bearer upstream":
            return self.send_error(403)
        self.rfile.read(int(self.headers["Content-Length"]))
        times = self.server.times
        times.append([time.monotonic()])
        self.send_response(429 if len(times) == 1 else 200)
        self.send_header("Retry-After", "3")
        self.end_headers()
        self.wfile.write(b"start")
        time.sleep(.1)
        times[-1].append(time.monotonic())
        self.wfile.write(b"end")


class Tests(unittest.TestCase):
    def test_plan(self):
        tasks = Path(__file__).with_name("tasks-panel.txt").read_text().split()
        pool = keys("a, b;c\na,d")
        jobs = matrix(tasks, pool)["include"]
        self.assertEqual(len(set(tasks)), 29)
        self.assertEqual(tasks, [j["task"] for j in jobs])
        self.assertEqual({0, 1, 2, 3}, {j["slot"] for j in jobs})
        self.assertRaises(SystemExit, matrix, tasks, [])
        self.assertEqual(matrix(tasks, list(range(12)))["include"][0]["slots"], 6)

    def test_backoff(self):
        self.assertEqual(retry_delay("60", 1), 60)
        self.assertEqual(retry_delay(None, 2), 10)
        self.assertEqual(retry_delay("bad", 20), 120)

    def test_error_releases_slot(self):
        gate = Gate(0)
        with self.assertRaises(RuntimeError), gate.turn():
            raise RuntimeError()
        with gate.turn():
            self.assertEqual(len(gate.waiters), 1)

    def test_concurrent_clients(self):
        with server(Fake) as upstream, server(Relay) as relay:
            upstream.times = []
            relay.connect = lambda: http.client.HTTPConnection(*upstream.server_address)
            relay.key, relay.token, relay.gate = "upstream", "local", Gate()
            def send(token):
                c = http.client.HTTPConnection(*relay.server_address, timeout=20)
                c.request("POST", "/v1/chat/completions", b"{}",
                          {"Authorization": "Bearer " + token})
                with c.getresponse() as r:
                    return r.status, r.read()
            self.assertEqual(send("bad")[0], 403)
            with concurrent.futures.ThreadPoolExecutor(3) as workers:
                results = list(workers.map(send, ["local"] * 3))
            self.assertEqual(sorted(results), [(200, b"startend")] * 2 + [(429, b"startend")])
            a, b, c = upstream.times
            self.assertGreaterEqual(b[0] - a[1], 5)
            self.assertGreaterEqual(c[0] - b[1], 2)
            self.assertEqual(relay.gate.limited, 1)


if __name__ == "__main__":
    unittest.main()
