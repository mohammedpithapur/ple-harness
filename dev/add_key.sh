#!/usr/bin/env bash
# Store one more NVIDIA API key on this VM without it appearing on screen or in history.
#   bash ~/ple-harness/dev/add_key.sh
# Then: bash ~/ple-harness/dev/prep_env.sh ~/secrets/local.env nvidia/nemotron-3-ultra-550b-a55b
set -euo pipefail
f="$HOME/secrets/local.env"
n=2; while grep -q "^NVIDIA_API_KEY_${n}=" "$f" 2>/dev/null; do n=$((n+1)); done
read -r -s -p "Paste NVIDIA key #$n (input hidden), then Enter: " key; echo
[[ "$key" == nvapi-* ]] || { echo "That does not look like an NVIDIA key (nvapi-...); nothing saved."; exit 1; }
grep -q "$key" "$f" && { echo "That key is already saved; nothing changed."; exit 1; }
printf 'NVIDIA_API_KEY_%s=%s\n' "$n" "$key" >> "$f"; chmod 600 "$f"
code=$(curl -s -o /dev/null -w '%{http_code}' https://integrate.api.nvidia.com/v1/chat/completions \
  -H "Authorization: Bearer $key" -H 'Content-Type: application/json' \
  -d '{"model":"nvidia/nemotron-3.5-super-vl-120b-a12b","messages":[{"role":"user","content":"ok"}],"max_tokens":5}')
echo "Saved as NVIDIA_API_KEY_$n. Test call: HTTP $code (200 = works)."
