# Handoff: PLE agent harness (Kaggle "Agent Harness on Physical-Engineering's Last Exam")

You are the planner for an agent-harness project for a Kaggle competition. Read all of this before you answer.

## 0. Your task: plan, do not code

- **Do not write or change harness code**, and do not run anything. Another agent (Claude), which already knows this codebase, will implement your plan. Your output is the plan and the visualization page (the page's HTML/JS is the one piece of code you do write).
- **Deliver two things:**
  1. **An ordered list of changes.** For each change give:
     - What to build, and where it sits in the pipeline (before, during or after the work step).
     - Which failure bucket from section 6 it targets, with the expected effect on failed hard families per item.
     - The env switch name, so it can be A/B tested.
     - How to test it, given one paired 6-vs-6 test per day: which tasks, what to measure, and the keep/drop rule.
     - The risk: time cost inside the 3 h or 6 h budget, extra model calls, and whether it could cause no-submission zeros.
     - What goes in the Dec 20 insurance submission and what waits.
  2. **A proper visualization of the proposed harness in action**, not a chart or a box-and-arrow flowchart. Build it as one self-contained, polished, animated HTML page (inline CSS/JS, no external assets except a CDN library if needed) that plays one engineering task from start to finish, like an explainer someone watches:
     - **A running clock** from 0:00 to 3:00 (with a 6 h toggle), with every phase starting and ending at its real time share.
     - **The agents as distinct visual actors:** the builder, the parallel requirements reader, the binder, any fresh fixers or checkers, and the harness's code checks. Show when each is active, idle or finished, and which ones share the builder's conversation.
     - **The task's world:** the input documents (specs, drawings, spreadsheets, superseded revisions shown greyed out) and the output folder, where deliverable files visibly appear and change as they're written.
     - **Information moving between actors:** the requirement list handed to the builder, bindings, check results (pass in one colour, fail in another, with a real-looking example such as "flush velocity 2.0 ft/s vs minimum 4.0 → FAIL"), defects sent back, fixes, and the final zip being packaged.
     - **The score building up:** the hard-requirement families turning from failed to passed as fixes land, and G flipping to 1 only when the last one passes, so a viewer understands why one failure costs 60% of the score.
     - **Controls:** play/pause, speed, step to the next phase, and clicking any actor or phase to see what it does, its time budget, and its failure case (for example "builder never writes files → end gate packages what exists").
     - **What's new vs existing:** mark parts that exist today (sections 4-5) differently from new ones, with a legend.
     - Make it look like a finished product, with a clean layout, readable labels, smooth motion and consistent colours. It should be good enough for the writeup's architecture figure and cover image (take stills from it).

     Use example content that is generic or invented, never copied task data or grader text, since the dataset can't be redistributed. Also include a short timeline table in your text answer so the plan can be checked without opening the page.
- **Repo access:** you have read access to `ple-harness` only. If you can push, push only the visualization page, to a branch named `planner/visualization`, never to `main`. You have no access to `ple-ops` (private task data). Its contents are summarized in this prompt.
- Be concrete and honest. If an idea is unproven, say so. Prefer few changes that each target a measured failure over many small ones. The previous agent (Claude) worked on it from about Nov 28 to Dec 13, 2026. Every number below comes from a logged run. Where something is a guess, it says so.

## 1. Goal

- **North star:** score 1.0 on all 29 dev tasks. No known system is close to this. The best reference entries average about 0.5, so treat 1.0 as the direction, not the plan.
- **Real objective:** a top-3 prize. Prizes go to the top 3 by mean Stage 2 score among entries on the score-vs-cost Pareto frontier. The highest-scoring entry is always on the frontier.
- **Floor:** pass Stage 1, the writeup gate (top ~100 of ~181 teams).
- **Dates (IST):**
  - Dec 20: submit a complete, valid insurance entry on Kaggle.
  - Dec 27: code freeze.
  - Jan 3: final writeup.
  - Jan 6, 05:29: Kaggle deadline.

## 2. The competition, in short

- **What the harness does:** it wraps an LLM that must finish a long engineering task (mechanical, electrical, civil, structural, fire) inside a container. Each task has documents (PDF, XLSX, DXF, IFC, specs, standards, some superseded revisions) and must produce exact deliverables (xlsx with named sheets and columns, csv, md, docx, dxf, ifc, pdf, python) in `output/` or `output/submission.zip`.
- For tasks with constraints and a design objective, the [PLE rules](https://github.com/google-research/ple/blob/5cf736f/docs/rules.md) give the per-item score as `0.4·p + 0.6·G·O′`.
  - `p` measures the fraction of constraints met. `G` is one only when all hard constraints pass. `O′` measures normalized objective quality.
  - Judge-based tasks use their own scoring methods. Only create a register when requested. Never inspect grader files or use previous results inside the harness.
- **Stage 2:**
  - 56 hidden tasks × 3 runs, 6 h each, 2 CPU / 4 GB, read-only `/opt/harness`, 1 GB `/tmp`.
  - We declare one of 11 `google-cloud/*` models in `submission.yaml`; Google pays for Stage 2 inference.
  - The 11 models include claude-opus-5-5, gemini-3.8-flash, gemini-4-*, gpt-oss-120b, glm-5.2, gemma-4-26b and llama-4-maverick.
  - HTTP 400s and crashes count against us.
  - Organizers re-run a random sample of dev tasks live. Hard-coded outputs mean disqualification.
- **Stage 1 writeup:** at most 2,000 words, human-judged.
  - Rubric: Insight and failure analysis 25, Engineering reasoning 25, Cross-model 15 (at least 2 models on the 29 dev tasks), Efficiency 20 (a score-vs-compute plot), Clarity 15.
  - Required: an architecture figure, a score-vs-cost plot, a failure breakdown on the 29 tasks, a cover image, the 40-char commit SHA and repo link, and the dev judge model named.
- **Repo deliverable:**
  - `submission.yaml`, `serve.py`, `harness.py` and `LICENSE` at the root.
  - `artifacts/` from `eval/run.py` on all 29 dev tasks, unpacked: at most 512 MiB and 10k files, no LFS, no symlinks.
  - Must pass `kit check` and `kit artifacts`.
- **Reference board (from the organizers' paper and forum, for orientation):**
  - Plain kit loop with Gemini Neon: about .507.
  - Plain kit loop with Opus: .46 to .49.
  - GLM-5.2: .22 to .25.
  - gpt-oss-120b on the hidden set: about 3.8%.
  - **The model choice moves the score far more than anything the harness has done so far.**

## 3. Rules you must keep

- **No task-specific hacks.** Never read `truth.json` or answers at run time. Dev graders may be read for conventions only. No rule-bending.
- **Data stays private.** Dataset terms forbid redistribution: task data, specs and results stay in the private ops repo.
- **Secrets:** never print, paste or commit API keys. They live in `~/secrets/local.env` on the VM.
- **No free Google tier for task data:** don't send task data to free-tier Gemini (AI Studio).
- **Tests:** never push with failing tests (`set -o pipefail; .venv/bin/python -m pytest -q tests`).
- **Testing method:**
  - Every idea goes behind an env switch and is A/B tested *paired*: same tasks, same time budget, same model, same request pacing.
  - Judge each idea first by its mechanism (failed requirement families per item, no-submission count, whether the new phase actually ran), then by the mean.
  - A 12-task mean has noise of about ±0.06.

## 4. Infrastructure

- **Harness repo** (public): `github.com/mohammedpithapur/ple-harness`, branch `main`, HEAD `c254e4fb2c0f206706a436a3bf0d534cc94f19dd`. Key files:
  - `harness.py`: pipeline and phases.
  - `serve.py`: agent loop, tools, stall recovery.
  - `reqscan.py`: code-side requirement candidate finder.
  - `plekit.py`, `drawkit.py`: helpers for the model.
  - `contract.py`
  - `dev/make_dev_entry.sh`: builds a dev entry with `EXTRA_ENV` flags, model, mode and budget.
  - `tests/`: 128 tests.
- **Ops repo** (private): `ple-ops`.
  - Contents: `STATE.md`, `changes.md` (the full decision log, entries #7 to #31 plus round tables), `writeup_notes.md`, `council/` (forensics reports and verdicts), `data/all_scores.csv`, `results/runs/<run>/<task>.attempt1.txt` (grader JSON first, then harness logs).
  - **Job runner:** push `jobs/NNNN-name.sh` with a `# timeout:` header; the VM runs it and pushes `results/NNNN-name.log` and `.done`.
- **VM:** Azure E4ds_v4 (4 vCPU, 32 GB), Azure for Students credit.
  - About ₹2,600 left as of Dec 12 (~₹20/h running, ~₹51/day stopped).
  - The user starts and stops it by hand. Stop it when idle.
  - `ple-batchq` runs `~/queue/*.sh` in order. Every round must begin with a one-request model key check and abort if it fails (see `KEYGUARD` in `~/queue/0170-*`).
- **Dev model:** free `z-ai/glm-5.3-flash` via NVIDIA build (3 keys).
  - **Hard limit found Dec 11-12:** the free quota covers roughly one wave of 12 containers × 3 h per day (one call per 9 s per container). Then every key returns HTTP 429 for about 16-26 h.
  - So: one paired 6-vs-6 test per day at most.
  - Other free NVIDIA models are end-of-life. Groq's free tier is 200K tokens/day. A strong-model test needs paid credits (Google Cloud trial or Vertex express; not set up yet).
- **Token use:** about 9M input (~6M cached) and 0.35M output per 3 h task. Estimated $8/task on gemini-3.8-flash and $16+/task on Neon or Opus.

## 5. What was built and what it did (paired results, GLM-5.3-Flash, 3 h unless noted)

| Round | Setup | Result |
|---|---|---|
| r9 | plain kit loop vs our thin pipeline, equal 3 h | plain .290, ours .254; ours had 2 no-submission zeros. **Plain loop became the base.** |
| r11 | plain vs plain start + end gate (format/file checks in reserved final time), 12 trials each | .198 vs .226; gate 0/12 no-submission, plain 2/12. **Keep the gate** (it prevents zeros; it adds nothing on tasks that already work). |
| r12 | gate vs gate + independent checkers (requirements, recompute, statements) | wave 2: .352 vs .232; checkers ran on only 3/6 tasks in wave 1 (end gate ate their time) and fix rounds cost up to 59 min. **Checkers off.** |
| r13 | gate vs gate + PLE_SPECLIST (parallel requirement reader + code-checked closure), 6 valid tasks | .183 vs .156. Reader worked (23-37 hard requirements per task within 9-27 min, sent into the builder's conversation), but on 5/6 tasks **the builder never wrote the bindings file** for the closure check; it spent the closure time re-reading and redesigning. On frame, where it did, 20/21 checks passed after one fix. |
| r14 (queued, not run) | gate vs gate + SPECLIST + PLE_BINDER (a fresh read-only agent writes the bindings; the builder gets only code-checked failures) | in `~/queue/0200-r14-binder-w1.sh`, runs on next boot after its key check. |
| r15 (6 h) | void: rate limits | one finding: on heat the model worked 5 h without writing a single deliverable file. |

Earlier ideas that did not help (rounds r2-r8; means .14-.25): register flooding (REGFLOOD, likely hurts precision), early gates (EARLYGATE), more gate rounds (GATEMORE), flood notes, HARDBIND (bound only the builder's own register rows and limits; caught ~10-15% of hard failures), contract compiler plus skeleton files at minute zero (suspected cause of validity zeros).

Plumbing fixes that are real and kept:

- **Stall recovery** in `serve.py`. At max reasoning effort GLM spent its whole 32k output on hidden reasoning (finish=length) and turns were silently dropped. Now the harness keeps the last 8k of reasoning, lowers effort step by step, and demands a tool call.
- **IFC network check.** One task scored 0 because the model moved pipes outside the room to get zero clashes. The check verifies one connected network per system and that segments are inside the room.
- **reqscan:** PDF size and time limits.
- **Runner:** git autostash and timeouts.

## 6. The core diagnosis

- **G is the whole game.** G = 0 on almost every trial. Every large score we ever saw (.75-.92) had all hard families passing.
  - Failed families per graded item average about 8 (r13: 8.2 and 7.7). No item has ever reached 0; the best is 1 (lv).
- **Forensics (Dec 9, about 430 hard-family failures, files in `council/`):**

  | Cause | Count |
  |---|---|
  | Required or forbidden spec text | ~113 |
  | Requirement missing from the register (recall < 0.8 on seismic, wind, mv, div26, eor) | ~117 |
  | Numeric limit violated | ~85 |
  | Reported value differs from the grader's recompute | ~39 (heat: 2,985 vs 15,453 kgal) |
  | Geometry | ~42 |
  | Categorical choices | ~20 |

- **Concrete misses** (from grader notes, for analysis only):
  - cooling: flush velocity 2 ft/s against a 4 ft/s minimum.
  - cooling: sewer volume 508,675 gal against a 500,000 gal cap.
- **Biggest lever:** the model. On GLM-5.3-Flash a perfect harness probably still scores about .2-.3. The harness has never been tested on a strong model.

## 7. What the previous agent would do next, in order (challenge this; your plan replaces it)

1. **Get strong-model access.** Without it, every harness test is on a model whose scores the harness can't move much. Options: the Google Cloud trial or Vertex express (Gemini 3.8 Flash, the likely cost-efficient Stage 2 pick), or sponsored credits (email sent to ple-bench@google.com, no reply yet).
   - Run 3-4 dev tasks with the plain loop + end gate on the candidate Stage 2 model before changing anything else.
2. **Run r14 (binder).** If it lowers failed families per item and doesn't add zeros, keep SPECLIST + BINDER.
3. **Force early deliverables.** A code check flags runs with no deliverable files by about 40% of the budget and tells the model to write a complete first version now (the heat 6 h failure).
4. **One hard requirement at a time.** After the first complete package, loop over failing hard requirements (from the independent list, code-checked), fixing one per short, fresh-context fix call with a rollback if the score proxy drops.
5. **Recompute agreement.** For each reported value the grader recomputes, a fresh agent derives it from the inputs and compares.
6. **Dec 20 insurance submission:** plain loop + end gate + stall recovery + IFC check (+ SPECLIST/BINDER only if r14 proves them), `model_api` set to the chosen sponsored model, artifacts on all 29 tasks, kit check passing.
7. **Writeup:** the honest story is strong material. Cover:
   - The confounded early comparison (6 h vs 3 h) and the fix (paired tests).
   - Why G caps everything.
   - The failure taxonomy.
   - Each idea tested and why it failed.
   - Free-tier rate limits as a real engineering constraint.
   - Score vs cost.
   - Cross-model results (needs a second model on all 29 tasks).

## 8. Where to start

1. If you have access, read `ple-ops/STATE.md`, the last 200 lines of `ple-ops/changes.md`, `council/verdict_dec9.md` and `council/forensics_hardpass_dec9.md`.
2. If you can read the harness repo, read `harness.py` around `run_thin` (the end sequence: work step, closure, gate rounds, final) and `serve.py` (the agent loop). Reading is fine; don't edit.
3. Assume no strong-model access and about ₹2,600 of VM credit unless the user tells you otherwise. Plan for both cases: with and without a strong model to test on.
4. End with the plan list and the visualization from section 0, nothing else to implement yourself.
