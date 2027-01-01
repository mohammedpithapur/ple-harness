"""Summarize numeric grader fields only. Local mode never extracts archive paths."""
import io
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

HISTORY = [["14-BASE","93d8ac313acca0e45917e927102d011542a4a23d",0.351],["14-PLAY","c1a594fcb5dad311fbdd0ff9763f0a3e0c4de2a7",0.3449],["15-BASE","28ebaaa9a834871e735ffd5944adffc50ed44a71",0.167662],["15-VERIFY","3615d0018b59ae1502dc906e97b0ebbbb50de34a",0.108382]]
FIELDS = {"valid", "register_voided", "register_precision", "register_recall_hard",
          "hard_pass_rate", "physical_hard_pass_rate", "recall_hard", "voided"}
LIMIT = 16 * 1024 * 1024


def numeric(x):
    return type(x) in (float, int, bool) and math.isfinite(x)


def summary(files, expected):
    # Never attach a failed or different trial's metrics to the selected score.
    matches = []
    for name, value in files.items():
        if name.name != "result.json" or not isinstance(value,dict):
            continue
        result = value.get("verifier_result") or {}
        score = (result.get("rewards") or {}).get("reward")
        if numeric(score) and math.isclose(score, expected, abs_tol=1e-6):
            matches.append(name.parent)
    if len(matches) != 1:
        return {"status":"no unique trial"}
    root = matches[0]
    values = {}
    def visit(obj):
        if isinstance(obj,dict):
            for k,v in obj.items():
                if k in FIELDS and numeric(v) and 0 <= v <= 1:
                    values.setdefault(k,set()).add(v)
                elif isinstance(v,dict):
                    visit(v)
    for key in ("grade.json", "metrics.json"):
        visit(files.get(root/"verifier"/key))
    result = {k: next(iter(v)) for k,v in values.items() if len(v)==1}
    return result or {"status":"no unambiguous metrics"}


def wanted(p):
    return p.name=="result.json" or (p.name in ("metrics.json","grade.json") and p.parent.name=="verifier")


def decode(data):
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        return None


def local(key):
    openssl = Path("C:/Program Files/Git/usr/bin/openssl.exe")
    tool = str(openssl) if openssl.exists() else shutil.which("openssl")
    if not key.is_file() or not tool:
        raise SystemExit("Need local key.pem and Git OpenSSL")
    for label, sha, reward in HISTORY:
        print(label, "reward", reward, flush=True)
        url = "https://raw.githubusercontent.com/mohammedpithapur/ple-harness/"+sha+"/out.cms.00"
        with tempfile.TemporaryDirectory() as tmp:
            encrypted = Path(tmp)/"run.cms"
            with urllib.request.urlopen(url,timeout=60) as response:
                data = response.read(LIMIT+1)
                if len(data)>LIMIT:
                    raise ValueError("archive too large")
                encrypted.write_bytes(data)
            buf = subprocess.check_output([tool,"cms","-decrypt","-binary","-inform","DER",
                                           "-in",str(encrypted),"-inkey",str(key)])
            files = {}
            with tarfile.open(fileobj=io.BytesIO(buf),mode="r:gz") as tar:
                for m in tar:
                    p = Path(m.name)
                    if m.isfile() and m.size <= LIMIT and wanted(p):
                        files[p] = decode(tar.extractfile(m).read())
            print(json.dumps(summary(files,reward),sort_keys=True))


if __name__=="__main__":
    if len(sys.argv)==2:
        local(Path(sys.argv[1]))
    elif len(sys.argv)==3:
        try:
            expected=float(sys.argv[2])
        except ValueError:
            expected=None
        if expected is None or not 0 <= expected <= 1:
            print('grader aggregates {"status":"no measured reward"}')
            raise SystemExit(0)
        root=Path(sys.argv[1])
        files={p:decode(p.read_bytes()) for p in root.rglob("*.json")
               if wanted(p) and not p.is_symlink() and p.is_file() and p.stat().st_size<=LIMIT}
        print("grader aggregates",json.dumps(summary(files,expected),sort_keys=True))
    else:
        raise SystemExit("Use python metrics.py path-to-key.pem")
