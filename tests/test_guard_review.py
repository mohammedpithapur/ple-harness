import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
import harness, serve, specialists
from export_guard import Assessment


def sample(passes="a", failures="", blockers=(), readable=True):
    return Assessment(frozenset(passes), frozenset(failures), frozenset(blockers), readable)


def test_compare():
    old = sample()
    assert old.compare(sample("", "a")) == "regressed"
    assert old.compare(sample("")) == "lost_evidence"
    assert old.compare(sample("b", "a")) == "tradeoff"
    assert old.compare(sample("", readable=False)) == "unverified"
    assert old.compare(sample("ab")) == "improved"
    assert old.compare(sample(blockers=["[HARD] invalid output"])) == "regressed"


def test_reproducible_replay(tmp_path, monkeypatch):
    from test_pipeline import FakeSession
    monkeypatch.setattr(harness, "WORK", str(tmp_path))
    p = harness.Pipeline(FakeSession(str(tmp_path)))
    path = tmp_path / "output.txt"
    p.paths = [str(path)]
    p.member_files = p.register_files = lambda: []
    p.log = AsyncMock()
    p.sync_archives = p.verify_memory = AsyncMock()
    p.assess = lambda issues: issues
    for reproducible in [True, False]:
        p.gate = AsyncMock(return_value=sample() if reproducible else sample(""))
        path.write_text("good")
        assert asyncio.run(p.snapshot("verified"))
        path.write_text("bigger but broken")
        p.summary = "latest"
        assert asyncio.run(p.protect_repair((sample(), "prior"), sample("", "a"))) == reproducible
        assert path.read_text() == ("good" if reproducible else "bigger but broken")
        assert p.summary == ("prior" if reproducible else "latest")


def test_specialist_review():
    agent = serve.Agent(SimpleNamespace(specialists=("estimate","bim"),log=AsyncMock()))
    review = agent.crosscheck
    assert not review.challenge(90)
    asyncio.run(agent.run_tool("check_estimate", dict(quantity=4,unit_rate=5,stated_total=12,tolerance=.01)))
    assert review.results["estimate"] == "review"
    asyncio.run(agent.run_tool("skip_crosscheck", dict(domain="bim",reason="missing_inputs")))
    assert review.results["bim"] == "missing_inputs"
    message = review.challenge(480)
    assert "estimate" in message and "check_bim" not in message
    assert not review.challenge(480)
    assert "check_fire" in specialists.Review(["fire"]).challenge(600)
