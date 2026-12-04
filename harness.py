# Copyright 2026. Licensed under the Apache License, Version 2.0.
# Built on google-research/ple sample_submissions/custom-openai (Apache-2.0).
"""Verify-gated engineering pipeline.

Each task runs through phases, each in its own model context with its own
time budget:

  1. recon     read-only: governing documents, superseded revisions, conflicts,
               deliverables (exact paths and formats), and a numbered register
               of hard and soft constraints
  2. build     writes the deliverables, computing every number in code
  3. verify    an independent read-only checker that recomputes key numbers
               and keeps an executable check script ({work}/checks.py) with
               one test per hard constraint and deliverable
  4. fix       repairs the defects the verifier found; 3 and 4 repeat
  5. optimise  only once the work passes: improve the design objective without
               breaking a hard constraint; the deliverables are snapshotted
               first and restored if the optimised design fails verification
  6. gate      a deterministic file check plus a rerun of checks.py, so a
               late change cannot silently break a hard constraint
  7. final     the final message, which some graders read

Nothing here depends on a particular task: the phases are generic engineering
practice. The scoring rule this targets: an item scores 0.4 p + 0.6 G O', so a
single broken hard constraint (G = 0) costs most of the score.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shlex
import time
from typing import Any

import serve
import taskbridge

DEFAULT_BUDGET_SEC = 6 * 3600
# fractions of the whole task time at which each phase must end, counted from
# the start (the work stops earlier whenever the model finishes sooner)
RESUME_GRACE_SEC = 300
RESUME_TRIES = int(os.environ.get("RESUME_TRIES", "1"))  # re-entries when a phase stops early
RECON_END = float(os.environ.get("RECON_END", "0.15"))
BUILD_END = float(os.environ.get("BUILD_END", "0.55"))
# a verify or fix round needs at least this many seconds to be worth starting
MIN_ROUND_SEC = int(os.environ.get("MIN_ROUND_SEC", "600"))
MAX_ROUNDS = int(os.environ.get("MAX_ROUNDS", "3"))
OPTIMISE = os.environ.get("OPTIMISE", "1") == "1"
# kept back at the end for the final message
FINAL_SEC = 240
WORK = os.environ.get("PLE_WORK", "/tmp/ple_work")  # scratch space in the task container
CHECKS_SEC = 300  # time limit for one run of checks.py

COMMON = """You are a senior licensed engineer (structural, civil, electrical and mechanical) working in a Linux \
container with no internet access. bash starts in {workdir}. You have about {minutes} minutes for this step; the time \
left is shown after tool results.{mcp}

Engineering standards you hold yourself to:
- Project folders are inherited and messy: they contain superseded revisions, drafts, conflicting drawings and emails \
that change the brief. Establish which document governs each requirement (latest issued revision, latest client \
instruction, the approval document over a sketch) and say why.
- Every number comes from a calculation you ran in code (python3), with units carried and checked. Never estimate by \
eye what you can compute.
- Hard constraints (safety, code compliance, physical feasibility, capacity, clearances, required format and paths) \
come first. A design that breaks one is worthless, however cheap.
- Cite the governing code clause, standard, drawing or document for each design decision. Standards, design \
criteria, specifications and calculation templates shipped in the project folder take precedence over what you \
remember; use them first.
- A script the grader executes scores zero if it crashes, so run the final version exactly as the grader will, \
in a fresh directory, after every change. For IFC with ifcopenshell, create entities with \
file.create_entity("IfcWall", ...) or file.createIfcWall(...) (not file.createEntity); enumeration values are \
plain strings without dots (UnitType="LENGTHUNIT", Name="METRE", Prefix="MILLI"); validate the result.
- If the task gives a starter file, template or required schema (a stub script, a form, a JSON layout), keep its \
interface exactly: the same file name, function names and signatures, field names and output format.
- Keep a running notes file, {work}/notes.md: append each fact you establish (a dimension and its source, a \
library that exists or not, a tool you built, a decision) as you go. Read it first at the start of every step and \
never repeat work it records; a step can be cut off at any moment, and the notes are what survives.
- Keep scratch work in {work}, not in the project's deliverable folders, unless the task asks for calculations to be \
delivered.
- Graders often read only the deliverable files, never your messages: a result counts only if it is in a file at the \
exact path the task names. If the task names the same deliverable at more than one path, write it at every one.
- You read text only. Get the content of drawings and binary files with code: pdftotext or pdfplumber for PDFs (with \
-layout for tables and title blocks), openpyxl/pandas for spreadsheets, python-docx, ezdxf for DXF, ifcopenshell or a \
text parse of the STEP file for IFC. Never guess a dimension, callout or note you have not read.
- Drawings that exist only as images (PNG): first look for the same facts in readable files (schedules, spreadsheets, \
IFC/DXF models, PDFs with text, the task text). Then use {work}/drawkit.py, a tested reader that needs only the \
Python standard library: `python3 {work}/drawkit.py info|colors|shapes|lines|ascii|pixel FILE.png` (--help for \
options). Generated drawings use one colour per layer (`colors --merge 40` folds anti-aliased shades), so `shapes --color HEX` and \
`lines --color HEX` turn a sheet into coordinates in pixels; `ascii --box x0 y0 x1 y1` shows a region; `info` \
also prints text embedded in the file. Convert pixels to real units with the scale bar or a known dimension, and \
check the conversion against a second known dimension. Do not write your own image decoder.
- The container has no internet and you cannot install packages: first check which tools and python3 libraries exist \
(python3 -c "import x"), then work with those.
- When the task gives its own tools (documents, spreadsheets, email, CAD, trackers), use them for what lives in those \
systems: a reply, a work package or a model the task asks for must be made there, not only described in a file."""

RECON = COMMON + """

THIS STEP: RECONNAISSANCE. Do not create or change any project file (you may write notes in {work}). Read the task, \
then survey every file: list the folder tree, open documents, spreadsheets, emails and drawings (use python3 \
libraries or the task's own tools for binary formats). Measure only what the plan needs (sheet roles, scale, \
overall dimensions, which file holds which fact); detailed take-offs belong to the build step. Stop surveying by \
about two thirds of your time: the brief \
is the only thing the next step receives, so a survey without a brief is lost. Tools you build (a file reader, a \
drawing decoder) stay in {work} for the next step: name them in the brief. Then reply, without calling a tool, with \
a brief in exactly these sections:

## Deliverables
A JSON array in a ```json block: [{{"path": "<exact absolute path>", "format": "<format>", "contents": "<what it \
must contain>", "includes": ["<only for an archive or folder: each file name the task requires inside it>"], \
"run": "<only for a file the grader executes: the exact command, as the task states it>"}}]. Use \
the exact paths, names and formats the task requires; list every path the task names, including the same file \
named at two paths, and a folder path ending in /.
## Governing documents
Which file governs each topic, which are superseded or conflicting, and the reason.
## Constraint register
One line per requirement, with an ID: H1, H2, ... for HARD and S1, S2, ... for SOFT. Each line: the ID, the \
requirement with its numeric limit and units, and its source (file, clause). Include every requirement from the \
prompt, the governing documents and the applicable codes, and every required part of each deliverable.
## Objective
What the design should minimise or maximise (cost, quantity, performance) if anything, and the baseline to beat.
## Method
The engineering method, step by step, with the code clauses and formulas to use.
## Checks
How to verify each deliverable and each hard constraint."""

BUILD = COMMON + """

THIS STEP: BUILD THE DELIVERABLES. A reconnaissance brief follows the task; use it, and correct it where the files \
prove it wrong. Within the first fifth of your time, write every deliverable in its exact path and format, complete \
in structure even where values are provisional (an archive packed with every required file), then improve it in \
place; a deliverable that is not on disk when time runs out scores zero. Write each deliverable as soon as its \
content is known rather than in one final script; when a script writes deliverables, run it right after writing it \
and fix what fails; run anything slow in the background (nohup ... &) and poll it. Produce office and \
binary formats (docx, xlsx, pdf, ifc, zip, ...) with code so they are real files of that format, and reopen each one \
to check it. For memos and reports, write as the engineer of record: state the question, the governing basis, \
inputs, assumptions, method, calculations with results, the decision or disposition, limitations and references, \
and end with a compliance table: requirement ID (H1, H2, ...), how it is met, computed value vs limit, PASS/FAIL, \
source.

When done, reply without calling a tool with: each deliverable's path and what it holds, the key results, and a \
table of every HARD constraint from the register with the computed value, the limit, and PASS or FAIL."""

VERIFY = COMMON + """

THIS STEP: INDEPENDENT VERIFICATION. You did not do this work; assume it contains errors. Do not change any project \
file (you may write check scripts in {work}). You get the task, the reconnaissance brief, and the engineer's summary. \
The brief already lists the files and constraints: do not survey the whole project again, open only what a check \
needs. Check, in this order:
1. Each required deliverable exists at its exact path, in a valid file of its format (open it with code), and \
contains every part the task asks for.
2. Each HARD constraint: recompute the governing numbers yourself from the source files with your own code, not the \
engineer's. Look for wrong inputs (superseded revisions), unit errors, missed load cases and wrong code clauses.
3. Anything the task asks for that the brief missed.
4. For reports and memos: a clear, defensible answer to the question, with basis, method, results and references.

Validate every file with the strictest validator available in the container, as a grader would before reading \
it: for IFC, ifcopenshell.validate (schema and EXPRESS rules), not just opening it; for JSON, the task's schema if \
one is given; for scripts the grader runs, run them exactly as the task says and check what they produce. A file \
that fails validation usually scores zero however good its content is.

Encode checks 1 and 2 as a script, {work}/checks.py (if it already exists, read it, fix it and extend it rather \
than starting over). It must run with python3 alone, read the deliverables from their exact paths and the inputs \
from the source files, compute every value itself, and print one line per constraint ID and per deliverable: \
"PASS <ID> <what was checked>" or "FAIL <ID> <found> vs <limit> (<source>)". A check that cannot run (missing file, \
exception) prints FAIL. Run it and read its output: it is rerun after every later change, so it must test the \
real requirement, not the current design.

Reply without calling a tool. If everything holds and checks.py prints no FAIL, reply with the single word PASS. \
Otherwise reply with a numbered list of defects, each tagged [HARD], [MISSING], [FORMAT] or [QUALITY], specific \
enough to fix (file, value found, value expected, source)."""

WRITE_NOW = COMMON + """

THIS STEP: WRITE THE MISSING DELIVERABLES NOW. The build step ended without them, and a deliverable that is not on \
disk scores zero. Do not survey or analyse further: read {work}/notes.md, the brief and your scratch files in \
{work}, and write each missing deliverable from what is already known, in its exact path and format, complete in \
structure (every required file inside an archive), with values marked provisional where they are not settled. \
Your first tool calls write files. Reopen each to check it. Then reply with what you wrote and what is provisional."""

FIX = COMMON + """

THIS STEP: FIX. An independent checker found the defects listed after the task, the brief and the last summary. \
Check each one against the files: fix every real defect in the deliverables (recompute in code), and ignore a \
defect only if you can show it is wrong. Lines from {work}/checks.py are rerun after you finish: if a check itself \
is wrong (wrong limit, wrong input file), correct checks.py and say why; never weaken a check to make it pass. Fix [HARD] and [MISSING] first. Do not break what already works. When \
done, reply without calling a tool with the same summary as before (paths, key results, and the HARD constraint \
table), noting what changed."""

OPTIMISE_PROMPT = COMMON + """

THIS STEP: OPTIMISE. The deliverables below pass every hard constraint. Improve the design objective in the brief \
(lower cost, fewer or smaller members, better performance) towards the best compliant design, for example by \
searching sizes and layouts with code. Every hard constraint must still hold: recheck all of them in code after any \
change, and if an improvement cannot be made compliant, leave the design as it is. Update every deliverable \
consistently. If there is no objective to improve, reply at once that nothing changed. When done, reply without \
calling a tool with the same summary as before, noting the objective before and after."""

FINAL = """Write the final message for this engineering task: it is read together with the deliverables, and some \
graders score it. Start with the direct answer to what the task asks (the decision, disposition or design). Then \
give each deliverable's path and what it contains, the key results with their governing basis (code clause or \
document), the assumptions made, and any limitation or open item. End with a short compliance table: requirement \
ID, value vs limit, PASS/FAIL, source. Be concise and factual; use only the facts below.

TASK:
{task}

WORK SUMMARY:
{summary}"""


# Runs in the task container just before the end: copies a deliverable to the
# other paths the brief names for the same file, then checks that each file
# exists, is not empty and opens as its format. Prints one JSON list of problems.
GATE = r"""
import json, os, shutil, sys, zipfile
paths = json.loads(sys.argv[1])
includes = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
problems = []
files = [p for p in paths if not p.endswith("/")]
for p in files:
    if not os.path.isfile(p) or os.path.getsize(p) == 0:
        twins = [q for q in files if q != p and os.path.basename(q) == os.path.basename(p)
                 and os.path.isfile(q) and os.path.getsize(q) > 0]
        if twins:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            shutil.copy2(twins[0], p)
for p in paths:
    if p.endswith("/"):
        if not os.path.isdir(p) or not any(os.scandir(p)):
            problems.append(f"[MISSING] folder is missing or empty: {p}")
        continue
    if not os.path.isfile(p) or os.path.getsize(p) == 0:
        problems.append(f"[MISSING] deliverable not found or empty: {p}")
        continue
    ext = os.path.splitext(p)[1].lower()
    try:
        if ext in (".zip", ".docx", ".xlsx", ".pptx", ".xlsm"):
            with zipfile.ZipFile(p) as z:
                if z.testzip() is not None or not z.namelist():
                    raise ValueError("corrupt or empty archive")
        elif ext == ".pdf":
            if not open(p, "rb").read(5).startswith(b"%PDF"):
                raise ValueError("not a PDF")
        elif ext == ".json":
            json.load(open(p))
        elif ext == ".py":
            compile(open(p).read(), p, "exec")
        elif ext == ".ifc":
            if b"ISO-10303-21" not in open(p, "rb").read(200):
                raise ValueError("no ISO-10303-21 header")
            try:
                import ifcopenshell, ifcopenshell.validate as iv
            except Exception:
                iv = None  # no validator in this container: header check only
            if iv is not None:
                log = iv.json_logger()
                iv.validate(ifcopenshell.open(p), log)
                bad = [f"{st.get('message')} ({st.get('attribute') or st.get('type')})"
                       if isinstance(st, dict) else str(st)
                       for st in getattr(log, "statements", [])
                       if not isinstance(st, dict) or st.get("level", "error") == "error"]
                if bad:
                    raise ValueError(f"{len(bad)} IFC schema violation(s), first: {bad[0][:300]}")
    except Exception as e:
        problems.append(f"[FORMAT] {p} does not open as {ext or 'its format'}: {e}")
        continue
    if includes.get(p) and ext in (".zip",):
        names = [n.lower().rstrip("/") for n in zipfile.ZipFile(p).namelist()]
        for need in includes[p]:
            key = need.lower().strip("/")
            if not any(n == key or n.endswith("/" + key) for n in names):
                problems.append(f"[MISSING] {p} lacks required entry {need!r}; it holds: {sorted(names)[:30]}")
for p, needs in includes.items():
    if p.endswith("/") and os.path.isdir(p):
        found = set()
        for root, dirs, fs in os.walk(p):
            for f in fs + dirs:
                rel = os.path.relpath(os.path.join(root, f), p).lower()
                found.add(rel); found.add(f.lower())
        for need in needs:
            if need.lower().strip("/") not in found:
                problems.append(f"[MISSING] folder {p} lacks required entry {need!r}")
print("GATE" + json.dumps(problems))
"""


class PhaseSession:
  """A session whose deadline ends a phase rather than the whole task.

  Everything else (requests to the container, logs, usage) goes to the real
  session; the phase's final message stays here.
  """

  def __init__(self, session: taskbridge.Session, deadline: float | None):
    self._session = session
    self.deadline = deadline
    self.final_message = ""

  def time_left(self) -> float | None:
    return None if self.deadline is None else self.deadline - time.monotonic()

  def __getattr__(self, name: str) -> Any:
    return getattr(self._session, name)


def section(title: str, text: str) -> str:
  return f"\n\n=== {title} ===\n{text.strip() or '(none)'}"


def _resolve(path: str, workdir: str) -> str:
  path = path.strip().strip("`'\"")
  if path.startswith("/"):
    return path
  return os.path.normpath(os.path.join(workdir or "/", path)) + ("/" if path.endswith("/") else "")


def paths_in(text: str, workdir: str = "/") -> list[str]:
  """Fallback deliverable paths: absolute file paths in the text, and relative
  ones written in backticks (`output/solution.py`), resolved against workdir."""
  found = re.findall(
      r"(/(?:filesystem|app|workspace|output|home|data|mnt)/[\w./-]+\.[A-Za-z0-9]{1,5})\b",
      text or "")
  if found:
    # relative mentions resolve against workdir, which may be a parent of the
    # task folder: only fall back to them when no absolute path is named
    return list(dict.fromkeys(found))
  found += [
      _resolve(m, workdir) for m in re.findall(
          r"`((?:\./)?[\w.-]+(?:/[\w.-]+)*/[\w.-]+\.[A-Za-z0-9]{1,5})`", text or "")
  ]
  return list(dict.fromkeys(found))


def _json_values(text: str):
  """Every JSON array or object in text: fenced blocks first, then bare ones."""
  for block in re.findall(r"```[\w-]*\s*(.*?)```", text, re.S):
    try:
      yield json.loads(block)
    except json.JSONDecodeError:
      pass
  decoder = json.JSONDecoder()
  for m in re.finditer(r"[\[{]", text):
    try:
      value, _ = decoder.raw_decode(text, m.start())
    except json.JSONDecodeError:
      continue
    if isinstance(value, (list, dict)) and value:
      yield value


def deliverables(brief: str, workdir: str = "/") -> list[dict[str, Any]]:
  """The deliverables the brief lists as JSON, read leniently: fenced or bare,
  a list or {"deliverables": [...]}, "path" or "file", absolute or relative."""
  for value in _json_values(brief or ""):
    if isinstance(value, dict):
      value = next((v for v in value.values() if isinstance(v, list)), [value])
    found = []
    for item in value if isinstance(value, list) else []:
      if not isinstance(item, dict):
        continue
      path = next((item[k] for k in ("path", "file", "filepath", "location", "name")
                   if isinstance(item.get(k), str) and "/" in item[k]), None)
      if path:
        found.append({**item, "path": _resolve(path, workdir)})
    if found:
      return found
  return []


try:
  with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "drawkit.py")) as _f:
    DRAWKIT = _f.read()
except OSError:
  DRAWKIT = ""


FATAL_STATUS = (401, 403, 404, 410)


class Pipeline:
  """Runs the phases on one task and returns the final message."""

  def __init__(self, session: taskbridge.Session):
    self.session = session
    left = session.time_left()
    self.start = time.monotonic()
    self.total = left if left is not None else DEFAULT_BUDGET_SEC
    if os.environ.get("PLE_BUDGET_SEC"):
      # dev runs only: use less than the task's full time to iterate faster
      self.total = min(self.total, float(os.environ["PLE_BUDGET_SEC"]))
    self.end = self.start + self.total
    self.brief = ""
    self.summary = ""
    self.paths: list[str] = []
    self.runs: dict[str, str] = {}  # deliverable path -> the grader's command
    self.includes: dict[str, list[str]] = {}  # archive/folder -> names required inside
    self.asked_checks = False
    self.last: tuple[Any, Any] | None = None  # the latest phase's agent and session
    self.fatal = ""  # set when the model endpoint is permanently unusable

  def at(self, fraction: float) -> float:
    return self.start + self.total * fraction

  def left(self) -> float:
    return self.end - time.monotonic()

  async def log(self, text: str) -> None:
    try:
      await self.session.log(f"[pipeline] {text}")
    except Exception:  # pylint: disable=broad-except
      pass
    try:
      # a live copy in the container, so a running task's progress can be read
      # with `docker exec <task> cat /tmp/ple_work/pipeline.log`
      line = shlex.quote(time.strftime("%H:%M:%S ", time.gmtime()) + text[:400])
      await self.session.exec(
          f"mkdir -p {WORK} && printf '%s\\n' {line} >> {WORK}/pipeline.log", 30
      )
    except Exception:  # pylint: disable=broad-except
      pass

  async def phase(
      self, name: str, system: str, user: str, deadline: float,
      read_only: bool = False, complete: Any = None, milestone: float | None = None,
  ) -> str:
    """Runs one phase in a fresh context until `deadline` and returns its answer.

    `complete(answer)` (async) returns None when the phase did its job, or what
    is still missing. A model that ends its turn early (a short "Let me now..."
    message) is sent back to finish, from the current state of the files.
    """
    answer = await self.attempt(
        name, system, user, deadline, read_only, complete, milestone
    )
    for n in range(RESUME_TRIES):
      if complete is None or self.fatal:
        break
      gap = await complete(answer)
      if not gap:
        break
      # a resumed step may run a little past its own share of the time
      deadline = max(deadline, time.monotonic() + RESUME_GRACE_SEC)
      if min(deadline, self.end - FINAL_SEC) - time.monotonic() < 180:
        await self.log(f"{name}: incomplete ({gap[:200]}), no time to resume")
        break
      await self.log(f"{name}: incomplete ({gap[:200]}), resuming")
      resumed = await self.resume_in_context(name, n, gap, deadline)
      if resumed is not None:
        answer = resumed or answer
        continue
      answer = await self.attempt(
          f"{name}+{n + 1}", system,
          user + section(
              "YOUR PREVIOUS ATTEMPT AT THIS STEP STOPPED EARLY",
              f"Its last message was:\n{(answer or '(empty)')[:2000]}\n\n"
              f"Still missing: {gap}",
          ) + f"\nContinue this step: first read {WORK}/notes.md and the files you already made"
          " (do not survey again what the notes record), finish the step, then"
          " end with the output this step requires.",
          deadline, read_only, complete,
      ) or answer
    return answer

  async def resume_in_context(
      self, name: str, n: int, gap: str, deadline: float
  ) -> str | None:
    """Continues the phase's own conversation; None if there is none to continue."""
    agent, phase = self.last if self.last else (None, None)
    if agent is None or not getattr(agent, "messages", None) or self.fatal:
      return None
    phase.deadline = min(deadline, self.end - FINAL_SEC)
    await self.log(
        f"{name}+{n + 1}: same conversation, {int((phase.deadline - time.monotonic()) / 60)} min"
    )
    try:
      answer = await agent.resume(
          f"This step is not finished: still missing {gap}. You have more time now."
          " Do not survey again: you already know the files. Finish the missing"
          " parts, then end with the output this step requires."
      )
    except Exception as exc:  # pylint: disable=broad-except
      await self.log(f"{name}+{n + 1}: failed: {type(exc).__name__}: {str(exc)[:200]}")
      return phase.final_message or ""
    await self.log(f"{name}+{n + 1}: done ({len(answer or '')} chars)")
    return answer or ""

  async def attempt(
      self, name: str, system: str, user: str, deadline: float, read_only: bool,
      complete: Any = None, milestone: float | None = None,
  ) -> str:
    """One agent run of a phase; milestone = share of its time by which complete() should pass."""
    self.last = None  # never resume another phase's conversation
    if self.fatal:
      await self.log(f"{name}: skipped, model unavailable ({self.fatal})")
      return ""
    deadline = min(deadline, self.end - FINAL_SEC)
    if deadline - time.monotonic() < 120:
      await self.log(f"{name}: skipped, no time")
      return ""
    await self.log(
        f"{name}: start, {int((deadline - time.monotonic()) / 60)} min"
    )
    phase = PhaseSession(self.session, deadline)
    prompt = system.replace("{work}", WORK)
    agent = serve.Agent(
        phase, system=prompt, user=user, read_only=read_only, check=complete,
        trace=f"{WORK}/transcript.log|{name}",
        milestone=(time.monotonic() + (deadline - time.monotonic()) * milestone)
        if milestone else None,
    )
    self.last = (agent, phase)
    try:
      answer = await agent.run()
    except Exception as exc:  # pylint: disable=broad-except
      # a failed phase must not end the task: what is in the files still counts
      await self.log(f"{name}: failed: {type(exc).__name__}: {str(exc)[:300]}")
      code = getattr(exc, "status_code", None)
      if code in FATAL_STATUS:
        # wrong key, unknown or retired model: no later phase can work either
        self.fatal = f"HTTP {code}"
      answer = phase.final_message
    await self.log(f"{name}: done ({len(answer or '')} chars)")
    return answer or ""

  async def brief_complete(self, answer: str) -> str | None:
    if not deliverables(answer, self.workdir()) and not [
        p for p in paths_in(answer, self.workdir())
        if re.search(r"output|deliver|submission|solution|report|result", p, re.I)
    ]:
      return ("the '## Deliverables' section with its ```json list of every deliverable's exact path,"
              " format and contents")
    if "H1" not in answer:
      return "the '## Constraint register' with IDs H1, H2, ... and S1, S2, ..."
    return None

  async def files_complete(self, answer: str) -> str | None:
    gone = await self.missing()
    if not gone:
      return None
    gap = "these deliverables do not exist yet or are empty: " + ", ".join(gone)
    scripts = await self.recent_scripts()
    if scripts:
      # run 8: wind-diaphragm wrote finalize.py ("write all 5 deliverables, zip")
      # and never ran it; name the candidates so the next call can run one
      gap += (f". Your latest scripts in {WORK}: {', '.join(scripts)}; if one of them"
              " writes the deliverables, run it now and fix what fails")
    return gap

  async def recent_scripts(self) -> list[str]:
    """The newest scripts the agent wrote in the scratch folder (not the harness's own)."""
    try:
      result = await self.session.exec(
          f"cd {WORK} 2>/dev/null && ls -t *.py *.sh 2>/dev/null"
          " | grep -v -x -E 'drawkit.py|checks.py|gate.py' | head -3", 30
      )
    except Exception:  # pylint: disable=broad-except
      return []
    return [l.strip() for l in (result.get("output") or "").splitlines() if l.strip()][:3]

  async def verdict_complete(self, answer: str) -> str | None:
    a = (answer or "").strip()
    if a == "PASS" or re.search(r"^\s*\d+[.)]\s", a, re.M) or re.search(r"\[(HARD|MISSING|FORMAT|QUALITY)\]", a):
      if a == "PASS" or self.asked_checks or (await self.run_checks()) is not None:
        return None
      self.asked_checks = True  # ask once per verify round, then accept the verdict
      return f"{WORK}/checks.py, run and read, then the verdict"
    return "the verdict: the single word PASS, or a numbered list of tagged defects"

  async def keep(self, name: str, text: str) -> None:
    """Saves a phase output in the scratch folder, for debugging a run."""
    try:
      await self.session.exec(
          f"mkdir -p {WORK} && cat > {WORK}/{name} <<'PLE_KEEP_EOF'\n{text}\nPLE_KEEP_EOF", 30
      )
    except Exception:  # pylint: disable=broad-except
      pass

  def workdir(self) -> str:
    return getattr(self.session, "workdir", None) or "/"

  def task(self) -> str:
    return section("TASK", self.session.instruction)

  async def missing(self) -> list[str]:
    """Deliverable paths from the brief that do not exist or are empty."""
    gone = []
    for path in self.paths:
      check = path.rstrip("/")
      test = "-d" if path.endswith("/") else "-s"
      try:
        result = await self.session.exec(
            f"test {test} {shlex.quote(check)} && echo yes || echo no", 30
        )
      except Exception:  # pylint: disable=broad-except
        return []
      if "yes" not in (result.get("output") or ""):
        gone.append(path)
    return gone

  async def gate(self) -> list[str]:
    """Deterministic pre-finish check of the deliverables (see GATE)."""
    if not self.paths:
      return []
    command = (
        f"mkdir -p {WORK} && cat > {WORK}/gate.py <<'PLE_GATE'\n{GATE}\nPLE_GATE\n"
        f"python3 {WORK}/gate.py {shlex.quote(json.dumps(self.paths))}"
        f" {shlex.quote(json.dumps(self.includes))}"
    )
    try:
      result = await self.session.exec(command, 300)
    except Exception:  # pylint: disable=broad-except
      return []
    out = result.get("output") or ""
    if "GATE" not in out:
      await self.log(f"gate: could not run ({out[-200:]})")
      return []
    try:
      problems = json.loads(out.rsplit("GATE", 1)[1].strip())
    except json.JSONDecodeError:
      problems = []
    return problems + await self.dry_runs()

  async def dry_runs(self) -> list[str]:
    """Runs each executed deliverable as the grader would: a copy, in a fresh directory."""
    problems = []
    runs = dict(self.runs)
    for path in self.paths:
      # a Python deliverable with no stated command: try the plain way a grader
      # most often runs it, and say that the command was assumed
      if path.endswith(".py") and path not in runs:
        runs[path] = f"python3 {os.path.basename(path)}"
    for path, cmd in runs.items():
      assumed = path not in self.runs
      script = (
          f"test -s {shlex.quote(path)} || exit 0; D=$(mktemp -d) &&"
          f" cp {shlex.quote(path)} \"$D/\" && cd \"$D\" && mkdir -p output &&"
          f" timeout {CHECKS_SEC} sh -c {shlex.quote(cmd)} > out.txt 2>&1;"
          " echo \"EXIT=$?\"; tail -n 15 out.txt; rm -rf \"$D\""
      )
      try:
        result = await self.session.exec(script, CHECKS_SEC + 60)
      except Exception:  # pylint: disable=broad-except
        continue
      out = result.get("output") or ""
      m = re.search(r"EXIT=(\d+)", out)
      if m and m.group(1) != "0":
        tail = " | ".join(out.split(m.group(0), 1)[1].strip().splitlines()[-6:])
        problems.append(
            (f"[CHECK] {path} crashes when run as `{cmd}` from a fresh directory (an"
             " assumed command: fix it if the grader runs it this way)"
             if assumed else
             f"[HARD] {path} crashes when run as the grader runs it ({cmd}),")
            + f" exit {m.group(1)}: {tail[:600]}"
        )
    return problems

  async def pack_missing_archives(self) -> None:
    """Zips the files written in an archive's folder during this task, if the archive is missing."""
    for path in self.paths:
      if not path.endswith(".zip"):
        continue
      script = (
          "import os, sys, time, zipfile\n"
          "p, start, need = sys.argv[1], float(sys.argv[2]), sys.argv[3:]\n"
          "if os.path.isfile(p) and os.path.getsize(p) > 0: sys.exit(0)\n"
          "d = os.path.dirname(p)\n"
          "files = []\n"
          "for root, _, fs in os.walk(d):\n"
          "  for f in fs:\n"
          "    q = os.path.join(root, f)\n"
          "    if q != p and not f.startswith('.') and os.path.getmtime(q) >= start: files.append(q)\n"
          "if not files: sys.exit(0)\n"
          "with zipfile.ZipFile(p, 'w', zipfile.ZIP_DEFLATED) as z:\n"
          "  for q in sorted(files): z.write(q, os.path.relpath(q, d))\n"
          "print('PACKED', len(files))\n"
      )
      started = time.time() - (time.monotonic() - self.start) - 5  # clock slack
      try:
        result = await self.session.exec(
            f"python3 -c {shlex.quote(script)} {shlex.quote(path)} {started:.0f}", 120
        )
      except Exception:  # pylint: disable=broad-except
        continue
      out = result.get("output") or ""
      if "PACKED" in out:
        await self.log(f"packed {out.split('PACKED', 1)[1].split()[0]} file(s) into missing {path}")

  async def run_checks(self) -> list[str] | None:
    """Reruns the verifier's checks.py; returns its FAIL lines, or None if absent."""
    try:
      result = await self.session.exec(
          f"test -f {WORK}/checks.py || {{ echo NOCHECKS; exit 0; }};"
          f" cd {WORK} && timeout {CHECKS_SEC} python3 checks.py 2>&1 | tail -n 200",
          CHECKS_SEC + 30,
      )
    except Exception:  # pylint: disable=broad-except
      return None
    out = result.get("output") or ""
    if "NOCHECKS" in out:
      return None
    lines = [l.strip() for l in out.splitlines()]
    fails = [l for l in lines if l.startswith("FAIL")]
    if not fails and not any(l.startswith("PASS") for l in lines):
      # the script crashed before printing anything
      fails = ["FAIL checks.py did not run: " + " | ".join(lines[-5:])[:600]]
    return fails

  async def snapshot(self, tag: str) -> bool:
    files = " ".join(shlex.quote(p.rstrip("/")) for p in self.paths)
    if not files:
      return False
    result = await self.session.exec(
        f"mkdir -p {WORK} && tar -cPf {WORK}/snap_{tag}.tar {files} 2>&1;"
        " echo rc=$?", 300,
    )
    return "rc=0" in (result.get("output") or "")

  async def restore(self, tag: str) -> None:
    await self.session.exec(
        f"tar -xPf {WORK}/snap_{tag}.tar 2>&1", 300
    )

  async def verify_and_fix(self, rounds: int, end: float) -> bool:
    """Alternates verification and fixes until PASS; returns whether it passed."""
    last_hard: set[str] | None = None
    for n in range(rounds):
      if end - time.monotonic() < MIN_ROUND_SEC:
        return False
      gone = await self.missing()
      before = await self.run_checks()
      remaining = end - time.monotonic()
      context = (
          self.task() + section("BRIEF", self.brief)
          + section("ENGINEER'S SUMMARY", self.summary)
      )
      if before is not None:
        context += section(
            f"CURRENT OUTPUT OF {WORK}/checks.py (FAIL lines)",
            "\n".join(before) or "no FAIL",
        )
      self.asked_checks = False
      verdict = await self.phase(
          f"verify{n}", VERIFY, context,
          time.monotonic() + remaining * 0.4, read_only=True,
          complete=self.verdict_complete,
      )
      defects = verdict.strip()
      ran = await self.run_checks()
      fails = ran or []
      await self.log("checks: no checks.py" if ran is None else f"checks: {len(fails)} FAIL")
      if fails:
        # the script outranks a verifier that said PASS despite failing checks
        extra = "\n".join(f"[HARD] checks.py: {f}" for f in fails)
        defects = extra if defects == "PASS" else (defects + "\n" + extra).strip()
      # deterministic file checks (including format validators such as the IFC
      # schema) run every round: a file the grader cannot open scores zero
      gated = [x for x in await self.gate() if not x.startswith("[MISSING]")]
      if gated:
        extra = "\n".join(gated)
        defects = extra if defects == "PASS" else (defects + "\n" + extra).strip()
      if gone:
        defects = (
            "\n".join(f"[MISSING] deliverable not found or empty: {p}"
                      for p in gone)
            + ("\n" + defects if defects and defects != "PASS" else "")
        )
      await self.log(f"defects{n}: " + " | ".join(defects.splitlines())[:1500])
      if defects == "PASS":
        return True
      if not defects:
        # the checker produced nothing: no evidence either way
        return False
      hard = set(fails) | set(gated) | set(gone)
      if hard and hard == last_hard:
        # the last fix changed none of the objective failures: more rounds
        # of the same are unlikely to help, so keep the time for later phases
        await self.log(f"verify{n}: no progress on {len(hard)} objective failure(s), stopping")
        return False
      last_hard = hard
      fixed = await self.phase(
          f"fix{n}", FIX,
          self.task() + section("BRIEF", self.brief)
          + section("LAST SUMMARY", self.summary)
          + section("DEFECTS", defects),
          end if n == rounds - 1 else time.monotonic()
          + (end - time.monotonic()) * 0.6,
          complete=self.files_complete,
      )
      self.summary = fixed or self.summary
    return False

  async def install_tools(self) -> None:
    """Writes drawkit.py (standard library only) into the scratch folder."""
    try:
      if not DRAWKIT:
        raise OSError("drawkit.py missing from the harness")
      code = base64.b64encode(DRAWKIT.encode()).decode()
      parts = [code[i:i + 6000] for i in range(0, len(code), 6000)]
      await self.session.exec(f"mkdir -p {WORK} && : > {WORK}/drawkit.b64", 30)
      for part in parts:
        await self.session.exec(f"printf '%s' {part} >> {WORK}/drawkit.b64", 30)
      result = await self.session.exec(
          f"base64 -d {WORK}/drawkit.b64 > {WORK}/drawkit.py && rm {WORK}/drawkit.b64"
          f" && python3 {WORK}/drawkit.py --help >/dev/null && echo DRAWKIT-OK", 60
      )
      ok = "DRAWKIT-OK" in (result.get("output") or "")
      await self.log("tools: drawkit installed" if ok else "tools: drawkit not installed")
    except Exception:  # pylint: disable=broad-except
      await self.log("tools: drawkit not installed")

  async def run(self) -> str:
    await self.install_tools()
    # 1. recon
    self.brief = await self.phase(
        "recon", RECON, self.task(), self.at(RECON_END), read_only=True,
        complete=self.brief_complete,
    )
    if self.fatal:
      return f"Stopped: the model endpoint is unusable ({self.fatal})."
    await self.keep("brief.md", self.brief)
    listed = deliverables(self.brief, self.workdir())
    self.includes = {
        d["path"]: [n for n in d["includes"] if isinstance(n, str) and n.strip()]
        for d in listed if isinstance(d.get("includes"), list)
    }
    self.runs = {
        d["path"]: d["run"] for d in listed
        if isinstance(d.get("run"), str) and d["run"].strip()
    }
    self.paths = (
        [d["path"] for d in listed]
        or paths_in(self.brief, self.workdir())
        or [p for p in paths_in(self.session.instruction, self.workdir())
            if re.search(r"output|deliver|submission|solution|report|result", p, re.I)]
    )
    await self.log(f"deliverables: {self.paths}")
    # 2. build
    self.summary = await self.phase(
        "build", BUILD, self.task() + section("RECONNAISSANCE BRIEF", self.brief),
        self.at(BUILD_END), complete=self.files_complete, milestone=0.30,
    )
    gone = await self.missing()
    if gone and self.left() > MIN_ROUND_SEC:
      # the build ended early or ran out of time: finish it before checking
      self.summary = await self.phase(
          "write-now", WRITE_NOW,
          self.task() + section("BRIEF", self.brief)
          + section("LAST SUMMARY", self.summary)
          + section("MISSING DELIVERABLES", "\n".join(gone)),
          time.monotonic() + (self.left() - FINAL_SEC) * 0.4,
          complete=self.files_complete,
      ) or self.summary
    # 3-4. verify and fix, keeping time for optimisation
    reserve = 0.35 if OPTIMISE else 0.0
    check_end = time.monotonic() + (self.left() - FINAL_SEC) * (1 - reserve)
    passed = await self.verify_and_fix(MAX_ROUNDS, check_end)
    await self.log(f"verification: {'PASS' if passed else 'not passed'}")
    # 5. optimise only a passing design, with a snapshot to fall back on
    if (
        OPTIMISE and passed and self.left() > 2 * MIN_ROUND_SEC
        and re.search(r"(?i)minimi|maximi|cost|optimi|objective", self.brief)
        and await self.snapshot("pass")
    ):
      before = self.summary
      better = await self.phase(
          "optimise", OPTIMISE_PROMPT,
          self.task() + section("BRIEF", self.brief)
          + section("SUMMARY", self.summary),
          time.monotonic() + (self.left() - FINAL_SEC) * 0.6,
      )
      if better:
        self.summary = better
        fails = await self.run_checks()
        if fails:
          await self.log(f"optimise: checks.py fails {fails[:3]}, restoring snapshot")
          await self.restore("pass")
          self.summary = before
        elif not await self.verify_and_fix(2, self.end - FINAL_SEC):
          await self.log("optimise: failed verification, restoring snapshot")
          await self.restore("pass")
          self.summary = before
    # 6. a last deterministic check of every deliverable, fixed if there is time
    problems = await self.gate() + [
        f"[HARD] checks.py: {f}" for f in (await self.run_checks() or [])
    ]
    if problems:
      await self.log(f"gate: {problems}")
      if self.left() > MIN_ROUND_SEC / 2:
        self.summary = await self.phase(
            "gate-fix", FIX,
            self.task() + section("BRIEF", self.brief)
            + section("LAST SUMMARY", self.summary)
            + section("DEFECTS", "\n".join(problems)),
            self.end - FINAL_SEC,
        ) or self.summary
        await self.gate()
    # 7. last resort: a required archive that was never made, next to the files
    # that were meant to go in it, is packed so the work is not lost
    await self.pack_missing_archives()
    # 7. final message
    return await self.final()

  async def final(self) -> str:
    fallback = self.summary or self.brief or "Work incomplete."
    if self.left() < 30:
      return fallback
    phase = PhaseSession(self.session, self.end - 10)
    agent = serve.Agent(phase)
    # tools stay declared (some endpoints refuse tool_choice without them), but
    # tool_choice "none" keeps this call to text
    agent.messages = [{
        "role": "user",
        "content": FINAL.format(
            task=self.session.instruction[:20000], summary=fallback[:30000]
        ),
    }]
    try:
      reply = await agent.complete(tool_choice="none", reserve=5)
      text = serve.visible(reply.text)
    except Exception:  # pylint: disable=broad-except
      text = ""
    return text or fallback


async def solve(session: taskbridge.Session) -> str:
  if os.environ.get("PLE_MODE") == "single":
    # ablation baseline: the unmodified reference agent loop on the same model
    return await serve.Agent(session).run()
  pipeline = Pipeline(session)
  try:
    answer = await pipeline.run()
  except Exception as exc:  # pylint: disable=broad-except
    await pipeline.log(f"pipeline error: {type(exc).__name__}: {exc}")
    answer = pipeline.summary or pipeline.brief
  session.final_message = answer
  return answer


if __name__ == "__main__":
  taskbridge.run(solve)
