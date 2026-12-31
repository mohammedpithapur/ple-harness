"""Exercise actual client retry decisions with a fake local relay."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
import httpx
import pytest
import openai
import serve


@pytest.mark.parametrize("hint,local,seconds,expected",[
    ("12",True,300,12),("75",True,300,75),("12",False,300,30),
    ("0",True,300,30),("90",True,80,None)])
def test_retry(monkeypatch,hint,local,seconds,expected):
    headers={"Retry-After":hint}
    if local: headers["X-PLE-Paced"]="1"
    exc=openai.RateLimitError("limited",response=httpx.Response(429,headers=headers,
                request=httpx.Request("POST","https://example.invalid")),body=None)
    agent=SimpleNamespace(session=SimpleNamespace(time_left=lambda:seconds,log=AsyncMock()),
      messages=[],stream=AsyncMock(side_effect=[exc,SimpleNamespace(finish="stop")]),
      record=AsyncMock(),drop_images=AsyncMock(return_value=False))
    sleep=AsyncMock()
    monkeypatch.setattr(serve.rate_limited,"until",0)
    monkeypatch.setattr(serve.rate_limited,"n",0)
    monkeypatch.setattr(serve.random,"uniform",lambda *a:0)
    monkeypatch.setattr(serve.asyncio,"sleep",sleep)
    monkeypatch.setattr(serve,"throttle",AsyncMock())
    if expected is None:
        with pytest.raises(serve.OutOfTime):
            asyncio.run(serve.Agent.complete(agent,reserve=10))
        sleep.assert_not_called()
    else:
        asyncio.run(serve.Agent.complete(agent,reserve=10))
        sleep.assert_awaited_once_with(expected)
