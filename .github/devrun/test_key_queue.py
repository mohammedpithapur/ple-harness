import concurrent.futures
import http.client
import threading
import time
import unittest
import tempfile
import json
from unittest.mock import patch
from contextlib import contextmanager
from pathlib import Path
from key_queue import Relay, Gate, ThreadingHTTPServer, keys, matrix, retry_delay, retry_seconds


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
        self.assertEqual(len(set(tasks)), len(tasks))
        self.assertTrue(tasks)
        self.assertEqual(tasks, [j["task"] for j in jobs])
        self.assertEqual({0, 1, 2, 3}, {j["slot"] for j in jobs})
        self.assertRaises(SystemExit, matrix, tasks, [])
        self.assertEqual(matrix(tasks, list(range(12)))["include"][0]["slots"], 6)

    def test_backoff(self):
        self.assertEqual(retry_delay("60", 1), 60)
        self.assertEqual(retry_delay(None, 2), 20)
        self.assertEqual(retry_delay("bad", 20), 120)

    def test_headers(self):
        with patch("key_queue.time.time", return_value=0):
            self.assertEqual(retry_seconds("Thu, 01 Jan 1970 00:01:20 GMT"), 80)
            self.assertEqual(retry_seconds("Wed, 31 Dec 1969 23:00:00 GMT"), 0)
        self.assertEqual(retry_seconds("1.75", "2200"), 2.2)
        self.assertEqual(retry_seconds("2", "1000"), 2)
        for invalid in ("", None, "-1", "inf", "nan", "9" * 400):
            self.assertEqual(retry_seconds(invalid), 0)

    def test_adaptive_spacing(self):
        with patch("key_queue.time.monotonic", return_value=0.) as clock, \
             patch("key_queue.time.sleep") as sleep, \
             patch("key_queue.random.uniform", return_value=0.), patch("builtins.print"):
            def advance(seconds):
                clock.return_value += seconds
            sleep.side_effect = advance
            gate = Gate()
            def call(code, duration=0, complete=True):
                with gate.turn() as allowed:
                    self.assertTrue(allowed)
                    gate.response(code, None)
                    advance(duration)
                    gate.finish("model", code, complete)
                return gate.sleep_s
            self.assertEqual(call(429), 2)
            self.assertEqual(call(200), 10)
            self.assertEqual(call(429), 8)
            self.assertEqual(gate.period, 12)
            self.assertEqual(call(200, duration=18), 12)
            self.assertEqual(call(200), 2)  # long response paid the spacing cost
            call(200, complete=False)
            self.assertEqual(gate.io_errors, 1)
            for _ in range(4):
                call(200)
            self.assertEqual(gate.period, 12)
            call(200)
            self.assertAlmostEqual(gate.period, 9.6)
            for _ in range(50):
                call(200)
            self.assertEqual(gate.period, 2)
            for _ in range(8):
                call(429)
            self.assertEqual(gate.period, 30)
            self.assertEqual(gate.delay, 120)

    def test_long_retry_suppresses_dispatch(self):
        gate = Gate(0)
        with gate.turn():
            gate.response(429, "7200")
        with gate.turn() as allowed:
            self.assertFalse(allowed)
        self.assertGreater(gate.ready - time.monotonic(), 7100)
        self.assertEqual(gate.calls, 1)

    def test_error_releases_slot(self):
        gate = Gate(0)
        with self.assertRaises(RuntimeError), gate.turn():
            raise RuntimeError()
        with gate.turn():
            self.assertEqual(len(gate.waiters), 1)

    def test_concurrent_clients(self):
        with tempfile.TemporaryDirectory() as tmp, server(Fake) as upstream, server(Relay) as relay:
            upstream.times = []
            relay.connect = lambda: http.client.HTTPConnection(*upstream.server_address)
            relay.key, relay.token, relay.gate = "upstream", "local", Gate()
            metrics = Path(tmp) / "stats.jsonl"
            relay.gate.metrics = metrics
            def send(token):
                c = http.client.HTTPConnection(*relay.server_address, timeout=35)
                c.request("POST", "/v1/chat/completions", b"{}",
                          {"Authorization": "Bearer " + token})
                with c.getresponse() as r:
                    return r.status, r.read()
            self.assertEqual(send("bad")[0], 403)
            with concurrent.futures.ThreadPoolExecutor(3) as workers:
                results = list(workers.map(send, ["local", "local-judge", "local-probe"]))
            self.assertEqual(sorted(results), [(200, b"startend")] * 2 + [(429, b"startend")])
            a, b, c = upstream.times
            self.assertGreaterEqual(b[0] - a[1], 10)
            self.assertGreaterEqual(c[0] - b[0], 7.95)
            self.assertEqual(relay.gate.limited, 1)
            rows = [json.loads(x) for x in metrics.read_text().splitlines()]
            self.assertEqual({r["role"] for r in rows}, {"model", "judge", "probe"})
            self.assertEqual([r["status"] for r in rows], [429, 200, 200])
            self.assertTrue(all(r["complete"] for r in rows))
            self.assertNotRegex(metrics.read_text(), "upstream|local|startend")
            self.assertEqual(relay.gate.ok, 2)


if __name__ == "__main__":
    unittest.main()
