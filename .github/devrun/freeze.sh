#!/usr/bin/env bash
set -euo pipefail
src=$1
dst=$2
test ! -e "$dst"
test "$(git -C "$src" rev-parse 'HEAD^{tree}')" = 91c333142cd2478965fde6e48c0ab7684c0c5581
git clone -q --no-local --depth 1 "$src" "$dst"
cd "$dst"
sed -i 's|^model_api: google-cloud/gemini-4-neon$|model_api: openai-compatible/nvidia/nemotron-3.5-super-vl-120b-a12b\nmodel_base_url: https://integrate.api.nvidia.com/v1|; /^env:$/a\  PLE_BUDGET_SEC: "16200"\n  MODEL_MIN_INTERVAL_SEC: "0"' submission.yaml
grep -qx '  PLE_BUDGET_SEC: "16200"' submission.yaml
grep -qx 'model_api: openai-compatible/nvidia/nemotron-3.5-super-vl-120b-a12b' submission.yaml
git -c user.name=dev -c user.email=dev@local commit -qam "Freeze development model and hosted time budget"
