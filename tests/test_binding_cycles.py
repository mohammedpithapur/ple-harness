"""Regression tests for multi-pass review and scoped table verification."""
import asyncio
import time
from types import SimpleNamespace
import zipfile

import pytest

from evidence_repair import binding_hint, bind_table_rules
from test_evidence_repair import pipeline


def test_multiple_rounds(monkeypatch, tmp_path):
    monkeypatch.setenv("PLE_ENFORCE","1")
    p = pipeline(monkeypatch,[f"Branch {i} must carry at least 50 A." for i in range(30)])
    p.paths = [str(tmp_path/"duty.csv")]
    messages = []
    async def resume(note):
        messages.append(note)
        return "reviewed"
    async def sync():
        pass
    p.sync_archives = sync
    p.last = SimpleNamespace(messages=["draft"],resume=resume),SimpleNamespace(final_message="")
    r=p.review_feedback
    for i in range(6):
        assert r.has_work(p.memory,p.paths)
        asyncio.run(p.resume_in_context("work-look",i,"Review",time.monotonic()+600,raw=True))
        assert r.sent == len(r.delivered) == (i+1)*3
    assert not r.has_work(p.memory,p.paths)
    assert not r.note(p.memory,p.paths)[0]
    assert all(m.count("UNVERIFIED")==3 for m in messages)


def test_follow_changed_state_only(monkeypatch,tmp_path):
    monkeypatch.setenv("PLE_ENFORCE","1")
    p=pipeline(monkeypatch,["Each row in loads.csv must have current at most 50 A."])
    dest=tmp_path/"loads.csv"
    p.paths=[str(dest)]
    bind_table_rules(p.memory,p.paths)
    r=p.review_feedback
    for value,should_send in [("?",True),("?",False),("51",True),("53",False),("50",False)]:
        dest.write_text(f"current,unit\n{value},A\n")
        asyncio.run(p.verify_memory())
        msg,keys=r.note(p.memory,p.paths)
        assert bool(msg)==should_send
        r.delivered.update(keys)
        r.sent+=len(keys)
    assert r.fixed==1


def test_unspecified_output_advisory(monkeypatch,tmp_path):
    text="Current must not exceed 50 A for any circuit."
    assert binding_hint(text)["scope"]=="circuit"
    p=pipeline(monkeypatch,[text])
    p.paths=[str(tmp_path/"loads.csv")]
    bind_table_rules(p.memory,p.paths)
    assert not p.memory.coverage()[1]
    assert p.review_feedback.shortlist(p.memory,p.paths)[0]["proposal_only"]["target"]=="50"


@pytest.mark.parametrize("header,row,state",[
    ("Circuit,Load Current [A]","A,50","PASS"),
    ("Circuit,Load Current (mA)","A,51000","FAIL"),
    ("Circuit,LOAD_CURRENT,Unit","A,51,A","FAIL"),
    ("Circuit,Load Current (mA),Unit","A,5,A","UNKNOWN"),
    ("Circuit,Load Current (MA)","A,1","FAIL"),
    ("Circuit,Load Current (mA),Load_Current","A,50,60","UNKNOWN"),
    ("Circuit,Load Current","A,50","UNKNOWN"),
    ("Other,Load Current (A)","A,50","UNKNOWN"),
    ("Circuit,Load Current (A)",",50","UNKNOWN"),
])
def test_actual_packed_member_with_alternative(monkeypatch,tmp_path,header,row,state):
    monkeypatch.setenv("PLE_ENFORCE","1")
    p=pipeline(monkeypatch,["In loads.csv, load current must not exceed 50 A for any circuit."])
    zipped = tmp_path/"report.zip"
    p.paths=[str(tmp_path/"alternate"/"report.zip"),str(zipped)]
    with zipfile.ZipFile(zipped,"w") as z:
        z.writestr("loads.csv",header+"\n"+row+"\n")
    asyncio.run(p.verify_memory())
    assert p.memory.nodes["export.src.001"]["state"]==state


def test_missing_alias_does_not_cross_bind(monkeypatch,tmp_path):
    monkeypatch.setenv("PLE_ENFORCE","1")
    p=pipeline(monkeypatch,["In required.zip::loads.csv, current must not exceed 50 A for every row."])
    zipped = tmp_path/"other.zip"
    p.paths=[str(tmp_path/"required.zip"),str(zipped)]
    with zipfile.ZipFile(zipped,"w") as z:
        z.writestr("loads.csv","current,unit\n1,A\n")
    asyncio.run(p.verify_memory())
    assert not p.memory.coverage()[1]
