"""Read bounded observations inside the task container. No model-supplied code."""
import csv
from decimal import Decimal, localcontext
from io import BytesIO, StringIO
import json
import operator
from pathlib import Path
import re
import sys
import zipfile

LIMIT = 16 * 1024 * 1024
OPS = {"<": operator.lt, "<=": operator.le, "==": operator.eq,
       ">=": operator.ge, ">": operator.gt}


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def read_file(path):
    root, sep, member = path.partition("::")
    p = Path(root)
    if not p.is_file() or p.is_symlink():
        raise ValueError("output missing")
    if sep:
        if (p.suffix.lower()!=".zip" or "\\" in member or ":" in member
                or any(x in ("", ".", "..") for x in member.split("/"))):
            raise ValueError("missing, ambiguous or oversized member")
        with zipfile.ZipFile(p) as z:
            matches = [i for i in z.infolist() if i.filename == member]
            if len(matches) != 1 or matches[0].file_size > LIMIT:
                raise ValueError("missing, ambiguous or oversized member")
            if (matches[0].external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError("missing, ambiguous or oversized member")
            with z.open(matches[0]) as f:
                data = f.read(LIMIT+1)
    else:
        with p.open("rb") as f:
            data = f.read(LIMIT+1)
    if not data or len(data) > LIMIT:
        raise ValueError("empty or oversized output")
    return Path(member or root).suffix.lower(), data


def _label(name):
    return re.sub(r"[ _]+", " ", name.strip()).casefold()


def _field(headers, name):
    indices = [i for i,h in enumerate(headers) if _label(h)==_label(name)]
    if len(indices)!=1:
        raise ValueError("ambiguous header" if indices else "missing header")
    return indices[0]


def _quantity(headers, check):
    """Resolve ordinary label variations without case-folding SI units."""
    column = check["column"]
    label = _label(column)
    matches = []
    for i, header in enumerate(headers):
        # Unit syntax must be explicit. Never infer amperes from bare "current".
        m = re.fullmatch(r"(.+?)\s*(?:\(([^()]+)\)|\[([^\[\]]+)\])",header.strip())
        if m and (_label(m[1])==label or header.strip()==column):
            matches.append((i, (m[2] or m[3]).strip()))
        elif not m and _label(header)==label:
            matches.append((i,None))
    if len(matches)!=1:
        raise ValueError("ambiguous header" if matches else "missing header")
    index, embedded = matches[0]
    unit_index = None
    if "unit_column" in check:
        requested = check["unit_column"]
        if not (embedded and _label(requested)=="unit" and
                all(_label(h)!="unit" for h in headers)):
            unit_index = _field(headers, requested)
            if index==unit_index:
                raise ValueError("ambiguous header")
    return index, unit_index, embedded


def _row_unit(row, unit_index, embedded, expected):
    if unit_index is None:
        return embedded or expected
    found = row[unit_index].strip()
    if not found or (embedded and embedded != found):
        raise ValueError("unit mismatch")
    return found


def table_check(c, unit, ext, data):
    """Replay scoped checks on a delivered table. Numeric schedules use one common clock."""
    if ext not in (".csv", ".tsv"):
        raise ValueError("unsupported binding")
    reader = csv.reader(StringIO(data.decode("utf-8-sig")),
                        delimiter="," if ext==".csv" else "\t", strict=True)
    headers = next(reader)
    if not all(headers) or len(set(headers))!=len(headers):
        raise ValueError("ambiguous header")
    op, target = c["op"], c["target"]
    if op in ("all<=", "all>=", "capacity"):
        col, unit_index, embedded = _quantity(headers, c)
    else:
        col = _field(headers,c["column"])
    group = _field(headers,c["key"]) if "key" in c else None
    if group == col:
        raise ValueError("ambiguous header")
    def scalar(value):
        value = value.strip()
        if len(value)>48 or not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)",value):
            raise ValueError("expected a bounded decimal")
        return Decimal(value)
    if op in ("before","capacity"):
        start,end = _field(headers,c["start"]),_field(headers,c["end"])
        if start==end:
            raise ValueError("ambiguous clock")
    seen, windows, events = set(), {}, {}
    count = failed = 0
    for row in reader:
        if not row:
            continue
        count += 1
        if len(row)!=len(headers) or count>50000:
            raise ValueError("irregular row")
        key = row[group].strip() if group is not None else "*"
        if not key:
            raise ValueError("missing group")
        val = row[col].strip()
        if op=="covers":
            if not val:
                raise ValueError("missing identifier")
            seen.add(val)
        elif op in ("all>=","all<="):
            actual = scalar(val)
            src = _row_unit(row, unit_index, embedded, unit)
            if src != unit:
                if "convert_amount" not in globals():
                    raise ValueError("unit mismatch")
                actual = convert_amount(number(val),src,unit)
            failed += not OPS[op[3:]](actual,scalar(target))
        else:
            lo,hi = scalar(row[start]),scalar(row[end])
            if hi<lo:
                raise ValueError("reversed interval")
            if op=="before":
                if not val or c["item"]==target:
                    raise ValueError("ambiguous activity")
                pair = windows.setdefault(key,[None,None])
                if val==c["item"]:
                    pair[0] = hi if pair[0] is None else max(pair[0],hi)
                if val==target:
                    pair[1] = lo if pair[1] is None else min(pair[1],lo)
            elif op=="capacity":
                demand = scalar(val)
                if demand<0 or hi==lo:
                    raise ValueError("invalid resource interval")
                if _row_unit(row, unit_index, embedded, unit)!=unit:
                    raise ValueError("unit mismatch")
                changes = events.setdefault(key,{})
                for t,delta in ((lo,demand),(hi,-demand)):
                    changes[t] = changes.get(t,0)+delta
    if not count:
        raise ValueError("empty table")
    if op=="before":
        for finish,begin in windows.values():
            if finish is None or begin is None:
                raise ValueError("missing activity")
            failed += finish>begin
        return not failed, f"{failed} of {len(windows)} groups violate finish-to-start"
    if op=="capacity":
        peak = Decimal(0)
        for changes in events.values():
            usage = Decimal(0)
            for t in sorted(changes):
                usage += changes[t]
                peak = max(peak,usage)
        return peak<=scalar(target), f"peak use {peak} vs {target} {unit}"
    if op=="covers":
        expected = json.loads(target)
        if not isinstance(expected,list) or not expected or not all(isinstance(x,str) and x.strip()==x and x for x in expected):
            raise ValueError("expected a list of exact IDs")
        missing = set(expected)-seen
        return not missing, f"{len(missing)} expected IDs missing"
    return not failed, f"{failed} of {count} rows violate limit"


def ifc_measure(data,where,op):
    import ifcopenshell as model_api
    import ifcopenshell.geom as geom
    import ifcopenshell.util.unit as units
    from ifcopenshell.util.placement import get_local_placement
    import numpy as np
    model=model_api.file.from_string(data.decode("utf-8-sig"))
    if len(model.by_type("IfcProject"))!=1 or not units.get_project_unit(model,"LENGTHUNIT"):
        raise ValueError("unknown length basis")
    mm=units.calculate_unit_scale(model)*1000
    kind,*ids=where.split("/")
    if len(set(ids))!=len(ids) or len(ids) not in (1,2):
        raise ValueError("ambiguous IFC selector")
    found=[e for e in model.by_type("IfcRoot") if e.GlobalId in ids]
    if len(found)!=len(ids) or {e.GlobalId for e in found}!=set(ids):
        raise ValueError("missing or ambiguous IFC ID")
    items=[model.by_guid(k) for k in ids]
    def position(p):
        if not p.is_a("IfcDistributionPort") or not p.ObjectPlacement or not p.ObjectPlacement.is_a("IfcLocalPlacement"):
            raise ValueError("missing port position")
        return get_local_placement(p.ObjectPlacement)[:3,3]*mm
    if kind in ("port_x","port_y","port_z") and len(items)==1:
        return float(position(items[0])["xyz".index(kind[-1])])
    if kind=="connected_gap" and len(items)==2:
        a,b=items
        x,y=position(a),position(b)
        links=list(a.ConnectedTo)+list(a.ConnectedFrom)
        if len(links)!=1 or set([links[0].RelatingPort,links[0].RelatedPort])!={a,b} or len(b.ConnectedTo)+len(b.ConnectedFrom)!=1:
            raise ValueError("missing or ambiguous connection")
        return float(np.linalg.norm(x-y))
    if kind=="box_clearance" and len(items)==2 and op in (">",">="):
        settings=geom.settings()
        settings.set("use-world-coords",True)
        def bounds(e):
            # AABB distance is a lower bound for linear extrusions with polygonal profiles.
            reps=[r for r in e.Representation.Representations if r.RepresentationIdentifier=="Body"]
            if len(reps)!=1 or len(reps[0].Items)!=1 or not reps[0].Items[0].is_a("IfcExtrudedAreaSolid"):
                raise ValueError("unsupported clearance solid")
            shape=geom.create_shape(settings,e)
            pts=np.array(shape.geometry.verts).reshape(-1,3)*1000.
            if len(pts)<4 or not np.isfinite(pts).all(): raise ValueError("unmeasured geometry")
            profile=reps[0].Items[0].SweptArea
            if not (profile.is_a("IfcRectangleProfileDef") or
                    (profile.is_a("IfcArbitraryClosedProfileDef") and (
                        profile.OuterCurve.is_a("IfcPolyline") or
                        (profile.OuterCurve.is_a("IfcIndexedPolyCurve") and
                         all(seg.is_a("IfcLineIndex") for seg in profile.OuterCurve.Segments or ()))))):
                raise ValueError("curved clearance profile")
            return pts.min(0),pts.max(0)
        a,b=map(bounds,items)
        return float(np.linalg.norm(np.maximum(0,np.maximum(a[0]-b[1],b[0]-a[1]))))
    raise ValueError("unsupported IFC measurement")


def observe(c, unit):
    ext, data = read_file(c["file"])
    observed_unit = unit
    op, target = c["op"], c["target"]
    if op in ("before","capacity","covers","all>=","all<="):
        with localcontext() as ctx:
            ctx.prec = 110
            return table_check(c, unit, ext, data)
    if ext in (".txt", ".md") and op in ("contains", "excludes"):
        body = data.decode("utf-8-sig")
        if not body.strip():
            raise ValueError("blank document")
        found = target in body
        return found == (op == "contains"), "literal found" if found else "literal absent"
    if op not in OPS or ("unit_column" in c and ext not in (".csv", ".tsv")):
        raise ValueError("unsupported binding")
    if ext in (".csv", ".tsv"):
        rows = csv.reader(StringIO(data.decode("utf-8-sig")), delimiter="," if ext == ".csv" else "\t", strict=True)
        headers = next(rows)
        if len(headers) != len(set(headers)):
            raise ValueError("ambiguous header")
        key = _field(headers,c["key"])
        col, unit_index, embedded = _quantity(headers,c)
        if key == col:
            raise ValueError("ambiguous header")
        match = None
        for row in rows:
            if not row:
                continue
            if len(row) != len(headers):
                raise ValueError("irregular row")
            if row[key] == c["item"]:
                if match is not None:
                    raise ValueError("ambiguous row")
                match = row
        if match is None:
            raise ValueError("missing row")
        observed_unit = _row_unit(match,unit_index,embedded,unit)
        if observed_unit != unit and "convert_amount" not in globals():
            raise ValueError("unit mismatch")
        value = match[col]
    elif ext == ".ifc":
        value=ifc_measure(data,c["where"],op)
        observed_unit="mm"
    elif ext == ".json" and c["where"].startswith("/"):
        value = json.loads(data, object_pairs_hook=unique, parse_float=Decimal)
        for k in c["where"][1:].split("/"):
            if re.search(r"~(?![01])", k):
                raise ValueError("invalid pointer")
            k = k.replace("~1", "/").replace("~0", "~")
            if isinstance(value, list) and re.fullmatch(r"0|[1-9][0-9]*", k):
                value = value[int(k)]
            elif isinstance(value, dict):
                value = value[k]
            else:
                raise ValueError("invalid pointer")
    elif ext == ".xlsx":
        import openpyxl
        sheet, cell = c["where"].rsplit("!", 1)
        if not re.fullmatch("[A-Za-z]{1,3}[1-9][0-9]{0,6}", cell):
            raise ValueError("expected one cell")
        with zipfile.ZipFile(BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > LIMIT*4:
                raise ValueError("oversized workbook")
        book = openpyxl.load_workbook(BytesIO(data), read_only=True, data_only=False, keep_links=False)
        try:
            value = book[sheet][cell].value
        finally:
            book.close()
    else:
        raise ValueError("unsupported binding")
    if "ratio" in c or observed_unit != unit:
        if "convert_amount" not in globals():
            raise ValueError("unit verification unavailable")
        a = convert_amount(number(str(value)), observed_unit, unit)
        b = Fraction(*c["ratio"]) if "ratio" in c else number(target)
        label = "converted" if observed_unit != unit else ("matched" if "unit_column" in c else "assumed")
        if ext==".ifc" and c["where"].startswith("box_clearance/") and not OPS[op](a,b):
            raise ValueError("box bound insufficient; check detailed solids")
        return OPS[op](a,b), f"{a} {op} {b} {unit} (unit {label})"
    a, b = Decimal(str(value)), Decimal(target)
    if not a.is_finite() or not b.is_finite():
        raise ValueError("nonfinite")
    label = "unit matched" if "unit_column" in c else "unit assumed"
    if ext==".ifc" and c["where"].startswith("box_clearance/") and not OPS[op](a,b):
        raise ValueError("box bound insufficient; check detailed solids")
    return OPS[op](a,b), f"{a} {op} {b} {unit} ({label})"


if __name__ == "__main__":
    results = []
    for key, check, unit in json.loads(sys.argv[1]):
        try:
            ok, detail = observe(check, unit)
            state = "PASS" if ok else "FAIL"
        except Exception as exc:
            state = "UNKNOWN"
            detail = str(exc) if type(exc) is ValueError else type(exc).__name__
        results.append([key, state, detail[:180]])
    print("EVIDENCE " + json.dumps(results))
