"""Puts the citations of a delivered requirement register into the form a reader can look up.

One document and one clause per row. The requirement text, the value and the design are never changed.
Dec 23 analysis: the same frame registers matched 22 -> 52 % and 25 -> 57 % of the indexed requirements after only
the citation form changed (`451(a)(1)`, two documents in one cell, a project clause filed against a standard).
Usage: citefix.py <output dir> [...]; prints one line per changed file.
"""
import csv
import io
import os
import re
import sys
import zipfile

PARA = r"(?:\([0-9A-Za-z]{1,5}\))+"
CODE = re.compile(r"\b(\d{3,4}\.\d{1,4})(" + PARA + ")")  # 1926.451(a)(1)
SPLIT = re.compile(r"\s*;\s*|\s+/\s+|\s+&\s+|\s+\+\s+")
DOC_COLS = ("document", "source_document", "source_doc", "doc")
CLAUSE_COLS = ("clause", "source_clause", "section", "clause_id", "clause/section")
PATH = re.compile(r"^(?:[\w\-.]+/)+(?=[\w\-. ]+$)")
EXT = re.compile(r"\.(?:pdf|docx?|xlsx?|csv|txt|md|dxf|json|ya?ml)$", re.I)


def is_doc(s):
  """A document name has letters and a number, and is not a sentence."""
  return bool(re.search(r"[A-Za-z]", s) and re.search(r"\d", s)) and len(s) <= 90


def one(doc, clause):
  """A single citation: the paragraph moved from the document cell to the clause cell, abbreviations completed."""
  doc = EXT.sub("", PATH.sub("", doc.strip())) if "://" not in doc else doc.strip()
  m = CODE.search(doc)
  if m:
    doc = (doc[:m.start()] + m.group(1) + doc[m.end():]).strip(" ,")
    clause = m.group(1) + m.group(2)
  tail = re.search(r"\b(\d{3,4})\.(\d{1,4})$", doc)
  short = re.match(r"^(\d{1,4})(" + PARA + r".*)$", clause)
  if tail and short and short.group(1) == tail.group(2):
    clause = tail.group(1) + "." + clause
  return doc, clause


def cite(doc, clause):
  """[(document, clause)] for one register row."""
  doc, clause = str(doc or "").strip(), str(clause or "").strip()
  docs = [d for d in SPLIT.split(doc) if d]
  if len(docs) < 2 or not all(is_doc(d) for d in docs):
    docs = [doc]
  parts = [c for c in re.split(r"\s*;\s*|\s+/\s+", clause) if c]
  if len(docs) == len(parts) > 1:
    pairs = list(zip(docs, parts))
  elif len(docs) == 1 and len(parts) > 1 and all(re.search(r"\d", c) and len(c) <= 40 for c in parts):
    pairs = [(doc, c) for c in parts]
  else:
    pairs = [(d, clause) for d in docs]
  out = []
  for d, c in pairs:
    p = one(d, c)
    if p not in out:
      out.append(p)
  return out


def columns(header):
  low = [str(h or "").strip().lower() for h in header]
  d = next((low.index(c) for c in DOC_COLS if c in low), None)
  c = next((low.index(c) for c in CLAUSE_COLS if c in low), None)
  return (d, c, low) if d is not None and c is not None and any("requirement" in h for h in low) else None


def realign(row, header):
  """A hand-written row with an unquoted comma has more cells than the header: join the pieces again. A piece that
  starts with a space continues the cell before it."""
  extra = len(row) - len(header)
  if extra <= 0:
    return row
  if not any(str(x or "").strip() for x in row[len(header):]):
    return row[:len(header)]
  out = [row[0]]
  for x in row[1:]:
    if extra and x.startswith(" "):
      out[-1] += "," + x
      extra -= 1
    else:
      out.append(x)
  return out if not extra else row


def vague(rows):
  """Row ids whose clause cell holds no number although a document is cited."""
  cols = columns(rows[0]) if rows else None
  if not cols:
    return [], 0
  d, c, low = cols
  body = [r for r in rows[1:] if len(r) > max(d, c) and str(r[d] or "").strip()]
  return [str(r[0])[:24] for r in body if not re.search(r"\d", str(r[c] or ""))], len(body)


def fix_rows(rows):
  """(new rows, number of source rows changed). rows[0] is the header."""
  cols = columns(rows[0]) if rows else None
  if not cols:
    return rows, 0
  d, c, low = cols
  ids = next((i for i, h in enumerate(low) if h in ("id", "req_id", "requirement_id")), None)
  used = {str(r[ids]).strip().casefold() for r in rows[1:] if ids is not None and len(r) > ids}
  out, changed = [rows[0]], 0
  for r in rows[1:]:
    r0, r = r, realign(list(r), rows[0]) if all(isinstance(x, str) for x in r) else list(r)
    changed += r != list(r0)
    if len(r) <= max(d, c) or not str(r[d] or "").strip():
      out.append(r)
      continue
    pairs = cite(r[d], r[c])
    changed += r == list(r0) and pairs != [(str(r[d] or "").strip(), str(r[c] or "").strip())]
    for n, (doc, clause) in enumerate(pairs):
      new = list(r)
      new[d], new[c] = doc, clause
      if n and ids is not None and ids < len(new) and new[ids] not in (None, ""):
        stem = f"{new[ids]}{chr(97 + min(n, 25))}"
        candidate, attempt = stem, 1
        while candidate.strip().casefold() in used:
          attempt += 1
          candidate = f"{stem}{attempt}"
        used.add(candidate.strip().casefold())
        new[ids] = candidate
      out.append(new)
  return out, changed


def fix_bytes(name, data):
  """The corrected file, or None when nothing changes."""
  low = name.lower()
  if low.endswith(".csv"):
    bom = data.startswith(b"\xef\xbb\xbf")
    rows, n = fix_rows(list(csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""))))
    if not n:
      return None
    buf = io.StringIO(newline="")
    csv.writer(buf, lineterminator="\n").writerows(rows)
    return (b"\xef\xbb\xbf" if bom else b"") + buf.getvalue().encode("utf-8")
  if low.endswith(".xlsx"):
    import openpyxl
    book, total = openpyxl.load_workbook(io.BytesIO(data)), 0
    for ws in book.worksheets:
      if "register" not in (os.path.basename(low) + ws.title.lower()) or ws.max_row > 5000:
        continue
      rows, n = fix_rows([[cell.value for cell in row] for row in ws.iter_rows()])
      # Reassigning cells would shift formula inputs, styles and cross-sheet references.
      # Leave structural changes to the author. In-place citation fixes remain safe.
      if len(rows) != ws.max_row:
        continue
      total += n
      if n:
        for i, row in enumerate(rows, 1):
          for j, v in enumerate(row, 1):
            if ws.cell(i, j).value != v:
              ws.cell(i, j).value = v
    if not total:
      return None
    buf = io.BytesIO()
    book.save(buf)
    return buf.getvalue()
  return None


def report(name, data):
  """Prints the rows whose clause has no number, when they are more than a few."""
  try:
    if name.lower().endswith(".csv"):
      tables = [list(csv.reader(io.StringIO(data.decode("utf-8-sig"), newline="")))]
    else:
      import openpyxl
      tables = [[list(r) for r in ws.values] for ws in openpyxl.load_workbook(io.BytesIO(data), data_only=True).worksheets
                if "register" in (os.path.basename(name) + ws.title).lower()]
    for rows in tables:
      ids, total = vague(rows)
      if len(ids) >= 3 and len(ids) >= 0.15 * total:
        print(f"noclause: {os.path.basename(name)}: {len(ids)} of {total} rows ({', '.join(ids[:12])})")
  except Exception:
    pass


def wanted(name):
  base = os.path.basename(name).lower()
  return ("register" in base and base.endswith((".csv", ".xlsx"))) or base.endswith(".xlsx")


def run(root):
  for name in sorted(os.listdir(root)):
    path = os.path.join(root, name)
    if not os.path.isfile(path) or os.path.getsize(path) > 30_000_000:
      continue
    try:
      if name.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as z:
          members = [(i, z.read(i)) for i in z.infolist()]
        new = {i.filename: fix_bytes(i.filename, b) for i, b in members if wanted(i.filename)}
        for i, b in members:
          if wanted(i.filename):
            report(i.filename, new.get(i.filename) or b)
        if any(new.values()):
          with zipfile.ZipFile(path + ".tmp", "w", zipfile.ZIP_DEFLATED) as z:
            for i, b in members:
              z.writestr(i, new.get(i.filename) or b)
          os.replace(path + ".tmp", path)
          print("citations:", name, [k for k, v in new.items() if v])
      elif wanted(name):
        with open(path, "rb") as f:
          data = f.read()
        new = fix_bytes(name, data)
        report(name, new or data)
        if new:
          with open(path + ".tmp", "wb") as f:
            f.write(new)
          os.replace(path + ".tmp", path)
          print("citations:", name)
    except Exception as exc:  # a register that cannot be read stays as it was delivered
      print("citations: skipped", name, type(exc).__name__)
      if os.path.exists(path + ".tmp"):
        os.remove(path + ".tmp")


if __name__ == "__main__":
  for folder in sys.argv[1:]:
    if os.path.isdir(folder):
      run(folder)
