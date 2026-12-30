"""Source-derived simple comparisons. A mapping remains a hypothesis about scope."""
import re
from pathlib import PurePosixPath
from engineering_memory import Graph
from engineering_units import number, unit_spec

COMPARATORS = {
    "not exceed":"<=", "be no more than":"<=", "be at most":"<=", "be less than":"<",
    "be at least":">=", "be no less than":">=", "be greater than":">",
    "be equal to":"==", "equal":"==", "be <=":"<=", "be >=":">=", "be <":"<",
    "be >":">", "be ≤":"<=", "be ≥":">=", "<=":"<=", ">=":">=", "≤":"<=", "≥":">="
}
UNIT=r"[A-Za-z0-9%Ω²³·*/^]+"
VALUE=r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d{1,2})?"
SIMPLE=re.compile(r"^(?P<subject>[\w /().:-]{1,160}?) (?:shall|must) (?P<op>"+
    "|".join(re.escape(x) for x in sorted(COMPARATORS,key=len,reverse=True))+
    r") (?P<target>"+VALUE+r") (?P<unit>"+UNIT+r")\.?$",re.I)
AMBIGUOUS=re.compile(r"\b(if|unless|except|when|provided|subject to|or|and|either|both|between|"
                     r"during|until|under|where|while|whenever|only|excluding|depending|respectively|superseded|draft|not applicable)\b",re.I)
EXPLICIT=re.compile(r"^(?:[-*] )?(?P<file>[\w./-]+(?:\.zip::[\w./-]+)?\.(?:json|xlsx)) "
                    r"(?P<selector>/[^ ]+|[^ ]+![A-Za-z]{1,3}[1-9]\d*) "
                    r"(?P<comparison>(?:shall|must) .+)$",re.I)


def parse(text):
    """Only a complete, single unqualified comparison; no inferred operators or units."""
    text=" ".join(text.strip().split()).removeprefix("- ").removeprefix("* ")
    if AMBIGUOUS.search(text):
        return None
    m=SIMPLE.fullmatch(text)
    if not m: return None
    # A truncated source or number elsewhere can hide scope.
    subject=m["subject"]
    try:
        number(m["target"]); unit_spec(m["unit"])
    except ValueError: return None
    return dict(subject=subject,op=COMPARATORS[m["op"].lower()],target=m["target"],unit=m["unit"])


INTERVAL = re.compile(
    r"^(?P<subject>[\w /().:-]{1,160}?) (?:shall|must) be "
    r"(?P<lower>at least|greater than) (?P<lo>"+VALUE+r") (?P<u>"+UNIT+r") and "
    r"(?P<upper>at most|less than) (?P<hi>"+VALUE+r") (?P<v>"+UNIT+r")\.?$",re.I)


def comparisons(text):
    single=parse(text)
    if single: return [single]
    m=INTERVAL.fullmatch(" ".join(text.split()))
    if not m or AMBIGUOUS.search(m["subject"]) or m["u"]!=m["v"]:
        return []
    try:
        unit_spec(m["u"])
        if number(m["lo"])>=number(m["hi"]): return []
    except ValueError:
        return []
    return [dict(op=COMPARATORS["be "+m[w].lower()],target=m[k],unit=m["u"])
            for w,k in (("lower","lo"),("upper","hi"))]


def valid_location(ext,where):
    if not isinstance(where,str): return False
    if ext==".ifc":
        return bool(re.fullmatch(r"(?:port_[xyz]/[a-zA-Z0-9_$]{22}|(?:connected_gap|box_clearance)/[a-zA-Z0-9_$]{22}/[a-zA-Z0-9_$]{22})",where))
    if ext==".json": return where.startswith("/") and not re.search(r"~(?![01])",where)
    return bool(re.fullmatch(r"[^!]+![A-Za-z]{1,3}[1-9][0-9]{0,6}",where))


def install(graph,src,selector,limits,rid):
    node=graph.nodes[src]
    records=[]
    for i,lim in enumerate(limits):
        key=rid if len(limits)==1 else rid+(".low" if i==0 else ".high")
        records.append(dict(id=key,kind="requirement",text=node["text"],source=node["source"],
                        unit=lim["unit"],depends=[src],check=dict(selector,op=lim["op"],target=lim["target"])))
    Graph.put(graph,records)
    return ", ".join(r["id"] for r in records)


def mapping(graph, source_id, selector, paths):
    """Compile the threshold from immutable source; agent supplies reviewed scope only."""
    if source_id not in graph.candidates or source_id in graph.conflicts:
        raise ValueError("expected current, unconflicted source candidate")
    node=graph.nodes[source_id]
    if graph.conflicts.intersection(node.get("depends",[])):
        raise ValueError("unresolved source dependency")
    parsed=comparisons(node["text"])
    if not parsed: raise ValueError("ambiguous or unsupported comparison; independent review required")
    if not isinstance(selector,dict) or not isinstance(selector.get("file"),str):
        raise ValueError("provide exact output selector")
    path,sep,member=selector["file"].partition("::")
    if path not in paths or (sep and not path.lower().endswith(".zip")):
        raise ValueError("file must be a declared output")
    ext=PurePosixPath(member or path).suffix.lower()
    if ext in (".csv",".tsv"):
        if set(selector)!={"file","column","key","item","unit_column"}:
            raise ValueError("require exact ID, measurement and explicit unit column")
    elif ext in (".json",".xlsx",".ifc"):
        if set(selector)!={"file","where"} or not valid_location(ext,selector["where"]):
            raise ValueError("require exact pointer or cell")
    else: raise ValueError("unsupported output format")
    import hashlib
    import json

    digest=hashlib.sha256(json.dumps(selector,sort_keys=True).encode()).hexdigest()[:12]
    rid=f"compiled.{source_id}.{digest}"
    return install(graph,source_id,selector,parsed,rid)


def bind_explicit(graph,paths):
    """Automatically bind exact source-named JSON pointers and workbook cells."""
    for src in sorted(graph.candidates-graph.conflicts):
        n=graph.nodes[src]; m=EXPLICIT.fullmatch(n["text"])
        if not m: continue
        name=m["file"]; matches=[p for p in paths if p==name or ("/" not in name and PurePosixPath(p).name==name)]
        if len(matches)!=1: continue
        if graph.conflicts.intersection(n.get("depends",[])): continue
        parsed=comparisons("value "+m["comparison"])
        if not parsed or not valid_location(PurePosixPath(name).suffix.lower(),m["selector"]): continue
        try:
            install(graph,src,dict(file=matches[0],where=m["selector"]),parsed,"compiled."+src)
        except ValueError: continue


def definitions(tool):
    return tool("compile_source_check","Compile a direct numeric comparison from a current src ID; "
        "threshold, operator and unit are extracted by code. Confirm the clause and scope first. "
        "Use one call per required item. Supports explicit lower and upper comparisons in identical units. Review other ranges or conditions independently. "
        "CSV needs file,key,item,column,unit_column; JSON/XLSX/IFC need file,where. "
        "A valid mapping does not prove complete scope or unit semantics.",
        ["source_id","selector"],source_id={"type":"string"},
        selector={"type":"object","properties":{k:{"type":"string"} for k in
        ("file","key","item","column","unit_column","where")},"required":["file"]})
