"""Synthetic centerline search, no IFC or task files required."""
import json
import random
import pytest
from route_search import solve


BOX = [[0,0,0],[100,100,10]]
A = dict(id='A',start=[10,50,5],end=[90,50,5],radius=2,clearance=1)
WALL = [[40,30,0],[40,70,10]]


def test_straight():
    result = solve(BOX,[],[A],alternatives=1)
    assert result['status']=='CANDIDATE'
    c = result['candidates'][0]
    assert c['routes']['A']==[A['start'],A['end']]
    assert (c['length'], c['bends'])==(80,0)
    assert json.loads(json.dumps(result))==result


def test_thin_wall_and_alternatives():
    result = solve(BOX,[WALL],[A],bend_cost=8)
    assert len(result['candidates'])>=2
    sides = set()
    for c in result['candidates']:
        points = c['routes']['A']
        for p,q in zip(points,points[1:]):
            assert sum(x!=y for x,y in zip(p,q))==1
            if min(p[0],q[0])<=40<=max(p[0],q[0]):
                assert p[1]<27 or p[1]>73
                sides.add(p[1]<27)
    assert sides=={True,False}
    assert result['candidates'][0]['cost']==pytest.approx(80+2*23.001+16)


def test_go_over():
    wall = [[40,0,0],[41,100,30]]
    c = solve([[0,0,0],[100,100,100]],[wall],[A])['candidates'][0]
    assert max(p[2] for p in c['routes']['A'])>33


def test_reorder_when_first_route_blocks_later_port():
    b = dict(A,id='B',start=[50,50,5],end=[50,90,5],clearance=2)
    c = solve(BOX,[],[A,b],alternatives=1)['candidates'][0]
    assert c['order']==['B','A']
    assert c['routes']['B']==[b['start'],b['end']]
    assert min(p[1] for p in c['routes']['A'])<44


def test_dijkstra_matches_astar():
    rng = random.Random(37)
    for _ in range(15):
        walls = [[[rng.randrange(18,79), rng.randrange(15,48),0],[83, rng.randrange(52,83),10]] for _ in range(3)]
        bend = rng.randrange(1,30)
        def best(algorithm):
            return solve(BOX,walls,[A],bend_cost=bend,algorithm=algorithm,
                         alternatives=1)['candidates'][0]['cost']
        assert best('astar') == best('dijkstra')


@pytest.mark.parametrize('kwargs,reason',[({'seconds':0},'deadline'),({'node_limit':1},'node_limit')])
def test_limits(kwargs,reason):
    r = solve(BOX,[WALL],[A],**kwargs)
    assert r['status']=='UNKNOWN' and not r['candidates'] and r['reason']==reason


def test_incumbent_survives_limit():
    r = solve(BOX,[],[A],node_limit=2)
    assert r['status']=='CANDIDATE' and r['reason']=='node_limit'


@pytest.mark.parametrize('walls',[[[[10,50,5],[11,51,6]]], [[[40,0,0],[41,100,10]]]])
def test_no_feasibility_claim(walls):
    assert solve(BOX,walls,[A])['status']=='UNKNOWN'


@pytest.mark.parametrize('routes',[[A,A],[dict(A,radius=-1)],[dict(A,clearance=float('inf'))],
                                  [dict(A,start=A['end'])],[dict(A,radius=0.0000001)]])
def test_bad_input(routes):
    with pytest.raises(ValueError):
        solve(BOX,[],routes)
