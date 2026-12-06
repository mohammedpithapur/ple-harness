#!/usr/bin/env python3
"""Offline A/B for PLE_REGFLOOD: copy a finished run's packages, flood each register with the
code-scanned requirements (regflood.py), and leave an entry ready for re-grading.

  python3 dev/flood_splice.py BASE_RUN TASK_CACHE ENTRY_DIR OUT_ENTRY [task,task,...]

TASK_CACHE: the plebench tasks folder; only <task>/environment (what the agent sees) is
scanned. Never reads tests/, graders or reference answers.
"""
import io, os, shutil, subprocess, sys, tempfile, zipfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def zips(run, task):
    for root, _, files in os.walk(os.path.join(run, "artifacts", task)):
        for f in files:
            if f.endswith(".zip"):
                yield os.path.join(root, f)


def register_targets(members):
    """[(member, sheet or None)] for register files and register sheets inside workbooks."""
    import openpyxl
    out = []
    for n, data in members.items():
        low = n.lower()
        if low.endswith(".csv") and "register" in low:
            out.append((n, None))
        elif low.endswith((".xlsx", ".xlsm")):
            try:
                wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True)
            except Exception:
                continue
            sheet = next((t for t in wb.sheetnames if "register" in t.lower()), None)
            if sheet or "register" in low:
                out.append((n, sheet))
    return out


def main(base, cache, entry, out, only=""):
    if os.path.exists(out):
        sys.exit(f"{out} exists; give a new folder")
    shutil.copytree(entry, out, ignore=shutil.ignore_patterns("artifacts", ".git"))
    shutil.copytree(os.path.join(base, "artifacts"), os.path.join(out, "artifacts"))
    tasks = only.split(",") if only else sorted(os.listdir(os.path.join(out, "artifacts")))
    for task in tasks:
        env = os.path.join(cache, task, "environment")
        if not os.path.isdir(env):
            print(f"{task}: no environment folder; skipped"); continue
        work = tempfile.mkdtemp(prefix=f"flood-{task}-")
        scan = subprocess.run([sys.executable, os.path.join(HERE, "reqscan.py"), env, work, "3000"],
                              capture_output=True, text=True)
        print(f"{task}: {scan.stdout.strip()[-160:] or scan.stderr.strip()[-300:]}")
        for tz in zips(out, task):
            with zipfile.ZipFile(tz) as z:
                members = {n: z.read(n) for n in z.namelist()}
            targets = register_targets(members)
            if not targets:
                print(f"  {os.path.basename(tz)}: no register member"); continue
            for n, sheet in targets:
                tmp = os.path.join(work, os.path.basename(n))
                open(tmp, "wb").write(members[n])
                r = subprocess.run([sys.executable, os.path.join(HERE, "regflood.py"), work, tmp] + ([sheet] if sheet else []),
                                   capture_output=True, text=True)
                print(f"  {n}{'[' + sheet + ']' if sheet else ''}: {(r.stdout or r.stderr).strip()[-220:]}")
                members[n] = open(tmp, "rb").read()
            with zipfile.ZipFile(tz, "w", zipfile.ZIP_DEFLATED) as z:
                for n, data in members.items():
                    z.writestr(n, data)


if __name__ == "__main__":
    if len(sys.argv) not in (5, 6):
        sys.exit(__doc__)
    main(*sys.argv[1:])
