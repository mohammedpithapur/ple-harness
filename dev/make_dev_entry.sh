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
if [ "$MODE" = single ]; then sed -i 's/^name: .*/name: single-loop-baseline/; s/^env:/env:\n  PLE_MODE: "single"/' submission.yaml; fi
if [ -n "$BUDGET" ]; then sed -i "s/^env:/env:\n  PLE_BUDGET_SEC: \"${BUDGET}\"/" submission.yaml; fi
# A/B arms: EXTRA_ENV="PLE_CONTRACT=0 PLE_REGLINT=0" sets feature switches
for kv in ${EXTRA_ENV:-}; do sed -i "s/^env:/env:\n  ${kv%%=*}: \"${kv#*=}\"/" submission.yaml; done
if [ -n "${MIN_INTERVAL:-}" ]; then sed -i "s/^env:/env:\n  MODEL_MIN_INTERVAL_SEC: \"${MIN_INTERVAL}\"/" submission.yaml; fi
git init -q
git add -A
git -c user.name=dev -c user.email=dev@local commit -qm "local dev copy"
echo "DEV-ENTRY-READY at $DEST (model ${MODEL}, mode ${MODE}, budget ${BUDGET:-full})"
