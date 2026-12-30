"""Project state, derived on request from the context layer. Never stored as truth.

``derive_state(ctx)`` applies fixed rules (docs/INTELLIGENCE.md). Every
field says what its value is, why, and which evidence it rests on. Where
there is no evidence the value is "unknown" or "not enough evidence".

Rules:

- **status:** the newest approved, active status fact (by approval time, then
  by the file version it came from, then line). Older active status facts
  are superseded for the current view only: they stay stored and are listed
  as history.
- **conflicts:** two active status facts from the same file version with
  different text; or a newer-approved status whose file version was observed
  *before* the version an older-approved status came from (the order of
  approval and the order of the files disagree).
- **stale:** a fact whose file changed since its approved version; a current
  status approved more than ``STALE_DAYS`` days ago.
- **focus:** the newest active milestone fact, else the newest goal fact.
- **overdue:** open or in-progress commitments due before today; overdue
  work raises urgency.
- **blockers:** active blocker facts and commitments blocked by a live
  dependency. Any unresolved blocker marks the project blocked.
- **waiting:** commitments waiting on someone or something.
- **progress:** commitments completed in the last ``RECENT_DAYS`` days.
- **overall:** unknown (no approved evidence) → blocked → at risk (overdue)
  → active → no open work.
- **confidence:** high, lowered to medium by a missing or stale status or a
  context with no facts, and to low by a conflict or no evidence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, List, Optional

from .context import RECENT_DAYS, Element, ProjectContext, day_of
from .models import CommitmentState as S, FactCategory as C, ItemKind

STALE_DAYS = 30
UNKNOWN = "unknown"
NOT_ENOUGH = "not enough evidence"
LEVELS = ("high", "medium", "low")


@dataclass
class StateField:
    value: Any
    reasons: List[str] = field(default_factory=list)
    evidence: List[Element] = field(default_factory=list)

    def refs(self) -> List[str]:
        return [e.ref for e in self.evidence]

    def to_dict(self) -> Dict[str, Any]:
        return {"value": self.value, "reasons": list(self.reasons),
                "evidence": [{"kind": e.kind, "id": e.id, "ref": e.ref, "path": e.path,
                              "line": e.line, "version": e.version, "approval": e.approval}
                             for e in self.evidence]}


@dataclass
class Conflict:
    kind: str
    explanation: str
    evidence: List[Element]


@dataclass
class ProjectState:
    label: str
    on: str
    overall: StateField
    status: StateField
    focus: StateField
    open: StateField
    overdue: StateField
    blockers: StateField
    waiting: StateField
    progress: StateField
    stale: StateField
    conflicts: StateField
    missing: StateField
    urgency: StateField
    confidence: StateField
    superseded: List[Element] = field(default_factory=list)
    conflict_list: List[Conflict] = field(default_factory=list)
    derived: bool = True  # never stored

    FIELDS = ("overall", "status", "focus", "open", "overdue", "blockers", "waiting",
              "progress", "stale", "conflicts", "missing", "urgency", "confidence")
    current_status: Optional[Element] = None  # the newest approved status, even if conflicting

    def status_history(self) -> List[Dict[str, Any]]:
        """Every approved active status, newest first; older ones superseded, never retired."""
        out = []
        if self.current_status is not None:
            out.append({"text": self.current_status.obj.text, "ref": self.current_status.ref,
                        "role": "current", "superseded_by": None})
        for e in reversed(self.superseded):
            out.append({"text": e.obj.text, "ref": e.ref, "role": "superseded",
                        "superseded_by": self.current_status.id})
        return out

    def to_dict(self) -> Dict[str, Any]:
        d = {name: getattr(self, name).to_dict() for name in self.FIELDS}
        d.update(label=self.label, on=self.on, derived=True,
                 note="Derived from approved stored data on request; never stored.",
                 superseded=[e.ref for e in self.superseded],
                 status_history=self.status_history())
        return d


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip()


def _status_order(ctx: ProjectContext, e: Element):
    f = e.obj
    return (f.approved_at or "", ctx.observed.get((f.source_id, f.source_path, f.source_hash), ""),
            f.line, f.id)


def _changed_since(e: Element) -> bool:
    return "file changed since" in e.notes


def derive_state(ctx: ProjectContext) -> ProjectState:
    on = ctx.on
    # --- status, superseded, conflicts --------------------------------------------
    statuses = sorted(ctx.facts_of(C.STATUS), key=lambda e: _status_order(ctx, e))
    conflicts: List[Conflict] = []
    by_version: Dict[Any, List[Element]] = {}
    for e in statuses:
        by_version.setdefault((e.source_id, e.path, e.version), []).append(e)
    for (_, path, _), group in sorted(by_version.items(), key=lambda kv: str(kv[0])):
        if len({_norm(e.obj.text) for e in group}) > 1:
            conflicts.append(Conflict(
                "same-version statuses",
                f"{path} states {len(group)} different statuses in the same approved version",
                group))
    current: Optional[Element] = statuses[-1] if statuses else None
    superseded = statuses[:-1]
    if current is not None:
        cur_obs = ctx.observed.get((current.source_id, current.path, current.version), "")
        for older in superseded:
            old_obs = ctx.observed.get((older.source_id, older.path, older.version), "")
            if cur_obs and old_obs and old_obs > cur_obs and older.version != current.version:
                conflicts.append(Conflict(
                    "approval order",
                    "the newest approved status comes from an older file version than a "
                    "status approved before it",
                    [current, older]))
    if current is None:
        status = StateField(UNKNOWN, ["no approved status fact"])
    else:
        reasons = [f"newest approved status fact ({current.approval})"]
        if superseded:
            reasons.append(f"supersedes {len(superseded)} older approved status fact(s) for "
                           "the current view; they are kept as history")
        status = StateField(current.obj.text, reasons, [current])
        if any(current in c.evidence for c in conflicts):
            status = StateField("conflicting", ["approved status facts disagree; see conflicts"],
                                [e for c in conflicts for e in c.evidence])

    # --- stale ---------------------------------------------------------------------
    stale_items, stale_reasons = [], []
    for e in ctx.facts:
        if _changed_since(e):
            stale_items.append(e)
            stale_reasons.append(f"{e.obj.category} fact {e.id[:8]}: its file changed since "
                                 "the approved version")
    if current is not None and current not in stale_items:
        approved = day_of(current.obj.approved_at)
        if approved and (on - approved).days > STALE_DAYS:
            stale_items.append(current)
            stale_reasons.append(f"current status was approved {(on - approved).days} days "
                                 f"ago (more than {STALE_DAYS})")
    stale = StateField(len(stale_items), stale_reasons or ["no stale approved facts"], stale_items)
    status_stale = current is not None and current in stale_items

    # --- focus -----------------------------------------------------------------------
    for cats, what in (((C.MILESTONE,), "milestone"), ((C.GOAL,), "goal")):
        items = sorted(ctx.facts_of(*cats), key=lambda e: (e.obj.approved_at or "", e.id))
        if items:
            e = items[-1]
            focus = StateField(e.obj.text, [f"newest approved {what} fact ({e.approval})"]
                               + ([f"{len(items) - 1} other approved {what}(s)"]
                                  if len(items) > 1 else []), [e])
            break
    else:
        focus = StateField(UNKNOWN, ["no approved milestone or goal fact"])

    # --- commitments ---------------------------------------------------------------
    live = ctx.live()
    active = [e for e in live if e.obj.state in S.ACTIVE]
    open_ = StateField(len(live), [f"{len(active)} open or in progress, "
                                   f"{len(live) - len(active)} deferred (approved commitments)"]
                       if live else ["no open approved commitments"], live)
    overdue_items = [e for e in active if e.obj.due and date.fromisoformat(e.obj.due) < on]
    overdue = StateField(len(overdue_items),
                         [f"{e.obj.title}: due {e.obj.due}" for e in overdue_items]
                         or ["nothing overdue"], overdue_items)
    soon = [e for e in active if e.obj.due and 0 <= (date.fromisoformat(e.obj.due) - on).days <= 2]
    if overdue_items:
        urgency = StateField("high", [f"{len(overdue_items)} overdue commitment(s)"],
                             overdue_items)
    elif soon:
        urgency = StateField("elevated", [f"{len(soon)} commitment(s) due within 2 days"], soon)
    elif active:
        urgency = StateField("normal", ["open work, nothing due within 2 days"])
    else:
        urgency = StateField("none", ["no open work"])

    blocker_items = list(ctx.facts_of(C.BLOCKER))
    blocker_reasons = [f"approved blocker: {e.obj.text}" for e in blocker_items]
    for e in active:
        deps = ctx.blocking.get(e.id)
        if deps:
            blocker_items.append(e)
            blocker_reasons.append(f"{e.obj.title} is blocked by "
                                   + ", ".join(f"{d.title} ({d.state})" for d in deps))
    blockers = StateField(len(blocker_items), blocker_reasons or ["no unresolved blockers"],
                          blocker_items)
    waiting_items = [e for e in live if e.obj.waiting_on]
    waiting = StateField(len(waiting_items),
                         [f"{e.obj.title}: waiting on {e.obj.waiting_on}" for e in waiting_items]
                         or ["nothing is waiting"], waiting_items)

    done = [e for e in ctx.commitments if e.obj.state == S.COMPLETED
            and day_of(e.obj.completed_at)
            and 0 <= (on - day_of(e.obj.completed_at)).days <= RECENT_DAYS]
    progress = StateField(len(done), [f"completed {e.obj.title} on "
                                      f"{str(e.obj.completed_at)[:10]}" for e in done]
                          or [f"no commitment completed in the last {RECENT_DAYS} days"], done)

    # --- missing -----------------------------------------------------------------------
    missing = []
    if not ctx.source_ids:
        missing.append("no sources are mapped to this project")
    elif not ctx.active_source_ids:
        missing.append("every mapped source has been revoked" if not ctx.disabled_source_ids
                       else "every mapped source has been revoked or disabled")
    if current is None:
        missing.append("no approved status fact")
    if focus.value == UNKNOWN:
        missing.append("no approved milestone or goal")
    if not live:
        missing.append("no open approved commitments")
    elif not any(e.obj.next_action for e in active):
        missing.append("no open commitment with a next action")
    pending_facts = [e for e in ctx.pending if e.obj.kind == ItemKind.FACT]
    if ctx.pending:
        missing.append(f"{len(ctx.pending)} review item(s) pending, not used until approved")
    if ctx.excluded:
        missing.append(f"{len(ctx.excluded)} item(s) from revoked or disabled sources excluded")
    missing_f = StateField(len(missing), missing or ["nothing obviously missing"],
                           pending_facts)

    conflicts_f = StateField(len(conflicts), [c.explanation for c in conflicts]
                             or ["no conflicts found among approved status facts"],
                             [e for c in conflicts for e in c.evidence])

    # --- overall and confidence ------------------------------------------------------
    if not ctx.has_evidence:
        overall = StateField(UNKNOWN, [NOT_ENOUGH + ": no approved facts or commitments"])
    elif blocker_items:
        overall = StateField("blocked", [blocker_reasons[0]], blocker_items)
    elif overdue_items:
        overall = StateField("at risk", [f"{len(overdue_items)} overdue commitment(s)"],
                             overdue_items)
    elif live or current is not None:
        why = ([f"{len(live)} open commitment(s)"] if live else []) + (
            [f"status: {status.value}"] if current is not None else [])
        overall = StateField("active", ["; ".join(why)], live[:1] + ([current] if current else []))
    else:
        overall = StateField("no open work", ["no open commitments; only completed work "
                                              "or non-status facts"], ctx.commitments[:1])

    level, why = 0, []

    def lower(to: int, reason: str):
        nonlocal level
        level = max(level, to)
        why.append(reason)

    if not ctx.has_evidence:
        lower(2, NOT_ENOUGH)
    if conflicts:
        lower(2, f"{len(conflicts)} conflict(s) among approved facts")
    if current is None and ctx.has_evidence:
        lower(1, "no approved status fact")
    if status_stale:
        lower(1, "the current status may be stale")
    if ctx.has_evidence and not ctx.facts:
        lower(1, "based on commitments only, no approved facts")
    if not why:
        why.append("current status, no conflicts, nothing stale")
    confidence = StateField(LEVELS[level], why)

    return ProjectState(ctx.label, on.isoformat(), overall, status, focus, open_, overdue,
                        blockers, waiting, progress, stale, conflicts_f, missing_f, urgency,
                        confidence, superseded, conflicts, current_status=current)
