"""Prefer a reproducible strict improvement over a later or larger file."""
from dataclasses import dataclass
from evidence_repair import verdicts


@dataclass(frozen=True)
class Assessment:
    passes: frozenset
    failures: frozenset
    blockers: frozenset
    readable: bool

    advisories: frozenset = frozenset()

    @classmethod
    def collect(cls, graph, issues, readable, verified=()):
        states = verdicts(graph) if graph is not None else {}
        return cls(frozenset(k for k,v in states.items() if v == "PASS") | frozenset(verified),
                   frozenset(k for k,v in states.items() if v == "FAIL"),
                   frozenset(p for p in issues if p.startswith(("[HARD]", "[MISSING]", "[FORMAT]"))),
                   readable, frozenset(p for p in issues if p.startswith("[CHECK]")))

    def compare(self, new):
        if not self.readable or not new.readable:
            return "unverified"
        loss = bool(self.passes - new.passes or new.blockers - self.blockers)
        # New checks can expose pre-existing problems. Only a proved fix is a gain.
        gain = bool(new.passes - self.passes or self.blockers - new.blockers)
        if loss and gain:
            return "tradeoff"
        if loss:
            return "regressed" if new.blockers - self.blockers or self.passes & new.failures else "lost_evidence"
        if gain:
            return "improved"
        # Diagnostic only. A changed warning is insufficient evidence to restore.
        if new.advisories != self.advisories:
            return "review"
        return "unchanged"


def strict_gain(before, after):
    return (after.readable and before.passes <= after.passes
            and after.blockers <= before.blockers and after.failures <= before.failures
            and before.failures - after.failures <= after.passes
            and (before.blockers > after.blockers or before.passes < after.passes))


# Controller retains digests. Reject substituted backups or symlinked outputs.
CHECKPOINT = r"""
import hashlib,json,os,shutil,sys,tempfile
from pathlib import Path
def digest(p):
    h=hashlib.sha256()
    with p.open('rb') as f:
        for part in iter(lambda:f.read(65536), b''): h.update(part)
    return h.hexdigest()
paths,folder,expected=json.loads(sys.argv[1])
base=Path(folder)
files=[Path(p) for p in paths]
if not files or any(not p.is_absolute() or p.resolve()!=p for p in files):
    raise ValueError('unsafe path')
if expected is None:
    base=Path(tempfile.mkdtemp(dir=base))
    hashes=[]
    size=0
    for i,p in enumerate(files):
        if not p.exists(): hashes.append(None); continue
        if not p.is_file(): raise ValueError('expected file')
        size+=p.stat().st_size
        if size>128*1024*1024: raise ValueError('checkpoint limit')
        dest=base/str(i)
        shutil.copy2(p,dest)
        hashes.append(digest(dest))
    print('SAVED '+json.dumps([str(base),hashes]))
else:
    if len(expected)!=len(files): raise ValueError('bad manifest')
    for i,h in enumerate(expected):
        if h and digest(base/str(i))!=h: raise ValueError('changed snapshot')
    for i,(p,h) in enumerate(zip(files,expected)):
        if h is None:
            p.unlink(missing_ok=True)
            continue
        p.parent.mkdir(parents=True,exist_ok=True)
        fd,tmp=tempfile.mkstemp(dir=p.parent)
        os.close(fd)
        shutil.copy2(base/str(i),tmp)
        os.replace(tmp,p)
        if digest(p)!=h: raise ValueError('restore failed')
    print('RESTORED')
"""
