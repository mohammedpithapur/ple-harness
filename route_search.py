"""Bounded orthogonal candidate routing on a compressed grid, in world mm.

Use solve(bounds=[[0,0,0],[100,100,100]], obstacles=[],
          routes=[dict(id='p', start=[5,5,5], end=[95,95,5], radius=2, clearance=1)])
Boxes are [lower_xyz, upper_xyz]. Convert placements and units before calling.
Clearance applies to walls too. Touching inflated obstacles is conservatively
blocked. Routes reserve boxes with the larger of the two clearance requirements.
Only centerlines are generated. Recheck real fitting envelopes, port directions,
connectivity, slopes, pressure loss and generated geometry independently.
"""
from decimal import Decimal, InvalidOperation
from heapq import heappop, heappush
from itertools import count
from time import monotonic


_SCALE = 1000000  # exact integer coordinates down to 0.000001 mm
_AXES = range(3)


def _mm(x):
    try:
        d = Decimal(str(x))
    except (ValueError, InvalidOperation):
        raise ValueError("expected numeric mm") from None
    if not d.is_finite() or abs(d) > 10**9 or len(d.as_tuple().digits) > 26:
        raise ValueError("invalid mm magnitude or precision")
    value = d * _SCALE
    if value != value.to_integral_value() or (d and not value):
        raise ValueError("at most six decimal places in mm")
    return int(value)


def _xyz(p):
    if not isinstance(p, (tuple, list)) or len(p) != 3:
        raise ValueError("expected three world coordinates")
    return tuple(map(_mm, p))


def _box(b):
    if not isinstance(b, (tuple, list)) or len(b) != 2:
        raise ValueError("expected [lower_xyz, upper_xyz]")
    lo, hi = map(_xyz, b)
    if any(lo[i] > hi[i] for i in _AXES):
        raise ValueError("reversed box")
    return lo, hi


def _inflate(b, r):
    return tuple(x-r for x in b[0]), tuple(x+r for x in b[1])


def _blocked(p, q, boxes):
    # An axis-aligned segment exactly equals its bounding box, even for a
    # zero-thickness wall between two unblocked grid points.
    lo, hi = tuple(map(min, p, q)), tuple(map(max, p, q))
    return any(l[0] <= hi[0] and h[0] >= lo[0] and
               l[1] <= hi[1] and h[1] >= lo[1] and
               l[2] <= hi[2] and h[2] >= lo[2] for l, h in boxes)


class _Limit(Exception):
    pass


def _find(start, end, bounds, boxes, bend, gap, reverse, astar, tick):
    lo, hi = bounds
    if any(not lo[i] <= p[i] <= hi[i] for i in _AXES for p in (start, end)):
        return None
    if any(_blocked(p, p, boxes) for p in (start, end)):
        return None
    grid = []
    for i in _AXES:
        values = {lo[i], hi[i], start[i], end[i]}
        for low, high in boxes:
            for x in (low[i]-gap, high[i]+gap):
                if lo[i] <= x <= hi[i]:
                    values.add(x)
        grid.append(sorted(values))
    indices = [{x:n for n,x in enumerate(line)} for line in grid]

    def estimate(p):
        return sum(abs(x-y) for x,y in zip(p,end)) if astar else 0

    # The incoming direction affects the next bend charge. Retain distinct
    # arrivals at a point, even if one has higher accumulated cost.
    initial = (start, 0)
    scores = {initial: 0}
    parent = {}
    serial = count()
    queue = [(estimate(start), 0, next(serial), initial)]
    directions = (1, 2, 3, -1, -2, -3)
    if reverse:
        directions = directions[::-1]
    while queue:
        tick()
        _, neg_g, _, key = heappop(queue)
        p, prev = key
        g = -neg_g
        if scores[key] != g:
            continue
        if p == end:
            path = [end]
            while key != initial:
                earlier = parent[key]
                if earlier[1] != key[1]:
                    path.append(earlier[0])
                key = earlier
            return path[::-1]
        for direction in directions:
            if direction == -prev:
                continue
            i = abs(direction)-1
            j = indices[i][p[i]] + (1 if direction > 0 else -1)
            if not 0 <= j < len(grid[i]):
                continue
            q = p[:i] + (grid[i][j],) + p[i+1:]
            candidate = (q, direction)
            cost = g + abs(q[i]-p[i]) + (bend if prev and prev != direction else 0)
            if cost >= scores.get(candidate, cost+1) or _blocked(p,q,boxes):
                continue
            if len(queue) >= 80000 or len(scores) >= 120000:
                raise _Limit("memory_limit")
            parent[candidate] = key
            scores[candidate] = cost
            heappush(queue, (cost+estimate(q), -cost, next(serial), candidate))
    return None


def solve(bounds, obstacles, routes, bend_cost=0, node_limit=20000, seconds=5,
          alternatives=3, gap=0.001, algorithm="astar"):
    """Find up to alternatives complete routes. Use algorithm='dijkstra' to
    disable the heuristic. Limits are shared by all attempts. UNKNOWN means
    no complete candidate was found, never a proof of infeasibility."""
    if type(seconds) not in (int, float) or not 0 <= seconds <= 120:
        raise ValueError("seconds must be in [0,120]")
    deadline = monotonic()+seconds
    if (type(node_limit) is not int or not 0 <= node_limit <= 1000000 or
            type(alternatives) is not int or not 1 <= alternatives <= 8 or
            algorithm not in ("astar", "dijkstra")):
        raise ValueError("invalid search limits or algorithm")
    if not isinstance(routes, list) or not routes or not isinstance(obstacles, list):
        raise ValueError("expected a nonempty list of routes and list of obstacles")
    result = dict(status="UNKNOWN", candidates=[], reason="no_path_found", expanded=0)
    if len(routes)>64 or len(obstacles)>2048:
        return dict(result, reason="input_limit")
    bounds = _box(bounds)
    obstacles = list(map(_box, obstacles))
    bend, gap = _mm(bend_cost), _mm(gap)
    if bend < 0 or gap <= 0:
        raise ValueError("require nonnegative bend cost and positive obstacle gap")
    lines = {}
    horizontal = set()
    for r in routes:
        if not isinstance(r,dict) or not {"id","start","end","radius","clearance"} <= r.keys():
            raise ValueError("each route needs id, start, end, radius and clearance")
        name = r["id"]
        if not isinstance(name,str) or not name.strip() or name in lines:
            raise ValueError("distinct route identifiers required")
        a, b = _xyz(r["start"]), _xyz(r["end"])
        radius, clearance = _mm(r["radius"]), _mm(r["clearance"])
        if a == b or min(radius, clearance)<0:
            raise ValueError("distinct endpoints and nonnegative radius/clearance required")
        if r.get("horizontal"):
            if a[2]!=b[2]: raise ValueError("horizontal run changed elevation")
            horizontal.add(name)
        lines[name] = (a,b,radius,clearance)

    def check_time():
        if monotonic() >= deadline:
            raise _Limit("deadline")

    def tick():
        check_time()
        if result["expanded"] >= node_limit:
            raise _Limit("node_limit")
        result["expanded"] += 1

    names = list(lines)
    orders = [names, names[::-1], sorted(names,key=lambda n:-sum(lines[n][2:]))]
    orders.extend(names[i:]+names[:i] for i in range(1,min(8,len(names))))
    orders = list(dict.fromkeys(map(tuple,orders)))
    seen = set()
    try:
        for attempt in range(len(orders)*4):
            order = orders[attempt % len(orders)]
            variant = attempt // len(orders)
            penalty = (bend, bend, 0, max(bend*4,_SCALE))[variant]
            reserved, paths = [], {}
            length = bends = 0
            for name in order:
                check_time()
                a,b,r,c = lines[name]
                boxes = [_inflate(box,r+c) for box in obstacles]
                boxes.extend(_inflate(box,r+other_r+max(c,other_c))
                             for box,other_r,other_c in reserved)
                window = _inflate(bounds,-r-c)
                if name in horizontal:
                    if not window[0][2]<=a[2]<=window[1][2]:
                        break
                    window = tuple(q[:2]+(a[2],) for q in window)
                path = _find(a,b,window, boxes, penalty, gap,
                             variant % 2, algorithm=="astar",tick)
                if path is None:
                    break
                for p,q in zip(path,path[1:]):
                    check_time()
                    if len(reserved) >= 4096:
                        raise _Limit("reservation_limit")
                    if sum(x!=y for x,y in zip(p,q))!=1 or _blocked(p,q,boxes):
                        raise _Limit("replay_failed")
                    reserved.append(((tuple(map(min,p,q)),tuple(map(max,p,q))),r,c))
                    length += sum(abs(x-y) for x,y in zip(p,q))
                bends += len(path)-2
                paths[name] = tuple(path)
            else:
                signature = tuple(paths[k] for k in names)
                if signature in seen:
                    continue
                seen.add(signature)
                output = {k:[[v/_SCALE for v in p] for p in paths[k]] for k in names}
                result["candidates"].append(dict(routes=output,length=length/_SCALE,
                    bends=bends,cost=(length+bend*bends)/_SCALE, order=list(order)))
                result.update(status="CANDIDATE",reason="verified_centerlines")
                if len(seen) >= alternatives:
                    break
    except _Limit as exc:
        result["reason"] = str(exc)
    result["candidates"].sort(key=lambda item:(item["cost"], item["bends"]))
    return result
