"""reqscan: candidates from several formats, superseded documents flagged."""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_scan(tmp_path):
  root = tmp_path / "task"; (root / "project" / "specs").mkdir(parents=True); (root / "output").mkdir()
  (root / "project" / "specs" / "26_05_13_cables.md").write_text(
      "# Section 26 05 13 Rev C\n2.1 Conductors\nA. Conductors shall be copper, minimum size 12 AWG.\n"
      "B. Voltage drop shall not exceed 3 percent on feeders.\nGeneral background text without numbers.\n")
  (root / "project" / "specs" / "26_05_13_cables_SUPERSEDED_revB.md").write_text("2.1 A. Conductors shall be aluminium.\n")
  (root / "project" / "owner_letter.txt").write_text("This letter supersedes the Rev B owner standard.\nCover shall be at least 30 in.\n")
  (root / "output" / "ignore.md").write_text("shall not exceed 99 %\n")
  import openpyxl
  wb = openpyxl.Workbook(); ws = wb.active; ws.title = "limits"
  ws.append(["item", "limit"]); ws.append(["max ambient", "40 °C"]); wb.save(root / "project" / "limits.xlsx")
  import ezdxf
  d = ezdxf.new(); d.modelspace().add_text("NOTE: MIN. COVER 900 mm REQUIRED", dxfattribs={"layer": "NOTES"})
  d.saveas(root / "project" / "plan.dxf")
  work = tmp_path / "work"
  out = subprocess.run([sys.executable, os.path.join(HERE, "reqscan.py"), str(root), str(work)], capture_output=True, text=True)
  assert "REQSCAN" in out.stdout, out.stderr
  cands = json.load(open(work / "candidates.json"))
  texts = " || ".join(c["text"] for c in cands)
  assert "Voltage drop shall not exceed 3 percent" in texts and "minimum size 12 AWG" in texts
  assert "MIN. COVER 900 mm REQUIRED" in texts and "Cover shall be at least 30 in" in texts
  assert "99 %" not in texts  # output folder skipped
  assert "General background" not in texts
  vd = next(c for c in cands if "Voltage drop" in c["text"])
  assert vd["clause"] in ("B", "2.1") and vd["doc"].endswith("26_05_13_cables.md")
  docs = {d["doc"]: d for d in json.load(open(work / "doc_index.json"))}
  assert docs["project/specs/26_05_13_cables_SUPERSEDED_revB.md"]["superseded"]
  assert not docs["project/specs/26_05_13_cables.md"]["superseded"]
  assert "26_05_13_cables_SUPERSEDED_revB.md" in json.load(open(work / "superseded.json"))


def test_pipeline_scan_and_decision_coverage(tmp_path, monkeypatch):
  import asyncio
  sys.path.insert(0, os.path.join(HERE, "tests")); sys.path.insert(0, HERE)
  import harness
  from test_pipeline import FakeSession
  monkeypatch.setattr(harness, "WORK", str(tmp_path / "work"))
  root = tmp_path / "task"; (root / "project").mkdir(parents=True); (root / "output").mkdir()
  (root / "project" / "spec.md").write_text("\n".join(f"{i}.1 Item {i} shall not exceed {i} kW." for i in range(1, 21)))
  (root / "output" / "constraint_register.csv").write_text("id,document\nH1,spec\n")
  p = harness.Pipeline(FakeSession(str(root)))
  p.paths = [str(root / "output" / "constraint_register.csv")]
  async def go():
    assert await p.install_file("reqscan.py", harness.REQSCAN)
    note = await p.scan_requirements()
    assert p.candidates == 20 and "20 lines" in note
    gap = await p.register_complete("")
    assert gap and "20 of 20 candidates" in gap
    json.dump({f"C{i:04d}": "H1" for i in range(1, 20)}, open(tmp_path / "work" / "decisions.json", "w"))
    assert await p.register_complete("") is None  # 19/20 decided: above 90%
  asyncio.run(go())


def test_regflood_appends_verbatim_rows_and_skips_superseded(tmp_path):
  import csv, subprocess, sys
  root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
  proj, work = tmp_path / "proj", tmp_path / "work"
  proj.mkdir()
  (proj / "UFC_3-520-01.md").write_text("3.2.1 Voltage drop\nVoltage drop in feeders shall not exceed 3 percent.\n")
  (proj / "Spec_old.md").write_text("SUPERSEDED\n1.1 Drop shall not exceed 5 percent.\n")
  subprocess.run([sys.executable, os.path.join(root, "reqscan.py"), str(proj), str(work)], check=True, capture_output=True)
  reg = tmp_path / "reg.csv"
  reg.write_text("ID,Document,Clause,Requirement,Value\nR1,UFC 3-520-01,9.9,Other limit shall apply,1\n")
  out = subprocess.run([sys.executable, os.path.join(root, "regflood.py"), str(work), str(reg)],
                       check=True, capture_output=True, text=True).stdout
  rows = list(csv.reader(open(reg)))
  assert "REGFLOOD added 1 rows" in out
  assert rows[-1][1:3] == ["UFC 3-520-01", "3.2.1"]
  assert rows[-1][3].endswith("Voltage drop in feeders shall not exceed 3 percent.")
  assert not any("Spec old" in r[1] for r in rows)
  again = subprocess.run([sys.executable, os.path.join(root, "regflood.py"), str(work), str(reg)],
                         check=True, capture_output=True, text=True).stdout
  assert "REGFLOOD added 0 rows" in again  # idempotent


def test_reqscan_joins_wrapped_lines_and_reads_cfr_paragraphs(tmp_path):
  import json, subprocess, sys
  root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
  (tmp_path / "p").mkdir()
  (tmp_path / "p" / "29_CFR_1926_451.md").write_text(
      "# 29 CFR 1926.451 — Scaffolds\n(b) Scaffold platform construction. (1)\nEach platform shall be fully planked.\n"
      "(2) Except as provided in paragraphs\n(b)(2)(i) and (b)(2)(ii) of this section,\neach platform shall\n"
      "be at least 18 inches (46 cm) wide.\n")
  (tmp_path / "p" / "params.csv").write_text("parameter,value,unit,clause\nplatform_min_width_in,18,in,4.2\n")
  subprocess.run([sys.executable, os.path.join(root, "reqscan.py"), str(tmp_path / "p"), str(tmp_path / "w")],
                 check=True, capture_output=True)
  c = {(x["clause"], x["text"]) for x in json.load(open(tmp_path / "w" / "candidates.json"))}
  assert any(cl == "1926.451(b)(2)" and "at least 18 inches" in tx for cl, tx in c)
  assert any(cl == "1926.451(b)(1)" for cl, _ in c)
  assert any(cl == "4.2" and "18" in tx for cl, tx in c)


def test_regflood_fills_an_empty_register(tmp_path):
  import csv, subprocess, sys
  root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
  proj = tmp_path / "proj"
  proj.mkdir()
  (proj / "EM_1110-2-2000.md").write_text("2.4 Cover\nConcrete cover shall be at least 3 inches.\n")
  subprocess.run([sys.executable, os.path.join(root, "reqscan.py"), str(proj), str(tmp_path / "w")], check=True, capture_output=True)
  reg = tmp_path / "reg.csv"
  reg.write_text("ID,Document,Clause,Requirement,Value\n")
  out = subprocess.run([sys.executable, os.path.join(root, "regflood.py"), str(tmp_path / "w"), str(reg)],
                       check=True, capture_output=True, text=True).stdout
  assert "REGFLOOD added 1 rows" in out
  assert list(csv.reader(open(reg)))[-1][2] == "2.4"


def test_flood_scan_runs_in_the_background(tmp_path):
  """3strong mv/heat: the foreground scan outran its 600 s limit and the register got no flood rows."""
  import asyncio
  sys.path.insert(0, os.path.join(os.path.dirname(__file__)))
  import harness
  from test_pipeline import FakeSession
  harness.WORK = str(tmp_path / "work")
  os.makedirs(harness.WORK)
  (tmp_path / "task" / "docs").mkdir(parents=True)
  (tmp_path / "task" / "docs" / "spec.md").write_text(
      "# Spec S-1\n\n3.2 The cable shall not exceed 40 m in length.\n")
  open(os.path.join(harness.WORK, "reqscan.py"), "w").write(harness.REQSCAN)
  p = harness.Pipeline(FakeSession(str(tmp_path)))
  p.paths = [str(tmp_path / "task" / "output" / "register.csv")]
  assert asyncio.run(p.flood_scan()) is False and p.flood_started
  assert asyncio.run(p.flood_ready(60)) and p.flood_scanned
  assert os.path.exists(os.path.join(harness.WORK, "flood", "candidates.json"))


def test_requirements_brief_is_not_empty_while_the_scan_runs_in_the_background(tmp_path):
  """s29a (c5a1e97): every task logged 'requirements brief: 0 lines' because the brief only read the
  background scan's output once a flag said it had finished."""
  import asyncio
  sys.path.insert(0, os.path.join(os.path.dirname(__file__)))
  import harness
  from test_pipeline import FakeSession
  for background in (True, False):
    root = tmp_path / ("bg" if background else "fg")
    harness.WORK = str(root / "work")
    os.makedirs(harness.WORK)
    (root / "task" / "docs").mkdir(parents=True)
    (root / "task" / "docs" / "spec.md").write_text(
        "# Spec S-1\n\n3.2 The cable shall not exceed 40 m in length.\n")
    open(os.path.join(harness.WORK, "reqscan.py"), "w").write(harness.REQSCAN)
    p = harness.Pipeline(FakeSession(str(root)))
    p.paths = [str(root / "task" / "output" / "register.csv")]
    if background:
      asyncio.run(p.flood_scan())
    brief = asyncio.run(p.requirements_brief())
    assert "shall not exceed 40 m" in brief, (background, brief)


def test_scan_with_a_time_budget_returns_what_it_found(tmp_path):
  """sub10a: on folders with 60+ documents the brief's 300 s scan returned nothing; a budget keeps partial results,
  cheap formats first."""
  import reqscan
  (tmp_path / "a_spec.md").write_text("3.2 The cable shall not exceed 40 m in length.\n")
  (tmp_path / "z_big.pdf").write_bytes(b"%PDF-1.4 not really")
  cands, docs, total, skipped = reqscan.scan(str(tmp_path), 600, budget=1e-9)
  assert skipped >= 1 and cands == [] or any("40 m" in c["text"] for c in cands)
  cands, docs, total, skipped = reqscan.scan(str(tmp_path), 600)
  assert skipped == 0 and any("40 m" in c["text"] for c in cands)


def test_budget_skips_huge_pdf(tmp_path, monkeypatch):
  import reqscan
  (tmp_path / "spec.md").write_text("The cable shall not exceed 40 m in length.\n")
  big = tmp_path / "drawings.pdf"
  big.write_bytes(b"%PDF-1.4\n")
  monkeypatch.setattr(reqscan, "BUDGET_MAX_PDF", 3)
  cands, docs, total, skipped = reqscan.scan(str(tmp_path), 600, 60)
  assert skipped == 1
  assert any("40 m" in str(c) for c in cands)


def test_budget_stops_inside_slow_document(tmp_path, monkeypatch):
  import time, reqscan
  (tmp_path / "a.md").write_text("Pressure shall not exceed 150 psi.\n")
  (tmp_path / "b.txt").write_text("slow " * 200)
  real = reqscan.units_of
  def slow(path):
    if path.endswith("b.txt"):
      while True:
        time.sleep(0.05)
        yield ("p1", "nothing")
    yield from real(path)
  monkeypatch.setattr(reqscan, "units_of", slow)
  t = time.monotonic()
  cands, docs, total, skipped = reqscan.scan(str(tmp_path), 600, 1)
  assert time.monotonic() - t < 5
  assert skipped >= 1 and any("150 psi" in c["text"] for c in cands)
