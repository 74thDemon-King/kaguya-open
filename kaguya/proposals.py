"""Grounded proposals, derived from a project's state. They change nothing.

``derive_proposals(ctx, state)`` returns ``Proposal`` objects built by fixed
rules (docs/INTELLIGENCE.md). A proposal names what Kaguya suggests and why,
cites its evidence, and says which existing command would carry it out. It
never modifies a fact, commitment, project, permission or queue item, and it
is not stored. Every proposal requires the owner's confirmation, through the
existing confirmed commands.

Lifecycle: a proposal is ``proposed`` while the evidence that produced it
holds. When the owner acts (or the evidence changes) it is no longer derived:
``resolved`` is implicit. Its id is a hash of its type, subject and evidence,
so the same situation always gives the same id.

Types, in the order they are listed:

- ``review_conflict``: approved status facts disagree;
- ``unblock_dependency``: a commitment is blocked by an open dependency, waits
  on someone, or an approved blocker fact is unresolved;
- ``update_stale_status``: the current status is stale;
- ``choose_next_action``: the first ready action of the planner
  (``next_actions.py``): ready work in priority order, where work that
  unblocks other work takes that work's priority; or a prompt to pick one
  when every open commitment is held;
- ``defer_or_reprioritize``: an overdue commitment that cannot move now (it is
  blocked or waiting): defer it with a review date, or change its priority
  (Milestone 8);
- ``clarify_missing``: status, milestone or goal, source mapping or review
  decisions are missing.

Proposals are derived fresh on every request, never stored: nothing in the
architecture needs them to persist (no queue item, no approval), and a stored
copy could go stale when the evidence changes.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .context import Element, ProjectContext
from .models import CommitmentState as S, ItemKind
from .next_actions import order_actions
from .state import ProjectState, UNKNOWN

PROPOSED = "proposed"
TYPES = ("review_conflict", "unblock_dependency", "update_stale_status", "choose_next_action",
         "defer_or_reprioritize", "clarify_missing")
# Fixed per rule: how directly the evidence supports the proposal, not a probability.
CONFIDENCE = {"conflict": 0.9, "dependency": 0.8, "blocker_fact": 0.7, "waiting": 0.6,
              "stale_changed": 0.8, "stale_age": 0.6, "next_action": 0.75, "held": 0.6,
              "defer": 0.6, "missing": 0.9}


@dataclass
class Proposal:
    type: str
    subject: Dict[str, str]  # {"kind": "project" | "commitment" | "fact", "id", "label"}
    explanation: str
    evidence: List[Element]
    confidence: float
    next_action: str
    command: Optional[str] = None  # the existing command that would do it (never run here)
    requires_confirmation: bool = True
    state: str = PROPOSED
    id: str = ""

    def __post_init__(self):
        key = "\x00".join([self.type, self.subject.get("kind", ""), self.subject.get("id", "")]
                          + sorted(e.id for e in self.evidence))
        self.id = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]

    @property
    def refs(self) -> List[str]:
        return [e.ref for e in self.evidence]

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "type": self.type, "subject": dict(self.subject),
                "explanation": self.explanation, "evidence": self.refs,
                "evidence_ids": [e.id for e in self.evidence], "confidence": self.confidence,
                "next_action": self.next_action, "command": self.command,
                "requires_confirmation": self.requires_confirmation, "state": self.state,
                "stored": False}


def _project(ctx: ProjectContext) -> Dict[str, str]:
    return {"kind": "project", "id": ctx.project.id if ctx.project else ",".join(ctx.source_ids),
            "label": ctx.label}


def _commitment(e: Element) -> Dict[str, str]:
    return {"kind": "commitment", "id": e.id, "label": e.obj.title}


def derive_proposals(ctx: ProjectContext, state: ProjectState) -> List[Proposal]:
    out: List[Proposal] = []
    name = ctx.label

    for c in state.conflict_list:
        ids = " or ".join(e.id[:8] for e in c.evidence)
        out.append(Proposal(
            "review_conflict", _project(ctx), f"Approved facts conflict: {c.explanation}.",
            c.evidence, CONFIDENCE["conflict"],
            f"Decide which status is current and retire the other ({ids}).",
            f"kaguya fact retire {c.evidence[-1].id[:8]} --reason TEXT"))

    for e in ctx.live():
        deps = ctx.blocking.get(e.id) if e.obj.state in S.ACTIVE else None
        if deps:
            d = deps[0]
            out.append(Proposal(
                "unblock_dependency", _commitment(e),
                f"{e.obj.title} is blocked by {d.title}, which is still {d.state}.",
                [e] + [x for x in ctx.commitments if x.id == d.id], CONFIDENCE["dependency"],
                f"Finish or unblock {d.title} first: {d.next_action}.", f"kaguya item {d.id[:8]}"))
        elif e.obj.waiting_on:
            out.append(Proposal(
                "unblock_dependency", _commitment(e),
                f"{e.obj.title} is waiting on {e.obj.waiting_on}.", [e], CONFIDENCE["waiting"],
                f"Follow up with {e.obj.waiting_on}, or clear the wait if it is resolved.",
                f"kaguya item {e.id[:8]}"))
    for e in ctx.facts_of("blocker"):
        out.append(Proposal(
            "unblock_dependency", {"kind": "fact", "id": e.id, "label": e.obj.text},
            f"An approved blocker is unresolved: {e.obj.text}.", [e], CONFIDENCE["blocker_fact"],
            "Resolve it, or retire the fact if it no longer blocks the work.",
            f"kaguya fact retire {e.id[:8]} --reason TEXT"))

    current = state.status.evidence[0] if (state.status.evidence
                                           and state.status.value != "conflicting") else None
    if current is not None and current in state.stale.evidence:
        changed = "file changed since" in current.notes
        out.append(Proposal(
            "update_stale_status", _project(ctx),
            ("The current status comes from an older version of its file."
             if changed else f"The current status for {name} has not been updated recently."),
            [current], CONFIDENCE["stale_changed" if changed else "stale_age"],
            f"Update the Status: line in {current.path}, then re-index, approve the file and "
            "scan for facts.", f"kaguya refresh SOURCE; kaguya fact scan SOURCE --commit"))

    first = next((a for a in order_actions(ctx, state).actions if a.kind != "follow_up"), None)
    if first is not None:
        e = first.evidence[0]
        r = ctx.ranked[e.id]
        why = f"Highest-priority commitment you can act on ({r.band} priority, {r.urgency})"
        if first.unblocks:
            why += "; it unblocks " + ", ".join(u["title"] for u in first.unblocks)
        out.append(Proposal(
            "choose_next_action", _commitment(e), why + ".", first.evidence,
            CONFIDENCE["next_action"], f"{e.obj.next_action}.", f"kaguya item {e.id[:8]}"))
    elif ctx.live():
        out.append(Proposal(
            "choose_next_action", _project(ctx),
            f"Every open commitment for {name} is waiting, blocked or deferred.",
            ctx.live(), CONFIDENCE["held"],
            "Choose one commitment to move forward, or add a new next action.",
            "kaguya commitments"))

    for e in ctx.live():
        held = ctx.blocking.get(e.id) or e.obj.waiting_on
        if e.obj.state in S.ACTIVE and held and e.obj.due and e.obj.due < ctx.on.isoformat():
            why = ("blocked by " + ", ".join(d.title for d in ctx.blocking[e.id])
                   if ctx.blocking.get(e.id) else f"waiting on {e.obj.waiting_on}")
            out.append(Proposal(
                "defer_or_reprioritize", _commitment(e),
                f"{e.obj.title} was due {e.obj.due} and cannot move now ({why}).", [e],
                CONFIDENCE["defer"],
                "Defer it with a review date, or change its priority, so it stops reading as "
                "overdue work you can act on. Kaguya changes nothing until you do.",
                f"kaguya commitment defer {e.id[:8]} --reason TEXT --until YYYY-MM-DD; or "
                f"kaguya commitment override {e.id[:8]} BAND --reason TEXT"))

    if not ctx.source_ids:
        out.append(Proposal("clarify_missing", _project(ctx),
                            f"No sources are mapped to {name}, so there is no evidence.", [],
                            CONFIDENCE["missing"], "Map an approved source to the project.",
                            f"kaguya project sources \"{name}\" --source SOURCE"))
    elif ctx.active_source_ids:
        if state.status.value == UNKNOWN:
            out.append(Proposal("clarify_missing", _project(ctx),
                                f"There is no approved status for {name}.", [],
                                CONFIDENCE["missing"],
                                "Add a 'Status:' line to a note in a mapped source, then "
                                "approve the file and scan for facts.",
                                "kaguya fact scan SOURCE --commit"))
        if state.focus.value == UNKNOWN:
            out.append(Proposal("clarify_missing", _project(ctx),
                                f"There is no approved milestone or goal for {name}.", [],
                                CONFIDENCE["missing"],
                                "Add a 'Milestone:' or 'Goal:' line to a mapped note.",
                                "kaguya fact scan SOURCE --commit"))
    pending = [e for e in ctx.pending if e.obj.kind in (ItemKind.FACT, ItemKind.CANDIDATE,
                                                         ItemKind.CLOSURE)]
    if pending:
        out.append(Proposal("clarify_missing", _project(ctx),
                            f"{len(pending)} proposal(s) for {name} are awaiting review and are "
                            "not used until approved.", pending, CONFIDENCE["missing"],
                            "Review them.", "kaguya queue list"))
    order = {t: n for n, t in enumerate(TYPES)}
    return sorted(out, key=lambda p: order[p.type])  # stable within a type
