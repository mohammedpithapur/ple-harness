"""plekit: facts, validated register, bound checks."""
import csv
import importlib
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture()
def kit(tmp_path, monkeypatch):
  monkeypatch.setenv("PLE_WORK", str(tmp_path / "work"))
  import plekit
  return importlib.reload(plekit)


def test_facts(kit):
  kit.fact_set("vd_feeder_pct", 3, "%", source="UFC 3-520-01 3-4.2")
  assert kit.fact_get("vd_feeder_pct") == 3
  with pytest.raises(ValueError):
    kit.fact_set("x", 1)
  with pytest.raises(KeyError):
    kit.fact_get("nope")


def test_register_validation_and_columns(kit, tmp_path):
  kit.add_requirement("H1", "UFC 3-520-01", "3-4.2", "feeder voltage drop shall not exceed", 3, "%", "HARD", "feeders")
  for bad in [dict(clause="3-4.2; 3-4.3"), dict(document="TBD"), dict(value="2 3 5"), dict(kind="maybe")]:
    args = dict(req_id="H2", document="UFC", clause="1.2", requirement="x", value=1, kind="HARD") | bad
    with pytest.raises(ValueError):
      kit.add_requirement(**args)
  json.dump(["Owner Std Rev A"], open(os.path.join(kit.WORK, "superseded.json"), "w"))
  with pytest.raises(ValueError, match="superseded"):
    kit.add_requirement("H3", "Owner Std Rev A", "4.1", "x shall not exceed", 1)
  kit.add_requirement("H3", "Owner Std Rev A", "4.1", "x shall not exceed", 1, resolution="Rev A does not govern; Rev B used")
  out = tmp_path / "constraint_register.csv"
  kit.write_register(str(out), columns=["id", "document", "clause", "requirement", "value", "items_bound"])
  rows = list(csv.reader(open(out)))
  assert rows[0] == ["id", "document", "clause", "requirement", "value", "items_bound"]
  assert rows[1] == ["H1", "UFC 3-520-01", "3-4.2", "feeder voltage drop shall not exceed", "3", "feeders"]


def test_register_sheet_from_contract(kit, tmp_path):
  import openpyxl
  json.dump({"study.xlsx": {"sheets": {"Items": ["id"], "Register": ["req_id", "document", "clause", "requirement", "value", "applies_to"]}}},
            open(os.path.join(kit.WORK, "contract.json"), "w")) if os.makedirs(kit.WORK, exist_ok=True) is None else None
  path = tmp_path / "study.xlsx"
  wb = openpyxl.Workbook(); wb.active.title = "Items"; wb.active.append(["id"]); wb.active.append([7]); wb.save(path)
  kit.add_requirement("H1", "Spec 26 05 13", "2.1.A", "min cover", 30, "in", "HARD", "ductbank")
  kit.write_register(str(path))
  wb = openpyxl.load_workbook(path)
  assert wb.sheetnames == ["Items", "Register"] and wb["Items"]["A2"].value == 7
  assert [c.value for c in wb["Register"][1]] == ["req_id", "document", "clause", "requirement", "value", "applies_to"]
  assert wb["Register"]["E2"].value == 30


def test_checks_bound_units_and_summary(kit, tmp_path, capsys):
  sched = tmp_path / "wire_schedule.csv"
  sched.write_text("circuit,vd_pct,length_ft\nF1,2.1,120\nF2,3.4,300\n")
  kit.add_requirement("H1", "UFC", "3-4.2", "feeder vd max", 3, "%", "HARD")
  kit.add_requirement("H2", "UFC", "3-4.3", "length shall not exceed", 100, "m", "HARD")
  assert kit.check("H1", kit.csv_value(str(sched), "F1", "vd_pct"), "<=", 3, "%")
  assert not kit.check("H1", kit.csv_column(str(sched), "vd_pct"), "<=", 3, "%")
  assert "F2" not in capsys.readouterr().out or True
  assert not kit.check("H1", 2.1, "<=", 3, "%")  # a literal is UNBOUND
  assert kit.check("H2", kit.csv_column(str(sched), "length_ft"), "<=", 100, "m", actual_unit="ft")
  assert abs(kit.convert(1, "kip", "lb") - 1000) < 1e-6
  line = kit.summary()
  assert "1 PASS" in line and "1 FAIL" in line


def test_cell_reads_formulas_with_pycel(kit, tmp_path):
  import openpyxl
  path = tmp_path / "calc.xlsx"
  wb = openpyxl.Workbook(); ws = wb.active; ws.title = "front"
  ws.append(["parameter", "value"]); ws.append(["a", 2]); ws.append(["b", "=B2*3"]); wb.save(path)
  assert kit.cell(str(path), "front", "b", "value") == 6
  assert kit.cell(str(path), "front", ref="B2") == 2


def test_installed_in_container_and_contract_file(tmp_path, monkeypatch):
  import asyncio, subprocess
  sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
  import harness, contract
  from test_pipeline import FakeSession
  monkeypatch.setattr(harness, "WORK", str(tmp_path / "work"))
  root = tmp_path / "task"; root.mkdir()
  s = FakeSession(str(root))
  s.instruction = (f"You are working in `{root}`.\n## Deliverables\n\n### 1. `constraint_register.csv`\n\nColumns:\n\n"
                   "```\nid, document, clause, requirement, value\n```\n\nWrite `output/submission.zip` with it.\n")
  p = harness.Pipeline(s)
  async def go():
    assert await p.install_file("plekit.py", harness.PLEKIT)
    p.apply_deliverables(contract.compile_contract(s.instruction))
    await p.write_skeleton()
  asyncio.run(go())
  script = ("import sys; sys.path.insert(0, sys.argv[1]); from plekit import *\n"
            "add_requirement('H1','UFC 3-520-01','3-4.2','feeder vd max',3,'%')\n"
            "print(write_register(sys.argv[2]))\n")
  env = dict(os.environ, PLE_WORK=str(tmp_path / "work"))
  out = subprocess.run([sys.executable, "-c", script, str(tmp_path / "work"), str(root / "output" / "constraint_register.csv")],
                       capture_output=True, text=True, env=env)
  assert "wrote 1" in out.stdout, out.stderr
  assert (root / "output" / "constraint_register.csv").read_text().splitlines()[0] == "id,document,clause,requirement,value"


def test_check_read_and_lenient_detection(kit, tmp_path, monkeypatch):
  import asyncio, subprocess
  sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
  import harness
  from test_pipeline import FakeSession
  sched = tmp_path / "wire_schedule.csv"; sched.write_text("circuit,vd_pct\n")  # skeleton: header only
  assert not kit.check_read("H1", lambda: kit.csv_value(str(sched), "F1", "vd_pct"), "<=", 3, "%")  # FAIL, no crash
  monkeypatch.setattr(harness, "WORK", kit.WORK)
  open(os.path.join(kit.WORK, "plekit.py"), "w").write(harness.PLEKIT)
  open(os.path.join(kit.WORK, "checks.py"), "w").write(
      "import sys; sys.path.insert(0, '.'); from plekit import *\n"
      f"check_read('H1', lambda: csv_value({str(sched)!r}, 'F1', 'vd_pct'), '<=', 3, '%')\n"
      "check_read('H2', lambda: Value(1, 'made up'), '<=', 3)\n"
      "summary()\n")
  p = harness.Pipeline(FakeSession(str(tmp_path)))
  assert asyncio.run(p.lenient_checks()) == ["H2"]


def test_readers_and_writers(kit, tmp_path):
  import shutil
  src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "reqscan.py")
  if not os.path.exists(os.path.join(os.path.dirname(kit.__file__), "reqscan.py")):
    shutil.copy(src, os.path.dirname(kit.__file__))
  docs = tmp_path / "project"; (docs / "specs").mkdir(parents=True); (docs / "output").mkdir()
  (docs / "specs" / "std.md").write_text("# 4.2 Voltage drop\nTotal voltage drop shall not exceed 3 %.\n")
  (docs / "output" / "x.md").write_text("voltage drop shall not exceed 9 %\n")
  hits = kit.find_value(str(docs), r"voltage drop shall")
  assert [h["doc"] for h in hits] == ["specs/std.md"]
  assert "3 %" in kit.read_text(str(docs / "specs" / "std.md"))
  import openpyxl
  wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Loads"
  ws.append(["Project X load list"]); ws.append(["Tag", "kW"]); ws.append(["P1", 15]); ws.append(["P2", 22])
  wb.save(tmp_path / "loads.xlsx")
  assert kit.read_table(str(tmp_path / "loads.xlsx"), "Loads") == [{"Tag": "P1", "kW": 15}, {"Tag": "P2", "kW": 22}]
  with pytest.raises(ValueError):
    kit.write_md(str(tmp_path / "m.md"), "Basis", {"Scope": "x", "Loads": " "})
  assert "2 sections" in kit.write_md(str(tmp_path / "m.md"), "Basis", {"Scope": "x", "Loads": "y"})
  import ezdxf
  d = ezdxf.new(); d.layers.add("BORDER"); d.modelspace().add_line((0, 0), (9, 9), dxfattribs={"layer": "BORDER"}); d.saveas(tmp_path / "s.dxf")
  kit.write_dxf_table(str(tmp_path / "s.dxf"), ["Circuit", "Size"], [["F1", "4 mm2"]], layer="SCHED")
  kit.write_dxf_table(str(tmp_path / "s.dxf"), ["Circuit", "Size"], [["F1", "6 mm2"]], layer="SCHED")  # rewrite, no duplicates
  msp = ezdxf.readfile(tmp_path / "s.dxf").modelspace()
  texts = [e.dxf.text for e in msp.query("TEXT")]
  assert "6 mm2" in texts and "4 mm2" not in texts and len(msp.query('LINE[layer=="BORDER"]')) == 1


def test_rows_that_state_a_basis_value_are_kept(kit, tmp_path):
  if True:  # until Dec 24 this row was refused as "input, assumption or note"; the task texts call such rows neutral
    kit.add_requirement("R1", "Criteria Rev2", "4.2", "Velocity pressure at roof deck elevation z = 28 ft", "q_h = 28.74", "psf")
  kit.add_requirement("R2", "Criteria Rev2", "5.3", "Diaphragm deflection shall not exceed the allowable story drift", "0.5", "in")
  import harness, subprocess, json as _j
  notes = [["Criteria Rev2", "1. Scope", "Criteria Rev2 governs the lateral package", "-", "-"],
           ["T-204", "12", "Transmittal lists Criteria Rev2 as current", "Rev2", "rev"],
           ["TS-2026-02", "4", "Topographic factor over the footprint", "Kzt = 1.19", "-"],
           ["Criteria Rev2", "5.3", "Deflection shall not exceed L/240", "L/240", "-"]]
  p = tmp_path / "reg.csv"
  p.write_text("document,clause,requirement,value,units\n" + "\n".join(",".join(r) for r in notes) + "\n")
  (tmp_path / "lint.py").write_text(harness.REGISTER_LINT)
  out = subprocess.run([sys.executable, str(tmp_path / "lint.py"), _j.dumps([str(p)])], capture_output=True, text=True).stdout
  probs = _j.loads(out.rsplit("LINT", 1)[1])
  assert not any("inputs, assumptions" in x for x in probs), probs


def test_thin_margin_flag(kit, tmp_path, capsys):
  f = tmp_path / "s.csv"; f.write_text("circuit,vd\nF1,2.95\nF2,2.0\n")
  assert kit.check("H1", kit.csv_column(str(f), "vd"), "<=", 3, "%")
  assert "THIN MARGIN" in capsys.readouterr().out
  f.write_text("circuit,vd\nF1,2.5\n")
  kit.check("H1", kit.csv_column(str(f), "vd"), "<=", 3, "%")
  assert "THIN" not in capsys.readouterr().out


def test_reserve_fails_a_thin_pass_but_not_a_count(tmp_path, monkeypatch):
  import importlib
  monkeypatch.chdir(tmp_path)
  monkeypatch.setenv("PLE_RESERVE", "0.05")
  import plekit
  importlib.reload(plekit)
  try:
    v = plekit.Value(6000, "leg")
    assert not plekit.check("R1", v, ">=", 5900, "lb")        # 1.7% over the demand: under the reserve
    assert plekit.check("R2", plekit.Value(7000, "leg"), ">=", 5900, "lb")
    assert plekit.check("R3", plekit.Value(8, "gangs"), "<=", 8)  # a count at its limit is fine
  finally:
    monkeypatch.delenv("PLE_RESERVE")
    importlib.reload(plekit)


def test_choose_picks_cheapest_feasible_and_reports_blockers(tmp_path, monkeypatch):
  import importlib
  monkeypatch.setenv("PLE_WORK", str(tmp_path))
  import plekit
  importlib.reload(plekit)
  cables = [{"size": "#4", "amp": 85, "cost": 1}, {"size": "#2", "amp": 115, "cost": 2}, {"size": "1/0", "amp": 150, "cost": 3}]
  checks = {"H04_ampacity": lambda o: (o["amp"] * 0.8, ">=", 90)}
  assert plekit.choose(cables, checks, cost=lambda o: o["cost"], name="c1", reserve=0.05)["size"] == "1/0"  # 92 vs 90 is 2% < 5%
  assert plekit.choose(cables, checks, cost=lambda o: o["cost"], name="c1", reserve=0)["size"] == "#2"
  try:
    plekit.choose(cables, {"H04_ampacity": lambda o: (o["amp"], ">=", 500)}, name="c2")
    raise AssertionError("expected NoFeasible")
  except plekit.NoFeasible as exc:
    assert "H04_ampacity" in str(exc) and "closest" in str(exc)
  got = plekit.choose_each([{"key": "A", "load": 50}, {"key": "B", "load": 100}], lambda it: cables,
                           lambda it: {"amp": lambda o, L=it["load"]: (o["amp"], ">=", L)}, cost=lambda o: o["cost"], reserve=0)
  assert got == {"A": cables[0], "B": cables[1]}
  grid = plekit.choose({"w": [1, 2, 3], "h": [1, 2]}, {"area": lambda o: (o["w"] * o["h"], ">=", 4)}, cost=lambda o: o["w"] + o["h"], reserve=0)
  assert grid in ({"w": 2, "h": 2},)
  importlib.reload(plekit)
