import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
import time
import json
import harness


def pipeline():
    p = harness.Pipeline.__new__(harness.Pipeline)
    p.paths = ['/pkg.zip']
    p.session = SimpleNamespace(instruction='Size the beams.')
    p.total = 16800
    p.end = time.monotonic()+12000
    p.log = AsyncMock()
    p.missing = AsyncMock(return_value=[])
    p.last = ('builder',None)
    return p


def test_challenge():
    p = pipeline()
    async def phase(name, system, user, deadline, read_only):
        assert read_only and 'Size the beams' in user and 'assumptions' in user
        assert 590 < deadline-time.monotonic() <= 600
        p.last = ('reviewer',None)
        return json.dumps([dict(issue='bad',where='a',source='s',evidence='1 vs 2',fix='b')]*6)
    p.phase = phase
    msg = asyncio.run(p.challenge())
    assert msg.count('1 vs 2')==4 and p.last[0]=='builder'


def test_abstain():
    p = pipeline()
    p.phase = AsyncMock(return_value='[{"issue":"guess"}]')
    assert not asyncio.run(p.challenge())
    p.phase = AsyncMock(side_effect=ValueError())
    assert not asyncio.run(p.challenge())
    p.phase.assert_awaited_once()
    assert p.last[0]=='builder'
    p.missing = AsyncMock(return_value=p.paths)
    p.phase = AsyncMock()
    assert not asyncio.run(p.challenge())
    p.end = time.monotonic()+600
    p.missing = AsyncMock(return_value=[])
    assert not asyncio.run(p.challenge())
    p.phase.assert_not_called()


def test_integrated_review(monkeypatch):
    p = pipeline()
    monkeypatch.setenv('PLE_COMBINED_REVIEW','1')
    monkeypatch.setenv('PLE_RULE_REVIEW','1')
    p.is_package = lambda: True
    p.challenge = AsyncMock(return_value='Independent evidence')
    p.resume_in_context = AsyncMock(return_value='fixed')
    asyncio.run(p.look_again())
    first = p.resume_in_context.await_args_list[0].args[2]
    assert 'Independent evidence' in first and 'expected item IDs' in first
