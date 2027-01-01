import asyncio
from unittest.mock import AsyncMock
import pytest
from test_council import make
from test_auto_replay import cable
import json
import hashlib

@pytest.mark.parametrize("wrong",[False,True])
def test_embedded_basis(tmp_path,monkeypatch,wrong):
    monkeypatch.setenv("PLE_ENGINEERING_EXEC","1")
    p,work,out=make(tmp_path,monkeypatch)
    p.session.instruction="Check electrical cable sizing. Report ampacity."
    p.specialists=["electrical"]
    p.audit_rows=[]
    p.rule_passes=()
    basis=tmp_path/"basis.csv"
    job=cable()
    model=dict(job["model"])
    if wrong: model.update(tabulated_A=160,derating_factor=.6)
    basis.write_text("id,revision,"+",".join(model)+"\nC,A,"+",".join(map(str,model.values())))
    p.source_tables={str(basis):hashlib.sha256(basis.read_bytes()).hexdigest()}
    job["input_table"]=str(basis)
    p.engineering_job_store={"C":job}
    out.write_text("id,available_A,unit\nC,96,A")
    issues=asyncio.run(p.engineering_model_checks())
    assert bool(issues)==wrong
    assert bool(p.rule_passes)!=wrong
    assert p.audit_rows[0]["input_check"]==("MISMATCH" if wrong else "MATCH")


@pytest.mark.parametrize("reason",["product","stale","unbound"])
def test_final_target(tmp_path,monkeypatch,reason):
    p,work,out=make(tmp_path,monkeypatch)
    p.last=object()
    p.summary="old"
    original=out.read_bytes()
    async def gate():
        p.gate_readable=True
        p.trace_ledger=[dict(id="A",source="register",result="STALE" if reason=="stale" else "UNKNOWN")] if reason!="product" else []
        return ["[CHECK] Product table 1 unverified."] if reason=="product" else []
    async def edit(*args,**kw):
        out.write_text("never accept on assertion alone")
        return "edited"
    p.gate=gate
    p.resume_in_context=AsyncMock(side_effect=edit)
    asyncio.run(p.strict_repair())
    assert p.resume_in_context.await_count==1
    assert out.read_bytes()==original and p.summary=="old"


def test_source_queue_reserves_actionable_slots():
    from auto_memory import Inventory
    from requirement_checks import review_gaps
    graph=Inventory("\n".join(f"Case {i} must not exceed 3 A." for i in range(8)))
    graph.seed([],[],0,0)
    graph.conflicts.update(sorted(graph.candidates)[:6])
    note=review_gaps(graph)[0]
    assert "src.007" in note and "src.008" in note and "Case" not in note


@pytest.mark.parametrize("extra,count",[
    ("",1),(" if approved",0),(".\nreport.md must not include \"Complete\"",0)])
def test_reverse_literal(extra,count):
    from auto_memory import Inventory
    graph=Inventory('"Complete" must be included in report.md'+extra+'.')
    graph.seed([],[],0,0)
    graph.bind_literals(["report.md"])
    assert len(graph.coverage()[1])==count
