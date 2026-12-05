#!/usr/bin/env bash
# Derive the kit's env-file entries from the NVIDIA key you already saved in ~/secrets/local.env.
# Never prints a key. Safe to run more than once.
set -euo pipefail
f="${1:-$HOME/secrets/local.env}"
JUDGE="${2:-nvidia/nemotron-3.5-super-vl-120b-a12b}"
K="$(grep '^NVIDIA_API_KEY=' "$f" | head -1 | cut -d= -f2-)"
[ -n "$K" ] || { echo "NVIDIA_API_KEY missing in $f"; exit 1; }
# extra keys (NVIDIA_API_KEY_2, _3, ...) join the builder's pool; the judge keeps one key
POOL="$K"
for extra in $(grep -E '^NVIDIA_API_KEY_[0-9]+=' "$f" | cut -d= -f2-); do POOL="$POOL,$extra"; done
sed -i '/^HF_TOKEN=$/d;/^MODEL_API_KEY=/d;/^JUDGE_/d' "$f"
{
  printf 'MODEL_API_KEY=%s\n' "$POOL"
  printf 'JUDGE_API_KEY=%s\n' "$K"
  printf 'JUDGE_BASE_URL=https://integrate.api.nvidia.com/v1\n'
  printf 'JUDGE_MODEL=%s\n' "$JUDGE"
} >> "$f"
chmod 600 "$f"
echo "ENV-READY ($(wc -l < "$f") lines in $f; builder keys: $(echo "$POOL" | tr ',' '\n' | grep -c .))"
