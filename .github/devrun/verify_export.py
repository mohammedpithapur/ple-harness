"""Run from the pinned PLE kit environment. No task contents in status."""
from pathlib import Path
import sys, math
from kit import artifacts as a, export

TREE = "14e5aacb748af32e8872d378fd2bc26f826278807fa2ca9c3e768596acd9d750"
DEV = "85ad6d96fbf76ee64d9fb6339b3bf342b07128a2ebadc0a10f008c95dac01a48"
SOURCE = "91c333142cd2478965fde6e48c0ab7684c0c5581"

def require(ok):
    if not ok:
        raise ValueError("Export validation failed")

def preflight(entry):
    h = export.provenance(entry, "verify-gated-engineer", "")
    require(h['tree']==TREE and not h['dirty'] and a.dev_set_digest(a.DEV_SET_FILE)==DEV)
    require(len(a.load_dev_set(a.DEV_SET_FILE))==29)

def validate(root, tasks):
    m = export.read_manifest(root)
    require(m and set(m['tasks'])==set(tasks) and m['dev_set']==DEV)
    require(m['harness']['tree']==TREE and not m['harness']['dirty'])
    for task in tasks:
        row=m['tasks'][task]
        require(row['tree']==TREE and row['dev_set']==DEV)
        r=row['reward']
        require(type(r) in (int,float) and math.isfinite(r) and 0<=r<=1)
    rv=a.review_directory(root.parent,harness=True)
    require(rv.accepted and not rv.unreadable and rv.provenance['manifest']=='ok')
    require({t for t,x in rv.tasks.items() if x.status!='missing'}==set(tasks))
    for task in tasks:
        x=rv.tasks[task]
        require(x.status=='ok' and not x.edited and not x.problems)
    return m

if __name__=='__main__':
    entry=Path(sys.argv[1]).resolve()
    preflight(entry)
    if len(sys.argv)>2:
        task=sys.argv[3]
        validate(Path(sys.argv[2]).resolve()/'artifacts',[task])
        validate(entry/'artifacts',[task])
        print('kit_export=usable tree='+TREE)
