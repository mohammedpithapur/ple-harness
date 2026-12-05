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
           "Value", "cell", "csv_value", "csv_column", "convert", "check", "check_read", "summary"]
