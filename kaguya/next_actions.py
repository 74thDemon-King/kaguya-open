"""Ordered next actions for one project, derived from its approved context. Changes nothing.

``order_actions(ctx, state)`` applies fixed rules (docs/PLANNING.md):

- **Eligible work:** approved commitments of the project that are open or in
  progress. Completed and deleted work never appears; deferred work is held;
  work from revoked or disabled sources is already absent from the context.
- **Ready:** no open dependency and not waiting on anyone. Only ready work is
  suggested as something to do.
- **Dependencies:** a commitment blocked by open work is not suggested. The
  ready commitment at the end of its dependency chain is suggested instead
  ("unblocks ..."), and takes the better of its own priority and the priority
  of the work it unblocks. A chain that ends in deferred or waiting work, in a
  cycle, or outside the project is held, with the reason.
- **Waiting:** one "follow up" action per person or thing waited on, after
  every ready action.
- **Order:** effective priority rank (each commitment ranked as if nothing blocked
  it; an unblocker takes the best rank of itself and what it unblocks), then its
  own rank, then id; follow-ups last.
- **Duplicates:** two ready commitments with the same next action give one
  action that cites both.
- **Effort:** a rule estimate from the first word(s) of the next action:
  quick, moderate or substantial; never a measurement.
- **Confidence:** fixed per rule, capped by the project state's confidence.
- **No safe action:** when nothing is ready and nothing waits on someone, the
  result says why instead of suggesting held work.

Every action requires the owner's confirmation through an existing command;
its lifecycle state is ``proposed`` (it is derived, never stored; when the
owner acts or the evidence changes it is simply no longer derived). Its id is
a hash of its kind, subject and text, so the same situation gives the same id.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Optional, Tuple

from .context import Element, ProjectContext
from .models import CommitmentState as S
from .priority import rank as priority_rank

PROPOSED = "proposed"
EFFORTS = ("quick", "moderate", "substantial")
# Fixed per rule: how directly the evidence supports the action, not a probability.
CONFIDENCE = {"do": 0.8, "unblock": 0.8, "follow_up": 0.6}
CAP = {"high": 1.0, "medium": 0.7, "low": 0.5}

# The first words of a next action. Rules, not measurements (docs/PLANNING.md).
QUICK = ("email", "e-mail", "call", "phone", "send", "reply", "respond", "ask", "book",
         "schedule", "check", "confirm", "message", "text", "ping", "follow up", "follow-up",
         "remind", "pay", "sign", "submit", "forward", "share", "order", "buy", "print",
         "cancel", "rsvp", "file", "upload", "download", "tell", "invite", "accept")
SUBSTANTIAL = ("write", "draft", "build", "implement", "design", "research", "analyse",
               "analyze", "develop", "refactor", "migrate", "prepare", "plan", "create",
               "rewrite", "organise", "organize", "study", "learn", "restructure", "redesign",
               "investigate", "produce", "compose")


def estimate_effort(text: str) -> Tuple[str, str]:
    """(category, reason) from the first word(s) of the action text."""
    words = re.sub(r"[^\w\s-]", " ", (text or "").lower()).split()
    head = " ".join(words[:2])
    for verbs, category in ((QUICK, "quick"), (SUBSTANTIAL, "substantial")):
        for verb in verbs:
            if head == verb or head.startswith(verb + " ") or (words and words[0] == verb):
                return category, (f"effort {category}: the action starts with \"{verb}\" "
                                  "(a rule estimate, not a measurement)")
    first = words[0] if words else "(empty)"
    return "moderate", (f"effort moderate: no effort rule matches \"{first}\" (the default; "
                        "a rule estimate, not a measurement)")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip().rstrip(".")


@dataclass
class PlanAction:
    kind: str  # do | unblock | follow_up
    subject: Dict[str, str]  # the commitment it acts on (or the first of a group)
    project: Dict[str, Optional[str]]
    text: str
    reasons: List[str]
    evidence: List[Element]
    dependencies: List[Dict[str, str]]  # what this action waits for (empty when ready)
    unblocks: List[Dict[str, str]]  # open work that becomes possible after it
    effort: str
    urgency: str
    confidence: float
    command: str
    requires_confirmation: bool = True
    state: str = PROPOSED
    rank: Tuple[int, int, str] = (0, 0, "")
    id: str = ""

    def __post_init__(self):
        key = "\x00".join(("plan-action", self.kind, self.subject.get("id", ""), _norm(self.text)))
        self.id = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]

    @property
    def refs(self) -> List[str]:
        return [e.ref for e in self.evidence]

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "subject": dict(self.subject),
                "project": dict(self.project), "text": self.text, "reasons": list(self.reasons),
                "evidence": self.refs, "evidence_ids": [e.id for e in self.evidence],
                "dependencies": list(self.dependencies), "unblocks": list(self.unblocks),
                "effort": self.effort, "urgency": self.urgency, "confidence": self.confidence,
                "command": self.command, "requires_confirmation": self.requires_confirmation,
                "state": self.state, "stored": False}


@dataclass
class Ordering:
    actions: List[PlanAction] = field(default_factory=list)
    held: List[Dict[str, Any]] = field(default_factory=list)  # open work not suggested, and why
    no_action: Optional[str] = None  # why there is no safe next action


def _ref(e: Element) -> Dict[str, str]:
    return {"id": e.id, "title": e.obj.title, "state": e.obj.state, "ref": e.ref}


def order_actions(ctx: ProjectContext, state) -> Ordering:
    out = Ordering()
    project = {"id": ctx.project.id if ctx.project else None, "label": ctx.label}
    cap = CAP.get(state.confidence.value, 0.5)
    capped = (lambda rule: min(CONFIDENCE[rule], cap))
    cap_note = (f"confidence capped at {cap} because the project state's confidence is "
                f"{state.confidence.value}" if cap < 1.0 else None)
    els = {e.id: e for e in ctx.commitments}
    live = ctx.live()
    active = [e for e in live if e.obj.state in S.ACTIVE]
    ready = {e.id: e for e in active if not ctx.blocking.get(e.id) and not e.obj.waiting_on}

    def rank(e):
        r = ctx.ranked.get(e.id)
        return r.rank if r else 10 ** 6

    # Blocked work ranks in the "waiting" band; what it would rank once unblocked is what
    # the work that unblocks it inherits.
    free = {r.commitment.id: r for r in priority_rank(
        [replace(e.obj, depends_on=[], waiting_on=None) for e in live], ctx.on)}

    def own(e):
        return free[e.id].rank if e.id in free else 10 ** 6

    def freed_label(x):
        r = free.get(x.id)
        return f"{x.obj.title} (priority {r.band}; {r.urgency})" if r else x.obj.title

    # --- dependency chains: which ready work unblocks which held work ------------------
    unblocks: Dict[str, List[Element]] = {}
    for e in live:
        if e.obj.state == S.DEFERRED:
            until = f" until {e.obj.defer_until}" if e.obj.defer_until else ""
            out.held.append({**_ref(e), "why": f"deferred{until}: {e.obj.deferred_reason}"})
            continue
        if e.id in ready:
            continue
        if not ctx.blocking.get(e.id):  # waiting on someone: handled as a follow-up
            continue
        leaves, stuck, seen, todo = [], [], {e.id}, list(ctx.blocking[e.id])
        while todo:
            d = todo.pop(0)
            if d.id in seen:
                stuck.append(f"{d.title} is part of a dependency cycle")
                continue
            seen.add(d.id)
            if d.id in ready:
                leaves.append(ready[d.id])
            elif d.id not in els:
                stuck.append(f"{d.title} is outside this project's approved context")
            elif d.state == S.DEFERRED:
                stuck.append(f"{d.title} is deferred")
            elif d.waiting_on and not ctx.blocking.get(d.id):
                stuck.append(f"{d.title} is waiting on {d.waiting_on}")
            else:
                todo.extend(ctx.blocking.get(d.id, []))
        for leaf in leaves:
            unblocks.setdefault(leaf.id, []).append(e)
        if not leaves:
            out.held.append({**_ref(e), "why": "blocked: " + "; ".join(stuck or ["no ready step"])})

    # --- ready work -----------------------------------------------------------------------
    by_text: Dict[str, PlanAction] = {}
    for e in sorted(ready.values(), key=lambda e: (rank(e), e.id)):
        r = ctx.ranked.get(e.id)
        freed = sorted(unblocks.get(e.id, []), key=lambda x: (rank(x), x.id))
        effort, effort_why = estimate_effort(e.obj.next_action)
        reasons = ["ready: no open dependency and not waiting on anyone"]
        if r:
            reasons.append(f"priority {r.band} ({r.urgency}); " + "; ".join(r.reasons[1:2]))
        if freed:
            reasons.append("unblocks " + ", ".join(freed_label(x) for x in freed))
        reasons.append(effort_why)
        if cap_note:
            reasons.append(cap_note)
        effective = min([own(e)] + [own(x) for x in freed])
        key = _norm(e.obj.next_action)
        if key in by_text:  # the same action for two commitments: one action, both cited
            a = by_text[key]
            a.evidence.append(e)
            a.reasons.insert(1, f"also covers {e.obj.title}")
            a.unblocks += [_ref(x) for x in freed]
            a.rank = min(a.rank, (effective, rank(e), e.id))
            continue
        kind = "unblock" if freed else "do"
        a = PlanAction(
            kind, {"kind": "commitment", "id": e.id, "label": e.obj.title}, project,
            e.obj.next_action, reasons, [e] + freed, [], [_ref(x) for x in freed], effort,
            r.urgency if r else "none", capped(kind),
            f"kaguya commitment start {e.id[:8]}" if e.obj.state == S.OPEN
            else f"kaguya commitment complete {e.id[:8]} --note TEXT",
            rank=(effective, rank(e), e.id))
        by_text[key] = a
        out.actions.append(a)
    out.actions.sort(key=lambda a: a.rank)

    # --- follow-ups on waiting work, after ready work -------------------------------------
    groups: Dict[str, List[Element]] = {}
    for e in active:
        if e.obj.waiting_on and not ctx.blocking.get(e.id):
            groups.setdefault(_norm(e.obj.waiting_on), []).append(e)
    follow = []
    for _, items in groups.items():
        items.sort(key=lambda x: (rank(x), x.id))
        who = items[0].obj.waiting_on
        titles = ", ".join(x.obj.title for x in items)
        worst = items[0]
        r = ctx.ranked.get(worst.id)
        reasons = [f"waiting on {who}: {titles}",
                   "following up is the only step you can take; Kaguya sends nothing itself",
                   estimate_effort("follow up")[1]]
        if cap_note:
            reasons.append(cap_note)
        follow.append(PlanAction(
            "follow_up", {"kind": "commitment", "id": worst.id, "label": worst.obj.title},
            project, f"Follow up with {who} about {titles}", reasons, items,
            [{"waiting_on": who}], [], "quick", r.urgency if r else "none",
            capped("follow_up"),
            f"kaguya commitment wait {worst.id[:8]} --clear --reason TEXT (once resolved)",
            rank=(rank(worst), rank(worst), worst.id)))
    out.actions += sorted(follow, key=lambda a: a.rank)

    # --- no safe action -----------------------------------------------------------------
    if not out.actions:
        if ctx.source_ids and not ctx.active_source_ids:
            out.no_action = "every mapped source is revoked or disabled, so there is no evidence"
        elif not ctx.source_ids and not live:
            out.no_action = "no sources are mapped to this project, so there is no evidence"
        elif not live:
            out.no_action = "there are no approved open commitments"
        else:
            out.no_action = ("every open commitment is deferred or blocked by work that cannot "
                             "move: " + "; ".join(f"{h['title']} ({h['why']})" for h in out.held))
    return out
