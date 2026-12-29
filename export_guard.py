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
        states = verdicts(graph)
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
