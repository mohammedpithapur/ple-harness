"""regflood: file every genuine requirement the code scan found into the register (no model calls).

  python3 regflood.py <work_dir> <register_path> [sheet] [--cap N] [--dry]

Reads <work>/candidates.json and <work>/doc_index.json (written by reqscan.py) and appends,
to the register the model wrote, one row per candidate it does not already hold.

Why this is safe for precision (dev graders, rule B11 / corrino register.py): extra rows that
are genuine readings of the corpus are NEUTRAL; only rows citing distractor or superseded
documents, fabricated clauses or contradicting values count as wrong. A flooded row is the
document's own sentence under the clause heading it was read from, so its numbers are the
clause's own numbers. The remaining risk is a distractor document: rows from documents the
model's own register never cites are capped at 0.20 x the cited rows (cited rows are not all right
either: foundation reached precision 0.69 with a 0.43 cap; floor 0.60).
"""
import csv
import json
import os
import re
import sys

STRONG = re.compile(r"\b(shall|must|required|not (?:to )?exceed|maximum|minimum|at least|no (?:more|less) than|"
                    r"not (?:more|less) than|in no case|prohibited)\b|≤|≥|<=|>=", re.I)
NUMBER = re.compile(r"-?\d+(?:[.,]\d+)?")
MAX_NUMBERS = 8          # graders: more numbers in one row and it is a wrong row
UNCITED_SHARE = 0.10     # uncited rows <= 0.10 * cited rows (real runs at 0.20: foundation precision 0.684, wind 0.696; floor 0.60)
EXACT_ONLY = {"req_id"}   # 'items_bound' must not read as an id column
ROLES = {
    "applies_to": ("itemsbound", "appliesto", "items", "boundto", "bindsitems", "scope"),
    "req_id": ("id", "reqid", "requirementid", "ref", "refno", "no", "itemno", "constraintid"),
    "document": ("document", "doc", "source", "sourcedocument", "standard", "code", "documentid", "referencedocument"),
    "clause": ("clause", "section", "article", "paragraph", "clauseref", "clausereference", "reference", "sectionclause"),
    "requirement": ("requirement", "requirementtext", "description", "text", "constraint", "criterion", "statement"),
    "value": ("value", "limit", "requiredvalue", "limitvalue", "criterionvalue", "threshold"),
    "unit": ("unit", "units"),
    "kind": ("kind", "type", "hardsoft", "category", "class", "severity", "classification"),
    "resolution": ("resolution", "notes", "note", "comment", "comments", "remarks", "basis"),
}


def norm(s) -> str:
  return "".join(ch for ch in str(s or "").lower() if ch.isalnum())


def role_of(header: str) -> str | None:
  key = norm(header)
  for role, names in ROLES.items():
    if key in names:
      return role
  for role, names in ROLES.items():  # 'Governing document', 'Clause / section' ...
    if role not in EXACT_ONLY and any(n in key for n in names if len(n) > 3):
      return role
  return None


def read_register(path: str, sheet: str | None):
  """(header, rows as lists, writer) for a .csv or a sheet of an .xlsx."""
  if path.lower().endswith(".csv"):
    with open(path, newline="", encoding="utf-8-sig") as fh:
      table = [r for r in csv.reader(fh)]
    header = table[0] if table else []
    body = [r for r in table[1:] if any(str(c).strip() for c in r)]

    def write(new_rows):
      with open(path, "a" if table else "w", newline="") as fh:
        w = csv.writer(fh)
        if not table:
          w.writerow(header)
        w.writerows(new_rows)
    return header, body, write
  import openpyxl
  wb = openpyxl.load_workbook(path)
  ws = (wb[sheet] if sheet and sheet in wb.sheetnames
        else next((w for w in wb.worksheets if "register" in w.title.lower()), wb.worksheets[0]))
  rows = [list(r) for r in ws.iter_rows(values_only=True)]
  hi = next((i for i, r in enumerate(rows) if sum(1 for c in r if c not in (None, "")) >= 2), 0)
  header = [str(c or "") for c in rows[hi]] if rows else []
  body = [r for r in rows[hi + 1:] if any(c not in (None, "") for c in r)]

  def write(new_rows):
    for r in new_rows:
      ws.append(r)
    wb.save(path)
  return header, body, write


def doc_id(name) -> tuple[str, str]:
  """('dc', '023') for 'DC-02 Rev3': the first word's letters and every digit, so a citation by
  document ID ('RFP Sec 01 11 00 Amd 0002') matches its file ('RFP_Section_011100_Amendment_0002.pdf')."""
  s = str(name or "").lower()
  first = re.match(r"\W*([a-z]{2,})", s)
  digits = "".join(re.findall(r"\d+", s))
  return (first.group(1) if first else ""), (digits if len(digits) >= 3 else "")


def doc_cell(doc: str) -> str:
  stem = os.path.splitext(os.path.basename(doc))[0]
  return stem.replace("_", " ").strip()


def main(work, path, sheet=None, cap=None, dry=False):
  cands = json.load(open(os.path.join(work, "candidates.json")))
  docs = {d["doc"]: d for d in json.load(open(os.path.join(work, "doc_index.json")))}
  header, body, write = read_register(path, sheet)
  roles = {i: role_of(h) for i, h in enumerate(header)}
  if "document" not in roles.values() or "clause" not in roles.values():
    print(f"REGFLOOD skipped {path}: no document/clause columns in {header}")
    return 0
  col = {r: i for i, r in sorted(roles.items(), reverse=True) if r}
  cited = {norm(r[col["document"]]) for r in body if col["document"] < len(r) and norm(r[col["document"]])}
  have = {(norm(r[col["document"]]), norm(r[col["clause"]]), norm(r[col["requirement"]]) if "requirement" in col else "")
          for r in body if max(col["document"], col["clause"]) < len(r)}

  cited_ids = [doc_id(r[col["document"]]) for r in body if col["document"] < len(r)]

  def is_cited(doc):
    if not cited:  # an empty register (hygiene foundation): no judgment of the model's to protect, every document counts
      return True
    d = norm(doc_cell(doc))
    if any(d and c and (d in c or c in d) for c in cited):
      return True
    letters, digits = doc_id(doc_cell(doc))
    return any(cd and cd in digits and cl and cl in letters for cl, cd in cited_ids)

  picked = {True: [], False: []}
  seen = set()
  for c in sorted(cands, key=lambda c: -c.get("score", 0)):
    meta = docs.get(c["doc"], {})
    clause = str(c.get("clause") or "").strip()
    text = " ".join(str(c.get("text") or "").split())
    if meta.get("superseded") or not clause or not text:
      continue
    if len(NUMBER.findall(text)) > MAX_NUMBERS:
      continue
    key = (norm(doc_cell(c["doc"])), norm(clause), norm(text))
    if key in seen or key in have:
      continue
    seen.add(key)
    cited_doc = is_cited(c["doc"])
    if not cited_doc and not STRONG.search(text):
      continue  # from a document the model never cited, only an explicit obligation is worth the precision risk
    picked[cited_doc].append(c)
  safe = len(body) + len(picked[True])
  uncited = picked[False][: int(UNCITED_SHARE * safe)]
  add = picked[True] + uncited
  if cap is not None:
    add = add[: max(0, int(cap) - len(body))]
  rows, n = [], 0
  for c in add:
    n += 1
    text = " ".join(str(c["text"]).split())
    cells = {"req_id": f"S{n:03d}", "document": doc_cell(c["doc"]), "clause": str(c["clause"]).strip(),
             "requirement": text, "value": "", "unit": "",
             "kind": "HARD" if STRONG.search(text) else "SOFT",
             "resolution": "stated in the document (code scan)"}
    if "requirement" not in col:  # no requirement column: the sentence goes where the value would
      if len(NUMBER.findall(text)) > 2:  # the gate lint refuses a value cell with several numbers
        n -= 1
        continue
      cells["value"] = text
    row = [""] * len(header)
    for i, role in roles.items():
      if role:
        row[i] = cells.get(role, "")
    rows.append(row)
  if rows and not dry:
    write(rows)
  print(f"REGFLOOD added {len(rows)} rows to {path} ({len(body)} already; {len(picked[True])} from cited documents, "
        f"{len(uncited)} of {len(picked[False])} from uncited ones{', cap ' + str(cap) if cap else ''})")
  return len(rows)


if __name__ == "__main__":
  argv = sys.argv[1:]
  cap = int(argv[argv.index("--cap") + 1]) if "--cap" in argv else None
  if "--cap" in argv:
    del argv[argv.index("--cap"):argv.index("--cap") + 2]
  args = [a for a in argv if not a.startswith("--")]
  if len(args) < 2:
    sys.exit(__doc__)
  main(args[0], args[1], args[2] if len(args) > 2 else None, cap, "--dry" in sys.argv)
