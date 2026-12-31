"""Synthetic Feasibility31 cases, including outputs inside declared archives."""
import io
import json
import zipfile

import pytest

from auto_memory import Inventory
from evidence import observe
from requirement_checks import bind_explicit, mapping, resolve_export
from test_auto_replay import audit, cable


def case_graph(text):
    graph=Inventory(text)
    graph.seed([],[],0,0)
    return graph


@pytest.mark.parametrize("ref,target",[
    ("out/a.csv","/root/out/a.csv"),("./out/a.csv","/root/out/a.csv"),
    ("a.csv","/root/out/a.csv"),("/root/out/a.csv","/root/out/a.csv"),
    ("b.csv","/root/pack.zip::t/b.csv"),("t/b.csv","/root/pack.zip::t/b.csv"),
    ("pack.zip::t/b.csv","/root/pack.zip::t/b.csv"),("dupe.csv",None),
    ("A.csv",None),("/elsewhere/out/a.csv",None),("/out/a.csv",None),
    ("put/a.csv",None),("pack.zip::../x.csv",None),("../out/a.csv",None),
    ("pack.zip::/x.csv",None),("pack.zip::x.zip::a.csv",None),
    ("pack.zip::t//a.csv",None),("pack.zip::t\\a.csv",None),
    ("pack.zip::",None),("out/a.csv::t.csv",None),("a.csv\x00",None),
    ("amb.csv",None),("pack.zip::t/b.CSV","/root/pack.zip::t/b.CSV"),
])
def test_resolve(ref,target):
    paths=["/root/out/a.csv","/root/out/amb.csv","/root/pack.zip"]
    members={paths[2]:["t/b.csv","t/dupe.csv","other/dupe.csv","amb.csv"]}
    assert resolve_export(ref,paths,members)==target


@pytest.mark.parametrize("problem",["conflict","missing","STALE","FAIL","UNKNOWN"])
def test_transitive_ambiguity(problem):
    g=case_graph("In a.csv, each row current shall not exceed 5 A.")
    g.nodes["src.001"]["depends"]=["intermediate"]
    g.nodes["intermediate"]={"kind":"fact","state":"RECORDED","depends":["origin"]}
    if problem!="missing":
        g.nodes["origin"]={"kind":"fact","state":problem if problem!="conflict" else "RECORDED"}
    if problem=="conflict": g.conflicts.add("origin")
    bind_explicit(g,["a.csv"])
    assert not g.coverage()[1]
    with pytest.raises(ValueError,match="dependency"):
        mapping(g,"src.001",dict(file="a.csv",column="current",unit_column="unit"),["a.csv"])


def test_whole_table_cannot_narrow(tmp_path):
    f=tmp_path/"a.csv"
    g=case_graph("Each row current shall not exceed 5 A.")
    selector=dict(file="a.csv",column="current",unit_column="unit")
    with pytest.raises(ValueError,match="narrow"):
        mapping(g,"src.001",dict(selector,key="id",item="A"),[str(f)])
    rid=mapping(g,"src.001",selector,[str(f)])
    assert selector["file"]=="a.csv"
    f.write_text("id,current,unit\nA,3,A\nB,8,A")
    assert not observe(g.nodes[rid]["check"],"A")[0]


@pytest.mark.parametrize("ext",["csv","tsv","json","JSON"])
@pytest.mark.parametrize("value,status",[(96,"replayed"),(95,"failed")])
def test_zip_binding(tmp_path,ext,value,status):
    target=tmp_path/"bundle.zip"
    if ext.lower()=="json":
        content=json.dumps([dict(id="X"),dict(id="C",available_A=value,unit="A")])
    else:
        content=f"id,available_A,unit\nC,{value},A".replace(",","\t" if ext=="tsv" else ",")
    with zipfile.ZipFile(target,"w") as z:
        z.writestr("other.csv","id,value\nX,96")
        z.writestr("exports/circuits."+ext,content)
    assert audit([target],cable())[status]==1


@pytest.mark.parametrize("name",["../a.csv","/a.csv","a/../b.csv","a\\b.csv","x::a.csv","a//b.csv","./a.csv"])
def test_skip_unsafe_zip(tmp_path,name):
    f=tmp_path/"x.zip"
    with zipfile.ZipFile(f,"w") as z: z.writestr(name,"id,available_A,unit\nC,96,A")
    assert audit([f],cable())["unknown"]==1
    with pytest.raises(ValueError):
        observe(dict(file=str(f)+"::"+name,op="==",key="id",item="C",column="available_A",
                     target="96",unit_column="unit"),"A")


@pytest.mark.parametrize("fault",["multiple","too_many","bad","symlink","duplicate_json"])
def test_ambiguous_package(tmp_path,fault):
    f=tmp_path/"bundle.zip"
    with zipfile.ZipFile(f,"w") as z:
        if fault=="symlink":
            info=zipfile.ZipInfo("b.csv")
            info.external_attr=0o120777 << 16
            z.writestr(info,"id,available_A,unit\nC,96,A")
        elif fault=="duplicate_json":
            z.writestr("b.json",json.dumps([dict(id="C",available_A=96,unit="A")]*2))
        else:
            z.writestr("a.csv","id,available_A,unit\nC,96,A")
            if fault=="too_many":
                for i in range(32): z.writestr(str(i)+".csv","id,value\nX,9")
            if fault=="multiple": z.writestr("b.csv","id,available_A,unit\nC,96,A")
    if fault=="bad": f.write_bytes(b"broken")
    assert audit([f],cable())["unknown"]==1


@pytest.mark.parametrize("value,unit,status",[(96,"A","replayed"),(95,"A","failed"),
                              (96,"mA","unknown"),("=12*8","A","unknown"),(True,"A","unknown")])
@pytest.mark.parametrize("packed",[True,False])
def test_workbook_replay(tmp_path,value,unit,status,packed):
    openpyxl=pytest.importorskip("openpyxl")
    b=openpyxl.Workbook()
    b.active.append([value,unit])
    data=io.BytesIO()
    b.save(data)
    b.close()
    if packed:
        f=tmp_path/"export.zip"
        with zipfile.ZipFile(f,"w") as z:z.writestr("inner/b.xlsx",data.getvalue())
    else:
        f=tmp_path/"b.xlsx"
        f.write_bytes(data.getvalue())
    j=cable()
    j["bindings"]=[dict(file=str(f)+("::inner/b.xlsx" if packed else ""),
                        result="/available_A",unit="A",atol=0,rtol=.0001,
                        where="Sheet!A1",unit_where="Sheet!B1")]
    assert audit([f],j)[status]==1


def test_model_runner_archive(tmp_path,monkeypatch):
    import asyncio
    from test_package_review import pipeline
    monkeypatch.setenv("PLE_ENGINEERING_EXEC","1")
    p=pipeline(tmp_path,monkeypatch)
    p.session.instruction="Check electrical cable sizing."
    p.specialists=["electrical"]
    p.rule_passes=(); p.audit_rows=[]; p.gate_readable=True
    f=tmp_path/"report.zip"
    p.paths=[str(f)]
    p.engineering_job_store={"C":cable()}
    with zipfile.ZipFile(f,"w") as z:
        z.writestr("report.csv","id,available_A,unit\nC,96,A")
    assert asyncio.run(p.engineering_model_checks())==[]
    assert p.audit_rows[-1]["result"]=="PASS"
