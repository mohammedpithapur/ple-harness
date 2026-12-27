"""Synthetic engineering files only. Exercise native tool dispatch and the sandbox command."""
import asyncio
import json
import subprocess
import time
import zipfile
import pytest
import harness
import serve
from engineering_memory import Graph


class Session:
    instruction = "Provide a pressure report with a maximum of 12 kPa."
    broken = False

    def time_left(self):
        return 600

    async def exec(self, command, timeout):
        if self.broken:
            raise TimeoutError()
        if not command.startswith("python3 -I"):
            return {}
        return {"output": subprocess.check_output(command, shell=True, timeout=timeout, text=True)}

    async def log(self, text):
        pass


def record(k, **kwargs):
    return dict(dict(id=k, kind="fact", source="Spec A rev 1 p3", text="pressure limit"), **kwargs)


def requirement(path, **check):
    return record("r", kind="requirement", unit="kPa", check=dict(file=str(path), **check))


def enabled(monkeypatch, path):
    monkeypatch.setenv("PLE_MEMORY", "1")
    p = harness.Pipeline(Session())
    p.paths = [str(path)]
    return p


def test_recall_after_context_loss(monkeypatch, tmp_path):
    path = tmp_path / "p.csv"
    path.write_text("id,P,U\na,11,kPa\n")
    p = enabled(monkeypatch, path)
    req = requirement(path, op="<=", target="12", key="id", item="a", column="P", unit_column="U")
    req["depends"] = ["calc"]

    async def worker(agent):
        assert "remember_engineering" in {t["function"]["name"] for t in agent.tools}
        if not p.memory.nodes:
            await agent.run_tool("remember_engineering", {"records":[record("spec"),
                record("calc", kind="calculation", depends=["spec"]), req]})
            assert "PASS" in await agent.run_tool("verify_engineering", {})
        else:
            out = json.loads(await agent.run_tool("recall_engineering", {"query":"calc"}))
            assert {n["id"] for n in out["records"]} == {"spec","calc","r"}
        return "ok"

    monkeypatch.setattr(serve.Agent, "run", worker)
    for _ in range(2):
        assert asyncio.run(p.attempt("work",serve.SYSTEM,"test",time.monotonic()+400,False)) == "ok"
    assert not enabled(monkeypatch,path).memory.nodes
    assert p.memory.nodes["r"]["state"] == "PASS"
    p.memory.put([record("spec", source="rev 2")])
    asyncio.run(p.verify_memory())
    assert [n["state"] for n in p.memory.pending()] == ["STALE","STALE"]
    p.memory.put([record("calc", kind="calculation", depends=["spec"]), req])
    for body, state in [("a,13,kPa","FAIL"),("a,10,kPa\na,12,kPa","UNKNOWN"),
                        ("a,10,Pa","UNKNOWN"),("a,12,kPa","PASS")]:
        path.write_text("id,P,U\n"+body)
        asyncio.run(p.verify_memory())
        assert p.memory.nodes["r"]["state"] == state
    p.session.broken = True
    asyncio.run(p.verify_memory())
    assert p.memory.nodes["r"]["state"] == "UNKNOWN"


def test_atomic_graph():
    g = Graph()
    g.put([record("a"),record("b",depends=["a"])])
    for r in (record("a",depends=["b"]),record("fake",state="PASS"),record("x",depends=["missing"])):
        with pytest.raises(ValueError):
            g.put([record("new"),r])
        assert len(g.nodes)==2
    assert json.loads(g.recall("pressure"))["total"]==2


@pytest.mark.parametrize("name,body,check,state", [
    ("p.json",'{"a":[12.01]}',dict(where="/a/0",op=">",target="12"),"PASS"),
    ("p.json",'{"a":1,"a":2}',dict(where="/a",op=">",target="0"),"UNKNOWN"),
    ("p.json",'{"a":NaN}',dict(where="/a",op=">",target="0"),"UNKNOWN"),
    ("p.md","pressure",dict(op="contains",target="pressure"),"PASS"),
    ("p.md","pressure",dict(op="excludes",target="pressure"),"FAIL"),
    ("p.md"," ",dict(op="excludes",target="pressure"),"UNKNOWN"),
])
def test_archive(monkeypatch,tmp_path,name,body,check,state):
    path = tmp_path / "user's output.zip"
    with zipfile.ZipFile(path,"w") as z:
        z.writestr(name,body)
    p = enabled(monkeypatch,path)
    p.memory.put([requirement(str(path)+"::"+name,**check)])
    asyncio.run(p.verify_memory())
    assert p.memory.nodes["r"]["state"] == state
    p.paths = []
    asyncio.run(p.verify_memory())
    assert p.memory.nodes["r"]["state"] == "UNKNOWN"


def test_permissions(monkeypatch,tmp_path):
    p = enabled(monkeypatch,tmp_path)
    phase = harness.PhaseSession(p.session,None)
    phase.engineering_memory = p.memory
    for agent in [serve.Agent(phase,read_only=True),serve.Agent(phase,only_tools=("write_file",))]:
        assert "error" in asyncio.run(agent.run_tool("remember_engineering",{"records":[record("a")]}))
    assert not p.memory.nodes


def test_dependency_checks():
    g = Graph()
    a = requirement("f.md",op="contains",target="ok")
    g.put([a,dict(a,id="b",depends=["r"])])
    g.apply(g.version,[("r","UNKNOWN","missing"),("b","PASS","literal")])
    assert g.nodes["b"]["state"]=="UNKNOWN"
    g.apply(g.version,[("r","PASS","literal"),("b","PASS","literal")])
    assert not g.pending()
    g.reset_evidence()
    g.apply(g.version,[("r","FAIL","removed"),("b","PASS","literal")])
    assert g.nodes["b"]["state"]=="STALE"


def test_brief_search(monkeypatch,tmp_path):
    p = enabled(monkeypatch,tmp_path)
    assert json.loads(p.memory.recall("brief: pressure"))["passages"][0]["text"] == Session.instruction
    assert not json.loads(p.memory.recall("brief: unmentioned"))["passages"]


def test_gate_keeps_memory_issues(monkeypatch,tmp_path):
    path = tmp_path / "out.json"
    path.write_text('{"p":13}')
    p = enabled(monkeypatch,path)
    p.memory.put([requirement(path,op="<=",target="12",where="/p")])
    assert asyncio.run(p.gate())[0].startswith("[HARD] r FAIL")


def test_workbook(monkeypatch,tmp_path):
    import openpyxl
    path = tmp_path / "measurements.xlsx"
    p = enabled(monkeypatch,path)
    p.memory.put([requirement(path,op="<=",target="12",where="Sheet!B2")])
    book = openpyxl.Workbook()
    for val, state in [(11,"PASS"),("=10+1","UNKNOWN")]:
        book.active["B2"] = val
        book.save(path)
        asyncio.run(p.verify_memory())
        assert p.memory.nodes["r"]["state"] == state
