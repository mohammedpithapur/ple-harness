"""Differential tests vs exhaustive enumeration on synthetic catalogues."""
import itertools
import random
import pytest
from plekit import choose_joint, SearchLimit, NoFeasible


def trial(seed):
    rng = random.Random(seed)
    groups = {i: [dict(cost=rng.randint(1,50), power=rng.randint(1,10), capacity=rng.randint(1,20))
                  for _ in range(3)] for i in range(5)}
    limits = dict(power=(0,rng.randint(12,40)), capacity=(rng.randint(30,85),None))
    return groups, limits


def valid(rows,limits):
    return sum(r['power'] for r in rows)<=limits['power'][1] and sum(r['capacity'] for r in rows)>=limits['capacity'][0]


def test_differential():
    feasible = independent = 0
    for seed in range(500):
        groups,limits = trial(seed)
        oracle = min((sum(r['cost'] for r in rows) for rows in itertools.product(*groups.values())
                      if valid(rows,limits)), default=None)
        greedy = [min(rows,key=lambda x:x['cost']) for rows in groups.values()]
        independent += int(valid(greedy,limits))
        if oracle is None:
            with pytest.raises(NoFeasible):
                choose_joint(groups,limits)
            continue
        feasible += 1
        chosen, totals = choose_joint(groups,limits)
        assert set(chosen)==set(groups) and all(chosen[k] in groups[k] for k in groups)
        assert totals['cost']==oracle and valid(list(chosen.values()),limits)
    print('feasible',feasible,'individual cheapest feasible',independent,'infeasible',500-feasible)


def test_bounded_and_invalid():
    groups,limits = trial(10)
    with pytest.raises(SearchLimit):
        choose_joint(groups,limits,max_steps=0)
    with pytest.raises(ValueError):
        choose_joint(groups,{'power':(5,2)})
    with pytest.raises(ValueError):
        choose_joint({'A':[dict(cost=1,power=-1)]},{'power':(0,7)})
    with pytest.raises(NoFeasible):
        choose_joint({'A':[]},{'power':(0,7)})


def test_old_grid_limit():
    from plekit import choose
    with pytest.raises(ValueError, match="combinations"):
        choose({i:list(range(10)) for i in range(20)}, {}, reserve=0)


def test_large_grid():
    groups = {i: [dict(cost=j*j,load=j) for j in range(1,11)] for i in range(20)}
    assert choose_joint(groups,dict(load=(100,100)))[1]=={'load':100,'cost':500}


@pytest.mark.parametrize('enabled,ready,request_text,offer', [
    ('1', True, 'Minimize installed cost', True),
    ('1', False, 'Minimize installed cost', False),
    ('1', True, 'Write a cost estimate', False),
    ('0', True, 'Minimize installed cost', False)])
def test_thin_route(monkeypatch, enabled, ready, request_text, offer):
    import asyncio, time
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import harness
    p = harness.Pipeline.__new__(harness.Pipeline)
    p.session = SimpleNamespace(instruction=request_text)
    p.total, p.end = 10800, time.monotonic()+10000
    p.fatal, p.paths, p.summary, p.last = '', [], '', None
    p.flood_started, p.on_agent, p.kit_ready = False, None, ready
    p.apply_deliverables = lambda c: None
    p.register_files = lambda: []
    p.phase = AsyncMock(return_value='done')
    p.log = AsyncMock()
    p.gate = AsyncMock(return_value=[])
    p.final = AsyncMock(return_value='end')
    p.sync_archives = AsyncMock()
    monkeypatch.setenv('PLE_PLAINSTART','1')
    monkeypatch.setenv('PLE_REGFLOOD','0')
    monkeypatch.setenv('PLE_JOINT_SOLVE',enabled)
    asyncio.run(p.run_thin())
    assert ('choose_joint' in p.phase.await_args_list[0].args[2]) == offer
