"""Generated, minimal IFC fixtures. No benchmark data needed."""
import asyncio
import os

import ifcopenshell
import ifcopenshell.guid
import pytest

os.environ.setdefault("MODEL_NAME", "claude-opus-5-5")
import harness
from test_pipeline import FakeSession, _ifc_with_boxes


def entity(m, kind, **kwargs):
    return m.create_entity(kind, GlobalId=ifcopenshell.guid.new(), **kwargs)


@pytest.fixture
def geometry():
    ns = {"__name__": "screen"}
    exec(harness.CLASH, ns)
    return ns


def sample(tmp_path):
    path = str(tmp_path/"sample.ifc")
    _ifc_with_boxes(path, [
        ("IfcPipeSegment", "A", 0, 0, 0, 1, .1, .1),
        ("IfcPipeSegment", "B", 1, 0, 0, 1, .1, .1),
        ("IfcWall", "W", 0, .2, 0, 2, .2, 3),
    ])
    return ifcopenshell.open(path)


def port(m, obj, x):
    place = m.createIfcLocalPlacement(obj.ObjectPlacement,
        m.createIfcAxis2Placement3D(m.createIfcCartesianPoint((float(x), 50., 50.))))
    e = entity(m, "IfcDistributionPort", ObjectPlacement=place)
    entity(m, "IfcRelNests", RelatingObject=obj, RelatedObjects=[e])
    return e


@pytest.mark.parametrize("extra,want", [(0,0), (1,0), (120,1)])
def test_local_ports_in_project_mm(tmp_path, geometry, extra, want):
    m = sample(tmp_path)
    a, b = m.by_type("IfcPipeSegment")
    x, y = port(m, a, 1000), port(m, b, extra)
    r = entity(m, "IfcRelConnectsPorts", RelatingPort=x, RelatedPort=y)
    port(m, b, 1000)
    def report():
        return "\n".join(geometry["networks"](m, geometry["boxes"](m)))
    lines = report()
    assert f"segments=2 ports=3 open=1 gaps={want} unmeasured=0" in lines
    assert "IFCNET " not in lines
    if want:
        assert "120.00 mm" in lines
    assert all(x.startswith("[CHECK]") for x in harness.route_defects(lines))
    r.RealizingElement = entity(m, "IfcPipeFitting")
    assert "gaps=0 unmeasured=1" in report()
    r.RealizingElement = None
    y.ObjectPlacement = None
    assert "gaps=0 unmeasured=1" in report()


def test_clearance_is_advisory(tmp_path, geometry, monkeypatch):
    monkeypatch.setenv("PLE_IFCNET", "1")
    m = sample(tmp_path)
    lines = "\n".join(geometry["networks"](m, geometry["boxes"](m)))
    assert not harness.route_defects(lines, "build model")
    checks = harness.route_defects(lines, "verify clearances")
    assert len(checks)==1 and checks[0].startswith("[CHECK]") and "100.00 mm" in checks[0]
    assert "segments=2 ports=0" in harness.route_stats(lines)
    assert "sample" not in harness.route_stats(lines)


def test_dry_run_no_ifc_and_stdout_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv("PLE_CLASH", "1")
    dest = tmp_path/"make.py"
    dest.write_text("print('IFCBAD this is script output, not a real check')")
    p = harness.Pipeline(FakeSession(str(tmp_path)))
    p.paths = [str(dest)]
    p.runs = {str(dest):"python3 make.py output/model.ifc"}
    problems = asyncio.run(p.dry_runs())
    assert len(problems)==1 and "no nonempty IFC" in problems[0]
    assert problems[0].startswith("[CHECK]")


def test_validation_on_actual_script_product(tmp_path, monkeypatch):
    monkeypatch.setenv("PLE_CLASH","1")
    monkeypatch.setenv("PLE_IFCNET","1")
    m = sample(tmp_path)
    a,b = m.by_type("IfcPipeSegment")
    entity(m,"IfcRelConnectsPorts",RelatingPort=port(m,a,1000),RelatedPort=port(m,b,30))
    dest = tmp_path/"generate.py"
    dest.write_text("import sys\nopen(sys.argv[1], 'w').write("+repr(m.to_string())+")")
    p = harness.Pipeline(FakeSession(str(tmp_path)))
    p.paths = [str(dest)]
    p.runs = {str(dest):"python3 generate.py output/model.ifc"}
    problems = asyncio.run(p.dry_runs())
    assert any("30.00 mm" in x and x.startswith("[CHECK]") for x in problems)
    assert any("geometry: models=1 segments=2 ports=2 open=0 gaps=1" in x for x in p.session.logs)
