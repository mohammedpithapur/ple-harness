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
3. **Verify** (read-only, independent): recomputes key numbers from source files, checks every hard
   constraint and every deliverable path/format; returns `PASS` or tagged defects.
4. **Fix**: repairs defects; 3↔4 repeat. Missing deliverables are also detected deterministically.
5. **Optimise** (only after `PASS`): improves the objective; deliverables are snapshotted first and
   restored if the optimised design can't be re-verified.
6. **Pre-finish gate** (deterministic, no model): every deliverable exists, is non-empty and opens as its format
   (zip/docx/xlsx, PDF, JSON, Python, IFC); a file named at two paths is copied to both. Failures get one fix phase.
7. **Final message**: concise, factual summary (some graders read it; 15 of 29 dev tasks ignore it).

All phases are generic engineering practice — no task detection or task-specific branching.

## Files

| File | Purpose |
|---|---|
| `harness.py` | The phase pipeline (entrypoint) |
| `serve.py` | Reference agent loop: tools, MCP, streaming, retries, compaction, deadlines |
| `taskbridge.py` | Official PLE serve protocol (unmodified) |
| `tests/` | Offline tests with a scripted model and fake container |

## Settings (`env:` in `submission.yaml`)

`RECON_END` (0.10), `BUILD_END` (0.55), `MAX_ROUNDS` (3), `MIN_ROUND_SEC` (600), `OPTIMISE` (1),
`REASONING_EFFORT`, `COMPACT_AT_TOKENS`, `MAX_OUTPUT_TOKENS`.

## Tests

```bash
MODEL_NAME=claude-opus-5-5 python -m pytest tests -q
```
