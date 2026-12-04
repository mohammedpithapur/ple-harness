"""Local stand-in for the competition's model proxy, for `kit check` only.

Serves the google-cloud model names over OpenAI Chat Completions and forwards
every request to NVIDIA's free endpoint with the model swapped, so the smoke
test can run without Google Cloud billing. Local use only.

  python3 dev/proxy.py [port] [nvidia-model]      (default 4000, Nemotron 3.5 Super)
then: MODEL_PROXY_URL=http://localhost:4000 MODEL_PROXY_KEY=<anything>
"""
import json
import os
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 4000
TARGET = sys.argv[2] if len(sys.argv) > 2 else "nvidia/nemotron-3.5-super-vl-120b-a12b"
UPSTREAM = os.environ.get("UPSTREAM", "https://integrate.api.nvidia.com/v1")
ENV = os.path.expanduser(os.environ.get("PLE_ENV", "~/secrets/local.env"))


def key() -> str:
  if os.environ.get("NVIDIA_API_KEY"):
    return os.environ["NVIDIA_API_KEY"]
  for line in open(ENV):
    if line.startswith("NVIDIA_API_KEY="):
      return line.strip().split("=", 1)[1]
  raise SystemExit("NVIDIA_API_KEY not found")


KEY = key()


class Handler(BaseHTTPRequestHandler):
  protocol_version = "HTTP/1.1"

  def log_message(self, fmt, *args):  # quiet
    sys.stderr.write("proxy: " + (fmt % args) + "\n")

  def do_GET(self):
    body = json.dumps({"object": "list", "data": [{"id": "gpt-oss-120b", "object": "model"}]}).encode()
    self.send_response(200)
    self.send_header("Content-Type", "application/json")
    self.send_header("Content-Length", str(len(body)))
    self.end_headers()
    self.wfile.write(body)

  def do_POST(self):
    raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
    try:
      data = json.loads(raw)
      data["model"] = TARGET
      raw = json.dumps(data).encode()
    except ValueError:
      pass
    path = self.path.split("/v1", 1)[-1] if "/v1" in self.path else self.path
    req = urllib.request.Request(
        UPSTREAM + path, raw,
        {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json",
         "Accept": self.headers.get("Accept", "*/*")},
    )
    try:
      resp = urllib.request.urlopen(req, timeout=900)
      status = resp.status
    except urllib.error.HTTPError as e:
      resp, status = e, e.code
    self.send_response(status)
    self.send_header("Content-Type", resp.headers.get("Content-Type", "application/json"))
    self.send_header("Transfer-Encoding", "chunked")
    self.end_headers()
    while True:
      chunk = resp.read1(65536) if hasattr(resp, "read1") else resp.read(65536)
      if not chunk:
        break
      self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
      self.wfile.flush()
    self.wfile.write(b"0\r\n\r\n")


if __name__ == "__main__":
  print(f"proxy on :{PORT} -> {UPSTREAM} as {TARGET}", flush=True)
  ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
