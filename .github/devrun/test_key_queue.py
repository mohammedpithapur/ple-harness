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
from key_queue import budget, summary, Relay, Gate, ThreadingHTTPServer, keys, matrix, retry_delay, retry_seconds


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
        tasks = ["synthetic-"+str(i) for i in range(8)]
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
            self.assertEqual(gate.period,12)  # retain spacing across clustered limits
            for _ in range(8):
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
                    if r.status==429:
                        self.assertEqual(r.getheader("X-PLE-Paced"),"1")
                        self.assertGreaterEqual(int(r.getheader("Retry-After")),10)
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


class Timing(unittest.TestCase):
    def test_fresh_budget(self):
        self.assertEqual(budget(0), (20700,16800))

    def test_setup_charged_once(self):
        window,solver=budget(600)
        self.assertEqual((window,solver),(20100,16200))
        self.assertEqual(21600-600-solver,80*60)

    def test_max_setup_bound(self):
        self.assertEqual(budget(9600)[1],7200)

    def test_no_short_run(self):
        self.assertRaises(ValueError,budget,9601)

    def test_bad_clock(self):
        self.assertRaises(ValueError,budget,-1)

    def test_noninteger(self):
        self.assertRaises(ValueError,budget,5.5)

    def test_grading_grace(self):
        window,solver=budget(241)
        self.assertEqual(window-180-solver,62*60)
        self.assertEqual(21600-window-241,15*60)

    def test_closed_deadline(self):
        g=Gate(0,deadline=0.)
        with g.turn() as ok:
            self.assertFalse(ok)
        self.assertEqual(g.calls,0)

    def test_block_before_sleep(self):
        g=Gate(5,deadline=time.monotonic()+1)
        with patch("key_queue.time.sleep") as sleeper, g.turn() as ok:
            self.assertFalse(ok)
            sleeper.assert_not_called()

    def test_expired_during_sleep(self):
        with patch("key_queue.time.monotonic", side_effect=[0,0,0,5,5]), patch("key_queue.time.sleep"):
            g=Gate(2, deadline=4)
            with g.turn() as ok:
                self.assertFalse(ok)
        self.assertFalse(g.waiters)

    def test_deferral_cannot_extend_ready(self):
        g=Gate(0)
        g.ready=time.monotonic()+600
        before=g.ready
        with g.turn() as ok:
            self.assertFalse(ok)
        self.assertEqual(before,g.ready)

    def test_transient_503(self):
        g=Gate()
        with patch("key_queue.random.uniform",return_value=0):
            g.response(503,"2")
            self.assertEqual(g.delay,10)
            g.response(503,None)
            self.assertEqual(g.delay,20)
            self.assertEqual(g.limited,0)

    def test_throttle_hint_exceeds_cap(self):
        g=Gate()
        g.response(429,"800")
        self.assertGreaterEqual(g.delay,800)

    def test_both_hints(self):
        g=Gate()
        g.response(429,"24","33000")
        self.assertGreaterEqual(g.delay,33)

    def test_adaptive_period_floor(self):
        g=Gate()
        g.period=25
        g.response(429,None)
        self.assertGreaterEqual(g.delay,30)

    def test_no_relax_on_error(self):
        g=Gate()
        g.period=18
        with patch("builtins.print"):
            for _ in range(7):
                g.finish("model",200,False)
        self.assertEqual(g.period,18)

    def test_recover_after_healthy(self):
        g=Gate()
        g.period=10
        with patch("builtins.print"):
            for _ in range(5):
                g.response(200,None)
                g.finish("model",200,True)
        self.assertEqual(g.period,8)

    def test_role_summary(self):
        with tempfile.TemporaryDirectory() as d:
            f=Path(d)/"stats"
            f.write_text("\n".join(json.dumps(dict(role=r,status=c,complete=c!=0,queue_s=1,
                sleep_s=2, service_s=3)) for r,c in [("judge",429),("model",200),("model",0)]))
            m,j,p=summary(f)
            self.assertIn("model calls=1 upstream_429=0 ok=1 io_errors=1",m)
            self.assertIn("judge calls=1 upstream_429=1 ok=0 io_errors=0",j)
            self.assertIn("probe calls=0",p)

    def test_summary_ignore_partial(self):
        with tempfile.TemporaryDirectory() as d:
            f=Path(d)/"stats"
            f.write_text('{"role":"model","status":200,')
            self.assertTrue(all("calls=0" in line for line in summary(f)))

    def test_safe_aggregate(self):
        with tempfile.TemporaryDirectory() as d:
            f=Path(d)/"stats"
            f.write_text(json.dumps(dict(role="judge",status=200,complete=True,
                        queue_s=0,sleep_s=0,service_s=1,note="hidden sample")))
            self.assertNotIn("hidden",str(list(summary(f))))

    def test_ignore_impossible_time(self):
        with tempfile.TemporaryDirectory() as d:
            f=Path(d)/"stats"
            f.write_text(json.dumps(dict(role="probe",status=200,complete=True,
                        queue_s=-1,sleep_s=0,service_s=1)))
            self.assertTrue(all("calls=0" in line for line in summary(f)))

if __name__ == "__main__":
    unittest.main()
