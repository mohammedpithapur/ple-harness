import asyncio
from unittest.mock import AsyncMock
from types import SimpleNamespace
from semantic_memory import SemanticMemory
from retrieval import Retrieval
import harness


def sample():
    graph = SemanticMemory()
    graph.seed([dict(doc="brief.txt",text="Pressure shall not exceed 3 bar."),
                dict(doc="other.txt",text="The voltage is 10 V.")],[],2,0)
    return graph


def test_recall_independent():
    g = sample()
    r = Retrieval()
    note = r.context(g,("electrical",),"build")
    assert "10 V" in note and "3 bar" in note and r.rows == 2
    assert not r.context(g,("electrical",),"review")
    assert g.queries==0 and r.queries>0
    g.recall("pressure")
    assert g.queries==1


def test_conflicts():
    g = sample()
    g.conflicts.add("src.001")
    assert "3 bar" not in Retrieval().context(g,("hydraulic",),"build")


def test_pipeline(monkeypatch):
    p = harness.Pipeline.__new__(harness.Pipeline)
    p.memory = sample()
    p.log = AsyncMock()
    monkeypatch.setenv("PLE_RETRIEVE","0")
    assert not asyncio.run(p.retrieve_context("build"))
    monkeypatch.setenv("PLE_RETRIEVE","1")
    assert "3 bar" in asyncio.run(p.retrieve_context("build"))
    assert "bar" not in str(p.log.await_args)
    assert "manual=0" in str(p.log.await_args)


def test_open_change():
    g = sample()
    r = Retrieval()
    g.nodes["src.001"].update(state="FAIL",evidence="observed 4 bar")
    assert "observed 4 bar" in r.context(g,(),"review")
    g.nodes["src.001"].update(evidence="observed 5 bar")
    assert "observed 5 bar" in r.context(g,(),"review")


def test_extra_pass(monkeypatch):
    import time
    p = harness.Pipeline.__new__(harness.Pipeline)
    p.total,p.end,p.paths,p.summary=18000,time.monotonic()+12000,["/out/data.zip"],"built"
    p.log=AsyncMock()
    p.resume_in_context=AsyncMock(return_value="ok")
    p.memory=SimpleNamespace(pending=lambda:[{"check":{"file":"a"}}])
    monkeypatch.setenv("PLE_RETRIEVE","1")
    asyncio.run(p.look_again())
    assert p.resume_in_context.await_count==3
    p.memory.pending=lambda:[]
    p.resume_in_context.reset_mock()
    asyncio.run(p.look_again())
    assert p.resume_in_context.await_count==2
