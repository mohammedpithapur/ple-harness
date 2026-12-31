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
