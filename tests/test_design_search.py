from itertools import product
from random import Random

import pytest
from design_search import solve, replay


def option(key,cost,x,**kwargs):
    return dict(id=key,cost=cost,values={"load":x},checks={"duty":"PASS"},**kwargs)


def test_conflicting_equal_resources_and_negative_credit():
    groups={"A":[option("a",0,3,excludes=["b"]),option("c","0.1",3,requires=["b"])],
            "B":[option("b","0.2",-1,requires=["c"])]}
    limits={"load":[2,2]}
    ans=solve(groups,limits)
    assert ans["status"]=="OPTIMAL"
    assert ans["candidates"]==[dict(ids=["c","b"],cost="0.3",totals={"load":"2"})]
    assert replay(["b","c"],groups,limits)==ans["candidates"][0]
    with pytest.raises(ValueError):
        replay(["a","b"],groups,limits)
    with pytest.raises(ValueError):
        replay(["a","a"],groups,limits)
    groups["B"][0]["values"]["load"]=0
    with pytest.raises(ValueError):
        replay(["b","c"],groups,limits)


@pytest.mark.parametrize("checks",[{},{"duty":"UNKNOWN"},{"other":"PASS"}])
def test_unresolved(checks):
    rows=[option("a",1,1)]
    rows[0]["checks"]=checks
    args=dict(groups={"A":rows},bounds={"load":[0,None]},mandatory={"A":["duty"]})
    assert solve(**args)["status"]=="UNKNOWN"
    rows.append(option("b",2,2))
    assert solve(**args)["status"]=="FEASIBLE"
    with pytest.raises(ValueError):
        replay(["a"],**args)


def test_interruption():
    groups={"A":[option("a",1,3),option("b",2,2)]}
    limits={"load":[None,3]}
    assert solve(groups,limits,seconds=0)["status"]=="UNKNOWN"
    res=solve(groups,limits,node_limit=1)
    assert res["status"]=="FEASIBLE" and res["truncated"]
    assert res["candidates"][0]["ids"]==["a"]
    assert solve(groups,{"load":[None,1]})["status"]=="INFEASIBLE"


def test_random_against_enumeration():
    rng=Random(87)
    for _ in range(100):
        names=[str(i) for i in range(12)]
        groups={str(i):[option(str(i*3+j),rng.randint(-3,3),rng.randint(-4,4),
                               excludes=rng.sample(names,rng.randint(0,1)),
                               requires=rng.sample(names,rng.randint(0,1)))
                        for j in range(3)] for i in range(4)}
        acceptable=[]
        for rows in product(*groups.values()):
            ids=[r["id"] for r in rows]
            if any(x in ids for row in rows for x in row["excludes"]):
                continue
            if not all(x in ids for row in rows for x in row["requires"]):
                continue
            if -2<=sum(r["values"]["load"] for r in rows)<=3:
                acceptable.append((sum(r["cost"] for r in rows),ids))
        ans=solve(groups,{"load":[-2,3]})
        assert ans["status"]==("OPTIMAL" if acceptable else "INFEASIBLE")
        assert [(int(c["cost"]),c["ids"]) for c in ans["candidates"]]==sorted(acceptable)[:3]


@pytest.mark.parametrize("bad",[dict(values={}),dict(cost="NaN"),dict(requires=["stray"]),
                                dict(exclude=["a"]),dict(cost=True)])
def test_invalid_inputs(bad):
    row=option("a",1,2)
    row.update(bad)
    with pytest.raises(ValueError):
        solve({"A":[row]},{"load":[0,3]})
