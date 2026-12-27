"""plekit: small, tested helpers the agent's own scripts import in the task container.

    import sys; sys.path.insert(0, "/tmp/ple_work"); from plekit import *

The model decides content; these functions guarantee format, units and consistency:
  facts      fact_set / fact_get / facts_all   one source of truth for every value, with its source
  register   add_requirement / write_register  validated rows, written in the task's exact columns
  checks     check / cell / csv_value / summary checks that read real deliverable values
Standard library only (+ openpyxl when writing or reading .xlsx). State lives in WORK.
"""
from __future__ import annotations

import csv
import json
import os
import re

import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # reqscan.py sits next to this file
WORK = os.environ.get("PLE_WORK", "/tmp/ple_work")
FACTS = os.path.join(WORK, "facts.json")
REGISTER = os.path.join(WORK, "register.json")
CONTRACT = os.path.join(WORK, "contract.json")
SUPERSEDED = os.path.join(WORK, "superseded.json")
RESULTS = os.path.join(WORK, "check_results.json")

PLACEHOLDER = re.compile(r"^\s*(tbd|tbc|todo|n/?a|xxx+|\?+|-+|placeholder|none|null)?\s*$", re.I)
CLAUSE = re.compile(r"(?:§|\bsec(?:tion)?\.?|\bclause|\btable|\barticle|\bart\.|\bpara(?:graph)?)?\s*[A-Z]?\d+(?:\.\d+)+[a-z]?|\b(?:table|article|section|clause)\s+[\w.\-]+", re.I)


def _load(path, default):
  try:
    with open(path) as fh:
      return json.load(fh)
  except (OSError, ValueError):
    return default


def _save(path, data):
  os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
  tmp = path + ".tmp"
  with open(tmp, "w") as fh:
    json.dump(data, fh, indent=1, default=str)
  os.replace(tmp, path)


# ---------------------------------------------------------------- facts

def fact_set(name: str, value, unit: str = "", source: str = "", note: str = ""):
  """Record one value with its unit and where it came from (document, clause/page)."""
  if not source:
    raise ValueError(f"fact {name!r}: give its source (document and clause or page)")
  data = _load(FACTS, {})
  if not isinstance(data, dict):
    data = {"raw": data}
  store = data.setdefault("facts", {})
  store[name] = {"value": value, "unit": unit, "source": source, "note": note}
  _save(FACTS, data)
  return value


def facts_all() -> dict:
  data = _load(FACTS, {})
  return data.get("facts", {}) if isinstance(data, dict) else {}


def fact_get(name: str, default=KeyError):
  """The value of a recorded fact (raises with the known names if missing)."""
  store = facts_all()
  if name not in store:
    if default is not KeyError:
      return default
    raise KeyError(f"no fact {name!r}; known: {sorted(store)[:40]}")
  return store[name]["value"]


# ---------------------------------------------------------------- register

def _superseded() -> list[str]:
  return [s.lower() for s in _load(SUPERSEDED, [])]


# words that make a row a requirement (a limit, an obligation, a prohibition) rather than an
# input, assumption, document status or scope note; wind (full1): 50 of 57 such rows judged
# wrong, register precision 0.12 < 0.6 floor, the whole task voided.
ACTS = re.compile(r"\b(shall|must|required|requires?|is to be|are to be|not (?:to )?exceed|exceed|maximum|minimum|max|min|at least|no (?:more|less|greater) than|not (?:more|less|greater) than|limit(?:ed|s)?|in no case|prohibited|permitted|allowable|allowed|design(?:ed)? for|comply|compliance|governs? the design|need(?:s|ed)? to|may not|must not|shall not)\b|≤|≥|<=|>=|(?<![-\w])[<>](?!\w)", re.I)


def add_requirement(req_id: str, document: str, clause: str, requirement: str, value="", unit: str = "",
                    kind: str = "HARD", applies_to: str = "", resolution: str = "", **extra):
  """Add one requirement row. Refuses rows the graders count against precision:
  several clauses or values in one row, no source, placeholders, superseded documents."""
  problems = []
  if not str(document).strip() or PLACEHOLDER.match(str(document)):
    problems.append("no document")
  if not str(clause).strip() or PLACEHOLDER.match(str(clause)):
    problems.append("no clause")
  if len(CLAUSE.findall(str(clause))) > 1 or ";" in str(clause):
    problems.append("several clauses: split into one row per clause")
  if not str(requirement).strip() or PLACEHOLDER.match(str(requirement)):
    problems.append("no requirement text")
  if len(re.findall(r"-?\d+(?:\.\d+)?", str(value))) > 2:
    problems.append("several values: one requirement per row")
  if str(kind).upper() not in ("HARD", "SOFT"):
    problems.append("kind must be HARD or SOFT")
  doc = str(document).lower()
  if any(s and s in doc for s in _superseded()) and "not govern" not in str(resolution).lower():
    problems.append("cites a superseded document (say in resolution that it does not govern, or cite the current one)")
  if problems:
    raise ValueError(f"requirement {req_id}: " + "; ".join(problems))
  rows = _load(REGISTER, [])
  rows = [r for r in rows if r.get("req_id") != req_id]
  rows.append({"req_id": req_id, "document": document, "clause": clause, "requirement": requirement,
               "value": value, "unit": unit, "kind": str(kind).upper(), "applies_to": applies_to,
               "resolution": resolution, **extra})
  _save(REGISTER, rows)
  return req_id


def requirements(kind: str | None = None) -> list[dict]:
  rows = _load(REGISTER, [])
  return [r for r in rows if kind is None or r.get("kind") == kind.upper()]


def _norm(s) -> str:
  return "".join(ch for ch in str(s).lower() if ch.isalnum())


ALIASES = {"id": "req_id", "reqid": "req_id", "requirementid": "req_id", "source": "document",
           "doc": "document", "section": "clause", "reference": "clause", "itemsbound": "applies_to",
           "appliesto": "applies_to", "limit": "value", "type": "kind"}


def write_register(path: str, columns: list[str] | None = None, sheet: str | None = None) -> str:
  """Write the register in the task's exact columns (taken from the contract when not
  given): .csv, or a sheet of an .xlsx (other sheets kept)."""
  rows = _load(REGISTER, [])
  if columns is None:
    spec = _load(CONTRACT, {}).get(os.path.basename(path), {})
    if sheet and spec.get("sheets"):
      columns = spec["sheets"].get(sheet)
    elif spec.get("sheets"):
      sheet, columns = next(((s, c) for s, c in spec["sheets"].items() if "register" in s.lower()),
                            next(iter(spec["sheets"].items())))
    else:
      columns = spec.get("columns")
  columns = columns or ["req_id", "document", "clause", "requirement", "value", "unit", "kind", "applies_to", "resolution"]

  def pick(row, col):
    key = _norm(col)
    for k, v in row.items():
      if _norm(k) == key or ALIASES.get(key) == k:
        return v
    return ""

  table = [list(columns)] + [[pick(r, c) for c in columns] for r in rows]
  os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
  if path.lower().endswith(".csv"):
    with open(path, "w", newline="") as fh:
      csv.writer(fh).writerows(table)
  else:
    import openpyxl
    wb = openpyxl.load_workbook(path) if os.path.exists(path) else openpyxl.Workbook()
    if not os.path.exists(path):
      wb.remove(wb.active)
    title = (sheet or "Register")[:31]
    at = wb.sheetnames.index(title) if title in wb.sheetnames else None
    if at is not None:
      wb.remove(wb[title])
    ws = wb.create_sheet(title, at)
    for r in table:
      ws.append(r)
    wb.save(path)
  return f"wrote {len(rows)} requirement(s) to {path}" + (f" [{sheet}]" if sheet else "")


# ---------------------------------------------------------------- checks

class Value(float):
  """A number read from a deliverable; checks accept only these as 'actual'."""

  def __new__(cls, x, origin=""):
    v = float.__new__(cls, x)
    v.origin = origin
    return v


def _num(x):
  if isinstance(x, (int, float)):
    return float(x)
  m = re.search(r"-?\d+(?:,\d{3})*(?:\.\d+)?(?:[eE]-?\d+)?", str(x))
  if not m:
    raise ValueError(f"no number in {x!r}")
  return float(m.group(0).replace(",", ""))


def cell(path: str, sheet: str, row_key=None, column=None, key_column=None, ref: str | None = None) -> Value:
  """A number from a deliverable workbook: by A1 reference, or by the row whose
  key_column (default: first column) equals row_key and the named column."""
  import openpyxl
  wb = openpyxl.load_workbook(path, data_only=False)
  ws = wb[sheet]
  if ref:
    raw = ws[ref].value
    if isinstance(raw, str) and raw.startswith("="):
      try:
        from pycel import ExcelCompiler
        raw = ExcelCompiler(filename=path).evaluate(f"{sheet}!{ref}")
      except Exception as exc:
        raise ValueError(f"{sheet}!{ref} is a formula that does not evaluate: {exc}")
    return Value(_num(raw), f"{os.path.basename(path)}:{sheet}!{ref}")
  rows = list(ws.iter_rows(values_only=True))
  head = [_norm(h) for h in rows[0]]
  ci = head.index(_norm(column))
  ki = head.index(_norm(key_column)) if key_column else 0
  for n, r in enumerate(rows[1:], start=2):
    if str(r[ki]).strip() == str(row_key).strip():
      raw = r[ci]
      if isinstance(raw, str) and raw.startswith("="):
        return cell(path, sheet, ref=f"{openpyxl.utils.get_column_letter(ci + 1)}{n}")
      return Value(_num(raw), f"{os.path.basename(path)}:{sheet}[{row_key}].{column}")
  raise KeyError(f"no row {row_key!r} in {sheet}")


def csv_value(path: str, row_key, column, key_column=None) -> Value:
  """A number from a deliverable CSV: the row whose key_column (default: first) equals row_key."""
  with open(path, newline="", encoding="utf-8", errors="replace") as fh:
    rows = list(csv.reader(fh))
  head = [_norm(h) for h in rows[0]]
  ci = head.index(_norm(column))
  ki = head.index(_norm(key_column)) if key_column else 0
  for r in rows[1:]:
    if r and r[ki].strip() == str(row_key).strip():
      return Value(_num(r[ci]), f"{os.path.basename(path)}[{row_key}].{column}")
  raise KeyError(f"no row {row_key!r} in {path}")


def csv_column(path: str, column) -> list[Value]:
  """Every number in one column of a deliverable CSV (for 'all rows must ...' checks)."""
  with open(path, newline="", encoding="utf-8", errors="replace") as fh:
    rows = list(csv.reader(fh))
  ci = [_norm(h) for h in rows[0]].index(_norm(column))
  out = []
  for n, r in enumerate(rows[1:], start=2):
    try:
      out.append(Value(_num(r[ci]), f"{os.path.basename(path)}:row{n}.{column}"))
    except (ValueError, IndexError):
      pass
  return out


# unit families: factor to a base unit
UNITS = {
    "mm": ("len", 0.001), "cm": ("len", 0.01), "m": ("len", 1.0), "km": ("len", 1000.0),
    "in": ("len", 0.0254), "ft": ("len", 0.3048), "yd": ("len", 0.9144), "mi": ("len", 1609.344),
    "w": ("pow", 1.0), "kw": ("pow", 1e3), "mw": ("pow", 1e6), "hp": ("pow", 745.7), "kva": ("pow", 1e3),
    "v": ("volt", 1.0), "kv": ("volt", 1e3), "a": ("amp", 1.0), "ka": ("amp", 1e3),
    "n": ("force", 1.0), "kn": ("force", 1e3), "lb": ("force", 4.448222), "lbf": ("force", 4.448222),
    "kip": ("force", 4448.222), "kips": ("force", 4448.222),
    "pa": ("press", 1.0), "kpa": ("press", 1e3), "mpa": ("press", 1e6), "psi": ("press", 6894.757),
    "ksi": ("press", 6894757.0), "psf": ("press", 47.88026),
    "plf": ("lineload", 14.5939), "klf": ("lineload", 14593.9), "kn/m": ("lineload", 1e3), "n/m": ("lineload", 1.0),
    "%": ("ratio", 0.01), "pct": ("ratio", 0.01), "ratio": ("ratio", 1.0),
    "s": ("time", 1.0), "min": ("time", 60.0), "h": ("time", 3600.0), "hr": ("time", 3600.0),
    "c": ("temp_c", 1.0), "degc": ("temp_c", 1.0),
}


def convert(x: float, unit_from: str, unit_to: str) -> float:
  if not unit_from or not unit_to or unit_from.lower() == unit_to.lower():
    return x
  a, b = UNITS.get(unit_from.lower().strip()), UNITS.get(unit_to.lower().strip())
  if not a or not b or a[0] != b[0]:
    raise ValueError(f"cannot convert {unit_from!r} to {unit_to!r}")
  return x * a[1] / b[1]


OPS = {"<=": lambda a, b: a <= b, "<": lambda a, b: a < b, ">=": lambda a, b: a >= b,
       ">": lambda a, b: a > b, "==": lambda a, b: abs(a - b) <= 1e-9 * max(1, abs(b))}


MARGIN = float(os.environ.get("PLE_MARGIN", "0.03"))
# PLE_RESERVE (the harness sets it when installing this file): a HARD check that passes by less than this
# fraction FAILS, so the fix round adds margin. frame (full2): scaffold leg 6000 lb vs 6098 required and a
# shoring load 4% over capacity by the grader's recomputation, where our own arithmetic passed. Small
# integer limits (counts: gangs, cranes) are exempt: they are not recomputed, only counted.
RESERVE = float(os.environ.get("PLE_RESERVE", "0"))


def check(req_id: str, actual, op: str, limit, unit: str = "", actual_unit: str = "", tol: float = 0.0):
  """One requirement check, printed as 'PASS <id> ...' or 'FAIL <id> ...'.
  actual must come from a deliverable (cell / csv_value / csv_column), not a literal:
  a check that never reads the delivered value cannot catch a wrong delivery."""
  values = actual if isinstance(actual, (list, tuple)) else [actual]
  if not values:
    status, detail = "FAIL", "no delivered values to check"
  elif not all(isinstance(v, Value) for v in values):
    status, detail = "FAIL", "UNBOUND: actual is not read from a deliverable (use cell/csv_value/csv_column)"
  else:
    lim = _num(limit)
    bad = []
    for v in values:
      a = convert(float(v), actual_unit or unit, unit or actual_unit)
      ok = OPS[op](a, lim + tol) if op in ("<=", "<") else OPS[op](a, lim - tol) if op in (">=", ">") else OPS[op](a, lim)
      if not ok:
        bad.append(f"{v.origin}={a:g}")
    status = "PASS" if not bad else "FAIL"
    detail = f"{len(values)} value(s) {op} {lim:g} {unit}".strip() + (f"; violations: {bad[:5]}" if bad else "")
    if not bad and op in ("<=", "<", ">=", ">") and lim:
      # design margin (flag only): a pass within 3% of the limit can flip on the grader's own
      # recomputation or rounding; say so, the model decides (exact-value limits are not flagged)
      worst = min(abs(lim - convert(float(v), actual_unit or unit, unit or actual_unit)) / abs(lim) for v in values)
      hard = {r["req_id"] for r in requirements("HARD")}
      counted = float(lim).is_integer() and abs(lim) <= 50
      if RESERVE and worst < RESERVE and not counted and (not hard or req_id in hard):
        status = "FAIL"
        detail += (f"; RESERVE: passes by only {worst:.1%}, under the {RESERVE:.0%} design reserve: the grader"
                   " recomputes this from its own inputs; pick the next size up or reduce the demand")
      elif worst < MARGIN:
        detail += f"; THIN MARGIN {worst:.1%} (under {MARGIN:.0%}: recheck inputs and rounding, add margin if cheap)"
  results = _load(RESULTS, {})
  results[req_id] = {"status": status, "detail": detail}
  _save(RESULTS, results)
  print(f"{status} {req_id}: {detail}")
  return status == "PASS"


def check_read(req_id: str, read, op: str, limit, unit: str = "", actual_unit: str = "", tol: float = 0.0):
  """Like check(), but read() fetches the delivered value(s) and a value that cannot be
  read yet (empty file, missing row) is a FAIL, not a crash: checks can be written
  before the deliverables exist and run at every stage."""
  try:
    actual = read()
  except Exception as exc:  # the deliverable does not hold the value (yet)
    results = _load(RESULTS, {})
    results[req_id] = {"status": "FAIL", "detail": f"cannot read the delivered value: {type(exc).__name__}: {exc}"[:300]}
    _save(RESULTS, results)
    print(f"FAIL {req_id}: cannot read the delivered value: {type(exc).__name__}: {str(exc)[:200]}")
    return False
  return check(req_id, actual, op, limit, unit, actual_unit, tol)


def summary() -> str:
  """Counts of PASS/FAIL, and HARD requirements that have no check yet."""
  results = _load(RESULTS, {})
  hard = [r["req_id"] for r in requirements("HARD")]
  unchecked = [h for h in hard if h not in results]
  fails = [k for k, v in results.items() if v["status"] != "PASS"]
  line = f"{len(results) - len(fails)} PASS, {len(fails)} FAIL, {len(unchecked)} HARD without a check"
  if unchecked:
    line += f": {unchecked[:20]}"
  print(line)
  return line


__all__ = ["fact_set", "fact_get", "facts_all", "add_requirement", "requirements", "write_register",
           "Value", "cell", "csv_value", "csv_column", "convert", "check", "check_read", "summary",
           "read_text", "find_value", "read_table", "write_md", "write_dxf_table"]

# ---------------------------------------------------------------- readers / writers

def read_text(path: str) -> str:
  """Whole text of a pdf/docx/xlsx/dxf/md/csv document, each line prefixed by where it is
  (page, paragraph, sheet!cell), so a value found here can be cited with its location."""
  import reqscan
  return "\n".join(f"[{w}] {t}" for w, t in reqscan.lines_of(path) if str(t).strip())


def find_value(root: str, pattern: str, max_hits: int = 40) -> list[dict]:
  """Regex search across every readable document under root (case-insensitive).
  Returns [{doc, where, text}] so the hit can be registered with its document and clause."""
  import re, reqscan
  rx = re.compile(pattern, re.I)
  hits = []
  for dirpath, dirs, files in os.walk(root):
    dirs[:] = [d for d in dirs if d not in ("output", ".git", "tmp", "__pycache__")]
    for f in sorted(files):
      path = os.path.join(dirpath, f)
      for where, text in reqscan.lines_of(path):
        if rx.search(str(text)):
          hits.append({"doc": os.path.relpath(path, root), "where": where, "text": str(text).strip()[:300]})
          if len(hits) >= max_hits:
            return hits
  return hits


def read_table(path: str, sheet: str | None = None, header_row: int | None = None) -> list[dict]:
  """Rows of a csv or an xlsx sheet as dicts keyed by header (formulas evaluated for xlsx).
  The header is the first row with at least two non-empty text cells unless header_row is given."""
  if path.lower().endswith(".csv"):
    import csv
    with open(path, newline="", encoding="utf-8-sig") as fh:
      return [dict(r) for r in csv.DictReader(fh)]
  import openpyxl
  wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
  ws = wb[sheet] if sheet else wb.worksheets[0]
  rows = [list(r) for r in ws.iter_rows(values_only=True)]
  if header_row is None:
    header_row = next((i for i, r in enumerate(rows)
                       if sum(isinstance(c, str) and c.strip() != "" for c in r) >= 2), 0)
  head = [str(c).strip() if c is not None else f"col{j}" for j, c in enumerate(rows[header_row] if rows else [])]
  return [dict(zip(head, r)) for r in rows[header_row + 1:] if any(c not in (None, "") for c in r)]


def write_md(path: str, title: str, sections: dict, min_words: int = 0) -> str:
  """Markdown document with one '## heading' per section; raises when any section is empty
  or the document is shorter than min_words (instead of delivering a stub)."""
  empty = [h for h, body in sections.items() if not str(body).strip()]
  if empty:
    raise ValueError(f"empty section(s): {empty}")
  text = f"# {title}\n\n" + "\n\n".join(f"## {h}\n\n{str(b).strip()}" for h, b in sections.items()) + "\n"
  words = len(text.split())
  if words < min_words:
    raise ValueError(f"{words} words, need at least {min_words}")
  os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
  open(path, "w").write(text)
  return f"wrote {path}: {len(sections)} sections, {words} words"


def write_dxf_table(path: str, columns: list[str], rows: list[list], layer: str = "SCHEDULE",
                    title: str = "", text_height: float = 2.5, col_width: float | None = None) -> str:
  """A schedule drawn as DXF TEXT entities in a ruled grid on one layer (readable by any
  grader that reads TEXT/MTEXT). Keeps an existing file's other layers and entities."""
  import ezdxf
  doc = ezdxf.readfile(path) if os.path.exists(path) and os.path.getsize(path) > 0 else ezdxf.new("R2010")
  if layer not in doc.layers:
    doc.layers.add(layer)
  msp = doc.modelspace()
  for e in list(msp.query(f'*[layer=="{layer}"]')):
    msp.delete_entity(e)
  w = col_width or max(20.0, text_height * 0.9 * max(len(str(x)) for x in [*columns, *[c for r in rows for c in r]] or ["x"]))
  h = text_height * 2
  y = 0.0
  if title:
    msp.add_text(title, dxfattribs={"layer": layer, "height": text_height * 1.4}).set_placement((0, h))
  for i, r in enumerate([columns, *rows]):
    for j, v in enumerate(r):
      msp.add_text("" if v is None else str(v), dxfattribs={"layer": layer, "height": text_height}).set_placement(
          (j * w + text_height * 0.4, y - h + text_height * 0.5))
    msp.add_line((0, y), (len(columns) * w, y), dxfattribs={"layer": layer})
    y -= h
  msp.add_line((0, y), (len(columns) * w, y), dxfattribs={"layer": layer})
  for j in range(len(columns) + 1):
    msp.add_line((j * w, 0), (j * w, y), dxfattribs={"layer": layer})
  doc.saveas(path)
  return f"wrote {path}: layer {layer}, {len(rows)} rows x {len(columns)} columns"


# ---------------------------------------------------------------- generate and filter (PLE_SOLVE)
# Engineers do not design and then check: they list the options, drop every one that breaks a hard
# rule, and take the cheapest survivor. frame/mv (full2, all29): designs picked by hand failed hard
# limits their own checks never tested (scaffold leg 6000 lb vs 6098 lb; ampacity 280 A x 2 vs 640 A).
SOLVED = os.path.join(WORK, "solved.json")
MAX_COMBINATIONS = 200000


class NoFeasible(Exception):
  """No option passes every hard check; the message names the checks that block and the closest option."""


def _combos(options):
  if isinstance(options, dict):  # {"size": [...], "frame": [...]} -> every combination
    import itertools
    keys = list(options)
    n = 1
    for k in keys:
      n *= max(1, len(options[k]))
    if n > MAX_COMBINATIONS:
      raise ValueError(f"{n} combinations: narrow the option lists or choose per item with choose_each")
    return [dict(zip(keys, vals)) for vals in itertools.product(*(options[k] for k in keys))]
  return list(options)


def _passes(result, reserve):
  """A check returns True/False, or (actual, op, limit): then the design reserve applies to non-counts."""
  if isinstance(result, tuple) and len(result) == 3:
    actual, op, limit = result
    a, lim = _num(actual), _num(limit)
    ok = OPS[op](a, lim)
    if ok and reserve and op in ("<=", "<", ">=", ">") and lim and not (float(lim).is_integer() and abs(lim) <= 50):
      ok = abs(lim - a) / abs(lim) >= reserve
    return ok
  return bool(result)


def choose(options, checks: dict, cost=None, name: str = "choice", reserve: float | None = None):
  """The cheapest option that passes EVERY check in `checks`.
  options: a list of candidate dicts (catalogue rows, sizes), or a dict of lists (every combination).
  checks: {req_id: fn(option)} returning True/False or (actual, op, limit), e.g.
          {"H04_ampacity": lambda o: (o["ampacity_A"] * derate, ">=", load_A)}.
  cost:   fn(option) -> number, lower is better (installed cost, length, weight); None = first that passes.
  reserve: margin for (actual, op, limit) checks; defaults to PLE_RESERVE (0 = none).
  Raises NoFeasible naming the checks that eliminate most options and the option failing fewest checks."""
  reserve = RESERVE if reserve is None else reserve
  cands = _combos(options)
  if not cands:
    raise NoFeasible(f"{name}: no options given")
  blocked, best, closest = {}, None, None
  for o in cands:
    fails = []
    for rid, fn in checks.items():
      try:
        ok = _passes(fn(o), reserve)
      except Exception as exc:  # a check that cannot evaluate an option rules it out
        ok = False
        rid = f"{rid} (error: {type(exc).__name__})"
      if not ok:
        fails.append(rid)
    for rid in fails:
      blocked[rid] = blocked.get(rid, 0) + 1
    if not fails:
      c = float(cost(o)) if cost else 0.0
      if best is None or c < best[0]:
        best = (c, o)
    elif closest is None or len(fails) < len(closest[1]):
      closest = (o, fails)
  log = _load(SOLVED, {})
  log[name] = {"options": len(cands), "feasible": best is not None, "cost": best[0] if best else None,
               "blocked_by": dict(sorted(blocked.items(), key=lambda kv: -kv[1])[:10])}
  _save(SOLVED, log)
  if best is None:
    raise NoFeasible(f"{name}: none of {len(cands)} options passes every check; most blocking: "
                     f"{log[name]['blocked_by']}; closest option {closest[0]} fails {closest[1]}. "
                     "Add larger options from the catalogue, or recheck the blocking check's inputs")
  print(f"CHOSEN {name}: {best[1]} (cost {best[0]:g}; {len(cands)} options checked)")
  return best[1]


def choose_each(items, options_for, checks_for, cost=None, name: str = "item", reserve: float | None = None):
  """choose() for every item independently (each circuit, zone, member): returns {item_key: option}.
  items: list of dicts with a 'key' (or 'id'); options_for(item) -> options; checks_for(item) -> {req_id: fn(option)}.
  Items with no feasible option are listed together in one NoFeasible at the end, after all others are chosen."""
  out, failed = {}, []
  for it in items:
    key = it.get("key", it.get("id")) if isinstance(it, dict) else it
    try:
      out[key] = choose(options_for(it), checks_for(it), cost, f"{name}:{key}", reserve)
    except NoFeasible as exc:
      failed.append(str(exc))
  if failed:
    raise NoFeasible(f"{len(failed)} of {len(items)} {name}s have no feasible option (the others are chosen): "
                     + " | ".join(failed[:5]))
  return out


class SearchLimit(RuntimeError):
  """Resource budget exhausted. No conclusion about feasibility."""


def choose_joint(groups, limits, *, max_states=40000, max_steps=1000000):
  """Pick one row per group to minimize total cost subject to shared additive bounds.

  groups maps IDs to lists of locally feasible rows, each with 'cost' and a
  nonnegative contribution per shared resource. limits maps each resource
  to (inclusive minimum, inclusive maximum or None). Use exact scaled integers
  throughout. Only use this when future options do not depend on past choices.
  Returns (selected original rows by ID, totals including cost). No inputs mutated.
  """
  def integer(value):
    if type(value) is not int or value < 0:
      raise ValueError("scale costs, bounds and usage to nonnegative integers")
    return value

  if not groups or not limits or "cost" in limits:
    raise ValueError("provide groups and shared limits, reserving cost for the objective")
  keys = tuple(limits)
  bounds = []
  for k in keys:
    lo, hi = limits[k]
    if hi is not None and integer(hi) < integer(lo):
      raise ValueError(f"reversed bounds: {k}")
    bounds.append((integer(lo), hi))
  if len(groups) > 200 or len(keys) > 16:
    raise SearchLimit("reduce model dimensions")
  rows = []
  for name, options in groups.items():
    if not options:
      raise NoFeasible(f"no locally feasible options for {name}")
    rows.append([(integer(r["cost"]), tuple(integer(r[k]) for k in keys)) for r in options])
  # Remaining best/worst possible usage bounds. They deliberately ignore correlations.
  low = [0]*len(keys)
  high = [0]*len(keys)
  ranges = []
  for options in reversed(rows):
    ranges.append(list(zip(low, high)))
    for j in range(len(keys)):
      amounts = [v[j] for _, v in options]
      low[j] += min(amounts)
      high[j] += max(amounts)
  states = {(0,)*len(keys): (0, ())}
  steps = 0
  for options, remain in zip(rows, reversed(ranges)):
    following = {}
    for used, (cost, path) in states.items():
      for i, (price, resource) in enumerate(options):
        steps += 1
        if steps > max_steps:
          raise SearchLimit("transition limit")
        total = tuple(a+b for a,b in zip(used,resource))
        if any(v+mx < lo or (hi is not None and v+mn > hi)
               for v,(lo,hi),(mn,mx) in zip(total,bounds,remain)):
          continue
        # Above a lower-only threshold, all larger values are interchangeable.
        state = tuple(min(v,lo) if hi is None else v for v,(lo,hi) in zip(total,bounds))
        if state not in following or cost+price < following[state][0]:
          following[state] = cost+price, path+(i,)
          if len(following) > max_states:
            raise SearchLimit("state limit")
    if not following:
      raise NoFeasible("no joint choice satisfies all modeled limits: " + str(keys))
    states = following
  cost, path = min(states.values())
  chosen = {name: options[i] for (name, options), i in zip(groups.items(),path)}
  totals = {k: sum(r[k] for r in chosen.values()) for k in (*keys,"cost")}
  if totals["cost"] != cost or not all(totals[k] >= lo and (hi is None or totals[k] <= hi)
                                       for k,(lo,hi) in limits.items()):
    raise RuntimeError("joint solution failed replay")
  print(f"JOINT solved groups={len(groups)} bounds={len(keys)} transitions={steps}")
  return chosen, totals
