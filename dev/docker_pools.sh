#!/usr/bin/env bash
# Give docker room for many task networks: 256 small /24 networks instead of the
# default ~30 large ones. Restarts docker, which stops every running container:
# run it only when no eval run is active.
set -euo pipefail
if pgrep -f "eval/run.py" >/dev/null; then echo "an eval run is active; try again when it ends"; exit 1; fi
sudo mkdir -p /etc/docker
sudo python3 - <<'PY'
import json, os
p = "/etc/docker/daemon.json"
cfg = json.load(open(p)) if os.path.exists(p) and os.path.getsize(p) else {}
cfg["default-address-pools"] = [{"base": "10.200.0.0/16", "size": 24}]
json.dump(cfg, open(p, "w"), indent=2)
PY
docker network prune -f >/dev/null 2>&1 || true
sudo systemctl restart docker
docker network create ple-pool-test >/dev/null && docker network rm ple-pool-test >/dev/null && echo POOLS-OK
