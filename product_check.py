"""Recompute declared exact extensions independently from source factors and reopened tables."""
from fractions import Fraction
import hashlib
import json
import os
import stat
import csv
import io


def product_checks(path, paths, table, number):
    if not os.path.lexists(path):
        return [], [], []
    issues, ledger, passes = [], [], []
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise ValueError("expected regular file")
    def unique(pairs):
        d = dict(pairs)
        if len(d) != len(pairs):
            raise ValueError("duplicate field")
        return d
    with open(path, "rb") as f:
        raw = f.read(131073)
    if len(raw)>131072:
        raise ValueError("oversized model")
    models = json.loads(raw, object_pairs_hook=unique, parse_float=str)
    if not isinstance(models, list) or not 1<=len(models)<=8:
        raise ValueError("expected 1–8 tables")
    def exact(val):
        n = number(val)
        if abs(n.as_tuple().exponent)>60:
            raise ValueError("scale")
        return Fraction(n)
    for i,m in enumerate(models):
        verdict = "UNKNOWN"
        signature = hashlib.sha256(json.dumps(m,sort_keys=True).encode()).hexdigest()
        digest = hashlib.sha256()
        try:
            if not all(isinstance(m[k],str) and m[k].strip() for k in
                       ("source","revision","file","key","value","units","unit")):
                raise ValueError("insufficient basis")
            items = m["items"]
            if not isinstance(items,dict) or not 1<=len(items)<=2500:
                raise ValueError("scope")
            expected = {}
            for key, pair in items.items():
                if not key.strip() or key.strip()!=key or not isinstance(pair,list) or len(pair)!=2:
                    raise ValueError("item")
                expected[key] = exact(pair[0])*exact(pair[1])
            source=m.get("source_table")
            factors=m.get("factors")
            if source is not None:
                # Only original, non-superseded tables fingerprinted before building.
                pinned=globals().get("SOURCE_TABLES",{})
                name=source["file"]
                if (name not in pinned or os.path.realpath(name)!=name or name in paths
                        or not stat.S_ISREG(os.lstat(name).st_mode)):
                    raise ValueError("unknown input")
                with open(name,"rb") as stream:
                    raw=stream.read(8388609)
                if len(raw)>8388608 or hashlib.sha256(raw).hexdigest()!=pinned[name]:
                    raise ValueError("source changed")
                rows=csv.reader(io.StringIO(raw.decode("utf-8-sig")),strict=True,
                                delimiter="," if name.lower().endswith(".csv") else "\t")
                header=next(rows)
                keys=[header.index(source[k]) for k in ("key","quantity","rate","revision")]
                if len(set(header))!=len(header) or len(set(keys))!=4: raise ValueError("ambiguous source")
                ids=set()
                for row in rows:
                    if len(row)!=len(header): raise ValueError("ragged")
                    key,q,rate,rev=[row[j] for j in keys]
                    if key in ids or rev!=m["revision"] or [exact(q),exact(rate)]!=list(map(exact,items[key])):
                        raise ValueError("unconfirmed revision, identity or source factors")
                    ids.add(key)
                if ids!=set(items): raise ValueError("source scope")
                signature=hashlib.sha256((signature+pinned[name]).encode()).hexdigest()
            if "total_id" in m:
                total = m["total_id"]
                if not isinstance(total,str) or not total.strip() or total in expected:
                    raise ValueError("invalid total")
                expected[total] = sum(expected.values())
            rows = table(m["file"],paths)
            h = next(rows)
            a,b,c = (h.index(m[k]) for k in ("key","value","units"))
            if len({a,b,c})!=3:
                raise ValueError("columns")
            names=factors or (["quantity","rate"] if {"quantity","rate"}<=set(h) else None)
            if factors is not None and (not isinstance(factors,list) or len(factors)!=2):
                raise ValueError("factor mapping")
            cols=[h.index(k) for k in names] if names else []
            if len(set([a,b,c]+cols))!=3+len(cols): raise ValueError("factor alias")
            if ("quantity" in h or "rate" in h) and not cols:
                raise ValueError("partial factors")
            if source and not cols and m.get("amount_only") is not True:
                raise ValueError("declare amount-only schema")
            seen = set()
            bad = []
            digest.update(json.dumps(h).encode())
            for row in rows:
                key = row[a].strip()
                if key not in expected or key in seen or row[c].strip()!=m["unit"]:
                    raise ValueError("scope or units")
                digest.update(json.dumps(row).encode())
                seen.add(key)
                mismatch="revision" in h and row[h.index("revision")]!=m["revision"]
                if key in items and cols:
                    mismatch |= [exact(row[j]) for j in cols]!=list(map(exact,items[key]))
                if mismatch or exact(row[b]) != expected[key]:
                    bad.append(key)
            if seen!=set(expected):
                raise ValueError("missing rows")
            verdict = "FAIL" if bad else "PASS"
            if bad:
                issues.append(f"[HARD] Product table {i+1} disagrees with supplied factors for {str(bad[:3])[:120]}. Confirm scope, rates and rounding.")
            else:
                passes.append(signature)
        except Exception:
            issues.append(f"[CHECK] Product table {i+1} unverified. Check declared path, source revision, units, unique IDs, complete rows and factors.")
        ledger.append(dict(basis="source_table" if isinstance(m,dict) and m.get("source_table") else "supplied_factors",rule_hash=signature,binding_hash=digest.hexdigest(),result=verdict,
                           source=str(m.get("source",""))[:120] if isinstance(m,dict) else "",
                           revision=str(m.get("revision",""))[:80] if isinstance(m,dict) else "",
                           next_action="recheck on change" if verdict=="PASS" else "reconcile original factors and scope"))
    return issues,ledger,passes


def selection_check(path, paths, table, replay):
    """Re-read exactly one exported choice per group. Never trust cached solver totals."""
    if not os.path.lexists(path):
        return [], [], []
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise ValueError("expected regular model")
    with open(path, "rb") as f:
        raw = f.read(524289)
    if len(raw)>524288:
        raise ValueError("model too large")
    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("duplicate key")
        return dict(pairs)
    m = json.loads(raw, object_pairs_hook=unique, parse_float=str)
    if not all(isinstance(m[k],str) and m[k].strip() for k in ("source","revision","file","group","option")):
        raise ValueError("missing basis")
    model = m["model"]
    if set(model) != {"groups","bounds","mandatory"} or not isinstance(model["mandatory"], dict):
        raise ValueError("declare required checks")
    if not all(model["mandatory"].values()):
        raise ValueError("empty checks")
    rows = table(m["file"], paths)
    h = next(rows)
    a,b = h.index(m["group"]),h.index(m["option"])
    if a==b:
        raise ValueError("overlapping fields")
    chosen = {}
    for row in rows:
        group, option = row[a].strip(), row[b].strip()
        if group not in model["groups"] or group in chosen:
            raise ValueError("scope mismatch")
        chosen[group] = option
    if set(chosen)!=set(model["groups"]):
        raise ValueError("incomplete")
    sig = hashlib.sha256(raw).hexdigest()
    entry = dict(source=m["source"][:90],revision=m["revision"][:60],rule_hash=sig,
                 binding_hash=hashlib.sha256(json.dumps(chosen,sort_keys=True).encode()).hexdigest(),
                 result="UNKNOWN", next_action="verify the model and source independently")
    if any(not any(opt["id"]==choice for opt in model["groups"][g]) for g,choice in chosen.items()):
        return ["[CHECK] Selected ID outside its declared group. Reconcile the catalogue."],[entry],[]
    try:
        replay(ids=list(chosen.values()),**model)
    except ValueError:
        return ["[CHECK] Exported selection did not verify. Check scope, dependencies, cases and bounds."],[entry],[]
    entry["result"]="PASS"
    return [],[entry],[sig]


def extra_checks(root, paths, table, number, replay):
    out = dict(issues=[],ledger=[],verified=[])
    for name,fn,args in (("products",product_checks,(number,)),("selection",selection_check,(replay,))):
        try:
            issues, ledger, passes = fn(os.path.join(root,name+".json"),paths,table,*args)
        except Exception:
            issues, ledger, passes = [f"[CHECK] {name} replay UNKNOWN. Verify schema, IDs, units and declared paths."],[{"result":"UNKNOWN","next_action":"fix mapping"}],[]
        out["issues"].extend(issues)
        out["ledger"].extend(ledger)
        out["verified"].extend(passes)
        out[name]=len(passes)
    return out
