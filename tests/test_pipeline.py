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
          + "\n```\n## Constraint register\nH1 deflection L/360\n## Objective\nMinimise steel weight.", finish="stop")]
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
  pipeline.WORK = f"{root}/work"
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
  # the drawing toolkit was installed in the container and runs
  assert any("drawkit installed" in l for l in session.logs), session.logs
  assert open(f"{pipeline.WORK}/drawkit.py").read() == pipeline.DRAWKIT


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


def _checks(work, memo):
  os.makedirs(work, exist_ok=True)
  with open(f"{work}/checks.py", "w") as f:
    f.write(
        "import os\n"
        f"t = open({memo!r}).read() if os.path.exists({memo!r}) else ''\n"
        "print('PASS H1 deflection' if 'W12x30' in t else"
        " 'FAIL H1 deflection L/300 vs L/360 (memo)')\n"
    )


def test_checks_script_overrides_verifier_and_guards_optimise():
  """A FAIL from checks.py beats a verifier PASS, and an optimisation that
  breaks a check is rolled back without another verify round."""
  root = tempfile.mkdtemp()
  pipeline.WORK = f"{root}/work"
  memo = f"{root}/out/memo.txt"
  _checks(pipeline.WORK, memo)
  script = Script(root)
  # this verifier is careless: it always says PASS
  orig_answer = script.answer

  def lazy(messages):
    system = messages[0]["content"]
    system = system if isinstance(system, str) else system[0]["text"]
    if "INDEPENDENT" in system:
      script.seen.append("INDEPENDENT")
      return [chunk("PASS", finish="stop")]
    return orig_answer(messages)
  script.answer = lazy
  serve.client = types.SimpleNamespace(
      chat=types.SimpleNamespace(completions=FakeCompletions(script)))
  pipeline.MIN_ROUND_SEC = 5
  session = FakeSession(root)
  asyncio.run(pipeline.solve(session))
  log = "\n".join(session.logs)
  # build wrote W12x26: the lazy PASS was overruled and a fix ran
  assert "FIX." in script.seen, script.seen
  # the optimised W12x14 failed checks.py and was restored at once
  assert "optimise: checks.py fails" in log, log
  assert open(memo).read() == "W12x30 ok, deflection fixed"


def test_checks_crash_counts_as_fail():
  root = tempfile.mkdtemp()
  pipeline.WORK = f"{root}/work"
  os.makedirs(pipeline.WORK)
  open(f"{pipeline.WORK}/checks.py", "w").write("raise SystemExit('boom')\n")
  fails = asyncio.run(pipeline.Pipeline(FakeSession(root)).run_checks())
  assert fails and "did not run" in fails[0], fails
  os.remove(f"{pipeline.WORK}/checks.py")
  assert asyncio.run(pipeline.Pipeline(FakeSession(root)).run_checks()) is None


def test_gate_flags_ifc_schema_violations():
  """The grader rejects an IFC with schema errors (ERR_VALIDATE): so must the gate."""
  try:
    import ifcopenshell  # noqa: F401
  except ImportError:
    return
  root = tempfile.mkdtemp()
  bad = f"{root}/out/model.ifc"
  good = f"{root}/out/ok.ifc"
  os.makedirs(os.path.dirname(bad))
  f = ifcopenshell.file(schema="IFC4")
  f.createIfcWall()  # GlobalId is not optional
  f.write(bad)
  g = ifcopenshell.file(schema="IFC4")
  g.create_entity("IfcWall", GlobalId=ifcopenshell.guid.new())
  for kind in ("IfcProject", "IfcSite", "IfcBuilding", "IfcBuildingStorey"):
    g.create_entity(kind, GlobalId=ifcopenshell.guid.new())
  g.write(good)
  os.environ["PATH"] = os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"]
  p = pipeline.Pipeline(FakeSession(root))
  p.paths = [bad, good]
  problems = asyncio.run(p.gate())
  assert any("model.ifc" in x and "Attribute not optional" in x for x in problems), problems
  assert not any("ok.ifc" in x for x in problems), problems


def _ifc_with_boxes(path, boxes):
  """A minimal IFC4 model (metres) holding one extruded box per (class, name, x, y, z, dx, dy, dz)."""
  import ifcopenshell, ifcopenshell.api as api, numpy as np
  m = ifcopenshell.file(schema="IFC4")
  proj = api.run("root.create_entity", m, ifc_class="IfcProject", name="P")
  api.run("unit.assign_unit", m)
  ctx = api.run("context.add_context", m, context_type="Model")
  body = api.run("context.add_context", m, context_type="Model", context_identifier="Body",
                 target_view="MODEL_VIEW", parent=ctx)
  parent = proj
  for kind in ("IfcSite", "IfcBuilding", "IfcBuildingStorey"):
    child = api.run("root.create_entity", m, ifc_class=kind)
    api.run("aggregate.assign_object", m, relating_object=parent, products=[child])
    parent = child
  for cls, name, x, y, z, dx, dy, dz in boxes:
    e = api.run("root.create_entity", m, ifc_class=cls, name=name)
    rep = api.run("geometry.add_wall_representation", m, context=body, length=dx, height=dz, thickness=dy)
    api.run("geometry.assign_representation", m, product=e, representation=rep)
    mat = np.eye(4); mat[:3, 3] = [x, y, z]
    api.run("geometry.edit_object_placement", m, product=e, matrix=mat)
    api.run("spatial.assign_container", m, relating_structure=parent, products=[e])
  os.makedirs(os.path.dirname(path), exist_ok=True)
  m.write(path)


def test_gate_counts_ifc_clashes():
  """data-hall (3pipe/3strong): a valid IFC with clashing routes scored 0 (ERR_CLASH); the gate must say so."""
  try:
    import ifcopenshell, numpy  # noqa: F401
  except ImportError:
    return
  root = tempfile.mkdtemp()
  path = f"{root}/out/model.ifc"
  _ifc_with_boxes(path, [
      ("IfcWall", "WALL-1", 0, 0, 0, 5, 0.2, 3),
      ("IfcCableCarrierSegment", "TRAY-1", 2, -0.5, 1, 0.3, 1.2, 0.1),  # through the wall
      ("IfcPipeSegment", "PIPE-1", 10, 10, 2, 1, 0.1, 0.1),  # clear of everything
      ("IfcDuctSegment", "DUCT-1", 4.999, 0, 1, 1, 0.2, 0.2),  # 1 mm overlap: within tolerance
  ])
  os.environ["PATH"] = os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"]
  session = FakeSession(root)
  session.instruction += " Route the trays so that nothing clashes."
  p = pipeline.Pipeline(session)
  p.paths = [path]
  problems = [x for x in asyncio.run(p.gate()) if "clash" in x]
  assert len(problems) == 1 and problems[0].startswith("[HARD]"), problems
  assert "1 hard clashes" in problems[0] and "TRAY-1 x WALL-1" in problems[0], problems
  session.instruction = "Model the wall."
  assert all(x.startswith("[CHECK]") for x in asyncio.run(p.gate()) if "clash" in x)
  # data-hall (3pipe/3strong): metres written into a millimetre model put 1,845 entities in a 30 mm cube
  _ifc_with_boxes(path, [("IfcFurniture", f"RACK-{i}", 0.002 * i, 0.001, 0, 0.0006, 0.0012, 0.002)
                         for i in range(10)])
  scale = [x for x in asyncio.run(p.gate()) if "wrong scale" in x]
  assert len(scale) == 1 and scale[0].startswith("[HARD]") and "millimetres" in scale[0], scale


def test_verify_stops_when_fixes_make_no_progress(monkeypatch):
  monkeypatch.setenv("PLE_HARDFIRST", "0")  # this test covers the re-review path
  root = tempfile.mkdtemp()
  pipeline.WORK = f"{root}/work"
  os.makedirs(pipeline.WORK)
  open(f"{pipeline.WORK}/checks.py", "w").write("print('FAIL H1 never fixed')\n")
  script = Script(root)
  serve.client = types.SimpleNamespace(
      chat=types.SimpleNamespace(completions=FakeCompletions(script)))
  pipeline.MIN_ROUND_SEC = 5
  session = FakeSession(root)
  asyncio.run(pipeline.solve(session))
  log = "\n".join(session.logs)
  assert "no progress on 1 objective failure" in log, log
  # two verify rounds, then it stops instead of using all MAX_ROUNDS
  assert script.seen.count("INDEPENDENT") == 2, script.seen


def test_phase_that_stops_early_is_resumed():
  """Nemotron sometimes ends its turn with 'Let me now write it.' and no file."""
  root = tempfile.mkdtemp()
  pipeline.WORK = f"{root}/work"
  script = Script(root)
  orig = script.answer
  lazy = {"done": False}

  def answer(messages):
    system = messages[0]["content"]
    system = system if isinstance(system, str) else system[0]["text"]
    user = messages[1]["content"]
    user = user if isinstance(user, str) else " ".join(
        p.get("text", "") for p in user)
    if "BUILD THE" in system and "STOPPED EARLY" not in user and not lazy["done"]:
      lazy["done"] = True
      script.seen.append("BUILD-LAZY")
      return [chunk("Let me now write the memo.", finish="stop")]
    return orig(messages)
  script.answer = answer
  serve.client = types.SimpleNamespace(
      chat=types.SimpleNamespace(completions=FakeCompletions(script)))
  pipeline.MIN_ROUND_SEC = 5
  session = FakeSession(root)
  asyncio.run(pipeline.solve(session))
  log = "\n".join(session.logs)
  # the early stop was caught inside the same context: no fresh resume needed
  assert "BUILD-LAZY" in script.seen
  assert "build: incomplete" not in log, log
  assert os.path.exists(f"{root}/out/memo.txt")


def test_paths_in_task_text_fallback():
  text = ("Write `/filesystem/job/output/submission.zip` and a memo at "
          "/filesystem/job/output/memo.docx. See /filesystem/job/input/ for data.")
  assert pipeline.paths_in(text) == [
      "/filesystem/job/output/submission.zip", "/filesystem/job/output/memo.docx"]


def test_gate_names_ifc_attributes_when_a_constructor_crashes():
  """s29a data-hall-mep-routing-offset: IfcBuildingStorey built with 11 positional arguments, fix round gave up."""
  try:
    import ifcopenshell  # noqa: F401
  except ImportError:
    return
  root = tempfile.mkdtemp()
  bad = f"{root}/out/solution.py"
  os.makedirs(os.path.dirname(bad))
  open(bad, "w").write("import ifcopenshell\nf = ifcopenshell.file(schema='IFC4')\n"
                       "f.createIfcBuildingStorey(*([None] * 11))\n")
  os.environ["PATH"] = os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"]
  p = pipeline.Pipeline(FakeSession(root))
  p.paths = [bad]
  p.runs = {bad: "python3 solution.py"}
  problems = [x for x in asyncio.run(p.gate()) if "crashes" in x]
  assert len(problems) == 1 and "IfcBuildingStorey in IFC4 takes, in order: GlobalId, OwnerHistory, Name" in problems[0], problems
  assert "ifcopenshell.api" in problems[0]


def test_gate_runs_executed_deliverables_like_the_grader():
  root = tempfile.mkdtemp()
  good = f"{root}/out/ok.py"
  bad = f"{root}/out/solution.py"
  os.makedirs(os.path.dirname(good))
  open(good, "w").write("print('fine')\n")
  open(bad, "w").write("import sys\nraise RuntimeError(\"Entity with name 'Entity' not found\")\n")
  p = pipeline.Pipeline(FakeSession(root))
  p.paths = [good, bad]
  p.runs = {good: "python3 ok.py", bad: "python3 solution.py"}
  problems = asyncio.run(p.gate())
  assert any("solution.py crashes" in x and "Entity" in x for x in problems), problems
  assert not any("ok.py" in x for x in problems), problems


def test_deliverables_parser_is_lenient():
  wd = "/app/files/job"
  assert pipeline.deliverables(
      'Deliverables:\n[{"path": "output/solution.py", "format": "py", "run": "python3 solution.py"}]', wd
  )[0]["path"] == "/app/files/job/output/solution.py"
  assert pipeline.deliverables(
      '```json\n{"deliverables": [{"file": "/filesystem/x/output/submission.zip"}]}\n```', wd
  )[0]["path"] == "/filesystem/x/output/submission.zip"
  assert pipeline.deliverables("no json here", wd) == []
  assert pipeline.paths_in("Write `output/solution.py` (see `docs`).", wd) == [
      "/app/files/job/output/solution.py"]


def test_gate_assumes_plain_python_run_for_py_deliverables():
  root = tempfile.mkdtemp()
  bad = f"{root}/out/solution.py"
  os.makedirs(os.path.dirname(bad))
  open(bad, "w").write("raise RuntimeError('boom')\n")
  p = pipeline.Pipeline(FakeSession(root))
  p.paths = [bad]
  problems = asyncio.run(p.gate())
  assert any(x.startswith("[CHECK]") and "assumed" in x and "boom" in x for x in problems), problems


def test_rate_limit_waits_instead_of_failing_the_phase():
  import openai

  def too_many():
    err = openai.RateLimitError.__new__(openai.RateLimitError)
    Exception.__init__(err, "Too Many Requests")
    err.status_code = 429
    return err

  root = tempfile.mkdtemp()
  pipeline.WORK = f"{root}/work"
  script = Script(root)
  calls = {"n": 0}

  class Flaky(FakeCompletions):
    async def create(self, **kwargs):
      calls["n"] += 1
      if calls["n"] <= 3:  # three 429s in a row, more than the old schedule allowed quickly
        raise too_many()
      return await super().create(**kwargs)

  async def no_sleep(_):
    return None
  orig_sleep = serve.asyncio.sleep
  serve.asyncio.sleep = no_sleep
  try:
    serve.client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=Flaky(script)))
    pipeline.MIN_ROUND_SEC = 5
    session = FakeSession(root)
    asyncio.run(pipeline.solve(session))
  finally:
    serve.asyncio.sleep = orig_sleep
  log = "\n".join(session.logs)
  assert "rate limited (429)" in log, log
  assert "recon: failed" not in log, log
  assert os.path.exists(f"{root}/out/memo.txt")


def test_gate_checks_required_entries_inside_zip():
  import zipfile
  root = tempfile.mkdtemp()
  z = f"{root}/out/submission.zip"
  os.makedirs(os.path.dirname(z))
  with zipfile.ZipFile(z, "w") as f:
    f.writestr("submission/calcs.xlsx", "x")
  p = pipeline.Pipeline(FakeSession(root))
  p.paths = [z]
  p.includes = {z: ["calcs.xlsx", "memo.pdf"]}
  problems = asyncio.run(p.gate())
  assert any("memo.pdf" in x and "[MISSING]" in x for x in problems), problems
  # present, but inside a folder of the zip: some graders read only the root
  assert any("'calcs.xlsx'" in x and "zip root" in x for x in problems), problems


def test_build_gets_a_time_check_when_nothing_is_written_yet():
  root = tempfile.mkdtemp()
  pipeline.WORK = f"{root}/work"
  memo = f"{root}/out/memo.txt"
  seen = {"note": False}

  class Dawdler:
    async def create(self, **kwargs):
      msgs = kwargs["messages"]
      last = msgs[-1]
      text = str(last.get("content"))
      if "Time check" in text:
        seen["note"] = True
        chunks = [chunk(calls=[call("write_file", {"path": memo, "content": "rough"})],
                        finish="tool_calls")]
      elif os.path.exists(memo) or len(msgs) > 40:
        chunks = [chunk("Done.", finish="stop")]
      else:
        chunks = [chunk(calls=[call("bash", {"command": "sleep 0.2; echo surveying"})],
                        finish="tool_calls")]

      async def gen():
        for c in chunks:
          yield c
      return gen()

  serve.client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=Dawdler()))
  p = pipeline.Pipeline(FakeSession(root, budget=600))
  p.paths = [memo]
  asyncio.run(p.phase("build", pipeline.BUILD, "task", time.monotonic() + 200,
                      complete=p.files_complete, milestone=0.01))
  assert seen["note"] and os.path.exists(memo)


def test_incomplete_phase_resumes_in_the_same_conversation():
  """After the step ends with a file missing, the follow-up keeps the context."""
  root = tempfile.mkdtemp()
  pipeline.WORK = f"{root}/work"
  memo = f"{root}/out/memo.txt"
  lengths = []

  class Quitter:
    async def create(self, **kwargs):
      msgs = kwargs["messages"]
      lengths.append(len(msgs))
      text = str(msgs[-1].get("content"))
      if "You have more time now" in text:
        out = [chunk(calls=[call("write_file", {"path": memo, "content": "ok"})], finish="tool_calls")]
      elif msgs[-1]["role"] == "tool" and os.path.exists(memo):
        out = [chunk("written", finish="stop")]
      else:
        out = [chunk("I will write it later.", finish="stop")]

      async def gen():
        for c in out:
          yield c
      return gen()

  serve.client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=Quitter()))
  orig = serve.MAX_CHECKS
  serve.MAX_CHECKS = 0  # no in-turn nudges: force the end-of-step resume
  try:
    p = pipeline.Pipeline(FakeSession(root, budget=3600))
    p.paths = [memo]
    asyncio.run(p.phase("build", pipeline.BUILD, "task", time.monotonic() + 600,
                        complete=p.files_complete))
  finally:
    serve.MAX_CHECKS = orig
  log = "\n".join(p.session.logs)
  assert "build+1: same conversation" in log, log
  assert os.path.exists(memo)
  # the resumed call carried the earlier turns, not a fresh 2-message start
  assert max(lengths) > 3, lengths


def test_missing_archive_is_packed_from_the_files_beside_it():
  import zipfile
  root = tempfile.mkdtemp()
  out = f"{root}/out"
  os.makedirs(out)
  open(f"{out}/.keep", "w").close()
  p = pipeline.Pipeline(FakeSession(root))
  open(f"{out}/method_note.md", "w").write("note")
  open(f"{out}/sequence.csv", "w").write("a,b")
  p.paths = [f"{out}/submission.zip"]
  asyncio.run(p.sync_archives())
  names = sorted(zipfile.ZipFile(f"{out}/submission.zip").namelist())
  assert names == ["method_note.md", "sequence.csv"], names
  assert any("packed 2 file(s)" in l for l in p.session.logs)


def test_missing_deliverable_note_names_recent_scripts():
  root = tempfile.mkdtemp()
  pipeline.WORK = f"{root}/work"
  os.makedirs(pipeline.WORK)
  for name in ("drawkit.py", "build.py", "finalize.py"):
    open(f"{pipeline.WORK}/{name}", "w").write("print(1)\n")
    time.sleep(0.02)
  p = pipeline.Pipeline(FakeSession(root))
  p.paths = [f"{root}/out/submission.zip"]
  gap = asyncio.run(p.files_complete(""))
  assert "finalize.py" in gap and "run it now" in gap and "drawkit.py" not in gap, gap


def test_gate_checks_sheets_columns_and_csv_headers_inside_zip():
  import zipfile
  try:
    import openpyxl
  except ImportError:
    return
  root = tempfile.mkdtemp()
  z = f"{root}/out/submission.zip"
  os.makedirs(os.path.dirname(z))
  wb = openpyxl.Workbook()
  ws = wb.active
  ws.title = "Register"
  ws.append(["Req ID", "Document", "Clause"])  # no 'value' column
  ws.append(["H1", "ASCE 7-22", "26.10"])
  buf = f"{root}/reg.xlsx"
  wb.save(buf)
  with zipfile.ZipFile(z, "w") as f:
    f.write(buf, "constraint_register.xlsx")
    f.writestr("schedule.csv", "circuit,size\n")  # header only
  p = pipeline.Pipeline(FakeSession(root))
  p.paths = [z]
  p.includes = {z: ["constraint_register.xlsx", "schedule.csv"]}
  p.specs = {f"{z}!constraint_register.xlsx": {"sheets": {"register": ["req_id", "document", "clause", "value"]}},
             f"{z}!schedule.csv": {"columns": ["Circuit", "Size"]}}
  problems = asyncio.run(p.gate())
  assert any("lacks column(s) ['value']" in x for x in problems), problems
  assert any("schedule.csv has a header but no data rows" in x for x in problems), problems


def test_archive_is_packed_from_members_and_repacked_when_they_change():
  import zipfile
  root = tempfile.mkdtemp()
  out = f"{root}/out"
  os.makedirs(out)
  p = pipeline.Pipeline(FakeSession(root))
  z = f"{out}/submission.zip"
  p.paths = [z]
  p.includes = {z: ["a.csv", "b.md"]}
  open(f"{out}/a.csv", "w").write("x,y\n1,2\n")
  asyncio.run(p.sync_archives())
  assert zipfile.ZipFile(z).namelist() == ["a.csv"]
  time.sleep(1.1)
  open(f"{out}/b.md", "w").write("memo")
  asyncio.run(p.sync_archives())
  assert sorted(zipfile.ZipFile(z).namelist()) == ["a.csv", "b.md"]
  # a zip holding something not in the folder is never rebuilt over
  with zipfile.ZipFile(z, "w") as f:
    f.writestr("extra.pdf", "%PDF")
  time.sleep(1.1)
  open(f"{out}/a.csv", "w").write("x,y\n3,4\n")
  asyncio.run(p.sync_archives())
  assert zipfile.ZipFile(z).namelist() == ["extra.pdf"]


def test_brief_members_become_includes_and_register_target():
  brief = """## Deliverables
```json
[{"path": "/w/output/submission.zip", "format": "zip"},
 {"path": "constraint_register.xlsx", "in": "/w/output/submission.zip",
  "sheets": {"Register": ["req_id", "document", "clause"]}},
 {"path": "calc.pdf", "in": "/w/output/submission.zip"}]
```
"""
  root = tempfile.mkdtemp()
  p = pipeline.Pipeline(FakeSession(root))
  listed = pipeline.deliverables(brief, "/w")
  assert len(listed) == 3
  p.brief = brief
  p.apply_deliverables(listed)
  z = "/w/output/submission.zip"
  assert p.paths == [z]
  assert p.includes[z] == ["constraint_register.xlsx", "calc.pdf"]
  assert p.specs[f"{z}!constraint_register.xlsx"]["sheets"]["Register"][0] == "req_id"
  assert p.register_files() == ["/w/output/constraint_register.xlsx"]


class ZipScript(Script):
  """A task whose deliverable is submission.zip with a register and a memo inside."""

  def answer(self, messages):
    system = messages[0]["content"]
    system = system if isinstance(system, str) else system[0]["text"]
    out = f"{self.root}/out"
    zip_path = f"{out}/submission.zip"
    acted = messages[-1]["role"] == "tool"
    if "RECONNAISSANCE" in system:
      self.seen.append("RECON")
      return [chunk("## Deliverables\n```json\n" + json.dumps([
          {"path": zip_path, "format": "zip"},
          {"path": "constraint_register.csv", "in": zip_path, "columns": ["req_id", "document", "clause"]},
          {"path": "memo.txt", "in": zip_path}])
          + "\n```\n## Constraint register\nH1 deflection L/360 (ASCE 7 26.10)", finish="stop")]
    if "CONSTRAINT REGISTER DELIVERABLE" in system:
      self.seen.append("REGISTER")
      if not acted:
        return [chunk(calls=[call("write_file", {
            "path": f"{out}/constraint_register.csv",
            "content": "req_id,document,clause\nH1,ASCE 7,26.10\n"})], finish="tool_calls")]
      return [chunk("Wrote the register, 1 row.", finish="stop")]
    if "EXTRACT THE FACTS" in system:
      self.seen.append("FACTS")
      if not acted:
        return [chunk(calls=[call("write_file", {"path": f"{pipeline.WORK}/facts.json",
                                                 "content": '{"span_m": 6}'})], finish="tool_calls")]
      return [chunk("facts.json holds the span.", finish="stop")]
    if "WRITE ONE DELIVERABLE FILE" in system:
      user = messages[1]["content"]
      user = user if isinstance(user, str) else " ".join(p.get("text", "") for p in user)
      target = user.split("=== YOUR ONE FILE ===\n", 1)[1].splitlines()[0].strip()
      self.seen.append("BUILD")
      if not acted:
        return [chunk(calls=[call("write_file", {"path": target, "content": "W12x30 ok"})],
                      finish="tool_calls")]
      return [chunk(f"wrote {target}", finish="stop")]
    if "BUILD THE" in system and not acted:
      self.seen.append("BUILD")
      return [chunk(calls=[call("write_file", {"path": f"{out}/memo.txt", "content": "W12x30 ok"})],
                    finish="tool_calls")]
    if "INDEPENDENT" in system:
      self.seen.append("VERIFY")
      return [chunk("PASS", finish="stop")]
    return [chunk("Done.", finish="stop")]


def test_register_step_and_harness_packed_archive():
  import zipfile
  root = tempfile.mkdtemp()
  pipeline.WORK = f"{root}/work"
  os.makedirs(f"{root}/out")
  script = ZipScript(root)
  serve.client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=FakeCompletions(script)))
  pipeline.MIN_ROUND_SEC = 5
  session = FakeSession(root)
  asyncio.run(pipeline.solve(session))
  log = "\n".join(session.logs)
  assert script.seen.index("REGISTER") < script.seen.index("FACTS") < script.seen.index("BUILD"), script.seen
  assert "package:memo.txt: start" in log, log
  names = sorted(zipfile.ZipFile(f"{root}/out/submission.zip").namelist())
  assert names == ["constraint_register.csv", "memo.txt"], (names, log)
  assert "packed" in log


def test_archive_written_with_a_trailing_slash_is_still_an_archive():
  root = tempfile.mkdtemp()
  p = pipeline.Pipeline(FakeSession(root))
  brief = '```json\n' + json.dumps([
      {"path": "/w/output/submission.zip/", "format": "zip", "includes": ["constraint_register.xlsx"]},
      {"path": "calc.pdf", "in": "/w/output/submission.zip/"}]) + '\n```'
  p.apply_deliverables(pipeline.deliverables(brief, "/w"))
  assert p.paths == ["/w/output/submission.zip"]
  assert p.register_files() == ["/w/output/constraint_register.xlsx"]
  assert sorted(p.member_files()) == ["/w/output/calc.pdf"]


def test_scribe_cannot_read_and_writes_the_workbook():
  try:
    import openpyxl
  except ImportError:
    return
  root = tempfile.mkdtemp()
  pipeline.WORK = f"{root}/work"
  os.makedirs(pipeline.WORK)
  open(f"{pipeline.WORK}/notes.md", "w").write("- span 6 m, H1 deflection L/360 (ASCE 7 26.10)\n")
  target = f"{root}/out/constraint_register.xlsx"
  replies = []

  class Reader:
    async def create(self, **kwargs):
      msgs = kwargs["messages"]
      tools = {t["function"]["name"] for t in kwargs.get("tools", [])}
      replies.append(sorted(tools))
      last = msgs[-1]
      if last["role"] == "tool" and "not available in this step" in str(last.get("content")):
        out = [chunk(calls=[call("write_workbook", {"path": target, "sheets": {
            "Register": [["req_id", "document", "clause"], ["H1", "ASCE 7", "26.10"]]}})],
            finish="tool_calls")]
      elif last["role"] == "tool":
        out = [chunk("wrote the register", finish="stop")]
      else:  # first try: it wants to read more
        out = [chunk(calls=[call("read_file", {"path": "/etc/hosts"})], finish="tool_calls")]

      async def gen():
        for c in out:
          yield c
      return gen()

  os.environ["PATH"] = os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"]
  serve.client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=Reader()))
  p = pipeline.Pipeline(FakeSession(root, budget=3600))
  p.brief = "brief"
  asyncio.run(p.scribe(target, {"sheets": {"Register": ["req_id"]}}, time.monotonic() + 600))
  assert replies[0] == ["edit_file", "write_file", "write_workbook"], replies[0]
  wb = openpyxl.load_workbook(target)
  assert wb["Register"]["C2"].value == "26.10"


def test_supnote_names_missing_superseded_documents(tmp_path):
  import json, subprocess, sys
  import harness
  (tmp_path / "out").mkdir()
  json.dump([{"doc": "rules/TWP-09_rev_B_SUPERSEDED.md", "superseded": True},
             {"doc": "90_archive/A-101_Roof_Plan_RevA_SUPERSEDED.dxf", "superseded": True},
             {"doc": "rules/current.md", "superseded": False}], open(tmp_path / "idx.json", "w"))
  (tmp_path / "out" / "design_basis.md").write_text("TWP-09 rev B is superseded by rev C; the design follows rev C.")
  out = subprocess.run([sys.executable, "-c", harness.SUPNOTE_SCRIPT, str(tmp_path / "idx.json"),
                        json.dumps([str(tmp_path / "out")])], capture_output=True, text=True, check=True).stdout
  assert json.loads(out.split("SUPNOTE", 1)[1]) == ["90_archive/A-101_Roof_Plan_RevA_SUPERSEDED.dxf"]


def test_conventions_flags_fraction_in_percent_column_and_zero_size(tmp_path):
  import json, subprocess, sys
  import harness
  p = tmp_path / "items.csv"
  p.write_text("item,jooh_pct,conduit_size_in,markup_frac\nA,0.095,4,0.1\nB,0.095,0,0.1\n")
  ok = tmp_path / "ok.csv"
  ok.write_text("item,jooh_pct,conduit_size_in\nA,9.5,4\nB,9.5,4\n")
  run = lambda f: json.loads(subprocess.run([sys.executable, "-c", harness.CONVENTIONS, json.dumps([str(f)])],
                                            capture_output=True, text=True, check=True).stdout.split("CONV ", 1)[1])
  probs = run(p)
  assert any("jooh_pct" in x for x in probs) and any("conduit_size_in" in x for x in probs)
  assert not any("markup_frac" in x for x in probs)
  assert run(ok) == []


def test_reqbrief_lists_strong_requirements_without_superseded(tmp_path):
  import json, subprocess, sys
  import harness
  json.dump([{"doc": "cfr.md", "clause": "1926.451(b)(2)", "text": "each platform shall be at least 18 inches wide.", "score": 5},
             {"doc": "old.md", "clause": "1.1", "text": "Drop shall not exceed 5 percent.", "score": 5},
             {"doc": "cfr.md", "clause": "1926.451(a)", "text": "Scope of this section.", "score": 3}],
            open(tmp_path / "candidates.json", "w"))
  json.dump([{"doc": "cfr.md", "superseded": False}, {"doc": "old.md", "superseded": True}], open(tmp_path / "doc_index.json", "w"))
  out = subprocess.run([sys.executable, "-c", harness.REQBRIEF_SCRIPT, str(tmp_path), "60"],
                       capture_output=True, text=True, check=True).stdout
  assert "[1926.451(b)(2)] each platform shall be at least 18 inches wide." in out
  assert "old.md" not in out and "Scope" not in out


class ThinScript:
  """A scripted model for PLE_THIN: ends its first turn without writing anything (the s29a
  data-center pattern), is sent back by the files check, then writes the memo; the gate passes."""

  def __init__(self, root):
    self.root, self.turns, self.systems = root, 0, []

  def answer(self, messages):
    system = messages[0]["content"]
    system = system if isinstance(system, str) else system[0]["text"]
    self.systems.append("THIN" if "How this run is checked" in system else system[:60])
    memo = f"{self.root}/output/memo.txt"
    if "How this run is checked" not in system:
      return [chunk("Final: memo at out/memo.txt, W12x30.", finish="stop")]
    self.turns += 1
    last = messages[-1]
    if self.turns == 1:
      return [chunk("I have read the task and will now plan the design.", finish="stop")]
    if last["role"] != "tool":
      return [chunk(calls=[call("write_file", {"path": memo, "content": "W12x30: deflection 0.8 L/360 OK"})],
                    finish="tool_calls")]
    return [chunk("Memo written: W12x30, deflection check printed.", finish="stop")]


def test_thin_loop_is_one_conversation_sent_back_until_files_exist(monkeypatch):
  root = tempfile.mkdtemp()
  monkeypatch.setattr(pipeline, "WORK", f"{root}/work")
  monkeypatch.setenv("PLE_THIN", "1")
  script = ThinScript(root)
  serve.client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=FakeCompletions(script)))
  monkeypatch.setattr(pipeline, "MIN_ROUND_SEC", 5)
  session = FakeSession(root)
  session.instruction = "Size a beam. Write the calculation memo to `output/memo.txt`. Minimise the steel weight."
  answer = asyncio.run(pipeline.solve(session))
  logs = "\n".join(session.logs)
  assert open(f"{root}/output/memo.txt").read().startswith("W12x30"), logs
  assert "thin gate 1: 0 defect(s)" in logs, logs
  # no recon/register/verify phases: every model call but the final summary used the thin prompt
  assert sum(s != "THIN" for s in script.systems) <= 1, script.systems
  assert not any(p in logs for p in ("recon:", "register:", "verify")), logs
  assert answer.startswith("Final"), answer


def test_a_deliverable_shipped_as_a_stub_counts_as_missing_until_changed(monkeypatch):
  """s29a data-center-site-model: model.ifc existed as the task's 1 KB stub and counted as delivered."""
  root = tempfile.mkdtemp()
  monkeypatch.setattr(pipeline, "WORK", f"{root}/work")
  os.makedirs(f"{root}/output")
  open(f"{root}/output/model.ifc", "w").write("ISO-10303-21;\nEND-ISO-10303-21;\n")
  p = pipeline.Pipeline(FakeSession(root))
  p.paths = [f"{root}/output/model.ifc"]
  asyncio.run(p.write_skeleton())
  assert asyncio.run(p.untouched()) == [f"{root}/output/model.ifc"]
  open(f"{root}/output/model.ifc", "a").write("/* the model's own work */\n")
  asyncio.run(p.write_skeleton())  # a later pass must not record the model's work as a starter
  assert asyncio.run(p.untouched()) == []


def test_fill_in_blanks_in_a_word_file_are_placeholders():
  """s29a division-26: 63 unfilled [_____] blanks in the specs failed a hard family."""
  import docx
  root = tempfile.mkdtemp()
  path = f"{root}/spec.docx"
  d = docx.Document()
  d.add_paragraph("Rated voltage: [_____] kV")
  d.add_paragraph("Enclosure: NEMA 1")
  d.save(path)
  out = subprocess.run([sys.executable, "-c", serve.WRITE_CHECK, path, "{}"], capture_output=True, text=True).stdout
  assert "1 placeholder" in out and "paragraph 1" in out, out


def test_thin_gate_reserve_scales():
  import harness
  assert harness.thin_gate_reserve(2400) == 800  # 40-min smoke: a third, not 1500 s
  assert harness.thin_gate_reserve(10800) == 1620  # 3 h: 15%
  assert harness.thin_gate_reserve(21600) == 2700  # 6 h: capped


def test_thin_gate_message_after_empty_reply():
  import harness
  probs = ["[HARD] a.xlsx missing sheet X", "[FORMAT] b.ifc bad"]
  first = harness.thin_gate_message(probs, None, "All deliverables complete.")
  assert "b.ifc" in first and "empty" not in first
  again = harness.thin_gate_message(probs, "", "All deliverables complete.")
  assert "empty" in again and "All deliverables complete." in again
  assert "a.xlsx" in again and "b.ifc" not in again


def test_new_requirements_only_unseen_lines():
  import harness
  first = "spec.md:\n  [3.1] Pressure shall not exceed 150 psi."
  later = ("spec.md:\n  [3.1] Pressure shall not exceed 150 psi.\n  [3.2] Flow shall be at least 40 gpm.\n"
           "drawings.pdf:\n  [N4] Clearance shall be at least 36 in.\nother.md:\n  [1] Pressure shall not exceed 150 psi.")
  out = harness.new_requirements(first, later)
  assert out.splitlines() == ["spec.md:", "  [3.2] Flow shall be at least 40 gpm.", "drawings.pdf:",
                              "  [N4] Clearance shall be at least 36 in.", "other.md:",
                              "  [1] Pressure shall not exceed 150 psi."]
  assert harness.new_requirements(later, later) == ""
  assert len(harness.new_requirements("", later, cap=1).splitlines()) == 2


def test_agent_inject_polled_once(monkeypatch):
  import asyncio, serve
  calls = []
  async def inject():
    calls.append(1)
    return None if len(calls) < 2 else "[extra]"
  a = serve.Agent.__new__(serve.Agent)
  a.inject, a.inject_at = inject, 0.0
  a.messages = [{"role": "tool", "content": "ok"}]
  monkeypatch.setattr(serve, "INJECT_EVERY", 0.0)
  for _ in range(4):
    asyncio.run(a.poll_inject())
  assert len(calls) == 2 and a.messages[-1]["content"] == "ok\n[extra]" and a.inject is None


def test_start_flood_retries_once():
  import asyncio, harness
  p = harness.Pipeline.__new__(harness.Pipeline)
  p.flood_started, tries = False, []
  async def scan():
    tries.append(1)
    p.flood_started = len(tries) == 2
    return False
  p.flood_scan = scan
  assert asyncio.run(p.start_flood(pause=0)) is True and len(tries) == 2
  p.flood_started, tries[:] = False, []
  async def never():
    tries.append(1)
    return False
  p.flood_scan = never
  assert asyncio.run(p.start_flood(pause=0)) is False and len(tries) == 2


def test_register_gaps():
  import harness
  brief = ("spec.md:\n  [3.1] Pressure shall not exceed 150 psi.\n  [3.2] Flow shall be at least 40 gpm.\n"
           "memo.docx:\n  [] Noise shall not exceed 65 dBA at the property line.\n  [3.2] Flow shall be at least 40 gpm.")
  reg = "ID,Document,Clause,Requirement\nH1,spec.md,3.1,Pressure <= 150 psi\n"
  gaps = harness.register_gaps(brief, reg)
  assert gaps == ["spec.md [3.2] Flow shall be at least 40 gpm.",
                  "memo.docx [] Noise shall not exceed 65 dBA at the property line."]
  assert harness.register_gaps(brief, reg + "noise shall not exceed 65 dba at the property line. 3.2", 5) == []
  assert len(harness.register_gaps(brief, "", cap=1)) == 1


def test_gate_progress():
  import harness
  a, b = ["[HARD] x: 54946 hard clashes"], ["[HARD] x: 2 hard clashes"]
  assert harness.gate_progress(0, None, a) and harness.gate_progress(2, a, a)
  assert harness.gate_progress(3, a, b) and not harness.gate_progress(3, b, b)


def test_thin_check_runs_gate_only_at_time_checks():
  import asyncio, harness
  p = harness.Pipeline.__new__(harness.Pipeline)
  calls = []
  async def complete(answer):
    return None
  async def gate():
    calls.append(1)
    return ["[HARD] a.ifc missing IFCBUILDING", "[CHECK] soft thing"]
  async def log(text):
    pass
  p.files_complete, p.gate, p.log = complete, gate, log
  assert asyncio.run(p.thin_check("done")) is None and not calls
  gap = asyncio.run(p.thin_check(""))
  assert "IFCBUILDING" in gap and "soft thing" not in gap and calls


def test_regfind_reads_register_inside_zip(tmp_path):
  import json, subprocess, sys, zipfile, harness
  out = tmp_path / "output"
  out.mkdir()
  with zipfile.ZipFile(out / "submission.zip", "w") as z:
    z.writestr("tables/constraints.csv", "ID,Document,Clause,Requirement,Value\nH1,spec.md,3.1,Pressure,150 psi\n")
    z.writestr("memo.md", "# Memo\nno table here\n")
  r = subprocess.run([sys.executable, "-c", harness.REGFIND, json.dumps([str(out)])], capture_output=True, text=True)
  assert "constraints.csv" in r.stdout and "150 psi" in r.stdout and "no table here" not in r.stdout
  gaps = harness.register_gaps("spec.md:\n  [3.1] P <= 150 psi\n  [4.2] Flow at least 40 gpm", r.stdout)
  assert gaps == ["spec.md [4.2] Flow at least 40 gpm"]


def test_regfind_register_sheet_in_workbook(tmp_path):
  import json, subprocess, sys, openpyxl, harness
  out = tmp_path / "output"
  out.mkdir()
  wb = openpyxl.Workbook()
  wb.active.title = "Summary"
  wb.active.append(["Item", "Total"])
  ws = wb.create_sheet("Constraint Register")
  ws.append(["ID", "Source", "Clause", "Requirement", "Value"])
  ws.append(["H1", "spec.md", "3.1", "Pressure", "150 psi"])
  wb.save(out / "calc.xlsx")
  r = subprocess.run([sys.executable, "-c", harness.REGFIND, json.dumps([str(out)])], capture_output=True, text=True)
  assert "calc.xlsx::Constraint Register" in r.stdout and "150 psi" in r.stdout and "Summary" not in r.stdout


def test_bindcheck_reads_and_compares(tmp_path):
  import json, subprocess, sys, zipfile, openpyxl, harness
  wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Loads"; ws["B14"] = 162.0; wb.save(tmp_path / "calc.xlsx")
  (tmp_path / "sched.csv").write_text("ID,Run,Drop %\nC1,R1,2.4\n")
  (tmp_path / "memo.md").write_text("Design noise level: 61 dBA at the line.\n")
  with zipfile.ZipFile(tmp_path / "sub.zip", "w") as z:
    z.writestr("out.json", json.dumps({"tower": {"approach_F": 7}}))
  binds = [
    {"id": "H1", "file": str(tmp_path / "calc.xlsx"), "where": "Loads!B14", "op": "<=", "limit": 150},
    {"id": "H2", "file": str(tmp_path / "sched.csv"), "where": "C1|Drop %", "op": "<=", "limit": 3},
    {"id": "H3", "file": str(tmp_path / "memo.md"), "where": r"noise level: (\d+)", "op": "<=", "limit": 65},
    {"id": "H4", "file": str(tmp_path / "sub.zip") + "::out.json", "where": "tower.approach_F", "op": "range",
     "limit": [5, 10]},
    {"id": "H5", "file": str(tmp_path / "calc.xlsx"), "where": "Loads!Z99", "op": "<=", "limit": 1}]
  (tmp_path / "b.json").write_text(json.dumps(binds))
  r = subprocess.run([sys.executable, "-c", harness.BINDCHECK, str(tmp_path / "b.json")], capture_output=True, text=True)
  res = {x["id"]: x for x in json.loads(r.stdout)}
  assert res["H1"]["status"] == "fail" and "162" in res["H1"]["detail"]
  assert res["H2"]["status"] == res["H3"]["status"] == res["H4"]["status"] == "ok"
  assert res["H5"]["status"] == "no-number"


def test_hard_rows_and_binding_defects():
  import harness
  reg = ("### /o/register.csv (3 rows)\nID | Source | Clause | Requirement | Value | Type\n"
         "H1 | spec.md | 3.1 | Pressure max | 150 psi | HARD\nH2 | spec.md | 4.2 | Noise max | 65 dBA | hard\n"
         "S1 | memo | 2 | Prefer steel | - | soft")
  hard = harness.hard_rows(reg)
  assert [h.split(" | ")[0] for h in hard] == ["H1", "H2"]
  binds = [{"id": "H1", "file": "c.xlsx", "where": "A!B1", "op": "<=", "limit": 200}]
  res = [{"id": "H1", "status": "ok"}]
  probs = harness.binding_defects(hard, res, binds)
  assert any("H1: limit 200 is not the value" in p for p in probs)
  assert any("unbound" in p and "H2" in p for p in probs)
  binds[0]["limit"] = 150
  probs = harness.binding_defects(hard, [{"id": "H1", "status": "fail", "detail": "162 <= 150 is false"}], binds)
  assert any("H1: 162 <= 150 is false" in p for p in probs) and not any("not the value" in p for p in probs)


def test_clash_script_reports_networks_and_placement(tmp_path):
  import subprocess, sys
  import ifcopenshell, ifcopenshell.api as api
  import harness
  f = api.run("project.create_file", version="IFC4")
  proj = api.run("root.create_entity", f, ifc_class="IfcProject", name="P")
  api.run("unit.assign_unit", f, length={"is_metric": True, "raw": "MILLIMETERS"})
  ctx = api.run("context.add_context", f, context_type="Model")
  body = api.run("context.add_context", f, context_type="Model", context_identifier="Body", target_view="MODEL_VIEW",
                 parent=ctx)
  site = api.run("root.create_entity", f, ifc_class="IfcSite", name="S")
  bldg = api.run("root.create_entity", f, ifc_class="IfcBuilding", name="B")
  storey = api.run("root.create_entity", f, ifc_class="IfcBuildingStorey", name="L1")
  api.run("aggregate.assign_object", f, relating_object=proj, products=[site])
  api.run("aggregate.assign_object", f, relating_object=site, products=[bldg])
  api.run("aggregate.assign_object", f, relating_object=bldg, products=[storey])
  def box(cls, name, x, y, z, dx, dy, dz, **kw):
    e = api.run("root.create_entity", f, ifc_class=cls, name=name, **kw)
    rep = api.run("geometry.add_wall_representation", f, context=body, length=dx / 1000, height=dz / 1000,
                  thickness=dy / 1000)
    api.run("geometry.assign_representation", f, product=e, representation=rep)
    import numpy as np
    m = np.eye(4); m[:3, 3] = [x / 1000, y / 1000, z / 1000]
    api.run("geometry.edit_object_placement", f, product=e, matrix=m)
    if cls == "IfcSpace":
      api.run("aggregate.assign_object", f, relating_object=storey, products=[e])
    else:
      api.run("spatial.assign_container", f, relating_structure=storey, products=[e])
    return e
  sp = box("IfcSpace", "Hall", 0, 0, 0, 20000, 10000, 4000)
  box("IfcPipeSegment", "CHW 01", 1000, 1000, 3000, 5000, 200, 200, predefined_type="RIGID")
  box("IfcPipeSegment", "CHW 02", 6000, 1000, 3000, 5000, 200, 200, predefined_type="RIGID")
  box("IfcPipeSegment", "CHW 03", 30000, 1000, -9000, 5000, 200, 200, predefined_type="RIGID")
  out = tmp_path / "o"; out.mkdir()
  f.write(str(out / "m.ifc"))
  (tmp_path / "clash.py").write_text(harness.CLASH)
  r = subprocess.run([sys.executable, str(tmp_path / "clash.py"), str(out), "60"], capture_output=True, text=True,
                     timeout=300)
  text = r.stdout + r.stderr
  assert "IFCNET m.ifc: IfcPipeSegment/RIGID: 3 segments form 2 separate networks" in text, text[-2000:]
  assert "IFCPLACE m.ifc: IfcPipeSegment/RIGID: 1 of 3 segment(s) lie outside the room" in text
  probs = harness.net_defects(text)
  assert any(p.startswith("[HARD] disconnected network") for p in probs)
  assert any(p.startswith("[HARD] misplaced segments") for p in probs)


def test_cap_clock_limits_time_left():
  import harness
  class S:
    def time_left(self):
      return 21600.0
  s = S()
  harness.cap_clock(s, "10800")
  assert 10790 < s.time_left() <= 10800
  t = S(); harness.cap_clock(t, None)
  assert t.time_left() == 21600.0


def test_parse_findings_and_message():
  import harness
  ans = ('Checked heat makeup.\n[{"issue": "annual makeup water under-computed", "where": "lcc.xlsx Summary!C9",'
         ' "source": "spec 3.2", "evidence": "2985 vs 15453 kgal", "fix": "use evaporation+drift+blowdown"},'
         ' {"note": "no issue key"}]')
  f = harness.parse_findings(ans)
  assert len(f) == 1 and "15453" in f[0]["evidence"]
  assert harness.parse_findings("nothing to report []") == []
  assert harness.parse_findings("no json at all") == []
  msg = harness.findings_message({"recompute": f})
  assert "[recompute] annual makeup water" in msg and "did not see your work" in msg


def test_checker_reserve(monkeypatch):
  import harness
  monkeypatch.delenv("PLE_CHECKERS", raising=False)
  assert harness.checker_reserve(10800) == 0
  monkeypatch.setenv("PLE_CHECKERS", "requirements,recompute,bogus")
  assert harness.checker_reserve(10800) == 2 * 648 + harness.CHECK_FIX_SEC
  monkeypatch.setenv("PLE_CHECKERS", "statements")
  assert harness.checker_reserve(21600) == 1200 + harness.CHECK_FIX_SEC


def test_checker_round_keeps_builder_conversation(monkeypatch):
  import asyncio, time, harness
  monkeypatch.setenv("PLE_CHECKERS", "recompute")
  p = harness.Pipeline.__new__(harness.Pipeline)
  p.total, p.paths, p.summary, p.end = 10800.0, ["/o/lcc.xlsx"], "done", time.monotonic() + 9000
  p.fatal = None
  builder = ("BUILDER", None)
  p.last = builder
  logs, seen = [], {}
  async def log(t): logs.append(t)
  async def phase(name, system, user, deadline, read_only=False, **k):
    seen["user"], seen["ro"] = user, read_only
    p.last = ("CHECKER", None)
    return '[{"issue": "x wrong", "where": "a", "source": "b", "evidence": "c", "fix": "d"}]'
  async def resume(name, n, gap, deadline):
    seen["resumed_on"] = p.last; seen["gap"] = gap
    return "fixed"
  async def gate(): return []
  p.log, p.phase, p.resume_in_context, p.gate = log, phase, resume, gate
  p.session = type("S", (), {"instruction": "Size the tower."})()
  asyncio.run(p.checker_round(["recompute"], "done"))
  assert seen["ro"] is True and "/o/lcc.xlsx" in seen["user"] and "recompute checker" in seen["user"]
  assert seen["resumed_on"] == builder and "[recompute] x wrong" in seen["gap"] and p.summary == "fixed"


def test_plainstart_uses_plain_prompt_and_no_skeleton(monkeypatch):
  import asyncio, time, harness, serve
  monkeypatch.setenv("PLE_THIN", "1"); monkeypatch.setenv("PLE_PLAINSTART", "1"); monkeypatch.setenv("PLE_REGFLOOD", "0")
  p = harness.Pipeline.__new__(harness.Pipeline)
  p.session = type("S", (), {"instruction": "Design the tower. Write /out/a.xlsx"})()
  p.total, p.end, p.fatal, p.paths, p.summary = 10800.0, time.monotonic() + 10000, None, [], ""
  p.flood_started, p.on_agent, p.flood_extra, p.last = False, None, "", None
  calls = {}
  async def nothing(*a, **k): return None
  async def phase(name, system, user, deadline, read_only=False, complete=None, milestone=None, **k):
    calls.update(name=name, system=system, user=user, complete=complete, milestone=milestone); return "done"
  async def gate(): return []
  async def final(): return "final"
  p.apply_deliverables = lambda c: None
  p.register_files = lambda: []
  p.write_skeleton = lambda: (_ for _ in ()).throw(AssertionError("no skeleton in plain start"))
  p.log, p.phase, p.gate, p.final, p.sync_archives = nothing, phase, gate, final, nothing
  async def brief(): raise AssertionError("no brief in plain start")
  p.requirements_brief = brief
  monkeypatch.setattr(harness.contract, "compile_contract", lambda s: [])
  out = asyncio.run(p.run_thin())
  assert out == "final" and calls["system"] == serve.SYSTEM and calls["user"] == p.session.instruction
  assert calls["complete"] is None and calls["milestone"] is None


def test_check_system_survives_format():
  import harness
  text = harness.CHECK_SYSTEM.replace("{work}", "/tmp/w").format(workdir="/w", mcp="", minutes=10)
  assert '[{"issue": "..."' in text and "/tmp/w/checks/" in text


def test_thingate_off_skips_gate_rounds(monkeypatch):
  import asyncio, time, harness, serve
  monkeypatch.setenv("PLE_THIN", "1"); monkeypatch.setenv("PLE_PLAINSTART", "1"); monkeypatch.setenv("PLE_REGFLOOD", "0")
  monkeypatch.setenv("PLE_THINGATE", "0")
  p = harness.Pipeline.__new__(harness.Pipeline)
  p.session = type("S", (), {"instruction": "Do it."})()
  p.total, p.end, p.fatal, p.paths, p.summary = 10800.0, time.monotonic() + 10000, None, [], ""
  p.flood_started, p.on_agent, p.flood_extra, p.last = False, None, "", None
  gates = []
  async def nothing(*a, **k): return None
  async def phase(*a, **k): return "done"
  async def gate(): gates.append(1); return ["[HARD] x"]
  async def final(): return "final"
  p.apply_deliverables = lambda c: None
  p.register_files = lambda: []
  p.log, p.phase, p.gate, p.final, p.sync_archives = nothing, phase, gate, final, nothing
  monkeypatch.setattr(harness.contract, "compile_contract", lambda s: [])
  assert asyncio.run(p.run_thin()) == "final" and gates == []


def test_parse_spec_cleans_list():
  import harness
  ans = 'notes...\n' + json.dumps([
      {"id": "R1", "source": "Spec 3.2", "text": "flush velocity", "kind": "min", "limit": "4.0 ft/s", "unit": "ft/s"},
      {"id": "R2", "text": "sewer cap", "kind": "max", "limit": "500,000", "unit": "gal"},
      {"id": "R3", "text": "no PVC", "kind": "forbidden_text", "limit": "PVC"},
      {"id": "R4", "text": "band", "kind": "range", "limit": [5, "10"]},
      {"id": "R5", "text": "bad", "kind": "max", "limit": "n/a"},
      {"id": "R6", "text": "odd", "kind": "wish", "limit": 1},
      {"id": "R1", "text": "dup id", "kind": "required_text", "limit": "(unclosed"}])
  spec = harness.parse_spec(ans)
  ids = [r["id"] for r in spec]
  assert ids[:4] == ["R1", "R2", "R3", "R4"] and len(spec) == 5
  assert spec[0]["limit"] == 4.0 and spec[1]["limit"] == 500000.0 and spec[3]["limit"] == [5.0, 10.0]
  assert spec[4]["id"] != "R1" and spec[4]["limit"] == r"\(unclosed"


def test_closure_uses_spec_limits_not_builder():
  import harness
  spec = harness.parse_spec(json.dumps([
      {"id": "R1", "text": "velocity", "kind": "min", "limit": 4},
      {"id": "R2", "text": "no PVC", "kind": "forbidden_text", "limit": "PVC"},
      {"id": "R3", "text": "chemistry", "kind": "choice", "limit": ["a", "b"]},
      {"id": "R4", "text": "cap", "kind": "max", "limit": 10}]))
  binds = [{"id": "R1", "file": "/o/c.xlsx", "where": "S!B2", "op": ">=", "limit": 2},
           {"id": "R2", "file": "/o/m.md", "where": ""}]
  merged, unbound = harness.closure_bindings(spec, binds)
  assert {m["id"]: (m["op"], m["limit"]) for m in merged} == {"R1": (">=", 4.0), "R2": ("absent", "PVC")}
  assert unbound == ["R4"]
  probs = harness.closure_defects(spec, [{"id": "R1", "status": "fail", "detail": "2 >= 4 is false"},
                                         {"id": "R2", "status": "ok"}], unbound, binds)
  assert len(probs) == 2 and "R1 fails" in probs[0] and "R4 has no binding" in probs[1]


def test_bindcheck_present_absent(tmp_path):
  import harness, subprocess, sys, zipfile, openpyxl
  wb = openpyxl.Workbook(); wb.active["A1"] = "The record contains no asbestos survey"; wb.save(tmp_path / "t.xlsx")
  (tmp_path / "m.md").write_text("Pipe: PVC schedule 40\n")
  with zipfile.ZipFile(tmp_path / "s.zip", "w") as z:
    z.writestr("a/notes.txt", "softened fill stated")
  binds = [{"id": "A", "file": str(tmp_path / "t.xlsx"), "op": "present", "limit": "contains no asbestos"},
           {"id": "B", "file": str(tmp_path / "m.md"), "op": "absent", "limit": r"\bPVC\b"},
           {"id": "C", "file": str(tmp_path / "s.zip"), "op": "present", "limit": "SOFTENED fill"},
           {"id": "D", "file": str(tmp_path / "m.md"), "op": "present", "limit": "ductile iron"}]
  (tmp_path / "b.json").write_text(json.dumps(binds))
  r = subprocess.run([sys.executable, "-c", harness.BINDCHECK, str(tmp_path / "b.json")], capture_output=True, text=True)
  res = {x["id"]: x["status"] for x in json.loads(r.stdout)}
  assert res == {"A": "ok", "B": "fail", "C": "ok", "D": "fail"}, r.stderr


def test_spec_reserve_flag(monkeypatch):
  import harness
  monkeypatch.delenv("PLE_SPECLIST", raising=False)
  assert harness.spec_reserve(10800) == 0.0
  monkeypatch.setenv("PLE_SPECLIST", "1")
  assert harness.spec_reserve(10800) == 1620.0 and harness.spec_reserve(21600) == 2400.0


def test_closure_round_checks_with_code_and_resumes_builder(monkeypatch, tmp_path):
  import asyncio, time, harness, openpyxl
  monkeypatch.setenv("PLE_SPECLIST", "1"); monkeypatch.setenv("PLE_THINGATE", "0")
  monkeypatch.setattr(harness, "WORK", str(tmp_path / "work")); os.makedirs(tmp_path / "work")
  xl = tmp_path / "calc.xlsx"
  wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Flush"; ws["B2"] = 2.0; wb.save(xl)
  (tmp_path / "memo.md").write_text("Fill water: city makeup.\n")
  p = harness.Pipeline.__new__(harness.Pipeline)
  p.session = FakeSession(str(tmp_path))
  p.workdir = lambda: str(tmp_path)
  p.total, p.end, p.fatal, p.summary = 10800.0, time.monotonic() + 9000, None, "built"
  p.spec_reqs = harness.parse_spec(json.dumps([
      {"id": "R1", "text": "flush velocity", "kind": "min", "limit": 4, "unit": "ft/s"},
      {"id": "R2", "text": "softened fill stated", "kind": "required_text", "limit": "softened"}]))
  async def done(): return None
  p.spec_task = asyncio.run(asyncio.sleep(0)) or None
  p.last = ("BUILDER", None)
  logs, msgs = [], []
  async def log(t): logs.append(t)
  async def resume(name, n, gap, deadline):
    msgs.append(gap)
    assert p.last == ("BUILDER", None)
    if n == 0:  # binds, and leaves the design as it is
      (tmp_path / "work" / "closure_bindings.json").write_text(json.dumps([
          {"id": "R1", "file": str(xl), "where": "Flush!B2", "op": "<=", "limit": 99},
          {"id": "R2", "file": str(tmp_path / "memo.md")}]))
    else:  # fixes the design
      wb = openpyxl.load_workbook(xl); wb["Flush"]["B2"] = 4.2; wb.save(xl)
      (tmp_path / "memo.md").write_text("Fill water: softened makeup.\n")
    return "fixed"
  p.log, p.resume_in_context = log, resume
  asyncio.run(p.closure_round("built"))
  assert "R1 | flush velocity | >= 4" in msgs[0]
  assert any("R1 fails" in m and "2" in m for m in msgs[1:2]) and any("R2 fails" in m for m in msgs[1:2])
  assert "closure 2:" in logs[-1] and "2 pass, 0 defect" in logs[-1], logs


def test_spec_note_waits_for_reader(monkeypatch):
  import asyncio, harness
  p = harness.Pipeline.__new__(harness.Pipeline)
  async def log(t): pass
  p.log = log
  async def go():
    gate = asyncio.Event()
    async def reader():
      await gate.wait()
      p.spec_reqs = harness.parse_spec('[{"id": "R1", "text": "cap", "kind": "max", "limit": 5}]')
    p.spec_task = asyncio.create_task(reader())
    assert await p.spec_note() is None
    gate.set(); await asyncio.sleep(0); await asyncio.sleep(0)
    note = await p.spec_note()
    assert note and "R1 | cap | <= 5" in note
  asyncio.run(go())


def test_spec_reader_runs_apart_from_builder(monkeypatch, tmp_path):
  import asyncio, time, harness, serve
  monkeypatch.setattr(harness, "WORK", str(tmp_path / "work"))
  seen = {}
  class Stub:
    def __init__(self, phase, system, user, read_only=False, **k):
      seen.update(system=system.format(workdir="/w", mcp="", minutes=30), ro=read_only)  # as serve.Agent does
      self.phase = phase
    async def run(self):
      return 'list:\n[{"id": "R1", "text": "cap", "kind": "max", "limit": "12 kW"}]'
  monkeypatch.setattr(serve, "Agent", Stub)
  p = harness.Pipeline.__new__(harness.Pipeline)
  p.session = FakeSession(str(tmp_path))
  p.start, p.total = time.monotonic(), 10800.0
  p.end = p.start + p.total
  p.last = ("BUILDER", None)
  p.task = lambda: "Design it."
  async def log(t): pass
  p.log = log
  asyncio.run(p.spec_reader())
  assert seen["ro"] is True and "{work}" not in seen["system"] and '{"id": "R1"' in seen["system"]
  assert p.spec_reqs[0]["limit"] == 12.0 and p.last == ("BUILDER", None)
  assert json.load(open(tmp_path / "work" / "spec" / "requirements.json"))[0]["id"] == "R1"


def test_spec_reader_asks_for_late_list(monkeypatch, tmp_path):
  import asyncio, time, harness, serve
  monkeypatch.setattr(harness, "WORK", str(tmp_path / "work"))
  calls = []
  class Stub:
    def __init__(self, phase, system, user, read_only=False, **k):
      system.format(workdir="/w", mcp="", minutes=30)
      self.messages = [1]
    async def run(self):
      calls.append("run"); return "still reading the panel schedule"
    async def resume(self, text):
      calls.append(text); return '[{"id": "R1", "text": "vd", "kind": "max", "limit": 3}]'
  monkeypatch.setattr(serve, "Agent", Stub)
  p = harness.Pipeline.__new__(harness.Pipeline)
  p.session = FakeSession(str(tmp_path))
  p.start, p.total = time.monotonic(), 10800.0
  p.end = p.start + p.total
  p.left = lambda: 9000.0
  p.task = lambda: "Design it."
  async def log(t): pass
  p.log = log
  asyncio.run(p.spec_reader())
  assert calls[0] == "run" and "output the JSON list" in calls[1] and p.spec_reqs[0]["id"] == "R1"


def test_closure_with_binder_sends_builder_only_checked_defects(monkeypatch, tmp_path):
  import asyncio, time, harness, openpyxl, serve
  monkeypatch.setenv("PLE_SPECLIST", "1"); monkeypatch.setenv("PLE_BINDER", "1"); monkeypatch.setenv("PLE_THINGATE", "0")
  monkeypatch.setattr(harness, "WORK", str(tmp_path / "work")); os.makedirs(tmp_path / "work")
  xl = tmp_path / "calc.xlsx"
  wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Flush"; ws["B2"] = 2.0; wb.save(xl)
  systems = []
  class Binder:
    def __init__(self, phase, system, user, read_only=False, **k):
      systems.append(system.format(workdir="/w", mcp="", minutes=12)); assert read_only
    async def run(self):
      (tmp_path / "work" / "closure_bindings.json").write_text(json.dumps([{"id": "R1", "file": str(xl), "where": "Flush!B2"}]))
      return "bound R1"
  monkeypatch.setattr(serve, "Agent", Binder)
  p = harness.Pipeline.__new__(harness.Pipeline)
  p.session = FakeSession(str(tmp_path)); p.workdir = lambda: str(tmp_path)
  p.paths = [str(tmp_path / "x" / "output" / "submission.zip")]
  p.total, p.end, p.fatal, p.summary = 10800.0, time.monotonic() + 9000, None, "built"
  p.spec_reqs = harness.parse_spec(json.dumps([{"id": "R1", "text": "flush velocity", "kind": "min", "limit": 4},
                                               {"id": "R2", "text": "cap", "kind": "max", "limit": 9}]))
  p.spec_task, p.last = None, ("BUILDER", None)
  msgs, logs = [], []
  async def log(t): logs.append(t)
  async def resume(name, n, gap, deadline):
    msgs.append(gap)
    wb = openpyxl.load_workbook(xl); wb["Flush"]["B2"] = 4.5; wb.save(xl)
    return "fixed"
  p.log, p.resume_in_context = log, resume
  asyncio.run(p.closure_round("built"))
  assert len(systems) == 1 and "R1 | flush velocity | >= 4" in systems[0] and "/x/output" in systems[0]
  assert "R1 fails" in msgs[0] and "R2 has no binding" in msgs[0] and "Write /" not in msgs[0]
  assert len(msgs) <= 2 and "1 pass" in logs[-1], logs


def test_basis_agree_and_compare():
  import harness as h
  assert h.basis_agree("number", "8,553 gal", 8500) and not h.basis_agree("number", 2461, 8553)
  assert h.basis_agree("number", 0, 0) and not h.basis_agree("number", "n/a", 3)
  assert h.basis_agree("choice", "Molybdate-azole", "molybdate azole") and not h.basis_agree("choice", "A", "B")
  q = h.parse_questions('x [{"id":"Q1","question":"Volume of C3?","type":"number","unit":"gal"},'
                        '{"id":"Q1","question":"dup"},{"id":"Q2","question":"Which?","type":"choice","options":["a","b"]},'
                        '{"id":"Q3","question":"","type":"number"},{"id":"Q4","question":"Flow?","type":"number"}]')
  assert [x["id"] for x in q] == ["Q1", "Q2", "Q4"]
  a = h.basis_table('[{"id":"Q1","value":8553},{"id":"Q2","value":"a"},{"id":"Q4","value":null}]')
  b = h.basis_table('[{"id":"Q1","value":8540},{"id":"Q2","value":"b"},{"id":"Q4","value":3}]')
  settled, disputed = h.basis_compare(q, a, b)
  assert [x["id"] for x in settled] == ["Q1"] and [x["id"] for x in disputed] == ["Q2"]
  assert len(h.basis_conflicts(settled, {"Q1": {"value": 2461}})) == 1
  assert h.basis_conflicts(settled, {"Q1": {"value": "8,700"}}) == [] and h.basis_conflicts(settled, {}) == []
  assert h.basis_note([], []) == "" and "SAME" in h.basis_note(settled, []) and "DISAGREE" in h.basis_note([], disputed)


def _basis_pipeline(monkeypatch, tmp_path, delivered, log):
  import time, harness, serve
  monkeypatch.setattr(harness, "WORK", str(tmp_path / "work"))
  monkeypatch.setenv("PLE_BASIS", "1")
  seen = {"names": [], "resumed": []}
  class Stub:
    def __init__(self, phase, system, user, read_only=False, trace="", **k):
      assert read_only
      self.name, self.messages = trace.split("|")[-1], [1]
      self.system = system.format(workdir="/w", mcp="", minutes=30)  # as serve.Agent does
      seen["names"].append(self.name); seen[self.name] = self.system
    async def run(self):
      if self.name == "basis-ask":
        return '[{"id":"Q1","question":"System volume of {C3}?","type":"number","unit":"gal"}]'
      if self.name == "basis-read":
        return json.dumps([{"id": "Q1", "value": delivered, "source": "calc.xlsx B2"}])
      if self.name == "basis-s2":
        return "ran out of time"
      return '[{"id":"Q1","value":8553,"how":"pipes + chillers","source":"M-501"}]'
    async def resume(self, text):
      seen["resumed"].append(self.name)
      return '[{"id":"Q1","value":8540,"how":"sum","source":"M-501"}]'
  monkeypatch.setattr(serve, "Agent", Stub)
  p = harness.Pipeline.__new__(harness.Pipeline)
  p.session = FakeSession(str(tmp_path))
  p.start, p.total, p.fatal = time.monotonic(), 10800.0, None
  p.end = p.start + p.total
  p.paths, p.summary = ["/out/calc.xlsx"], "built"
  p.basis, p.basis_task, p.basis_sent = ([], [], []), None, False
  p.task = lambda: "Design it."
  p.last = ("BUILDER", None)
  async def lg(t): log.append(t)
  p.log = lg
  return p, seen


def test_basis_reader_note_and_conflict(monkeypatch, tmp_path):
  import asyncio
  log, sent = [], []
  p, seen = _basis_pipeline(monkeypatch, tmp_path, 2461, log)
  async def resume(name, n, gap, deadline, raw=False):
    assert p.last == ("BUILDER", None)
    sent.append((name, gap, raw)); return "fixed"
  p.resume_in_context = resume
  async def go():
    p.basis_task = asyncio.create_task(p.basis_reader())
    assert await p.basis_inject() is None
    await p.basis_task
    note = await p.basis_inject()
    assert "8540" in note and "System volume of {C3}?" in note
    await p.basis_round()
  asyncio.run(go())
  assert seen["names"] == ["basis-ask", "basis-s1", "basis-s2", "basis-read"] and seen["resumed"] == ["basis-s2"]
  assert "System volume of {C3}?" in seen["basis-s1"] and "{questions}" not in seen["basis-s1"] and "{lens}" not in seen["basis-s1"]
  assert seen["basis-s1"] != seen["basis-s2"] and '"id": "Q1"' in seen["basis-ask"]
  assert "2461" not in seen["basis-s1"] + seen["basis-s2"]  # the solvers never see the builder's value
  assert len(sent) == 1 and sent[0][0] == "work-basis" and sent[0][2] is True and "2461" in sent[0][1]
  assert p.summary == "fixed", log


def test_basis_no_conflict_leaves_builder_alone(monkeypatch, tmp_path):
  import asyncio
  log, sent = [], []
  p, seen = _basis_pipeline(monkeypatch, tmp_path, 8600, log)
  async def resume(*a, **k): sent.append(a); return "x"
  p.resume_in_context = resume
  async def go():
    p.basis_task = asyncio.create_task(p.basis_reader()); await p.basis_task
    await p.basis_inject(); await p.basis_round()
  asyncio.run(go())
  assert sent == [] and p.summary == "built"


def test_basis_failure_never_stops_the_run(monkeypatch, tmp_path):
  import asyncio, serve
  log = []
  p, _ = _basis_pipeline(monkeypatch, tmp_path, 1, log)
  class Broken:
    def __init__(self, *a, **k): raise RuntimeError("endpoint down")
  monkeypatch.setattr(serve, "Agent", Broken)
  async def go():
    p.basis_task = asyncio.create_task(p.basis_reader()); await p.basis_task
    assert await p.basis_inject() == ""
    await p.basis_round()
  asyncio.run(go())
  assert p.basis == ([], [], []) and p.summary == "built"


def test_basis_reserve_flag(monkeypatch):
  import harness
  monkeypatch.delenv("PLE_BASIS", raising=False); assert harness.basis_reserve(10800) == 0.0
  monkeypatch.setenv("PLE_BASIS", "1"); assert round(harness.basis_reserve(10800)) == 1512


def test_resume_raw_has_no_do_not_survey_frame():
  import asyncio, time, types, harness
  got = []
  class A:
    messages = [1]
    async def resume(self, t): got.append(t); return "ok"
  p = harness.Pipeline.__new__(harness.Pipeline)
  p.last, p.fatal, p.end = (A(), types.SimpleNamespace(deadline=0, final_message="")), None, time.monotonic() + 5000
  async def nop(*a): pass
  p.log = p.sync_archives = nop
  asyncio.run(p.resume_in_context("x", 0, "open the source", p.end, raw=True))
  asyncio.run(p.resume_in_context("x", 0, "sheet B", p.end))
  assert got[0] == "open the source" and "Do not survey again" in got[1]


def test_allowed_values_are_not_columns():
  import contract
  c = contract._columns_from("one row per circuit. Columns:\n`circuit_id` · `skid_id` (the rented unit ids, `+`-joined) ·\n"
      "`water_source` (`MAKEUP`, or `CASCADE_FROM:<circuit>`) · `route` (`SEWER`, `HAUL` or\n`NONE`) · `ph`")
  assert c == ["circuit_id", "skid_id", "water_source", "route", "ph"]
  assert contract._columns_from("Header (`a_id`, `b_id`, `c_id`)") == ["a_id", "b_id", "c_id"]


def _look(monkeypatch, paths, minutes, total=10800.0):
  import asyncio, time, harness
  p = harness.Pipeline.__new__(harness.Pipeline)
  p.total, p.end, p.paths, p.summary, sent, logs = total, time.monotonic() + minutes * 60, paths, "built", [], []
  async def log(t): logs.append(t)
  async def resume(name, n, gap, deadline, raw=False):
    sent.append((gap, deadline - time.monotonic(), raw)); return f"pass {n}"
  p.log, p.resume_in_context = log, resume
  asyncio.run(p.look_again())
  return p, sent, logs


def test_look_again_uses_spare_time_only(monkeypatch):
  p, sent, logs = _look(monkeypatch, ["/o/submission.zip"], 130)
  assert len(sent) == 2 and all(r for _, _, r in sent) and "clause by clause" in sent[0][0] and "{left}" not in sent[0][0]
  assert sent[0][1] < 0.62 * 130 * 60 and p.summary == "pass 1"
  p, sent, _ = _look(monkeypatch, [], 130)
  assert len(sent) == 1 and "statement by statement" in sent[0][0]
  p, sent, logs = _look(monkeypatch, ["/o/submission.zip"], 30)
  assert sent == [] and p.summary == "built" and "skipped" in logs[0]


def test_draft_reminder(monkeypatch):
  import asyncio, time, harness
  p = harness.Pipeline.__new__(harness.Pipeline)
  p.total, p.paths, gone = 10800.0, ["/o/a.zip"], ["/o/a.zip"]
  async def missing(): return gone
  async def log(t): pass
  p.missing, p.log = missing, log
  p.end = time.monotonic() + 9000
  assert asyncio.run(p.draft_inject()) is None
  p.end = time.monotonic() + 6000
  assert "no deliverable has been written" in asyncio.run(p.draft_inject())[0]
  p.end = time.monotonic() + 5000
  gone.clear(); assert asyncio.run(p.draft_inject()) == ""


def test_citefix_rules():
  import citefix as c
  assert c.cite("29 CFR 1926.451", "451(a)(1)") == [("29 CFR 1926.451", "1926.451(a)(1)")]
  assert c.cite("29 CFR 1926.451(b)(2); TWP-09", "4.1") == [("29 CFR 1926.451", "1926.451(b)(2)"), ("TWP-09", "4.1")]
  assert c.cite("specs/23_25_16 Rev3", "cl 3.3") == [("23_25_16 Rev3", "cl 3.3")]
  for keep in (("NFPA 70 2023", "310.15(B)(3)(a)"), ("UFC 3-501-01", "3-2.7.4.3"), ("Section 23 25 16 Rev 3", "cl.3.2"),
               ("Plan and Profile", "Sheet C-9"), ("AISC 360-22", "Table J3.2 / note"), ("", "")):
    assert c.cite(*keep) == [keep], keep


def test_citefix_files(tmp_path):
  import csv, io, subprocess, sys, zipfile, citefix, openpyxl
  text = "id,requirement,document,clause,value\nR1,\"strength, 4x\",29 CFR 1926.451(a)(1); TWP-09,4.1,4\nR2,ok,TWP-09,3.3,250\n"
  (tmp_path / "constraint_register.csv").write_text(text)
  (tmp_path / "wire_schedule.csv").write_text("document,clause,requirement\nA1; B2,1,x\n")
  with zipfile.ZipFile(tmp_path / "submission.zip", "w") as z:
    z.writestr("constraint_register.csv", text); z.writestr("notes.md", "keep")
  wb = openpyxl.Workbook(); wb.active.title = "Register"; wb.create_sheet("Calc")["A1"] = "=1+1"
  for r in (["req_id", "document", "clause", "requirement"], ["R1", "29 CFR 1926.451", "451(a)(1)", "x"]): wb["Register"].append(r)
  wb["Register"].delete_rows(1) if wb["Register"]["A1"].value is None else None
  wb.save(tmp_path / "book.xlsx")
  run = lambda: subprocess.run([sys.executable, citefix.__file__, str(tmp_path)], capture_output=True, text=True).stdout
  assert "constraint_register.csv" in run()
  rows = list(csv.DictReader(io.StringIO((tmp_path / "constraint_register.csv").read_text())))
  assert [(r["id"], r["document"], r["clause"], r["value"]) for r in rows] == [
      ("R1", "29 CFR 1926.451", "1926.451(a)(1)", "4"), ("R1b", "TWP-09", "4.1", "4"), ("R2", "TWP-09", "3.3", "250")]
  assert rows[0]["requirement"] == "strength, 4x" and "A1; B2" in (tmp_path / "wire_schedule.csv").read_text()
  with zipfile.ZipFile(tmp_path / "submission.zip") as z:
    assert z.read("notes.md") == b"keep" and b"1926.451(a)(1)" in z.read("constraint_register.csv")
  wb = openpyxl.load_workbook(tmp_path / "book.xlsx")
  assert wb["Register"]["C2"].value == "1926.451(a)(1)" and wb["Calc"]["A1"].value == "=1+1"
  assert run() == ""


def test_fix_citations_in_pipeline(monkeypatch, tmp_path):
  import asyncio, harness
  monkeypatch.setenv("PLE_CITEFIX", "1")
  (tmp_path / "constraint_register.csv").write_text("requirement,document,clause\nx,29 CFR 1926.451,451(a)(1)\n")
  p = harness.Pipeline.__new__(harness.Pipeline)
  p.session, p.paths, logs = FakeSession(str(tmp_path)), [str(tmp_path / "submission.zip")], []
  async def log(t): logs.append(t)
  p.log = log
  asyncio.run(p.fix_citations())
  assert "1926.451(a)(1)" in (tmp_path / "constraint_register.csv").read_text(), logs


def test_citefix_realigns_unquoted_commas_and_reports_vague_clauses(tmp_path):
  import csv, io, subprocess, sys, citefix
  rows = [["id", "document", "clause", "requirement", "value"], ["R1", "DC-02 Rev 3", "6.3", "with one cell out", " temperature shall hold", "95"],
          ["R2", "DC-02 Rev 3", "6.4", "fine", "3"]]
  out, n = citefix.fix_rows(rows)
  assert out[1] == ["R1", "DC-02 Rev 3", "6.3", "with one cell out, temperature shall hold", "95"] and n == 1 and out[2] == rows[2]
  assert citefix.fix_rows([rows[0], ["R1", "A 1", "2", "x", "1", "z"]])[0][1] == ["R1", "A 1", "2", "x", "1", "z"]  # unclear: left alone
  (tmp_path / "constraint_register.csv").write_text("id,document,clause,requirement\n" + "".join(f"R{i},NFPA 70,Series ratings,x\n" for i in range(4)))
  text = subprocess.run([sys.executable, citefix.__file__, str(tmp_path)], capture_output=True, text=True).stdout
  assert text.startswith("noclause: constraint_register.csv: 4 of 4 rows (R0, R1")


def test_sheet_columns_stop_at_the_sentence_and_skip_values():
  import contract
  text = """# Deliverables
Work under `/x/` (read `task.md` there first). Write `/x/output/submission.zip` with `study.xlsx`:

**Segments** — one row: `item_id`, `soil` (code `A`/`B`), `system` (`none`,
`slope` or `box`), `dewatering` (`Y`/`N`).

**LaborRates** — `class` (position), `rate_usd`. **EquipmentRates** — `equipment_id`, `source`.

**Markups** — `parameter`, `value` for `jooh_pct`, `hooh_pct`.

**Findings** — every error: `finding_id`, `defect` (the values), `correction` (what you used).

### Live formulas
`cost_usd` must be a formula. Python with `openpyxl` is installed. `study.xlsx` holds `design_record.json` data.
"""
  items = contract.compile_contract(text)
  book = next(i for i in items if i["path"] == "study.xlsx")
  assert book["sheets"]["Segments"] == ["item_id", "soil", "system", "dewatering"]
  assert book["sheets"]["LaborRates"] == ["class", "rate_usd"]
  assert book["sheets"]["Markups"] == ["parameter", "value"]
  assert book["sheets"]["Findings"] == ["finding_id", "defect", "correction"]
  assert not any(i["path"] == "task.md" for i in items)


def test_draft_reminders_repeat_until_files_exist(monkeypatch):
  import asyncio, harness
  p = harness.Pipeline.__new__(harness.Pipeline)
  p.total, p.paths, logs, state = 100.0, ["/x/a.csv"], [], {"left": 80.0, "gone": ["/x/a.csv"]}
  p.left = lambda: state["left"]
  async def log(t): logs.append(t)
  async def missing(): return state["gone"]
  p.log, p.missing = log, missing
  ask = lambda: asyncio.run(p.draft_inject())
  assert ask() is None
  state["left"] = 60; first = ask(); assert isinstance(first, tuple) and "repeated" not in first[0]
  assert ask() is None
  state["left"] = 45; second = ask(); assert isinstance(second, tuple) and "a.csv" in second[0] and "repeated" in second[0]
  state["left"] = 30; assert isinstance(ask(), str) and len(logs) == 3
  p.draft_sent = 1; state["gone"] = []; assert ask() == ""


def test_room_without_height_is_judged_in_plan():
  import harness, inspect
  src = open(harness.__file__).read()
  assert "for k in axes)]" in src and "env[1][2] - env[0][2] > 1500" in src


def test_early_gate_runs_only_for_urgent_defects():
  import asyncio, harness, time
  p = harness.Pipeline.__new__(harness.Pipeline)
  p.total, p.end, asked, found = 10800.0, time.monotonic() + 6000, [], []
  p.left = lambda: p.end - time.monotonic()
  async def gate(): return list(found)
  async def log(t): pass
  async def resume(name, n, text, deadline, raw=False):
    asked.append((name, text, deadline - time.monotonic())); return "fixed"
  p.gate, p.log, p.resume_in_context, p.summary = gate, log, resume, "x"
  found[:] = ["[CHECK] register small thing"]; asyncio.run(p.early_gate()); assert not asked
  found[:] = ["[CHECK] small", "[FORMAT] model.ifc does not open"]; asyncio.run(p.early_gate())
  assert asked[0][0] == "work-early" and "model.ifc" in asked[0][1] and asked[0][2] <= 0.15 * 10800 + 1
  p.end = time.monotonic() + 600; asyncio.run(p.early_gate()); assert len(asked) == 1


def test_saved_paths_and_package_kind():
  import contract, harness
  assert contract.saved_paths("Use the template and save the finished record as /filesystem/A_2026-0708.docx. Read /filesystem/in/x.pdf") == ["/filesystem/A_2026-0708.docx"]
  assert contract.saved_paths("Read /filesystem/in/x.pdf first.") == []
  p = harness.Pipeline.__new__(harness.Pipeline)
  for paths, want in ((["/f/a.docx"], False), ([], False), (["/f/submission.zip"], True), (["/f/a.docx", "/f/b.xlsx"], False), (["/f/m.ifc"], True)):
    p.paths = paths
    assert p.is_package() is want, paths


def test_readers_feed_the_review_pass(monkeypatch):
  import asyncio, harness, json, serve, time
  monkeypatch.setenv("PLE_READERS", "1")
  for lens in harness.READER_LENSES:  # the prompt renders as serve.Agent renders it
    text = harness.Pipeline.fill(harness.READER_COMMON.replace("{lens}", lens), work="/w", me="r1")
    assert '[{"finding"' in text.format(workdir="/f", minutes=5, mcp="") and "{lens}" not in text
  p = harness.Pipeline.__new__(harness.Pipeline)
  p.total, p.end, p.paths, p.summary, sent, logs = 16800.0, time.monotonic() + 14000, ["/f/a.docx"], "x", [], []
  p.left = lambda: p.end - time.monotonic()
  p.session = FakeSession("/tmp")
  async def log(t): logs.append(t)
  async def side(name, system, sec, late="", file="", parse=None, colleague=False):
    assert colleague
    return json.dumps([{"finding": f"{name} item {{x}}", "source": "s", "rule": "r", "consequence": "c"}, {"bad": 1}])
  async def resume(name, n, text, deadline, raw=False):
    sent.append(text); return "ok"
  p.log, p.side_agent, p.resume_in_context = log, side, resume
  async def go():
    p.readers = asyncio.create_task(p.read_beside())
    await p.look_again()
  asyncio.run(go())
  assert len(sent) == 2 and "reader-1 item {x}" in sent[0] and "reader-2 item" in sent[0] and "{left}" not in sent[0] + sent[1]
  assert "make the document explicit" in sent[1] and any("1 + 1 finding" in l for l in logs)


def test_images_are_dropped_when_the_endpoint_refuses_them():
  import asyncio, serve
  a = serve.Agent.__new__(serve.Agent)
  logs = []
  class S:
    async def log(self, t): logs.append(t)
  a.session = S()
  def fresh():
    a.image_fails = 0
    a.tools = [{"function": {"name": "view_image"}}, {"function": {"name": "bash"}}]
    a.messages = [{"role": "user", "content": "x"}, {"role": "user", "content": [{"type": "text", "text": "i"}, {"type": "image_url"}]}]
  fresh(); assert asyncio.run(a.drop_images(503)) is False and asyncio.run(a.drop_images(503)) is True
  assert isinstance(a.messages[1]["content"], str) and [t["function"]["name"] for t in a.tools] == ["bash"] and logs
  assert asyncio.run(a.drop_images(503)) is False  # nothing left to drop
  fresh(); assert asyncio.run(a.drop_images(429)) is False and asyncio.run(a.drop_images(400)) is True


def test_audit_rounds_stop_when_clean(monkeypatch):
  import asyncio, harness, json, time
  for lens in harness.AUDIT_LENSES:
    text = harness.Pipeline.fill(harness.AUDIT_COMMON.replace("{lens}", lens), work="/w", me="a01").format(workdir="/f", minutes=5, mcp="")
    assert '[{"rule"' in text and "/w/audit/a01/" in text
  p = harness.Pipeline.__new__(harness.Pipeline)
  p.total, p.end, p.paths, p.summary, sent, logs, asked, gone = 16800.0, time.monotonic() + 14000, ["/f/submission.zip"], "x", [], [], [], []
  p.left = lambda: p.end - time.monotonic()
  p.session = FakeSession("/tmp")
  async def log(t): logs.append(t)
  async def missing(): return gone
  async def side(name, system, sec, late="", file="", parse=None, colleague=False):
    assert colleague
    asked.append(name)
    return json.dumps([{"rule": "cl 1 {a}", "where": "x"}]) if name.startswith("audit-1") else "[]"
  async def resume(name, n, text, deadline, raw=False): sent.append(text); return "ok"
  p.log, p.side_agent, p.resume_in_context, p.missing = log, side, resume, missing
  asyncio.run(p.audit_rounds())
  assert len(asked) == 4 and len(sent) == 1 and "cl 1 {a}" in sent[0] and "{left}" not in sent[0] and "0 + 0" in logs[-1]
  p.end = time.monotonic() + 3000; asyncio.run(p.audit_rounds()); assert len(asked) == 4 and "skipped" in logs[-1]
  p.end = time.monotonic() + 14000; gone.append("x"); asyncio.run(p.audit_rounds()); assert len(asked) == 4


def test_shapecheck_against_templates(tmp_path):
  import json, subprocess, sys, openpyxl, shapecheck
  t, o = tmp_path / "templates", tmp_path / "output"; t.mkdir(); o.mkdir()
  (t / "design_record.json").write_text(json.dumps({"sfrs": "", "zones": {"Z1": "", "Z2": ""}, "V": 0.0, "rows": [{"id": ""}], "note": None, "<extra>": 1, "how": "<number>"}))
  (o / "design_record.json").write_text(json.dumps({"sfrs": "a", "zones": {"Z1": {"pattern": 3}, "Z2": "4"}, "V": 3, "rows": [{"id": "x"}, {"name": "y"}], "note": [1], "how": 4}))
  (t / "plan.schema.json").write_text(json.dumps({"$schema": "http://json-schema.org/draft-07/schema#", "type": "object", "required": ["steps"]}))
  (o / "plan.json").write_text("{}")
  for path, cols in ((t / "sched_template.xlsx", ["Mark", "Size", "Cap"]), (o / "sched.xlsx", ["Mark", "Size", "Other"])):
    wb = openpyxl.Workbook(); wb.active.title = "Main"; wb.active.append(["Title"]); wb.active.append(cols); wb.save(path)
  run = lambda: subprocess.run([sys.executable, shapecheck.__file__, str(o)], capture_output=True, text=True).stdout
  out = run()
  assert "zones.Z1 is object but the supplied template has text" in out and "rows[1] lacks id" in out and "steps" in out and "columns Cap" in out
  assert out.count("SHAPE") == 4, out
  (o / "design_record.json").write_text(json.dumps({"sfrs": "a", "zones": {"Z1": "3", "Z2": "4"}, "V": 3, "rows": [{"id": "x"}], "how": 4, "note": None}))
  assert "design_record" not in run()


def test_plain_output_paths_and_express_rules(tmp_path):
  import contract, harness, subprocess, sys, ifcopenshell, ifcopenshell.guid as g
  assert contract.saved_paths("One script at output/solution.py that writes output/model.ifc. Read data/output/x.csv") == ["output/solution.py", "output/model.ifc"]
  m = ifcopenshell.file(schema="IFC4")
  a = m.create_entity("IfcBuildingElementProxy", GlobalId=g.new())
  for _ in range(2):
    s = m.create_entity("IfcBuildingStorey", GlobalId=g.new())
    m.create_entity("IfcRelContainedInSpatialStructure", GlobalId=g.new(), RelatedElements=[a], RelatingStructure=s)
  p = tmp_path / "m.ifc"; m.write(str(p))
  out = subprocess.run([sys.executable, "-", str(p)], input=harness.EXPRESS, capture_output=True, text=True).stdout
  assert out.startswith("EXPRESS m.ifc: ") and "ContainedInStructure" in out, out


def test_audit_works_on_a_copy_and_restores(tmp_path, monkeypatch):
  import asyncio, harness
  out = tmp_path / "output"; out.mkdir(); (out / "a.csv").write_text("1"); (out / "sub").mkdir(); (out / "sub" / "b").write_text("2")
  monkeypatch.setattr(harness, "WORK", str(tmp_path / "w"))
  p = harness.Pipeline.__new__(harness.Pipeline); logs = []
  p.session, p.paths = FakeSession(str(tmp_path)), [str(out / "a.csv"), str(tmp_path / "loose.xlsx")]
  (tmp_path / "loose.xlsx").write_text("l")
  async def log(t): logs.append(t)
  p.log = log
  asyncio.run(p.audit_copy(0, [str(out)]))
  assert (tmp_path / "w/audit/a02/delivered/sub/b").read_text() == "2" and (tmp_path / "w/audit/a01/delivered/loose.xlsx").exists()
  asyncio.run(p.audit_restore(0, [str(out)])); assert not logs
  (out / "a.csv").write_text("changed"); (out / "new").write_text("x"); (out / "sub" / "b").unlink()
  asyncio.run(p.audit_restore(0, [str(out)]))
  assert (out / "a.csv").read_text() == "1" and not (out / "new").exists() and (out / "sub" / "b").read_text() == "2" and "restored" in logs[0]


def test_models_are_checked_here_when_the_task_container_cannot(tmp_path, monkeypatch):
  import asyncio, harness, ifcopenshell, ifcopenshell.guid as g
  monkeypatch.setenv("PLE_SHAPE", "1")
  m = ifcopenshell.file(schema="IFC4"); m.create_entity("IfcProject", GlobalId=g.new())
  (tmp_path / "output").mkdir(); path = tmp_path / "output" / "m.ifc"; m.write(str(path))
  class S(FakeSession):
    async def exec(self, command, timeout_sec=60): return {"output": "NOLIB\n" if "EOF_EXPRESS" in command else ""}
    async def read_file(self, p): return open(p, "rb").read()
  p = harness.Pipeline.__new__(harness.Pipeline); logs = []
  p.session, p.paths = S(str(tmp_path)), [str(path)]
  async def log(t): logs.append(t)
  p.log = log
  found = asyncio.run(p.shapes())
  assert any("length unit" in f for f in found) and all(f.startswith("[FORMAT]") for f in found), (found, logs)


def test_genuine_rows_are_never_called_a_defect(tmp_path):
  import harness, json, subprocess, sys
  f = tmp_path / "constraint_register.csv"
  f.write_text("document,clause,requirement,value\n" + "".join(f"ASCE 7-22,26.{i}.1,Exposure factor taken from the table,{i}\n" for i in range(1, 30)))
  name = next(n for n in dir(harness) if isinstance(getattr(harness, n), str) and "print(\"LINT \"" in getattr(harness, n))
  out = subprocess.run([sys.executable, "-", json.dumps([str(f)])], input=getattr(harness, name), capture_output=True, text=True).stdout
  assert out.strip() == "LINT []", out


def test_registrars_and_register_pass(tmp_path, monkeypatch):
  import asyncio, harness, time
  monkeypatch.setattr(harness, "WORK", str(tmp_path))
  for lens in harness.REGISTRAR_LENSES:
    t = harness.Pipeline.fill(harness.REGISTRAR_COMMON.replace("{lens}", lens), work="/w", me="r1").format(workdir="/f", minutes=5, mcp="")
    assert '[{"rows": 0' in t and "/w/registrar/r1/rows.csv" in t
  p = harness.Pipeline.__new__(harness.Pipeline); logs, sent = [], []
  p.total, p.end, p.summary, p.session = 16800.0, time.monotonic() + 9000, "x", FakeSession(str(tmp_path))
  p.left = lambda: p.end - time.monotonic()
  async def log(t): logs.append(t)
  async def side(name, system, sec, late="", file="", parse=None, colleague=False):
    n = name[-1]; (tmp_path / f"registrar/r{n}/rows.csv").write_text("document,clause,requirement\n" + "A,1,\"x, y\"\n" * int(n)); return "[]"
  async def resume(name, n, text, deadline, raw=False): sent.append(text); return "ok"
  p.log, p.side_agent, p.resume_in_context, p.registrars = log, side, resume, None
  asyncio.run(p.register_pass()); assert not sent
  async def go():
    p.registrars = asyncio.create_task(p.list_requirements()); await p.register_pass()
  asyncio.run(go())
  assert "registrar: 1 + 2 row(s)" in logs and "r2/rows.csv (2 rows)" in sent[0] and "{left}" not in sent[0]


def test_reading_step_ends_at_half_time_and_delivery_starts(monkeypatch):
  import asyncio, harness, time, types
  monkeypatch.setenv("PLE_DELIVER", "1")
  p = harness.Pipeline.__new__(harness.Pipeline); logs, sent, gone = [], [], ["/x/output/submission.zip"]
  p.total, p.end, p.paths, p.summary = 16800.0, time.monotonic() + 8000, list(gone), "s"
  p.left = lambda: p.end - time.monotonic()
  phase = types.SimpleNamespace(deadline=time.monotonic() + 6000); p.last = (object(), phase)
  async def log(t): logs.append(t)
  async def missing(): return list(gone)
  async def resume(name, n, text, deadline, raw=False):
    sent.append((text, deadline - time.monotonic())); gone.clear(); return "ok"
  p.log, p.missing, p.resume_in_context = log, missing, resume
  assert asyncio.run(p.draft_inject()) == "" and phase.deadline - time.monotonic() <= 61
  async def go():
    async def lists(): return [("/w/r1/rows.csv", 90)]
    p.registrars = asyncio.create_task(lists()); await asyncio.sleep(0)
    await p.deliver_step()
  asyncio.run(go())
  assert len(sent) == 1 and "submission.zip" in sent[0][0] and "rows.csv (90 rows)" in sent[0][0] and "{" not in sent[0][0] and sent[0][1] < 3800
  # before half time it stays a reminder
  gone.append("/x/a"); p.end = time.monotonic() + 0.6 * p.total; p.draft_sent, p.draft_told = 0, False; phase.deadline = time.monotonic() + 6000
  assert isinstance(asyncio.run(p.draft_inject()), tuple) and phase.deadline - time.monotonic() > 5000
