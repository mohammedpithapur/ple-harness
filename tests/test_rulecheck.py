"""Synthetic mutation tests of the delivered-table verifier."""
import asyncio
import json
import zipfile
from unittest.mock import AsyncMock

import pytest
from test_package_review import pipeline, harness
import rulecheck


def sample(path):
  return dict(source="section 7", file=str(path), key="item", column="v",
              unit="ft/s", unit_column="units", items=["P1", "P2"], op=">=", limit="4")


@pytest.mark.parametrize("rows,reason", [
    ("P1,4,ft/s\nP2,4.1,ft/s", None),
    ("P1,4,ft/s", "missing"),
    ("P1,4,ft/s\nP2,5,ft/s\nP2,4,ft/s", "duplicate"),
    ("P1,4,ft/s\nP2,3.9999999999999999999,ft/s", "[HARD]"),
    ("P1,4,ft/s\nP2,5,m/s", "Verify units"),
    ("P1,4,ft/s\nP2,NaN,ft/s", "unreadable"),
    ("P1,4,ft/s\nP2,,ft/s", "unreadable"),
    ("P1,4,ft/s\nP2,4.0 ft/s,ft/s", "unreadable"),
])
def test_mutations(tmp_path, rows, reason):
  path = tmp_path / "a.csv"
  path.write_text("item,v,units\n" + rows)
  checked, expected, findings = rulecheck.evaluate(sample(path), [str(path)])
  assert expected == 2
  if reason:
    assert len(findings) == 1 and reason in findings[0] and "P2" in findings[0]
  else:
    assert checked == 2 and findings == []


def test_wrong_column_and_undeclared_files(tmp_path):
  path = tmp_path / "a.csv"
  path.write_text("item,other,units\nP1,99,ft/s\nP2,99,ft/s")
  with pytest.raises(ValueError, match="not in list"):
    rulecheck.evaluate(sample(path), [str(path)])
  with pytest.raises(ValueError, match="declared"):
    rulecheck.evaluate(sample(path), [])


def test_shared_threshold_and_exact_coverage(tmp_path):
  path = tmp_path / "a.tsv"
  ids = [str(i) for i in range(31)]
  path.write_text("item\tv\tunits\n" + "".join(f"{i}\t−.5\tft/s\n" for i in ids))
  rule = dict(sample(path), items=ids, limit="-5e-1", op=">")
  checked, expected, problems = rulecheck.evaluate(rule, [str(path)])
  assert checked == expected == len(problems) == 31
  assert not rulecheck.evaluate(dict(rule, op=">="), [str(path)])[2]


def test_actual_gate_with_archive(tmp_path, monkeypatch):
  p = pipeline(tmp_path, monkeypatch)
  out = tmp_path / "out"
  out.mkdir()
  z = out / "out.zip"
  p.paths = [str(z)]
  p.includes = {str(z): ["data.csv"]}
  scratch = tmp_path / "scratch"
  scratch.mkdir()
  rule = sample(str(z) + "::data.csv")
  (scratch / "rules.json").write_text(json.dumps([rule]))
  def write(value):
    with zipfile.ZipFile(z, "w") as f:
      f.writestr("data.csv", f"item,v,units\nP1,4,ft/s\nP2,{value},ft/s")
  write(3)
  before = z.read_bytes()
  monkeypatch.setenv("PLE_EXEC_RULES", "0")
  assert asyncio.run(p.executable_rules()) == []
  monkeypatch.setenv("PLE_EXEC_RULES", "1")
  assert any("P2" in x and "observed 3" in x for x in asyncio.run(p.gate()))
  assert before == z.read_bytes()
  write(4)
  assert asyncio.run(p.executable_rules()) == []
  assert '"checked": 2' in p.log.await_args.args[0]


def test_builder_receives_rule_schema(tmp_path, monkeypatch):
  p = pipeline(tmp_path, monkeypatch)
  for k in ["PLE_EXEC_RULES", "PLE_PLAINSTART"]:
    monkeypatch.setenv(k, "1")
  monkeypatch.setenv("PLE_REGFLOOD", "0")
  p.phase = AsyncMock(return_value="draft")
  p.gate = AsyncMock(return_value=[])
  p.final = AsyncMock(return_value="final")
  p.sync_archives = AsyncMock()
  asyncio.run(p.run_thin())
  assert str(tmp_path / "scratch/rules.json") in p.phase.await_args.args[2]
