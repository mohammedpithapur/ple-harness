#!/usr/bin/env python3
"""Splice the registers from a register-probe run into copies of a full run's packages,
so the official graders can score the new register against otherwise identical work.

  python3 dev/splice_register.py PROBE_RUN BASE_RUN ENTRY_DIR OUT_ENTRY

PROBE_RUN: a run with PLE_STOP_AFTER=register; BASE_RUN: a finished full run of the
same tasks; ENTRY_DIR: the dev entry (submission.yaml); OUT_ENTRY: a new folder that
gets submission.yaml plus artifacts/ ready for `eval/run.py OUT_ENTRY --artifacts OUT_ENTRY`.
Never reads graders or reference answers: only the two runs' own deliverables.
"""
import io, os, shutil, sys, zipfile

def zips(run, task):
    base = os.path.join(run, "artifacts", task)
    for root, _, files in os.walk(base):
        for f in files:
            if f.endswith(".zip"):
                yield os.path.join(root, f)

def register_members(z):
    out = {}
    for n in z.namelist():
        low = n.lower()
        if "register" in low and not n.endswith("/"):
            out[n] = z.read(n)
    return out

def sheet_registers(z):
    """Register sheets inside workbooks: {member: bytes} of workbooks holding one."""
    import openpyxl
    out = {}
    for n in z.namelist():
        if n.lower().endswith((".xlsx", ".xlsm")) and "register" not in n.lower():
            data = z.read(n)
            try:
                wb = openpyxl.load_workbook(io.BytesIO(data))
            except Exception:
                continue
            if any("register" in ws.title.lower() for ws in wb.worksheets):
                out[n] = data
    return out

def merge_sheet(base_bytes, probe_bytes):
    """Base workbook with its register sheet(s) replaced by the probe's."""
    import openpyxl
    base = openpyxl.load_workbook(io.BytesIO(base_bytes))
    probe = openpyxl.load_workbook(io.BytesIO(probe_bytes))
    for ws in probe.worksheets:
        if "register" not in ws.title.lower():
            continue
        at = base.sheetnames.index(ws.title) if ws.title in base.sheetnames else None
        if at is not None:
            base.remove(base[ws.title])
        new = base.create_sheet(ws.title, at)
        for row in ws.iter_rows(values_only=True):
            new.append(list(row))
    buf = io.BytesIO(); base.save(buf); return buf.getvalue()

def main(probe, base, entry, out):
    if os.path.exists(out):
        sys.exit(f"{out} exists; give a new folder")
    shutil.copytree(entry, out, ignore=shutil.ignore_patterns("artifacts", ".git"))
    shutil.copytree(os.path.join(base, "artifacts"), os.path.join(out, "artifacts"))
    tasks = [t for t in os.listdir(os.path.join(probe, "artifacts")) if os.path.isdir(os.path.join(probe, "artifacts", t))]
    for task in tasks:
        pz = next(zips(probe, task), None)
        targets = list(zips(out, task))
        if not pz or not targets:
            print(f"{task}: skipped (probe zip {bool(pz)}, base zip {bool(targets)})"); continue
        with zipfile.ZipFile(pz) as z:
            files, sheets = register_members(z), sheet_registers(z)
        for tz in targets:
            with zipfile.ZipFile(tz) as z:
                members = {n: z.read(n) for n in z.namelist()}
            changed = []
            for n, data in files.items():
                members[n] = data; changed.append(n)
            for n, data in sheets.items():
                if n in members:
                    members[n] = merge_sheet(members[n], data); changed.append(f"{n}[register sheet]")
            with zipfile.ZipFile(tz, "w", zipfile.ZIP_DEFLATED) as z:
                for n, data in members.items():
                    z.writestr(n, data)
            print(f"{task}: {os.path.relpath(tz, out)} <- {changed or 'nothing (probe wrote no register)'}")

if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    main(*sys.argv[1:])
