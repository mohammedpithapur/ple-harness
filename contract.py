"""Contract compiler: reads the task instruction with code (no model) and returns
the deliverables it names, in the same list shape the recon brief's JSON uses:

  [{"path": "output/submission.zip", "includes": [...]},
   {"path": "<member>", "in": "output/submission.zip",
    "columns": [...] | "sheets": {"<sheet>": [...]}, "min_words": n}]

It favours recall for file names (a skeleton for a file the task never asked
for is harmless; a missing one is fatal) and only records columns and sheets
when the text states them unambiguously.
"""
from __future__ import annotations

import re
from typing import Any

EXTS = "csv|xlsx|xlsm|md|dxf|ifc|pdf|py|json|docx|txt|png|svg|geojson|yaml|yml"
FILE = re.compile(rf"`((?:output/)?[A-Za-z0-9][A-Za-z0-9_.\-]*\.(?:{EXTS}))`")
IDENT = r"[A-Za-z_][A-Za-z0-9_ ()/%.\-]*?"
START = re.compile(r"(?im)^\s*(?:#+|\*\*)?.{0,40}\b(deliver|submission require|submittal|expected output|what you must|what to deliver|where to put|output format|deliverable)")
STOP = re.compile(r"(?im)^\s*#+\s*.*\b(how .{0,30}(graded|judged|scored|checked)|what is graded|verifier access|grading|scoring)\b")
ARCHIVE = re.compile(r"`?((?:/[\w.\-]+)*/?output/[\w.\-]+\.zip)`?")
ROOT = re.compile(r"(?i)working in `(/[^`]+)`")
NOT_OURS = re.compile(r"(?i)\b(template|superseded|issued|provided|given|data room|input|read |under `?project)")


def _window(text: str) -> str:
  """The part of the instruction that describes deliverables."""
  m = START.search(text)
  if not m:
    return text
  rest = text[m.start():]
  stop = STOP.search(rest, 1)
  # the benchmark part (register, zip) often follows the grading notes
  tail = ""
  part2 = re.search(r"(?im)^#+\s*part 2\b.*$", text)
  if part2 and part2.start() > m.start() + (stop.start() if stop else len(rest)):
    s2 = STOP.search(text, part2.end())
    tail = "\n" + text[part2.start(): s2.start() if s2 else len(text)]
  return rest[: stop.start() if stop else len(rest)] + tail


def _columns_from(chunk: str) -> list[str]:
  """Column names stated as a fenced comma list, or as a backticked list."""
  fence = re.search(r"```[a-z]*\n(.*?)```", chunk, re.S)
  if fence:
    body = " ".join(fence.group(1).split())
    parts = [p.strip() for p in body.split(",")]
    if len(parts) >= 2 and all(re.fullmatch(r"[A-Za-z_][\w\- ()/%.]{0,60}", p) for p in parts if p):
      return [p for p in parts if p]
  # a bracket after a column lists its allowed values, not more columns: `route` (`SEWER`, `HAUL` or `NONE`)
  bare = re.sub(r"(?<=`)(\s+)\([^()]*\)", r"\1", chunk)
  ticks = re.findall(r"`([A-Za-z_][\w\-]{0,60})`", bare)
  if len(ticks) < 3:
    ticks = re.findall(r"`([A-Za-z_][\w\-]{0,60})`", chunk)
  if len(ticks) >= 3 and re.search(r"(?i)column|header|\|", chunk):
    return ticks
  inline = re.search(r"(?i)columns?\s*`([^`]{3,400})`", chunk)
  if inline and "," in inline.group(1):
    return [p.strip() for p in inline.group(1).split(",") if p.strip()]
  return []


SAVED = re.compile(r"(?i)\b(?:sav|writ|deliver|creat|produc|put|plac|export|output)\w*\b[^\n]{0,160}?[\s`'\"(]((?:/[\w.\-]+)+\.(?:docx|pdf|xlsx|md|pptx|csv|dxf|txt))\b")


def saved_paths(text: str) -> list[str]:
  """File paths the task tells the engineer to save, in order: absolute ones, else plain "output/model.ifc" ones."""
  found = list(dict.fromkeys(m.group(1) for m in SAVED.finditer(text or "")))
  return found or list(dict.fromkeys(re.findall(r"(?<![\w/.\-])(output/[\w\-]+\.[a-z]{2,5})\b", text or "")))


def _column_sentence(after: str) -> str:
  """The part of a sheet's description that lists its columns: without the brackets that explain a column or list its
  allowed values, and up to the end of the sentence (Dec 23: `none`, `slope`, `openpyxl` were read as columns)."""
  part = re.split(r"\n\s*\n|\*\*[A-Za-z]", after, maxsplit=1)[0]
  part = re.sub(r"\([^()]*\)", "", part)
  stop = re.search(r"`\s*(?:\.(?=\s|$)|for\s+`)", part)
  return part[: stop.start() + 1] if stop else part


def compile_contract(text: str) -> list[dict[str, Any]]:
  win = _window(text or "")
  names: list[str] = []
  for m in FILE.finditer(win):
    n = m.group(1)
    if n not in names:
      names.append(n)
  # drop files the instruction clearly describes as inputs it gives
  outs = []
  for n in names:
    if not re.search(rf"`{re.escape(n)}`", re.sub(rf"(?i)\bread `{re.escape(n)}`", "", win)):
      continue  # only ever named as a file to read ("read `task.md` there first")
    lines = [l for l in win.splitlines() if f"`{n}`" in l]
    if lines and all(NOT_OURS.search(l) and not re.search(r"(?i)\b(write|deliver|produce|submit|contain|named|^\s*[|#*\d])", l) for l in lines):
      continue
    outs.append(n)
  archive = None
  found = [m.group(1) for m in ARCHIVE.finditer(text or "")]
  # the absolute path when the instruction gives one, else relative to the task root
  archive = next((a for a in found if a.startswith("/")), found[0] if found else None)
  root = ROOT.search(text or "")
  if archive and not archive.startswith("/") and root:
    archive = root.group(1).rstrip("/") + "/" + archive
  items: list[dict[str, Any]] = []
  positions = {n: win.find(f"`{n}`") for n in outs}
  order = sorted(outs, key=lambda n: positions[n])
  for i, n in enumerate(order):
    start = positions[n]
    nxt = [positions[o] for o in order[i + 1:] if positions[o] > start]
    end = min(nxt) if nxt else len(win)
    chunk = win[start:end]
    line = win[win.rfind("\n", 0, start) + 1: win.find("\n", start) if win.find("\n", start) > 0 else len(win)]
    item: dict[str, Any] = {"path": n, "source": "contract", "describe": len(chunk)}
    if n.startswith("output/") and root:
      item["path"] = root.group(1).rstrip("/") + "/" + n
    if archive and not n.startswith("output/"):
      item["in"] = archive
    ext = n.rsplit(".", 1)[-1].lower()
    if ext in ("xlsx", "xlsm"):
      sheets = {}
      for sm in re.finditer(r"(?i)sheet\s*`([^`]{1,40})`", chunk):
        after = chunk[sm.end(): sm.end() + 900]
        nxt_sheet = re.search(r"(?i)sheet\s*`", after)
        cols = _columns_from(after[: nxt_sheet.start() if nxt_sheet else len(after)])
        sheets.setdefault(sm.group(1), cols)
      # '**Items** — one row per item: `item_id`, `type`, ...' (bold sheet name, then columns)
      for bm in re.finditer(r"(?m)^\*\*([A-Za-z][\w \-]{0,30})\*\*\s*[—–:-]", chunk):
        after = chunk[bm.end(): bm.end() + 1500]
        cols = re.findall(r"`([a-z][a-z0-9_]{1,40})`", _column_sentence(after))
        if len(cols) >= 2:
          sheets.setdefault(bm.group(1).strip(), list(dict.fromkeys(cols)))
      # '* `DeckZones`: one row per zone — `zone_id, deck_code, ...`' (bulleted sheet, one
      # backticked column list that may wrap across lines)
      bullets = list(re.finditer(r"(?m)^\s*[*-]\s*`([A-Za-z][\w]{0,30})`\s*:", chunk))
      for i, bm in enumerate(bullets):
        end_b = bullets[i + 1].start() if i + 1 < len(bullets) else min(len(chunk), bm.end() + 1500)
        part = chunk[bm.end(): end_b]
        for grp in re.findall(r"`([^`]{3,600})`", part, re.S):
          cols = [" ".join(c.split()) for c in grp.split(",")]
          if len(cols) >= 2 and all(re.fullmatch(r"[A-Za-z_][\w]{0,60}", c) for c in cols):
            sheets.setdefault(bm.group(1), cols)
            break
      if sheets:
        item["sheets"] = sheets
    elif ext == "csv":
      row = line if line.lstrip().startswith("|") else ""
      cols = _columns_from(row) if row else _columns_from(chunk[:1500])
      if cols:
        item["columns"] = cols
    elif ext == "md":
      w = re.search(r"(?i)at least\s*\**\s*(\d{2,5})\s*\**\s*words", chunk)
      if w:
        item["min_words"] = int(w.group(1))
    items.append(item)
  if archive and items:
    inside = [d["path"] for d in items if d.get("in")]
    if inside:
      items.insert(0, {"path": archive, "includes": inside, "source": "contract"})
  return items


def merge(contract: list[dict[str, Any]], recon: list[dict[str, Any]]) -> list[dict[str, Any]]:
  """Recon's entries win where both name a file (the model read the details);
  contract entries fill in what recon missed, and archive members are united."""
  def key(d):
    return d.get("path", "").rstrip("/").rsplit("/", 1)[-1]

  def family(name):
    stem, _, ext = name.rpartition(".")
    return (stem.rsplit("_", 1)[0] if "_" in stem else None, ext.lower())

  # a contract name like CT_SCHEDULE_P.dxf that recon instantiated per item
  # (CT_SCHEDULE_CUP.dxf, CT_SCHEDULE_LAB.dxf): the contract name was a pattern
  recon_names = {key(d) for d in recon}
  dropped = {key(d) for d in contract
             if d.get("in") and key(d) not in recon_names
             and any(family(key(d)) == family(r) and family(r)[0] for r in recon_names)}
  contract = [{**d, "includes": [n for n in d["includes"] if n not in dropped]} if d.get("includes") else d
              for d in contract if key(d) not in dropped]
  by = {key(d): dict(d) for d in contract}
  for d in recon:
    k = key(d)
    base = by.get(k, {})
    merged = {**base, **{x: v for x, v in d.items() if v}}
    if base.get("path") and re.search(r"(^|/)\.{3,}(/|$)|[<>{}]", str(d.get("path", ""))):
      merged["path"] = base["path"]  # recon wrote a placeholder path; keep the real one
    if base.get("includes") or d.get("includes"):
      merged["includes"] = list(dict.fromkeys((base.get("includes") or []) + (d.get("includes") or [])))
    if base.get("sheets") and d.get("sheets"):
      merged["sheets"] = {**base["sheets"], **d["sheets"]}
    by[k] = merged
  return list(by.values())
