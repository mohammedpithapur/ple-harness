"""Quick check that a model on NVIDIA's free endpoint answers and can call tools.

  python3 dev/smoke_model.py <model-id> [<model-id> ...]
Prints status, latency and whether a tool call came back. Never prints the key.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

ENV = os.path.expanduser("~/secrets/local.env")
KEY = dict(
    line.rstrip("\n").split("=", 1) for line in open(ENV) if "=" in line
)["NVIDIA_API_KEY"]
URL = "https://integrate.api.nvidia.com/v1/chat/completions"
TOOLS = [{
    "type": "function",
    "function": {
        "name": "run_bash",
        "description": "Run a shell command and return its output.",
        "parameters": {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
    },
}]


def check(model: str) -> None:
  body = {
      "model": model,
      "max_tokens": 1024,
      "messages": [{
          "role": "user",
          "content": "Use the run_bash tool to run: python3 -c 'print(6*7)'",
      }],
      "tools": TOOLS,
      "tool_choice": "auto",
  }
  req = urllib.request.Request(
      URL, json.dumps(body).encode(),
      {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"},
  )
  start = time.time()
  try:
    with urllib.request.urlopen(req, timeout=180) as r:
      data = json.load(r)
  except urllib.error.HTTPError as e:
    print(f"{model}: HTTP {e.code} {e.read()[:200]!r}")
    return
  except Exception as e:  # noqa: BLE001
    print(f"{model}: {type(e).__name__}: {e}")
    return
  msg = data["choices"][0]["message"]
  calls = msg.get("tool_calls") or []
  took = time.time() - start
  if calls:
    fn = calls[0]["function"]
    print(f"{model}: OK tool-call {fn['name']} {fn['arguments'][:80]} ({took:.1f}s)")
  else:
    print(f"{model}: NO TOOL CALL ({took:.1f}s) text={str(msg.get('content'))[:80]!r}")


for m in sys.argv[1:]:
  check(m)
