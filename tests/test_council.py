"""Offline end-to-end tests on synthetic exports, including ignored suggestions."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
import zipfile
import pytest
from test_package_review import pipeline, harness
from test_rulecheck import sample
from engineering_review import trace
from serve import Agent


def make(tmp_path,monkeypatch):
    monkeypatch.setenv("PLE_COUNCIL","1")
    monkeypatch.setenv("PLE_EXEC_RULES","1")
    p = pipeline(tmp_path,monkeypatch)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    table = tmp_path / "lines.csv"
    p.paths = [str(table)]
    table.write_text("id,value,units\nA,6,USD\nB,8,USD\nTOTAL,14,USD")
    return p,scratch,table


def test_reopen_and_mutate(tmp_path,monkeypatch):
    p,scratch,table = make(tmp_path,monkeypatch)
    table.write_text("item,v,units\nP1,4,ft/s\nP2,5,ft/s")
    rule = dict(sample(table),source="private-basis")
    (scratch/"rules.json").write_text(json.dumps([rule]))
    original=table.read_bytes()
    assert asyncio.run(p.executable_rules())==[]
    assert len(p.rule_passes)==1 and p.audit_rows[0]["result"]=="PASS"
    assert "private-basis" not in str(p.log.await_args_list)
    assert "detected=3" in str(p.log.await_args_list)
    assert table.read_bytes()==original
    table.write_text("item,v,units\nP1,2,ft/s\nP2,5,ft/s")
    assert asyncio.run(p.executable_rules())[0].startswith("[HARD]")
    assert not p.rule_passes


def test_ignored_tools_once(tmp_path,monkeypatch):
    p,scratch,table = make(tmp_path,monkeypatch)
    assert "No numeric" in asyncio.run(p.executable_rules())[0]
    assert not asyncio.run(p.executable_rules())
    assert not p.rule_passes


@pytest.mark.parametrize("mutant",["missing","unit","duplicate","masked","total"])
def test_exact_replay(tmp_path,monkeypatch,mutant):
    p,scratch,table = make(tmp_path,monkeypatch)
    archive=tmp_path/"final.zip"
    p.paths=[str(archive)]
    rule=dict(source="schedule",revision="D",file=str(archive)+"::lines.csv",key="id",
              value="value",units="units",unit="USD",items={"A":["2","3"],"B":["2","4"]},total_id="TOTAL")
    (scratch/"products.json").write_text(json.dumps([rule]))
    with zipfile.ZipFile(archive,"w") as z:
        z.write(table, "lines.csv")
    assert asyncio.run(p.executable_rules())==[]
    assert p.audit_rows[0]["result"]=="PASS"
    change={"missing":"A,14,USD","unit":"A,6,ft\nB,8,USD","duplicate":"A,6,USD\nA,8,USD",
            "masked":"A,5,USD\nB,9,USD","total":"A,6,USD\nB,8,USD"}[mutant]
    with zipfile.ZipFile(archive,"w") as z:
        z.writestr("lines.csv", "id,value,units\n"+change+"\nTOTAL,"+
                   ("10" if mutant=="total" else "14")+",USD")
    assert asyncio.run(p.executable_rules())
    assert not p.rule_passes


def test_selection_replay(tmp_path,monkeypatch):
    p,scratch,table=make(tmp_path,monkeypatch)
    groups={"motor":[dict(id="a",cost=1,values={"W":4},checks={"duty":"PASS"}),
                     dict(id="b",cost=2,values={"W":2},checks={"duty":"PASS"})]}
    rule=dict(source="catalogue",revision="D",file=str(table),group="group",option="choice",
              model=dict(groups=groups,mandatory={"motor":["duty"]},bounds={"W":[0,3]}))
    (scratch/"selection.json").write_text(json.dumps(rule))
    table.write_text("group,choice\nmotor,b")
    assert not asyncio.run(p.executable_rules())
    assert p.rule_passes
    table.write_text("group,choice\nmotor,a")
    assert asyncio.run(p.executable_rules()) and not p.rule_passes


def test_unknown_requirements():
    graph=SimpleNamespace(nodes={"r":dict(kind="requirement",state="PASS"),"i":dict(kind="source")})
    records,counts=trace(graph,[])
    assert len(records)==1 and "UNKNOWN=1" in counts


def test_plain_builder_tools(tmp_path,monkeypatch):
    p,scratch,table=make(tmp_path,monkeypatch)
    for k in ("PLE_ROUTER","PLE_PLAINSTART"):
        monkeypatch.setenv(k,"1")
    monkeypatch.setenv("PLE_REGFLOOD","0")
    p.session.instruction="Select equipment to minimize cost. Route MEP piping. Produce an IFC model in `output/design.ifc`."
    p.phase=AsyncMock(return_value="draft")
    p.gate=AsyncMock(return_value=[])
    p.final=AsyncMock(return_value="final")
    p.sync_archives=AsyncMock()
    asyncio.run(p.run_thin())
    prompt=p.phase.await_args.args[2]
    for name in ("design_search","route_search"):
        assert name+".solve" in prompt and (scratch/(name+".py")).exists()
    call="cd "+str(scratch)+" && python3 -c 'import route_search as r; r.solve([[0]*3,[100]*3],[],[dict(id=\"p\",start=[5]*3,end=[90]*3,radius=1,clearance=1)])'"
    assert "status=CANDIDATE" in asyncio.run(p.session.exec(call,10))["output"]


def test_search_log_only(monkeypatch):
    monkeypatch.setenv("PLE_COUNCIL","1")
    s=SimpleNamespace(limits={},time_left=lambda:1500,log=AsyncMock(),
                      exec=AsyncMock(return_value=dict(exit_code=0,output="private\nsearch: module=design_search status=OPTIMAL candidates=2\n")))
    asyncio.run(Agent.bash(SimpleNamespace(session=s,finish_margin=30),"stub"))
    s.log.assert_awaited_once_with("search: module=design_search status=OPTIMAL candidates=2")


def test_passing_table_does_not_clear_drawing():
    ledger,counts=trace(None,[dict(result="PASS")],["package.zip"],{"package.zip":["table.csv","plan.ifc"]})
    assert "PASS=1" in counts and "UNKNOWN=1" in counts
    assert ledger[-1]["location"]=="package.zip::plan.ifc"


def test_duplicate_rule_field(tmp_path,monkeypatch):
    p,scratch,table=make(tmp_path,monkeypatch)
    (scratch/"rules.json").write_text('[{"limit":1,"limit":2}]')
    p.gate_readable=True
    assert asyncio.run(p.executable_rules())
    assert not p.gate_readable


def test_checker_deadline_cannot_provoke_rollback(tmp_path,monkeypatch):
    p,scratch,table=make(tmp_path,monkeypatch)
    table.write_text("item,v,units\nP1,4,ft/s\nP2,5,ft/s")
    (scratch/"rules.json").write_text(json.dumps([sample(table)]))
    p.left=lambda: harness.FINAL_SEC + 10
    p.gate_readable=True
    assert asyncio.run(p.executable_rules())
    assert not p.rule_passes and not p.gate_readable


def test_whole_gate_keeps_incomplete_document_unknown(tmp_path,monkeypatch):
    p,scratch,table=make(tmp_path,monkeypatch)
    doc=tmp_path/"report.md"
    doc.write_text("Quantity summary for the issued bill.")
    p.paths.append(str(doc))
    table.write_text("item,v,units\nP1,4,ft/s\nP2,5,ft/s")
    (scratch/"rules.json").write_text(json.dumps([sample(table)]))
    first=asyncio.run(p.gate())
    assert any("Independent review required" in s for s in first)
    assert {r["result"] for r in p.trace_ledger}=={"PASS","UNKNOWN"}
    table.write_text("item,v,units\nP1,1,ft/s\nP2,5,ft/s")
    second=asyncio.run(p.gate())
    assert not any("Independent review required" in s for s in second)
    assert {r["result"] for r in p.trace_ledger}=={"FAIL","UNKNOWN"}
