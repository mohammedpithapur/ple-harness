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


def table(name, paths):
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


def evaluate(rule, paths):
  fields = ("source", "file", "key", "column", "unit", "op")
  if not all(isinstance(rule.get(k), str) and rule[k].strip() for k in fields):
    raise ValueError("missing source, file, key, column, unit or op")
  ids = rule["items"]
  if not isinstance(ids, list) or not 1 <= len(ids) <= 5000 or not all(
      isinstance(i, str) and i.strip() == i and i for i in ids) or len(set(ids)) != len(ids):
    raise ValueError("expected distinct nonempty item IDs")
  limit, compare = number(rule["limit"]), OPS[rule["op"]]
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


def audit(filename, paths):
  with open(filename, "rb") as f:
    rules = json.loads(bounded(f, 512 * 1024), parse_float=Decimal)
  if not isinstance(rules, list) or not 1 <= len(rules) <= 24:
    raise ValueError("expected 1 to 24 rules")
  report = dict(rules=len(rules), checked=0, expected=0, invalid=0, defects=0, issues=[], verified=[])
  for n, rule in enumerate(rules, 1):
    try:
      checked, expected, issues = evaluate(rule, paths)
    except Exception as exc:
      report["invalid"] += 1
      issues = [f"[CHECK] Rule {n} unverified: {str(exc)[:120]}"]
    else:
      report["checked"] += checked
      report["expected"] += expected
      if checked == expected and not issues and rule.get("unit_column"):
        # Bind the result to the complete rule including units and item list.
        signature = json.dumps(rule, sort_keys=True, default=str).encode()
        report["verified"].append(hashlib.sha256(signature).hexdigest())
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
