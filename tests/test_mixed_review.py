"""Synthetic multi-discipline review checks with no model or live API calls."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import specialists as sp
import strategy_router as router
import serve


def test_geometry_keeps_calculations(monkeypatch):
    monkeypatch.setenv("PLE_SPECIALISTS","1")
    brief = "Size cables and compute voltage drop. Export an IFC for the cable schedule."
    plan = router.select(brief,["submission.zip"],["model.ifc","schedule.csv"])
    assert plan.mode == "geometry" and "numeric" in plan.workflows()
    assert {"PLE_CSV_INTEGRITY","PLE_EXEC_RULES","PLE_REVIEW_RESERVE"} <= plan.features
    assert len(plan.checks()) == len(set(plan.checks())) == len(router.CHECKS)
    assert "governing case" in plan.note(review=True)
    assert sp.select(plan,brief) == ("electrical","bim")


def test_revision_review_keeps_optimization(monkeypatch):
    monkeypatch.setenv("PLE_SPECIALISTS","1")
    brief = "Apply structural corrections to both packages. Select options to minimize installed cost."
    plan = router.select(brief,["delivery.zip"])
    assert plan.mode == "optimize" and "compliance" in plan.workflows()
    assert {"PLE_RULE_REVIEW","PLE_JOINT_SOLVE","PLE_EXEC_RULES"} <= plan.features
    assert sp.select(plan,brief) == ("revisions","structural")
    args = dict(required_ids=["A-1","B-1","B-2"], verified_ids=["A-1","B-1","B-1","C-2"])
    result = json.loads(sp.run("revisions",args))
    assert result["matched_once"] == 1
    assert result["discrepancies"]==3 and result["missing"]==["B-2"]
    assert result["duplicate"]==["B-1"] and result["unexpected"]==["C-2"]
    with pytest.raises(ValueError):
        sp.revisions(["A"," A "],[])
    assert sp.revisions(["A"],[])["missing"]==["A"]


def test_aggregate_tool_from_agent():
    agent=serve.Agent(SimpleNamespace(specialists=("electrical","estimate"),log=AsyncMock()))
    names={spec["function"]["name"] for spec in agent.tools}
    assert {"check_estimate_total","check_cable_schedule"} <= names
    row=dict(id="X1",load_A=80,protection_A=100,tabulated_A=120,derating_factor=.8,
             drop_mV_per_A_m=2,one_way_m=50,nominal_V=400,limit_pct=3)
    result=json.loads(asyncio.run(agent.run_tool("check_cable_schedule",
                        dict(required_ids=["X1","X2"],rows=[row]))))
    assert result["missing"]==["X2"] and result["failed_rows"]==1
    assert result["violations"]==[["X1",["protection_margin_A"]]]
    assert agent.crosscheck.results["electrical"]=="review"
    assert 'X1' not in str(agent.session.log.await_args_list)
    assert not serve.Agent(agent.session,read_only=True).batch_tools


def test_estimate_detects_canceling_errors_and_adjustments():
    rows=[dict(id="A",quantity=4,unit_rate=5,stated_total=18,tolerance=.01),
          dict(id="B",quantity=2,unit_rate=7,stated_total=16,tolerance=.01)]
    args=dict(required_ids=["A","B"],rows=rows,signed_adjustments=-2,
              grand_total=32,total_tolerance=.01)
    result=json.loads(sp.batch("estimate",args))
    assert not result["total_mismatch"] and result["failed_rows"]==2
    rows[0]["stated_total"]=20
    rows[1]["stated_total"]=14
    result=json.loads(sp.batch("estimate",dict(args,grand_total=34)))
    assert result["total_mismatch"] and result["failed_rows"]==0
    assert not json.loads(sp.batch("estimate",args))["total_mismatch"]
    for edit in [dict(grand_total=float("nan")),dict(total_tolerance=-1),
                 dict(required_ids=[]),dict(rows=rows*60),dict(rows=[{}])]:
        with pytest.raises(ValueError):
            sp.batch("estimate",dict(args,**edit))


def test_challenge_bounded_across_resumes():
    session=SimpleNamespace(specialists=("electrical",),time_left=lambda:900,
                            log=AsyncMock(),final_message="")
    agent=serve.Agent(session)
    reply=serve.Reply()
    reply.finish="stop"
    reply.text="ready"
    agent.complete=AsyncMock(return_value=reply)
    agent.trace_turn=AsyncMock()
    assert asyncio.run(agent.loop())=="ready"
    assert agent.complete.await_count==3
    assert asyncio.run(agent.resume("review"))=="ready"
    assert agent.complete.await_count==4
    assert "outcome=unanswered" in str(session.log.await_args_list)
    low=sp.Review(["estimate"])
    assert low.challenge(240)
    assert not low.challenge(240)
    low.results["estimate"]="missing_inputs"
    assert not low.challenge(900)


def test_decimal_boundary_and_multiple_lines():
    review = sp.Review(["estimate"])
    row = dict(quantity=3,unit_rate=.10,stated_total=.30,tolerance=0)
    exact = sp.run("estimate",row)
    assert json.loads(exact)["reconciliation_margin"] == 0
    review.record("estimate",sp.run("estimate",dict(row,stated_total=.31)))
    review.record("estimate",exact)
    assert "flagged" in review.challenge(800)
