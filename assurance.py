"""Deadline-aware review of delivered artifacts. No benchmark identifiers or grader access."""
import json

# Different questions require different evidence. Do not repeat an unproductive review.
LENSES = {
    "coverage": "Derive required item IDs and clauses from governing sources. Compare to actual delivered items and register if requested. Test omissions, exceptions, duplication and wrong revision.",
    "numbers": "Independently recompute the critical case and its margin using original units, factors, grouping and intermediate precision. Compare with the shipped values, not scratch files.",
    "revisions": "Trace every changed input through its dependent drawings, schedules, totals and decisions. Find stale copies or superseded instructions. Check changes against unaffected records.",
    "geometry": "Inspect generated geometry, real endpoints, world coordinates, permitted clearances and connectivity by system. Verify reproducibility of the required invocation on a scratch copy. Do not infer violations from bounding boxes alone.",
    "robustness": "Test the highest-risk assertion against an independent method or limiting case. On a disposable copy mutate one value just beyond a verified limit, or remove one required record. Confirm the check catches the specific error. Never submit the disposable copy.",
    "delivery": "Reopen the exact deliverables. Compare filenames, nesting, sheet names, formulas, cross-file identifiers, units, required determinations and evidence locations against the instructions.",
    "decision": "Rebuild the decision and its exceptions from primary evidence. Check whether any required conclusion, qualification, alternate case or evidence citation is missing or contradicted.",
}


def plan(paths, domains):
    focus = []
    if "bim" in domains or any(p.lower().endswith((".ifc", ".py")) for p in paths):
        focus.append("geometry")
    if "revisions" in domains:
        focus.append("revisions")
    return list(dict.fromkeys(focus + ["coverage", "numbers", "revisions", "robustness", "decision", "delivery"]))


def findings(answer):
    """Only structured claims with source, location and evidence can reach the editor."""
    text = (answer or "").strip()
    if text.startswith("```") and text.endswith("```"):
        text = text.partition("\n")[2][:-3]
    try:
        data = json.loads(text)
    except (TypeError, ValueError, RecursionError):
        return None
    if not isinstance(data, list):
        return None
    keys = ("issue","where","source","evidence","fix")
    rows = [{k:r[k][:350] for k in keys} for r in data[:12] if isinstance(r,dict)
            and all(isinstance(r.get(k),str) and r[k].strip() for k in keys)]
    return rows if rows or not data else None


def reserve(total, remaining):
    # In addition to the 15% gate and final response. Leave time to build a draft.
    return max(0, min(total * .25, remaining * .33))


def review_window(seconds, remaining_roles):
    # Keep a repair and recheck period outside the reviewer's deadline.
    return max(0, min(1800, (seconds - 600) / min(3, max(1, remaining_roles))))


def impact(issues):
    return sum(x.startswith(("[HARD]", "[MISSING]", "[FORMAT]")) for x in issues)


def unverified(graph):
    """Distinct, compact source batches for spare time. Excerpts are leads only."""
    if not hasattr(graph, "coverage"):
        return []
    ids = sorted(graph.candidates - graph.coverage()[1] - graph.conflicts)
    rows = [(k, str(graph.nodes[k].get("text", ""))[:300]) for k in ids[:96]]
    return [rows[i:i+8] for i in range(0, len(rows), 8)]


def audit_tool(tool):
    fields = ("issue", "where", "source", "evidence", "fix")
    return tool("record_review", "Record one evidenced defect for the builder. Supply all five fields. "
                "Never submit speculative findings.", list(fields),
                **{k: {"type": "string", "minLength": 1, "maxLength": 350} for k in fields})


def record_review(buffer, args):
    keys = ("issue", "where", "source", "evidence", "fix")
    if not isinstance(args, dict) or set(args) != set(keys) or any(
            not isinstance(args[k], str) or not args[k].strip() or len(args[k]) > 350 for k in keys):
        return "Rejected. Provide issue, where, source, evidence and fix as nonempty strings up to 350 characters."
    if len(buffer) >= 12:
        return "Review full. Finish with a JSON list now."
    if args not in buffer:
        buffer.append(dict(args))
    return "Recorded for independent verification. Continue or finish the review."


def review_result(reply, buffer):
    rows = findings(reply)
    if buffer:
        return "tool", (buffer + (rows or []))[:12]
    if rows is None:
        return ("unavailable" if (reply or "").strip().upper() in ("", "UNKNOWN") else "malformed"), None
    return ("findings" if rows else "clear"), rows


def targeted_plan(roles, workflows, specialists):
    """Cover each material failure class once before any source deep dives."""
    modes=set(workflows)
    order=["coverage"]
    if "geometry" in roles: order.insert(0,"geometry")
    if "revisions" in specialists or "compliance" in modes: order.append("revisions")
    if modes.intersection(("numeric","optimize")): order.append("numbers")
    if "compliance" in modes: order.append("decision")
    order.append("delivery")
    return [role for role in dict.fromkeys(order) if role in roles]
