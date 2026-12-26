"""Recalculate isolated, single-input scenarios against independent expectations."""
import io
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import zipfile


def numeric(v):
    return type(v) in (int, float) and math.isfinite(v)


def get_bytes(name, paths):
    path, sep, member = name.partition("::")
    if path not in paths or not name.lower().endswith(".xlsx") or os.path.islink(path):
        raise ValueError("expected a declared workbook or archive member")
    limit = 16 * 1024**2
    if sep:
        with zipfile.ZipFile(path) as z:
            if z.namelist().count(member) != 1 or z.getinfo(member).file_size > limit:
                raise ValueError("ambiguous, missing or large member")
            data = z.read(member)
    else:
        with open(path, "rb") as f:
            data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError("workbook too large")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if sum(info.file_size for info in z.infolist()) > 96 * 1024**2:
            raise ValueError("expanded workbook too large")
    return data


def probe(case, paths):
    from openpyxl import load_workbook
    from pycel import ExcelCompiler
    book = load_workbook(io.BytesIO(get_bytes(case["file"], paths)), keep_links=False)

    def locate(ref):
        sheet, cell = ref.rsplit("!", 1)
        if not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,6}", cell):
            raise ValueError("expected Sheet!A1")
        return book[sheet][cell]

    src, dst = locate(case["input"]), locate(case["output"])
    value, expected = case["value"], case["expected"]
    if src is dst or not all(map(numeric, (src.value, value, expected))) or src.value == value:
        raise ValueError("use distinct cells and change a numeric constant")
    src.value = value
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "probe.xlsx"
        book.save(target)
        result = ExcelCompiler(filename=str(target)).evaluate(case["output"])
    if not numeric(result):
        raise ValueError("non-numeric or unsupported output")
    if not math.isclose(result, expected, rel_tol=1e-6, abs_tol=1e-8):
        return (f"[CHECK] {case['file']} changing {case['input']} to {value} gives "
                f"{case['output']}={result}, expected {expected}. Recheck assumptions, rounding and references.")


def audit(filename, paths):
    report = dict(checked=0, skipped=0, issues=[])
    if not os.path.isfile(filename):
        return dict(report, status="no scenarios")
    with open(filename, "rb") as f:
        cases = json.loads(f.read(65537))
    if not isinstance(cases, list) or not 1 <= len(cases) <= 6:
        raise ValueError("expected 1-6 scenarios")
    for case in cases:
        try:
            issue = probe(case, paths)
        except Exception:
            report["skipped"] += 1
            continue
        report["checked"] += 1
        if issue:
            report["issues"].append(issue[:500])
    return report


if __name__ == "__main__":
    try:
        report = audit(sys.argv[1], json.loads(sys.argv[2]))
    except Exception:
        report = dict(status="invalid scenarios", issues=[])
    print("PROBE " + json.dumps(report))
