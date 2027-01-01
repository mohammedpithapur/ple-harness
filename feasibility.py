"""Scope numeric replay independently of tool availability.

A specialist hint can trigger a review. Only an applicable calculation or an
actual queued solver job creates an obligation to compare numeric output.
"""
import re

PATTERNS = {
    "electrical": r"ampacity|voltage drop|derating|(?:cable|conductor|wire) siz(?:ing|e)|size (?:the )?(?:cables?|conductors?)",
    "thermal": r"heat balance|thermal duty|heat duty|cooling load|thermal analysis|heat rejection capacity",
    "geotechnical": r"bearing pressure|bearing capacity|settlement (?:check|analysis|calculation)|(?:compute|calculate|verify|check) (?:the )?settlement",
    "structural_beam": r"simply supported beam|support reactions?|beam capacity|peak moment",
    "hydraulic_pipe": r"pipe head loss|friction loss|pressure drop|pipe flow|darcy weisbach",
    "bim": r"(?:bounding box|aabb) (?:separation|clearance|distance)",
}

def required(brief, offered, choose):
    text = re.sub(r"[-_\s]+"," ",brief.casefold())
    # Keep original explicit simulation requests, even when the tool menu is full.
    domains = list(choose(text, ()))
    for domain, pattern in PATTERNS.items():
        if domain=="structural_beam" and "structural" in domains: continue
        if domain=="hydraulic_pipe" and "hydraulic" in domains: continue
        for clause in re.split(r"[.;!?]|\bbut\b", text):
            m = re.search(r"\b(?:"+pattern+r")\b",clause)
            if not m: continue
            if re.search(r"\b(?:do not|must not|exclude|without|no need for)\b",clause[:m.start()]): continue
            if re.search(r"\b(?:out of scope|not required)\b",clause[m.end():]): continue
            domains.append(domain)
            break
    return tuple(dict.fromkeys(domains))


def export_obligations(brief):
    """Conservative brief-level checks for explicit electrical deliverables."""
    required=set()
    for clause in re.split(r"[.;!?\n]|\bbut\b",brief.casefold().replace("-"," ")):
        if re.search(r"\b(?:unless|except|optional|if|not|without|exclude|no|excluding)\b",clause):
            continue
        if not re.search(r"\b(?:show|report|list|include|provide|export|tabulate|submit|record|state|give)\b",clause):
            continue
        if re.search(r"\b(?:ampacity|available current|derated capacity)\b",clause):
            required.add("/available_A")
        if re.search(r"\bvoltage drop\b",clause) and not re.search(r"%|percent|margin|limit",clause):
            required.add("/drop_V")
    return {"electrical":sorted(required)} if required else {}


def repair_priority(issue):
    """Stable ordering within severity classes, without invented cost estimates."""
    if issue.startswith(("[MISSING]","[FORMAT]")): return 0
    if issue.startswith("[HARD]"): return 1
    if issue.startswith("[CHECK]") and any(k in issue for k in
            ("negative margin","missing required","source","terminal","geometry")): return 2
    return 3
