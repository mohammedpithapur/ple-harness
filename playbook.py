"""Small generic checklists. No answer data, model calls or task identifiers."""
import re

CARDS = {
    "routing": (r"\b(?:mep|routing|ducts?|pipework|conduits?|cable trays?)\b",
                "List required destinations from inputs. Trace each to its source by system. Check clearance, disconnected ends and collisions in exported world coordinates."),
    "geometry": (r"\b(?:ifc|dxf|site layout|site plan|cad|geometry|grading)\b",
                 "Check units, origin, transforms, boundaries and exclusion zones. Reopen exported geometry and compare positions against the input model."),
    "structural": (r"\b(?:structural|seismic|wind|diaphragm|footings?|foundation|beams?|shoring)\b",
                   "Trace load paths and governing combinations. Compare demand and capacity for each applicable component, including supports and connections."),
    "electrical": (r"\b(?:electrical|voltage|ampacity|cables?|feeders?|conductors?)\b",
                   "Check the source load schedule against every circuit. Locate applicable derating, protection and voltage limits before sizing."),
    "thermal": (r"\b(?:cooling|heat|thermal|pump|piping|hydraulic|flow rate)\b",
                "Reconstruct system boundaries and included quantities from sources. Reconcile flow or energy balances for the governing operating cases."),
    "workbook": (r"\b(?:xlsx|xlsm|workbook|spreadsheet)\b",
                 "Check sheet names and headers. Trace dependent formulas through a changed input on a temporary copy and verify the original workbook remains intact."),
    "memo": (r"\b(?:memo|memorandum|letter|written response|reply)\b",
             "Map each requested decision to a source, calculation or uncertainty. Check governing revisions, dates and recipient instructions."),
}


def select(instruction, paths=(), title=None):
  heading = title.strip()[:200] if isinstance(title, str) else ""
  if not heading:
    heading = next((line.strip()[:200] for line in instruction.splitlines() if line.strip()), "")
  def terms(text):
    return re.sub(r"[-_]+", " ", text.lower())
  heading, brief = terms(heading), terms(instruction)
  formats = " ".join(str(p).lower().rsplit(".", 1)[-1] for p in paths)
  scores = {}
  for name, (pattern, _) in CARDS.items():
    score = 3 * bool(re.search(pattern, heading)) + 2 * bool(re.search(pattern, formats))
    score += min(2, len(set(re.findall(pattern, brief))))
    if score:
      scores[name] = score
  return sorted(scores, key=scores.get, reverse=True)[:2]


def render(cards, reader=False):
  if not cards:
    return ""
  role = ("Only identify relevant sources and exceptions within your assigned role. Do not build or edit deliverables."
          if reader else "Use these checks only where applicable. Prioritize required deliverables.")
  return ("\n\nOptional checks. Task instructions and cited project documents govern. "
          "Never infer limits from this checklist. " + role + "\n" +
          "\n".join("- " + CARDS[name][1] for name in cards))
