"""Regression for #18's non-urgent early gate and synthetic file comparisons."""
import asyncio
from types import SimpleNamespace
import subprocess
import time

import pytest
import harness
from evidence_repair import Review, bind_explicit
from semantic_memory import SemanticMemory


class Session:
    instruction = ""
    def time_left(self):
        return 16000

    async def log(self, msg):
        pass

    async def exec(self, cmd, timeout):
        if cmd.startswith("python3 -I"):
            return {"output":subprocess.check_output(cmd, shell=True, text=True, timeout=timeout)}
        return {}


def pipeline(monkeypatch, rules):
    for name in ("PLE_MEMORY","PLE_AUTO_MEMORY","PLE_SEMANTIC","PLE_REPAIR"):
        monkeypatch.setenv(name,"1")
    p = harness.Pipeline(Session())
    p.memory.seed([dict(doc="spec.txt",where=f"line{i}",text=t) for i,t in enumerate(rules)],
                  [],len(rules),0)
    return p


def test_early_read_does_not_consume(monkeypatch):
    p = pipeline(monkeypatch,[f"Line {i} must not exceed {i} A." for i in range(1,8)])
    messages = []
    async def resume(note):
        messages.append(note)
        return "checked"
    async def sync():
        pass
    p.sync_archives = sync
    p.last = (SimpleNamespace(messages=["draft"],resume=resume),SimpleNamespace(final_message=""))
    asyncio.run(p.early_gate())
    assert not p.review_feedback.delivered
    for i in range(2):
        asyncio.run(p.resume_in_context("work-look",i,"Review",time.monotonic()+600,raw=True))
    assert len(messages)==2 and messages[0].count("UNVERIFIED")==3
    assert messages[1]=="Review" and p.review_feedback.sent==3


@pytest.mark.parametrize("empty",[True,False])
def test_retry_existing_turn_only(monkeypatch,empty):
    p = pipeline(monkeypatch,["Flow must be at least 3 L/s."])
    notes = []
    async def resume(note):
        notes.append(note)
        if len(notes)==1:
            if empty:
                return ""
            raise TimeoutError()
        return "ok"
    async def sync():
        pass
    p.sync_archives = sync
    p.last=(SimpleNamespace(messages=["draft"],resume=resume),SimpleNamespace(final_message=""))
    for name in ("work-look","work-gate"):
        asyncio.run(p.resume_in_context(name,0,"Review",time.monotonic()+600))
    assert all("Flow must" in n for n in notes)
    assert p.review_feedback.sent==1 and p.review_feedback.attempts==2


RULE = "In results.csv, where id=P1, pressure must not exceed 12 bar."


def test_sandbox_replay(monkeypatch,tmp_path):
    p = pipeline(monkeypatch,[RULE])
    file = tmp_path/"results.csv"
    p.paths = [str(file)]
    bind_explicit(p.memory,p.paths)
    assert len(p.memory.coverage()[1])==1
    for body,state in [("P1,1300,kPa","FAIL"),("P1,12,bar","PASS"),("P1,10,bar","PASS"),
                       ("P1,17,bar","FAIL"),("P1,4,bar\nP1,6,bar","UNKNOWN"),("P1,11,N","UNKNOWN"),
                       ("P2,1,bar","UNKNOWN")]:
        file.write_text("id,pressure,unit\n"+body)
        asyncio.run(p.verify_memory())
        n = p.memory.nodes["bound.src.001"]
        assert n["state"]==state
        if state=="FAIL":
            note,_=p.review_feedback.note(p.memory,p.paths)
            assert "P1" in note and "results.csv" in note and "FAIL" in note
    assert p.review_feedback.fixed==1 and p.review_feedback.regressed==1


def test_skip_ambiguous_scopes(monkeypatch):
    p = pipeline(monkeypatch,[RULE,RULE.replace("12","16"),RULE[:-1]+" unless exempt.",
                             "Use 20 bar when testing."])
    bind_explicit(p.memory,["results.csv"])
    assert not p.memory.coverage()[1]
    assert "unless exempt" not in p.review_feedback.note(p.memory,[])[0]
    p = pipeline(monkeypatch,[RULE])
    bind_explicit(p.memory,["a/results.csv","b/results.csv"])
    assert not p.memory.coverage()[1]


def test_disputed_revision():
    g=SemanticMemory()
    g.seed([dict(doc="Spec Rev A.txt",text=RULE)],
           [dict(doc="Spec Rev A.txt"),dict(doc="Spec Rev B.txt")],1,0)
    bind_explicit(g,["results.csv"])
    assert not g.coverage()[1]
    assert not Review().shortlist(g,[])


def test_preview_separate_from_tool_queries_and_repair(monkeypatch):
    p = pipeline(monkeypatch,[RULE])
    review = p.review_feedback
    assert RULE in review.preview(p.memory, ["results.csv"])
    assert not review.preview(p.memory, ["results.csv"])
    assert p.memory.queries == review.sent == 0
    assert "preview=1" in review.metrics()
    assert review.note(p.memory, ["results.csv"])[1]


def test_unknown_then_resolve(monkeypatch,tmp_path):
    p = pipeline(monkeypatch,[RULE])
    file = tmp_path/"results.csv"
    p.paths = [str(file)]
    bind_explicit(p.memory,p.paths)
    file.write_text("id,pressure,unit\nP2,1300,kPa")
    asyncio.run(p.verify_memory())
    review = p.review_feedback
    row = review.shortlist(p.memory,p.paths)[0]
    assert row["status"] == "UNKNOWN" and row["reason"] == "row"
    assert review.reasons == {"row":1}
    assert "P2" not in review.metrics()
    file.write_text("id,pressure,unit\nP1,11,bar")
    asyncio.run(p.verify_memory())
    assert review.compared == 1 and review.fixed == 0 and not review.reasons


def test_unknown_detail_private(monkeypatch):
    p = pipeline(monkeypatch,[RULE])
    bind_explicit(p.memory,["results.csv"])
    p.memory.nodes["bound.src.001"]["evidence"] = "private arbitrary detail"
    review = p.review_feedback
    review.observe(p.memory)
    assert review.reasons == {"other":1}
    assert "private" not in review.metrics()
