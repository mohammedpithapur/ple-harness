#!/usr/bin/env bash
# Build a LOCAL-ONLY copy of this entry that calls NVIDIA's free endpoint instead of the
# google-cloud proxy. The committed submission.yaml is never touched.
#   dev/make_dev_entry.sh [dest] [model] [mode] [budget_sec]
#     mode: pipeline (default) or single (ablation baseline)
#     budget_sec: cap the harness's own time per task (default: the task's full 6 h)
#   MIN_INTERVAL=5 dev/make_dev_entry.sh ...   keep 5 s between one task's model calls (shared free tiers)
#   EXTRA_ENV="PLE_CONTRACT=0" dev/make_dev_entry.sh ...   an A/B arm with a feature switched off
set -euo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
DEST="${1:-$HOME/ple-dev}"
MODEL="${2:-nvidia/nemotron-3.5-super-vl-120b-a12b}"
MODE="${3:-pipeline}"
BUDGET="${4:-}"
rm -rf "$DEST"; mkdir -p "$DEST"
git -C "$SRC" archive HEAD | tar -x -C "$DEST"
cd "$DEST"
sed -i "s#^model_api:.*#model_api: openai-compatible/${MODEL}\nmodel_base_url: https://integrate.api.nvidia.com/v1#" submission.yaml
# Replace existing keys. Duplicate YAML keys can silently defeat an ablation.
python3 - "$MODE" "$BUDGET" <<'PYCONFIG'
import json, os, re, sys
from pathlib import Path

mode, budget = sys.argv[1:]
p = Path("submission.yaml")
lines = p.read_text().splitlines()
env_start = lines.index("env:") + 1
updates = {}
if mode == "single":
    lines = ["name: single-loop-baseline" if line.startswith("name:") else line for line in lines]
    updates["PLE_MODE"] = "single"
if budget:
    updates["PLE_BUDGET_SEC"] = budget
for kv in os.getenv("EXTRA_ENV", "").split():
    key, sep, value = kv.partition("=")
    if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", key):
        raise SystemExit("Invalid EXTRA_ENV key")
    updates[key] = value
if os.getenv("MIN_INTERVAL"):
    updates["MODEL_MIN_INTERVAL_SEC"] = os.environ["MIN_INTERVAL"]
# The checked-in env mapping is flat. Refuse unexpected layouts rather than
# leaving two definitions for an overridden key.
end = next((i for i in range(env_start, len(lines))
            if lines[i] and not lines[i].startswith((" ", "#"))), len(lines))
keep = []
for line in lines[env_start:end]:
    if line.strip() and not line.lstrip().startswith("#"):
        match = re.match(r"^  ([A-Za-z_]\w*):", line)
        if not match:
            raise SystemExit("Unexpected submission.yaml env format")
        if match[1] in updates:
            continue
    keep.append(line)
lines[env_start:end] = keep + [f"  {k}: {json.dumps(v)}" for k, v in updates.items()]
p.write_text("\n".join(lines) + "\n")
PYCONFIG
git init -q
git add -A
git -c user.name=dev -c user.email=dev@local commit -qm "local dev copy"
echo "DEV-ENTRY-READY at $DEST (model ${MODEL}, mode ${MODE}, budget ${BUDGET:-full})"
