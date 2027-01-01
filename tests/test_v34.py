"""Synthetic source, repair and branch controls. No model or dataset access."""
import asyncio
import hashlib
import time
from unittest.mock import AsyncMock
import pytest
import engineering_jobs as jobs
import feasibility
from test_auto_replay import cable
from test_package_review import pipeline, harness


@pytest.mark.parametrize("case",["ok","changed","wrong","duplicate","revision","missing","nonfinite","untrusted"])
def test_original_inputs(tmp_path,case):
    job=cable()
    path=tmp_path/"design.csv"
    out=tmp_path/"issued.csv"
    out.write_text("id,available_A,unit\nC,96,A\n")
    model=dict(job["model"])
    if case=="wrong":
        # Same recomputed answer, but different original factors.
        model.update(tabulated_A=160,derating_factor=.6)
    if case=="nonfinite": model["load_A"]="nan"
    if case=="missing": del model["load_A"]
    row="C,"+("B" if case=="revision" else "A")+","+ ",".join(map(str,model.values()))+"\n"
    path.write_text("id,revision,"+",".join(model)+"\n"+row*(2 if case=="duplicate" else 1))
    tables={str(path):hashlib.sha256(path.read_bytes()).hexdigest()}
    if case=="changed": path.write_text(path.read_text()+"\n")
    if case=="untrusted": tables={}
    job["input_table"]=str(path)
    result=jobs.audit_jobs([job],[str(out)],["electrical"],time.monotonic()+3,source_tables=tables)
    assert bool(result["verified"])==(case=="ok")
    assert result["ledger"][0]["input_check"]==("MATCH" if case=="ok" else "MISMATCH" if case=="wrong" else "UNKNOWN")


@pytest.mark.parametrize("text,fields",[
    ("Include allowable current and voltage loss.",["/available_A","/drop_V"]),
    ("Do not list voltage drop and ampacity.",[]),
    ("Show ampacity but omit voltage drop.",["/available_A"]),
    ("Provide voltage drop in mV.",[]),
    ("Include voltage loss in kV.",[]),
    ("Provide ampacity or voltage drop.",[]),
    ("If requested, export available current.",[]),
    ("Report voltage drop, not ampacity.",["/drop_V"]),
    ("Do not include ampacity. Show voltage drop.",["/drop_V"]),
    ("Neither voltage drop nor allowable current is required.",[]),
])
def test_obligations(text,fields):
    assert feasibility.export_obligations(text).get("electrical",[])==fields


@pytest.mark.parametrize("kind",["pipe","tray","duct"])
@pytest.mark.parametrize("mode",["fix","gap","offset","remove","duplicate","reverse","cut","orphan","spare"])
def test_repair(tmp_path,monkeypatch,kind,mode):
    pytest.importorskip("ifcopenshell")
    from test_ifc_terminals import terminals,ir,ifc
    monkeypatch.setenv("PLE_IFCNET","1")
    monkeypatch.setenv("PLE_CLASH","1")
    (tmp_path/"scratch").mkdir()
    src,out,spec=terminals(tmp_path,False,kind)
    ir.route(src,out,spec)
    good=out.read_bytes()
    m=ifc.open(str(out))
    link=m.by_guid(spec["routes"][0]["start_port"]).ConnectedTo[0]
    if mode=="gap": link.RelatedPort.ObjectPlacement.RelativePlacement.Location.Coordinates=(520.,1000.,1000.)
    else: m.remove(link)
    m.write(str(out))
    old=out.read_bytes()
    p=pipeline(tmp_path,monkeypatch)
    p.paths=[str(out)]
    p.session.instruction="Route services. "+("Preserve spare ports." if mode in ("gap","spare") else "Connect all segment ports.")
    p.last=object()
    p.summary="old"
    p.member_files=p.register_files=lambda:[]
    async def gate():
        p.gate_readable=True
        p.rule_passes=()
        return await p.ifc_clashes()
    async def edit(*args,**kwargs):
        out.write_bytes(good if mode!="remove" else src.read_bytes())
        if mode not in ("fix","gap","remove"):
            model=ifc.open(str(out))
            u=model.by_guid(spec["routes"][0]["start_port"])
            joint=u.ConnectedTo[0]
            v=joint.RelatedPort
            if mode=="offset": v.ObjectPlacement.RelativePlacement.Location.Coordinates=(520.,1000.,1000.)
            if mode=="duplicate": ir.entity(model,"RelConnectsPorts",RelatingPort=u,RelatedPort=v)
            if mode=="reverse": v.FlowDirection="SOURCE"
            if mode=="cut": model.remove(joint)
            if mode=="orphan": model.remove(v.Nests[0])
            model.write(str(out))
        return "edited"
    p.gate=gate
    p.resume_in_context=AsyncMock(side_effect=edit)
    asyncio.run(p.strict_repair())
    assert p.resume_in_context.await_count==int(mode!="spare"),p.log.call_args_list
    assert out.read_bytes()==(good if mode in ("fix","gap") else old),p.log.call_args_list
