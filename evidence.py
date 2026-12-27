"""Read bounded observations inside the task container. No model-supplied code."""
import csv
from decimal import Decimal
from io import BytesIO, StringIO
import json
import operator
from pathlib import Path
import re
import sys
import zipfile

LIMIT = 16 * 1024 * 1024
OPS = {"<": operator.lt, "<=": operator.le, "==": operator.eq,
       ">=": operator.ge, ">": operator.gt}


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def read_file(path):
    root, sep, member = path.partition("::")
    p = Path(root)
    if not p.is_file():
        raise ValueError("output missing")
    if sep:
        with zipfile.ZipFile(p) as z:
            matches = [i for i in z.infolist() if i.filename == member]
            if len(matches) != 1 or matches[0].file_size > LIMIT:
                raise ValueError("missing, ambiguous or oversized member")
            data = z.read(matches[0])
    else:
        with p.open("rb") as f:
            data = f.read(LIMIT+1)
    if not data or len(data) > LIMIT:
        raise ValueError("empty or oversized output")
    return Path(member or root).suffix.lower(), data


def observe(c, unit):
    ext, data = read_file(c["file"])
    observed_unit = unit
    op, target = c["op"], c["target"]
    if ext in (".txt", ".md") and op in ("contains", "excludes"):
        body = data.decode("utf-8-sig")
        if not body.strip():
            raise ValueError("blank document")
        found = target in body
        return found == (op == "contains"), "literal found" if found else "literal absent"
    if op not in OPS or ("unit_column" in c and ext not in (".csv", ".tsv")):
        raise ValueError("unsupported binding")
    if ext in (".csv", ".tsv"):
        rows = csv.reader(StringIO(data.decode("utf-8-sig")), delimiter="," if ext == ".csv" else "\t", strict=True)
        headers = next(rows)
        if len(headers) != len(set(headers)):
            raise ValueError("ambiguous header")
        key = headers.index(c["key"])
        match = None
        for row in rows:
            if not row:
                continue
            if len(row) != len(headers):
                raise ValueError("irregular row")
            if row[key] == c["item"]:
                if match is not None:
                    raise ValueError("ambiguous row")
                match = row
        if match is None:
            raise ValueError("missing row")
        if "unit_column" in c:
            observed_unit = match[headers.index(c["unit_column"])].strip()
            if observed_unit != unit and "convert_amount" not in globals():
                raise ValueError("unit mismatch")
        value = match[headers.index(c["column"])]
    elif ext == ".json" and c["where"].startswith("/"):
        value = json.loads(data, object_pairs_hook=unique, parse_float=Decimal)
        for k in c["where"][1:].split("/"):
            if re.search(r"~(?![01])", k):
                raise ValueError("invalid pointer")
            k = k.replace("~1", "/").replace("~0", "~")
            if isinstance(value, list) and re.fullmatch(r"0|[1-9][0-9]*", k):
                value = value[int(k)]
            elif isinstance(value, dict):
                value = value[k]
            else:
                raise ValueError("invalid pointer")
    elif ext == ".xlsx":
        import openpyxl
        sheet, cell = c["where"].rsplit("!", 1)
        if not re.fullmatch("[A-Za-z]{1,3}[1-9][0-9]{0,6}", cell):
            raise ValueError("expected one cell")
        with zipfile.ZipFile(BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > LIMIT*4:
                raise ValueError("oversized workbook")
        book = openpyxl.load_workbook(BytesIO(data), read_only=True, data_only=False, keep_links=False)
        try:
            value = book[sheet][cell].value
        finally:
            book.close()
    else:
        raise ValueError("unsupported binding")
    if "ratio" in c or observed_unit != unit:
        if "convert_amount" not in globals():
            raise ValueError("unit verification unavailable")
        a = convert_amount(number(str(value)), observed_unit, unit)
        b = Fraction(*c["ratio"]) if "ratio" in c else number(target)
        label = "converted" if observed_unit != unit else ("matched" if "unit_column" in c else "assumed")
        return OPS[op](a,b), f"{a} {op} {b} {unit} (unit {label})"
    a, b = Decimal(str(value)), Decimal(target)
    if not a.is_finite() or not b.is_finite():
        raise ValueError("nonfinite")
    label = "unit matched" if "unit_column" in c else "unit assumed"
    return OPS[op](a,b), f"{a} {op} {b} {unit} ({label})"


if __name__ == "__main__":
    results = []
    for key, check, unit in json.loads(sys.argv[1]):
        try:
            ok, detail = observe(check, unit)
            state = "PASS" if ok else "FAIL"
        except Exception as exc:
            state = "UNKNOWN"
            detail = str(exc) if type(exc) is ValueError else type(exc).__name__
        results.append([key, state, detail[:180]])
    print("EVIDENCE " + json.dumps(results))
