"""Synthetic IFC4 service interfaces. No benchmark inputs."""
import numpy as np
import pytest
ifc=pytest.importorskip("ifcopenshell")
import ifc_route as ir
from test_pipeline import _ifc_with_boxes


def terminals(tmp_path,block=False,kind="pipe"):
    src=tmp_path/"src.ifc"
    out=tmp_path/"out.ifc"
    boxes=[("IfcPump","supply",0,.8,.8,.5,.4,.4),("IfcPump","return",4.5,.8,.8,.5,.4,.4)]
    if block: boxes.append(("IfcWall","wall",2,.5,0,1,1,3))
    _ifc_with_boxes(str(src),boxes)
    m=ifc.open(str(src))
    r=dict(id="circuit",kind=kind,start=[500,1000,1000],end=[4500,1000,1000],bend=100,clearance=15)
    if kind=="pipe": r.update(diameter=50)
    else: r.update(width=70,height=60)
    for x,owner,key,d,flow in zip((500,0),m.by_type("IfcPump"),("start_port","end_port"),(1,-1),("SOURCE","SINK")):
        loc=m.createIfcLocalPlacement(owner.ObjectPlacement,ir.axes(m,[x,200,200],np.array([d,0,0])))
        p=ir.entity(m,"DistributionPort",FlowDirection=flow,ObjectPlacement=loc)
        ir.entity(m,"RelNests",RelatingObject=owner,RelatedObjects=[p])
        r[key]=p.GlobalId
    m.write(str(src))
    return src,out,dict(routes=[r],storey=m.by_type("IfcBuildingStorey")[0].GlobalId,
                        bounds=[[0,0,0],[5000,3000,3000]],bend_cost=50)


@pytest.mark.parametrize("kind",["pipe","duct","tray"])
@pytest.mark.parametrize("block",[False,True])
def test_connect(tmp_path,kind,block):
    src,out,spec=terminals(tmp_path,block,kind)
    old=src.read_bytes()
    result=ir.route(src,out,spec)
    assert result["status"]=="VERIFIED_SCOPE",result
    assert src.read_bytes()==old and result["boundary_ports"]==0 and result["attached_ports"]==2
    m=ifc.open(str(out))
    assert len(m.by_type("IfcRelConnectsPorts"))==result["pieces"]+1
    assert all(len(p.ConnectedTo)+len(p.ConnectedFrom)==1 for p in m.by_type("IfcDistributionPort"))


@pytest.mark.parametrize("side",["start","end"])
@pytest.mark.parametrize("bad",["id","owner","axis","moved","flow","type","placement","used","duplicate"])
def test_reject_conflicting_request(tmp_path,side,bad):
    src,out,spec=terminals(tmp_path)
    r=spec["routes"][0]
    m=ifc.open(str(src))
    p=m.by_guid(r[side+"_port"])
    if bad=="id": r[side+"_port"]=ifc.guid.new()
    if bad=="owner": m.remove(p.Nests[0])
    if bad=="axis": p.ObjectPlacement.RelativePlacement.Axis.DirectionRatios=(0.,0.,1.)
    if bad=="moved": r[side][0]+=10
    if bad=="flow": p.FlowDirection="SOURCE" if side=="end" else "SINK"
    if bad=="type": p.PredefinedType="DUCT"
    if bad=="placement": p.ObjectPlacement=None
    if bad=="used":
        a,b=m.by_type("IfcDistributionPort")
        ir.entity(m,"RelConnectsPorts",RelatingPort=a,RelatedPort=b)
    if bad=="duplicate": spec["routes"].append(dict(r,id="second"))
    m.write(str(src))
    out.write_bytes(b"best")
    with pytest.raises(ValueError):
        ir.route(src,out,spec)
    assert out.read_bytes()==b"best"


@pytest.mark.parametrize("side",["start","end"])
@pytest.mark.parametrize("bad",["delete","reverse","duplicate","offset"])
def test_reopen_rejects_changed_link(tmp_path,side,bad):
    src,out,spec=terminals(tmp_path)
    r=spec["routes"][0]
    result=ir.route(src,out,spec)
    m=ifc.open(str(out))
    p=m.by_guid(r[side+"_port"])
    link=(p.ConnectedTo+p.ConnectedFrom)[0]
    if bad=="delete": m.remove(link)
    if bad=="reverse": link.RelatingPort,link.RelatedPort=link.RelatedPort,link.RelatingPort
    if bad=="duplicate": ir.entity(m,"RelConnectsPorts",RelatingPort=link.RelatingPort,RelatedPort=link.RelatedPort)
    if bad=="offset": p.ObjectPlacement.RelativePlacement.Location.Coordinates=(200.,300.,400.)
    m.write(str(out))
    with pytest.raises(ValueError):
        ir.replay(out,spec,result["paths"],result["ids"],ir.obstacles(ifc.open(str(src))))
