# Only encrypted chunks and the runner's fixed-format status may leave the VM.
archive_run() (
  set -o pipefail
  cd "$W" || exit 1
  local mode=$1
  local -a inputs=(logs)
  if [[ $mode == full && -d out && ! -L out ]]; then
    inputs+=(out)
  else
    mode=diagnostics
  fi
  mkdir -p up || exit 1
  rm -f up/out.cms.* all.cms || exit 1
  tar cz --exclude='*.sock' --exclude='out/tasks/*/environment' --exclude='local.env' "${inputs[@]}" 2>>"$W/archive.err" |
    openssl cms -encrypt -binary -stream -aes-256-cbc -outform DER -out all.cms "$CERT" 2>>"$W/archive.err" || exit 1
  [[ -s all.cms ]] || exit 1
  split -b 90m -d all.cms up/out.cms. || { rm -f up/out.cms.*; exit 1; }
  say "encrypted export ready parts=$(find up -name 'out.cms.*' -type f | wc -l) scope=$mode"
  [[ $mode == full ]] || return 2
)

finish_run() {
  local rc=$1 result=0
  trap - EXIT
  if [[ -n "${BEAT:-}" ]]; then
    kill "$BEAT" 2>/dev/null || true
    wait "$BEAT" 2>/dev/null || true
  fi
  cleanup_queue
  printf 'stage=%s exit=%s\n' "$phase" "$rc" > "$L/termination.txt"
  say "termination stage=$phase exit=$rc"
  archive_run full || result=$?
  if [[ $result == 1 ]]; then
    say "full export failed; attempting encrypted diagnostics"
    result=0
    archive_run diagnostics || result=$?
  fi
  if [[ $result == 1 ]]; then
    rm -f "$W"/up/out.cms.*
    say "END export failed"
    publish failed || say "publish failed"
    exit 1
  fi
  if [[ $rc != 0 || $result != 0 || $phase != complete ]]; then
    say "END evaluation incomplete"
    publish incomplete || say "publish failed"
    exit 1
  fi
  say "END done, encrypted $(du -m "$W/all.cms" | cut -f1)M"
  publish done || exit 1
  exit 0
}
