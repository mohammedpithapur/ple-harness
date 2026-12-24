#!/usr/bin/env bash
# Runs one public dev task with the official kit. The repository is public, so nothing from the task is printed:
# all output goes to files, which are encrypted before they leave this machine. Only status lines are plain text.
set -u
HARNESS_SHA=3078fbe891facf41ba2ec11537f6af9f6799a5cf
MODEL=nvidia/nemotron-3.5-super-vl-120b-a12b
JOB=$TASK; ARM=A; case "$TASK" in *@*) ARM=${TASK##*@}; TASK=${TASK%@*};; esac   # A = submitted settings; B = + PLE_BASIS; C = 200k-token memory; D = C + PLE_LOOKAGAIN + PLE_DRAFTBY; E = D + PLE_CITEFIX; S = submission.yaml as committed (from Dec 23 11:00 IST; arms A-E are no longer reproducible with this SHA)
EXTRA=""; OFF=""; CTX=40000; case $ARM in B) EXTRA="PLE_BASIS=1";; C) CTX=200000;; D) CTX=200000; EXTRA="PLE_LOOKAGAIN=1 PLE_DRAFTBY=1";; S) CTX=200000;; F|G) CTX=200000;; N) CTX=200000; OFF="PLE_READERS PLE_REGISTRAR";; W) CTX=200000; EXTRA="PLE_READERS=1 PLE_AUDIT=1 PLE_SHAPE=1";; U) CTX=200000; EXTRA="PLE_AUDIT=1";; R) CTX=200000; EXTRA="PLE_READERS=1";; E) CTX=200000; EXTRA="PLE_LOOKAGAIN=1 PLE_DRAFTBY=1 PLE_CITEFIX=1";; esac
KIT_SHA=5cf736f
W=$HOME/work; L=$W/logs; mkdir -p "$L" "$W/up"; S=$W/status.txt; : > "$S"
CERT=$PWD/.github/devrun/cert.pem
say() { echo "$(date -u +%FT%TZ) $*" | tee -a "$S"; }
publish() {  # each job owns one branch with one commit: no contention with the other jobs, nothing large to clone
  local d=$W/pub i; rm -rf "$d"; mkdir -p "$d"; cp "$S" "$d/"; cp "$W"/up/* "$d/" 2>/dev/null
  git -C "$d" init -q -b x; git -C "$d" add -A; git -C "$d" -c user.name=devrun -c user.email=devrun@local commit -q -m "$JOB $1"
  for i in 1 2 3 4 5 6 7 8; do
    git -C "$d" push -q -f "https://x-access-token:${GH_PUSH}@github.com/${GITHUB_REPOSITORY}" "x:refs/heads/devrun-out/$GITHUB_RUN_NUMBER/${JOB/@/-ARM-}" 2>/dev/null && return 0
    sleep $((RANDOM % 25 + 5)); done; echo "publish failed"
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
git clone -q "https://github.com/${GITHUB_REPOSITORY}" "$W/h" && git -C "$W/h" checkout -q $HARNESS_SHA && EXTRA_ENV="$EXTRA" MIN_INTERVAL=6 bash "$W/h/dev/make_dev_entry.sh" "$W/entry" $MODEL pipeline >> "$L/setup.log" 2>&1 && sed -i "s/COMPACT_AT_TOKENS: .*/COMPACT_AT_TOKENS: \"$CTX\"/" "$W/entry/submission.yaml" && for x in $OFF; do sed -i "s/^  $x: .*/  $x: \"0\"/" "$W/entry/submission.yaml"; done && git -C "$W/entry" -c user.name=d -c user.email=d@l commit -qam ctx --allow-empty && say "entry ok readers=$(grep -c "PLE_READERS: \"1\"" "$W/entry/submission.yaml") ctx=$CTX extra=[$EXTRA] arm=$ARM model=$MODEL basis=$(grep -c PLE_BASIS "$W/entry/submission.yaml")" || say "entry FAILED"
[ -n "${HF_TOKEN:-}" ] || say "secret HF_TOKEN missing"; [ -n "${NVIDIA_KEYS:-}" ] || say "secret NVIDIA_KEYS missing"
if [ -z "${HF_TOKEN:-}" ] || [ -z "${NVIDIA_KEYS:-}" ]; then say "END no-secrets"; publish "no secrets"; exit 0; fi
NVIDIA_KEYS=$(echo "$NVIDIA_KEYS" | tr -s ' \n\r;,' ',' | sed 's/^,//;s/,$//'); K1=$(echo "$NVIDIA_KEYS" | tr ',' '\n' | sed -n "$(( $(printf '%s' "$JOB" | cksum | cut -d' ' -f1) % $(echo "$NVIDIA_KEYS" | tr ',' '\n' | grep -c .) + 1 ))p")
( umask 077; printf 'MODEL_API_KEY=%s\nJUDGE_API_KEY=%s\nJUDGE_BASE_URL=https://integrate.api.nvidia.com/v1\nJUDGE_MODEL=nvidia/nemotron-3.5-super-vl-120b-a12b\nHF_TOKEN=%s\n' "$NVIDIA_KEYS" "$K1" "$HF_TOKEN" > "$W/local.env" )
code=$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $HF_TOKEN" -L https://huggingface.co/datasets/google/physical-engineerings-last-exam/resolve/main/README.md); say "dataset access http=$code"
key() { curl -s -m 90 -o /dev/null -w '%{http_code}' https://integrate.api.nvidia.com/v1/chat/completions -H "Authorization: Bearer $1" -H 'Content-Type: application/json' -d '{"model":"'$MODEL'","messages":[{"role":"user","content":"ok"}],"max_tokens":5}'; }
say "model keys http=$(for k in ${NVIDIA_KEYS//,/ }; do key "$k"; printf ' '; done)"
publish started
for i in 1 2 3 4 5; do c=$(key "$K1"); [ "$c" = 200 ] && break; [ $i = 5 ] && { say "END model-refused http=$c"; publish refused; exit 0; }; sleep 420; done
cd "$W/ple"; t0=$(date +%s)
( while sleep 2700; do say "alive min=$(( ($(date +%s)-t0)/60 )) mem-free=$(awk '/MemAvailable/{print int($2/1048576)}' /proc/meminfo)G disk=$(free /)G turns=$(find "$W/out" "$W/ple" -name verify-gated-engineer.txt -newermt @$t0 -exec cat {} + 2>/dev/null | wc -l) containers=$(docker ps -q | wc -l)"; publish alive; done ) & BEAT=$!
timeout -s INT -k 180 332m uv run python eval/run.py "$W/entry" --env-file "$W/local.env" --trials 1 --attempts 2 --out "$W/out" --tasks "$TASK" > "$L/run.log" 2>&1; rc=$?
n429=$(find "$W/out" -name verify-gated-engineer.txt -exec cat {} + 2>/dev/null | grep -acE "rate limited \(429\)|Error code: 429")
rew=$(python3 -c "import json;print(json.load(open('$W/out/artifacts/manifest.json'))['tasks']['$TASK'].get('reward'))" 2>/dev/null || echo none)
grep -rahoE "work: done|look [0-9]: (start, [a-z]+, [0-9]+ min|skipped, -?[0-9]+ min to spare)|work-look\+[0-9]: done|draft: reminder at [0-9]+ %, missing [0-9]+|thin gate [0-9]: [0-9]+ defect|citations: [0-9]+ file|registrar: [0-9 +]+row|registrar: pass skipped|audit [0-9]: ([0-9 +]+finding|skipped, [a-z0-9 ]+)|readers: [0-9 +]+finding|early gate: [0-9]+ urgent of [0-9]+" "$W/out" --include=verify-gated-engineer.txt 2>/dev/null | awk '!x[$0]++' | head -22 >> "$S"; say "memory cuts=$(grep -rah 'context: cut' "$W/out" --include=verify-gated-engineer.txt 2>/dev/null | wc -l) rewrites=$(grep -rah 'context: replaced' "$W/out" --include=verify-gated-engineer.txt 2>/dev/null | wc -l)"
say "run rc=$rc min=$(( ($(date +%s)-t0)/60 )) reward=$rew 429s=$n429 disk-left=$(free /)G"
kill $BEAT 2>/dev/null; sleep 2; rm -f "$W/local.env"; cd "$W"
tar cz --ignore-failed-read --exclude='*.sock' --exclude='out/tasks/*/environment' out logs 2>/dev/null | openssl cms -encrypt -binary -stream -aes-256-cbc -outform DER -out "$W/all.cms" "$CERT" && split -b 90m -d all.cms up/out.cms.
say "END done, encrypted $(du -m all.cms | cut -f1)M"; publish done
