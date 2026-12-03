#!/usr/bin/env bash
# Build a LOCAL-ONLY copy of this entry that calls NVIDIA's free endpoint instead of the
# google-cloud proxy. The committed submission.yaml is never touched.
#   dev/make_dev_entry.sh [dest] [model]
set -euo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
DEST="${1:-$HOME/ple-dev}"
MODEL="${2:-nvidia/nemotron-3.5-super-vl-120b-a12b}"
rm -rf "$DEST"; mkdir -p "$DEST"
git -C "$SRC" archive HEAD | tar -x -C "$DEST"
cd "$DEST"
sed -i "s#^model_api:.*#model_api: openai-compatible/${MODEL}\nmodel_base_url: https://integrate.api.nvidia.com/v1#" submission.yaml
git init -q
git add -A
git -c user.name=dev -c user.email=dev@local commit -qm "local dev copy"
echo "DEV-ENTRY-READY at $DEST (model ${MODEL})"
