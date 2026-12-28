#!/usr/bin/env bash
set -euo pipefail
umask 077
run=52246187408
src=ac558499e7c371be17c262c75e5b27f0c2e3e49a
[[ "$GITHUB_REPOSITORY" == mohammedpithapur/ple-harness ]]
api="repos/$GITHUB_REPOSITORY"
[[ "$(gh api "$api/actions/runs/$run" --jq '[.head_sha,.status,.run_attempt]|map(tostring)|join(" ")')" == "$src completed 1" ]]
[[ "$(openssl x509 -in cert.pem -noout -fingerprint -sha256 | cut -d= -f2)" == "5D:28:1A:10:A1:C0:A1:24:18:6C:64:AA:F4:29:DD:A0:87:0B:79:FD:64:35:D7:2B:E6:E5:9D:67:DB:4D:CE:3A" ]]
test "$(grep -Ec '^[a-z0-9-]+@FULL29$' tasks.txt)" = 29
test "$(sort -u tasks.txt | wc -l)" = 29
mkdir -p archive
gh api "$api/actions/runs/$run/logs" | openssl cms -encrypt -binary -stream -aes-256-cbc -outform DER -out "$RUNNER_TEMP/logs.cms" cert.pem
split -b 80m -d "$RUNNER_TEMP/logs.cms" archive/github-logs.zip.cms.
sha256sum archive/*.cms.* > archive/SHA256SUMS
# Keep the original encrypted parts in git history by retaining their commits as parents.
parents=(-p HEAD)
printf 'task,commit,parts,complete\n' > archive/index.csv
missing=0
while IFS=@ read -r task arm; do
  [[ "$task" =~ ^[a-z0-9-]+$ && "$arm" == FULL29 ]]
  ref="devrun-panel-out/$run/1/$task-ARM-FULL29"
  sha=unknown
  count=0
  ok=no
  if git fetch --quiet --no-tags origin "refs/heads/$ref" 2>/dev/null; then
    sha=$(git rev-parse FETCH_HEAD)
    parents+=(-p "$sha")
    count=$(git ls-tree --name-only "$sha" | grep -Ec '^out\.cms\.[0-9]{2}$' || true)
    if (( count > 0 )) && git show "$sha:status.txt" | grep -E 'END done, encrypted [0-9]+M' >/dev/null; then
      ok=yes
      for ((i=0;i<count;i++)); do
        part=$(printf 'out.cms.%02d' "$i")
        git cat-file -e "$sha:$part" 2>/dev/null || ok=no
      done
    fi
  fi
  [[ "$ok" == yes ]] || missing=$((missing+1))
  printf '%s,%s,%s,%s\n' "$task" "$sha" "$count" "$ok" >> archive/index.csv
done < tasks.txt
git add archive
commit=$(git -c user.name=archive -c user.email=archive@local commit-tree "$(git write-tree)" "${parents[@]}" -m "Keep run 24 encrypted exports and Actions logs")
git push --quiet origin "$commit:refs/heads/archive/saved-52246187408"
echo "Archived Actions logs. Missing or incomplete task exports: $missing."
