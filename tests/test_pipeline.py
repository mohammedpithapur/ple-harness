"""Offline test of the pipeline: a scripted model and a fake task container.

Run: MODEL_NAME=claude-opus-5-5 python -m pytest tests -q
"""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("MODEL_NAME", "claude-opus-5-5")

import harness as pipeline  # noqa: E402
import serve  # noqa: E402


class FakeSession:
  """Runs requests on the local machine in a temporary folder."""

  def __init__(self, root: str, budget: float = 3600):
    self.instruction = (
        f"Size a beam. Write the calculation memo to {root}/out/memo.txt."
        " Minimise the steel weight."
    )
    self.workdir = root
    self.limits = {"agent_timeout_sec": budget, "exec_timeout_sec": 600}
    self.mcp_servers = []
    self.deadline = time.monotonic() + budget
    self.final_message = ""
    self.logs = []

  def time_left(self):
    return self.deadline - time.monotonic()

  async def exec(self, command, timeout_sec=120):
    out = subprocess.run(
        ["bash", "-c", command], capture_output=True, text=True,
        timeout=timeout_sec, cwd=self.workdir,
    )
    return {"exit_code": out.returncode, "output": out.stdout + out.stderr,
            "timed_out": False}

  async def read_file(self, path):
    with open(path, "rb") as f:
      return f.read()

  async def write_file(self, path, content, append=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a" if append else "w") as f:
      f.write(content)
    return os.path.getsize(path)

  async def log(self, text):
    self.logs.append(text)

  async def usage(self, *args):
    pass


def chunk(content=None, calls=None, finish=None, usage=None):
  delta = types.SimpleNamespace(content=content, tool_calls=calls)
  choice = types.SimpleNamespace(delta=delta, finish_reason=finish)
  return types.SimpleNamespace(choices=[choice], usage=usage)


def call(name, args, n=0):
  fn = types.SimpleNamespace(name=name, arguments=json.dumps(args))
  return types.SimpleNamespace(index=0, id=f"c{n}", type="function", function=fn)


class Script:
  """A scripted model: picks its answer from the phase's system prompt."""

  def __init__(self, root):
    self.root = root
    self.verify_calls = 0
    self.seen = []

  def answer(self, messages):
    system = messages[0]["content"]
    system = system if isinstance(system, str) else system[0]["text"]
    last = messages[-1]
    phase = next(
        (p for p in ("RECONNAISSANCE", "BUILD THE", "INDEPENDENT", "FIX.",
                     "OPTIMISE.") if p in system), "FINAL")
    self.seen.append(phase)
    acted = last["role"] == "tool"
    memo = f"{self.root}/out/memo.txt"
    if phase == "RECONNAISSANCE":
      return [chunk("## Deliverables\n```json\n" + json.dumps(
          [{"path": memo, "format": "txt", "contents": "calc"}])
          + "\n```\n## Objective\nMinimise steel weight.", finish="stop")]
    if phase in ("BUILD THE", "FIX.", "OPTIMISE.") and not acted:
      text = {"BUILD THE": "W12x26 ok", "FIX.": "W12x30 ok, deflection fixed",
              "OPTIMISE.": "W12x14 (breaks deflection)"}[phase]
      return [chunk(calls=[call("write_file", {"path": memo, "content": text})],
                    finish="tool_calls")]
    if phase == "BUILD THE":
      return [chunk("Built memo: W12x26. HARD: deflection FAIL?", finish="stop")]
    if phase == "FIX.":
      return [chunk("Fixed: W12x30, all HARD PASS", finish="stop")]
    if phase == "OPTIMISE.":
      return [chunk("Optimised to W12x14", finish="stop")]
    if phase == "INDEPENDENT":
      self.verify_calls += 1
      content = open(memo).read() if os.path.exists(memo) else ""
      if "W12x30" in content:
        return [chunk("PASS", finish="stop")]
      return [chunk("1. [HARD] deflection exceeds L/360", finish="stop")]
    return [chunk("Final: memo at out/memo.txt, W12x30.", finish="stop")]


class FakeCompletions:

  def __init__(self, script):
    self.script = script

  async def create(self, **kwargs):
    chunks = self.script.answer(kwargs["messages"])

    async def gen():
      for c in chunks:
        yield c
    return gen()


def test_pipeline_end_to_end():
  root = tempfile.mkdtemp()
  script = Script(root)
  serve.client = types.SimpleNamespace(
      chat=types.SimpleNamespace(completions=FakeCompletions(script)))
  pipeline.MIN_ROUND_SEC = 5
  session = FakeSession(root)
  answer = asyncio.run(pipeline.solve(session))
  memo = open(f"{root}/out/memo.txt").read()
  print("\n".join(session.logs))
  print(script.seen)
  # the optimised design failed verification, so the passing one came back
  assert memo == "W12x30 ok, deflection fixed", memo
  assert "OPTIMISE." in script.seen
  assert answer.startswith("Final")
  assert session.final_message == answer


def test_pipeline_survives_model_failure():
  root = tempfile.mkdtemp()

  class Broken:
    async def create(self, **kwargs):
      raise RuntimeError("model down")
  serve.client = types.SimpleNamespace(
      chat=types.SimpleNamespace(completions=Broken()))
  session = FakeSession(root, budget=600)
  answer = asyncio.run(pipeline.solve(session))
  assert isinstance(answer, str)


def test_gate_copies_twin_and_flags_bad_format():
  root = tempfile.mkdtemp()
  session = FakeSession(root)
  p = pipeline.Pipeline(session)
  good = f"{root}/a/out/memo.txt"
  twin = f"{root}/b/a/out/memo.txt"
  bad = f"{root}/a/out/sub.zip"
  os.makedirs(os.path.dirname(good))
  open(good, "w").write("ok")
  open(bad, "w").write("not a zip")
  p.paths = [good, twin, bad, f"{root}/empty/"]
  problems = asyncio.run(p.gate())
  assert open(twin).read() == "ok"
  assert any("[FORMAT]" in x and "sub.zip" in x for x in problems), problems
  assert any("folder" in x for x in problems), problems
  assert not any("memo.txt" in x for x in problems), problems


def test_permanent_api_error_stops_at_once():
  """A retired model (HTTP 410) must end the run after one phase, not six."""

  class Gone(Exception):
    status_code = 410

  async def boom(self):
    raise Gone("model retired")

  with tempfile.TemporaryDirectory() as root:
    session = FakeSession(root)
    orig = serve.Agent.run
    serve.Agent.run = boom
    try:
      result = asyncio.run(pipeline.Pipeline(session).run())
    finally:
      serve.Agent.run = orig
    assert "unusable" in result
    assert sum("start," in line for line in session.logs) == 1
