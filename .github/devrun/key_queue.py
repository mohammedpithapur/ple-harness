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


class Gate:
    """Only the head of the FIFO can mutate pacing state or forward a call.

    Preserve the post-stream gap, but charge adaptive spacing from request
    start so a lengthy model response absorbs the extra spacing itself.
    """
    def __init__(self, gap=2, metrics=None):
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
        try:
            head = time.monotonic()
            self.queue_s = head - queued
            self.wait += self.queue_s
            self.start = head
            self.delay = 0.
            # Never tie up a worker or send a request early for extreme hints.
            if self.ready - head > 300:
                yield False
                return
            self.sleep_s = max(0., self.ready - head)
            time.sleep(self.sleep_s)
            self.start = time.monotonic()
            self.pacing += self.sleep_s
            self.cooling += max(0., self.cooldown_until - head)
            yield True
        finally:
            with self.cv:
                end = time.monotonic()
                self.cooldown_until = max(self.cooldown_until, end + self.delay)
                self.ready = max(self.cooldown_until, end + self.gap, self.start + self.period)
                self.waiters.popleft()
                self.cv.notify_all()

    def response(self, status, after, millis=None):
        self.calls += 1
        if status == 429:
            self.limited += 1
            self.failures += 1
            self.healthy = 0
            self.period = min(30., max(8., self.period * 1.5))
            self.delay = retry_delay(after, self.failures, millis) + random.uniform(0, 1)
        elif status == 503:
            self.delay = retry_delay(after, 1, millis)

    def finish(self, role, status, complete):
        # HTTP completion means the body was relayed, not that grading succeeded.
        if not complete:
            self.io_errors += 1
        if complete and 200 <= status < 300:
            self.ok += 1
            self.failures = 0
            self.healthy += 1
            if self.healthy == 5:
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
                self.send_header("Retry-After", str(math.ceil(srv.gate.ready - time.monotonic())))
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
        srv.gate = Gate(metrics=os.environ.get("PLE_QUEUE_METRICS"))
        srv.connect = lambda: http.client.HTTPSConnection("integrate.api.nvidia.com", timeout=300)
        print(srv.server_port, flush=True)
        srv.serve_forever()


if __name__ == "__main__":
    main()
