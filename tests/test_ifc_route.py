import pytest
ifc=pytest.importorskip("ifcopenshell")
import ifc_route as ir
from test_pipeline import _ifc_with_boxes


def scene(tmp_path,kind="pipe"):
    src=tmp_path/"source.ifc"
    _ifc_with_boxes(str(src),[("IfcWall","barrier",2,1,0,1,2,3)])
    r=dict(id="R1",kind=kind,start=[500,2000,1500],end=[4500,2000,1500],bend=120,clearance=50)
    if kind=="pipe": r.update(diameter=80)
    else: r.update(width=100,height=60)
    spec=dict(storey=ir.inspect_scene(src)["storeys"][0],bounds=[[0,0,0],[5000,4000,3000]],
              routes=[r],bend_cost=200)
    return src,tmp_path/"out.ifc",spec


@pytest.mark.parametrize("kind",["pipe","duct","tray"])
def test_detour(tmp_path,kind):
    src,out,spec=scene(tmp_path,kind)
    before=src.read_bytes()
    r=spec["routes"][0]
    res=ir.route(src,out,spec,initial={"R1":[r["start"],r["end"]]})
    assert res["status"]=="VERIFIED_SCOPE",res
    assert res["rejected"]>=1 and res["pieces"]>=5 and res["boundary_ports"]==2
    assert src.read_bytes()==before
    import ifcopenshell.validate as val
    logger=val.json_logger()
    val.validate(str(out),logger)
    assert not logger.statements,logger.statements[:1]


def test_no_path_preserves_output(tmp_path):
    src,out,spec=scene(tmp_path)
    out.write_bytes(b"previous")
    spec["bounds"]=[[0,1100,1000],[5000,2900,2000]]
    assert ir.route(src,out,spec)["status"]=="UNKNOWN"
    assert out.read_bytes()==b"previous"
    with pytest.raises(ValueError):
        ir.route(src,src,spec)


def test_broken_link_and_native_checks(tmp_path):
    from evidence import observe
    from requirement_checks import mapping
    from auto_memory import Inventory
    src,out,spec=scene(tmp_path,"duct")
    res=ir.route(src,out,spec)
    m=ifc.open(str(out))
    p=m.by_type("IfcDistributionPort")[0]
    g=Inventory("The inlet coordinate must be at least 500 mm.")
    g.seed([],[],0,0)
    rid=mapping(g,next(iter(g.candidates)),dict(file=str(out),where="port_x/"+p.GlobalId),[str(out)])
    assert observe(g.nodes[rid]["check"],"mm")[0]
    rel=m.by_type("IfcRelConnectsPorts")[0]
    check=dict(file=str(out),op="<=",target="0.01",where="connected_gap/"+rel.RelatingPort.GlobalId+"/"+rel.RelatedPort.GlobalId)
    assert observe(check,"mm")[0]
    wall=m.by_type("IfcWall")[0]
    gap=dict(file=str(out),op=">=",target="50",where="box_clearance/"+wall.GlobalId+"/"+res["ids"]["R1"][0])
    assert observe(gap,"mm")[0]
    with pytest.raises(ValueError): observe(dict(gap,target="9000"),"mm")
    m.remove(rel)
    m.write(str(out))
    with pytest.raises(ValueError): observe(check,"mm")
    with pytest.raises(ValueError,match="broken connection"):
        ir.replay(out,spec,res["paths"],res["ids"],ir.obstacles(ifc.open(str(src))))


def test_standalone(tmp_path):
    import subprocess,sys
    src,out,spec=scene(tmp_path)
    py=tmp_path/"generator.py"
    py.write_text(ir.standalone()+f"import sys\nassert route(sys.argv[1],sys.argv[2],{spec!r})['status']=='VERIFIED_SCOPE'\n")
    subprocess.run([sys.executable,str(py),str(src),str(out)],cwd=tmp_path,check=True,timeout=30)
    assert len(ifc.open(str(out)).by_type("IfcPipeFitting"))>=2


def test_multi_route_and_placement(tmp_path):
    src,out,spec=scene(tmp_path)
    spec["routes"].append(dict(id="S",kind="pipe",start=[200,200,300],end=[4500,200,300],
                               bend=120,diameter=60,clearance=30))
    res=ir.route(src,out,spec)
    assert res["routes"]==2
    m=ifc.open(str(out))
    p=m.by_type("IfcDistributionPort")[0]
    p.ObjectPlacement.RelativePlacement.Location.Coordinates=(0.,0.,0.)
    m.write(str(out))
    with pytest.raises(ValueError,match="port pose"):
        ir.replay(out,spec,res["paths"],res["ids"],ir.obstacles(ifc.open(str(src))))


def test_gate_missing_ports(monkeypatch):
    import harness
    monkeypatch.setenv("PLE_IFC_ROUTE","1")
    monkeypatch.setenv("PLE_IFCNET","1")
    scan="IFCSTATS model.ifc: segments=38 ports=0 open=0 gaps=0 unmeasured=0"
    assert any("No segment-owned" in x for x in harness.route_defects(scan,"Route pipework"))


def test_installed_builder(tmp_path,monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock
    from test_council import make
    p,scratch,_=make(tmp_path,monkeypatch)
    for k in ("PLE_ROUTER","PLE_PLAINSTART","PLE_IFC_ROUTE"):
        monkeypatch.setenv(k,"1")
    monkeypatch.setenv("PLE_REGFLOOD","0")
    p.session.instruction="Route MEP piping. Produce an IFC model in output/design.ifc."
    p.phase=AsyncMock(return_value="draft")
    p.gate=AsyncMock(return_value=[])
    p.final=AsyncMock(return_value="final")
    p.sync_archives=AsyncMock()
    asyncio.run(p.run_thin())
    assert "ifc_route.route" in p.phase.await_args.args[2]
    assert (scratch/"ifc_route.py").is_file()


def test_selective_repair(tmp_path):
    src,out,spec=scene(tmp_path)
    r=spec["routes"][0]
    keep=[[250,300,300],[1000,300,300],[1000,900,300]]
    spec["routes"].append(dict(id="S",kind="pipe",start=keep[0],end=keep[-1],
                               bend=120,diameter=60,clearance=30))
    res=ir.route(src,out,spec,initial={"S":keep,"R1":[r["start"],r["end"]]})
    assert res["preserved"]==1 and res["paths"]["S"]==keep


def test_world_units_and_vertical_round_run(tmp_path):
    import ifcopenshell.api as api
    import ifcopenshell.util.unit as units
    src,out,spec=scene(tmp_path)
    m=ifc.open(str(src))
    api.run("unit.assign_unit",m,units=[api.run("unit.add_si_unit",m,unit_type="LENGTHUNIT")])
    assert units.calculate_unit_scale(m)==1.
    m.write(str(src))
    spec["routes"][0].update(start=[300,300,500],end=[300,300,2500])
    res=ir.route(src,out,spec)
    assert res["status"]=="VERIFIED_SCOPE"
    assert sorted(p[2] for p in ir.inspect_scene(out)["ports"].values())==[500,2500]


def test_tight_bend_cannot_overwrite(tmp_path):
    src,out,spec=scene(tmp_path)
    r=spec["routes"][0]
    with pytest.raises(ValueError,match="insufficient"):
        list(ir.pieces(r,[r["start"],[550,2000,1500],[550,500,1500],[4500,500,1500],r["end"]]))
