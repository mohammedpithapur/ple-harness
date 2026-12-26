"""Offline request scheduling checks, including concurrent readers."""
import asyncio
from email.utils import formatdate
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import openai
import pytest

os.environ.setdefault("MODEL_NAME", "claude-opus-5-5")
import serve


@pytest.fixture(autouse=True)
def clean(monkeypatch):
  monkeypatch.setattr(serve, "MIN_INTERVAL", 0)
  monkeypatch.setattr(serve, "_last_call", [0.0])
  monkeypatch.setattr(serve.rate_limited, "until", 0)
  monkeypatch.setattr(serve.rate_limited, "n", 0)


def limited(value):
  resp = httpx.Response(429, headers={"Retry-After": value}, request=httpx.Request("POST", "https://example.org"))
  return openai.RateLimitError("busy", response=resp, body=None)


def test_concurrent_callers_get_distinct_slots(monkeypatch):
  monkeypatch.setattr(serve, "MIN_INTERVAL", .02)
  async def caller():
    await serve.throttle()
    return serve._last_call[0]
  async def burst():
    return await asyncio.gather(*(caller() for _ in range(4)))
  starts = sorted(asyncio.run(burst()))
  assert all(b - a >= .01999 for a, b in zip(starts, starts[1:]))


def test_header_formats(monkeypatch):
  monkeypatch.setattr(serve.time, "time", lambda: 1_700_000_000)
  assert serve.retry_after(limited("90")) == 90
  assert serve.retry_after(limited(formatdate(1_700_000_120, usegmt=True))) == 120
  assert serve.retry_after(limited("garbage")) == 0


@pytest.mark.parametrize("header", ["180", ""])
def test_no_short_retry_near_deadline(monkeypatch, header):
  session = SimpleNamespace(time_left=lambda: 25, log=AsyncMock())
  agent = serve.Agent(session)
  agent.stream = AsyncMock(side_effect=limited(header))
  sleep = AsyncMock()
  monkeypatch.setattr(serve.asyncio, "sleep", sleep)
  with pytest.raises(serve.OutOfTime):
    asyncio.run(agent.complete(reserve=10))
  sleep.assert_not_awaited()
  agent.stream.assert_awaited_once()
  if header:
    assert serve.rate_limited.until >= time.monotonic() + 175


def test_header_sets_floor_for_next_retry(monkeypatch):
  clock = SimpleNamespace(now=400.)
  monkeypatch.setattr(serve, "time", SimpleNamespace(monotonic=lambda: clock.now))
  async def advance(seconds):
    clock.now += seconds
  monkeypatch.setattr(serve.asyncio, "sleep", advance)
  session = SimpleNamespace(time_left=lambda: 1000 - clock.now, log=AsyncMock())
  agent = serve.Agent(session)
  agent.record = AsyncMock()
  agent.stream = AsyncMock(side_effect=[limited("120"), SimpleNamespace(finish="stop")])
  asyncio.run(agent.complete(reserve=5))
  assert 520 <= clock.now <= 523.01
  assert agent.stream.await_count == 2


def test_compaction_does_not_skip_cooldown():
  serve.rate_limited.until = time.monotonic() + 150
  session = SimpleNamespace(time_left=lambda: 220, log=AsyncMock())
  agent = serve.Agent(session)
  agent.messages = [{"role": "assistant", "content": "old"} for _ in range(18)]
  agent.stream = AsyncMock()
  assert not asyncio.run(agent.compact())
  agent.stream.assert_not_awaited()
