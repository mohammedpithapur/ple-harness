"""Summarise one or more eval runs for tuning and the Writeup.

  python3 dev/report.py ~/ple/runs/<run> [<run> ...] [--detail]

Per task: score, status, minutes, tokens, cost at the gpt-oss-120b list price
(what the same tokens would cost on the submitted model), the pipeline's phase
log, and with --detail the tail of the grader's output.
"""
import glob
import json
import os
import sys

PRICE_IN, PRICE_OUT = 0.09, 0.36  # USD per million tokens, gpt-oss-120b


def tok(t, *names):
  for n in names:
    if isinstance(t, dict) and isinstance(t.get(n), (int, float)):
      return t[n]
  return 0


def main(argv):
  detail = "--detail" in argv
  runs = [a for a in argv if not a.startswith("--")]
  total_score = total_cost = n = 0
  for run in runs:
    run = os.path.expanduser(run)
    path = os.path.join(run, "results.json")
    if not os.path.exists(path):
      print(f"{run}: no results.json (still running or interrupted)")
      continue
    res = json.load(open(path))
    print(f"\n### {os.path.basename(run)}  model={res.get('model')}  judge={res.get('judge_model')}"
          f"  mean={res.get('score')}")
    for t in res.get("tasks", []):
      tk = t.get("tokens") or {}
      tin = tok(tk, "input", "input_tokens", "prompt_tokens", "prompt")
      tout = tok(tk, "output", "output_tokens", "completion_tokens", "completion")
      cost = tin / 1e6 * PRICE_IN + tout / 1e6 * PRICE_OUT
      mins = (t.get("seconds") or 0) / 60
      print(f"{t['id']:36s} score={t.get('score', 0):.3f} {t.get('status', '')[:30]:30s}"
            f" {mins:6.1f} min  in={tin:>10,} out={tout:>9,}  ~${cost:.3f}")
      if t.get("measured"):
        total_score += t.get("score", 0)
        total_cost += cost
        n += 1
      trial = os.path.join(run, t.get("trial", "")) if t.get("trial") else ""
      if not trial or not os.path.isdir(trial):
        continue
      for log in glob.glob(os.path.join(trial, "agent", "*.txt")):
        for line in open(log, errors="replace"):
          if "[pipeline]" in line or "model call failed" in line:
            print("    " + line.split("harness: ", 1)[-1].rstrip()[:170])
      if detail:
        out = os.path.join(trial, "verifier", "test-stdout.txt")
        if os.path.exists(out):
          lines = open(out, errors="replace").read().splitlines()
          print("    --- grader (last 25 lines) ---")
          for line in lines[-25:]:
            print("    | " + line[:170])
  if n:
    print(f"\n{n} measured task(s): mean score {total_score / n:.3f},"
          f" mean cost ~${total_cost / n:.3f}/task at gpt-oss-120b prices")


if __name__ == "__main__":
  main(sys.argv[1:])
