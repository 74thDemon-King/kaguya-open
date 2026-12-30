"""Deterministic briefing built from stored data only.

``build_briefing`` reads ``commitments.json``, ``review_queue.json`` and
``config.json`` (for the secretary-mode flag) and returns a ``Briefing``. It
never opens a source file, never takes the data-directory lock, and never
writes anything: no memory, commitment, priority or audit record. That is why
it works with secretary mode off.

Sections, in order (see docs/BRIEFING.md):

1. **overdue:** active (open or in progress) commitments with a due date
   before today. Blocked or waiting ones stay here, with a note;
2. **waiting:** active commitments that are waiting on something or blocked
   by a live dependency, and not overdue;
3. **due_soon:** other active commitments due from today to ``horizon_days``
   ahead;
4. **deferred:** deferred commitments whose review date (``--until``) has
   arrived or passed. Other deferrals are only counted;
5. **review:** open closure suggestions and commitment candidates in the
   review queue. These are rule-detected suggestions, not facts;
6. **focus:** up to ``focus_limit`` next actions you can take now, in
   priority order, each with the reason it was picked;
7. **facts:** approved blocker facts, then active status facts, each with
   its source path, line and approval date (docs/FACTS.md). The raw
   excerpt is not shown; ``kaguya fact show ID`` shows it. Proposed facts
   awaiting review are only counted.

8. **project_state:** one short line per project, derived by the state rules
   (docs/INTELLIGENCE.md): its state, one reason, one next action with its
   reference, and counts of blockers and conflicts when there are any.

Facts come from ``facts.json``; the approved file versions they are checked
against come from ``memory.json``. Both are stored data.

Each commitment appears in at most one of sections 1-3. Focus may repeat
one listed above. The order inside every section is fully determined by the
data and the date, so the same data gives the same briefing.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any, Dict, List, Optional

from .errors import KaguyaError
from .models import (Commitment, CommitmentState as S, FactCategory, FactState, ItemKind,
                     ProjectFact, QueueItem, QueueStatus)
from .priority import Ranked, rank

SCHEMA_VERSION = 1
DEFAULT_HORIZON_DAYS = 7
MAX_HORIZON_DAYS = 90
DEFAULT_FOCUS = 3
MAX_FOCUS = 10
HORIZON_ENV = "KAGUYA_BRIEF_HORIZON"
FOCUS_BANDS = ("critical", "high", "normal")

EMPTY = {
    "overdue": "Nothing is overdue.",
    "waiting": "Nothing is waiting or blocked.",
    "due_soon": "Nothing is due in the next {horizon} days (apart from anything listed above).",
    "deferred": "No deferral has reached its review date.",
    "review": "Nothing is awaiting review.",
    "facts": "No approved blocker or status facts.",
    "focus": ("No focus suggestion: nothing you can act on now is urgent, "
              "important or normal priority."),
}
SECTIONS = ("overdue", "waiting", "due_soon", "deferred", "review")


class BriefingError(KaguyaError):
    """Invalid briefing options."""


@dataclass
class Line:
    """One briefing entry. ``id`` is always set; ``source`` where there is one."""

    kind: str  # commitment | candidate | closure | fact
    id: str
    title: str
    reason: str
    source: Optional[str] = None  # path:line
    state: Optional[str] = None
    due: Optional[str] = None
    owner: Optional[str] = None
    next_action: Optional[str] = None
    notes: List[str] = field(default_factory=list)
    commitment_id: Optional[str] = None  # for closures
    label: Optional[str] = None  # how far the entry is to be trusted

    @property
    def short_id(self) -> str:
        return self.id[:8]


@dataclass
class Briefing:
    as_of: str
    horizon_days: int
    focus_limit: int
    secretary_mode: bool
    sections: Dict[str, List[Line]]
    focus: List[Line]
    other_deferred: Dict[str, Any]
    files_awaiting_review: int
    facts: List[Line] = field(default_factory=list)
    facts_awaiting_review: int = 0
    project_state: List[Line] = field(default_factory=list)
    planning: List[Line] = field(default_factory=list)  # one next action per project

    def empty_message(self, name: str) -> str:
        return EMPTY[name].format(horizon=self.horizon_days)

    def to_dict(self) -> Dict[str, Any]:
        def lines(items):
            return [dict(asdict(i), short_id=i.short_id) for i in items]

        return {
            "schema_version": SCHEMA_VERSION,
            "as_of": self.as_of,
            "horizon_days": self.horizon_days,
            "focus_limit": self.focus_limit,
            "secretary_mode": self.secretary_mode,
            "read_only": True,
            "note": "Built from stored data only. Nothing was read from sources or written.",
            "sections": {
                name: {"count": len(self.sections[name]), "items": lines(self.sections[name]),
                       "empty": self.empty_message(name) if not self.sections[name] else None}
                for name in SECTIONS
            },
            "other_deferred": self.other_deferred,
            "files_awaiting_review": self.files_awaiting_review,
            "focus": {"count": len(self.focus), "items": lines(self.focus),
                      "empty": self.empty_message("focus") if not self.focus else None},
            "project_state": {"count": len(self.project_state),
                              "items": lines(self.project_state),
                              "note": "Derived on request from approved data; not stored."},
            "planning": {"count": len(self.planning), "items": lines(self.planning),
                         "note": "One suggested next action per project with open work; "
                                 "derived, not stored; nothing changes until you act."},
            "facts": {"count": len(self.facts), "items": lines(self.facts),
                      "awaiting_review": self.facts_awaiting_review,
                      "empty": self.empty_message("facts") if not self.facts else None},
        }


def resolve_horizon(value: Optional[int]) -> int:
    """``--horizon``, else ``$KAGUYA_BRIEF_HORIZON``, else 7 days."""
    source = "--horizon"
    if value is None:
        raw = os.environ.get(HORIZON_ENV)
        if not raw:
            return DEFAULT_HORIZON_DAYS
        source = HORIZON_ENV
        try:
            value = int(raw)
        except ValueError:
            raise BriefingError(f"{source} must be a whole number of days, not {raw!r}")
    if not 0 <= value <= MAX_HORIZON_DAYS:
        raise BriefingError(f"{source} must be between 0 and {MAX_HORIZON_DAYS} days")
    return value


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _owner(c: Commitment) -> str:
    return "you" if c.owner == "self" else (c.owner or "unassigned")


def _source(c: Commitment) -> Optional[str]:
    if not c.source_path:
        return None
    return f"{c.source_path}:{c.line}" if c.line else c.source_path


def _blocking(c: Commitment, by_id: Dict[str, Commitment]) -> List[str]:
    out = []
    for dep in c.depends_on:
        other = by_id.get(dep)
        if other is not None and other.state in S.LIVE:
            out.append(f"{dep[:8]} \"{other.title}\" ({other.state})")
    return out


def _commitment_line(c: Commitment, reason: str, notes: Optional[List[str]] = None) -> Line:
    return Line(kind="commitment", id=c.id, title=c.title, reason=reason, source=_source(c),
                state=c.state, due=c.due, owner=_owner(c), next_action=c.next_action,
                notes=notes or [])


def _focus_reason(r: Ranked, position: int, today: date) -> str:
    c = r.commitment
    parts = [f"#{position} in priority order among what you can act on now"]
    if c.due:
        days = (date.fromisoformat(c.due) - today).days
        parts.append("overdue by " + _plural(-days, "day") if days < 0
                     else "due today" if days == 0 else "due in " + _plural(days, "day"))
    else:
        parts.append("no due date")
    if c.importance:
        parts.append(f"importance {c.importance} (set by you: {c.importance_reason})")
    else:
        parts.append("importance not rated")
    if c.owner == "self":
        parts.append("you own it")
    elif c.owner:
        parts.append(f"owned by {c.owner}, so your part may be to follow up")
    else:
        parts.append("no owner recorded")
    if c.state == S.IN_PROGRESS:
        parts.append("already in progress")
    if c.priority_override:
        parts.append(f"you set its priority to {c.priority_override} ({c.override_reason})")
    else:
        parts.append(f"computed priority {r.band}")
    return "; ".join(parts)


def _fact_lines(facts: List[ProjectFact], versions: Optional[Dict[Any, str]]) -> List[Line]:
    """Approved blockers, then active status facts: provenance, never the raw excerpt."""
    out = []
    for category in (FactCategory.BLOCKER, FactCategory.STATUS):
        chosen = sorted((f for f in facts if f.state == FactState.ACTIVE
                         and f.category == category and f.is_approved),
                        key=lambda f: (f.source_path, f.line, f.id))
        for f in chosen:
            notes = []
            if versions is not None and versions.get((f.source_id, f.source_path),
                                                     f.source_hash) != f.source_hash:
                notes.append("file changed since approval")
            out.append(Line(kind="fact", id=f.id, title=f.text,
                            reason=f"approved {category} fact",
                            source=f"{f.source_path}:{f.line}", state=f.state,
                            label=f"approved {str(f.approved_at)[:10]}", notes=notes))
    return out


def build_briefing(commitments: List[Commitment], queue_items: List[QueueItem],
                   today: date, horizon_days: int = DEFAULT_HORIZON_DAYS,
                   focus_limit: int = DEFAULT_FOCUS, secretary_mode: bool = False,
                   facts: Optional[List[ProjectFact]] = None,
                   versions: Optional[Dict[Any, str]] = None,
                   project_state: Optional[List[Line]] = None,
                   planning: Optional[List[Line]] = None) -> Briefing:
    """Pure function: the same inputs always give the same briefing."""
    if not 0 <= horizon_days <= MAX_HORIZON_DAYS:
        raise BriefingError(f"horizon must be between 0 and {MAX_HORIZON_DAYS} days")
    if not 1 <= focus_limit <= MAX_FOCUS:
        raise BriefingError(f"focus must be between 1 and {MAX_FOCUS}")
    by_id = {c.id: c for c in commitments}
    ranked = rank(commitments, today)  # a view; never writes
    order = {r.commitment.id: r.rank for r in ranked}

    def by_due_then_rank(c: Commitment):
        return (c.due or "9999-12-31", order.get(c.id, 0), c.id)

    active = [c for c in commitments if c.state in S.ACTIVE]
    overdue, waiting, due_soon = [], [], []
    for c in active:
        days = (date.fromisoformat(c.due) - today).days if c.due else None
        blocking = _blocking(c, by_id)
        held = []
        if c.waiting_on:
            held.append(f"waiting on: {c.waiting_on}")
        if blocking:
            held.append("blocked by " + ", ".join(blocking))
        if days is not None and days < 0:
            reason = (f"due {c.due}, {_plural(-days, 'day')} ago, and still "
                      f"{'in progress' if c.state == S.IN_PROGRESS else 'open'}")
            overdue.append(_commitment_line(c, reason, held))
        elif held:
            when = (f"; due {c.due} (in {_plural(days, 'day')})" if days is not None else "")
            waiting.append(_commitment_line(c, "; ".join(held) + when))
        elif days is not None and days <= horizon_days:
            when = "today" if days == 0 else f"in {_plural(days, 'day')}"
            reason = f"due {when} ({c.due}), within your {horizon_days}-day horizon"
            due_soon.append(_commitment_line(c, reason))
    overdue.sort(key=lambda line: by_due_then_rank(by_id[line.id]))
    due_soon.sort(key=lambda line: by_due_then_rank(by_id[line.id]))
    waiting.sort(key=lambda line: (order.get(line.id, 0), line.id))

    deferred_due, later, undated = [], [], 0
    for c in commitments:
        if c.state != S.DEFERRED:
            continue
        if not c.defer_until:
            undated += 1
            continue
        until = date.fromisoformat(c.defer_until)
        if until > today:
            later.append(c.defer_until)
            continue
        days = (today - until).days
        when = "today" if days == 0 else f"{_plural(days, 'day')} ago"
        reason = (f"review date {c.defer_until} arrived {when}; deferred because: "
                  f"{c.deferred_reason or '(no reason recorded)'}; resume, complete or "
                  "defer it again")
        deferred_due.append(_commitment_line(c, reason))
    deferred_due.sort(key=lambda line: (by_id[line.id].defer_until, line.id))
    other_deferred = {"not_yet_due": len(later), "next_review": min(later) if later else None,
                      "no_review_date": undated}

    review: List[Line] = []
    open_items = [i for i in queue_items if i.status in QueueStatus.OPEN]
    closures = sorted((i for i in open_items if i.kind == ItemKind.CLOSURE),
                      key=lambda i: (i.created_at, i.id))
    candidates = sorted((i for i in open_items if i.kind == ItemKind.CANDIDATE),
                        key=lambda i: (i.path, i.data.get("line") or 0, i.id))
    for i in closures:
        d = i.data
        review.append(Line(
            kind="closure", id=i.id, title=d.get("commitment_title", ""),
            reason=f"suggests closing commitment {d['commitment_id'][:8]}: {d['explanation']}",
            source=(f"{i.path}:{d['evidence_line']}" if d.get("evidence_line") else i.path),
            state=i.status, commitment_id=d["commitment_id"],
            label="suggestion: the commitment stays open until you approve"))
    for i in candidates:
        d = i.data
        bits = [f"rule {d.get('rule')}"]
        if d.get("due"):
            bits.append(f"due {d['due']}")
        bits.append(f"owner {d.get('owner') or 'unassigned'}")
        if not d.get("next_action"):
            bits.append("needs a next action to approve")
        review.append(Line(
            kind="candidate", id=i.id, title=d.get("title", ""),
            reason="proposed commitment found by a rule; " + ", ".join(bits),
            source=f"{i.path}:{d.get('line')}", state=i.status, due=d.get("due"),
            owner=d.get("owner") or "unassigned", next_action=d.get("next_action") or None,
            label="rule-detected suggestion, not an approved commitment"))
    files_waiting = sum(1 for i in open_items if i.kind == ItemKind.FILE)

    focus = []
    for r in ranked:
        c = r.commitment
        if c.state not in S.ACTIVE or r.band not in FOCUS_BANDS:
            continue  # waiting, blocked, deferred and low priority are never suggested
        position = len(focus) + 1
        focus.append(_commitment_line(c, _focus_reason(r, position, today)))
        if len(focus) == focus_limit:
            break

    return Briefing(
        as_of=today.isoformat(), horizon_days=horizon_days, focus_limit=focus_limit,
        secretary_mode=secretary_mode,
        sections={"overdue": overdue, "waiting": waiting, "due_soon": due_soon,
                  "deferred": deferred_due, "review": review},
        focus=focus, other_deferred=other_deferred, files_awaiting_review=files_waiting,
        facts=_fact_lines(facts or [], versions),
        facts_awaiting_review=sum(1 for i in open_items if i.kind == ItemKind.FACT),
        project_state=list(project_state or []),
        planning=list(planning or []),
    )


def project_state_lines(policy, today: date) -> List[Line]:
    """One line per project: state, one reason, one next action, blockers or conflicts."""
    from .context import context_for_project
    from .proposals import derive_proposals
    from .state import derive_state

    out = []
    for p in sorted(policy.store.projects(), key=lambda p: (p.name.lower(), p.id)):
        ctx = context_for_project(policy, p, today)
        state = derive_state(ctx)
        proposals = derive_proposals(ctx, state)
        pick = next((x for x in proposals if x.type == "choose_next_action"),
                    proposals[0] if proposals else None)
        notes = []
        if state.blockers.value:
            notes.append(f"{state.blockers.value} blocker(s): {state.blockers.reasons[0]}")
        if state.conflicts.value:
            notes.append(f"{state.conflicts.value} conflict(s): {state.conflicts.reasons[0]}")
        source = None
        if pick and pick.evidence:
            source = pick.evidence[0].ref.strip("[]")
        elif state.overall.evidence:
            source = state.overall.evidence[0].ref.strip("[]")
        out.append(Line(kind="project", id=p.id, title=p.name,
                        reason=f"{state.overall.value}: {state.overall.reasons[0]}",
                        source=source, state=state.overall.value,
                        next_action=pick.next_action if pick else None, notes=notes,
                        label=f"derived, confidence {state.confidence.value}"))
    return out


def briefing_from_store(store, today: date, horizon_days: int, focus_limit: int) -> Briefing:
    """Read stored data (no lock, no source access, no writes) and build the briefing."""
    from .permissions import SourcePolicy
    from .planning import plan_lines
    from .standing import Standing, approved_versions  # stored metadata only

    config = store.load_config()
    versions = approved_versions(store)
    standing = Standing(store, versions)  # revoked sources are not used (docs/INTELLIGENCE.md)
    return build_briefing(standing.keep(store.commitments()), store.queue_items(), today,
                          horizon_days, focus_limit, bool(config.get("secretary_mode")),
                          facts=standing.keep(store.facts()), versions=versions,
                          project_state=project_state_lines(SourcePolicy(store), today),
                          planning=plan_lines(SourcePolicy(store), today))
