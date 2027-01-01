"""Independent candidate inventory. Source records are observations, never proven requirements."""
from collections import defaultdict
import json
import re
from pathlib import PurePosixPath

from engineering_memory import Graph
import reqscan

GUIDE = """
The task graph includes immutable source excerpts (src.*). Use recall_engineering with
'gaps' or 'conflicts' and page with offset. Verify applicability against the original.
Use each relevant src ID in depends or cite the ID in your source. Create a NEW requirement
with a check on the delivered file. A scan hit, symbol match or linked check is not proof
of full coverage. Check omissions and exceptions. Do not copy candidates into the register blindly.
"""
REVISION = re.compile(r"(?i)(?:^|[ _.\-])rev(?:ision)?[ _.\-]*([a-z0-9]+)(?=$|[ _.\-])")
ASSIGN = re.compile(r"(?<![\w.])([A-Za-z][A-Za-z_0-9]{0,30})\s*=\s*(-?\d+(?:\.\d+)?)(?![\w.,]\d)")
WORDS = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
MANDATE = re.compile(r"\b(?:before|after|prior to|precedes?|depends on|no later than|only once|shall|must|required|prohibited|not to exceed|at least|maximum|minimum)\b|[≤≥]|[<>]=", re.I)


def revisions(docs):
    """Only an explicit whole-document replacement in the same family can retire a source."""
    groups = defaultdict(list)
    retired, conflicts = {}, set()
    for d in docs:
        path = PurePosixPath(d["doc"])
        match = REVISION.search(path.stem)
        if match:
            family = (str(path.parent), REVISION.sub("", path.stem).casefold(), path.suffix.casefold())
            groups[family].append((match[1].casefold(), d))
        if d.get("superseded"):
            conflicts.add(d["doc"])
    for group in groups.values():
        if len(group) < 2:
            continue
        names = {d["doc"] for _, d in group}
        edges = defaultdict(set)
        by_rev = defaultdict(list)
        for rev, d in group:
            by_rev[rev].append(d["doc"])
        for _, d in group:
            if d.get("superseded"):
                continue
            for old in d.get("replaces_revs", []):
                if len(by_rev[old]) == 1 and by_rev[old][0] != d["doc"]:
                    edges[by_rev[old][0]].add(d["doc"])
        heads = names - set(edges)
        if len(heads) != 1 or any(len(v) != 1 for v in edges.values()):
            conflicts.update(names)
            continue
        head = next(iter(heads))
        reached = {head}
        for _ in group:
            reached.update(x for x in edges if edges[x] & reached)
        if reached != names or head in conflicts:
            conflicts.update(names)
            continue
        for old in names - {head}:
            retired[old] = head
            conflicts.discard(old)
    return retired, conflicts


class Inventory(Graph):
    def __init__(self, brief=""):
        super().__init__(brief)
        self.candidates = set()
        self.conflicts = set()
        self.symbols = {}
        self.scan_note = "brief only"
        self.seeded = False
        self.review_round = 0

    def seed(self, rows, docs, total, skipped):
        if self.seeded:
            return
        retired, disputed = revisions(docs)
        meta = {d["doc"]:d for d in docs}
        brief = []
        for i, sentence in enumerate(re.split(r"\n+|(?<=[.!?])\s+", self.brief)):
            if (MANDATE.search(sentence) or ASSIGN.search(sentence) or
                    reqscan.EXTRA_QUANTITY.search(sentence) or reqscan.NUMUNIT.search(sentence)):
                brief.append(dict(doc="Task brief", where=f"sentence {i+1}", text=sentence[:400]))
        definitions = defaultdict(list)
        seen = set()
        for row in brief[:80] + rows[:320]:
            doc, text = row["doc"], row["text"].strip()
            if not text or doc in retired or (doc,text) in seen:
                continue
            seen.add((doc,text))
            k = f"src.{len(seen):03d}"
            source = " ".join(filter(None, [doc,row.get("where"),row.get("clause")]))[:290]
            match = reqscan.EXTRA_QUANTITY.search(text) or reqscan.NUMUNIT.search(text)
            fact = dict(id=k,kind="fact",source=source,text=text[:800],depends=[],
                        unit=match[1] if match else "", revision=1,state="RECORDED")
            if meta.get(doc,{}).get("revision"):
                fact["document_revision"] = meta[doc]["revision"]
            if doc in disputed:
                self.conflicts.add(k)
                fact["review"] = "unresolved revision; verify applicability"
            elif MANDATE.search(text):
                self.candidates.add(k)
                fact["candidate"] = True
            for symbol, value in ASSIGN.findall(text):
                if symbol.casefold() not in ("unit","value","parameter","row","item"):
                    definitions[symbol].append((k,value))
            self.nodes[k] = fact
        for symbol, defs in definitions.items():
            ids = {k for k,_ in defs}
            if len(ids)==1 and not ids & self.conflicts:
                self.symbols[symbol] = next(iter(ids))
            elif len({v for _,v in defs})>1:
                for k in ids:
                    self.nodes[k]["review"] = "multiple values for symbol; check scope"
                self.conflicts.update(ids)
        self.candidates -= self.conflicts
        self.symbols = {s:k for s,k in self.symbols.items() if k not in self.conflicts}
        # Definition -> use. Never infer a dependency solely from matching numbers.
        for k, n in self.nodes.items():
            if k in self.conflicts:
                continue
            for d in self.infer(n):
                if d == k or self.reaches(k,d):
                    continue
                n["depends"].append(d)
                self.children[d].add(k)
        self.scan_note = (f"{len(rows)}/{total} document hits retained, {skipped} skipped, "
                          f"{len(retired)} replaced, {len(disputed)} disputed documents")
        self.retired = retired
        self.seeded = True
        self.version += 1

    def bind_literals(self, paths):
        """Only unqualified, explicit quoted text on a unique declared destination."""
        records = []
        from requirement_checks import source_ready
        for k in sorted(self.candidates):
            if not source_ready(self,k):
                continue
            n = self.nodes[k]
            match = re.fullmatch(
                r'(?:[-*] )?`?([\w./-]+\.(?:txt|md))`? (?:shall|must) (not )?'
                r'(?:contain|include) (?:the (?:exact )?(?:text|phrase) )?"([^"\n]{1,200})"\.?',
                n["text"], re.I)
            if match:
                name, negative, target = match.groups()
            else:
                reverse = re.fullmatch(
                    r'(?:[-*] )?(?:the (?:exact )?(?:text|phrase) )?"([^"\n]{1,200})" '
                    r'(?:shall|must) (not )?be (?:included|present) in `?([\w./-]+\.(?:md|txt))`?\.?',n["text"],re.I)
                if not reverse: continue
                target, negative, name = reverse.groups()
            matches = [p for p in paths if p == name or ("/" not in name and PurePosixPath(p).name == name)]
            if len(matches)!=1 or len(matches[0])>300 or target.strip()!=target:
                continue
            records.append(dict(id="literal."+k, kind="requirement", text=n["text"],
                                source=n["source"], depends=[k],
                                check=dict(file=matches[0], op="excludes" if negative else "contains",
                                           target=target)))
        # Opposite directives for the same phrase require a revision decision.
        claims=defaultdict(set)
        for record in records:
            c=record["check"]
            claims[c["file"],c["target"]].add(c["op"])
        records=[r for r in records if len(claims[r["check"]["file"],r["check"]["target"]])==1]
        for i in range(0,len(records),24):
            super().put(records[i:i+24])

    def reaches(self, start, end):
        todo, seen = [start], set()
        while todo:
            k = todo.pop()
            if k == end:
                return True
            if k not in seen:
                seen.add(k)
                todo.extend(self.children.get(k, ()))
        return False

    def infer(self, record):
        body = record.get("text","")
        source = record.get("source","")
        if not isinstance(body,str) or not isinstance(source,str):
            raise ValueError("expected text and source strings")
        refs = re.findall(r"\bsrc\.\d+\b", source+" "+body)
        if not str(record.get("id","")).startswith("src."):
            refs += re.findall(r"\[([\w.:-]+)\]", body)
        refs += [self.symbols[t] for t in WORDS.findall(body)
                 if t in self.symbols and (len(t)>1 or re.search(r"[=+*/]",body))]
        # A quoted full clause from a unique cited location can be linked even
        # when the agent omitted the src ID. Never infer from thresholds alone.
        if record.get("kind") == "requirement" and not record.get("depends") and not refs:
            norm = lambda value: " ".join(value.split())
            matches = [k for k in self.candidates if norm(self.nodes[k]["text"]) == norm(body)
                       and norm(self.nodes[k]["source"]) == norm(source)]
            if len(matches) == 1:
                refs += matches
        return list(dict.fromkeys(r for r in refs if r in self.nodes))[:24]

    def put(self, records):
        if not isinstance(records,list) or not 1 <= len(records) <= 24:
            raise ValueError("send 1-24 records")
        batch = []
        for record in records:
            if not isinstance(record,dict) or not isinstance(record.get("depends",[]),list):
                raise ValueError("invalid record")
            if str(record.get("id","")).strip().casefold().startswith(("src.", "literal.src.", "export.src.", "compiled.", "bound.", "table.")):
                raise ValueError("immutable source; use a new ID and link the excerpt")
            deps = list(record.get("depends",[]))
            for k in self.infer(record):
                if k != record.get("id") and k not in deps and len(deps)<32:
                    deps.append(k)
            batch.append(dict(record,depends=deps))
        return super().put(batch)

    def refresh_exports(self, records):
        """Invalidate old selectors and their consumers when the ZIP layout changes."""
        active = set()
        for record in records:
            try:
                Graph.put(self, [record])
            except ValueError:
                continue
            active.add(record["id"])
        todo = [k for k in self.nodes if k.startswith("export.src.") and k not in active]
        if todo:
            self.version += 1
        seen = set()
        while todo:
            key = todo.pop()
            if key not in seen:
                seen.add(key)
                self.nodes[key].update(state="STALE", evidence="recheck archive scope")
                todo.extend(self.children.get(key, ()))

    def coverage(self):
        linked, bound, passed = set(), set(), set()
        incomplete = set()
        for n in self.nodes.values():
            if n["kind"] != "requirement":
                continue
            ids = self.candidates.intersection(n["depends"])
            linked.update(ids)
            if n.get("check") and n["state"]!="PASS":
                incomplete.update(ids)
            if n.get("check") and n.get("state") != "STALE":
                bound.update(ids)
                if n["state"]=="PASS":
                    passed.update(ids)
        return linked, bound, passed-incomplete

    def summary(self):
        linked,bound,passed = self.coverage()
        return (super().summary() + f" Scan candidates={len(self.candidates)}, linked={len(linked)}, "
                f"bound={len(bound)}, linked to passing checks={len(passed)}, review={len(self.conflicts)}. "
                + self.scan_note + ". Partial inventory only.")

    def recall(self, query="", offset=0):
        if isinstance(query,str) and query.strip().lower() in ("gaps","conflicts"):
            if type(offset)!=int or offset<0:
                raise ValueError("invalid offset")
            self.queries += 1
            ids = sorted(self.conflicts if query.strip().lower()=="conflicts"
                         else self.candidates-self.coverage()[1])
            rows = [self.nodes[k] for k in ids[offset:offset+4]]
            return json.dumps(dict(records=rows,total=len(ids),
                                   next_offset=offset+4 if offset+4<len(ids) else None))
        return super().recall(query,offset)
