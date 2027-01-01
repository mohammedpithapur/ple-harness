"""Reopen a real IFC4 one-inlet, two-outlet fitting and trace both paths."""
import pytest
import numpy as np
pytest.importorskip("ifcopenshell")
from test_ifc_terminals import terminals,ir,ifc


@pytest.mark.parametrize("fault",["ok","cut","gap","reverse","duplicate","cross"])
def test_header(tmp_path,fault):
    src,out,spec=terminals(tmp_path)
    m=ifc.open(str(src))
    first,sink=m.by_type("IfcDistributionPort")
    tee=ir.entity(m,"PipeFitting")
    pump=ir.entity(m,"Pump")
    def new(owner,x,y,direction):
        frame=ir.axes(m,[x,y,1000],np.array([1,0,0]))
        port=ir.entity(m,"DistributionPort",ObjectPlacement=m.createIfcLocalPlacement(None,frame),FlowDirection=direction)
        ir.entity(m,"RelNests",RelatingObject=owner,RelatedObjects=[port])
        return port
    ix,iy,_=ir.pose(first,ir.scale(m))[0]
    ox,oy,_=ir.pose(sink,ir.scale(m))[0]
    inlet=new(tee,ix,iy,"SINK")
    one=new(tee,ox,oy,"SOURCE")
    two=new(tee,2500,1500,"SINK" if fault=="reverse" else "SOURCE")
    other=new(pump,2500,1510 if fault=="gap" else 1500,"SINK")
    def link(a,b):
        ir.entity(m,"RelConnectsPorts",RelatingPort=a,RelatedPort=b)
    link(first,inlet)
    link(one,sink)
    if fault!="cut": link(two,other)
    if fault=="duplicate": link(two,other)
    m.write(str(out))
    pairs=[[first.GlobalId,sink.GlobalId],[first.GlobalId,other.GlobalId]]
    if fault=="cross": pairs[1][0]=sink.GlobalId
    if fault=="ok":
        assert ir.verify_network(out,pairs)==2
    else:
        with pytest.raises(ValueError): ir.verify_network(out,pairs)
