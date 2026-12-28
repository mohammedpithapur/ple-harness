import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import serve
import specialists as sp
import strategy_router as router


@pytest.mark.parametrize("domain,values,key,expected", [
    ("electrical",[80,100,120,.8,2,50,400,3],"protection_margin_A",-4),
    ("electrical",[80,100,120,.8,2,50,400,3],"drop_margin_percentage_points",1),
    ("structural",[6,2,0,0,20],"peak_kNm",9),
    ("structural",[6,0,12,2,20],"peak_kNm",16),
    ("geotechnical",[200,2,120,3,100,20,1,20],"total_mm",16),
    ("hydraulic",[7.853981634,100,100,.02,1,-2,3],"loss_m",21/19.6133),
    ("thermal",[2,4,5,42,100,4],"electric_kWh",1000),
    ("fire",[99,2,100,"maximum"],"interval","indeterminate"),
    ("fire",[100,0,100,"minimum"],"interval","within"),
    ("bim",[[-1,-1,-1],[0,0,0],[3,4,0],[4,5,1],1],"box_distance_m",5),
])
def test_domain_tools(domain,values,key,expected):
    spec = sp.definition(serve.tool,domain)["function"]
    args = dict(zip(spec["parameters"]["required"],values,strict=True))
    session = SimpleNamespace(specialists=(domain,),log=AsyncMock())
    agent = serve.Agent(session)
    assert list(agent.domain_tools) == [spec["name"]]
    result = json.loads(asyncio.run(agent.run_tool(spec["name"],args)))
    assert result[key] == (expected if isinstance(expected,str) else pytest.approx(expected))
    session.log.assert_awaited_once_with(f"specialist: domain={domain} result=computed")
    assert not serve.Agent(session,read_only=True).domain_tools
    assert not serve.Agent(session,only_tools=("bash",)).domain_tools


def test_mixed(monkeypatch):
    brief = "Calculate cooling duty and pump head loss."
    route = router.select(brief)
    monkeypatch.setenv("PLE_SPECIALISTS","1")
    assert set(sp.select(route,brief))=={"hydraulic","thermal"}
    monkeypatch.setenv("PLE_SPECIALIST_THERMAL","0")
    assert sp.select(route,brief)==("hydraulic",)
    assert sp.select(router.Route(),"unknown")==()
    monkeypatch.setenv("PLE_SPECIALISTS","0")
    assert sp.select(route,brief)==()


@pytest.mark.parametrize("x",[0,-1,False,float("nan"),float("inf"),"2"])
def test_invalid(x):
    with pytest.raises(ValueError):
        sp.run("thermal",dict(mass_kg_s=1,cp_kJ_kg_K=4,abs_delta_K=2,capacity_kW=10,hours=1,COP=x))
