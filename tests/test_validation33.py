"""Synthetic external controls for independent coverage, caching and graph replay."""
import asyncio
import hashlib
import json
from pathlib import Path

import pytest

import engineering_jobs as jobs
import feasibility
from test_auto_replay import cable, audit
from test_council import make
from test_package_review import pipeline


@pytest.mark.parametrize("fault",["valid","wrong_id","stale","domain","missing","wrong","unsafe","duplicate","wrong_unit"])
@pytest.mark.parametrize("format",["csv","json"])
def test_scope(tmp_path,monkeypatch,fault,format):
    monkeypatch.setenv("PLE_ENGINEERING_EXEC","1")
    monkeypatch.setenv("PLE_FEASIBILITY","1")
    p=pipeline(tmp_path,monkeypatch)
    p.session.instruction="Report ampacity and voltage drop."
    p.specialists=["electrical"]
    p.rule_passes=()
    p.audit_rows=[]
    p.gate_readable=True
    j=cable()
    row=dict(id="C",revision="A",domain="electrical",available_A=96,available_A_unit="A",drop_V=8,drop_V_unit="V")
    if fault=="wrong_id": row["id"]="X"
    if fault=="stale": row["revision"]="B"
    if fault=="domain": row["domain"]="thermal"
    if fault=="missing": del row["drop_V"]
    if fault=="wrong": row["drop_V"]=800
    if fault=="unsafe": j["model"]["protection_A"]=100
    if fault=="wrong_unit": row["available_A_unit"]="mA"
    f=tmp_path/("out."+format)
    rows=[row,row] if fault=="duplicate" else [row]
    if format=="json": f.write_text(json.dumps(rows))
    else: f.write_text(",".join(row)+"\n"+ "".join(",".join(map(str,r.values()))+"\n" for r in rows))
    def metric(k,u):
        b=dict(file=str(f),result="/"+k,unit=u,atol=0,rtol=0)
        if format=="json": b.update(where="/0/"+k,unit_where="/0/"+k+"_unit")
        else: b.update(key="id",item=row["id"],column=k,unit_column=k+"_unit")
        return b
    j["bindings"]=[metric("available_A","A")]
    if fault not in ("wrong","missing"): j["bindings"].append(metric("drop_V","V"))
    p.paths=[str(f)]
    p.engineering_job_store={"C":j}
    issues=asyncio.run(p.engineering_model_checks())
    assert bool(p.rule_passes)==(fault=="valid")
    assert bool(issues)==(fault!="valid")
    if fault=="unsafe":
        assert p.audit_rows[-1]["compliance"]=="SHORTFALL"
        assert p.audit_rows[-1]["replay"]=="MATCH"


def test_changed_snapshot(tmp_path,monkeypatch):
    f=tmp_path/"x.csv"
    f.write_text("id,available_A,unit\nC,96,A")
    original=jobs.blob
    def change(*args):
        pair=original(*args)
        f.write_text("id,available_A,unit\nC,100,A")
        return pair
    monkeypatch.setattr(jobs,"blob",change)
    r=audit([f],cable())
    assert not r["verified"] and r["unknown"] and not r["replayed_domains"]


def test_snapshot_lifetime(tmp_path,monkeypatch):
    f=tmp_path/"t.csv"
    f.write_text("id,available_A,unit\n"+"".join(f"C{i},96,A\n" for i in range(12)))
    original=jobs.blob
    calls=[]
    def observe(*args):
        calls.append(1)
        return original(*args)
    monkeypatch.setattr(jobs,"blob",observe)
    models=[cable(f"C{i}") for i in range(12)]
    assert audit([f],*models)["replayed"]==12 and len(calls)==1
    f.write_text(f.read_text().replace("C7,96","C7,95"))
    assert audit([f],*models)["failed"]==1 and len(calls)==2


@pytest.mark.parametrize("fault",["valid","quantity","rate","stale","changed_source","wrong_model","missing_source","duplicate"])
def test_source(tmp_path,monkeypatch,fault):
    p,scratch,f=make(tmp_path,monkeypatch)
    src=tmp_path/"basis.csv"
    src.write_text("key,q,r,rev\nA,2,3,D\n")
    p.source_tables={str(src):hashlib.sha256(src.read_bytes()).hexdigest()}
    source=dict(file=str(src),key="key",quantity="q",rate="r",revision="rev")
    m=dict(source="basis",revision="D",file=str(f),key="id",value="total",units="currency",unit="USD",
           source_table=source,items={"A":[2,3]})
    row="A,2,3,6,USD,D"
    if fault=="quantity": row="A,3,2,6,USD,D"
    if fault=="rate": row="A,2,4,8,USD,D"
    if fault=="stale": row=row[:-1]+"C"
    if fault=="duplicate": row+="\n"+row
    if fault=="changed_source": src.write_text(src.read_text()+"\n")
    if fault=="missing_source": p.source_tables={}
    if fault=="wrong_model": m["items"]["A"]=[3,2];row="A,3,2,6,USD,D"
    f.write_text("id,quantity,rate,total,currency,revision\n"+row)
    (scratch/"products.json").write_text(json.dumps([m]))
    issues=asyncio.run(p.executable_rules())
    assert bool(issues)==(fault!="valid")
    assert bool(p.rule_passes)==(fault=="valid")


@pytest.mark.parametrize("kind",["pipe","duct","tray"])
@pytest.mark.parametrize("block",[True,False])
def test_network(tmp_path,kind,block):
    pytest.importorskip("ifcopenshell")
    from test_ifc_terminals import terminals,ir,ifc
    src,out,spec=terminals(tmp_path,block,kind)
    r=spec["routes"][0]
    pair=[r["start_port"],r["end_port"]]
    spec["required_pairs"]=[pair]
    assert ir.route(src,out,spec)["verified_pairs"]==1
    with pytest.raises(ValueError): ir.route(src,out,dict(spec,required_pairs=[pair[::-1]]))
    for defect in ("cut","reverse","duplicate","flow","owner"):
        m=ifc.open(str(out))
        u=m.by_guid(pair[0])
        link=u.ConnectedTo[0]
        v=link.RelatedPort
        if defect=="cut": m.remove(link)
        if defect=="reverse": link.RelatingPort,link.RelatedPort=v,u
        if defect=="duplicate": ir.entity(m,"RelConnectsPorts",RelatingPort=u,RelatedPort=v)
        if defect=="flow": v.FlowDirection="SOURCE"
        if defect=="owner": m.remove(v.Nests[0])
        edited=tmp_path/"mutated.ifc"
        m.write(str(edited))
        with pytest.raises(ValueError): ir.verify_network(edited,[pair])


def test_order_and_exclusions():
    assert not feasibility.export_obligations("Do not report voltage drop.")
    assert not feasibility.export_obligations("Report voltage drop in percent.")
    assert sorted(["[CHECK] note","[HARD] current","[FORMAT] unreadable"],key=feasibility.repair_priority)[0].startswith("[FORMAT]")


@pytest.mark.parametrize("ext",["csv","tsv"])
def test_pin_original_only(tmp_path,monkeypatch,ext):
    from test_auto_memory import pipeline as local_pipeline
    p=local_pipeline(monkeypatch,tmp_path)
    src=Path(p.workdir())/("source."+ext)
    out=Path(p.workdir())/("report."+ext)
    src.write_text("id,value\nC,1")
    out.write_text("id,value\nC,2")
    p.paths=[str(out)]
    asyncio.run(p.seed_memory())
    assert p.source_tables=={str(src):hashlib.sha256(src.read_bytes()).hexdigest()}


@pytest.mark.parametrize("case",["valid","wrong","stale","duplicate"])
def test_workbook_identity(tmp_path,case):
    x=pytest.importorskip("openpyxl")
    f=tmp_path/"s.xlsx"
    wb=x.Workbook()
    wb.active.append(["id","available_A","unit","revision"])
    wb.active.append(["X" if case=="wrong" else "C",96,"A","B" if case=="stale" else "A"])
    if case=="duplicate": wb.active.append(["C",96,"A","A"])
    wb.save(f)
    wb.close()
    j=cable()
    j["bindings"]=[dict(file=str(f),result="/available_A",where="Sheet!B2",unit_where="Sheet!C2",unit="A",atol=0,rtol=0)]
    assert bool(audit([f],j)["verified"])==(case=="valid")
