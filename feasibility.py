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
    """Identify explicitly requested quantities. Never assume an alternative or conditional."""
    required=set()
    request=r"\b(?:show|report|list|include|provide|export|tabulate|submit|record|state|give|supply|enter|write|populate|deliver|output|columns|headers)\b"
    negative=r"\b(?:do not|must not|shall not|don't|never|omit|exclude|excluding|except|without|leave out|instead of|neither|not|no)\b"
    for sentence in re.split(r"[.;!?\n]",re.sub(r"[-_\s]+"," ",brief.casefold())):
        if re.search(r"\b(?:if|unless|either|or|optional for|where applicable|when|may|might)\b",sentence):
            continue
        if re.search(r"\b(?:are not required|are optional|need not be|for reference only)\b",sentence):
            continue
        active=False
        for part in re.split(r"\b(?:and|but|then)\b|,",sentence):
            part=re.sub(r"\bno rounding\b","",part)
            directive=re.search(request,part)
            stop=re.search(negative,part)
            if stop and (not directive or stop.start()<directive.start()):
                active=False
                continue
            if directive:
                active=True
            if stop:
                part=part[:stop.start()]
            if active or re.search(r"\b(?:required|mandatory|must be (?:shown|reported|listed|included))\b",part):
                if not re.search(r"\b(?:optional|reference|blank|margin|limit|example|typical|maximum|minimum)\b",part):
                    if re.search(r"\b(?:ampacity|available current|derated capacity|allowable current|current carrying capacity|permissible continuous current)\b",part):
                        required.add("/available_A")
                    if (re.search(r"\b(?:voltage drop|drop in voltage|voltage loss|volt drop|delta v)\b",part)
                            and not re.search(r"%|percent|\b(?:mv|kv|millivolts?|kilovolts?)\b",part)):
                        required.add("/drop_V")
            if stop:
                active=False
    return {"electrical":sorted(required)} if required else {}


def repair_priority(issue):
    """Stable ordering within severity classes, without invented cost estimates."""
    if issue.startswith(("[MISSING]","[FORMAT]")): return 0
    if issue.startswith("[HARD]"): return 1
    if issue.startswith("[CHECK]") and any(k in issue for k in
            ("negative margin","missing required","source","terminal","geometry")): return 2
    return 3
