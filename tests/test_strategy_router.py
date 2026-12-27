"""Invented, discipline-crossing briefs. No network calls, benchmark IDs or answer keys."""
import asyncio
from unittest.mock import AsyncMock

import pytest
from test_package_review import pipeline
from strategy_router import CHECKS, Route, select
from auto_memory import Inventory
from evidence_repair import Review


@pytest.mark.parametrize("brief,dest,mode,domain",[
    ("Calculate voltage drop across three feeders.","load.xlsx","numeric","electrical"),
    ("Review protection of electrical feeders. Reply to the authority.","reply.md","compliance","electrical"),
    ("Choose cable sizes to minimise total installed cost.","runs.csv","optimize","electrical"),
    ("Estimate the installed cost of a steel beam.","bill.csv","numeric","structural"),
    ("Size pumps. Do not minimize cost.","duty.xlsx","numeric","hydraulic"),
    ("Audit the input IFC for clearance and issue a memo.","review.pdf","compliance","bim"),
    ("Do not create an IFC. Review the thermal compliance report.","reply.docx","compliance","thermal"),
    ("Produce the updated clearance model.","plan.ifc","geometry","bim"),
    ("Review the site investigation for soil settlement.","review.md","compliance","geotechnical"),
    ("Simulate smoke movement and compute egress time.","sample.csv","numeric","fire"),
    ("Generate an IFC model of the duct layout.","bundle.zip","geometry","bim"),
    ("Maximize thermal efficiency under a fixed cost cap.","design.csv","optimize","thermal"),
    ("Compute the discharge at peak flow rates.","Q.tsv","numeric","hydraulic"),
])
def test_routes(brief,dest,mode,domain):
    plan=select(brief,[dest])
    assert plan.mode==mode and domain in plan.domains
    assert sorted(plan.checks())==sorted(CHECKS)


def test_no_id_lookup_and_unknown_fallback():
    assert select("Please process the files.",["/out/voltage-flow.zip"])==Route()
    assert select("Electrical system",[])==Route()
    assert select("Review the circuit breakers.",["a.pdf"])==select("Review the circuit breakers.",["geotechnical.pdf"])


def test_joint_solver_guard():
    assert "PLE_JOINT_SOLVE" in select("Choose cable sizes to minimize installed cost.").features
    for text in ["Maximize heat transfer across options under a cost limit.",
                 "Select the minimum size for each connector.",
                 "Minimize the cost of a nonlinear arrangement. Choose alternatives.",
                 "Do not minimize cost. Select options."]:
        assert "PLE_JOINT_SOLVE" not in select(text).features


def test_mixed_package():
    plan=select("Calculate voltage drop and heat dissipation.",["deliver.zip"],["a.xlsx","b.csv"])
    assert set(plan.domains)=={"thermal","electrical"}
    assert {"PLE_EXEC_RULES","PLE_WORKBOOK_PROBE","PLE_CSV_INTEGRITY"} <= plan.features
    assert select("Check the model.",["out.zip"],["model.dxf"]).mode=="geometry"


def test_delivery_and_policy_isolation(tmp_path,monkeypatch):
    p=pipeline(tmp_path,monkeypatch)
    q=pipeline(tmp_path,monkeypatch)
    monkeypatch.setenv("PLE_ROUTER","1")
    monkeypatch.delenv("PLE_WORKBOOK_PROBE",raising=False)
    p.session.instruction="Calculate required voltage for every cable."
    q.session.instruction="Review fire regulations."
    p.paths=["f.xlsx"]
    q.paths=["a.md"]
    asyncio.run(p.choose_strategy())
    asyncio.run(q.choose_strategy())
    assert p.wants_probe() and not q.feature("PLE_WORKBOOK_PROBE")
    assert q.feature("PLE_RULE_REVIEW") and not p.feature("PLE_RULE_REVIEW")
    monkeypatch.setenv("PLE_WORKBOOK_PROBE","0")
    assert not p.wants_probe()
    monkeypatch.setenv("PLE_ROUTER","0")
    asyncio.run(p.choose_strategy())
    assert p.route==Route()


def test_priority_tiebreak_only():
    g=Inventory()
    g.seed([dict(doc="a",text=t) for t in ["Flow must exceed 5 m/s.","Depth must exceed 2 m.",
        "Temperature must exceed 30 C.","Voltage must exceed 12 V."]],[],4,0)
    reviewer=Review()
    reviewer.relevance=select("Calculate feeder voltage.").relevant
    assert reviewer.shortlist(g,[])[0]["rule"].startswith("Voltage")


@pytest.mark.parametrize("brief,filename,mode,marker",[
    ("Compute thermal load.","out.xlsx","numeric","probes.json"),
    ("Choose sizes to minimize total cost.","out.csv","optimize","choose_joint"),
    ("Generate a new IFC.","out.ifc","geometry","local-to-world"),
    ("Audit revisions and reply.","out.md","compliance","governing revisions"),
])
def test_live_prompt_path(tmp_path,monkeypatch,brief,filename,mode,marker):
    p=pipeline(tmp_path,monkeypatch)
    p.session.instruction=brief+" Save to "+str(tmp_path/filename)
    p.kit_ready=True
    p.phase=AsyncMock(return_value="ok")
    p.gate=AsyncMock(return_value=[])
    p.final=AsyncMock(return_value="final")
    p.sync_archives=AsyncMock()
    p.apply_deliverables=lambda c: setattr(p,"paths",[str(tmp_path/filename)])
    monkeypatch.setenv("PLE_ROUTER","1")
    monkeypatch.setenv("PLE_PLAINSTART","1")
    monkeypatch.setenv("PLE_REGFLOOD","0")
    assert asyncio.run(p.run_thin())=="final"
    assert p.route.mode==mode
    assert marker in p.phase.await_args_list[0].args[2]


@pytest.mark.parametrize("expected,text,path",[
("numeric","Determine peak runoff using the provided hydrographs.","flows.xlsx"),
("numeric","Recalculate deflections of the proposed beams.","deflection.csv"),
("compliance","Write a recommendation letter on whether the revised feeder meets the standard.","decision.docx"),
("compliance","Check a contractor's submittal against fire protection specifications.","comments.pdf"),
("compliance","Review the vendor's proposal to minimize cost. Give a recommendation, do not redesign.","letter.md"),
("geometry","Produce a coordinated routing drawing of ductwork.","routing.dxf"),
("geometry","Rebuild the site model and export it.","terrain.ifc"),
("optimize","Find the cheapest feasible combination of motor options.","motor.csv"),
("optimize","Maximise pump efficiency without exceeding the power cap.","schedule.xlsx"),
("numeric","Compute the existing annual cost; do not optimize.","cost.xlsx"),
("general","Organize the attached files in an archive.","bundle.zip"),
("numeric","Quantify the slab reinforcement from the supplied IFC.","schedule.csv")])
def test_additional_intents(expected,text,path):
    assert select(text,[path]).mode==expected


def test_legacy_check_order():
    assert Route().checks()==CHECKS


def test_geometry_gate_order(tmp_path,monkeypatch):
    import strategy_router
    p=pipeline(tmp_path,monkeypatch)
    p.paths=["sample.ifc"]
    p.route=strategy_router.select("Build a model",p.paths)
    p.session.exec=AsyncMock(return_value={"output":"GATE[]"})
    p.untouched=AsyncMock(return_value=[])
    for method in CHECKS:
        setattr(p,method,AsyncMock(return_value=[method]))
    assert asyncio.run(p.gate())==list(p.route.checks())
    for method in CHECKS:
        getattr(p,method).assert_awaited_once()
