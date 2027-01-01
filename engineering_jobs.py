"""Execute solver jobs and replay their numeric outputs on actual declared deliverables.

JSON is data only. No dynamic expressions, shell commands, imports or user check code.
"""
import csv
import hashlib
import io
import json
import math
import os
import re
import stat
import time
import zipfile

# In the isolated gate these solvers are embedded ahead of this module.
if "SOLVERS" not in globals():
    from engineering_solvers import SOLVERS, sensitivity, pointer, num, fields, shortfall

if "PROFILES" in globals():
    legacy_run = run
else:
    from specialists import run as legacy_run

LEGACY = {"electrical":"electrical","structural_beam":"structural","hydraulic_pipe":"hydraulic",
          "geotechnical":"geotechnical","thermal":"thermal","fire":"fire","bim":"bim","estimate":"estimate",
          "revisions":"revisions"}
def _legacy(domain,model):
    return dict(status="converged", **json.loads(legacy_run(LEGACY[domain],model)))

# The sensitivity function refers to this same mapping and can sweep legacy numerical models too.
for _domain in LEGACY:
    SOLVERS[_domain] = lambda model,d=_domain: _legacy(d,model)

MAX_BYTES=4*1024*1024
MAX_JOBS=12


def unique(pairs):
    d=dict(pairs)
    if len(d)!=len(pairs): raise ValueError("duplicate field")
    return d


def loads(data):
    return json.loads(data,object_pairs_hook=unique,parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite")))


def load_jobs(path):
    if not stat.S_ISREG(os.lstat(path).st_mode): raise ValueError("not a regular job file")
    with open(path,"rb") as f: data=f.read(MAX_BYTES+1)
    if len(data)>MAX_BYTES: raise ValueError("jobs too large")
    jobs=loads(data)
    if not isinstance(jobs,list) or len(jobs)>MAX_JOBS: raise ValueError("invalid job count")
    return jobs


def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()


def execute(job,deadline=None):
    fields(job,["id","domain","source","revision","model"],["sweep","bindings","input_table"])
    for key in ("id","source","revision"):
        if not isinstance(job[key],str) or not 1<=len(job[key].strip())<=250:
            raise ValueError("missing job identity or source revision")
    domain=job["domain"]
    if domain not in SOLVERS: raise ValueError("unknown solver")
    if deadline is not None and time.monotonic()>=deadline: raise ValueError("execution budget exhausted")
    result=SOLVERS[domain](job["model"])
    if "sweep" in job:
        result["sensitivity"]=sensitivity(domain,job["model"],job["sweep"],deadline)
    return result


def safe_member(name):
    return (bool(name) and not re.search(r"[\\:\x00-\x1f]",name)
            and all(x not in ("",".","..") for x in name.split("/")))


def replay_files(paths,deadline):
    """Use only declared files. Never extract archives or follow nested archives."""
    for path in paths:
        if deadline is not None and time.monotonic()>=deadline: raise ValueError("binding deadline")
        if not path.lower().endswith(".zip"):
            yield path
            continue
        if not os.path.isfile(path) or os.path.islink(path) or os.path.getsize(path)>64*1024**2:
            raise ValueError("unreadable package")
        with zipfile.ZipFile(path) as z:
            if len(z.infolist())>512: raise ValueError("large package, require explicit selectors")
            entries=[i.filename for i in z.infolist() if i.filename.lower().endswith((".csv",".tsv",".json"))]
            if len(entries)>32 or len(set(entries))!=len(entries) or not all(map(safe_member,entries)):
                raise ValueError("unsafe or ambiguous package")
        for entry in entries:
            yield path+"::"+entry


def blob(file,paths):
    path,sep,member=file.partition("::")
    if path not in paths or not os.path.isfile(path) or os.path.islink(path):
        raise ValueError("not a declared output")
    if sep:
        if not path.lower().endswith(".zip") or not safe_member(member):
            raise ValueError("unsafe archive selector")
        with zipfile.ZipFile(path) as z:
            matches=[i for i in z.infolist() if i.filename==member]
            if len(matches)!=1 or matches[0].file_size>MAX_BYTES: raise ValueError("ambiguous or large member")
            if stat.S_ISLNK(matches[0].external_attr >> 16):
                raise ValueError("symbolic member")
            with z.open(matches[0]) as stream: data=stream.read(MAX_BYTES+1)
    else:
        with open(path,"rb") as stream: data=stream.read(MAX_BYTES+1)
    if len(data)>MAX_BYTES: raise ValueError("oversized output")
    return os.path.splitext(member or path)[1].lower(),data


class AuditSnapshot:
    """Cache immutable data only within one audit. Recheck file identity before promotion."""
    def __init__(self):
        self.data={}
        self.tables={}
        self.files={}
        self.bytes=0
        self.cells=0

    @staticmethod
    def stamp(path):
        st=os.lstat(path)
        return st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns

    def read(self,file,paths):
        path=file.partition("::")[0]
        if path not in paths:
            raise ValueError("not declared")
        if file not in self.data:
            if path not in self.files:
                self.files[path]=self.stamp(path)
            pair=blob(file,paths)
            if self.bytes+len(pair[1])>2*MAX_BYTES or len(self.data)>=32:
                return pair
            self.bytes+=len(pair[1])
            self.data[file]=pair
        return self.data[file]

    def rows(self,path,ext,data):
        if path not in self.tables:
            reader=csv.reader(io.StringIO(data.decode("utf-8-sig")),delimiter="," if ext==".csv" else "\t",strict=True)
            if path not in self.data or self.cells+len(data)>1500000:
                return reader
            # Byte count bounds the number of fields, even for empty cells.
            self.cells+=len(data)
            self.tables[path]=list(reader)
        return iter(self.tables[path])

    def unchanged(self):
        try:
            return all(self.stamp(p)==v for p,v in self.files.items())
        except OSError:
            return False


def row_scope(row,job,binding,result):
    """Check identities separately from numeric agreement. Node IDs are not job IDs."""
    if not isinstance(row,dict): return set()
    if row.get("revision",job["revision"])!=job["revision"] or row.get("domain",job["domain"])!=job["domain"]:
        raise ValueError("wrong scope")
    if "job_id" in row and row["job_id"]!=job["id"]:
        raise ValueError("wrong job")
    metric=binding["result"]
    if "metric" in row and row["metric"] not in (metric,metric[1:]):
        raise ValueError("wrong metric")
    parts=metric.split("/")
    target=job["id"]
    if len(parts)>3 and parts[1] in ("nodes","members","pipes"):
        target=parts[2].replace("~1","/").replace("~0","~")
    if "id" in row and row["id"] not in (target,job["id"]) and job["domain"]!="electrical":
        raise ValueError("wrong item")
    if job["domain"]!="electrical": return set()
    if row.get("id",job["id"])!=job["id"]: return {"source item identity"}
    col=binding.get("column",binding.get("where","").split("/")[-1])
    if not isinstance(col,str): raise ValueError("column label")
    if col in result and metric!="/"+col: raise ValueError("metric mismatch")
    if metric[1:] in row and col!=metric[1:]:
        raise ValueError("use canonical metric when present")
    if "unit" in row and row["unit"]!=binding["unit"]:
        raise ValueError("conflicting unit")
    if col+"_unit" in row and row[col+"_unit"]!=binding["unit"]:
        raise ValueError("unit conflict")
    return {"/"+k for k in row if k in result and type(result[k]) in (int,float)}


def observation(binding,paths,*,snapshot=None,job=None,result=None,required=None):
    snapshot=snapshot or AuditSnapshot()
    ext,data=snapshot.read(binding["file"],paths)
    if ext in (".csv",".tsv"):
        fields(binding,["file","result","unit","atol","rtol","key","item","column","unit_column"])
        rows=snapshot.rows(binding["file"],ext,data)
        header=next(rows)
        if len(header)!=len(set(header)): raise ValueError("duplicate header")
        k,c,u=[header.index(binding[x]) for x in ("key","column","unit_column")]
        if len({k,c,u})!=3: raise ValueError("invalid selectors")
        matches=[]
        for row in rows:
            if len(row)!=len(header): raise ValueError("irregular row")
            if row[k]==binding["item"]: matches.append(row)
        if len(matches)!=1 or matches[0][u]!=binding["unit"]: raise ValueError("missing/duplicate row or unit mismatch")
        if job is not None:
            if job["domain"]=="electrical" and binding["item"]!=job["id"]:
                required.add("source item identity")
            required.update(row_scope(dict(zip(header,matches[0])),job,binding,result))
        value=float(matches[0][c])
    elif ext==".json":
        fields(binding,["file","result","unit","atol","rtol","where","unit_where"])
        obj=loads(data)
        if pointer(obj,binding["unit_where"])!=binding["unit"]: raise ValueError("explicit unit mismatch")
        value=pointer(obj,binding["where"])
        if job is not None:
            parent=binding["where"].rsplit("/",1)[0]
            row=pointer(obj,parent) if parent else obj
            if job["domain"]=="electrical":
                if binding["unit_where"].rsplit("/",1)[0]!=parent:
                    raise ValueError("unit belongs to another record")
                if not parent and not ("id" in obj or "job_id" in obj):
                    required.add("source item identity")
                identified=isinstance(row,dict) and job["id"] in (row.get("id"),row.get("job_id"))
                keyed="/"+job["id"].replace("~","~0").replace("/","~1")
                if parent and isinstance(obj,dict) and parent!=keyed and (not identified or job["id"] in obj):
                    raise ValueError("wrong keyed record")
                if isinstance(obj,list) and (not identified or sum(
                        isinstance(r,dict) and job["id"] in (r.get("id"),r.get("job_id")) for r in obj)!=1):
                    raise ValueError("ambiguous record")
            required.update(row_scope(row,job,binding,result))
    elif ext==".xlsx":
        # A formula is not a freshly computed value. No cached values or guessed sheets.
        fields(binding,["file","result","unit","atol","rtol","where","unit_where"])
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist())>MAX_BYTES*4 or len(set(z.namelist()))!=len(z.namelist()):
                raise ValueError("large or ambiguous workbook")
        import openpyxl
        book=openpyxl.load_workbook(io.BytesIO(data),read_only=True,data_only=False,keep_links=False)
        try:
            def read_cell(location):
                sheet,cell=location.rsplit("!",1)
                if not re.fullmatch(r"[A-Za-z]{1,3}[1-9][0-9]{0,6}",cell):
                    raise ValueError("expected one cell")
                return book[sheet][cell].value
            if read_cell(binding["unit_where"])!=binding["unit"]:
                raise ValueError("unit mismatch")
            value=read_cell(binding["where"])
            if job is not None and job["domain"]=="electrical":
                # A bare value/unit pair proves the arithmetic, not the item identity.
                sheet,cell=binding["where"].rsplit("!",1)
                usheet,ucell=binding["unit_where"].rsplit("!",1)
                rownum=int(re.search(r"[0-9]+$",cell)[0])
                if sheet!=usheet or rownum!=int(re.search(r"[0-9]+$",ucell)[0]):
                    raise ValueError("unit in another record")
                ws=book[sheet]
                if rownum==1 or not ws.max_column or ws.max_column>128 or not ws.max_row or ws.max_row>10000:
                    required.add("source item identity")
                else:
                    rows=ws.iter_rows(values_only=True)
                    header=next(rows)
                    indices=[i for i,k in enumerate(header) if k in ("id","job_id")]
                    if len(indices)!=1 or len(set(header))!=len(header):
                        required.add("source item identity")
                    else:
                        matches=[(n,row) for n,row in enumerate(rows,2) if row[indices[0]]==job["id"]]
                        if len(matches)!=1 or matches[0][0]!=rownum: raise ValueError("wrong item")
                        column=header[openpyxl.utils.cell.coordinate_to_tuple(cell)[1]-1]
                        required.update(row_scope(dict(zip(header,matches[0][1])),job,
                                                  dict(binding,column=column),result))
        finally:
            book.close()
    else: raise ValueError("unsupported output format for solver replay")
    return num(value),hashlib.sha256(data).hexdigest()


# Only known solver result metrics; no user-selected units on computed values.
SUFFIX_UNITS={"_m3_s":"m^3/s","_m_s":"m/s","_Nm":"N*m","_N":"N","_Pa":"Pa","_m":"m","_rad":"rad"}
def metric_unit(path):
    key=path.rsplit("/",1)[-1]
    # A sensitivity case stores original result paths as keys (JSON pointer escaped).
    key=key.replace("~1","/").rsplit("/",1)[-1]
    known={**{name:"1" for name in ("dx_plus","dy_plus","dz_plus","y_plus","aspect_ratio","resolved_fraction")},
           "reynolds":"1","relative_grid_change":"1","relative_momentum_residual":"1",
           "drop_margin_percentage_points":"%","electric_kWh":"kWh","required_count":"1","matched_once":"1",
           "discrepancies":"1","interval":"1"}
    if key in known: return known[key]
    for suffix,unit in (("_kNm","kN*m"),("_kN","kN"),("_kPa","kPa"),("_mm","mm"),("_A","A"),
                        ("_V","V"),("_kW","kW")):
        if key.endswith(suffix): return unit
    for suffix,unit in SUFFIX_UNITS.items():
        if key.endswith(suffix): return unit
    raise ValueError("unsupported metric or unit")


def auto_bindings(job, result, paths, deadline, snapshot=None):
    """Exact case and result selectors only. Never locate a target by its value."""
    snapshot=snapshot or AuditSnapshot()
    matches=[]
    consumed=0
    for path in replay_files(paths,deadline):
        if os.path.splitext(path)[1].lower() not in (".csv",".tsv",".json"):
            continue
        if deadline is not None and time.monotonic()>=deadline: raise ValueError("binding deadline")
        ext,data=snapshot.read(path,paths)
        consumed+=len(data)
        if consumed>2*MAX_BYTES: raise ValueError("explicit selectors required")
        case=job["id"]
        if ext==".json":
            obj=loads(data)
            if isinstance(obj,list):
                hits=[(i,row) for i,row in enumerate(obj) if isinstance(row,dict)
                      and case in (row.get("id"),row.get("job_id"))]
                if not hits: continue
                if len(hits)!=1: raise ValueError("duplicate case")
                index,row=hits[0]
                if "job_id" in row and "id" in row: raise ValueError("ambiguous identity")
                prefix="/"+str(index)
            elif not isinstance(obj,dict): continue
            elif case in obj and isinstance(obj[case],dict):
                if "id" in obj or "job_id" in obj: raise ValueError("ambiguous JSON case")
                row=obj[case]
                prefix="/"+case.replace("~","~0").replace("/","~1")
                if any(row.get(k,case)!=case for k in ("job_id","id")):
                    raise ValueError("conflicting identity")
            else:
                row=obj
                prefix=""
                if row.get("job_id",row.get("id"))!=case: continue
                if "job_id" in row and "id" in row: raise ValueError("ambiguous identity")
        else:
            reader=snapshot.rows(path,ext,data)
            header=next(reader)
            keys=set(header)&{"id","job_id"}
            if not keys: continue
            if len(keys)!=1 or len(header)!=len(set(header)): raise ValueError("ambiguous columns")
            key=keys.pop()
            idx=header.index(key)
            row=None
            for cells in reader:
                if len(cells)!=len(header): raise ValueError("irregular row")
                if cells[idx]!=case: continue
                if row is not None: raise ValueError("duplicate case")
                row=dict(zip(header,cells))
            if row is None: continue
        if "revision" in row and row["revision"]!=job["revision"]: raise ValueError("wrong revision")
        if "domain" in row and row["domain"]!=job["domain"]: raise ValueError("wrong domain")
        # A literal JSON pointer can identify a nested structural or hydraulic result.
        if "metric" in row:
            columns=[("value",row["metric"])]
            if any(k in result or k.startswith("/") for k in row):
                raise ValueError("mixed layouts")
        else:
            columns=[(k,k) for k in row if k.startswith("/") or k in result and k!="status"]
        if not columns or len(columns)>32 or matches: raise ValueError("ambiguous export")
        for col,name in columns:
            metric=name if name.startswith("/") else "/"+name
            num(pointer(result,metric))
            unit=metric_unit(metric)
            ucol=col+"_unit" if col+"_unit" in row else "unit"
            if row[ucol]!=unit or row.get("unit",unit)!=unit: raise ValueError("unit mismatch")
            b=dict(file=path,result=metric,unit=unit,atol=0,rtol=1e-9)
            if ext==".json":
                def selector(k):
                    return prefix+"/"+k.replace("~","~0").replace("/","~1")
                b.update(where=selector(col),unit_where=selector(ucol))
            else:
                b.update(key=key,item=case,column=col,unit_column=ucol)
            matches.append(b)
    return matches


def check_basis(job,snapshot,tables):
    """Compare flat numerical model fields to original, revision-bound SI columns."""
    path=job.get("input_table",job["source"])
    if "input_table" not in job and path not in tables:
        return "UNBOUND"
    if path not in tables or os.path.realpath(path)!=path or not path.lower().endswith((".csv",".tsv")):
        raise ValueError("untrusted input")
    ext,data=snapshot.read(path,tables)
    if hashlib.sha256(data).hexdigest()!=tables[path]:
        raise ValueError("source changed")
    rows=snapshot.rows(path,ext,data)
    header=next(rows)
    model=job["model"]
    if (not model or set(model)&{"id","revision","domain"} or len(set(header))!=len(header)
            or not set(model).union({"id","revision"})<=set(header)):
        raise ValueError("source schema")
    matches=[]
    for values in rows:
        if len(values)!=len(header): raise ValueError("ragged input")
        row=dict(zip(header,values))
        if row["id"]==job["id"] and row["revision"]==job["revision"]:
            matches.append(row)
            if len(matches)>1: raise ValueError("duplicate basis")
    if len(matches)!=1 or matches[0].get("domain",job["domain"])!=job["domain"]:
        raise ValueError("unresolved basis")
    for key,value in model.items():
        if type(value) not in (int,float): raise ValueError("non-numeric model")
        actual=float(matches[0][key])
        if not math.isfinite(actual): raise ValueError("nonfinite basis")
        if not math.isclose(actual,value,rel_tol=1e-12,abs_tol=0):
            return "MISMATCH"
    return "MATCH"


def audit_jobs(jobs,paths,expected,deadline,obligations=None,source_tables=None):
    snapshot=AuditSnapshot()
    obligations=obligations or {}
    report=dict(auto_mapped=0,executed=0,converged=0,replayed=0,failed=0,unknown=0,issues=[],ledger=[],verified=[])
    domains=set()
    executed=set()
    incomplete=set()
    from collections import Counter
    counts=Counter(j["id"] for j in jobs if isinstance(j,dict) and isinstance(j.get("id"),str))
    report["computed_domains"]=[]
    report["replayed_domains"]=[]
    for i,job in enumerate(jobs):
        entry=dict(method="solver",result="UNKNOWN",next_action="Verify model inputs and export bindings")
        report["ledger"].append(entry)
        stage='model inputs and convergence'
        try:
            if not isinstance(job,dict) or counts[job.get("id")]!=1: raise ValueError("duplicate job ID")
            result=execute(job,deadline)
            report["executed"]+=1
            executed.add(job["domain"])
            if "sweep" in job: executed.add("sensitivity")
            entry.update(source=job["source"],revision=job["revision"],job_hash=digest(job))
            domain=job["domain"]
            if result["status"]!="converged" or ("sensitivity" in result and result["sensitivity"]["status"]!="converged"):
                raise ValueError("solver or sweep inconclusive")
            report["converged"]+=1
            report["computed_domains"].append(domain)
            entry["compliance"]="SHORTFALL" if shortfall(result) else "NO_SHORTFALL_OBSERVED"
            if shortfall(result):
                entry["shortfall"]=True
                report["issues"].append(f"[CHECK] Solver job {i+1} has a negative margin or clearance warning. Review governing cases even if the export matches. Distinguish an as-found defect from a proposed design.")
            stage="original source table, ID, revision and exact model columns"
            entry["input_check"]="UNKNOWN"
            if job.get("input_table",job["source"]) in paths and "input_table" in job:
                raise ValueError("source is an output")
            entry["input_check"]=check_basis(job,snapshot,source_tables or {})
            if entry["input_check"]=="MISMATCH":
                stage="original values differ from solver inputs, reconcile before replay"
                raise ValueError("basis mismatch")
            bindings=job.get("bindings",[])
            if bindings==[]:
                stage="missing or ambiguous mapping; specify exact case ID, revision, metric location and unit"
                bindings=auto_bindings(job,result,paths,deadline,snapshot)
                if bindings:
                    report["auto_mapped"]+=1
                    entry["inferred"]=True
            elif isinstance(bindings,list) and domain=="electrical" and obligations.get(domain):
                # Supplement a partial canonical selection only in its original file.
                # Never replace an explicit selector, tolerance, identity or unit.
                provided={b["result"] for b in bindings}
                missing=set(obligations[domain])-provided
                if missing and len({b["file"] for b in bindings})==1:
                    file=bindings[0]["file"]
                    if file in paths and file.lower().endswith((".json",".csv",".tsv")):
                        try:
                            inferred=auto_bindings(job,result,[file],deadline,snapshot)
                        except (ValueError,KeyError,TypeError,IndexError,StopIteration):
                            inferred=[]
                        extra=[b for b in inferred if b["result"] in missing]
                        if extra and all(any(b["result"]==a["result"] and
                                all(b.get(k)==a.get(k) for k in ("file","item","key","column","where"))
                                for a in inferred) for b in bindings):
                            bindings=bindings+extra
                            report["auto_mapped"]+=1
                            entry["supplemented"]=True
            if not isinstance(bindings,list) or not 1<=len(bindings)<=32: raise ValueError("no bounded export bindings")
            stage="export file, selector, unit and tolerance"
            seen=set(); fingerprints=[]; errors=[]; scenario_bound=set()
            required=set(obligations.get(domain,()))
            covered=set()
            for b in bindings:
                if deadline is not None and time.monotonic()>=deadline: raise ValueError("replay deadline")
                key=(b["file"], b.get("where"), b.get("item"), b.get("column"))
                if key in seen: raise ValueError("duplicate binding")
                seen.add(key)
                if b["unit"]!=metric_unit(b["result"]): raise ValueError("solver metric unit mismatch")
                calc=num(pointer(result,b["result"]))
                case=re.match(r"^/sensitivity/cases/(\d+)/outputs/",b["result"])
                if case: scenario_bound.add(int(case[1]))
                actual,sha=observation(b,paths,snapshot=snapshot,job=job,result=result,required=required)
                covered.add(b["result"])
                atol=num(b["atol"],nonnegative=True); rtol=num(b["rtol"],nonnegative=True)
                if rtol>0.01 or atol>max(abs(calc)*0.01,1e-9):
                    raise ValueError("excessive tolerance; use appropriate output precision")
                fingerprints.append([digest(b),sha])
                if not math.isclose(calc,actual,rel_tol=rtol,abs_tol=atol): errors.append(key)
            entry["location"]={"file":bindings[0]["file"]}
            entry["binding_hash"]=digest(fingerprints)
            entry["replay"]="MISMATCH" if errors else "MATCH"
            entry["uncovered"]=sorted(required-covered)
            if errors:
                entry.update(result="FAIL",next_action="Reconcile calculated and exported values")
                report["failed"]+=1
                report["issues"].append(f"[HARD] Solver job {i+1}: {len(errors)} exported observations differ from recomputation. Verify source/model and mapping before editing.")
            else:
                entry.update(result="PASS",next_action="Confirm governing source inputs and complete scope")
                report["replayed"]+=1
                incomplete_sweep=("sensitivity" in result and
                                  scenario_bound!=set(range(len(result["sensitivity"]["cases"]))))
                if required-covered or entry.get("shortfall") or incomplete_sweep:
                    if required-covered or entry.get("shortfall"):
                        incomplete.add(domain)
                    else:
                        domains.add(domain)
                    if "sensitivity" in result: incomplete.add("sensitivity")
                    if required-covered:
                        report["issues"].append(f"[CHECK] Solver job {i+1}: missing required export checks {sorted(required-covered)}.")
                    if incomplete_sweep:
                        report["issues"].append(f"[CHECK] Solver job {i+1}: sensitivity computed but not every scenario has export evidence.")
                    entry["result"]="UNKNOWN"
                    entry["next_action"]="Review uncovered scope, identity or margin against original requirements"
                    report["unknown"]+=1
                    continue
                domains.add(domain)
                if "sensitivity" in result:
                    domains.add("sensitivity")
                report["verified"].append(entry["job_hash"])
        except (ValueError,KeyError,TypeError,AttributeError,csv.Error,RuntimeError,ArithmeticError,IndexError,OSError,zipfile.BadZipFile,StopIteration,RecursionError,ImportError,EOFError) as exc:
            report["unknown"]+=1
            entry["inconclusive_stage"]=stage
            # No task data or exception contents in log-facing diagnostics.
            report["issues"].append(f"[CHECK] Solver job {i+1} unverified: check {stage}.")
        if entry["result"]!="PASS" and isinstance(job,dict) and isinstance(job.get("domain"),str):
            incomplete.add(job["domain"])
            if "sweep" in job: incomplete.add("sensitivity")
    if not snapshot.unchanged():
        report["verified"].clear()
        report["unknown"]=len(report["ledger"]) or 1
        report["replayed"]=report["failed"]=0
        domains.clear()
        for entry in report["ledger"]:
            entry.update(result="UNKNOWN",replay="STALE")
        report["issues"].append("[CHECK] Files changed during replay. Reopen stable exports.")
    domains-=incomplete
    report["unexecuted"]=sorted(set(expected)-executed)
    report["replayed_domains"]=sorted(domains)
    missing=sorted(set(expected)-domains)
    report["missing"]=missing
    if missing:
        action = ("Run the missing specialists with source-based engineering_jobs.json. "
                  if report["unexecuted"] else
                  "Reopen the delivered files and repair model, units or export bindings. ")
        report["issues"].append("[CHECK] No converged and fully verified replay for applicable specialist candidates: "
                                +", ".join(missing)+". "+action+
                                "Explain incompatible scope and independently check. Never guess inputs.")
    return report


def runner(solver_source,job_source,specialist_source=""):
    return solver_source+"\n"+specialist_source+"\n"+job_source+"""
import sys
try:
    jobs=load_jobs(sys.argv[1])
except FileNotFoundError:
    jobs=[]
except (OSError,ValueError,RecursionError):
    jobs=None
queued=loads(globals().get("QUEUED_JOBS_JSON","[]"))
# Prefer explicit latest scratch jobs only for the same identity; preserve the
# controller queue when a builder forgets to write the job file.
merged={job["id"]:job for job in queued}
duplicate=False
invalid_ids=set()
seen=set()
for job in jobs or []:
    if not isinstance(job,dict) or not isinstance(job.get("id"),str) or job["id"] in seen:
        duplicate=True
        if isinstance(job,dict) and isinstance(job.get("id"),str):
            invalid_ids.add(job["id"])
        continue
    seen.add(job["id"])
    # Scratch may complete a binding of an identical job (never replace earlier
    # evidence by invalid data without surfacing the changed job in current replay).
    prior=merged.get(job["id"],{})
    if "input_table" in prior and prior["input_table"]!=job.get("input_table"):
        invalid_ids.add(job["id"])
        duplicate=True
        continue
    merged[job["id"]]=job
for key in invalid_ids: merged.pop(key,None)
result=audit_jobs(list(merged.values())[:MAX_JOBS],loads(sys.argv[2]),loads(sys.argv[3]),time.monotonic()+12,globals().get("OBLIGATIONS"),globals().get("SOURCE_TABLES"))
if duplicate or len(merged)>MAX_JOBS:
    result["unknown"]+=1
    result["issues"].append("[CHECK] Duplicate, malformed or excessive solver jobs; review execution scope.")
if jobs is None:
    result["unknown"]+=1
    result["issues"].append("[CHECK] Invalid engineering_jobs.json; no trustworthy replay.")
print("ENGINEERING_JOBS "+json.dumps(result,allow_nan=False))
"""


def choose(brief,offered=()):
    text=re.sub(r"[-_]"," ",brief.casefold())
    domains=[]
    for key,pattern in (
        ("cfd",r"\bcfd\b|computational fluid dynamics|laminar duct|navier stokes"),
        ("structural",r"frame analysis|structural analysis|finite element|bending moment|beam deflection|portal frame"),
        ("hydraulic",r"hydraulic network|pipe network|piping network|looped (?:pipe|water)|network hydraulics|junction pressure"),
        ("sensitivity",r"sensitivity analysis|parametric (?:study|analysis)|scenario (?:sweep|analysis)|multiple operating scenarios")):
        if re.search(pattern,text): domains.append(key)
    if re.search(r"\bles\b|large eddy simulation|wall units|y\s*\+",text):
        domains=[d for d in domains if d!="cfd"]+["les_mesh"]
    for d in offered:
        candidate={"structural":"structural_beam","hydraulic":"hydraulic_pipe"}.get(d,d)
        if d not in domains and candidate in LEGACY and candidate not in ("estimate","revisions","fire"):
            domains.append(candidate)
    return tuple(domains)


def guidance(work,domains):
    if not domains: return ""
    return f"""
Engineering numerical replay is required where the source and solver scope permit ({', '.join(domains)}).
Use run_engineering_model with a JSON job string for an actual calculation. Save the complete source-derived job list to {work}/engineering_jobs.json
before finishing. The harness itself reruns these jobs regardless of whether you call the tool. Calls to the tool also queue the job for replay when the controller queue has space, even without a scratch write.
Job schema: {{"id":"caseA","domain":"structural|hydraulic|cfd|les_mesh","source":"document, clause and input basis",
"revision":"actual revision or unversioned","model":{{...}},"bindings":[{{"file":"exact declared CSV",
"result":"/nodes/N2/uy_m","key":"id","item":"N2","column":"displacement","unit_column":"unit",
"unit":"m","atol":0.000001,"rtol":0.001}}]}}.
For flat numeric models, add input_table with the absolute original CSV/TSV path when it has id, revision and exact model field names including units. Never create a substitute source.
For JSON or XLSX bindings replace key,item,column,unit_column with where and unit_where
(JSON pointers or static Sheet!A1 cells with a separate unit cell). For ZIPs use archive.zip::path/member.csv.
Use exact SI units, output precision tolerances and distinct selectors. When compatible with the
requested format, match job id to the exact CSV/TSV or JSON id and use solver metric names
(e.g. id,available_A,unit) or id,metric,value,unit with the metric name or full solver pointer.
For electrical jobs use the exact schedule item ID as job id. Bind every reported metric and every requested check. A replay is not proof of compliance.
Without explicit selectors only one unique matching case with exact units can be inferred.
Never change the required deliverable schema to enable inference. Without actual export bindings
the job is executed but not verified. Source completeness and appropriateness remain your responsibility.
Structural: nodes [id,x_m,y_m,restraint=[true/false,true/false,true/false],load=[Fx_N,Fy_N,M_Nm]];
members [id,start,end,E_Pa,A_m2,I_m4,q_N_m optional signed local transverse uniform load,
section_modulus_m3 and axial_resistance_N/shear_resistance_N/moment_resistance_Nm optional source-defined resistances].
Linear 2D rigid-jointed frame only; no buckling, releases or code certification.
For legacy electrical, structural_beam, hydraulic_pipe, geotechnical, thermal and bim jobs,
model is the exact argument dictionary for the corresponding check_<domain> tool. Legacy metrics
with units in names can be replayed using exact SI labels (kN*m for kNm, mm for mm, etc.).
Hydraulic: nodes [id,head_m OR demand_m3_s (positive withdrawal),elevation_m optional];
pipes [id,start,end,diameter_m,length_m,darcy_factor,sum_K,boost_m optional constant head rise].
Steady full pipe, fixed Darcy factors and boundary heads. CFD: width_m,height_m,pressure_gradient_Pa_m,
viscosity_Pa_s,density_kg_m3,optional mesh integer 8-36 and max_relative_grid_error. Fully developed
rectangular laminar duct only; outside that scope use an appropriate independently verified solver.
LES resolution: domain les_mesh. Supply local orthogonal spacings dx_m,dy_m,dz_m, first sample
wall_distance_m (distinct from dy_m), friction_velocity_m_s, kinematic_viscosity_m2_s and optionally
both resolved_tke_m2_s2 and subgrid_tke_m2_s2 on the same basis. Compare dx_plus,dy_plus,dz_plus,
y_plus,filter_width_m,aspect_ratio and optional resolved_fraction against sourced criteria only.
Check all required regions and cases. This diagnostic does not solve turbulent flow.
Sensitivity: add sweep={{"mode":"one_at_a_time" or "factorial","parameters":[{{"path":"/nodes/1/load/1",
"values":[-1000,-2000]}}],"outputs":["/nodes/N2/uy_m"]}}. Vary documented source values only,
cover mandatory governing combinations; up to 32 scenarios. Bind relevant scenario results to export.
Do not treat nonconvergence or unsupported physics as a PASS. Never submit internal jobs or solver scripts.
"""
