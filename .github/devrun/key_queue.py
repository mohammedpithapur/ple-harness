"""Development only. One exclusive Actions slot per key, one FIFO per slot."""
import hmac
import http.client
import json
import math
import os
import random
import re
import sys
import threading
import time
from collections import deque
from contextlib import contextmanager
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def keys(raw):
    return list(dict.fromkeys(re.findall(r"[^\s,;]+", raw)))


def matrix(tasks, pool):
    if not pool:
        raise SystemExit("No API keys configured")
    count = min(6, len(pool))
    return {"include": [dict(task=t, slot=i % count, slots=count)
                        for i, t in enumerate(tasks)]}


def retry_seconds(header, millis=None):
    """Take the more conservative of valid hints. Reject NaN and infinity."""
    value = (header or "").strip()
    seconds = 0.
    if re.fullmatch(r"\d+(?:\.\d+)?", value):
        seconds = float(value)
    elif value:
        try:
            when = parsedate_to_datetime(value)
            if when.tzinfo:
                seconds = when.timestamp() - time.time()
        except (TypeError, ValueError, OverflowError, OSError):
            pass
    ms = (millis or "").strip()
    extra = float(ms) / 1000 if re.fullmatch(r"\d+(?:\.\d+)?", ms) else 0.
    return max(0., seconds if math.isfinite(seconds) else 0.,
               extra if math.isfinite(extra) else 0.)


def retry_delay(header, failures, millis=None):
    fallback = min(120, 10 * 2 ** min(4, max(0, failures - 1)))
    return max(fallback, retry_seconds(header, millis))


def budget(elapsed):
    """Allow grading and teardown 65 minutes and retain 15 for encrypted export."""
    if type(elapsed) is not int or elapsed < 0:
        raise ValueError("invalid elapsed seconds")
    window = 345*60 - elapsed
    solver = window - 65*60
    if solver < 7200:
        raise ValueError("insufficient solver time")
    return window, solver


def summary(path):
    """Report allowlisted per-role counters. Never relay raw metrics or responses."""
    buckets = {r: dict(calls=0, upstream_429=0, ok=0, io_errors=0, wait_s=0.,
                       pace_s=0., service_s=0.) for r in ("model", "judge", "probe")}
    with path.open(encoding="ascii") as f:
        for line in f:
            try:
                row = json.loads(line)
                b = buckets[row["role"]]
                code, complete = row["status"], row["complete"]
                if type(code) is not int or not (code == 0 or 100 <= code <= 599) or type(complete) is not bool:
                    continue
                durations = [float(row[k]) for k in ("queue_s", "sleep_s", "service_s")]
                if any(not 0 <= v <= 21600 for v in durations):
                    continue
            except (ValueError, TypeError, KeyError, OverflowError):
                # Last append may be in progress during heartbeat.
                continue
            b["calls"] += int(code > 0)
            b["upstream_429"] += int(code == 429)
            b["ok"] += int(complete and 200 <= code < 300)
            b["io_errors"] += int(not complete)
            for key, value in zip(("wait_s","pace_s","service_s"), durations):
                b[key] += value
    for role, b in buckets.items():
        yield "queue_role=" + role + " " + " ".join(f"{k}={round(v,1)}" for k,v in b.items())


class Gate:
    """Only the head of the FIFO can mutate pacing state or forward a call.

    Preserve the post-stream gap, but charge adaptive spacing from request
    start so a lengthy model response absorbs the extra spacing itself.
    """
    def __init__(self, gap=2, metrics=None, deadline=math.inf):
        self.deadline = deadline
        self.recent_limits = deque(maxlen=16)
        self.cv = threading.Condition()
        self.waiters = deque()
        self.origin = time.monotonic()
        self.ready = self.origin + gap
        self.cooldown_until = 0.
        self.gap = self.period = gap
        self.failures = self.healthy = 0
        self.calls = self.limited = self.ok = self.io_errors = 0
        self.wait = self.pacing = self.cooling = 0.
        self.metrics = metrics

    @contextmanager
    def turn(self):
        ticket = object()
        queued = time.monotonic()
        with self.cv:
            self.waiters.append(ticket)
            self.cv.wait_for(lambda: self.waiters[0] is ticket)
        dispatched = False
        try:
            head = time.monotonic()
            self.queue_s = head - queued
            self.wait += self.queue_s
            self.start = head
            self.delay = 0.
            # Never tie up a worker or send a request early for extreme hints.
            if self.ready - head > 300 or max(head, self.ready) >= self.deadline:
                yield False
                return
            self.sleep_s = max(0., self.ready - head)
            time.sleep(self.sleep_s)
            self.start = time.monotonic()
            self.pacing += self.sleep_s
            self.cooling += max(0., self.cooldown_until - head)
            if self.start >= self.deadline:
                yield False
                return
            dispatched = True
            yield True
        finally:
            with self.cv:
                end = time.monotonic()
                if dispatched:
                    self.cooldown_until = max(self.cooldown_until, end + self.delay)
                    self.ready = max(self.cooldown_until, end + self.gap, self.start + self.period)
                self.waiters.popleft()
                self.cv.notify_all()

    def response(self, status, after, millis=None):
        self.calls += 1
        self.recent_limits.append(status == 429)
        if status == 429:
            self.limited += 1
            self.failures += 1
            self.healthy = 0
            self.period = min(30., max(8., self.period * 1.5))
            # Send one coordinated hint so a retry is not admitted before either timer.
            self.delay = max(self.period, retry_delay(after, self.failures, millis)) + random.uniform(0, 1)
        elif status == 503:
            self.failures += 1
            self.delay = max(self.period, retry_delay(after, self.failures, millis)) + random.uniform(0, 1)

    def finish(self, role, status, complete):
        # HTTP completion means the body was relayed, not that grading succeeded.
        if not complete:
            self.io_errors += 1
        if complete and 200 <= status < 300:
            self.ok += 1
            self.failures = 0
            self.healthy += 1
            # Avoid oscillation when a short successful burst interrupts repeated limits.
            if self.healthy >= 5 and sum(self.recent_limits) <= 1:
                self.period = max(self.gap, self.period * .8)
                self.healthy = 0
        else:
            self.healthy = 0
        if self.metrics:
            row = dict(role=role, status=status, complete=complete,
                       start_s=round(self.start - self.origin, 3),
                       queue_s=round(self.queue_s, 3), sleep_s=round(self.sleep_s, 3),
                       service_s=round(time.monotonic() - self.start, 3),
                       cooldown_s=round(self.delay, 3), period_s=round(self.period, 3))
            try:
                with open(self.metrics, 'a', encoding='ascii') as f:
                    print(json.dumps(row), file=f)
            except OSError:
                print("queue metrics disabled: write failed", file=sys.stderr)
                self.metrics = None
        print(f"calls={self.calls} upstream_429={self.limited} ok={self.ok} "
              f"io_errors={self.io_errors} wait_s={self.wait:.1f} "
              f"pace_s={self.pacing:.1f} cooldown_s={self.cooling:.1f}", flush=True)


class Relay(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        srv = self.server
        auth = self.headers.get("Authorization", "").encode()
        role = next((name for name, suffix in (("model", ""), ("judge", "-judge"),
                                               ("probe", "-probe"))
                     if hmac.compare_digest(auth, ("Bearer " + srv.token + suffix).encode())), None)
        if role is None:
            return self.send_error(403)
        if self.path not in ("/v1/chat/completions", "/v1/responses"):
            return self.send_error(404)
        size = self.headers.get("Content-Length", "")
        if not re.fullmatch("[0-9]{1,9}", size) or int(size) > 128 * 1024**2:
            return self.send_error(413)
        body = self.rfile.read(int(size))
        if len(body) != int(size):
            return self.send_error(400)
        with srv.gate.turn() as eligible:
            if not eligible:
                self.send_response(429)
                self.send_header("X-PLE-Paced", "1")
                self.send_header("Retry-After", str(max(1, math.ceil(srv.gate.ready - time.monotonic()))))
                self.end_headers()
                return
            conn = srv.connect()
            started = complete = False
            status = 0
            try:
                conn.request("POST", self.path, body, {
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + srv.key,
                })
                with conn.getresponse() as reply:
                    status = reply.status
                    srv.gate.response(status, reply.getheader("Retry-After"),
                                      reply.getheader("retry-after-ms"))
                    self.send_response(status)
                    for name in ("Content-Type", "Content-Length"):
                        if reply.getheader(name):
                            self.send_header(name, reply.getheader(name))
                    if srv.gate.delay:
                        self.send_header("X-PLE-Paced", "1")
                        self.send_header("Retry-After", str(math.ceil(srv.gate.delay)))
                    started = True
                    self.end_headers()
                    while block := reply.read1(65536):
                        self.wfile.write(block)
                    complete = not reply.length
            except (OSError, http.client.HTTPException):
                if not started:
                    self.send_error(502)
            finally:
                conn.close()
                srv.gate.finish(role, status, complete)


def main():
    if sys.argv[1] == "summary":
        for line in summary(Path(sys.argv[2])):
            print(line)
        return
    if sys.argv[1] == "budget":
        try:
            print(*budget(int(sys.argv[2])))
        except ValueError:
            raise SystemExit("Insufficient time remaining")
        return
    pool = keys(os.environ.pop("NVIDIA_KEYS"))
    if sys.argv[1] == "plan":
        print(json.dumps(matrix(Path(sys.argv[2]).read_text().split(), pool)))
        return
    slot = int(os.environ["PLE_SLOT"])
    if not 0 <= slot < min(6, len(pool)) == int(os.environ["PLE_SLOTS"]):
        raise SystemExit("Key pool changed or invalid slot")
    with ThreadingHTTPServer((sys.argv[1], 0), Relay) as srv:
        srv.key = pool[slot]
        srv.token = os.environ.pop("PLE_LOCAL_TOKEN")
        cutoff = float(os.environ.get("PLE_RELAY_CUTOFF", "inf"))
        srv.gate = Gate(metrics=os.environ.get("PLE_QUEUE_METRICS"),
                        deadline=time.monotonic() + (cutoff - time.time()))
        srv.connect = lambda: http.client.HTTPSConnection("integrate.api.nvidia.com", timeout=300)
        print(srv.server_port, flush=True)
        srv.serve_forever()


if __name__ == "__main__":
    main()
