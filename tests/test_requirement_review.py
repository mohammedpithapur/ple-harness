import zipfile
import pytest
from auto_memory import Inventory
from evidence import observe
from requirement_checks import bind_explicit, review_gaps


def compile_rules(text, paths):
    graph=Inventory(text)
    graph.seed([],[],0,0)
    bind_explicit(graph,paths)
    return graph


def verify(graph):
    batch=[]
    for rid,n in graph.nodes.items():
        if n.get("check"):
            ok,msg=observe(n["check"],n["unit"])
            batch.append((rid,"PASS" if ok else "FAIL",msg))
    graph.apply(graph.version,batch)


def test_archive_interval(tmp_path):
    path=tmp_path/"pack.zip"
    graph=compile_rules("In pack.zip::duty.csv, each row current must be at least 1 A and at most 5 A.",[str(path)])
    assert graph.coverage()[1]=={"src.001"}
    for value,ok in [(7,False),(0,False),(3,True)]:
        with zipfile.ZipFile(path,"w") as z:
            z.writestr("duty.csv",f"current,unit\n1,A\n{value},A\n")
        graph.reset_evidence()
        verify(graph)
        assert bool(graph.coverage()[2])==ok
        assert bool(review_gaps(graph))!=ok


@pytest.mark.parametrize("text",[
    "pressure must not fall below 3 Pa.",
    "In pack.zip::../a.csv, each row pressure must not fall below 3 Pa.",
    "In a.csv, each row pressure must not fall below 3 Pa unless offline.",
    "In a.csv, each row pressure must be at least 3 Pa and at most 7 kPa.",
    "In a.csv, each row pressure must not fall below 3 Pa.\nIn a.csv, each row pressure must not fall below 4 Pa.",
])
def test_no_unconfirmed_auto_link(text):
    g=compile_rules(text,["out/a.csv","out/pack.zip"])
    assert g.candidates and not g.coverage()[1]
    assert "src.001" in review_gaps(g)[0]


def test_rotating_review_and_source_privacy():
    g=compile_rules("\n".join(f"Private{i} must not fall below 1 V." for i in range(12)),[])
    notices=[review_gaps(g)[0] for _ in range(3)]
    assert "Private" not in str(notices)
    assert all(k in str(notices) for k in g.candidates)
    assert not g.coverage()[0]


def test_scope_and_unit(tmp_path):
    p=tmp_path/"duty.csv"
    g=compile_rules("In duty.csv, for id=P2, pressure must not fall below 3 Pa.",[str(p)])
    assert len(g.coverage()[1])==1
    p.write_text("id,pressure,unit\nP1,5,Pa\nP2,2,Pa\n")
    verify(g)
    assert g.nodes["bound.src.001"]["state"]=="FAIL"


def test_citation_link_requires_exact_source_and_clause():
    g=compile_rules("Power shall not exceed 3 W.",[])
    original=g.nodes["src.001"]
    r=dict(kind="requirement",text=original["text"],source=original["source"])
    g.put([dict(r,id="wrong",source="not the source")])
    assert not g.coverage()[0]
    g.put([dict(r,id="right")])
    assert g.coverage()==({"src.001"},set(),set())
    assert review_gaps(g)


def test_ambiguous_json_and_backticks():
    clause="In `file.json`, `/voltage` shall not be greater than 3 V."
    g=compile_rules(clause,["a/file.json","b/file.json"])
    assert not g.coverage()[1]
    g=compile_rules(clause,["a/file.json"])
    assert g.coverage()[1]=={"src.001"}
