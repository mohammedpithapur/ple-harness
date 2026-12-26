"""Regression tests on invented files. No model, task dataset, or credentials."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile
from unittest.mock import AsyncMock

import pytest

os.environ.setdefault("MODEL_NAME", "claude-opus-5-5")
import harness
import shapecheck


class Local:
  def __init__(self, root):
    self.workdir = str(root)
    self.instruction = "Write `output/submission.zip` containing `result.json` and `summary.md`."

  def time_left(self):
    return 10000

  async def exec(self, command, timeout_sec):
    run = subprocess.run(["bash", "-c", command], capture_output=True, text=True,
                         cwd=self.workdir, timeout=timeout_sec, check=True)
    return {"output": run.stdout}


def pipeline(tmp_path, monkeypatch):
  monkeypatch.setenv("PLE_PACKAGE_CHECK", "1")
  monkeypatch.setenv("PLE_SHAPE", "1")
  monkeypatch.setattr(harness, "WORK", str(tmp_path / "scratch"))
  p = harness.Pipeline(Local(tmp_path))
  p.log = AsyncMock()
  return p


def test_relative_archive_keeps_member_specs(tmp_path, monkeypatch):
  p = pipeline(tmp_path, monkeypatch)
  monkeypatch.setenv("PLE_PLAINSTART", "1")
  monkeypatch.setenv("PLE_REGFLOOD", "0")
  p.session.instruction += " At least 100 words."
  p.phase = AsyncMock(return_value="draft")
  p.gate = AsyncMock(return_value=[])
  p.final = AsyncMock(return_value="final")
  p.sync_archives = AsyncMock()
  assert asyncio.run(p.run_thin()) == "final"
  path = str(tmp_path / "output/submission.zip")
  assert p.paths == [path]
  assert p.includes[path] == ["result.json", "summary.md"]
  assert p.specs[path + "!summary.md"]["min_words"] == 100


def test_check_final_zip_despite_good_loose_draft(tmp_path, monkeypatch):
  p = pipeline(tmp_path, monkeypatch)
  out = tmp_path / "output"
  out.mkdir()
  (tmp_path / "result.template.json").write_text('{"basis":"A"}')
  (out / "result.json").write_text('{"basis":"A"}')
  package = out / "submission.zip"
  p.paths = [str(package)]
  with zipfile.ZipFile(package, "w") as z:
    z.writestr("result.json", '{"basis":{}}')
  before = package.read_bytes()
  monkeypatch.setenv("PLE_PACKAGE_CHECK", "0")
  assert not asyncio.run(p.shapes())
  monkeypatch.setenv("PLE_PACKAGE_CHECK", "1")
  problems = asyncio.run(p.shapes())
  assert len(problems) == 1 and "submission.zip!result.json" in problems[0] and "basis" in problems[0]
  assert package.read_bytes() == before
  with zipfile.ZipFile(out / "draft.zip", "w") as z:
    z.writestr("result.json", "not json")
  with zipfile.ZipFile(package, "w") as z:
    z.writestr("result.json", '{"basis":"B"}')
  assert not asyncio.run(p.shapes())
  (out / "result.json").write_text('{"basis":{}}')
  assert not asyncio.run(p.shapes())  # unrequested stale draft
  p.paths.append(str(out / "result.json"))
  assert len(asyncio.run(p.shapes())) == 1


def test_archive_path_is_never_extracted(tmp_path, capsys):
  out = tmp_path / "output"
  out.mkdir()
  (tmp_path / "result.schema.json").write_text('{"type":"object","required":["status"]}')
  package = out / "entry.zip"
  with zipfile.ZipFile(package, "w") as z:
    z.writestr("../result.json", "{}")
  shapecheck.run(str(out), [str(package)])
  assert "status" in capsys.readouterr().out
  assert not (tmp_path / "result.json").exists()


@pytest.mark.parametrize("member,body,expected", [
    ("calc.json", "{oops", "[FORMAT]"),
    ("form.xlsx", "broken", "[FORMAT]"),
    ("notes.pdf", "broken", "[FORMAT]"),
    ("memo.md", "", "[MISSING]"),
    ("calc.json", '{"count":42}', None),
])
def test_unreadable_member_without_template(tmp_path, member, body, expected):
  path = str(tmp_path / "GATE.zip")
  with zipfile.ZipFile(path, "w") as z:
    z.writestr(member, body)
  proc = subprocess.run([sys.executable, "-", json.dumps([path]), json.dumps({path: [member]}),
                         "{}", "check-members"], input=harness.GATE, capture_output=True,
                        text=True, check=True)
  issues = json.loads(proc.stdout.removeprefix("GATE"))
  if expected:
    assert any(x.startswith(expected) and member in x for x in issues)
  else:
    assert not issues


def test_rule_review_reuses_one_existing_pass(tmp_path, monkeypatch):
  p = pipeline(tmp_path, monkeypatch)
  p.resume_in_context = AsyncMock(return_value="ok")
  async def run():
    p.registrars = asyncio.create_task(asyncio.sleep(0, result=[("rows.csv", 12)]))
    await p.register_pass()
  for state in ("0", "1"):
    monkeypatch.setenv("PLE_RULE_REVIEW", state)
    p.resume_in_context.reset_mock()
    asyncio.run(run())
    p.resume_in_context.assert_awaited_once()
    text = p.resume_in_context.await_args.args[2]
    assert "rows.csv (12 rows)" in text
    assert (harness.RULE_REVIEW in text) == (state == "1")
    assert (harness.REGISTRAR_COMPARE in text) == (state == "0")


def test_dev_entry_replaces_instead_of_shadowing(tmp_path):
  src, dest = tmp_path / "source", tmp_path / "dest"
  (src / "dev").mkdir(parents=True)
  for name in ["submission.yaml", "dev/make_dev_entry.sh"]:
    shutil.copy(Path(__file__).resolve().parents[1] / name, src / name)
  for args in [["init", "-q"], ["add", "."], ["-c", "user.name=test", "-c", "user.email=test@local",
                                           "commit", "-qm", "sample"]]:
    subprocess.run(["git", *args], cwd=src, check=True)
  env = dict(os.environ, EXTRA_ENV="PLE_REGISTRAR=0 PLE_READERS=0 PLE_RULE_REVIEW=1")
  subprocess.run(["bash", "dev/make_dev_entry.sh", str(dest), "test", "pipeline", "3600"],
                 cwd=src, env=env, check=True)
  text = (dest / "submission.yaml").read_text()
  for k, v in [("PLE_REGISTRAR","0"), ("PLE_READERS","0"), ("PLE_RULE_REVIEW","1"), ("PLE_BUDGET_SEC","3600")]:
    assert text.count(f"  {k}:") == 1 and f'  {k}: "{v}"' in text


def test_urgent_first_even_after_empty_reply(monkeypatch):
  problems = ["[CHECK] verify calculation"] * 20 + ["[FORMAT] broken workbook"]
  monkeypatch.setenv("PLE_PACKAGE_CHECK", "1")
  for last in ("", None):
    assert "broken workbook" in harness.thin_gate_message(problems, last, "")


def test_reserve_is_only_for_long_packages(tmp_path, monkeypatch):
  p = pipeline(tmp_path, monkeypatch)
  p.paths = ["output/file.zip"]
  monkeypatch.setenv("PLE_LOOKAGAIN", "1")
  monkeypatch.setenv("PLE_REVIEW_RESERVE", "1")
  p.total = 3600
  assert p.review_reserve() == 0
  p.total = 16800
  assert p.review_reserve() == 1500
  p.paths = ["output/memo.docx"]
  assert p.review_reserve() == 0


def test_review_checks_missing_items_independently(tmp_path, monkeypatch):
  p = pipeline(tmp_path, monkeypatch)
  p.paths = ["output/file.zip"]
  p.resume_in_context = AsyncMock(return_value="ok")
  monkeypatch.setenv("PLE_RULE_REVIEW", "1")
  asyncio.run(p.look_again())
  assert "omit one expected item" in p.resume_in_context.await_args_list[0].args[2]


def test_citation_split_preserves_existing_ids_and_excel_references():
  import io
  import openpyxl
  import citefix
  rows = [["id","document","clause","requirement","qty","result"],
          ["R1","S1; S2","1; 2","first",7,"=E2*2"],
          ["R1b","S3","3","second",19,"=E3*2"]]
  fixed, count = citefix.fix_rows(rows)
  assert count == 1 and len(set(r[0] for r in fixed[1:])) == 3
  assert citefix.fix_rows(fixed)[1] == 0
  wb = openpyxl.Workbook()
  wb.active.title = "Register"
  for row in rows:
    wb.active.append(row)
  buf = io.BytesIO()
  wb.save(buf)
  assert citefix.fix_bytes("register.xlsx", buf.getvalue()) is None
