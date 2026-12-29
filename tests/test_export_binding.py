"""Synthetic exported table tests. Never read a task or use a model."""
import asyncio
import zipfile

import pytest

from evidence_repair import bind_table_rules, bind_exports
from test_evidence_repair import pipeline


RULE = "Each row in panel.csv must have current at most 50 A."


def make_zip(path, entries):
    with zipfile.ZipFile(path, "w") as out:
        for member, text in entries:
            out.writestr(member, text)


def verify(p):
    asyncio.run(bind_exports(p.memory,p.paths,p.session,p.end))
    return asyncio.run(p.verify_memory())


def test_alternate_wording_direct(monkeypatch,tmp_path):
    p = pipeline(monkeypatch,[RULE])
    dest = tmp_path/"panel.csv"
    p.paths = [str(dest)]
    bind_table_rules(p.memory,p.paths)
    for data, state in [("50000,mA","PASS"),("51,A","FAIL"),("1,N","UNKNOWN")]:
        dest.write_text("current,unit\n"+data)
        asyncio.run(p.verify_memory())
        assert p.memory.nodes["table.src.001"]["state"] == state


def test_actual_archive_repack_then_ambiguity(monkeypatch,tmp_path):
    p = pipeline(monkeypatch,[RULE])
    dest = tmp_path/"submission.zip"
    p.paths = [str(dest)]
    (tmp_path/"panel.csv").write_text("current,unit\n1,A")
    verify(p)
    assert not p.memory.coverage()[1]
    for value, state in [(51,"FAIL"), (50,"PASS")]:
        make_zip(dest,[("outputs/panel.csv",f"current,unit\n{value},A")])
        verify(p)
        check = p.memory.nodes["export.src.001"]
        assert check["state"] == state
        assert check["check"]["file"] == str(dest)+"::outputs/panel.csv"
    assert p.review_feedback.fixed == 1
    make_zip(dest,[("outputs/panel.csv","current,unit\n50,A"),("old/panel.csv","current,unit\n99,A")])
    verify(p)
    assert not p.memory.coverage()[1]
    assert p.memory.nodes["export.src.001"]["state"]=="STALE"
    make_zip(dest,[("panel.csv","current,unit\n55,A")])
    verify(p)
    assert p.memory.nodes["export.src.001"]["state"]=="FAIL"


@pytest.mark.parametrize("rules",[
    [RULE[:-1]+" unless exempt."], [RULE, RULE.replace("50","30")],
    [RULE.replace("panel.csv","other.csv")], [RULE.replace("50 A","50 unknown")],
    ["Each circuit must have current at most 50 A."],
])
def test_no_guess(monkeypatch,tmp_path,rules):
    p = pipeline(monkeypatch,rules)
    dest = tmp_path/"submission.zip"
    p.paths = [str(dest)]
    make_zip(dest,[("panel.csv","current,unit\n50,A")])
    verify(p)
    assert not p.memory.coverage()[1]


def test_explicit_archive_and_schedule(monkeypatch,tmp_path):
    p = pipeline(monkeypatch,[
        "In submission.zip::zone/panel.csv, where id=P1, current shall be ≤ 50 A.",
        "In plan.tsv, complete flush before test for each zone."])
    dest = tmp_path/"submission.zip"
    p.paths = [str(dest)]
    make_zip(dest,[("zone/panel.csv","id,current,unit\nP1,55,A"),
                   ("other/panel.csv","id,current,unit\nP1,1,A"),
                   ("plan.tsv","zone\tactivity\tstart\tend\nZ\tflush\t0\t3\nZ\ttest\t3\t4")])
    verify(p)
    assert p.memory.nodes["export.src.001"]["state"]=="FAIL"
    assert p.memory.nodes["export.src.002"]["state"]=="PASS"


def test_corrupt_or_ambiguous_archives(monkeypatch,tmp_path):
    p = pipeline(monkeypatch,[RULE])
    a,b = tmp_path/"a.zip",tmp_path/"b.zip"
    p.paths = [str(a),str(b)]
    make_zip(a,[("panel.csv","current,unit\n50,A")])
    for body in (None,"panel.csv","PANEL.csv","../panel.csv"):
        if body is None:
            b.write_text("not a zip")
        else:
            make_zip(b,[(body,"current,unit\n99,A")])
        verify(p)
        assert not p.memory.coverage()[1]
