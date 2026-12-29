"""Evaluate declarative numeric constraints on delivered tables. No eval or extraction."""
import hashlib
import csv
from decimal import Decimal
import io
import json
import operator
import os
import re
import sys
import stat
import time
import zipfile

OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge, "==": operator.eq}
LIMIT = 8 * 1024 * 1024


def number(value):
  text = str(value).strip().replace("−", "-")
  if len(text) > 80 or not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,4})?", text):
    raise ValueError("expected a finite number without embedded units")
  return Decimal(text)


def bounded(stream, limit=LIMIT):
  data = stream.read(limit + 1)
  if len(data) > limit:
    raise ValueError("size limit exceeded")
  return data


def _snapshot(name, paths):
  path, sep, member = name.partition("::")
  if path not in paths or not os.path.isfile(path) or os.path.islink(path):
    raise ValueError("file must match an existing declared output path")
  if sep:
    with zipfile.ZipFile(path) as z:
      if z.namelist().count(member) != 1:
        raise ValueError("expected exactly one matching archive entry")
      with z.open(member) as f:
        data = bounded(f)
  else:
    with open(path, "rb") as f:
      data = bounded(f)
  ext = os.path.splitext(member or path)[1].lower()
  if ext not in (".csv", ".tsv"):
    raise ValueError("expected CSV or TSV")
  return data, ext


def _rows(snapshot):
  data, ext = snapshot
  reader = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""),
                      delimiter="," if ext == ".csv" else "\t", strict=True)
  header = next(reader, [])
  if not header or len(set(header)) != len(header):
    raise ValueError("empty or ambiguous header")
  yield header
  for row in reader:
    if not row:
      continue
    if len(row) != len(header):
      raise ValueError("ragged table")
    yield row


def table(name, paths):
  yield from _rows(_snapshot(name, paths))


def evaluate(rule, paths, *, rows=None):
  """Evaluate delivered rows, or a disposable iterator for mutation tests."""
  fields = ("source", "file", "key", "column", "unit", "op")
  if not all(isinstance(rule.get(k), str) and rule[k].strip() for k in fields):
    raise ValueError("missing source, file, key, column, unit or op")
  ids = rule["items"]
  if not isinstance(ids, list) or not 1 <= len(ids) <= 5000 or not all(
      isinstance(i, str) and i.strip() == i and i for i in ids) or len(set(ids)) != len(ids):
    raise ValueError("expected distinct nonempty item IDs")
  limit, compare = number(rule["limit"]), OPS[rule["op"]]
  if rows is None:
    rows = table(rule["file"], paths)
  header = next(rows)
  key, column = header.index(rule["key"]), header.index(rule["column"])
  units = header.index(rule["unit_column"]) if "unit_column" in rule else None
  if key == column or units in (key, column):
    raise ValueError("overlapping key, measurement or unit columns")
  seen = dict.fromkeys(ids)
  duplicates = set()
  for row in rows:
    item = row[key].strip()
    if item in seen:
      if seen[item] is not None:
        duplicates.add(item)
      seen[item] = (row[column], row[units] if units is not None else rule["unit"])
  issues = []
  checked = 0
  for item, pair in seen.items():
    label = f"{rule['source'][:90]} | {rule['file'][-90:]} | {item[:50]} | {rule['column'][:60]}"
    if item in duplicates or pair is None:
      issues.append(f"[CHECK] {label}: {'duplicate' if pair else 'missing'} item ID")
      continue
    raw, unit = pair
    if unit.strip() != rule["unit"]:
      issues.append(f"[CHECK] {label}: expected {rule['unit']}, got {unit[:30]!r}. Verify units.")
      continue
    try:
      value = number(raw)
    except ValueError:
      issues.append(f"[CHECK] {label}: unreadable measurement {raw[:40]!r}")
      continue
    checked += 1
    if not compare(value, limit):
      issues.append(f"[HARD] {label}: observed {value}, required {rule['op']} {limit} {unit}")
  return checked, len(ids), issues


def _digest(value):
  return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _violating_value(rule):
  # Strict constraints fail at equality. For inclusive ones choose a value
  # beyond the bound without rounding extremely small differences to zero.
  op, limit = rule["op"], number(rule["limit"])
  if op in ("<", ">"):
    return str(limit)
  if op == "==":
    return "1" if limit == 0 else "0"
  if limit == 0:
    return "1" if op == "<=" else "-1"
  if op == "<=":
    return "0" if limit < 0 else str(limit.next_plus())
  return "0" if limit > 0 else str(limit.next_minus())


def _mutate(rule, snapshot, kind, deadline):
  rows = _rows(snapshot)
  header = next(rows)
  key = header.index(rule["key"])
  yield header
  for index, row in enumerate(rows):
    if index % 512 == 0 and time.monotonic() >= deadline:
      raise TimeoutError
    if row[key].strip() == rule["items"][0]:
      if kind == "missing":
        continue
      if kind == "units":
        row[header.index(rule["unit_column"])] = "__wrong__" if rule["unit"] != "__wrong__" else "?"
      else:
        row[header.index(rule["column"])] = _violating_value(rule)
    yield row


def _probe(rule, snapshot, counters, deadline):
  # The clean rule must pass first. Every deliberately broken row must then
  # produce its own diagnostic, not an arbitrary exception or generic warning.
  n = len(rule["items"])
  label = (f"{rule['source'][:90]} | {rule['file'][-90:]} | "
           f"{rule['items'][0][:50]} | {rule['column'][:60]}: ")
  ok = True
  for kind in ("missing", "units", "limit"):
    counters["attempted"] += 1
    detected = False
    try:
      if time.monotonic() < deadline:
        count, total, errors = evaluate(rule, (), rows=_mutate(rule, snapshot, kind, deadline))
        if len(errors) == 1 and total == n:
          error = errors[0]
          if kind == "limit":
            detected = count == n and error.startswith("[HARD] " + label + "observed ")
          else:
            suffix = "missing item ID" if kind == "missing" else "Verify units."
            detected = count == n-1 and error.startswith("[CHECK] " + label) and error.endswith(suffix)
    except Exception:
      pass  # Invalid mutant, deadline or checker crash cannot certify the rule.
    counters["detected" if detected else "unknown"] += 1
    ok &= detected
  return ok


def audit(filename, paths, *, probe_seconds=6):
  """Check numeric rules and test checker sensitivity, never source completeness."""
  if not stat.S_ISREG(os.lstat(filename).st_mode):
    raise ValueError("expected regular rule file")
  def unique(pairs):
    mapping = dict(pairs)
    if len(mapping) != len(pairs):
      raise ValueError("duplicate rule field")
    return mapping
  with open(filename, "rb") as f:
    rules = json.loads(bounded(f, 512 * 1024), parse_float=Decimal, object_pairs_hook=unique)
  if not isinstance(rules, list) or not 1 <= len(rules) <= 24:
    raise ValueError("expected 1 to 24 rules")
  counters = dict(attempted=0, detected=0, unknown=0)
  report = dict(rules=len(rules), checked=0, expected=0, invalid=0, defects=0,
                issues=[], verified=[], ledger=[], mutations=counters)
  deadline = time.monotonic() + min(10, max(0, probe_seconds))
  for n, rule in enumerate(rules, 1):
    entry = dict(source=None, revision=None, rule_hash=None, file_hash=None, binding_hash=None,
                 result="UNKNOWN", next_action="Check rule schema, file and row mapping")
    report["ledger"].append(entry)
    try:
      if not isinstance(rule, dict):
        raise ValueError("expected rule object")
      entry.update(source=str(rule.get("source", ""))[:90],
                   revision=str(rule["revision"])[:60] if "revision" in rule else None,
                   rule_hash=_digest(rule))
      snapshot = _snapshot(rule["file"], paths)
      entry["file_hash"] = hashlib.sha256(snapshot[0]).hexdigest()
      entry["binding_hash"] = _digest([entry["rule_hash"], entry["file_hash"]])
      checked, expected, issues = evaluate(rule, (), rows=_rows(snapshot))
    except Exception as exc:
      report["invalid"] += 1
      issues = [f"[CHECK] Rule {n} unverified: {str(exc)[:120]}"]
    else:
      report["checked"] += checked
      report["expected"] += expected
      if any(i.startswith("[HARD]") for i in issues):
        entry.update(result="FAIL", next_action="Correct violating values and recheck")
      elif issues or checked != expected:
        entry.update(next_action="Resolve missing or ambiguous item, value or unit")
      elif not rule.get("unit_column"):
        entry.update(next_action="Verify units against governing source")
      elif _probe(rule, snapshot, counters, deadline):
        report["verified"].append(entry["rule_hash"])
        entry.update(result="PASS", next_action="Confirm source applicability independently")
      else:
        entry.update(next_action="Inspect inconclusive verifier probes")
        issues.append(f"[CHECK] Rule {n} mutation test inconclusive. Verify independently.")
    report["defects"] += len(issues)
    report["issues"].extend(issues[:3])
  report["issues"] = [" ".join(i.split())[:450] for i in report["issues"][:12]]
  return report


if __name__ == "__main__":
  try:
    result = audit(sys.argv[1], json.loads(sys.argv[2]))
  except FileNotFoundError:
    result = {"status": "no rule file", "issues": []}
  except Exception as error:
    result = {"status": "invalid", "issues": [f"[CHECK] Unverified rule file: {str(error)[:120]}"]}
  print("RULES " + json.dumps(result))
