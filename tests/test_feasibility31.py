"""Synthetic controls using the production file gate and isolated numerical replay."""
from unittest.mock import AsyncMock
import asyncio
import pytest
import assurance, engineering_jobs, feasibility
from test_auto_replay import cable
from test_package_review import pipeline

@pytest.mark.parametrize("offered",[
 ("electrical",),("electrical","bim"),("revisions","electrical","bim","thermal"),
 ("structural","electrical","geotechnical"),("hydraulic","thermal","electrical","bim")])
@pytest.mark.parametrize("edit",["fix","wrong_unit","drop","regress","required_missing","change_model"])
def test_scoped_transaction(tmp_path,monkeypatch,offered,edit):
    for k in ("PLE_ENGINEERING_EXEC","PLE_MEMORY","PLE_AUTO_MEMORY","PLE_REPAIR",
              "PLE_VERIFIED_REPAIR","PLE_ENFORCE","PLE_FEASIBILITY"):
        monkeypatch.setenv(k,"1")
    p=pipeline(tmp_path,monkeypatch)
    p.session.instruction="Check cable sizing." + (" Calculate heat duty." if edit=="required_missing" else "")
    p.specialists=offered
    p.last=object()
    p.summary="old"
    f=tmp_path/"panel.csv"
    original="id,available_A,unit\nC,91,A\nD,96,A\n"
    f.write_text(original)
    p.paths=[str(f)]
    p.engineering_job_store={"C":cable(),"D":cable("D")}
    async def resume(*a,**kw):
        corrected=original.replace("C,91","C,96")
        if edit=="wrong_unit": corrected=corrected.replace("C,96,A","C,96,mA")
        if edit=="regress": corrected=corrected.replace("D,96","D,90")
        if edit=="drop": del p.engineering_job_store["C"]
        if edit=="change_model": p.engineering_job_store["C"]["revision"]="B"
        f.write_text(corrected)
        return "new"
    p.resume_in_context=AsyncMock(side_effect=resume)
    asyncio.run(p.strict_repair())
    p.resume_in_context.assert_awaited_once()
    assert f.read_text()==(original.replace("C,91","C,96") if edit=="fix" else original)
    assert p.summary==("new" if edit=="fix" else "old")
    assert p.engineering_job_store["C"]["revision"]=="A"
    if edit=="required_missing": assert "thermal" in p.execution_report["missing"]

@pytest.mark.parametrize("brief,want",[
 ("Check cable sizing and voltage drop",("electrical",)),
 ("Check structural redlines for omitted references",()),
 ("Verify pipe network pressure drop",("hydraulic",)),
 ("Verify heat duty and ampacity",("electrical","thermal")),
 ("Review cable sizing but do not compute heat duty",("electrical",)),
 ("Assess LES mesh resolution",("les_mesh",)),
 ("Calculate bounding box clearance",("bim",)),
 ("Compute bearing capacity",("geotechnical",)),
 ("Calculate pipe head loss",("hydraulic_pipe",)),
 ("Compute support reactions",("structural_beam",)),
])
def test_brief_scope(brief,want):
    assert feasibility.required(brief,["bim","thermal"],engineering_jobs.choose)==want

def test_focus():
    roles=assurance.plan([],["electrical"])
    assert assurance.targeted_plan(roles,["numeric"],["electrical"])==["coverage","numbers","delivery"]
