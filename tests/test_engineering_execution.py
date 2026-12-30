"""Synthetic analytical references and integration tests; no model/evaluator calls."""
import asyncio
import json
import math
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from engineering_solvers import frame, hydraulic_network, cfd_duct, sensitivity, Unsolved
import engineering_jobs as jobs
import requirement_checks
from auto_memory import Inventory
from test_package_review import pipeline
from serve import Agent


def beam(q=0,load=-1000):
    return dict(nodes=[dict(id="A",x_m=0,y_m=0,restraint=[True,True,True],load=[0,0,0]),
                       dict(id="B",x_m=2,y_m=0,restraint=[False,False,False],load=[0,load,0])],
                members=[dict(id="AB",start="A",end="B",E_Pa=200e9,A_m2=.01,I_m4=1e-5,q_N_m=q)])


def pipe(a,b,id,length=50):
    return dict(id=id,start=a,end=b,diameter_m=.1,length_m=length,darcy_factor=.02,sum_K=1)


def network():
    return dict(nodes=[dict(id="A",head_m=20),dict(id="B",demand_m3_s=.01,elevation_m=1)],
                pipes=[pipe("A","B","P")])


def duct():
    return dict(width_m=.01,height_m=.01,pressure_gradient_Pa_m=1,viscosity_Pa_s=.001,density_kg_m3=1000)


def test_cantilever_reference():
    r=frame(beam())
    assert r["nodes"]["B"]["uy_m"]==pytest.approx(-1000*2**3/(3*200e9*1e-5))
    assert r["nodes"]["A"]["ry_N"]==pytest.approx(1000)
    assert r["members"]["AB"]["max_abs_moment_Nm"]==pytest.approx(2000)
    assert r["free_residual"]<1e-8


def test_uniform_load_reference():
    model=beam(-2000,0)
    r=frame(model)
    assert r["nodes"]["B"]["uy_m"]==pytest.approx(-2000*2**4/(8*200e9*1e-5))
    assert r["members"]["AB"]["max_abs_moment_Nm"]==pytest.approx(4000)
    assert r["nodes"]["A"]["ry_N"]==pytest.approx(4000)


def test_simply_supported_with_uniform_load():
    model=beam(-1000,0)
    model["nodes"][0]["restraint"]=[True,True,False]
    model["nodes"][1]["restraint"]=[False,True,False]
    r=frame(model)
    assert r["members"]["AB"]["max_abs_moment_Nm"]==pytest.approx(1000*2**2/8)
    assert r["members"]["AB"]["max_abs_local_transverse_m"]==pytest.approx(5*1000*2**4/(384*200e9*1e-5))
    assert r["nodes"]["A"]["ry_N"]==pytest.approx(1000)


def test_mechanism_is_unknown():
    m=beam()
    m["nodes"][0]["restraint"]=[False]*3
    with pytest.raises(Unsolved): frame(m)


def test_series_head_loss():
    r=hydraulic_network(network())
    v=.01/(math.pi*.1**2/4)
    loss=(.02*50/.1+1)*v*v/(2*9.80665)
    assert r["pipes"]["P"]["head_loss_m"]==pytest.approx(loss,rel=1e-6)
    assert r["nodes"]["B"]["pressure_head_m"]==pytest.approx(19-loss,rel=1e-6)


def test_parallel_network():
    m=network()
    m["pipes"].append(pipe("A","B","P2"))
    r=hydraulic_network(m)
    assert r["pipes"]["P"]["flow_m3_s"]==pytest.approx(.005,abs=2e-9)
    assert r["pipes"]["P2"]["flow_m3_s"]==pytest.approx(.005,abs=2e-9)
    assert r["continuity_residual_m3_s"]<2e-9


def test_loop_and_reversed_orientation():
    m=dict(nodes=[dict(id="A",head_m=20),dict(id="B",demand_m3_s=.01),dict(id="C",demand_m3_s=.01)],
           pipes=[pipe("A","B","AB"),pipe("A","C","AC"),pipe("C","B","CB")])
    r=hydraulic_network(m)
    assert r["pipes"]["CB"]["flow_m3_s"]==pytest.approx(0,abs=2e-9)
    m["pipes"][0].update(start="B",end="A")
    rr=hydraulic_network(m)
    assert rr["pipes"]["AB"]["flow_m3_s"]==pytest.approx(-.01,abs=2e-9)


def test_missing_boundary():
    m=network()
    m["nodes"].append(dict(id="C",demand_m3_s=.001))
    with pytest.raises(ValueError): hydraulic_network(m)


def test_square_duct_analytical_series():
    # Published mathematical solution of the fully developed Dirichlet Poisson problem:
    # mean velocity = G a²/(12 mu) [1-192/pi⁵ * sum(tanh(n*pi/2)/n⁵)] for square duct.
    r=cfd_duct(duct())
    exact=1*.01**2/(12*.001)*(1-192/math.pi**5*sum(math.tanh(n*math.pi/2)/n**5 for n in range(1,200,2)))
    assert r["status"]=="converged"
    assert r["mean_velocity_m_s"]==pytest.approx(exact,rel=.01)
    assert r["relative_momentum_residual"]<1e-7


def test_cfd_no_false_confidence():
    assert cfd_duct(dict(duct(),pressure_gradient_Pa_m=1000))["status"]=="unknown"
    assert cfd_duct(dict(duct(),max_relative_grid_error=1e-10))["status"]=="unknown"


def test_sensitivity_auto_cases_and_no_mutation():
    m=beam()
    spec=dict(mode="factorial",parameters=[dict(path="/nodes/1/load/1",values=[-2000]),
        dict(path="/members/0/E_Pa",values=[100e9])],outputs=["/nodes/B/uy_m"])
    r=sensitivity("structural",m,spec)
    assert len(r["cases"])==4 and r["status"]=="converged"
    assert r["ranges"]["/nodes/B/uy_m"]["min"]==pytest.approx(-4*1000*8/(3*200e9*1e-5))
    assert m["nodes"][1]["load"][1]==-1000
    spec["parameters"][1]["values"]=[0]
    assert sensitivity("structural",m,spec)["status"]=="unknown"


def job(file):
    return dict(id="beam",domain="structural",source="Spec §3",revision="A",model=beam(),
        bindings=[dict(file=str(file),result="/nodes/B/uy_m",unit="m",atol=1e-8,rtol=.0001,
                       key="id",item="B",column="deflection",unit_column="unit")])


def test_automatic_gate_without_tool_call(tmp_path,monkeypatch):
    monkeypatch.setenv("PLE_ENGINEERING_EXEC","1")
    p=pipeline(tmp_path,monkeypatch)
    p.session.instruction="Calculate structural analysis"
    p.rule_passes=(); p.audit_rows=[]; p.gate_readable=True
    f=tmp_path/"out.csv"; f.write_text("id,deflection,unit\nB,-0.001333333333,m\n")
    p.paths=[str(f)]
    scratch=tmp_path/"scratch"; scratch.mkdir()
    assert "No converged" in asyncio.run(p.engineering_model_checks())[0]
    (scratch/"engineering_jobs.json").write_text(json.dumps([job(f)]))
    assert asyncio.run(p.engineering_model_checks())==[]
    assert p.audit_rows[-1]["result"]=="PASS"
    before=f.read_bytes()
    assert asyncio.run(p.engineering_model_checks())==[]
    assert f.read_bytes()==before
    f.write_text("id,deflection,unit\nB,-0.0001,m\n")
    assert any(x.startswith("[HARD]") for x in asyncio.run(p.engineering_model_checks()))


@pytest.mark.parametrize("mutant",["wrong_unit","missing","duplicate","no_binding","bad_path","loose_tolerance"])
def test_invalid_job_never_pass(tmp_path,mutant):
    f=tmp_path/"out.csv"; f.write_text("id,deflection,unit\nB,-0.001333333,m\n")
    j=job(f)
    if mutant=="wrong_unit": f.write_text("id,deflection,unit\nB,-0.001333333,mm\n")
    if mutant=="missing": f.write_text("id,deflection,unit\nX,-0.001333333,m\n")
    if mutant=="duplicate": f.write_text("id,deflection,unit\nB,-0.001333333,m\nB,0,m\n")
    if mutant=="no_binding": j["bindings"]=[]
    if mutant=="bad_path": j["bindings"][0]["file"]=str(tmp_path/"secret.csv")
    if mutant=="loose_tolerance": j["bindings"][0]["atol"]=100
    report=jobs.audit_jobs([j],[str(f)],["structural"],time.monotonic()+5)
    assert not report["verified"] and report["unknown"]==1 and report["missing"]


def test_requirement_compile_exact_limit_and_immutable(tmp_path):
    g=Inventory("The pump outlet pressure must be at least 40 kPa.")
    g.seed([],[],0,0); source=next(iter(g.candidates))
    f=str(tmp_path/"x.csv")
    rid=requirement_checks.mapping(g,source,dict(file=f,key="id",item="P1",column="pressure",unit_column="unit"),[f])
    assert g.nodes[rid]["check"]["op"]==">=" and g.nodes[rid]["check"]["target"]=="40"
    assert g.nodes[rid]["unit"]=="kPa"
    with pytest.raises(ValueError): g.put([dict(id=rid,kind="requirement",source="wrong",text="wrong")])
    assert requirement_checks.parse("Outlet pressure must be at least 40 kPa if pump is active.") is None
    assert requirement_checks.parse("Outlet pressure and inlet pressure must be at least 40 kPa.") is None


def test_explicit_json_mapping(tmp_path):
    g=Inventory("result.json /pressure must be at least 40 kPa.")
    g.seed([],[],0,0)
    requirement_checks.bind_explicit(g,[str(tmp_path/"result.json")])
    r=[r for r in g.nodes.values() if r["kind"]=="requirement"]
    assert len(r)==1 and r[0]["check"]["where"]=="/pressure"


def test_tool_execution():
    s=SimpleNamespace(engineering_jobs=True,log=AsyncMock())
    a=Agent(s)
    result=json.loads(asyncio.run(a.run_tool("run_engineering_model",{"job":json.dumps(job("unused"))})))
    assert result["status"]=="converged"
    assert "status=converged" in str(s.log.await_args_list)


def test_controller_queue_replayed_without_scratch_write(tmp_path,monkeypatch):
    monkeypatch.setenv("PLE_ENGINEERING_EXEC","1")
    p=pipeline(tmp_path,monkeypatch)
    p.session.instruction="Structural analysis"
    p.rule_passes=(); p.audit_rows=[]
    f=tmp_path/"out.csv"; f.write_text("id,deflection,unit\nB,-0.001333333333,m\n")
    p.paths=[str(f)]
    s=SimpleNamespace(engineering_jobs=True,engineering_job_store={},log=AsyncMock())
    a=Agent(s)
    result=json.loads(asyncio.run(a.run_tool("run_engineering_model",{"job":json.dumps(job(f))})))
    assert result["queued_for_replay"]
    p.engineering_job_store=s.engineering_job_store
    assert asyncio.run(p.engineering_model_checks())==[]
    assert p.audit_rows[-1]["result"]=="PASS"


def test_sensitivity_replay_cannot_pass_from_baseline_only(tmp_path):
    f=tmp_path/"out.json"
    j=job(f); j["sweep"]=dict(mode="one_at_a_time",parameters=[dict(path="/nodes/1/load/1",values=[-2000])],
                             outputs=["/nodes/B/uy_m"])
    f.write_text(json.dumps({"base":-0.0013333333333,"high":-0.0026666666667,"unit":"m"}))
    def bind(result,where):
        return dict(file=str(f),result=result,where=where,unit_where="/unit",unit="m",atol=1e-8,rtol=.001)
    j["bindings"]=[bind("/nodes/B/uy_m","/base")]
    report=jobs.audit_jobs([j],[str(f)],["structural","sensitivity"],time.monotonic()+5)
    assert report["missing"]==["sensitivity"]
    j["bindings"]=[bind("/sensitivity/cases/0/outputs/~1nodes~1B~1uy_m","/base"),
                   bind("/sensitivity/cases/1/outputs/~1nodes~1B~1uy_m","/high")]
    report=jobs.audit_jobs([j],[str(f)],["structural","sensitivity"],time.monotonic()+5)
    assert report["replayed"]==1 and not report["missing"]


def test_requirements_unknown_not_silently_weakened(tmp_path):
    from evidence import observe
    g=Inventory("The pump outlet pressure must be at least 40 kPa.")
    g.seed([],[],0,0); source=next(iter(g.candidates))
    f=tmp_path/"x.csv"; f.write_text("id,pressure,unit\nP1,30,kPa\n")
    rid=requirement_checks.mapping(g,source,dict(file=str(f),key="id",item="P1",column="pressure",unit_column="unit"),[str(f)])
    node=g.nodes[rid]
    assert observe(node["check"],node["unit"])[0] is False
    f.write_text("id,pressure,unit\nP1,50,kPa\n")
    assert observe(node["check"],node["unit"])[0] is True


def test_legacy_solver_replay(tmp_path):
    f=tmp_path/"x.csv"; f.write_text("id,value,unit\nC,96,A\n")
    j=dict(id="ampacity",domain="electrical",source="Cable schedule",revision="A",
           model=dict(load_A=80,protection_A=90,tabulated_A=120,derating_factor=.8,
                      drop_mV_per_A_m=2,one_way_m=50,nominal_V=400,limit_pct=3),
           bindings=[dict(file=str(f),result="/available_A",key="id",item="C",column="value",
                          unit_column="unit",unit="A",atol=1e-8,rtol=.001)])
    r=jobs.audit_jobs([j],[str(f)],["electrical"],time.monotonic()+5)
    assert r["replayed"]==1


def test_rotation_invariant_frame():
    m=beam()
    m["nodes"][1].update(x_m=0,y_m=2,load=[1000,0,0])
    r=frame(m)
    assert r["nodes"]["B"]["ux_m"]==pytest.approx(1000*8/(3*200e9*1e-5))
    assert r["members"]["AB"]["max_abs_moment_Nm"]==pytest.approx(2000)


def mesh():
    return dict(dx_m=.002,dy_m=.0001,dz_m=.001,wall_distance_m=.00003,
                friction_velocity_m_s=.5,kinematic_viscosity_m2_s=1.5e-5,
                resolved_tke_m2_s2=4,subgrid_tke_m2_s2=1)


def test_les_routing_tool_and_review(monkeypatch):
    import strategy_router, specialists
    monkeypatch.setenv("PLE_ENGINEERING_EXEC","1")
    monkeypatch.setenv("PLE_SPECIALISTS","1")
    brief="LES mesh resolution in CFD"
    offered=specialists.select(strategy_router.select(brief),brief)
    assert "cfd" in offered and jobs.choose(brief,offered)==("les_mesh",)
    s=SimpleNamespace(engineering_jobs=True,log=AsyncMock(),specialists=offered,engineering_job_store={})
    a=Agent(s)
    j=dict(id="wall",domain="les_mesh",source="wall A",revision="1",model=mesh())
    r=json.loads(asyncio.run(a.run_tool("run_engineering_model",{"job":json.dumps(j)})))
    assert r["queued_for_replay"] and a.crosscheck.results["cfd"]=="computed"
    assert r["y_plus"]==pytest.approx(1) and r["dy_plus"]==pytest.approx(10/3)
    assert r["resolved_fraction"]==pytest.approx(.8)
    assert r["filter_width_m"]==pytest.approx((2e-10)**(1/3))


def test_mesh_sweep_and_replay(tmp_path):
    f=tmp_path/"mesh.json"
    f.write_text('{"a":1,"b":2,"unit":"1"}')
    j=dict(id="wall",domain="les_mesh",source="A",revision="1",model=mesh(),
           sweep=dict(mode="one_at_a_time",parameters=[dict(path="/friction_velocity_m_s",values=[1])],
                      outputs=["/y_plus"]),
           bindings=[dict(file=str(f),where="/"+k,unit_where="/unit",unit="1",atol=0,rtol=.0001,
                          result=f"/sensitivity/cases/{i}/outputs/~1y_plus") for i,k in enumerate("ab")])
    domains=["les_mesh","sensitivity"]
    def audit():
        return jobs.audit_jobs([j],[str(f)],domains,time.monotonic()+5)
    assert audit()["replayed_domains"]==domains
    f.write_text('{"a":1,"b":1,"unit":"1"}')
    assert audit()["failed"]==1 and audit()["missing"]==domains
    del j["model"]["subgrid_tke_m2_s2"]
    assert audit()["unknown"]==1


def test_duplicate_job_ids_cannot_pass(tmp_path):
    f=tmp_path/"out.csv"; f.write_text("id,deflection,unit\nB,-0.001333333333,m\n")
    r=jobs.audit_jobs([job(f),job(f)],[str(f)],["structural"],time.monotonic()+5)
    assert r["unknown"]==2 and not r["verified"]


def test_interval_requires_both_limits(tmp_path):
    from evidence import observe
    f=tmp_path/"result.json"
    g=Inventory("result.json /pressure must be greater than 40 kPa and at most 60 kPa.")
    g.seed([],[],0,0)
    requirement_checks.bind_explicit(g,[str(f)])
    limits=[n for n in g.nodes.values() if n["id"].startswith("compiled.")]
    assert len(limits)==2
    for value,passed in [(40,False),(41,True),(60,True),(61,False)]:
        f.write_text(json.dumps(dict(pressure=value)))
        for n in limits:
            n["state"]="PASS" if observe(n["check"],n["unit"])[0] else "FAIL"
        assert bool(g.coverage()[2])==passed


@pytest.mark.parametrize("clause",["under load pressure must be at least 1 Pa.",
                                  "P must be at least 3 Pa and at most 2 Pa.",
                                  "P must be at least 3 Pa and at most 4 kPa.",
                                  "P must be at least 3 Pa and at most 4 Pa if active."])
def test_uncertain_clause(clause):
    assert not requirement_checks.comparisons(clause)


def test_variant_shortfall_despite_matching_export(tmp_path):
    f=tmp_path/"out.csv"; f.write_text("id,deflection,unit\nB,-0.001333333333,m\n")
    j=job(f)
    j["model"]["members"][0]["moment_resistance_Nm"]=3000
    j["sweep"]=dict(mode="one_at_a_time",parameters=[dict(path="/nodes/1/load/1",values=[-2000])],
                    outputs=["/nodes/B/uy_m"])
    r=jobs.audit_jobs([j],[str(f)],["structural"],time.monotonic()+5)
    assert r["replayed"]==1 and r["ledger"][0]["shortfall"]
    assert any("negative margin" in issue for issue in r["issues"])


def test_early_gate_reopens_missing_specialist_once(tmp_path,monkeypatch):
    monkeypatch.setenv("PLE_ENGINEERING_EXEC","1")
    p=pipeline(tmp_path,monkeypatch)
    p.last=object()
    p.total=18000
    p.left=lambda:12000
    p.gate=AsyncMock(return_value=["[CHECK] No converged model replay for applicable specialist candidates: structural"])
    p.resume_in_context=AsyncMock(return_value="review complete")
    asyncio.run(p.early_gate())
    p.resume_in_context.assert_awaited_once()
    assert p.summary=="review complete"
