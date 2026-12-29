import asyncio
import json
from unittest.mock import AsyncMock
import assurance
import harness
import rulecheck
from export_guard import Assessment
from test_evidence_repair import pipeline
from test_rulecheck import sample


def setup_review(monkeypatch, count=0):
    monkeypatch.setenv("PLE_ENFORCE","1")
    monkeypatch.setenv("PLE_ASSURANCE","1")
    p = pipeline(monkeypatch, [f"Line {i} must not exceed {i} A." for i in range(1,count+1)])
    p.paths = ["export.csv"]
    p.task = lambda: "check"
    p.last = object()
    p.gate = AsyncMock(return_value=[])
    p.sync_archives = AsyncMock()
    p.resume_in_context = AsyncMock(return_value="updated")
    return p


def test_window():
    assert assurance.reserve(21600,21600)==5400
    assert assurance.review_window(500,2)==0
    assert assurance.review_window(9000,1)==1800
    assert assurance.findings("UNKNOWN") is None
    assert assurance.findings('[{"issue":"guess"}]') is None
    assert assurance.findings('[]') == []


def test_spare_sources(monkeypatch):
    p = setup_review(monkeypatch, 23)
    groups = assurance.unverified(p.memory)
    assert len(groups)==3
    assert len({k for batch in groups for k,_ in batch})==23


def test_review(monkeypatch):
    p = setup_review(monkeypatch)
    original = p.last
    async def phase(*args, **kwargs):
        assert kwargs["read_only"]
        p.last = None
        return json.dumps([dict(issue="excess", where="A2", source="spec clause 3", evidence="4 > 3", fix="reduce")])
    p.phase = phase
    asyncio.run(p.independent_reviews())
    assert p.last is original and p.summary=="updated"
    p.resume_in_context.assert_awaited_once()
    assert p.gate.await_count==2


def test_deadline(monkeypatch):
    p = setup_review(monkeypatch)
    p.left = lambda: 120
    p.phase = AsyncMock()
    asyncio.run(p.independent_reviews())
    p.phase.assert_not_awaited()
    p._gate_checks = AsyncMock()
    assert "Incomplete" in asyncio.run(harness.Pipeline.gate(p))[0]
    assert not p.gate_readable


def test_empty_register(monkeypatch):
    p = setup_review(monkeypatch)
    p.registrars = asyncio.sleep(0, result=[])
    asyncio.run(p.register_pass())
    p.resume_in_context.assert_awaited_once()
    assert p.summary=="updated"


def test_rule_loss(tmp_path):
    table = tmp_path/"a.csv"
    table.write_text("item,v,units\nP1,4,ft/s\nP2,5,ft/s")
    rules = tmp_path/"rules.json"
    rules.write_text(json.dumps([sample(table)]))
    def read():
        return frozenset(rulecheck.audit(str(rules), [str(table)])["verified"])
    before = Assessment(read(),frozenset(),frozenset(),True)
    assert len(before.passes)==1
    table.write_text("item,v,units\nP1,4,ft/s\nP2,5,m/s")
    after = Assessment(read(),frozenset(),frozenset(),True)
    assert before.compare(after)=="lost_evidence"
    assert after.compare(Assessment(read(),frozenset(),frozenset(),True,frozenset({"warning"})))=="review"
