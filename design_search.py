"""Select one complete option per group. All quantities use agreed source units.

solve(groups={"A":[{"id":"a","cost":"1.1","values":{"W":3},
                    "checks":{"rating":"PASS"},"requires":["b"]}],
              "B":[{"id":"b","cost":2,"values":{"W":4},
                    "checks":{"duty":"PASS"},"excludes":[]}]},
      bounds={"W":[None,8]}, mandatory={"A":["rating"],"B":["duty"]})

All supplied checks are mandatory. Supply independent mandatory names per group
to catch omissions. UNKNOWN cannot qualify. This validates the supplied model
only. Reopen exports and call replay(ids, groups, bounds, mandatory) with IDs
from actual deliverables and fresh source data. Decimal strings avoid float loss.
"""
from decimal import Decimal
import re
from time import monotonic

_SCALE = 10**24


def _number(x):
    s = str(x)
    if len(s) > 60 or not re.fullmatch(r'[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?', s):
        raise ValueError("expected finite decimal")
    sign, digits, exponent = Decimal(s).as_tuple()
    if not -24 <= exponent <= 36:
        raise ValueError("decimal exponent outside supported range")
    return (-1 if sign else 1)*int(''.join(map(str, digits)))*10**(24+exponent)


def _text(n):
    whole, fraction = divmod(abs(n), _SCALE)
    return ('-' if n < 0 else '') + f'{whole}.{fraction:024d}'.rstrip('0').rstrip('.')


def _require(valid, message):
    if not valid:
        raise ValueError(message)


def _name(x):
    return isinstance(x, str) and 0 < len(x) <= 128 and x == x.strip()


def _names(xs):
    _require(isinstance(xs, list) and len(xs) <= 256 and all(map(_name, xs))
             and len(xs) == len(set(xs)), "expected distinct names")
    return frozenset(xs)


def _prepare(groups, bounds, mandatory):
    _require(isinstance(groups, dict) and 0 < len(groups) <= 100
             and all(map(_name, groups)), "expected 1..100 named groups")
    _require(isinstance(bounds, dict) and len(bounds) <= 64
             and all(map(_name, bounds)), "invalid bounds")
    if mandatory is not None:
        _require(isinstance(mandatory, dict) and mandatory.keys() == groups.keys(),
                 "mandatory must cover every group")
    limits = {}
    for key, pair in bounds.items():
        _require(isinstance(pair, list) and len(pair) == 2 and pair != [None, None],
                 "expected [lower,upper], one may be null")
        low, high = (None if v is None else _number(v) for v in pair)
        _require(low is None or high is None or low <= high, "reversed bounds")
        limits[key] = (low, high)
    options, unknown, owners = {}, set(), {}
    for group, rows in groups.items():
        _require(isinstance(rows, list) and rows and len(owners)+len(rows) <= 4096,
                 "empty group or too many options")
        required = _names(mandatory[group]) if mandatory is not None else set()
        options[group] = []
        for row in rows:
            _require(isinstance(row, dict) and _name(row.get('id')) and
                     row.keys() <= {'id','checks','values','cost','requires','excludes'},
                     "invalid option or unsupported fields")
            key = row['id']
            _require(key not in owners, "duplicate option ID")
            owners[key] = group
            checks = row.get('checks', {})
            _require(isinstance(checks, dict) and len(checks) <= 256
                     and all(map(_name, checks)), "invalid checks")
            values = row.get('values', {})
            _require(isinstance(values, dict) and values.keys() == bounds.keys(),
                     "explicit contributions required for all bounds")
            needs, bans = (_names(row.get(field, [])) for field in ('requires','excludes'))
            amounts = tuple(_number(values[k]) for k in bounds)
            cost = _number(row.get('cost'))
            if 'FAIL' in checks.values():
                continue
            if not checks or not required <= checks.keys() or any(v != 'PASS' for v in checks.values()):
                unknown.add(key)
                continue
            options[group].append((cost,key,amounts,needs,bans))
    for rows in options.values():
        for _, _, _, needs, bans in rows:
            _require((needs | bans) <= owners.keys(), "unknown reference")
    return options, limits, owners, unknown


def _replay(ids, options, limits):
    selected = _names(ids)
    _require(len(selected) == len(options), "wrong selection count")
    chosen = []
    for rows in options.values():
        found = [r for r in rows if r[1] in selected]
        _require(len(found) == 1, "missing, ineligible or duplicate group selection")
        chosen.append(found[0])
    for _, _, _, needs, bans in chosen:
        _require(needs <= selected and not bans & selected, "dependency or incompatibility")
    totals = {}
    for i, (key, (low, high)) in enumerate(limits.items()):
        total = sum(row[2][i] for row in chosen)
        _require((low is None or low <= total) and (high is None or total <= high),
                 "violated bound " + key)
        totals[key] = _text(total)
    return dict(ids=[r[1] for r in chosen], cost=_text(sum(r[0] for r in chosen)), totals=totals)


def replay(ids, groups, bounds, mandatory=None):
    """Recompute without search state. Raises ValueError on any invalid selection."""
    options, limits, _, _ = _prepare(groups, bounds, mandatory)
    return _replay(ids, options, limits)


def solve(groups, bounds, mandatory=None, k=3, node_limit=50000, seconds=2):
    """Exact bounded minimization with signed additive resources and pair constraints."""
    _require(type(k) is int and 1 <= k <= 20 and type(node_limit) is int
             and 0 <= node_limit <= 1000000 and type(seconds) in (int, float)
             and 0 <= seconds <= 60, "invalid search budget")
    deadline = monotonic() + seconds
    options, limits, owners, unknown = _prepare(groups, bounds, mandatory)
    ordered = [sorted(rows) for rows in options.values()]
    n = len(ordered)
    best = []
    nodes = 0
    stopped = False
    zero = (0,)*len(bounds)
    suffix = [(0, zero, zero)]*(n+1)
    for i in reversed(range(n)):
        rows = ordered[i]
        if not rows:
            return dict(status="UNKNOWN" if unknown else "INFEASIBLE", candidates=[],
                        nodes=0, unresolved=len(unknown), truncated=False)
        mincost, lower, upper = suffix[i+1]
        columns = list(zip(*(r[2] for r in rows)))
        suffix[i] = (mincost+rows[0][0],
                     tuple(x+min(c) for x,c in zip(lower,columns)),
                     tuple(x+max(c) for x,c in zip(upper,columns)))

    positions = {group:i for i,group in enumerate(groups)}

    def visit(i, cost, ids, totals, pending, forbidden):
        nonlocal nodes, stopped
        if i == n:
            best.append((cost, ids))
            best.sort()
            del best[k:]
            return
        mincost, lower, upper = suffix[i+1]
        for price, key, values, needs, bans in ordered[i]:
            if stopped or nodes >= node_limit or monotonic() >= deadline:
                stopped = True
                return
            nodes += 1
            if len(best) == k and cost+price+mincost > best[-1][0]:
                break
            if key in forbidden or key in bans or bans.intersection(ids):
                continue
            picks = ids+(key,)
            required = (pending | needs).difference(picks)
            if any(positions[owners[x]] <= i for x in required) or required & (forbidden | bans):
                continue
            updated = tuple(x+y for x,y in zip(totals,values))
            if any((lo is not None and x+mx < lo) or (hi is not None and x+mn > hi)
                   for x,mn,mx,(lo,hi) in zip(updated,lower,upper,limits.values())):
                continue
            visit(i+1,cost+price,picks,updated,required,forbidden|bans)

    visit(0,0,(),zero,set(),set())
    results = [_replay(list(ids),options,limits) for _,ids in best]
    if stopped or unknown:
        status = "FEASIBLE" if results else "UNKNOWN"
    else:
        status = "OPTIMAL" if results else "INFEASIBLE"
    return dict(status=status, candidates=results, nodes=nodes, unresolved=len(unknown),
                truncated=stopped)
