"""Synthetic documents, local sandbox, no network or PLE data."""
import asyncio
import json
from pathlib import Path
import subprocess

import pytest
import harness
import reqscan
from auto_memory import Inventory


def graph(folder, documents):
    for name,body in documents.items():
        (folder / name).write_text(body)
    g = Inventory()
    g.seed(*reqscan.scan(str(folder),inventory=True))
    return g


def test_revision_and_dependencies(tmp_path):
    g = graph(tmp_path, {"Design Rev A.txt":"Pressure shall be at most 20 kPa.",
        "Design Rev B.txt":"Supersedes Rev A.\nPmax = 12 kPa.\nPressure shall not exceed Pmax."})
    assert g.retired == {"Design Rev A.txt":"Design Rev B.txt"}
    assert len(g.nodes)==2
    src, obligation = g.nodes
    assert g.nodes[obligation]["depends"]==[src]
    assert g.nodes[src]["unit"]=="kPa"
    assert g.nodes[src]["document_revision"]=="B"
    g.put([dict(id="calc",kind="calculation",source="basis",text="margin = Pmax - applied")])
    assert g.nodes["calc"]["depends"]==[src]
    with pytest.raises(ValueError):
        g.put([dict(id=src,kind="fact",source="edit",text="replacement")])


@pytest.mark.parametrize("claim", ["Rev B.", "Replaces Rev A for clause 3.", "Does not replace Rev A.",
                                  "Supersedes Rev C.", "Draft only."])
def test_no_revision_guess(tmp_path,claim):
    g = graph(tmp_path, {"Spec Rev A.txt":"Load shall be 10 kN.",
                         "Spec Rev B.txt":claim+"\nLoad shall be 11 kN."})
    assert not g.retired and len(g.conflicts)==2
    assert json.loads(g.recall("conflicts"))["total"]==2


def test_duplicate_symbols_no_guess(tmp_path):
    g = graph(tmp_path,{"a.txt":"Pmax = 12 kPa.","b.txt":"Pmax = 13 kPa."})
    assert not g.symbols
    assert len(g.conflicts)==2
    g.put([dict(id="calc",kind="calculation",source="notes",text="Pmax = 13 kPa")])
    assert not g.nodes["calc"]["depends"]


def test_inventory_is_independent(tmp_path):
    g = graph(tmp_path, {"basis.txt":"Flow shall exceed 20 gpm.\nValve must close."})
    assert len(g.candidates)==2
    k = sorted(g.candidates)[0]
    req = dict(id="flow",kind="requirement",text="Flow limit",source=k)
    g.put([req])
    assert g.coverage()==({k},set(),set())
    g.put([dict(req,unit="gpm",check=dict(file="a.json",where="/flow",op=">",target="20"))])
    assert g.coverage()==({k},{k},set())
    g.apply(g.version,[("flow","PASS","ok")])
    assert g.coverage()==({k},{k},{k})
    assert json.loads(g.recall("gaps"))["total"]==1
    g.reset_evidence()
    assert not g.coverage()[2]


class Local:
    instruction = "The output must include a pressure measurement."
    def time_left(self):
        return 900
    async def log(self,msg):
        pass
    async def exec(self,cmd,timeout):
        return dict(output=subprocess.check_output(cmd,shell=True,text=True,timeout=timeout))
    async def read_file(self,path):
        return Path(path).read_bytes()


def pipeline(monkeypatch,tmp_path):
    monkeypatch.setenv("PLE_MEMORY","1")
    monkeypatch.setenv("PLE_AUTO_MEMORY","1")
    monkeypatch.setattr(harness,"WORK",str(tmp_path/"work"))
    session = Local()
    session.workdir = str(tmp_path/"inputs")
    Path(session.workdir).mkdir()
    return harness.Pipeline(session)


def test_sandbox_to_output(monkeypatch,tmp_path):
    p = pipeline(monkeypatch,tmp_path)
    folder = Path(p.workdir())
    path = folder / "results.json"
    p.paths = [str(path)]
    path.write_text('{"p":13,"draft":"Must not ingest this."}')
    (folder / "spec.txt").write_text("Pressure must be at most 12 kPa.")
    asyncio.run(p.seed_memory())
    assert len(p.memory.candidates)==2
    k = next(k for k,n in p.memory.nodes.items() if "spec.txt" in n["source"])
    p.memory.put([dict(id="lim",kind="requirement",text="Max pressure",unit="kPa",source=k,
                       check=dict(file=str(path),op="<=",target="12",where="/p"))])
    assert asyncio.run(p.verify_memory())[0].startswith("[HARD]")
    path.write_text('{"p":11}')
    asyncio.run(p.verify_memory())
    assert p.memory.coverage()[2]=={k}


def test_unavailable_scan_falls_back(monkeypatch,tmp_path):
    p = pipeline(monkeypatch,tmp_path)
    p.session.workdir = "/"
    asyncio.run(p.seed_memory())
    assert len(p.memory.candidates)==1
    assert "brief only" in p.memory.scan_note


def test_automatic_literal_checks(monkeypatch,tmp_path):
    p = pipeline(monkeypatch,tmp_path)
    path = Path(p.workdir())/"report.md"
    p.paths = [str(path)]
    p.memory = Inventory('report.md shall include "Accepted".\nreport.md must not contain "DRAFT".')
    asyncio.run(p.seed_memory())
    assert len(p.memory.coverage()[1])==2
    path.write_text("DRAFT")
    asyncio.run(p.verify_memory())
    assert all(n["state"]=="FAIL" for n in p.memory.pending())
    assert len(p.memory.pending())==2
    path.write_text("Accepted")
    asyncio.run(p.verify_memory())
    assert p.memory.coverage()[2]==p.memory.candidates


def test_no_conditional_or_ambiguous_binding():
    g = Inventory('report.md shall contain "Done" if approved.\nnote.txt must include "OK".')
    g.seed([],[],0,0)
    g.bind_literals(["report.md","a/note.txt","b/note.txt"])
    assert not g.coverage()[1]
