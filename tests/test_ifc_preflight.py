"""Check deployment and world geometry on a disposable IFC4 model."""
import asyncio
import os

import pytest

os.environ.setdefault("MODEL_NAME", "claude-opus-5-5")
import harness
from test_generated_routes import entity, geometry, port, sample
from test_council import make


def test_misaligned_link_survives_zero_gap_screen(tmp_path,geometry):
    m=sample(tmp_path)
    a,b=m.by_type("IfcPipeSegment")
    x,y=port(m,a,1500),port(m,b,500)
    entity(m,"IfcRelConnectsPorts",RelatingPort=x,RelatedPort=y)
    def screen():
        return "\n".join(geometry["networks"](m,geometry["boxes"](m)))
    lines=screen()
    assert "gaps=0" in lines and "port outside owner mesh bounds" in lines
    assert "joint_warnings=1" in harness.route_stats(lines)
    x.ObjectPlacement.RelativePlacement.Location.Coordinates=(1000.,50.,50.)
    y.ObjectPlacement.RelativePlacement.Location.Coordinates=(0.,50.,50.)
    assert "joint_warnings=0" in harness.route_stats(screen())
    x.FlowDirection=y.FlowDirection="SINK"
    assert "same flow direction" in screen()
    entity(m,"IfcRelConnectsPorts",RelatingPort=x,RelatedPort=y)
    assert "multiple links" in screen()


def test_fitting_only_gap(tmp_path,geometry):
    m=sample(tmp_path)
    a,b=[entity(m,"IfcPipeFitting") for _ in range(2)]
    x,y=port(m,a,0),port(m,b,50)
    entity(m,"IfcRelConnectsPorts",RelatingPort=x,RelatedPort=y)
    assert "50.00 mm" in "\n".join(geometry["networks"](m,geometry["boxes"](m)))


@pytest.mark.parametrize("module,status", [
    ("import missing_dependency_for_ifc", "missing_dependency"),
    ("def preflight(): raise RuntimeError('data')", "failed"),
    ("def preflight(): pass", "ready"),
])
def test_deployment_diagnostics(tmp_path,monkeypatch,module,status):
    pipeline,_,_=make(tmp_path,monkeypatch)
    assert asyncio.run(pipeline.install_file("ifc_route.py",module)) == (status=="ready")
    pipeline.log.assert_any_await("ifc_preflight: status="+status)
    assert "RuntimeError" not in str(pipeline.log.await_args_list)
