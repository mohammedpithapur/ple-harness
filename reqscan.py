"""reqscan: find requirement candidates in a task's documents with code (no model calls).

  python3 reqscan.py <project_root> <work_dir> [max_candidates]

Writes <work>/candidates.json  [{id, doc, where, clause, text, score}]
       <work>/doc_index.json   [{doc, kind, revision, superseded, why}]
       <work>/superseded.json  [doc names judged superseded] (read by plekit.add_requirement)
A candidate is a line or sentence with an obligation word (shall, must, required,
not exceed, maximum, minimum, at least, no more than, limit) or a comparison with a
number and a unit. Recall first: the model decides each candidate afterwards.
"""
import json
import os
import signal
import threading
import time
import re
import sys

MODAL = re.compile(r"\b(shall|must|required|requires?|is to be|are to be|not (?:to )?exceed|maximum|minimum|"
                   r"at least|no (?:more|less) than|not (?:more|less) than|limit(?:ed)?|in no case|prohibited|"
                   r"permitted|allowable|before|after|prior to|precedes?|depends on|no later than|only once|design(?:ed)? for)\b", re.I)
NUMUNIT = re.compile(r"(?<![\w.])-?\d+(?:[.,]\d+)?\s*(%|percent|mm|cm|m\b|in\b|inch(?:es)?|ft|feet|kv|v\b|volts?|a\b|amps?|"
                     r"kw|mw|kva|hp|psf|psi|ksi|kpa|mpa|kn|kips?|lbs?|plf|klf|mph|m/s|°[cf]|deg|hz|db|years?|hours?|"
                     r"min(?:utes)?|ohm|kg|t\b|tons?|gpm|cfm|l/s|w/m|k·m/w|k-m/w)", re.I)
EXTRA_QUANTITY = re.compile(
    r"(?<![\w.])[+-]?\d+(?:\.\d+)?\s*(bar|Pa|GPa|N|J|kJ|MJ|W|Wh|kWh|MWh|Ω|mA|L|s|h)(?!\w)")
COMPARE = re.compile(r"(≤|≥|<=|>=|\bup to\b|\bor less\b|\bor more\b|\bor greater\b|\bbelow\b|\babove\b)", re.I)
CLAUSE_HEAD = re.compile(r"^\s*((?:\d+(?:\.\d+){1,4}[A-Za-z]?)|(?:[A-Z]\.\s)|(?:\d+-\d+(?:\.\d+)*)|"
                         r"(?:(?:Section|Clause|Article|Table|Part)\s+[\w.\-]+))", re.I)
SUPERSEDED_NAME = re.compile(r"(superseded|obsolete|void|withdrawn|old[_ -]|_old\b|archive)", re.I)
SUPERSEDES_TEXT = re.compile(r"(supersedes?|superseded by|replaces|replaced by|no longer (?:valid|applies|governs)|"
                             r"withdrawn|cancel+ed|void)\s+(?:the\s+)?([^.;\n]{3,80})", re.I)
REV = re.compile(r"\b(?:rev(?:ision)?\.?\s*([A-Z0-9]{1,3})|r(\d{1,2})\b|(?:edition|ed\.)\s*(\d{4}))", re.I)
SKIP_DIRS = {"output", ".git", "node_modules", "__pycache__", "tmp"}
TEXT_EXT = (".md", ".txt", ".csv", ".tsv", ".json", ".yaml", ".yml")
# US regulation paragraphs: (a) ... (1) ... (i) ... (A); section number from the title, e.g. 1926.451
PARA = re.compile(r"(?:^|(?<=[.:;]\s)|(?<=^\s))\(([a-z]{1,2}|\d{1,2}|[ivx]{1,5}|[A-Z])\)(?=\s)(?!\s+(?:and|or|through|of this)\b)")
SECTION = re.compile(r"(?:§\s*|\bCFR\s+|\bPart\s+)?\b(\d{2,4}\.\d{1,4}[a-z]?)\b")
ROMAN = re.compile(r"^[ivx]{1,5}$")


def para_path(path, token):
  """Update a [letter, digit, roman, upper] paragraph path with one (x) marker."""
  if token.isdigit():
    return path[:1] + [token]
  if ROMAN.match(token) and len(path) >= 2:
    return path[:2] + [token]
  if token.isupper():
    return path[:3] + [token]
  return [token]


def lines_of(path):
  """(where, text) pairs for one document; empty when unreadable."""
  ext = os.path.splitext(path)[1].lower()
  try:
    if ext == ".pdf":
      try:
        import pdfplumber
        with pdfplumber.open(path) as pdf:
          for i, page in enumerate(pdf.pages[:400], start=1):
            for l in (page.extract_text() or "").splitlines():
              yield f"p{i}", l
            for t in page.extract_tables() or []:
              for row in t:
                cells = [str(c).strip() for c in row if c]
                if cells:
                  yield f"p{i} table", " | ".join(cells)
      except ImportError:
        import subprocess
        out = subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True, text=True, timeout=120).stdout
        for i, page in enumerate(out.split("\f"), start=1):
          for l in page.splitlines():
            yield f"p{i}", l
    elif ext == ".docx":
      import docx
      d = docx.Document(path)
      for i, p in enumerate(d.paragraphs, start=1):
        yield f"para{i}", p.text
      for ti, t in enumerate(d.tables, start=1):
        for row in t.rows:
          yield f"table{ti}", " | ".join(c.text.strip() for c in row.cells if c.text.strip())
    elif ext in (".xlsx", ".xlsm"):
      import openpyxl
      wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
      for ws in wb.worksheets:
        for n, row in enumerate(ws.iter_rows(values_only=True), start=1):
          cells = [str(c).strip() for c in row if c not in (None, "")]
          if cells:
            yield f"{ws.title}!row{n}", " | ".join(cells)
          if n > 3000:
            break
    elif ext == ".dxf":
      import ezdxf
      doc = ezdxf.readfile(path)
      for e in doc.modelspace().query("TEXT MTEXT"):
        txt = e.plain_text() if e.dxftype() == "MTEXT" else e.dxf.text
        yield f"{e.dxftype()} layer {e.dxf.layer}", txt
    elif ext in TEXT_EXT:
      with open(path, encoding="utf-8", errors="replace") as fh:
        for n, l in enumerate(fh, start=1):
          yield f"line{n}", l.rstrip("\n")
  except Exception as exc:  # unreadable file: say so once
    yield "error", f"[unreadable: {type(exc).__name__}]"


BREAK = re.compile(r"^\s*(#|\||[-*•]\s|\(\w{1,4}\)\s|(?:\d+(?:\.\d+){1,4}|[A-Z]\.|\d+-\d+(?:\.\d+)*)\s)")
SENTENCE_END = re.compile(r"(?<=[.;])\s+(?=\(\w{1,4}\)\s|[A-Z])")


def units_of(path):
  """(where, sentence) pairs: hard-wrapped lines joined into paragraphs, then split into sentences, so
  'shall be at least' and the '18 inches' on the next line are one candidate (frame, 1926.451)."""
  ext = os.path.splitext(path)[1].lower()
  if ext not in (".pdf", ".md", ".txt"):
    yield from lines_of(path)
    return
  buf, at = [], None

  def flush():
    text = " ".join(buf).strip()
    if text:
      for sent in SENTENCE_END.split(text):
        if sent.strip():
          yield at, sent.strip()

  for where, line in lines_of(path):
    t = str(line).strip()
    if not t or "table" in where or t.startswith("|") or BREAK.match(t) \
       or (buf and re.search(r"[.;:!?]$", buf[-1])):
      yield from flush()
      buf, at = [], None
      if not t:
        continue
      if "table" in where or t.startswith("|"):
        yield where, t
        continue
    if at is None:
      at = where
    buf.append(t)
    if t.startswith("#") or len(" ".join(buf)) > 1500:  # a markdown heading never runs on
      yield from flush()
      buf, at = [], None
  yield from flush()


def csv_rows(path):
  """Candidates from a parameter table that names its clause per row (parameter,value,unit,clause)."""
  import csv
  try:
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
      rows = list(csv.reader(fh))
  except OSError:
    return []
  if len(rows) < 2:
    return []
  head = [h.strip().lower() for h in rows[0]]
  ci = next((i for i, h in enumerate(head) if h in ("clause", "section", "clause_ref", "reference", "ref")), None)
  if ci is None:
    return []
  out = []
  for n, r in enumerate(rows[1:], start=2):
    if ci < len(r) and r[ci].strip():
      text = ", ".join(f"{h} = {v}" for h, v in zip(rows[0], r) if v.strip() and h.strip().lower() != head[ci])
      out.append((f"row{n}", r[ci].strip(), text))
  return out


# a symbol defined with a value ('Kzt = 1.0', 'Ke = 1.00', 'Cd = 4.0'): design factors are stated this way, not with 'shall'
DEFINES = re.compile(r"(?<![\w.])[A-Za-z][A-Za-z0-9_,]{0,5}\s*(?:=|is taken as|shall be taken as|shall be)\s*-?\d+(?:\.\d+)?\b")


def score_of(text):
  s = 0
  if DEFINES.search(text):
    s += 3
  if MODAL.search(text):
    s += 2
  if NUMUNIT.search(text):
    s += 2
  if COMPARE.search(text):
    s += 1
  return s


# Cheap formats first, so a time-limited scan covers specs and notes before large PDFs and drawings.
class _Out(Exception):
  """The time budget ran out in the middle of a document."""


BUDGET_MAX_PDF = 15_000_000  # bytes; larger PDFs are left to the unbudgeted background scan
COST = {".md": 0, ".txt": 0, ".csv": 0, ".docx": 1, ".xlsx": 2, ".xlsm": 2, ".pdf": 3, ".dxf": 4}


def scan(root, max_candidates=600, budget=None, inventory=False, exclude=()):
  """budget: seconds; when spent, stop opening new documents and rank what was found
  (sub10a: on task folders with 60+ documents a 300 s scan returned nothing at all)."""
  docs, cands, skipped = [], [], 0
  start = time.monotonic()
  todo = []
  for base, dirs, files in os.walk(root):
    dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
    for f in sorted(files):
      ext = os.path.splitext(f)[1].lower()
      if ext in (".pdf", ".docx", ".xlsx", ".xlsm", ".dxf") + TEXT_EXT:
        path = os.path.join(base, f)
        if inventory and (os.path.islink(path) or os.path.realpath(path) in exclude or not os.path.isfile(path)):
          continue
        try:
          size = os.path.getsize(path)
        except OSError:
          size = 0
        todo.append((COST.get(ext, 1), size, path, f, ext))
  timed = bool(budget) and threading.current_thread() is threading.main_thread()
  if timed:  # thinsmoke heat: one slow document ran past `timeout 300`, the scan was killed and wrote nothing
    def _stop(*_):
      raise _Out()
    signal.signal(signal.SIGALRM, _stop)
    signal.alarm(max(1, int(budget) + 1))
  for _, _, path, f, ext in sorted(todo):
    try:
      if budget and time.monotonic() - start > budget:
        skipped += 1
        continue
      if budget and ext == ".pdf" and os.path.getsize(path) > BUDGET_MAX_PDF:
        skipped += 1  # one drawing set can eat the whole quick-scan budget; the background scan reads it
        continue
      rel = os.path.relpath(path, root)
      clause, head_text, superseded, why, rev = "", [], bool(SUPERSEDED_NAME.search(f)), [], None
      section, paras = "", []
      replacements = []
      unreadable = False
      if superseded:
        why.append("file name")
      m = REV.search(f)
      if m:
        rev = next(g for g in m.groups() if g)
      for where, cl, text in (csv_rows(path) if ext == ".csv" else []):
        cands.append({"doc": rel, "where": where, "clause": cl, "text": text[:400], "score": 4})
      for where, text in units_of(path):
        t = " ".join(str(text).split())
        if not t:
          continue
        if inventory:
          unreadable |= where == "error"
          replacement = re.fullmatch(
              r"(?i)(?:this (?:document|revision) )?(?:supersedes|replaces) rev(?:ision)?[ ._-]*([a-z0-9]{1,8})(?: in full)?[.]?", t)
          if replacement:
            replacements.append(replacement[1].casefold())
        if len(head_text) < 60:
          head_text.append(t)
        if not section and len(head_text) <= 3:
          sm = SECTION.search(t)
          section = sm.group(1) if sm and t.lstrip().startswith("#") or (sm and len(head_text) == 1) else ""
        h = CLAUSE_HEAD.match(t)
        if h:
          clause = h.group(1).strip().rstrip(".")
          paras = []
        marks = [m.group(1) for m in PARA.finditer(t)]
        for mk in marks:
          paras = para_path(paras, mk)
        if marks:
          clause = (section or "") + "".join(f"({p})" for p in paras)
        for sm in SUPERSEDES_TEXT.finditer(t):
          why.append(f"{sm.group(1)} {sm.group(2).strip()}")
        sc = score_of(t)
        if sc >= 3 or (sc >= 2 and MODAL.search(t)) or (inventory and
            (EXTRA_QUANTITY.search(t) or NUMUNIT.search(t) or re.search(r"\b[A-Za-z]\w*\s*=\s*[-+.\d]|[≤≥]|[<>]=", t))):
          cands.append({"doc": rel, "where": where, "clause": clause, "text": t[:400], "score": sc})
      head = " ".join(head_text)
      if re.search(r"\bsuperseded\b|\bvoid\b|\bwithdrawn\b|\bnot for (?:use|construction)\b", head, re.I) \
         and not re.search(r"\bsupersedes\b", head, re.I):
        superseded = True
        why.append("marked superseded in its first lines")
      if not rev:
        m = REV.search(head)
        rev = next((g for g in m.groups() if g), None) if m else None
      docs.append({"doc": rel, "kind": ext.lstrip("."), "revision": rev, "superseded": superseded, "why": why[:5]})
      if inventory:
        docs[-1]["replaces_revs"] = replacements
        skipped += int(unreadable)
    except _Out:
      skipped += 1  # budget ran out inside this document: keep what it gave so far
  if timed:
    signal.alarm(0)
  # de-duplicate, rank, cap (keep document order within the cap)
  seen, uniq = set(), []
  for c in cands:
    key = (c["doc"], c["text"].lower())
    if key not in seen:
      seen.add(key)
      uniq.append(c)
  keep = sorted(sorted(range(len(uniq)), key=lambda i: -uniq[i]["score"])[:max_candidates])
  out = []
  for n, i in enumerate(keep, start=1):
    out.append({"id": f"C{n:04d}", **uniq[i]})
  for d in docs:
    d["candidates"] = sum(1 for c in out if c["doc"] == d["doc"])
  return out, docs, len(uniq), skipped


def main(root, work, max_candidates=600, budget=0):
  os.makedirs(work, exist_ok=True)
  cands, docs, total, skipped = scan(root, int(max_candidates), float(budget) or None)
  json.dump(cands, open(os.path.join(work, "candidates.json"), "w"), indent=0)
  json.dump(docs, open(os.path.join(work, "doc_index.json"), "w"), indent=1)
  sup = [os.path.basename(d["doc"]) for d in docs if d["superseded"]]
  sup += [os.path.splitext(s)[0] for s in sup]
  json.dump(sorted(set(sup)), open(os.path.join(work, "superseded.json"), "w"))
  print(f"REQSCAN {len(cands)} candidates kept of {total} found in {len(docs)} documents; "
        f"{sum(d['superseded'] for d in docs)} flagged superseded"
        + (f"; time budget spent, {skipped} documents not scanned" if skipped else ""))


if __name__ == "__main__":
  if len(sys.argv) < 3:
    sys.exit(__doc__)
  main(*sys.argv[1:])
