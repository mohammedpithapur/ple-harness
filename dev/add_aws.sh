#!/usr/bin/env bash
# Store AWS Bedrock credentials on the VM with hidden input (never echoed), then make one
# tiny Opus call through the dev proxy to prove the chain works. Writes ~/secrets/aws.env (600).
set -euo pipefail
mkdir -p ~/secrets; F=~/secrets/aws.env
read -rp  "AWS region (e.g. us-east-1): " REGION
read -rsp "AWS access key ID: " AK; echo
read -rsp "AWS secret access key: " SK; echo
read -rp  "Bedrock Opus model/inference-profile ID (from the Bedrock console): " MID
umask 077
{ echo "AWS_ACCESS_KEY_ID=$AK"; echo "AWS_SECRET_ACCESS_KEY=$SK"; echo "AWS_REGION_NAME=$REGION";
  echo "BEDROCK_OPUS_ID=$MID"; echo "MODEL_PROXY_KEY=$(openssl rand -hex 24)"; echo "MODEL_PROXY_URL=http://localhost:4000"; } > "$F"
chmod 600 "$F"; echo "saved $F"
set -a; source "$F"; set +a
"$(dirname "$0")/bedrock_proxy/start.sh" > ~/bedrock_proxy.log 2>&1 &
P=$!; for i in $(seq 1 60); do curl -s -o /dev/null localhost:4000/health/liveliness && break; sleep 2; done
curl -s -m 120 localhost:4000/v1/chat/completions -H "Authorization: Bearer $MODEL_PROXY_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"claude-opus-5-5","messages":[{"role":"user","content":"Reply with the word OK."}],"max_tokens":2000,"reasoning_effort":"low"}' \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); print("OPUS TEST:", (d.get("choices") or [{}])[0].get("message",{}).get("content") or d.get("error"))'
kill $P 2>/dev/null || true
