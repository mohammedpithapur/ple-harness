"""Builder guidance and private traceability. Only counts go to the log."""
from collections import Counter
import re

GUIDES = {
    "electrical": "Recompute derating for grouped conductors, protective coordination, fault withstand and voltage drop after each change.",
    "structural": "Check strength, buckling, serviceability and restraints per governing combination.",
    "geotechnical": "Trace strata and drainage basis. Repeat capacity and settlement at documented groundwater and stiffness extremes.",
    "hydraulic": "Recompute continuity, residual pressure, friction and fitting losses using actual bores and boundary conditions.",
    "thermal": "Replay peak and part-load balances with applicable performance curves and required outage cases.",
    "fire": "Verify governing edition, occupancy, shared evacuation paths, exceptions and uncertainty independently.",
    "bim": "Resolve project units and nested placements. Check fitting envelopes, bend radii, port direction, connectivity and system identity in reopened geometry.",
    "estimate": "Reconcile source scope, quantities, rate revisions, rounding order, allowances and taxes per line. Matching totals can conceal missing lines.",
    "revisions": "Trace every change into dependent schedules and drawings. Preserve unaffected records."
}


def choose(route, instruction):
    names = []
    if "geometry" in route.workflows() or "bim" in route.domains:
        names.append("route_search")
    if "optimize" in route.workflows() or re.search(
            r"\b(catalogue|catalog|select|choose|options|alternatives|sizing|size|configurations)\b",
            instruction, re.I):
        names.append("design_search")
    return names


def guidance(work, modules, domains, tables):
    parts = [
        "Record each governing requirement with its source revision, operating case, units, "
        "exact output location and test. Resolve conflicts before ranking alternatives. "
        "Reopen exports and recompute governing cases. Unchecked requirements remain UNKNOWN. "
        "Preserve a feasible draft in scratch before exploring alternatives. Never submit internal checks."
    ]
    parts.extend(GUIDES[d] for d in dict.fromkeys(domains) if d in GUIDES)
    if modules:
        parts.append(f"Use the installed Python modules from {work} in scratch. Replace examples with real inputs. "
                     "Never import scratch modules from a submitted program. Search limits do not prove infeasibility.")
    if "design_search" in modules:
        parts.append("""For coupled alternatives use design_search.solve(**model,k=3) with model shaped like
{"groups":{"pump":[{"id":"A","cost":"10","values":{"kW":3},"checks":{"peak":"PASS"},"requires":["B"]},
{"id":"C","cost":"11","values":{"kW":4},"checks":{"peak":"PASS"},"excludes":["B"]}],
"drive":[{"id":"B","cost":"4","values":{"kW":1},"checks":{"rating":"PASS"}}]},"bounds":{"kW":[0,5]},"mandatory":{"pump":["peak"],"drive":["rating"]}}.
Use globally unique IDs and complete configurations. Derive mandatory checks independently for EVERY case.
Include explicit zero contributions, reject unknowns, and compare cost only among feasible candidates.
Re-read selected IDs from the export and call design_search.replay(ids=ids,**model).
For a dedicated selection CSV/TSV also write selection.json in the same scratch folder with keys
source,revision,file (absolute export or zip::member),group and option (column names),model (as above).""")
    if "route_search" in modules:
        parts.append("""For orthogonal runs use route_search.solve(bounds=[[0,0,0],[1000,1000,1000]],
obstacles=[[[400,300,0],[600,700,900]]],routes=[dict(id='p1',start=[50,500,500],end=[950,500,500],
radius=20,clearance=10)],bend_cost=50). All coordinates in world mm. Inspect candidates and reroute
conflicts. Boxes can overblock rotated objects. A polyline does not establish hydraulic or IFC compliance.""")
    if tables:
        parts.append(f"""For quantity × rate or similar products write {work}/products.json in scratch only.
Use a list of objects like """ + """[{"source":"price schedule §2","revision":"C","file":"/output/bid.zip::lines.csv",
"key":"id","value":"extension","units":"currency","unit":"USD","items":{"P1":["2","3.50"]},"total_id":"TOTAL"}].
Use source-derived factors and a complete list of item IDs for a dedicated table. total_id is optional.
Only use for exact products with a shared output unit and no intermediate rounding. Include revision in rules.json too.""")
    return "\n" + "\n".join(parts)


def trace(graph, rows, paths=(), includes=None):
    """Retain only current evidence. Unclassified excerpts are not requirements."""
    records = []
    for k,n in getattr(graph, "nodes", {}).items():
        if n.get("kind") != "requirement":
            continue
        state = n.get("state") if n.get("check") else "UNKNOWN"
        if state not in ("PASS","FAIL","STALE"):
            state = "UNKNOWN"
        records.append(dict(id=k, source=n.get("source"), depends=n.get("depends"),
                            location=n.get("check"), result=state,
                            next_action={"PASS":"recheck after edits","FAIL":"repair and replay",
                                         "STALE":"rederive from revision","UNKNOWN":"inspect source and export"}[state]))
    records.extend(rows)
    bound = {str(r["location"].get("file","")) for r in records
             if isinstance(r.get("location"),dict) and r["result"]=="PASS"}
    for path in paths:
        members = (includes or {}).get(path, ())
        locations = [path+"::"+m for m in members] if members else [path]
        for location in locations:
            if location not in bound and location.lower().endswith(
                    (".pdf",".docx",".ifc",".dxf",".py",".md",".pptx",".svg")):
                records.append(dict(location=location,method="manual",result="UNKNOWN",
                                    next_action="independently inspect meaning in the reopened export"))
    counts = Counter(r["result"] for r in records)
    return records, "trace: " + " ".join(f"{k}={counts[k]}" for k in ("PASS","FAIL","UNKNOWN","STALE"))


def runner(rule_source, design_source, product_source):
    """Run only bundled checks. Local scratch contains declarative data, never imported code."""
    base = rule_source.split('if __name__ == "__main__":')[0]
    return base+"\n"+design_source+"\n"+product_source+"""
paths = json.loads(sys.argv[2])
try:
    result = audit(sys.argv[1],paths,probe_seconds=int(sys.argv[3]))
except FileNotFoundError:
    result = {"status":"no rule file","issues":[]}
except Exception:
    result = {"status":"invalid","issues":["[CHECK] Invalid numeric rule file. Verify mapping."]}
extra = extra_checks(os.path.dirname(sys.argv[1]),paths,table,number,replay)
for key in ("ledger","issues","verified"):
    result.setdefault(key,[]).extend(extra.pop(key))
result.update(extra)
print("RULES "+json.dumps(result))
"""


def wrapper(name):
    # Emit counts only. A returned candidate is not proof of export.
    return """
_search_impl = solve
def solve(*args, **kwargs):
    result = _search_impl(*args, **kwargs)
    print("search: module=%s status=" + result["status"] + " candidates=" + str(len(result["candidates"])))
    return result
""" % name
