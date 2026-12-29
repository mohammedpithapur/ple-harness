"""Synthetic IFC world-space fixtures; no benchmark files or provider access."""

import math
import os

import ifcopenshell
import ifcopenshell.guid
import pytest

os.environ.setdefault("MODEL_NAME", "claude-opus-5-5")
import harness


@pytest.fixture
def screen():
    scope = {"__name__": "route_test"}
    exec(harness.CLASH, scope)
    return scope


def make(model, kind, **kwargs):
    return model.create_entity(kind, GlobalId=ifcopenshell.guid.new(), **kwargs)


def pair(dx=0, dy=0):
    model = ifcopenshell.file(schema="IFC4")
    a, b = [make(model, "IfcPipeSegment", Name=name) for name in ("A", "B")]
    boxes = {a.GlobalId: (None, None, True, (0, 0, 0), (1000, 100, 100)),
             b.GlobalId: (None, None, True, (1000+dx, dy, 0), (2000+dx, 100+dy, 100))}
    return model, a, b, boxes


def split(screen, model, boxes):
    return [s for s in screen["networks"](model, boxes) if s.startswith("IFCNET ")]


def test_diagonal_and_parallel_gaps(screen):
    m, a, b, boxes = pair(200, 300)
    assert screen["route_gap"](boxes[a.GlobalId][3:], boxes[b.GlobalId][3:]) == pytest.approx(math.sqrt(80000))
    assert "282.84 mm" in split(screen, m, boxes)[0]
    m, a, b, boxes = pair(-1000, 101)
    assert split(screen, m, boxes)  # parallel and 1 mm apart
    m, a, b, boxes = pair(100)
    assert split(screen, m, boxes)


def test_aligned_ends_and_crossing(screen):
    m, a, b, boxes = pair()
    assert not split(screen, m, boxes)
    boxes[b.GlobalId] = (None, None, True, (450, -450, 0), (550, 550, 100))
    assert split(screen, m, boxes)  # crossing bounds are not a tee


@pytest.mark.parametrize("legacy", [False, True])
def test_explicit_port_path_via_fitting(screen, legacy):
    m, a, b, boxes = pair()
    fitting = make(m, "IfcPipeFitting")
    p, q, r, s = [make(m, "IfcDistributionPort") for _ in range(4)]
    for obj, port in [(a, p), (fitting, q), (fitting, r), (b, s)]:
        if legacy:
            make(m, "IfcRelConnectsPortToElement", RelatingPort=port, RelatedElement=obj)
        else:
            make(m, "IfcRelNests", RelatingObject=obj, RelatedObjects=[port])
    assert split(screen, m, boxes)  # port information takes priority over touching boxes
    for x, y in [(p, q), (r, s)]:
        make(m, "IfcRelConnectsPorts", RelatingPort=x, RelatedPort=y)
    assert not split(screen, m, boxes)


def test_independent_systems(screen):
    m, a, b, boxes = pair(4000)
    for element in [a, b]:
        make(m, "IfcRelAssignsToGroup", RelatedObjects=[element], RelatingGroup=make(m, "IfcDistributionSystem"))
    assert not split(screen, m, boxes)


def test_evidence_is_advisory(screen, monkeypatch):
    monkeypatch.setenv("PLE_IFCNET", "1")
    m, a, b, boxes = pair(200)
    notes = harness.route_defects(split(screen, m, boxes)[0] + "\nIFCPLACE room\nCLASHNOTE timeout")
    assert len(notes) == 3 and all(s.startswith("[CHECK]") for s in notes)
    del boxes[a.GlobalId]
    assert any("without mesh" in s for s in screen["networks"](m, boxes))
