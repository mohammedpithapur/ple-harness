#!/usr/bin/env bash
# Runs one public dev task with the official kit. The repository is public, so nothing from the task is printed:
# all output goes to files, which are encrypted before they leave this machine. Only status lines are plain text.
set -u
set -o pipefail
umask 077
[[ "${GITHUB_ACTIONS:-}/${PLE_RUNNER_KIND:-}" == true/github-hosted ]] || exit 2
job_start=$(date +%s)
HARNESS_TREE=5307bf7c0ccd5059158884ec8f4ecfbd1222c51b
MODEL=nvidia/nemotron-3.5-super-vl-120b-a12b
JOB=$TASK
[[ "$JOB" =~ ^[a-z0-9-]+@FEASIBILITY31$ ]] || exit 2
ARM=${TASK##*@}
TASK=${TASK%@*}
CTX=200000
OFF=""
EXTRA="PLE_ENFORCE=1 PLE_RETRIEVE=1 PLE_ROUTER=1 PLE_SPECIALISTS=1 PLE_MEMORY=1 PLE_AUTO_MEMORY=1 PLE_SEMANTIC=1 PLE_REPAIR=1 PLE_DELIVER=0 PLE_PLAYBOOK=0 PLE_COMBINED_REVIEW=0 PLE_KIT=1 PLE_SAFE_ALIAS=0"
KIT_SHA=5cf736f
W=$HOME/work; L=$W/logs; mkdir -p "$L" "$W/up"; S=$W/status.txt; : > "$S"
CERT=$PWD/.github/devrun/cert-v2.pem
expected=$(cat .github/devrun/cert-v2.sha256) || exit 2
actual=$(openssl x509 -in "$CERT" -noout -fingerprint -sha256 | cut -d= -f2) || exit 2
[[ -n "$expected" && "$expected" == "$actual" ]] || exit 2
openssl x509 -in "$CERT" -checkend 86400 -noout || exit 2
printf 'preflight' | openssl cms -encrypt -binary -stream -aes-256-cbc -outform DER -out /dev/null "$CERT" || exit 2
cleanup_queue() {
  rm -f "$W/local.env"
  if [[ -n "${relay_pid:-}" ]]; then
    kill "$relay_pid" 2>/dev/null || true
    wait "$relay_pid" 2>/dev/null || true
  fi
}
trap cleanup_queue EXIT
say() { echo "$(date -u +%FT%TZ) $*" | tee -a "$S"; }
publish() {  # each job owns one branch with one commit: no contention with the other jobs, nothing large to clone
  local d=$W/pub i; rm -rf "$d"; mkdir -p "$d"; cp "$S" "$d/"; cp "$W"/up/* "$d/" 2>/dev/null
  git -C "$d" init -q -b x; git -C "$d" add -A; git -C "$d" -c user.name=devrun -c user.email=devrun@local commit -q -m "$JOB $1"
  for i in 1 2 3 4 5 6 7 8; do
    git -C "$d" push -q -f "https://x-access-token:${GH_PUSH}@github.com/${GITHUB_REPOSITORY}" "x:refs/heads/devrun-panel-out/$GITHUB_RUN_ID/$GITHUB_RUN_ATTEMPT/${JOB/@/-ARM-}" 2>/dev/null && return 0
    sleep $((RANDOM % 25 + 5)); done; echo "publish failed"; return 1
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
uv tool install harbor==0.20.0 --with websockets >> "$L/setup.log" 2>&1 && say "harbor ok" || { say "harbor FAILED"; exit 1; }
git clone -q https://github.com/google-research/ple "$W/ple" && git -C "$W/ple" checkout -q $KIT_SHA && (cd "$W/ple" && uv sync -q >> "$L/setup.log" 2>&1) && say "kit ok" || { say "kit FAILED"; exit 1; }
git clone -q --depth 1 --single-branch -b experiment/feasibility31 "https://github.com/${GITHUB_REPOSITORY}" "$W/h" &&
test "$(git -C "$W/h" rev-parse 'HEAD^{tree}')" = "$HARNESS_TREE" && EXTRA_ENV="$EXTRA" MIN_INTERVAL=0 bash "$W/h/dev/make_dev_entry.sh" "$W/entry" $MODEL pipeline >> "$L/setup.log" 2>&1 && sed -i "s/COMPACT_AT_TOKENS: .*/COMPACT_AT_TOKENS: \"$CTX\"/" "$W/entry/submission.yaml" && for x in $OFF; do sed -i "s/^  $x: .*/  $x: \"0\"/" "$W/entry/submission.yaml"; done && git -C "$W/entry" -c user.name=d -c user.email=d@l commit -qam ctx --allow-empty && say "entry ok readers=$(grep -c "PLE_READERS: \"1\"" "$W/entry/submission.yaml") ctx=$CTX extra=[$EXTRA] arm=$ARM model=$MODEL basis=$(grep -c PLE_BASIS "$W/entry/submission.yaml")" || { say "entry FAILED"; exit 1; }
[ -n "${HF_TOKEN:-}" ] || say "secret HF_TOKEN missing"; [ -n "${NVIDIA_KEYS:-}" ] || say "secret NVIDIA_KEYS missing"
if [ -z "${HF_TOKEN:-}" ] || [ -z "${NVIDIA_KEYS:-}" ]; then say "END no-secrets"; publish "no secrets"; exit 1; fi
bridge=$(docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}') || exit 1
[[ "$bridge" =~ ^[0-9]+(\.[0-9]+){3}$ ]] || exit 1
token=$(openssl rand -hex 32) || exit 1
queue_script="$PWD/.github/devrun/key_queue.py"
role_stats() { python3 -I "$queue_script" summary "$L/queue.jsonl" 2>>"$L/relay.err" >>"$S" || say "queue_role=unavailable"; }
PLE_RELAY_CUTOFF=$((job_start+345*60)) PLE_QUEUE_METRICS="$L/queue.jsonl" PLE_LOCAL_TOKEN="$token" python3 "$queue_script" "$bridge" > "$W/relay.stats" 2>"$L/relay.err" &
relay_pid=$!
unset NVIDIA_KEYS
for i in {1..100}; do
  [[ -s "$W/relay.stats" ]] && break
  sleep 0.1
done
port=$(head -1 "$W/relay.stats")
[[ "$port" =~ ^[0-9]+$ ]] || { say "queue startup failed"; exit 1; }
base="http://$bridge:$port/v1"
printf 'MODEL_API_KEY=%s\nJUDGE_API_KEY=%s\nJUDGE_BASE_URL=%s\nJUDGE_MODEL=%s\nHF_TOKEN=%s\n' "$token" "${token}-judge" "$base" "$MODEL" "$HF_TOKEN" > "$W/local.env" || exit 1
key() { curl -s -m 90 -o /dev/null -w '%{http_code}' "$base/chat/completions" -H "Authorization: Bearer $1" -H 'Content-Type: application/json' -d '{"model":"'$MODEL'","messages":[{"role":"user","content":"ok"}],"max_tokens":5}'; }

say "exclusive slot=$PLE_SLOT slots=$PLE_SLOTS queue_gap_min=2s adaptive=yes"
publish started || exit 1
for i in 1 2 3 4 5; do c=$(key "${token}-probe"); [ "$c" = 200 ] && break; [ $i = 5 ] && { say "END model-refused http=$c"; publish refused; exit 1; }; case "$c" in 429|503) sleep 2 ;; *) sleep 30 ;; esac; done
# Hosted six-hour limit includes checkout, setup, grading, export and publication.
elapsed=$(( $(date +%s)-job_start ))
read -r window solver < <(python3 -I "$queue_script" budget "$elapsed") || {
    say "END insufficient budget"; publish failed; exit 1
}
if grep -q 'PLE_BUDGET_SEC:' "$W/entry/submission.yaml"; then exit 1; fi
sed -i "/^env:$/a\\  PLE_BUDGET_SEC: \"$solver\"" "$W/entry/submission.yaml" &&
grep -qx "  PLE_BUDGET_SEC: \"$solver\"" "$W/entry/submission.yaml" &&
git -C "$W/entry" -c user.name=d -c user.email=d@l commit -qam budget || exit 1
say "budget solver_s=$solver eval_s=$window setup_s=$elapsed"
cd "$W/ple"; t0=$(date +%s)
( while sleep 2700; do say "alive min=$(( ($(date +%s)-t0)/60 )) mem-free=$(awk '/MemAvailable/{print int($2/1048576)}' /proc/meminfo)G disk=$(free /)G turns=$(find "$W/out" "$W/ple" -name verify-gated-engineer.txt -newermt @$t0 -exec cat {} + 2>/dev/null | wc -l) containers=$(docker ps -q | wc -l)"; role_stats; publish alive; done ) & BEAT=$!
# Include termination grace in evaluation window, even if the evaluator ignores SIGINT.
timeout -s INT -k 180 "$((window-180))s" uv run python eval/run.py "$W/entry" --model-base-url "$base" --env-file "$W/local.env" --trials 1 --attempts 2 --out "$W/out" --tasks "$TASK" > "$L/run.log" 2>&1; rc=$?
say "queue $(tail -1 "$W/relay.stats")"
role_stats
n429=$(find "$W/out" -name verify-gated-engineer.txt -exec cat {} + 2>/dev/null | grep -acE "rate limited \(429\)|Error code: 429")
read -r rew origin reason < <(python3 -I "$W/h/dev/outcome.py" "$W/out" "$TASK" "$rc" 2>>"$L/run.log") || {
  rew=none; origin=none; reason=reader_failed
}
say "evaluation source=$origin reason=$reason"
grep -rahoE --include=verify-gated-engineer.txt 'scope: required=[0-9]+ supporting=[0-9]+|review_stop: (unavailable|stagnant)|ifc_preflight: status=(ready|missing_dependency|failed)|joint_warnings=[0-9]+|execution: mapped=[0-9]+ unexecuted=[0-9]+|audit_(result|retry): (status|result)=(tool|unavailable|malformed|findings|clear)|final_repair: (skipped|restored|verified|incomplete)|source_review: unresolved=[0-9]+ conflicts=[0-9]+' "$W/out" 2>/dev/null | sort | uniq -c | head -80 >> "$S" || true
grep -rahoE "work: done|look [0-9]: (start, [a-z]+, [0-9]+ min|skipped, -?[0-9]+ min to spare)|work-look\+[0-9]: done|draft: reminder at [0-9]+ %, missing [0-9]+|thin gate [0-9]: [0-9]+ defect|citations: [0-9]+ file|registrar: [0-9 +]+row|registrar: pass skipped|audit [0-9]: ([0-9 +]+finding|skipped, [a-z0-9 ]+)|readers: [0-9 +]+finding|early gate: [0-9]+ urgent of [0-9]+" "$W/out" --include=verify-gated-engineer.txt 2>/dev/null | awk '!x[$0]++' | head -22 >> "$S"; say "memory cuts=$(grep -rah 'context: cut' "$W/out" --include=verify-gated-engineer.txt 2>/dev/null | wc -l) rewrites=$(grep -rah 'context: replaced' "$W/out" --include=verify-gated-engineer.txt 2>/dev/null | wc -l)"
grep -rahoE --include=verify-gated-engineer.txt 'semantic: excerpts=[0-9]+ proposed=[0-9]+' "$W/out" 2>/dev/null | tail -2 >> "$S" || true
grep -rahoE --include=verify-gated-engineer.txt 'inventory: candidates=[0-9]+ linked=[0-9]+ bound=[0-9]+ passing=[0-9]+ conflicts=[0-9]+' "$W/out" 2>/dev/null | tail -2 >> "$S" || true
grep -rahoE --include=verify-gated-engineer.txt 'memory: nodes=[0-9]+ queries=[0-9]+ checked=[0-9]+ pending=[0-9]+' "$W/out" 2>/dev/null | tail -2 >> "$S" || true
grep -rahoE --include=verify-gated-engineer.txt 'repair: attempts=[0-9]+ sent=[0-9]+ compared=[0-9]+ unknown=[0-9]+ fixed=[0-9]+ regressed=[0-9]+ preview=[0-9]+' "$W/out" 2>/dev/null | tail -2 >> "$S" || true
offered=no-record
solved=no-record
if grep -raFq --include=verify-gated-engineer.txt 'joint: solver offered' "$W/out"; then offered=yes; fi
if grep -raEq --include='*.json' --include='*.jsonl' --include='*.txt' --include='*.log' 'JOINT solved groups=[0-9]+ bounds=[0-9]+ transitions=[0-9]+' "$W/out" "$L"; then solved=yes; fi
say "joint telemetry offered=$offered solved_marker=$solved"
python3 "$GITHUB_WORKSPACE/.github/devrun/metrics.py" "$W/out" "$rew" >> "$S" || say "metrics unavailable"
grep -rahoE --include=verify-gated-engineer.txt 'specialists: mode=(numeric|geometry|compliance|optimize|general) offered=(none|electrical|structural|geotechnical|hydraulic|thermal|fire|bim|estimate|revisions|cfd|les_mesh|structural_beam|hydraulic_pipe)(,(electrical|structural|geotechnical|hydraulic|thermal|fire|bim|estimate|revisions|cfd|les_mesh|structural_beam|hydraulic_pipe)){0,3}' "$W/out" 2>/dev/null | sort -u | head -2 >> "$S" || true
grep -rahoE --include=verify-gated-engineer.txt 'specialist: domain=(electrical|structural|geotechnical|hydraulic|thermal|fire|bim|estimate|revisions|cfd|les_mesh|structural_beam|hydraulic_pipe) result=(computed|invalid|unverified)' "$W/out" 2>/dev/null | sort | uniq -c >> "$S" || true
grep -rahoE --include=verify-gated-engineer.txt 'retrieval: (auto=[0-9]+ records=[0-9]+ manual=[0-9]+|unavailable)' "$W/out" 2>/dev/null | tail -3 >> "$S" || true
grep -rahoE --include=verify-gated-engineer.txt 'tablechecks: total=[0-9]+ passed=[0-9]+ failed=[0-9]+|checkpoint: (replayed after regression|unavailable)' "$W/out" 2>/dev/null | tail -5 >> "$S" || true
grep -rahoE --include=verify-gated-engineer.txt 'crosscheck: (challenge|followup|domain=(electrical|structural|geotechnical|hydraulic|thermal|fire|bim|estimate|revisions|cfd|les_mesh|structural_beam|hydraulic_pipe) outcome=(computed|review|missing_inputs|outside_scope|incompatible_basis|unanswered))|comparison: (regressed|lost_evidence|tradeoff|unverified|improved|unchanged|review)|unresolved: category=(dependency|units|path|archive|row|header|field|number|format|runner|unchecked|other) count=[0-9]+' "$W/out" 2>/dev/null | tail -24 >> "$S" || true
grep -rahoE --include=verify-gated-engineer.txt 'ifc_route: status=(VERIFIED_SCOPE|UNKNOWN) routes=[0-9]+ pieces=[0-9]+ rejected=[0-9]+|engineering replay: executed=[0-9]+ converged=[0-9]+ replayed=[0-9]+ failed=[0-9]+ unknown=[0-9]+|engineering final: open_findings=[0-9]+|search: module=(ifc_route|route_search|design_search) status=(CANDIDATE|OPTIMAL|UNKNOWN|INFEASIBLE|FEASIBLE) candidates=[0-9]+|budget: (used=[0-9]+ left=[0-9]+|total=[0-9]+ review=[0-9]+ gate=[0-9]+)|independent: role=(coverage|numbers|revisions|geometry|robustness|delivery|decision|sources) parsed=[01] new=[0-9]+|rollback: (insufficient_time|backup_failed|verified|inconclusive)|register recovery: empty|gate: deadline|verified_rules: groups=[0-9]+ checked=[0-9]+ expected=[0-9]+ defects=[0-9]+ invalid=[0-9]+|geometry: models=[0-9]+ segments=[0-9]+ ports=[0-9]+ open=[0-9]+ gaps=[0-9]+ unmeasured=[0-9]+ splits=[0-9]+ clashes=[0-9]+ incomplete=[0-9]+|batchcheck: domain=(electrical|estimate) expected=[0-9]+ discrepancies=[0-9]+ failed_rows=[0-9]+ total_mismatch=[01]' "$W/out" 2>/dev/null | sort | uniq -c | head -80 >> "$S" || true
say "run rc=$rc min=$(( ($(date +%s)-t0)/60 )) reward=$rew 429s=$n429 disk-left=$(free /)G"
kill "$BEAT" 2>/dev/null; wait "$BEAT" 2>/dev/null || true; rm -f "$W/local.env"; cd "$W"
if ! tar cz --exclude='*.sock' --exclude='out/tasks/*/environment' out logs 2>/dev/null |
    openssl cms -encrypt -binary -stream -aes-256-cbc -outform DER -out "$W/all.cms" "$CERT"; then
  say "END export failed"; publish failed; exit 1
fi
split -b 90m -d all.cms up/out.cms. || exit 1
say "encrypted export ready parts=$(find up -name 'out.cms.*' -type f | wc -l)"
if [[ "$origin" != manifest || "$rc" != 0 || "$rew" == none || "$rew" == None || -z "$rew" ]]; then
  say "END evaluation incomplete"; publish incomplete || say "publish failed"; exit 1
fi
say "END done, encrypted $(du -m all.cms | cut -f1)M"; publish done || exit 1
