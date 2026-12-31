import asyncio
from unittest.mock import AsyncMock
import pytest
import assurance
import serve
from test_package_review import pipeline
from test_assurance import setup_review
from test_auto_replay import cable


@pytest.mark.parametrize("edit", ["fix","unchanged","worse","exception","lost","remove_bad"])
def test_final_export_transaction(tmp_path,monkeypatch,edit):
    for flag in ("PLE_ENGINEERING_EXEC","PLE_MEMORY","PLE_AUTO_MEMORY","PLE_REPAIR","PLE_VERIFIED_REPAIR","PLE_ENFORCE"):
        monkeypatch.setenv(flag,"1")
    p=pipeline(tmp_path,monkeypatch)
    p.session.instruction="Check electrical cable sizing."
    p.specialists=["electrical"]
    p.last=object()
    p.summary="old"
    f=tmp_path/"panel.csv"
    original="id,available_A,unit\nC,91,A\nD,96,A\n"
    f.write_text(original)
    p.paths=[str(f)]
    p.engineering_job_store={"C":cable(),"D":cable("D")}
    async def resume(*a,**kw):
        assert "Solver job" in a[2]
        if edit!="unchanged":
            f.write_text(original.replace("C,91","C,96"))
        if edit=="worse":
            f.write_text(f.read_text().replace("D,96","D,92"))
        if edit=="remove_bad":
            del p.engineering_job_store["C"]
        if edit=="lost":
            del p.engineering_job_store["D"]
        if edit=="exception":
            raise TimeoutError()
        return "new"
    p.resume_in_context=AsyncMock(side_effect=resume)
    asyncio.run(p.strict_repair())
    assert p.resume_in_context.await_count==1, p.log.await_args_list
    assert f.read_text()==(original.replace("C,91","C,96") if edit=="fix" else original)
    assert p.summary==("new" if edit=="fix" else "old")
    assert "D" in p.engineering_job_store
    assert p.execution_report["replayed"]==(2 if edit=="fix" else 1)


def test_review_tool():
    buf=[]
    row=dict(issue="bad",where="row 2",source="A",evidence="1 > 0",fix="reduce")
    assert "Rejected" in assurance.record_review(buf,dict(row,source=""))
    assert not buf
    assert "Recorded" in assurance.record_review(buf,row)
    assert assurance.review_result("UNKNOWN",buf)==("tool",[row])
    assert assurance.review_result("UNKNOWN",[])[0]=="unavailable"
    assert assurance.review_result("[]",[])[0]=="clear"
    assert assurance.audit_tool(serve.tool)["function"]["name"]=="record_review"


def test_format_retry(monkeypatch):
    monkeypatch.setenv("PLE_VERIFIED_REPAIR","1")
    p=setup_review(monkeypatch)
    monkeypatch.setattr(assurance,"plan",lambda *a:["numbers"])
    p.phase=AsyncMock(side_effect=["not JSON","UNKNOWN"])
    p.log=AsyncMock()
    asyncio.run(p.independent_reviews())
    assert p.phase.await_count==2
    assert p.phase.await_args.kwargs["only_tools"]==()
    p.resume_in_context.assert_not_awaited()


def test_recovery(tmp_path):
    import json
    from dev.outcome import outcome
    f=tmp_path/"results.json"
    row=dict(id="task",measured=False,score=0,kind="grader failed")
    def save():
        f.write_text(json.dumps(dict(complete=row["measured"],unmeasured=[],tasks=[row])))
    save()
    assert outcome(tmp_path,"task",1)==("none","none","grader")
    row.update(measured=True,kind="ok")
    save()
    assert outcome(tmp_path,"task",1)==("0","checkpoint","manifest_missing")
    assert outcome(tmp_path,"other",124)==("none","none","deadline_or_kill")
    (tmp_path/"artifacts").mkdir()
    (tmp_path/"artifacts"/"manifest.json").write_text('{"tasks":{"task":{"reward":0.1}}}')
    assert outcome(tmp_path,"task",0)[2]=="conflict"
    row.update(score=.1)
    save()
    assert outcome(tmp_path,"task",0)==("0.1","manifest","ok")


def test_builder_review_requires_real_inputs(tmp_path,monkeypatch):
    monkeypatch.setenv("PLE_ENGINEERING_EXEC","1")
    p=pipeline(tmp_path,monkeypatch)
    p.specialists=["electrical"]
    p.session.instruction="Cable sizing"
    p.paths=[str(tmp_path/"panel.csv")]
    p.sync_archives=AsyncMock()
    answer=asyncio.run(p.pre_finish_review())
    assert "electrical" in answer and "never fabricate" in answer
    assert p.execution_report["unexecuted"]==["electrical"]
    p.engineering_job_store={"C":cable()}
    (tmp_path/"panel.csv").write_text("id,available_A,unit\nC,96,A\n")
    assert asyncio.run(p.pre_finish_review())==""
