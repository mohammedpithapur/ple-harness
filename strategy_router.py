"""Choose an execution policy from the brief and output contract, never task IDs or scores."""
from dataclasses import dataclass
from pathlib import PurePosixPath
import re
import os


DOMAINS = {
    "cfd": (r"large[ -]eddy simulation|les|wall units|cfd|computational fluid dynamics|laminar duct|navier stokes",
        "Check boundary conditions, mesh convergence, conservation and validity of the physical regime."),
    "electrical": (r"motors?|ampacity|voltage|electrical|conductors?|feeders?|cables?|circuit breakers?|inverters?",
        "Check every circuit under governing load, derating, protection and voltage limits."),
    "structural": (r"beams?|seismic|wind loads?|diaphragms?|structural|bracing|bending|trusses|reinforcement",
        "Trace load paths, support reactions and governing combinations. Check demand against capacity."),
    "geotechnical": (r"soil|settlement|geotechnical|bearing capacity|compaction|footings?|boreholes?",
        "Match strata, groundwater and load basis. Check governing bearing and settlement criteria separately."),
    "hydraulic": (r"hydraulics?|runoff|hydrographs?|spillways?|discharge|flow rates?|pressure drop|head loss|pumps?|piping|flushing",
        "Reconcile flow, head and volume for each operating case. Check limiting velocities and downstream limits."),
    "thermal": (r"thermal|heat|cooling|temperature|chillers?|hvac|enthalpy",
        "Balance energy at consistent boundaries and time bases. Distinguish peak duty from annual consumption."),
    "fire": (r"fire|smoke|sprinklers?|ignition|combustion|egress",
        "Separate measured conditions from assumptions. Verify each applicable acceptance condition and uncertainty."),
    "bim": (r"bim|ifc|dxf|cad|mep|ducts?|clearances?|clashes|world coordinates",
        "Check object identities, transforms, units, connections and clearance in the exported model."),
}
BUILD = {
    "numeric": "Establish input units and governing cases. Compute independently, then generate the table or workbook from those results. Keep a reproducible check for a boundary case.",
    "optimize": "Build and save a feasible baseline first. Filter options by hard constraints before comparing objectives. Keep a feasible incumbent and restore it if a change breaks compliance.",
    "geometry": "Resolve model units and local-to-world transforms first. Build a minimal valid export, reopen it, then complete geometry and associated schedules.",
    "compliance": "Identify governing revisions, exceptions and requested decisions. Link each conclusion to a specific source and distinguish an unresolved issue from a confirmed violation.",
}
REVIEW = {
    "numeric": "Recompute the governing case from original inputs. Reopen the final file, verify units, row IDs, totals and one sensitive input on a disposable copy.",
    "optimize": "Recompute feasibility and objective from the export. Check shared resource totals and compare with the saved feasible baseline. Preserve the baseline if the candidate fails.",
    "geometry": "Reopen the actual model. Check coordinates, missing objects, intersections and endpoints, then reconcile quantities with accompanying tables.",
    "compliance": "Test the strongest counterexample to each decision. Check governing revisions and cite missing evidence explicitly. Do not change conclusions just because a source is absent.",
}
CHECKS = ("workbook_checks","executable_rules","placeholders","lint_register","trace",
          "superseded_notes","conventions","dry_runs","ifc_clashes","shapes")
FIRST = {
    "numeric": ("workbook_checks","executable_rules"),
    "optimize": ("executable_rules","trace","workbook_checks"),
    "geometry": ("shapes","dry_runs","ifc_clashes"),
    "compliance": ("superseded_notes","lint_register","trace"),
    "general": (),
}


@dataclass(frozen=True)
class Route:
    mode: str = "general"
    domains: tuple = ()
    features: frozenset = frozenset()
    # The primary mode chooses the opening checks only. Preserve other applicable workflows.
    secondary: tuple = ()

    def workflows(self):
        return (self.mode, *self.secondary)

    def checks(self):
        first = tuple(dict.fromkeys(k for mode in self.workflows() for k in FIRST[mode]))
        return first + tuple(k for k in CHECKS if k not in first)

    def note(self, review=False):
        if self.mode == "general":
            return ""
        if review:
            return "\nReview priority: " + " ".join(REVIEW[m] for m in self.workflows())
        return ("\nSuggested workflow, subject to the brief and governing sources. "
                + " ".join(BUILD[m] for m in self.workflows()) + " " + " ".join(DOMAINS[d][1] for d in self.domains))

    def relevant(self, excerpt):
        # Tiebreaker only, after severity and whether the output is named.
        return any(re.search(r"\b(?:"+DOMAINS[d][0]+r")\b",excerpt,re.I) for d in self.domains)

    def report(self):
        return (f"route: mode={self.mode} domains={','.join(self.domains) or 'none'} "
                f"features={','.join(sorted(self.features)) or 'none'}")


def select(brief, outputs=(), members=()):
    # No inference from filenames except declared output extensions.
    text = re.sub(r"\s+", " ", (brief or "").lower().replace("-", " ").replace("_", " "))
    ext = {PurePosixPath(p).suffix.lower() for p in (*outputs,*members) if isinstance(p,str)}
    def has(pattern, body=text):
        return bool(re.search(r"\b(?:"+pattern+r")\b",body))

    domains = []
    for domain,(pattern,_) in DOMAINS.items():
        hits = set(re.findall(r"\b(?:"+pattern+r")\b",text))
        if hits:
            domains.append((-len(hits),domain))
    domains = tuple(d for _,d in sorted(domains)[:(4 if os.getenv("PLE_ENGINEERING_EXEC")=="1" else 2)])
    # A constraint after an objective ("without exceeding...") does not negate it.
    objective = r"minimi[sz]e|maximi[sz]e|optimi[sz]e|least cost|lowest (?:installed )?cost|cheapest"
    prohibit = r"do not|must not|shall not|never|without|not required|no need|avoid|previously|prior objective"
    review_action = r"audit|assess|review|evaluate|validate|check|verify|critique"
    def requested(pattern):
        for sentence in re.split(r"[.;!?]",text):
            match = re.search(r"\b(?:"+pattern+r")\b",sentence)
            if not match:
                continue
            prefix = sentence[:match.start()]
            if has(prohibit,prefix) or has(r"not required|out of scope",sentence[match.end():]):
                continue
            if has(review_action,prefix) and has(r"proposal|plan|bid|whether|proposed|contractor|vendor",prefix):
                continue
            return True
        return False
    workbook = bool(ext & {".xlsx",".xlsm"})
    table = bool(ext & {".csv",".tsv"})
    geometry = bool(ext & {".ifc",".dxf",".step",".stp",".obj",".stl"}) or requested(
        r"(?:generate|export|create|produce|build|route|draw|deliver|write) (?:an? |the )?(?:new |updated )?(?:ifc|dxf|3d model|cad drawing|bim model|ducts|pipework)")
    numeric = has(r"(?:re)?calculat(?:e|ions?)|recompute|quantify|size|sizing|estimate|dimension|simulate|compute|takeoff|determine (?:the |peak |maximum |minimum )*(?:flow|load|capacity|volume|pressure|cost|runoff|discharge|demand)")
    review = has(review_action+r"|submittal|compliance|memorandum|memo|letter|reply|correspondence|corrective action|approve|reject|certify")
    corrections = has(r"corrections?|redlines?|addenda|addendum|review comments?|change orders?|change requests?|revision log|comment resolution")
    review = review or corrections
    numeric = numeric or has(r"ampacity|voltage drop|derating|unit rates?|bill of quantities|line items?")
    prose = bool(ext & {".md",".docx",".txt",".pdf"})
    positive = requested(objective) and not has(r"(?:do|shall|must) not (?:redesign|optimi[sz]e)")
    if geometry:
        mode = "geometry"
    elif positive:
        mode = "optimize"
    elif numeric and (workbook or table or not review):
        mode = "numeric"
    elif review and (prose or not numeric):
        mode = "compliance"
    elif numeric or (workbook and has(r"formula|formulas|spreadsheet model")):
        mode = "numeric"
    else:
        return Route()
    # A cable schedule in a geometric package still needs electrical verification.
    # A cost objective does not displace an engineering revision audit.
    active = {mode}
    if numeric:
        active.add("numeric")
    if positive:
        active.add("optimize")
    if corrections or (review and (prose or has(r"audit|compliance|submittal|certify|review"))):
        active.add("compliance")
    secondary = tuple(m for m in ("compliance","numeric","optimize") if m in active and m != mode)
    features = set()
    if ".xlsx" in ext:
        features.add("PLE_WORKBOOK_PROBE")
    if table:
        features.add("PLE_CSV_INTEGRITY")
    if (table or ".zip" in ext) and active.intersection(("numeric","optimize","compliance")):
        features.add("PLE_EXEC_RULES")
    if ("optimize" in active and has(r"catalog(?:ue)?|discrete|options?|alternatives?|select|choose|sizes?")
            and requested(r"cheapest|(?:minimi[sz]e|lowest|least) (?:the |total |installed |life cycle |annual |material |capital )*(?:cost|price|expenditure)")
            and not has(r"maximi[sz]e|nonlinear|non additive|mutually exclusive")):
        features.add("PLE_JOINT_SOLVE")
    if "compliance" in active:
        features.add("PLE_RULE_REVIEW")
    if active.intersection(("optimize","geometry")) or ((table or ".zip" in ext or workbook)
                                                       and ("numeric" in active or corrections)):
        features.add("PLE_REVIEW_RESERVE")
    return Route(mode, domains, frozenset(features), secondary)
