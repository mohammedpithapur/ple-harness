import json
import zipfile

import pytest
import rulecheck


def inputs(tmp_path, body="P,4,A\nQ,5,A", **changes):
  path = tmp_path / "out.csv"
  path.write_text("id,amps,unit\n" + body)
  rule = dict(source="spec 3", revision="A", file=str(path), key="id", column="amps",
              unit="A", unit_column="unit", items=["P","Q"], op=">=", limit=4)
  rule.update(changes)
  return path, rule


def run(path, rule, **kwargs):
  f = path.parent / "rules.json"
  f.write_text(json.dumps([rule]))
  return rulecheck.audit(str(f), [str(path)], **kwargs)


@pytest.mark.parametrize("op,limit,value", [
    (">=", 0, 0), ("<=", 0, 0), (">", -5, -4), ("<", 5, 4),
    ("==", "1e-100", "1e-100"), (">=", "-0.25", "-0.25"), ("<=", "1.2", 1)])
def test_limit_direction(tmp_path,op,limit,value):
  p,r = inputs(tmp_path, f"P,{value},A\nQ,{value},A",op=op,limit=limit)
  before = p.read_bytes()
  report = run(p,r)
  assert report["mutations"] == dict(attempted=3,detected=3,unknown=0)
  row = report["ledger"][0]
  assert row["result"]=="PASS" and row["revision"]=="A"
  assert row["rule_hash"] in report["verified"]
  assert p.read_bytes()==before


def test_archive_private_binding(tmp_path):
  p,r = inputs(tmp_path)
  out = tmp_path/"out.zip"
  r["file"] = str(out)+"::v.tsv"
  with zipfile.ZipFile(out,"w") as z:
    z.writestr("v.tsv",p.read_text().replace(",","\t"))
  before = out.read_bytes()
  data = run(out,r)
  assert data["mutations"]["detected"]==3
  a = data["ledger"][0]
  b = run(out,dict(r,revision="B"))["ledger"][0]
  assert a["binding_hash"]!=b["binding_hash"] and a["file_hash"]==b["file_hash"]
  assert out.read_bytes()==before
  with zipfile.ZipFile(out,"w") as z:
    z.writestr("v.tsv",p.read_text().replace(",","\t").replace("5","3"))
  c = run(out,r)["ledger"][0]
  assert c["binding_hash"]!=a["binding_hash"] and c["result"]=="FAIL"


@pytest.mark.parametrize("case",["silent","exception","other","deadline"])
def test_inconclusive(tmp_path,monkeypatch,case):
  p,r = inputs(tmp_path)
  original = rulecheck.evaluate
  def faulty(rule,paths,*,rows):
    if rows.gi_code is rulecheck._mutate.__code__:
      if case == "exception":
        raise RuntimeError
      if case == "other":
        return 1,2,["[CHECK] unrelated: missing item ID"]
      return 2,2,[]
    return original(rule,paths,rows=rows)
  if case!="deadline":
    monkeypatch.setattr(rulecheck,"evaluate",faulty)
  a = run(p,r,probe_seconds=0 if case=="deadline" else 6)
  assert a["mutations"]["unknown"]==3 and not a["verified"]
  assert a["ledger"][0]["result"]=="UNKNOWN" and "inconclusive" in a["issues"][0]


def test_unsupported_and_missing_unit(tmp_path):
  p,r = inputs(tmp_path)
  del r["unit_column"]
  for rule in [r,dict(r,op="!?"),dict(r,items=["missing"]),dict(r,file="/wrong")]:
    report = run(p,rule)
    assert report["ledger"][0]["result"]=="UNKNOWN"
    assert not report["verified"] and not report["mutations"]["attempted"]
