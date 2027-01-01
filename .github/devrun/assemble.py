"""Offline only. Input directory contains <task>/artifacts/ from verified entry bundles.
Run with the pinned kit in PYTHONPATH. Never pushes, commits, decrypts or grades.
"""
import argparse
import subprocess
from verify_export import SOURCE, Path, a, export, require, validate

def assemble(repo, inputs, destination):
    require(not destination.exists())
    require(subprocess.check_output(['git','-C',repo,'rev-parse','HEAD^{tree}'],text=True).strip()==SOURCE)
    tasks=a.load_dev_set(a.DEV_SET_FILE)
    present=[]
    for t in tasks:
        root=inputs/t/'artifacts'
        if not root.exists(): continue
        require(root.resolve()==root and not any(x.is_symlink() for x in root.rglob('*')))
        validate(root,[t])
        present.append(t)
    require(bool(present))
    subprocess.run(['git','clone','--quiet','--no-local','--depth','1',repo,destination],check=True)
    for t in present:
        export.import_run(destination,inputs/t/'artifacts')
    m=validate(destination/'artifacts',present)
    rev=a.review_directory(destination)
    require(rev.accepted and not rev.provenance['edited'])
    old=m['harness']['files']
    now=export.provenance(destination,'verify-gated-engineer','')['files']
    require({k for k in set(old)|set(now) if old.get(k)!=now.get(k)}=={'submission.yaml'})
    print('Imported',len(present),'of',len(tasks),'tasks. Development provider and time cap differ in submission.yaml.')
    print('Missing:',sorted(set(tasks)-set(present)))
    print('Review privately, run kit artifacts, commit locally and run kit check before publishing.')

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('repo','inputs','destination'):p.add_argument(name,type=lambda v:Path(v).resolve())
    assemble(**vars(p.parse_args()))
