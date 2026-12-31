"""Local case identity, recomputation and delivered-value replay."""
import asyncio
import json
import time
import pytest

import engineering_jobs as jobs
from test_package_review import pipeline


def cable(case="C"):
    return dict(id=case,domain="electrical",source="Schedule row "+case,revision="A",
                model=dict(load_A=80,protection_A=90,tabulated_A=120,derating_factor=.8,
                           drop_mV_per_A_m=2,one_way_m=50,nominal_V=400,limit_pct=3))


def audit(files,*models):
    return jobs.audit_jobs(list(models),list(map(str,files)),["electrical"],time.monotonic()+5)


def test_reopen_correct_and_reopen_again(tmp_path,monkeypatch):
    monkeypatch.setenv("PLE_ENGINEERING_EXEC","1")
    p=pipeline(tmp_path,monkeypatch)
    p.session.instruction="Check cable sizing"
    p.specialists=["electrical"]
    p.rule_passes=(); p.audit_rows=[]; p.gate_readable=True
    f=tmp_path/"report.csv"
    p.paths=[str(f)]
    p.engineering_job_store={"C":cable()}
    f.write_text("id,available_A,unit\nC,91,A\nX,96,A\n")
    def replay():
        return asyncio.run(p.engineering_model_checks())
    assert any(msg.startswith("[HARD]") for msg in replay())
    assert p.audit_rows[-1]["result"]=="FAIL"
    # Correct only the intended output row, leave the accidental matching value alone.
    f.write_text(f.read_text().replace("C,91","C,96"))
    before=f.read_bytes()
    assert replay()==[] and p.audit_rows[-1]["result"]=="PASS" and p.audit_rows[-1]["inferred"]
    assert f.read_bytes()==before
    f.write_text(f.read_text().replace("C,96","C,92"))
    assert any(msg.startswith("[HARD]") for msg in replay())


@pytest.mark.parametrize("content",[
    "id,available_A,unit\nC,96,mA",
    "id,available_A,unit\nC,96,A\nC,96,A",
    "id,available_A,unit\nX,96,A",
    "id,available_A,unit,revision\nC,96,A,B",
    "id,value,unit\nC,96,A",
    "id,available_A,unit\nC,nan,A",
    "id,available_A,unit,domain\nC,96,A,thermal",
    "id,job_id,available_A,unit\nC,X,96,A",
])
def test_ambiguous_or_unverifiable(tmp_path,content):
    f=tmp_path/"r.csv"; f.write_text(content)
    r=audit([f],cable())
    assert r["unknown"]==1 and not r["verified"] and r["missing"]==["electrical"]
    assert not r["unexecuted"]


def test_ambiguous_files_and_explicit_precedence(tmp_path):
    files=[tmp_path/name for name in ["a.csv","b.csv"]]
    for f in files: f.write_text("id,available_A,unit\nC,96,A")
    assert audit(files,cable())["unknown"]==1
    j=cable()
    j["bindings"]=[dict(file=str(files[0]),result="/available_A",unit="A",atol=0,rtol=.0001,
                        key="id",item="X",column="available_A",unit_column="unit")]
    r=audit([files[0]],j)
    assert r["auto_mapped"]==0 and r["unknown"]==1


def test_domain_execution_and_partial_failure(tmp_path):
    f=tmp_path/"r.tsv"
    f.write_text("id\tmetric\tvalue\tunit\nC\t/available_A\t96\tA\nD\tavailable_A\t95\tA")
    assert audit([f])["unexecuted"]==["electrical"]
    r=audit([f],cable(),cable("D"))
    assert r["auto_mapped"]==2 and r["failed"]==1 and r["replayed"]==1
    assert r["missing"]==["electrical"] and not r["replayed_domains"]


@pytest.mark.parametrize("data",[
    {"C":{"available_A":96,"unit":"A"}},
    {"job_id":"C","available_A":96,"available_A_unit":"A","drop_V":8,"drop_V_unit":"V"},
    {"id":"C","metric":"available_A","value":96,"unit":"A"},
])
def test_json_mapping(tmp_path,data):
    f=tmp_path/"x.json"; f.write_text(json.dumps(data))
    r=audit([f],cable())
    assert r["auto_mapped"]==1 and r["replayed"]==1 and not r["missing"]


def test_nested_pointer_and_revision(tmp_path):
    from test_engineering_execution import beam
    f=tmp_path/"beam.csv"
    j=dict(id="F1",domain="structural",source="Spec",revision="B",model=beam())
    f.write_text("id,revision,metric,value,unit\nF1,B,/nodes/B/uy_m,-0.0013333333333,m")
    r=jobs.audit_jobs([j],[str(f)],["structural"],time.monotonic()+5)
    assert r["replayed_domains"]==["structural"] and r["auto_mapped"]==1
    f.write_text(f.read_text().replace("/nodes/B/", "/nodes/X/"))
    r=jobs.audit_jobs([j],[str(f)],["structural"],time.monotonic()+5)
    assert r["unknown"]==1 and r["missing"]==["structural"]


def test_conflicting_unit_and_timeout(tmp_path):
    f=tmp_path/"x.json"
    f.write_text('{"id":"C","available_A":96,"available_A_unit":"A","unit":"mA"}')
    assert audit([f],cable())["unknown"]==1
    r=jobs.audit_jobs([cable()],[str(f)],["electrical"],time.monotonic()-1)
    assert r["unknown"]==1 and r["unexecuted"]==["electrical"]
