"""The context layer: approved stored data about one project, with provenance.

``build_context(policy, project, on)`` gathers, from stored data only:

- the project and its explicit source mapping (never inferred);
- approved facts (active as evidence; retired as history);
- approved commitments, their history, priority and dependencies;
- recent approved source changes (memory records approved or observed in
  the last ``RECENT_DAYS`` days);
- review items still pending (counted and listed, never used as evidence).

Every element keeps its provenance and source version: source id, path,
line, the SHA-256 of the file version it came from and its approval.

Facts and commitments from a source that is no longer approved (revoked)
are excluded from active context (the rule is in ``standing.py``; a record
of a re-approved folder at the same file version is eligible again). They are
listed in ``excluded`` by id, kind and reason only, so the exclusion is
visible and auditable; they stay in storage unchanged. Excluded commitments
do not count as blockers either.

Nothing here opens a source file, takes the lock or writes anything, so it
works with Secretary Mode off, like the briefing (docs/INTELLIGENCE.md).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, List, Optional, Sequence

from .facts import evidence as fact_evidence, ref as compact
from .standing import DISABLED, REVOKED, Standing, approved_versions
from .models import Commitment, CommitmentState as S, FactState, ItemKind, QueueStatus
from .permissions import SourcePolicy
from .priority import Ranked, rank

RECENT_DAYS = 14


def day_of(stamp: Optional[str]) -> Optional[date]:
    try:
        return date.fromisoformat(str(stamp)[:10]) if stamp else None
    except ValueError:
        return None


@dataclass
class Element:
    """One piece of approved evidence (or a pending item) with its provenance."""

    kind: str  # fact | commitment | change | history | pending
    id: str
    ref: str  # compact provenance reference
    source_id: Optional[str]
    path: Optional[str]
    line: Optional[int]
    version: Optional[str]  # SHA-256 of the source file version
    approval: str  # "approved YYYY-MM-DD", or "pending review"
    at: Optional[str] = None  # when it happened (approval, change, completion)
    notes: List[str] = field(default_factory=list)
    obj: Any = None  # the stored record; not serialised

    def to_dict(self) -> Dict[str, Any]:
        d = {k: v for k, v in self.__dict__.items() if k != "obj"}
        return d


@dataclass
class ProjectContext:
    label: str
    on: date
    project: Any = None
    source_ids: List[str] = field(default_factory=list)  # the explicit mapping
    active_source_ids: List[str] = field(default_factory=list)
    revoked_source_ids: List[str] = field(default_factory=list)
    disabled_source_ids: List[str] = field(default_factory=list)  # excluded until enabled
    facts: List[Element] = field(default_factory=list)  # active facts only
    retired: List[Element] = field(default_factory=list)
    commitments: List[Element] = field(default_factory=list)  # live and completed
    ranked: Dict[str, Ranked] = field(default_factory=dict)
    blocking: Dict[str, List[Commitment]] = field(default_factory=dict)  # live dependencies
    history: List[Element] = field(default_factory=list)  # recent commitment history
    changes: List[Element] = field(default_factory=list)  # recent approved file changes
    pending: List[Element] = field(default_factory=list)  # not evidence
    excluded: List[Dict[str, str]] = field(default_factory=list)
    versions: Dict[Any, str] = field(default_factory=dict)
    observed: Dict[Any, str] = field(default_factory=dict)  # (source, path, sha) -> observed

    @property
    def has_evidence(self) -> bool:
        return bool(self.facts or self.commitments)

    def facts_of(self, *categories: str) -> List[Element]:
        return [e for e in self.facts if e.obj.category in categories]

    def live(self) -> List[Element]:
        return [e for e in self.commitments if e.obj.state in S.LIVE]

    def to_dict(self) -> Dict[str, Any]:
        def lst(items):
            return [e.to_dict() for e in items]

        return {"label": self.label, "on": self.on.isoformat(),
                "project_id": self.project.id if self.project else None,
                "source_ids": self.source_ids, "active_source_ids": self.active_source_ids,
                "revoked_source_ids": self.revoked_source_ids,
                "disabled_source_ids": self.disabled_source_ids,
                "facts": lst(self.facts), "retired": lst(self.retired),
                "commitments": lst(self.commitments), "history": lst(self.history),
                "changes": lst(self.changes), "pending": lst(self.pending),
                "excluded": self.excluded}


def _fact_element(policy, f, versions, standing=None) -> Element:
    e = fact_evidence(policy, "fact", f, versions, standing)
    return Element("fact", f.id, compact(e), f.source_id, f.source_path, f.line, f.source_hash,
                   e["approval"], f.approved_at, e["notes"], f)


def _commitment_element(policy, c: Commitment, versions, standing=None) -> Element:
    e = fact_evidence(policy, "commitment", c, versions, standing)
    return Element("commitment", c.id, compact(e), c.source_id, c.source_path, c.line,
                   c.source_hash, e["approval"], c.approved_at, e["notes"], c)


def build_context(policy: SourcePolicy, source_ids: Sequence[str], on: date,
                  project=None, label: Optional[str] = None) -> ProjectContext:
    """Assemble the approved context for a project (or for explicit source ids)."""
    store = policy.store
    approved = {s.id for s in policy.sources()}
    enabled = {s.id for s in policy.sources() if s.enabled}
    mapping = list(project.source_ids) if project is not None else list(source_ids)
    ctx = ProjectContext(label=label or (project.name if project else "these sources"), on=on,
                         project=project, source_ids=mapping,
                         active_source_ids=[s for s in mapping if s in enabled],
                         revoked_source_ids=[s for s in mapping if s not in approved],
                         disabled_source_ids=[s for s in mapping
                                              if s in approved and s not in enabled])
    ctx.versions = approved_versions(store)
    standing = Standing(store, ctx.versions)
    records = [r for r in store.context_records() if r.is_approved]
    ctx.observed = {(r.source_id, r.path, r.data.get("sha256")): r.observed_at for r in records}
    mine = set(mapping)
    active = set(ctx.active_source_ids)

    def exclude(kind, obj):
        note = standing.check(obj)[1]
        reason = (f"{REVOKED} (revoked)" if note == REVOKED
                  else f"{DISABLED} (excluded until you enable it again)")
        ctx.excluded.append({"kind": kind, "id": obj.id, "source_id": obj.source_id,
                             "reason": reason})

    for f in sorted(store.facts(), key=lambda f: (f.source_path, f.line, f.id)):
        if f.source_id not in mine or f.state == FactState.DELETED or not f.is_approved:
            continue
        if not standing.eligible(f):
            exclude("fact", f)
            continue
        el = _fact_element(policy, f, ctx.versions, standing)
        (ctx.facts if f.state == FactState.ACTIVE else ctx.retired).append(el)

    all_commitments = store.commitments()
    belongs = [c for c in all_commitments if c.is_approved and c.state != S.DELETED and (
        c.source_id in mine or (project is not None and c.project_id == project.id))]
    kept = []
    for c in belongs:
        if not standing.eligible(c):
            exclude("commitment", c)
            continue
        kept.append(c)
    ids = {c.id for c in kept}
    # rank over every eligible commitment so dependencies on other projects still count
    eligible = standing.keep(all_commitments)
    ctx.ranked = {r.commitment.id: r for r in rank(eligible, on) if r.commitment.id in ids}
    order = {cid: r.rank for cid, r in ctx.ranked.items()}
    every = {c.id: c for c in eligible}
    for c in kept:
        live_deps = [every[d] for d in c.depends_on if d in every and every[d].state in S.LIVE]
        if live_deps:
            ctx.blocking[c.id] = live_deps
    for c in sorted(kept, key=lambda c: (order.get(c.id, 10 ** 6), c.id)):
        el = _commitment_element(policy, c, ctx.versions, standing)
        ctx.commitments.append(el)
        for h in c.history:
            when = day_of(h.get("at"))
            if when and 0 <= (on - when).days <= RECENT_DAYS:
                ctx.history.append(Element(
                    "history", c.id, el.ref, c.source_id, c.source_path, c.line, c.source_hash,
                    el.approval, h.get("at"), [h.get("action", "")], c))
    ctx.history.sort(key=lambda e: (e.at or "", e.id), reverse=True)

    for r in records:
        if r.source_id not in active or r.change not in ("added", "modified", "removed"):
            continue
        when = day_of(r.approved_at) or day_of(r.observed_at)
        if when and 0 <= (on - when).days <= RECENT_DAYS:
            sha = r.data.get("sha256") or ""
            approval = f"approved {str(r.approved_at)[:10]}"
            ctx.changes.append(Element(
                "change", r.id, f"[{r.path} · {approval} · file {r.change} · version {sha[:8]}]",
                r.source_id, r.path, None, sha, approval, r.approved_at, [r.change], r))
    ctx.changes.sort(key=lambda e: (e.at or "", e.path or ""), reverse=True)

    for i in store.queue_items():
        if i.source_id not in active or i.status not in QueueStatus.OPEN:
            continue
        line = i.data.get("line") or i.data.get("evidence_line")
        where = f"{i.path}:{line}" if line else i.path
        ctx.pending.append(Element(
            "pending", i.id, f"[{where} · pending review · {i.kind} {i.id[:8]}]", i.source_id,
            i.path, line, i.data.get("source_hash") or i.data.get("sha256"), "pending review",
            i.created_at, [i.kind], i))
    return ctx


def context_for_project(policy: SourcePolicy, project, on: date) -> ProjectContext:
    return build_context(policy, project.source_ids, on, project=project)


def pending_kinds(ctx: ProjectContext) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for e in ctx.pending:
        out[e.obj.kind] = out.get(e.obj.kind, 0) + 1
    return out
