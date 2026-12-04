# verify-gated-engineer

Agent harness for **Google — Agent Harness on Physical-Engineering's Last Exam** (Kaggle).
Built on the `custom-openai` reference harness from
[google-research/ple](https://github.com/google-research/ple) (Apache-2.0).

## Idea

PLE scores each deliverable item as `0.4·p + 0.6·G·O′`: one broken hard constraint (`G = 0`)
costs most of the score. Frontier agents meet ~91% of individual constraints but pass every hard
check only ~41% of the time. This harness spends its effort closing that gap.

`harness.py` runs every task through phases, each in a fresh model context with its own time budget:

1. **Recon** (read-only): governing documents vs. superseded revisions and conflicts, exact
   deliverable paths/formats (as JSON), a numbered HARD/SOFT constraint register, objective, method.
2. **Build**: deliverables written early, every number computed in code.
3. **Verify** (read-only, independent): recomputes key numbers from source files and keeps an
   executable `checks.py` with one `PASS`/`FAIL` line per constraint ID (H1, H2, …) and deliverable.
   The script is rerun by the pipeline itself: its `FAIL`s overrule a verifier that says `PASS`.
4. **Fix**: repairs defects; 3↔4 repeat. Missing deliverables are also detected deterministically.
5. **Optimise** (only after `PASS`): improves the objective; deliverables are snapshotted first and
   restored at once if `checks.py` fails, or if the optimised design can't be re-verified.
6. **Pre-finish gate** (deterministic, no model): every deliverable exists, is non-empty and opens as its format
   (zip/docx/xlsx, PDF, JSON, Python, IFC); a file named at two paths is copied to both; `checks.py` is rerun.
   Failures get one fix phase.
7. **Final message**: concise, factual summary (some graders read it; 15 of 29 dev tasks ignore it).

Drawings that exist only as images are a known weak spot for a text-only model. Each task starts by
installing `drawkit.py` in the scratch folder; prompts send the model to readable sources first, then to
drawkit, which turns a generated sheet (flat colour per layer) into JSON shapes and line segments in pixels.

All phases are generic engineering practice — no task detection or task-specific branching.

## Files

| File | Purpose |
|---|---|
| `harness.py` | The phase pipeline (entrypoint) |
| `serve.py` | Reference agent loop: tools, MCP, streaming, retries, compaction, deadlines |
| `taskbridge.py` | Official PLE serve protocol (unmodified) |
| `drawkit.py` | Standard-library reader for PNG drawings (colours, shapes, lines, ASCII view, text chunks), written into each task's scratch folder at start |
| `tests/` | Offline tests with a scripted model and fake container |

`PLE_MODE=single` runs the unmodified reference agent loop instead, as the ablation baseline.

## Development (local only)

`dev/` holds helpers for local dev-set runs on a free OpenAI-compatible endpoint; they never touch the
committed `submission.yaml`: `make_dev_entry.sh` (a local copy pointed at another model, optionally in
`single` mode), `prep_env.sh` (env-file entries), `smoke_model.py` (does a model call tools?) and
`report.py` (per-task score, time, tokens and cost at gpt-oss-120b prices, phase log, grader tail).

## Settings (`env:` in `submission.yaml`)

`RECON_END` (0.15), `REGISTER_END` (0.27), `BUILD_END` (0.60), `MAX_ROUNDS` (3), `MIN_ROUND_SEC` (600), `OPTIMISE` (1),
`REASONING_EFFORT`, `COMPACT_AT_TOKENS`, `MAX_OUTPUT_TOKENS`.

## Tests

```bash
MODEL_NAME=claude-opus-5-5 python -m pytest tests -q
```
