#!/usr/bin/env bash
# Runs one public dev task with the official kit. The repository is public, so nothing from the task is printed:
# all output goes to files, which are encrypted before they leave this machine. Only status lines are plain text.
set -u
HARNESS_SHA=0462be1bebbe0926eba455fe7c0a2a9802cfd632
KIT_SHA=5cf736f
W=$HOME/work; L=$W/logs; mkdir -p "$L" "$W/up"; S=$W/status.txt; : > "$S"
CERT=$PWD/.github/devrun/cert.pem
say() { echo "$(date -u +%FT%TZ) $*" | tee -a "$S"; }
publish() {  # push status + any encrypted parts to the results branch, retrying around the other jobs
  local d=$W/pub; rm -rf "$d"
  for i in 1 2 3 4 5 6 7 8; do
    rm -rf "$d"; git clone -q --depth 1 -b devrun-results "https://x-access-token:${GH_PUSH}@github.com/${GITHUB_REPOSITORY}" "$d" 2>/dev/null || { sleep 10; continue; }
    mkdir -p "$d/$GITHUB_RUN_NUMBER/$TASK"; cp "$S" "$d/$GITHUB_RUN_NUMBER/$TASK/"; cp "$W"/up/* "$d/$GITHUB_RUN_NUMBER/$TASK/" 2>/dev/null
    git -C "$d" add -A; git -C "$d" -c user.name=devrun -c user.email=devrun@local commit -q -m "$TASK $1"
    git -C "$d" push -q 2>/dev/null && return 0; sleep $((RANDOM % 25 + 5))
  done; echo "publish failed"
}
free() { df -BG --output=avail "$1" | tail -1 | tr -dc 0-9; }
say "start disk before: / $(free /)G"
sudo rm -rf /usr/share/dotnet /usr/local/lib/android /opt/ghc /usr/local/.ghcup /opt/hostedtoolcache /usr/share/swift /usr/local/share/boost /usr/local/share/powershell /opt/az /opt/google /opt/microsoft /usr/lib/jvm /usr/lib/google-cloud-sdk 2>/dev/null
sudo docker system prune -af >/dev/null 2>&1
if mountpoint -q /mnt && [ "$(free /mnt)" -gt "$(free /)" ]; then
  sudo systemctl stop docker.socket docker containerd
  for x in docker containerd; do sudo mkdir -p /mnt/$x /var/lib/$x; sudo mount --bind /mnt/$x /var/lib/$x; done
  sudo systemctl start containerd docker; fi
say "disk after cleanup: / $(free /)G, docker $(sudo df -BG --output=avail /var/lib/docker | tail -1 | tr -dc 0-9)G, cpus $(nproc), mem $(free_mem=$(awk '/MemTotal/{print int($2/1048576)}' /proc/meminfo); echo $free_mem)G, docker $(docker version -f '{{.Server.Version}}' 2>/dev/null)"
curl -LsSf https://astral.sh/uv/install.sh 2>/dev/null | sh >> "$L/setup.log" 2>&1; export PATH=$HOME/.local/bin:$PATH
uv tool install harbor==0.20.0 --with websockets >> "$L/setup.log" 2>&1 && say "harbor ok" || say "harbor FAILED"
git clone -q https://github.com/google-research/ple "$W/ple" && git -C "$W/ple" checkout -q $KIT_SHA && (cd "$W/ple" && uv sync -q >> "$L/setup.log" 2>&1) && say "kit ok" || say "kit FAILED"
git clone -q "https://github.com/${GITHUB_REPOSITORY}" "$W/h" && git -C "$W/h" checkout -q $HARNESS_SHA && MIN_INTERVAL=9 bash "$W/h/dev/make_dev_entry.sh" "$W/entry" z-ai/glm-5.3-flash pipeline >> "$L/setup.log" 2>&1 && say "entry ok" || say "entry FAILED"
[ -n "${HF_TOKEN:-}" ] || say "secret HF_TOKEN missing"; [ -n "${NVIDIA_KEYS:-}" ] || say "secret NVIDIA_KEYS missing"
if [ -z "${HF_TOKEN:-}" ] || [ -z "${NVIDIA_KEYS:-}" ]; then say "END no-secrets"; publish "no secrets"; exit 0; fi
NVIDIA_KEYS=$(echo "$NVIDIA_KEYS" | tr -s ' \n\r;,' ',' | sed 's/^,//;s/,$//'); K1=${NVIDIA_KEYS%%,*}
( umask 077; printf 'MODEL_API_KEY=%s\nJUDGE_API_KEY=%s\nJUDGE_BASE_URL=https://integrate.api.nvidia.com/v1\nJUDGE_MODEL=nvidia/nemotron-3-ultra-550b-a55b\nHF_TOKEN=%s\n' "$NVIDIA_KEYS" "$K1" "$HF_TOKEN" > "$W/local.env" )
code=$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $HF_TOKEN" -L https://huggingface.co/datasets/google/physical-engineerings-last-exam/resolve/main/README.md); say "dataset access http=$code"
key() { curl -s -m 60 -o /dev/null -w '%{http_code}' https://integrate.api.nvidia.com/v1/chat/completions -H "Authorization: Bearer $1" -H 'Content-Type: application/json' -d '{"model":"z-ai/glm-5.3-flash","messages":[{"role":"user","content":"ok"}],"max_tokens":5}'; }
say "model keys http=$(for k in ${NVIDIA_KEYS//,/ }; do key "$k"; printf ' '; done)"
publish started
for i in 1 2 3 4 5; do c=$(key "$K1"); [ "$c" = 200 ] && break; [ $i = 5 ] && { say "END model-refused http=$c"; publish refused; exit 0; }; sleep 420; done
cd "$W/ple"; t0=$(date +%s)
timeout -s INT -k 180 318m uv run python eval/run.py "$W/entry" --env-file "$W/local.env" --trials 1 --attempts 2 --out "$W/out" --tasks "$TASK" > "$L/run.log" 2>&1; rc=$?
n429=$(find "$W/out" -name verify-gated-engineer.txt -exec cat {} + 2>/dev/null | grep -acE "rate limited \(429\)|Error code: 429")
rew=$(python3 -c "import json;print(json.load(open('$W/out/artifacts/manifest.json'))['tasks']['$TASK'].get('reward'))" 2>/dev/null || echo none)
say "run rc=$rc min=$(( ($(date +%s)-t0)/60 )) reward=$rew 429s=$n429 disk-left=$(free /)G"
rm -f "$W/local.env"; cd "$W"
tar cz --ignore-failed-read --exclude='*.sock' out logs 2>/dev/null | openssl cms -encrypt -binary -stream -aes-256-cbc -outform DER -out "$W/all.cms" "$CERT" && split -b 90m -d all.cms up/out.cms.
say "END done, encrypted $(du -m all.cms | cut -f1)M"; publish done
