"""Contract compiler and skeleton writer, on synthetic instructions."""
import hashlib
import json
import os
import subprocess
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import contract  # noqa: E402
import harness  # noqa: E402

SPEC = """You are working in `/filesystem/demo`. Read `project/specs/load_table.csv` first.

## Deliverables

Three files.

### 1. `pump_schedule.csv`

One row per pump. Columns, exactly these names:

```
pump_id, flow_lps, head_m, motor_kw
```

### 2. `calc.xlsx`

Sheet `inputs`:

```
parameter, value, unit
```

Sheet `results`:

```
item, value
```

### 3. `method_note.md`

Prose, at least **150 words**.

## How this is graded

Things the grader does with `pump_schedule.csv`.

# Part 2 — Benchmark submission requirements

Write `output/submission.zip` containing the files above and `constraint_register.xlsx`, at the top level.

## Scoring
"""

TABLE = """## What to deliver

| file | columns |
|---|---|
| `sequence.csv` | `activity_id`, `zone`, `duration_days` |
| `notes.md` | prose |

Write everything into `output/submission.zip`.
"""


def test_files_columns_sheets_words():
  got = {d["path"]: d for d in contract.compile_contract(SPEC)}
  assert got["pump_schedule.csv"]["in"] == "/filesystem/demo/output/submission.zip"
  assert got["/filesystem/demo/output/submission.zip"]["includes"] == [
      "pump_schedule.csv", "calc.xlsx", "method_note.md", "constraint_register.xlsx"]
  assert got["pump_schedule.csv"]["columns"] == ["pump_id", "flow_lps", "head_m", "motor_kw"]
  assert got["calc.xlsx"]["sheets"] == {"inputs": ["parameter", "value", "unit"], "results": ["item", "value"]}
  assert got["method_note.md"]["min_words"] == 150
  assert "load_table.csv" not in json.dumps(list(got))  # an input, not a deliverable


def test_table_rows():
  got = {d["path"]: d for d in contract.compile_contract(TABLE)}
  assert got["sequence.csv"]["columns"] == ["activity_id", "zone", "duration_days"]
  assert got["output/submission.zip"]["includes"] == ["sequence.csv", "notes.md"]


def test_top_level_output_files():
  got = [d["path"] for d in contract.compile_contract(
      "## Expected output\nOne script at `output/solution.py` writing `output/model.ifc`.\n")]
  assert got == ["output/solution.py", "output/model.ifc"]


def test_merge_prefers_recon_and_unites_members():
  c = contract.compile_contract(SPEC)
  recon = [{"path": "/w/output/submission.zip", "includes": ["extra.pdf"]},
           {"path": "calc.xlsx", "in": "output/submission.zip", "sheets": {"inputs": ["a"]}}]
  m = {d["path"].rsplit("/", 1)[-1]: d for d in contract.merge(c, recon)}
  assert "extra.pdf" in m["submission.zip"]["includes"] and "pump_schedule.csv" in m["submission.zip"]["includes"]
  assert m["calc.xlsx"]["sheets"] == {"inputs": ["a"], "results": ["item", "value"]}


def test_skeleton_writes_and_tracks(tmp_path):
  (tmp_path / "templates").mkdir()
  (tmp_path / "templates" / "calc.xlsx").write_bytes(b"TEMPLATE")
  out = tmp_path / "output"
  items = [{"path": str(out / "pump_schedule.csv"), "columns": ["a", "b"]},
           {"path": str(out / "calc.xlsx")},
           {"path": str(out / "constraint_register.xlsx"), "sheets": {"Register": ["req_id", "clause"]}},
           {"path": str(out / "note.md")},
           {"path": str(out / "plan.dxf")}]
  script = tmp_path / "s.py"
  script.write_text(harness.SKELETON)
  rec = tmp_path / "skel.json"
  res = subprocess.run([sys.executable, str(script), json.dumps(items), str(tmp_path), str(rec)],
                       capture_output=True, text=True, check=True)
  assert "SKELETON" in res.stdout
  assert (out / "pump_schedule.csv").read_text() == "a,b\n"
  assert (out / "calc.xlsx").read_bytes() == b"TEMPLATE"  # the task's template wins
  import openpyxl
  ws = openpyxl.load_workbook(out / "constraint_register.xlsx")["Register"]
  assert [c.value for c in ws[1]] == ["req_id", "clause"]
  assert (out / "plan.dxf").stat().st_size > 0
  done = json.loads(rec.read_text())
  assert len(done) == 5
  # an edited file is no longer untouched
  (out / "note.md").write_text("# note\nreal content\n")
  u = tmp_path / "u.py"
  u.write_text(harness.UNTOUCHED)
  left = subprocess.run([sys.executable, str(u), str(rec)], capture_output=True, text=True).stdout
  left = json.loads(left.split("UNTOUCHED", 1)[1])
  assert str(out / "note.md") not in left and str(out / "pump_schedule.csv") in left
  # a second run never overwrites an existing file
  subprocess.run([sys.executable, str(script), json.dumps(items), str(tmp_path), str(rec)], check=True,
                 capture_output=True)
  assert (out / "note.md").read_text().startswith("# note\nreal")


def test_pipeline_contract_first(tmp_path, monkeypatch):
  """Before any model call: skeleton members exist, the zip is packed at its root,
  and untouched skeletons still count as missing (and show in the gate)."""
  import asyncio
  sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
  from test_pipeline import FakeSession
  monkeypatch.setattr(harness, "WORK", str(tmp_path / "work"))
  root = tmp_path / "task"
  root.mkdir()
  s = FakeSession(str(root))
  s.instruction = SPEC.replace("/filesystem/demo", str(root))
  p = harness.Pipeline(s)

  async def go():
    p.contract = contract.compile_contract(s.instruction)
    p.apply_deliverables(p.contract)
    await p.write_skeleton()
    z = root / "output" / "submission.zip"
    assert z.exists()
    assert sorted(zipfile.ZipFile(z).namelist()) == sorted(
        ["pump_schedule.csv", "calc.xlsx", "method_note.md", "constraint_register.xlsx"])
    assert str(z) in await p.missing()
    (root / "output" / "method_note.md").write_text("# Method\n" + "word " * 200)
    assert str(z) in await p.missing()  # other members are still skeletons
    problems = await p.gate()
    assert any("still the empty starting file" in x and "pump_schedule.csv" in x for x in problems)
    assert not any("method_note.md is still" in x for x in problems)

  asyncio.run(go())


def test_register_lint(tmp_path):
  reg = tmp_path / "constraint_register.csv"
  reg.write_text(
      "req_id,document,clause,requirement,value,unit,kind\n"
      "H1,UFC 3-520-01,3-4.2,feeder voltage drop limit,2,%,HARD\n"
      "H2,UFC 3-520-01,3-4.2; 3-4.3,feeder and branch drop,2 3 5,%,HARD\n"
      "H3,,,TBD,,,HARD\n"
      "H1,UFC 3-520-01,3-4.2,feeder voltage drop limit,2,%,HARD\n")
  script = tmp_path / "l.py"
  script.write_text(harness.REGISTER_LINT)
  out = subprocess.run([sys.executable, str(script), json.dumps([str(reg)])], capture_output=True, text=True).stdout
  probs = json.loads(out.split("LINT", 1)[1])
  assert len(probs) == 1 and "3 of 4 rows" in probs[0]
  assert "several clauses" in probs[0] and "no document" in probs[0] and "duplicate" in probs[0]
  assert "row 2:" not in probs[0]


def test_relative_archive_resolves_against_task_root():
  got = contract.compile_contract("You are working in `/filesystem/t1`.\n## Deliverables\n`a.csv`\n"
                                  "Write `output/submission.zip` with it.")
  assert got[0]["path"] == "/filesystem/t1/output/submission.zip"


def test_skeleton_prunes_untouched_strays(tmp_path):
  script = tmp_path / "s.py"
  script.write_text(harness.SKELETON)
  rec = tmp_path / "skel.json"
  a, b = tmp_path / "wrong" / "x.md", tmp_path / "right" / "x.md"
  run = lambda items: subprocess.run([sys.executable, str(script), json.dumps(items), str(tmp_path), str(rec)],
                                     capture_output=True, text=True, check=True).stdout
  run([{"path": str(a)}])
  assert a.exists()
  out = run([{"path": str(b)}])
  assert not a.exists() and b.exists() and "removed" in out
  assert list(json.loads(rec.read_text())) == [str(b)]


def test_data_first_order():
  got = harness.data_first(["/o/report.md", "/o/study.xlsx", "/o/notes.pdf", "/o/plan.dxf", "/o/register.csv"])
  assert got == ["/o/study.xlsx", "/o/plan.dxf", "/o/register.csv", "/o/report.md", "/o/notes.pdf"]


def test_effort_weight(tmp_path):
  sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
  from test_pipeline import FakeSession
  p = harness.Pipeline(FakeSession(str(tmp_path)))
  box = "/t/output/submission.zip"
  p.includes = {box: ["big.xlsx", "plan.dxf", "note.md"]}
  p.specs = {f"{box}!big.xlsx": {"describe": 1800, "sheets": {"a": [], "b": []}},
             f"{box}!plan.dxf": {"describe": 150}, f"{box}!note.md": {"describe": 190}}
  w = {n: p.effort_weight(f"/t/output/{n}") for n in ("big.xlsx", "plan.dxf", "note.md")}
  assert w["big.xlsx"] == 4.0 and w["plan.dxf"] == 1.0 and w["note.md"] == 0.6


def test_wants_optimum():
  assert harness.wants_optimum("minimise the installed cost of the conductor package")
  assert not harness.wants_optimum("Prepare the government cost estimate for each item.")


BOLD = """You are working in `/filesystem/t2`.
## Deliverable format

Write `output/submission.zip` containing `study.xlsx` at the zip root.

**Items** — one row per item: `item_id`, `recommended_type`, `cable_size`.

**Register** — the requirements you applied: `req_id`, `document`, `clause`, `requirement`, `value`.

## How the package is judged
"""


def test_bold_sheets_and_register_sheet(tmp_path):
  got = {d["path"]: d for d in contract.compile_contract(BOLD)}
  assert got["study.xlsx"]["sheets"] == {"Items": ["item_id", "recommended_type", "cable_size"],
                                         "Register": ["req_id", "document", "clause", "requirement", "value"]}
  sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
  from test_pipeline import FakeSession
  p = harness.Pipeline(FakeSession(str(tmp_path)))
  p.apply_deliverables(contract.compile_contract(BOLD))
  assert p.register_files() == ["/filesystem/t2/output/study.xlsx"]
  assert "the sheet 'Register'" in p.register_target_text(p.register_files())


def test_template_by_stem(tmp_path):
  (tmp_path / "templates").mkdir()
  (tmp_path / "templates" / "study_TEMPLATE.xlsx").write_bytes(b"T")
  out = tmp_path / "output" / "study.xlsx"
  script = tmp_path / "s.py"
  script.write_text(harness.SKELETON)
  subprocess.run([sys.executable, str(script), json.dumps([{"path": str(out)}]), str(tmp_path),
                  str(tmp_path / "rec.json")], check=True, capture_output=True)
  assert out.read_bytes() == b"T"


def test_bulleted_sheets():
  text = """You are working in `/filesystem/t3`.
## What you must deliver

**1. `lateral.xlsx`** — two worksheets.

* `DeckZones`: one row per deck zone —
  `zone_id, deck_code, area_sf`.
* `ChordSchedule`: one row per chord line — `chord_id, section_code,
  cost_usd`.

Write `output/submission.zip` with it.
"""
  got = {d["path"]: d for d in contract.compile_contract(text)}
  assert got["lateral.xlsx"]["sheets"] == {"DeckZones": ["zone_id", "deck_code", "area_sf"],
                                            "ChordSchedule": ["chord_id", "section_code", "cost_usd"]}


def test_placeholder_in_and_pattern_names():
  zip_ = "/filesystem/t/output/submission.zip"
  c = [{"path": zip_, "includes": ["CT_SCHEDULE_P.dxf", "CT_CALC_P.xlsx", "constraint_register.csv"]},
       {"path": "CT_SCHEDULE_P.dxf", "in": zip_}, {"path": "CT_CALC_P.xlsx", "in": zip_},
       {"path": "constraint_register.csv", "in": zip_, "columns": ["id"]}]
  recon = [{"path": zip_}, {"path": "CT_SCHEDULE_CUP.dxf", "in": "<submission.zip>"},
           {"path": "CT_SCHEDULE_LAB.dxf", "in": "<submission.zip>"},
           {"path": "CT_CALC_CUP.xlsx", "in": "<submission.zip>"},
           {"path": "constraint_register.csv", "in": "<submission.zip>"}]
  merged = harness.resolve_in(contract.merge(c, recon))
  names = {d["path"] for d in merged if d.get("in")}
  assert names == {"CT_SCHEDULE_CUP.dxf", "CT_SCHEDULE_LAB.dxf", "CT_CALC_CUP.xlsx", "constraint_register.csv"}
  assert all(d["in"] == zip_ for d in merged if d.get("in"))


def test_pattern_names_leave_includes(tmp_path):
  sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
  from test_pipeline import FakeSession
  zip_ = "/filesystem/t/output/submission.zip"
  c = [{"path": zip_, "includes": ["CT_SCHEDULE_P.dxf", "constraint_register.csv"]},
       {"path": "CT_SCHEDULE_P.dxf", "in": zip_}, {"path": "constraint_register.csv", "in": zip_}]
  recon = [{"path": zip_}, {"path": "CT_SCHEDULE_CUP.dxf", "in": "<submission.zip>"}]
  p = harness.Pipeline(FakeSession(str(tmp_path)))
  p.apply_deliverables(contract.merge(c, recon))
  assert sorted(p.includes[zip_]) == ["CT_SCHEDULE_CUP.dxf", "constraint_register.csv"]
  assert all("<" not in k for k in p.includes)


def test_placeholder_paths_take_the_real_folder(tmp_path):
  sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
  from test_pipeline import FakeSession
  zip_ = "/filesystem/t/output/submission.zip"
  c = [{"path": zip_, "includes": ["constraint_register.xlsx", "plan.json"]}, {"path": "constraint_register.xlsx", "in": zip_},
       {"path": "plan.json", "in": zip_}]
  recon = [{"path": "/filesystem/.../output/submission.zip", "includes": ["constraint_register.xlsx", "plan.json"]},
           {"path": "/filesystem/.../output/constraint_register.xlsx"}]
  p = harness.Pipeline(FakeSession(str(tmp_path)))
  p.apply_deliverables(contract.merge(c, recon))
  assert all("..." not in k for k in p.includes) and all("..." not in x for x in p.paths)
  assert p.register_files() == ["/filesystem/t/output/constraint_register.xlsx"]
  assert harness.placeholder_path("/filesystem/.../output/x") and not harness.placeholder_path("/a/b..c/x")


def test_dry_run_layout():
  assert harness.dry_run_layout("python3 output/solution.py [output/model.ifc]", "/x/output/solution.py") == (
      "python3 output/solution.py output/model.ifc", "output/solution.py")
  assert harness.dry_run_layout("python3 solution.py", "/x/output/solution.py") == ("python3 solution.py", "solution.py")


def test_dry_run_finds_script_where_command_expects(tmp_path, monkeypatch):
  # Test launch layout independently from the intentionally incomplete IFC stub.
  monkeypatch.setenv("PLE_CLASH", "0")
  import asyncio
  sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
  from test_pipeline import FakeSession
  out = tmp_path / "output"; out.mkdir()
  (out / "solution.py").write_text("import sys\nopen(sys.argv[1] if len(sys.argv) > 1 else 'output/model.ifc','w').write('ISO-10303-21;IFCPROJECT(;IFCSITE(;IFCBUILDING(;IFCBUILDINGSTOREY(;')\n")
  p = harness.Pipeline(FakeSession(str(tmp_path)))
  p.paths = [str(out / "solution.py")]
  p.runs = {str(out / "solution.py"): "python3 output/solution.py [output/model.ifc]"}
  assert asyncio.run(p.dry_runs()) == []


def test_splice_register(tmp_path):
  import openpyxl, io
  def run(root, task, members):
    d = root / "artifacts" / task / "filesystem" / "t" / "output"; d.mkdir(parents=True)
    with zipfile.ZipFile(d / "submission.zip", "w") as z:
      for n, data in members.items():
        z.writestr(n, data)
  def wb(sheets):
    w = openpyxl.Workbook(); w.remove(w.active)
    for name, rows in sheets.items():
      ws = w.create_sheet(name)
      for r in rows: ws.append(r)
    b = io.BytesIO(); w.save(b); return b.getvalue()
  probe, base, entry = tmp_path / "probe", tmp_path / "base", tmp_path / "entry"
  run(probe, "a", {"constraint_register.csv": b"id\nH1\nH2\n"})
  run(base, "a", {"constraint_register.csv": b"id\nH1\n", "calc.csv": b"x\n1\n"})
  run(probe, "b", {"study.xlsx": wb({"Items": [["id"]], "Register": [["req_id"], ["H9"]]})})
  run(base, "b", {"study.xlsx": wb({"Items": [["id"], [7]], "Register": [["req_id"]]})})
  entry.mkdir(); (entry / "submission.yaml").write_text("name: x\n")
  out = tmp_path / "out"
  subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dev", "splice_register.py"),
                  str(probe), str(base), str(entry), str(out)], check=True, capture_output=True)
  za = zipfile.ZipFile(out / "artifacts/a/filesystem/t/output/submission.zip")
  assert za.read("constraint_register.csv") == b"id\nH1\nH2\n" and za.read("calc.csv") == b"x\n1\n"
  w = openpyxl.load_workbook(io.BytesIO(zipfile.ZipFile(out / "artifacts/b/filesystem/t/output/submission.zip").read("study.xlsx")))
  assert w["Items"]["A2"].value == 7 and w["Register"]["A2"].value == "H9"
  assert (out / "submission.yaml").exists()


def test_keep_best_rolls_back(tmp_path, monkeypatch):
  import asyncio
  sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
  from test_pipeline import FakeSession
  monkeypatch.setattr(harness, "WORK", str(tmp_path / "work"))
  out = tmp_path / "output"; out.mkdir()
  zip_ = str(out / "submission.zip")
  p = harness.Pipeline(FakeSession(str(tmp_path)))
  p.paths = [zip_]; p.includes = {zip_: ["calc.csv"]}
  (out / "calc.csv").write_text("good\n")
  counts = iter([2, 5])
  async def fake_count():
    return next(counts)
  p.defect_count = fake_count
  async def go():
    await p.keep_best("build")          # 2 defects: snapshot
    (out / "calc.csv").write_text("broken by a fix\n")
    await p.keep_best("fix0")           # 5 defects: roll back
  asyncio.run(go())
  assert (out / "calc.csv").read_text() == "good\n" and p.best_defects == 2


def test_trace_flags_hard_rows_without_bound_checks(tmp_path):
  work = tmp_path / "work"; work.mkdir()
  reg = tmp_path / "constraint_register.csv"
  reg.write_text("req_id,document,clause,requirement,value,unit,kind\n"
                 "H1,UFC,3-4.2,vd shall not exceed,3,%,HARD\nH2,UFC,3-4.3,cover at least,600,mm,HARD\nS1,UFC,1,should,1,-,SOFT\n")
  (work / "check_results.json").write_text(json.dumps({"H1": {"status": "PASS", "detail": "1 value(s) <= 3 %"}}))
  script = tmp_path / "t.py"; script.write_text(harness.TRACE)
  out = subprocess.run([sys.executable, str(script), str(work), json.dumps([str(reg)])], capture_output=True, text=True).stdout
  probs = json.loads(out.rsplit("TRACE", 1)[1])
  assert len(probs) == 1 and "1 of 2 HARD" in probs[0] and "'H2'" in probs[0] and "S1" not in probs[0]


def test_dry_run_flags_invalid_ifc_the_script_produces(tmp_path, monkeypatch):
  import asyncio
  sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
  from test_pipeline import FakeSession
  monkeypatch.setattr(harness, "WORK", str(tmp_path / "work"))
  out = tmp_path / "output"; out.mkdir()
  (out / "solution.py").write_text("open('output/model.ifc','w').write('ISO-10303-21;IFCPROJECT(;IFCSITE(;')\n")
  p = harness.Pipeline(FakeSession(str(tmp_path)))
  p.paths = [str(out / "solution.py")]
  p.runs = {str(out / "solution.py"): "python3 output/solution.py"}
  probs = asyncio.run(p.dry_runs())
  assert "invalid IFC" in probs[0] and "IFCBUILDING" in probs[0]
  assert all(p.startswith("[CHECK] IFC geometry check incomplete") for p in probs[1:])


def test_dry_run_flags_scratch_and_hardcoded_paths(tmp_path, monkeypatch):
  import asyncio
  sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
  from test_pipeline import FakeSession
  monkeypatch.setattr(harness, "WORK", str(tmp_path / "work"))
  out = tmp_path / "output"; out.mkdir()
  (out / "solution.py").write_text(f"import json\nd = json.load(open('{tmp_path / 'work'}/facts.json'))\nx = open('/app/files/grid.csv')\n")
  p = harness.Pipeline(FakeSession(str(tmp_path)))
  p.paths = [str(out / "solution.py")]; p.runs = {}
  probs = asyncio.run(p.dry_runs())
  assert any(x.startswith("[HARD]") and "scratch folder" in x for x in probs)
  assert any(x.startswith("[CHECK]") and "/app/files/grid.csv" in x for x in probs)


def test_hard_first_orders_and_limits_defects():
  d = "\n".join(["1. [QUALITY] memo tone", "2. [HARD] checks.py: FAIL H3 vd 4.1 vs 3", "[FORMAT] x.ifc invalid",
                 "[MISSING] calc.csv not found", "[HARD] checks.py: FAIL H1", "[HARD] checks.py: FAIL H2", "[HARD] H9"])
  out, deferred = harness.hard_first(d)
  lines = out.splitlines()
  assert lines[0].startswith("[MISSING]") and lines[1].startswith("[FORMAT]") and len(lines) == 4
  assert deferred == 3 and "QUALITY" not in out
  assert harness.hard_first("[QUALITY] only style") == ("[QUALITY] only style", 0)
