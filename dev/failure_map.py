"""Failure map over graded dev runs (dev tool, not part of the harness).

Reads the grader's outputs on OUR submissions (result.json, verifier metrics.json /
grade.json), never answer files. Classifies each task's main loss, and weights each task
by its discipline's share of the 56 hidden tasks, so fixes are ranked by expected effect
on the hidden score.

  python3 dev/failure_map.py RUN_DIR [RUN_DIR ...] > failure_map.md
A later run directory overrides an earlier one for the same task.
"""
import glob
import json
import os
import sys

DISCIPLINE = {
    **dict.fromkeys(["backfeed-energization-reply", "data-hall-device-takeoff", "division-26-specifications",
                     "lv-cable-sizing", "mv-conveyance-study", "permission-to-operate-memo",
                     "pre-application-capacity-response", "solar-supplemental-review",
                     "solar-witness-test-package"], "electrical"),
    **dict.fromkeys(["cooling-water-flush-plan", "data-hall-mep-routing", "data-hall-mep-routing-offset",
                     "fire-solve-convergence", "fire-test-validation-memo", "heat-rejection-life-cycle-cost",
                     "les-mesh-resolution"], "mechanical"),
    **dict.fromkeys(["data-center-site-model", "emergency-spillway-check", "engineers-estimate-check",
                     "fill-compaction-acceptance", "footing-settlement-verification", "foundation-strategy",
                     "frame-extension-method", "landscape-sheet-revision", "shoring-design-verification"], "civil"),
    **dict.fromkeys(["eor-review-corrections", "roof-deck-design", "seismic-diaphragm-shear",
                     "wind-diaphragm-shear"], "structural"),
}
HIDDEN = {"mechanical": 23, "electrical": 18, "civil": 9, "structural": 6}


def weights() -> dict:
  dev = {d: sum(1 for v in DISCIPLINE.values() if v == d) for d in HIDDEN}
  return {t: HIDDEN[d] / 56 / dev[d] for t, d in DISCIPLINE.items()}


def flat(x, p="", out=None):
  out = {} if out is None else out
  if isinstance(x, dict):
    for k, v in x.items():
      flat(v, f"{p}.{k}" if p else k, out)
  elif not isinstance(x, list):
    out[p] = x
  return out


def find(f: dict, *names):
  for k, v in f.items():
    if k.split(".")[-1] in names and v is not None:
      return v
  return None


def classify(trial: str) -> dict:
  name = os.path.basename(trial.rstrip("/")).split("__")[0]
  row = {"task": name, "discipline": DISCIPLINE.get(name, "?"), "score": None, "cause": "", "detail": ""}
  try:
    res = json.load(open(os.path.join(trial, "result.json")))
  except Exception:
    row.update(cause="RUNNING")
    return row
  exc = (res.get("exception_info") or {}).get("exception_type")
  reward = ((res.get("verifier_result") or {}).get("rewards") or {}).get("reward")
  row["score"] = reward
  if reward is None:
    row.update(cause="NOT_RUN" if exc else "NO_GRADE", detail=exc or "")
    return row
  f = {}
  for fn in ("metrics.json", "grade.json"):
    try:
      flat(json.load(open(os.path.join(trial, "verifier", fn))), out=f)
    except Exception:
      pass
  valid = find(f, "valid")
  status = find(f, "exec_status", "verdict")
  voided = find(f, "register_voided", "voided")
  recall = find(f, "register_recall_hard", "recall_hard")
  hard = find(f, "hard_pass_rate", "physical_hard_pass_rate")
  if valid == 0 or (isinstance(status, str) and status.upper().startswith(("ERR", "EXTRACTION"))):
    row.update(cause="INVALID_FILE", detail=str(find(f, "reason") or status or find(f, "gate_errors") or "")[:120])
  elif voided in (True, "true", 1):
    row.update(cause="REGISTER_VOIDED", detail=f"precision {find(f, 'register_precision', 'precision')}")
  elif isinstance(recall, (int, float)) and recall < 0.5:
    row.update(cause="REGISTER_RECALL", detail=f"recall_hard {recall:.2f}, hard pass {hard}")
  elif isinstance(hard, (int, float)) and hard < 1:
    row.update(cause="HARD_FAIL", detail=f"hard pass rate {hard:.2f}, recall {recall}")
  elif hard is None and recall is None:
    row.update(cause="JUDGED_OR_OTHER", detail="rubric-graded or no constraint metrics")
  else:
    row.update(cause="PASSING_HARD", detail=f"G reached; optimisation {find(f, 'objective', 'O_prime')}")
  return row


def main(runs):
  rows = {}
  for run in runs:
    for trial in sorted(glob.glob(os.path.join(run, "attempt*", "jobs", "*", "*__*/"))):  # later attempts retry faults
      r = classify(trial)
      if r["cause"] not in ("RUNNING", "NOT_RUN") or r["task"] not in rows:
        rows[r["task"]] = r
  w = weights()
  graded = [r for r in rows.values() if isinstance(r["score"], (int, float))]
  print(f"# Failure map ({len(graded)} graded of {len(rows)} tasks)\n")
  if graded:
    mean = sum(r["score"] for r in graded) / len(graded)
    wmean = sum(r["score"] * w.get(r["task"], 0) for r in graded) / max(1e-9, sum(w.get(r["task"], 0) for r in graded))
    print(f"Mean {mean:.3f}; hidden-set-weighted mean {wmean:.3f}\n")
  print("| Cause | Tasks | Weighted lost score |\n|---|---|---|")
  causes = {}
  for r in rows.values():
    lost = (1 - (r["score"] or 0)) * w.get(r["task"], 0)
    c = causes.setdefault(r["cause"], [0, 0.0])
    c[0] += 1
    c[1] += lost
  for c, (n, lost) in sorted(causes.items(), key=lambda x: -x[1][1]):
    print(f"| {c} | {n} | {lost:.3f} |")
  print("\n| Task | Discipline | Score | Cause | Detail |\n|---|---|---|---|---|")
  for r in sorted(rows.values(), key=lambda r: (r["discipline"], r["score"] if r["score"] is not None else -1)):
    s = "-" if r["score"] is None else f"{r['score']:.3f}"
    print(f"| {r['task']} | {r['discipline']} | {s} | {r['cause']} | {r['detail']} |")


if __name__ == "__main__":
  main(sys.argv[1:])
