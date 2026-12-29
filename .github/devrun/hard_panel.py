"""Rank measured development scores only after the pinned baseline completes."""
import base64
import json
import os
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path
from key_queue import keys, matrix

RUN = 52358243543
SHA = "f8d59a67e50195b9e84b50942476067b6adf360f"
REPO = "mohammedpithapur/ple-harness"
# google-research/ple 5cf736f eval/dev_set.yaml, grouped by domain.
DOMAINS = {'Civil': ['foundation-strategy',
           'landscape-sheet-revision',
           'data-center-site-model',
           'engineers-estimate-check',
           'footing-settlement-verification',
           'frame-extension-method',
           'fill-compaction-acceptance',
           'shoring-design-verification',
           'emergency-spillway-check'],
 'Electrical': ['solar-supplemental-review',
                'solar-witness-test-package',
                'mv-conveyance-study',
                'data-hall-device-takeoff',
                'division-26-specifications',
                'pre-application-capacity-response',
                'permission-to-operate-memo',
                'backfeed-energization-reply',
                'lv-cable-sizing'],
 'Mechanical': ['data-hall-mep-routing',
                'fire-test-validation-memo',
                'data-hall-mep-routing-offset',
                'fire-solve-convergence',
                'les-mesh-resolution',
                'heat-rejection-life-cycle-cost',
                'cooling-water-flush-plan'],
 'Structural': ['eor-review-corrections',
                'wind-diaphragm-shear',
                'seismic-diaphragm-shear',
                'roof-deck-design']}


def get(path):
    url = "https://api.github.com/repos/" + REPO + "/" + path
    req = urllib.request.Request(url, headers={"Authorization":"Bearer "+os.environ["GH_TOKEN"]})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=20) as response:
                return json.load(response)
        except (OSError, ValueError):
            if attempt == 3:
                raise SystemExit("Cannot verify baseline data")
            time.sleep(2 ** attempt)


def validate(run, jobs):
    required = dict(id=RUN, head_sha=SHA, run_attempt=1, status="completed",
                    event="push", head_branch="devrun-panel", run_number=26)
    if any(run.get(k) != v for k,v in required.items()) or run.get("conclusion") not in ("success","failure"):
        raise SystemExit("Baseline not eligible")
    tasks = [t for group in DOMAINS.values() for t in group]
    names = {f"run ({t}@FULL29)":t for t in tasks}
    if (len(names)!=29 or len(jobs)!=30 or {j["name"] for j in jobs}!=set(names)|{"plan"}
            or any(j["status"]!="completed" or j["conclusion"] not in ("success","failure")
                   or j["run_attempt"]!=1 or j["run_id"]!=RUN for j in jobs)
            or any(j["conclusion"]!="success" for j in jobs if j["name"]=="plan")):
        raise SystemExit("Incomplete or unexpected job set")
    return [names[j["name"]] for j in jobs if j["name"]!="plan" and j["conclusion"]=="success"]


def reward(status):
    rows = re.findall(r"\brun rc=(\S+) min=\d+ reward=(\S+) 429s=",status)
    if len(rows)!=1 or rows[0][0]!="0" or not re.search(r"END done, encrypted \d+M\s*\Z",status):
        raise SystemExit("Incomplete baseline export")
    value = float(rows[0][1])
    if not 0 <= value <= 1:
        raise SystemExit("Invalid reward")
    return value


def select(scores):
    ranked = {}
    for domain, group in DOMAINS.items():
        ranked[domain] = sorted((scores[t], t) for t in group if t in scores)
        if len(ranked[domain]) < 2:
            raise SystemExit("Insufficient scored tasks in " + domain)
    names = sorted(ranked)
    return [(domain,*ranked[domain][i]) for i in range(2) for domain in names[i:] + names[:i]]


def main():
    root = f"actions/runs/{RUN}"
    tasks = validate(get(root),get(root+"/jobs?per_page=100")["jobs"])
    scores = {}
    for task in tasks:
        ref = f"devrun-panel-out/{RUN}/1/{task}-ARM-FULL29"
        obj = get("contents/status.txt?" + urllib.parse.urlencode(dict(ref=ref)))
        scores[task] = reward(base64.b64decode(obj["content"]).decode())
    selected = select(scores)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as f:
        print(f"From {len(scores)}/29 scored tasks. Failed jobs excluded.\n",file=f)
        print("|Discipline|Task|Baseline|\n|---|---|---|",file=f)
        for domain,score,t in selected:
            print(f"|{domain}|{t}|{score:.4%}|",file=f)
    print(json.dumps(matrix([t+"@HARD8" for _,_,t in selected],keys(os.environ["NVIDIA_KEYS"]))))


if __name__ == "__main__":
    main()
