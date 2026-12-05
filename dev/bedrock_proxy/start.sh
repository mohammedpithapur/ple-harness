#!/usr/bin/env bash
# DEV ONLY. Serve claude-opus-5-5 from Amazon Bedrock on 0.0.0.0:4000 (same names as kit/model_proxy).
#   set -a; source ~/secrets/aws.env; set +a     # AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_REGION_NAME, BEDROCK_OPUS_ID, MODEL_PROXY_KEY
#   dev/bedrock_proxy/start.sh &
set -euo pipefail
: "${AWS_ACCESS_KEY_ID:?}" "${AWS_SECRET_ACCESS_KEY:?}" "${AWS_REGION_NAME:?}" "${BEDROCK_OPUS_ID:?}" "${MODEL_PROXY_KEY:?}"
export BEDROCK_OPUS_MODEL="bedrock/${BEDROCK_OPUS_ID}"
cd "$(dirname "$0")"
exec uv run --no-project --python 3.11 --with 'litellm[proxy]==1.90.0' --with boto3 litellm \
  --config config.yaml --host "${MODEL_PROXY_HOST:-0.0.0.0}" --port "${MODEL_PROXY_PORT:-4000}"
