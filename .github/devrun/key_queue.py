"""Development only. One exclusive Actions slot per key, one FIFO per slot."""
import hmac
import http.client
import json
import os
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


def retry_delay(header, failures):
    fallback = min(120, 5 * 2 ** min(5, failures - 1))
    try:
        seconds = int(header)
    except (ValueError, TypeError):
        try:
            seconds = parsedate_to_datetime(header or "").timestamp() - time.time()
        except (TypeError, ValueError, OverflowError, OSError):
            seconds = 0
    return max(fallback, seconds)


class Gate:
    def __init__(self, gap=2):
        self.cv = threading.Condition()
        self.waiters = deque()
        self.ready = time.monotonic() + gap
        self.gap = gap
        self.failures = 0
        self.calls = self.limited = 0

    @contextmanager
    def turn(self):
        ticket = object()
        with self.cv:
            self.waiters.append(ticket)
            self.cv.wait_for(lambda: self.waiters[0] is ticket)
        try:
            time.sleep(max(0, self.ready - time.monotonic()))
            self.delay = self.gap
            yield
        finally:
            with self.cv:
                self.ready = time.monotonic() + self.delay
                self.waiters.popleft()
                self.cv.notify_all()

    def response(self, status, after):
        self.calls += 1
        if status == 429:
            self.limited += 1
            self.failures += 1
            self.delay = max(self.gap, retry_delay(after, self.failures))
        elif status == 503 and after:
            self.delay = max(self.gap, retry_delay(after, 1))
        elif 200 <= status < 300:
            self.failures = 0


class Relay(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        srv = self.server
        if not hmac.compare_digest(self.headers.get("Authorization", "").encode(),
                                   ("Bearer " + srv.token).encode()):
            return self.send_error(403)
        if self.path not in ("/v1/chat/completions", "/v1/responses"):
            return self.send_error(404)
        size = self.headers.get("Content-Length", "")
        if not re.fullmatch("[0-9]{1,9}", size) or int(size) > 128 * 1024**2:
            return self.send_error(413)
        body = self.rfile.read(int(size))
        if len(body) != int(size):
            return self.send_error(400)
        with srv.gate.turn():
            conn = srv.connect()
            started = False
            try:
                conn.request("POST", self.path, body, {
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + srv.key,
                })
                with conn.getresponse() as reply:
                    srv.gate.response(reply.status, reply.getheader("Retry-After"))
                    print(f"calls={srv.gate.calls} upstream_429={srv.gate.limited}", flush=True)
                    self.send_response(reply.status)
                    for name in ("Content-Type", "Retry-After", "Content-Length"):
                        if reply.getheader(name):
                            self.send_header(name, reply.getheader(name))
                    started = True
                    self.end_headers()
                    while block := reply.read1(65536):
                        self.wfile.write(block)
            except (OSError, http.client.HTTPException):
                if not started:
                    self.send_error(502)
            finally:
                conn.close()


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
        srv.gate = Gate()
        srv.connect = lambda: http.client.HTTPSConnection("integrate.api.nvidia.com", timeout=300)
        print(srv.server_port, flush=True)
        srv.serve_forever()


if __name__ == "__main__":
    main()
