"""Source-derived simple comparisons. A mapping remains a hypothesis about scope."""
import re
from pathlib import PurePosixPath
from engineering_memory import Graph
from engineering_units import number, unit_spec

COMPARATORS = {
    "exceed":">", "not be less than":">=", "not be greater than":"<=",
    "not fall below":">=", "be no greater than":"<=", "be no lower than":">=",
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


def source_ready(graph,source_id):
    """Trace declared dependencies to current evidence before compiling a rule."""
    pending=[source_id]
    seen=set()
    while pending:
        key=pending.pop()
        if key in seen:
            continue
        node=graph.nodes.get(key)
        if not node or key in graph.conflicts or node.get("state") in {"STALE","UNKNOWN","FAIL"}:
            return False
        seen.add(key)
        pending.extend(node.get("depends",()))
    return True


def mapping(graph, source_id, selector, paths):
    """Compile the threshold from immutable source; agent supplies reviewed scope only."""
    if source_id not in graph.candidates or source_id in graph.conflicts:
        raise ValueError("expected current, unconflicted source candidate")
    node=graph.nodes[source_id]
    if not source_ready(graph,source_id):
        raise ValueError("unresolved source dependency")
    parsed=comparisons(node["text"])
    if not parsed: raise ValueError("ambiguous or unsupported comparison; independent review required")
    if not isinstance(selector,dict) or not isinstance(selector.get("file"),str):
        raise ValueError("provide exact output selector")
    resolved=resolve_export(selector["file"],paths)
    if not resolved:
        raise ValueError("file must be a declared output")
    selector=dict(selector,file=resolved)
    path,sep,member=resolved.partition("::")
    ext=PurePosixPath(member or path).suffix.lower()
    if ext in (".csv",".tsv"):
        if set(selector)=={"file","column","unit_column"}:
            if not re.search(r"\b(?:each|every) row\b",node["text"],re.I) or any(
                    lim["op"] not in (">=","<=") for lim in parsed):
                raise ValueError("explicit row scope and inclusive limits required")
            parsed=[dict(lim,op="all"+lim["op"]) for lim in parsed]
        elif set(selector)!={"file","column","key","item","unit_column"}:
            raise ValueError("require exact ID, measurement and explicit unit column")
        elif re.search(r"\b(?:each|every) row\b",node["text"],re.I):
            raise ValueError("do not narrow a whole-table requirement to a single item")
    elif ext in (".json",".xlsx",".ifc"):
        if set(selector)!={"file","where"} or not valid_location(ext,selector["where"]):
            raise ValueError("require exact pointer or cell")
    else: raise ValueError("unsupported output format")
    import hashlib
    import json

    digest=hashlib.sha256(json.dumps(selector,sort_keys=True).encode()).hexdigest()[:12]
    rid=f"compiled.{source_id}.{digest}"
    return install(graph,source_id,selector,parsed,rid)


# Only a clause which names its own destination can be auto-compiled. No
# guessing which table is meant from the available files or their values.
_INLINE = re.compile(r"`([\w./:!~-]+)`")
_SCOPE = re.compile(r"^(?:in )?(?P<file>[\w./-]+(?:\.zip::[\w./-]+)?\.(?:json|xlsx|csv|tsv))[:,]? (?P<body>.+)$",re.I)
_ROWS = re.compile(r"^(?:for )?(?:every|each) row,? (?P<column>[\w.-]+(?: [\w.-]+){0,5}) "
                   r"(?P<comparison>(?:must|shall) .+)$",re.I)
_ITEM = re.compile(r"^(?:for |where )?(?P<key>[\w.-]+) *= *(?P<item>[\w.-]+),? "
                   r"(?P<column>[\w.-]+(?: [\w.-]+){0,5}) (?P<comparison>(?:must|shall) .+)$",re.I)


def resolve_export(name, paths, includes=None):
    """Resolve only exact declared paths or unique component suffixes of relative names.
    A bare filename can denote an archive member only if explicitly listed in the contract.
    """
    def safe(path):
        return (isinstance(path,str) and bool(path) and not re.search(r"[\\:\x00-\x1f]",path)
                and all(x not in ("", ".", "..") for x in path.removeprefix("/").split("/")))
    if not isinstance(name,str):
        return None
    parent,sep,member=name.partition("::")
    parent=parent.removeprefix("./")
    if not safe(parent) or (sep and (not parent.lower().endswith(".zip")
                                     or member.startswith("/") or not safe(member))):
        return None
    def matches(candidate):
        return candidate==parent or (not parent.startswith("/") and candidate.endswith("/"+parent))
    targets=set()
    for path in paths:
        if not safe(path):
            continue
        if matches(path):
            targets.add(path+sep+member)
        if not sep and path.lower().endswith(".zip") and not parent.startswith("/"):
            for entry in (includes or {}).get(path,()):
                if safe(entry) and not entry.startswith("/") and matches(entry):
                    targets.add(path+"::"+entry)
    return next(iter(targets)) if len(targets)==1 else None


def _explicit(text, paths):
    text=_INLINE.sub(r"\1", " ".join(text.split()).removeprefix("- ").removeprefix("* "))
    m=_SCOPE.fullmatch(text)
    if not m: return
    file=resolve_export(m["file"],paths)
    if not file: return
    ext=PurePosixPath(file).suffix.lower()
    if ext in (".json",".xlsx"):
        clause=EXPLICIT.fullmatch(m["file"]+" "+m["body"])
        if not clause or not valid_location(ext,clause["selector"]): return
        selector=dict(file=file,where=clause["selector"])
        limits=comparisons("value "+clause["comparison"])
    else:
        clause=_ROWS.fullmatch(m["body"]) or _ITEM.fullmatch(m["body"])
        if not clause or AMBIGUOUS.search(clause["column"]): return
        selector=dict(file=file,column=clause["column"],unit_column="unit")
        limits=comparisons("value "+clause["comparison"])
        if clause.re is _ROWS:
            if any(x["op"] not in ("<=",">=") for x in limits): return
            limits=[dict(x,op="all"+x["op"]) for x in limits]
        else:
            selector.update(key=clause["key"],item=clause["item"])
    if limits:
        return selector,limits


def bind_explicit(graph,paths):
    """Compile only unique destination scopes, leaving competing claims for review."""
    groups={}
    for src in sorted(graph.candidates-graph.conflicts):
        n=graph.nodes[src]
        if not source_ready(graph,src): continue
        parsed=_explicit(n["text"],paths)
        if not parsed: continue
        selector,limits=parsed
        key=tuple((k,re.sub(r"[ _]+"," ",v.casefold()) if k in ("column","key") else v)
                  for k,v in sorted(selector.items()))
        groups.setdefault(key,[]).append((src,selector,limits))
    for group in groups.values():
        if len(group)!=1: continue
        src,selector,limits=group[0]
        # Reuse the standard CSV rule ID when both compilers recognize it.
        prefix="compiled."
        if "column" in selector and len(limits)==1 and "::" not in selector["file"]:
            prefix="bound." if "item" in selector else "table."
        try:
            install(graph,src,selector,limits,prefix+src)
        except ValueError: continue


def review_gaps(graph):
    """A bounded, rotating review queue. No excerpt or path enters public telemetry."""
    _, bound, passed=graph.coverage()
    missing=graph.candidates-bound
    uncertain=bound-passed
    if not (missing or uncertain or graph.conflicts): return []
    def rank(k):
        text=graph.nodes[k]["text"]
        return (not bool(comparisons(text)),not bool(re.search(r"\b(?:shall|must)\b",text,re.I)),k)
    def pick(ids,limit):
        if not ids: return "-"
        start=graph.review_round*limit % len(ids)
        return ", ".join((ids[start:]+ids[:start])[:limit])
    # Disputed candidates have their own queue. Use scarce mapping slots on
    # requirements that can actually be compiled now.
    ready=[k for k in missing if source_ready(graph,k)]
    todo=pick(sorted(ready,key=rank),5)
    unresolved=pick(sorted(uncertain),2)
    conflicts=pick(sorted(graph.conflicts),2)
    graph.review_round+=1
    return [f"[CHECK] Required source review. Unbound ({len(missing)}) {todo}. "
            f"Unverified ({len(uncertain)}) {unresolved}. Conflicts ({len(graph.conflicts)}) {conflicts}. "
            "Recall these IDs with recall_engineering. Inspect originals for scope and revision. "
            "For applicable limits call compile_source_check with the source ID and exact delivered "
            "selector. For other obligations record source IDs in remember_engineering depends and "
            "check the exported evidence. Document exceptions with reasons. Never infer PASS from "
            "a link. Run verify_engineering after repairs."]


def definitions(tool):
    return tool("compile_source_check","Compile a direct numeric comparison from a current src ID; "
        "threshold, operator and unit are extracted by code. Confirm the clause and scope first. "
        "Use one call per required item. Supports explicit lower and upper comparisons in identical units. Review other ranges or conditions independently. "
        "Address ZIP members as package.zip::path/name.csv. CSV/TSV needs file,key,item,column,unit_column. For each-row clauses omit key,item. JSON/XLSX/IFC need file,where. "
        "A valid mapping does not prove complete scope or unit semantics.",
        ["source_id","selector"],source_id={"type":"string"},
        selector={"type":"object","properties":{k:{"type":"string"} for k in
        ("file","key","item","column","unit_column","where")},"required":["file"]})
