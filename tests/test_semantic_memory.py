"""Deterministic unit and integration tests using synthetic source excerpts."""
import asyncio
from fractions import Fraction
import json
import subprocess
from types import SimpleNamespace

import pytest
import harness
import serve
from engineering_units import convert_amount, calculate, number, unit_spec
from semantic_memory import SemanticMemory


def source_graph():
    g = SemanticMemory()
    rows = [dict(doc=f"design{i}.txt",text=t) for i,t in enumerate([
        "Operating pressure 12 bar.", "Equipment must withstand 150% of operating pressure.",
        "Equipment rated for 16 bar.", "Updated operating pressure 10 bar."])]
    g.seed(rows,[],4,0)
    return g


def plan():
    return [
        dict(id="eq.p",op="read",value="12",unit="bar",source="src.001",reason="Operating pressure"),
        dict(id="eq.factor",op="read",value="150",unit="%",source="src.002",reason="Test factor"),
        dict(id="eq.limit",op="multiply",left="eq.p",right="eq.factor",unit="bar",
             source="src.002",reason="Rating minimum for this equipment")]


@pytest.mark.parametrize("a,b,expected", [
    ("MPa","bar",10),("kN","N",1000),("kN/m^2","Pa",1000),("kWh","J",3600000),
    ("mm^2","m²",Fraction(1,1000000)),("m/s","km/h",Fraction(18,5)),
    ("V/A","ohm",1),("W/A","V",1),("ft","in",12),("%","1",Fraction(1,100))])
def test_exact_conversion(a,b,expected):
    assert convert_amount(Fraction(1),a,b)==expected


@pytest.mark.parametrize("bad",["__import__('os')","m//s","m**2","Celsius","MPA","kN + Pa",""])
def test_unit_whitelist(bad):
    with pytest.raises(ValueError):
        unit_spec(bad)


def test_dimensions():
    assert calculate("add",(1,"m"),(3,"mm"),"mm")==1003
    assert calculate("subtract",(1,"m"),(3,"mm"),"mm")==997
    assert calculate("divide",(1,"kN"),(2,"m^2"),"Pa")==500
    with pytest.raises(ValueError):
        calculate("add",(1,"N"),(2,"Pa"),"N")
    with pytest.raises(ValueError):
        calculate("divide",(1,"N"),(0,"m^2"),"Pa")
    with pytest.raises(ValueError):
        number("1e999999")


def test_reject_invalid_steps_without_mutation():
    g = source_graph()
    g.compute(plan())
    old = json.dumps(g.nodes)
    for step in [dict(plan()[0],value="2"),dict(plan()[0],unit="Pa"),
                 dict(plan()[2],left="eq.limit"),dict(plan()[2],op="eval"),
                 dict(plan()[2],unit="A"),dict(plan()[0],source="src.009")]:
        with pytest.raises(ValueError):
            g.compute([step])
        assert json.dumps(g.nodes)==old
    with pytest.raises(ValueError):
        g.put([dict(id="eq.limit",kind="calculation",text="0",source="fake")])


class Local:
    instruction = ""
    def time_left(self):
        return 1200
    async def log(self,msg):
        pass
    async def exec(self,cmd,timeout):
        if not cmd.startswith("python3 -I"):
            return {}
        return {"output":subprocess.check_output(cmd,shell=True,text=True,timeout=timeout)}


def test_closed_loop(tmp_path,monkeypatch):
    for name in ("PLE_MEMORY","PLE_AUTO_MEMORY","PLE_SEMANTIC"):
        monkeypatch.setenv(name,"1")
    p = harness.Pipeline(Local())
    assert isinstance(p.memory,SemanticMemory)
    p.memory = g = source_graph()
    phase = harness.PhaseSession(p.session,None)
    phase.engineering_memory = g
    agent = serve.Agent(phase)
    assert "compute_engineering" in {t["function"]["name"] for t in agent.tools}
    reply = asyncio.run(agent.run_tool("compute_engineering",{"steps":plan()}))
    assert json.loads(reply)["eq.limit"]=="18 bar"
    file = tmp_path / "equipment.csv"
    p.paths = [str(file)]
    req = dict(id="test",kind="requirement",source="src.002",text="Rating",unit="kPa",
               check=dict(file=str(file),op=">=",target="@eq.limit",key="tag",
                          item="P1",column="pressure",unit_column="unit"))
    g.put([req])
    for value,unit,state in [("16","bar","FAIL"),("1.8","MPa","PASS"),("18","N","UNKNOWN"),
                             ("1800","kPa","PASS")]:
        file.write_text("tag,pressure,unit\nP1,"+value+","+unit)
        asyncio.run(p.verify_memory())
        assert g.nodes["test"]["state"]==state
    g.compute([dict(plan()[0],source="src.004",value="10")])
    assert g.quantities["eq.limit"]==(15,"bar")
    assert g.nodes["test"]["state"]=="STALE"
    g.put([req])
    file.write_text("tag,pressure,unit\nP1,16,bar")
    asyncio.run(p.verify_memory())
    assert g.nodes["test"]["state"]=="PASS"


def test_proposals_are_advisory(monkeypatch):
    g = source_graph()
    proposal = dict(left="src.002",right="src.001",relation="depends_on",
                    left_quote="150% of operating pressure",right_quote="Operating pressure 12 bar",
                    reason="Sizing constraint depends on operating pressure")
    async def fake(agent,tool_choice,reserve):
        assert tool_choice=="none"
        return SimpleNamespace(text=json.dumps([proposal,dict(proposal,left_quote="made up"),
                                                dict(proposal,right="src.057")]))
    monkeypatch.setattr(serve.Agent,"complete",fake)
    p = harness.Pipeline(Local())
    asyncio.run(p.discover_links(g))
    links = json.loads(g.recall("relations"))
    assert len(links)==1 and links[0]["status"]=="UNVERIFIED"
    assert not g.coverage()[2]
    assert not g.nodes["src.002"]["depends"]


def test_no_model_available(monkeypatch):
    async def fake(*a,**kw):
        raise TimeoutError()
    monkeypatch.setattr(serve.Agent,"complete",fake)
    p = harness.Pipeline(Local())
    g = source_graph()
    asyncio.run(p.discover_links(g))
    assert not g.links
    assert json.loads(g.compute(plan()))["eq.limit"]=="18 bar"


def test_scanned_sources_not_prepared_rows(tmp_path):
    import reqscan
    (tmp_path/"basis.txt").write_text("Operating pressure 12 bar.")
    (tmp_path/"code.txt").write_text("Equipment must withstand 150% of operating pressure.")
    g = SemanticMemory()
    g.seed(*reqscan.scan(str(tmp_path),inventory=True))
    assert len(g.nodes)==2
    assert {n["unit"] for n in g.nodes.values()}=={"bar","%"}
    assert json.loads(g.compute(plan()))["eq.limit"]=="18 bar"


def test_reject_partial_units():
    g = SemanticMemory("Speed 12 m / s.")
    g.seed([],[],0,0)
    with pytest.raises(ValueError):
        g.compute([dict(plan()[0],unit="m")])
