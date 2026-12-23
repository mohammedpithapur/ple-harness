"""Compares delivered files with the templates and JSON schemas the task supplies.

Dec 23: a complete seismic package scored 0 because one key held an object where the supplied template has a text, and the
client's reader stopped there. Usage: shapecheck.py <output dir> [...]; prints "SHAPE <text>" per difference.
"""
import json
import os
import re
import sys

LIMIT = 14


def kind(v):
  if isinstance(v, bool):
    return "true/false"
  if isinstance(v, (int, float)):
    return "number"
  return {str: "text", list: "list", dict: "object"}.get(type(v), "empty")


def is_slot(key):
  """A key that stands for many keys (an id to fill in), not a fixed name."""
  return bool(re.search(r"[<>{}\[\]*]|^_|\.\.\.|example", str(key), re.I))


def shape(want, got, at, out):
  a, b = kind(want), kind(got)
  if a == "empty" or got is None:
    return
  if a == "text" and re.match(r"\s*(?:<|\[|number|float|int|list|object|array|true|\{)", want, re.I):
    return  # the template describes the value here, it does not show its type
  if a != b and not {a, b} <= {"number", "true/false"}:
    out.append(f"{at or 'top level'} is {b} but the supplied template has {a}")
    return
  if a == "object":
    fixed = [k for k in want if not is_slot(k)]
    gone = [k for k in fixed if k not in got]
    if gone:
      out.append(f"{at or 'top level'} lacks {', '.join(map(str, gone[:10]))}, which the supplied template has")
    for k in fixed:
      if k in got:
        shape(want[k], got[k], f"{at}.{k}" if at else str(k), out)
  elif a == "list" and want and got:
    for i, x in enumerate(got[:200]):
      n = len(out)
      shape(want[0], x, f"{at}[{i}]", out)
      if len(out) > n:
        break


def schema_errors(schema, data):
  try:
    import jsonschema
    cls = jsonschema.validators.validator_for(schema)
    return [f"{'.'.join(map(str, e.absolute_path)) or 'top level'}: {e.message[:200]}"
            for e in sorted(cls(schema).iter_errors(data), key=lambda e: str(list(e.absolute_path)))]
  except ImportError:
    names = {"object": dict, "array": list, "string": str}
    want = schema.get("type")
    if want in names and not isinstance(data, names[want]):
      return [f"top level must be {want}"]
    if isinstance(data, dict):
      out = [f"'{k}' is a required property" for k in schema.get("required", []) if k not in data]
      for k, sub in (schema.get("properties") or {}).items():
        if k in data and isinstance(sub, dict):
          out += [f"{k}: {e}" for e in schema_errors(sub, data[k])]
      return out
    if isinstance(data, list) and isinstance(schema.get("items"), dict):
      return [f"[{i}]: {e}" for i, x in enumerate(data[:50]) for e in schema_errors(schema["items"], x)]
    return []


def heads(path):
  """{sheet: header cells} of a workbook: the first row with at least three texts and no number."""
  import openpyxl
  out = {}
  for ws in openpyxl.load_workbook(path, read_only=True, data_only=True).worksheets:
    out[ws.title] = []
    for row in ws.iter_rows(max_row=15, values_only=True):
      cells = [str(c).strip() for c in row if c not in (None, "")]
      if len(cells) >= 3 and all(isinstance(c, str) for c in row if c not in (None, "")) and max(map(len, cells)) <= 60:
        out[ws.title] = cells
        break
  return out


def book(want, got, out):
  a, b = heads(want), heads(got)
  low = {k.strip().lower(): k for k in b}
  for sheet, cells in a.items():
    if re.search(r"readme|instruction|example|notes?$|legend", sheet, re.I):
      continue
    if sheet.strip().lower() not in low:
      out.append(f"has no sheet '{sheet}', which the supplied template has")
    elif cells and b[low[sheet.strip().lower()]]:
      have = {c.lower() for c in b[low[sheet.strip().lower()]]}
      gone = [c for c in cells if c.lower() not in have]
      if gone:
        out.append(f"sheet '{sheet}' lacks the template's columns {', '.join(gone[:10])}")


def layers(want, got, out):
  import ezdxf
  a, b = ({l.dxf.name.upper() for l in ezdxf.readfile(p).layers} for p in (want, got))
  gone = sorted(a - b - {"0", "DEFPOINTS"})
  if gone:
    out.append(f"lacks the template's layers {', '.join(gone[:14])}")


def supplied(base, output):
  """{plain name: path} for templates and schemas below the task folder, outside the output folder."""
  found = {}
  for top, dirs, files in os.walk(base):
    if os.path.abspath(top).startswith(os.path.abspath(output)) or top[len(base):].count(os.sep) > 6:
      dirs[:] = []
      continue
    inside = re.search(r"template|schema", top[len(base):], re.I)
    for f in files:
      if inside or re.search(r"template|\.schema\.", f, re.I):
        found.setdefault(os.path.join(top, f), re.sub(r"(?i)[_\-. ]?(?:template|schema|blank)(?=\.|$)", "", f).lower())
  return found


def run(output):
  base = os.path.dirname(os.path.abspath(output.rstrip("/")))
  if base in ("/", ""):
    return
  names = {f.lower(): os.path.join(output, f) for f in os.listdir(output) if os.path.isfile(os.path.join(output, f))}
  for path, plain in sorted(supplied(base, output).items()):
    mine = names.get(plain)
    if not mine:
      continue
    out = []
    try:
      if plain.endswith(".json"):
        want, got = json.load(open(path)), json.load(open(mine))
        if re.search(r"schema", os.path.basename(path), re.I) or isinstance(want, dict) and "$schema" in want:
          out = [f"breaks the supplied schema: {e}" for e in schema_errors(want, got)]
        else:
          shape(want, got, "", out)
      elif plain.endswith((".xlsx", ".xlsm")):
        book(path, mine, out)
      elif plain.endswith(".dxf"):
        layers(path, mine, out)
    except Exception as exc:  # an unreadable template or file is not a difference
      print(f"skipped {os.path.basename(path)}: {type(exc).__name__}")
    for line in out[:LIMIT]:
      print(f"SHAPE {os.path.basename(mine)}: {line} ({os.path.relpath(path, base)})")


if __name__ == "__main__":
  for folder in sys.argv[1:]:
    if os.path.isdir(folder):
      run(folder)
