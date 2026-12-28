"""No remote model, benchmark material or credentials."""
import asyncio
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest

import controller
import harness
from semantic_memory import SemanticMemory

def make(*texts):
    g = SemanticMemory()
    g.seed([dict(doc="project",text=t) for t in texts],[],len(texts),0)
    c = controller.Controller(g,["/out/q.csv"],("thermal","electrical","hydraulic"))
    c.packet()
    return c

def option(capital):
    args = dict(capital=capital,annual_cost=20,real_rate=0,years=10)
    return dict(src="src.001",file="/out/q.csv",rationale="recompute cost",basis="constant",
                domain="life_cycle",inputs=args,refs={k:"src.001" for k in args})

def test_advisory_comparison():
    c = make("Cost must include 10 years at rate 0 with capital 100 or 120 and annual 20.")
    c.accept([option(100),option(120),option(120),option(12),option(10)|dict(src="fake")])
    assert len(c.cases)==2 and c.compare()[0]["delta"]["present_cost"]==20
    assert "screen.1" in c.g.nodes and not c.g.coverage()[2]
    assert "present_cost" in c.brief()
    c.cases[-1]["basis"]="different"
    assert not c.compare()

def test_limited_sources():
    c = make("Cost must include 10 years at rate 0 with capital 100 and annual 20.")
    row = option(100)
    row["refs"]["annual_cost"]="src.999"
    c.accept([row,{},None,dict(src=[]),option(100)|dict(inputs=None)])
    assert not c.cases

def test_physics():
    assert controller.check_case("balance", dict(inflow_L_s=3,outflow_L_s=4,
        storage_gain_L_s=-1,tolerance_L_s=0))["residual_L_s"]==0
    assert controller.check_case("fault",dict(fault_A=1000,clearing_s=.25,
        coefficient=100,area_mm2=4))["area_margin_mm2"]==-1
    with pytest.raises(ValueError):
        controller.check_case("fault",dict(fault_A=1000,clearing_s=.25,coefficient=0,area_mm2=4))
    assert controller.check_case("life_cycle",dict(capital=50,annual_cost=11,
        real_rate=.1,years=1))["present_cost"]==pytest.approx(60)

def test_rotate():
    c = make(*(f"Requirement {i} must be checked" for i in range(12)))
    for n in (4,8,12):
        c.reminder()
        assert len(c.seen)==n

def binding():
    return dict(src="src.001",file="/out/q.csv",rationale="unit conversion",unit="kPa",
                check=dict(op="all<=",target="12",column="pressure",unit_column="unit"))

RULE = "In q.csv each pressure must be at most 12 kPa using unit column."

@pytest.mark.parametrize("rule",[RULE+" Unless overridden.",RULE.replace("12","120"),
        RULE.replace("q.csv","other.csv"),RULE.replace("each","one"),RULE.replace("kPa","Pa"),
        RULE.replace("at most","at least"),RULE.replace("pressure","level")])
def test_ambiguous_binding(rule):
    c = make(rule)
    c.accept([binding()])
    assert not c.g.coverage()[1]

class Session:
    instruction = ""
    def time_left(self):
        return 16000

    async def log(self,msg):
        pass

    async def exec(self,cmd,timeout):
        if cmd.startswith("python3 -I"):
            return {"output":subprocess.check_output(cmd,shell=True,text=True,timeout=timeout)}
        return {}

def test_replay_and_poll(tmp_path,monkeypatch):
    monkeypatch.setenv("PLE_CONTROLLER","1")
    path = tmp_path/"q.csv"
    c = make(RULE)
    p = harness.Pipeline(Session())
    p.paths,p.memory,p.specialists = [str(path)],c.g,("hydraulic",)
    reply = SimpleNamespace(text=json.dumps([binding()|dict(file=str(path))]))
    mock = AsyncMock(return_value=reply)
    monkeypatch.setattr(harness.serve.Agent,"complete",mock)
    asyncio.run(p.start_controller())
    assert mock.call_args.kwargs["tool_choice"]=="none"
    assert c.g.coverage()[1]=={"src.001"}
    path.write_text("pressure,unit\n13000,Pa\n")
    agent = SimpleNamespace(inject=AsyncMock(return_value="reader"))
    p.attach_controller(agent)
    assert asyncio.run(agent.inject())==("reader",)
    p.controller.next_poll=0
    assert "FAIL" in asyncio.run(agent.inject())[0]
    path.write_text("pressure,unit\n12000,Pa\n")
    asyncio.run(p.verify_memory())
    assert c.g.coverage()[2]=={"src.001"}
    assert not p.controller.repair()

def test_no_response(monkeypatch):
    monkeypatch.setenv("PLE_CONTROLLER","1")
    p = harness.Pipeline(Session())
    p.memory=make(RULE).g
    mock=AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(harness.serve.Agent,"complete",mock)
    asyncio.run(p.start_controller())
    assert p.controller.ids and not p.controller.notes
    p.end=0
    asyncio.run(p.start_controller())
    assert mock.await_count==1

def test_direct_and_supplement():
    c = make("thermal must check mass_kg_s=2, cp_kJ_kg_K=4, abs_delta_K=5, capacity_kW=42, hours=100, COP=4")
    c.automatic()
    assert c.cases[0]["result"]["capacity_margin_kW"]==2
    agent = harness.serve.Agent(SimpleNamespace(log=AsyncMock()))
    c.supplement(agent,harness.serve.tool)
    assert "check_fault" in agent.extra_checks
    result = asyncio.run(agent.run_tool("check_fault",dict(fault_A=1000,clearing_s=.25,coefficient=100,area_mm2=4)))
    assert json.loads(result)["area_margin_mm2"]==-1

def test_partial_duplicate_and_conditional():
    c = make("thermal must check mass_kg_s=2, COP=4",
        "thermal must check mass_kg_s=2, cp_kJ_kg_K=4, abs_delta_K=5, capacity_kW=42, hours=100, COP=4, COP=3",
        "If thermal must check mass_kg_s=2, cp_kJ_kg_K=4, abs_delta_K=5, capacity_kW=42, hours=100, COP=4")
    c.automatic()
    assert not c.cases
