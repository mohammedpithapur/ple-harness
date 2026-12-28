import asyncio
import pytest
from test_evidence_repair import pipeline
from evidence_repair import bind_table_rules, worse
from retrieval import Retrieval
from evidence import observe
import reqscan


def test_sequence_from_source(monkeypatch,tmp_path):
    monkeypatch.setenv("PLE_ENFORCE","1")
    text="In plan.csv, for each zone, complete flush before passivate."
    p=pipeline(monkeypatch,[text])
    f=tmp_path/"plan.csv"
    p.paths=[str(f)]
    bind_table_rules(p.memory,p.paths)
    assert p.memory.coverage()[1]
    for second,state in [(1,"FAIL"),(2,"PASS"),(3,"PASS")]:
        f.write_text(f"zone,activity,start,end\nA,flush,0,2\nA,passivate,{second},4\n")
        asyncio.run(p.verify_memory())
        assert p.memory.nodes["table.src.001"]["state"]==state
    assert p.review_feedback.fixed==1
    f.write_text("zone,activity,start,end\nA,flush,0,2\nB,passivate,4,5\n")
    asyncio.run(p.verify_memory())
    assert p.memory.nodes["table.src.001"]["state"]=="UNKNOWN"


def test_detect_without_guessing(monkeypatch,tmp_path):
    text="Complete flushing before passivation for each circuit."
    assert reqscan.score_of(text)>=2
    p=pipeline(monkeypatch,[text])
    bind_table_rules(p.memory,["plan.csv"])
    assert p.memory.candidates and not p.memory.coverage()[1]
    assert text in Retrieval().context(p.memory,("hydraulic",),"build")


def test_all_with_conversion(monkeypatch,tmp_path):
    p=pipeline(monkeypatch,["In plan.csv, each row pressure must not exceed 3 bar."])
    f=tmp_path/"plan.csv"
    p.paths=[str(f)]
    bind_table_rules(p.memory,p.paths)
    for extra,state in [("301,kPa","FAIL"),("300,kPa","PASS"),("2,N","UNKNOWN")]:
        f.write_text("pressure,unit\n3,bar\n"+extra)
        asyncio.run(p.verify_memory())
        assert p.memory.nodes["table.src.001"]["state"]==state


def test_capacity_and_coverage(tmp_path):
    f=tmp_path/"table.tsv"
    f.write_text("id\tfrom\tuntil\tstaff\na\t0\t2\t3\nb\t1\t2\t2\nc\t2\t3\t5\n")
    c=dict(file=str(f),op="capacity",start="from",end="until",column="staff",target="5")
    assert observe(c,"1")[0]
    assert not observe(dict(c,target="4"),"1")[0]
    coverage=dict(file=str(f),op="covers",column="id",target='["b","c"]')
    assert observe(coverage,"")[0]
    assert not observe(dict(coverage,target='["a","z"]'),"")[0]
    with pytest.raises(ValueError):
        observe(dict(c,start="until"),"1")


def test_no_unsafe_rollbacks():
    assert worse({"a":"PASS"},{"a":"FAIL"})
    assert not worse({"a":"PASS"},{"a":"UNKNOWN"})
    assert not worse({"a":"PASS"},{"a":"FAIL","b":"PASS"})
    assert not worse({"a":"PASS","b":"FAIL"},{"a":"FAIL","b":"PASS"})


def test_gap_visible(monkeypatch):
    monkeypatch.setenv("PLE_ENFORCE","1")
    p=pipeline(monkeypatch,["Each circuit must achieve a flushing velocity of at least 1.5 m/s."])
    assert "src.001" in str(asyncio.run(p.verify_memory()))


def test_suggest_unscoped_checks_without_fabricating_a_verdict():
    from evidence_repair import binding_hint
    text="Each circuit must achieve a flushing velocity of at least 1.5 m/s."
    assert binding_hint(text)==dict(op="all>=",column="flushing_velocity",scope="circuit",target="1.5",unit="m/s")
    assert binding_hint("Complete flushing before passivation for each circuit.")==dict(
        op="before",item="flushing",target="passivation",key="circuit")
    assert binding_hint(text[:-1]+" unless exempt.") is None
