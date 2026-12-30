"""Planning and decision support, derived from a project's approved context. Never stored.

``derive_plan(ctx)`` puts together, from the context layer only (approved
facts and commitments of the project's explicitly mapped, approved and enabled
sources):

- the current goal or milestone and the current state;
- open commitments, their dependencies, blockers, waiting items, recent
  progress, stale and conflicting information, and what is missing;
- ordered next actions (``next_actions.py``) and the work held back, with
  reasons;
- the bounded proposals (``proposals.py``), each naming the existing command
  or owner decision it needs.

``if_deferred(ctx, commitment_id)`` answers "what happens if I defer this?"
from the same data: the due date it keeps, the work that stays blocked, and
which action would be suggested instead. It never predicts an outcome.

Nothing here opens a source file, takes the lock or writes anything (not even
an audit event), so it works with Secretary Mode off, like the briefing. The
plan is recomputed on every request: stored, it would go stale the moment the
evidence changed (docs/PLANNING.md).
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any, Dict, List, Optional

from .context import Element, ProjectContext, context_for_project
from .models import CommitmentState as S
from .next_actions import Ordering, PlanAction, order_actions
from .proposals import Proposal, derive_proposals
from .state import ProjectState, StateField, derive_state

NOTE = "Derived from approved data on request; not stored. Nothing changes until you act."


@dataclass
class Plan:
    label: str
    on: str
    project: Dict[str, Optional[str]]
    state: ProjectState
    goal: StateField
    open: List[Element]
    dependencies: List[Dict[str, Any]]
    actions: List[PlanAction]
    held: List[Dict[str, Any]]
    no_action: Optional[str]
    proposals: List[Proposal]
    excluded: int = 0
    derived: bool = True
    execution: List[Dict[str, Any]] = field(default_factory=list)  # per action (Milestone 10)

    @property
    def first(self) -> Optional[PlanAction]:
        return self.actions[0] if self.actions else None

    def to_dict(self) -> Dict[str, Any]:
        st = self.state
        return {
            "label": self.label, "on": self.on, "project": dict(self.project),
            "derived": True, "stored": False, "note": NOTE,
            "goal": self.goal.to_dict(), "state": st.overall.to_dict(),
            "status": st.status.to_dict(), "confidence": st.confidence.to_dict(),
            "open": [{"id": e.id, "title": e.obj.title, "state": e.obj.state, "ref": e.ref}
                     for e in self.open],
            "dependencies": self.dependencies,
            "blockers": st.blockers.to_dict(), "waiting": st.waiting.to_dict(),
            "progress": st.progress.to_dict(), "stale": st.stale.to_dict(),
            "conflicts": st.conflicts.to_dict(), "missing": st.missing.to_dict(),
            "actions": [{**a.to_dict(), **({"execution": self.execution[n]}
                                           if n < len(self.execution) else {})}
                        for n, a in enumerate(self.actions)], "held": list(self.held),
            "no_safe_action": self.no_action,
            "proposals": [p.to_dict() for p in self.proposals],
            "excluded": self.excluded,
        }


def _plan_from(ctx: ProjectContext, state: ProjectState, ordering: Ordering) -> Plan:
    deps = []
    for e in ctx.live():
        for d in ctx.blocking.get(e.id, []):
            deps.append({"commitment": e.id, "title": e.obj.title, "depends_on": d.id,
                         "depends_on_title": d.title, "dependency_state": d.state,
                         "ref": e.ref})
    return Plan(ctx.label, ctx.on.isoformat(),
                {"id": ctx.project.id if ctx.project else None, "label": ctx.label},
                state, state.focus, ctx.live(), deps, ordering.actions, ordering.held,
                ordering.no_action, derive_proposals(ctx, state), len(ctx.excluded))


def derive_plan(ctx: ProjectContext) -> Plan:
    state = derive_state(ctx)
    return _plan_from(ctx, state, order_actions(ctx, state))


def plan_for_project(policy, project, on: date, execution: bool = False) -> Plan:
    ctx = context_for_project(policy, project, on)
    plan = derive_plan(ctx)
    if execution:  # how each action could be carried out (automation.py); writes nothing
        from .automation import classify
        plan.execution = [classify(policy, a) for a in plan.actions]
    return plan


# --- what happens if I defer this? -------------------------------------------------------

def if_deferred(ctx: ProjectContext, commitment_id: str) -> Dict[str, Any]:
    """The direct, checkable consequences of deferring one commitment. Changes nothing.

    Works on an in-memory copy of the context: the stored commitment is not
    touched, and no prediction is made about how the work will go.
    """
    target = next((e for e in ctx.commitments if e.id == commitment_id), None)
    if target is None:
        return {"found": False}
    before = derive_plan(ctx)
    out: Dict[str, Any] = {"found": True, "element": target, "state": target.obj.state,
                           "before_first": before.first, "consequences": []}
    c = target.obj
    if c.state not in S.ACTIVE:
        out["consequences"].append(f"it is already {c.state}, so deferring changes nothing "
                                   "in the plan")
        out["after_first"] = before.first
        return out
    trial = copy.copy(ctx)
    trial.commitments = [Element(**{**e.__dict__, "obj": replace(e.obj, state=S.DEFERRED)})
                         if e.id == commitment_id else e for e in ctx.commitments]
    after = derive_plan(trial)
    out["after_first"] = after.first
    if c.due:
        days = (date.fromisoformat(c.due) - ctx.on).days
        when = (f"{-days} day(s) ago" if days < 0 else "today" if days == 0
                else f"in {days} day(s)")
        out["consequences"].append(f"its due date stays {c.due} ({when}); deferring does not "
                                   "move it, and it leaves the list of work you can act on")
    else:
        out["consequences"].append("it has no due date; it leaves the list of work you can "
                                   "act on until you resume it")
    dependents = [e for e in ctx.live() if any(d.id == c.id for d in ctx.blocking.get(e.id, []))]
    if dependents:
        out["consequences"].append("these stay blocked, because they depend on it: "
                                   + ", ".join(f"{e.obj.title} {e.ref}" for e in dependents))
    out["dependents"] = dependents
    was = before.first and before.first.evidence[0].id == c.id
    if was:
        nxt = after.first
        out["consequences"].append(
            "it is the current suggested next action; after deferring, the suggestion would "
            "be: " + (f"{nxt.text} {nxt.evidence[0].ref}" if nxt else
                      f"none ({after.no_action})"))
    out["command"] = f"kaguya commitment defer {c.id[:8]} --reason TEXT --until YYYY-MM-DD"
    return out


# --- the briefing's planning section -------------------------------------------------------

def plan_lines(policy, today: date, limit: int = 5):
    """One recommended next action per project with evidence; one reason; an indicator."""
    from .briefing import Line

    out = []
    for p in sorted(policy.store.projects(), key=lambda p: (p.name.lower(), p.id)):
        plan = plan_for_project(policy, p, today)
        st = plan.state
        if not plan.open:  # relevant: the project has approved open work
            continue
        notes = []
        held = [h for h in plan.held if h["why"].startswith("blocked")]
        if held:
            notes.append(f"blocked: {held[0]['title']} ({held[0]['why'][len('blocked: '):]})")
        gaps = [m for m in st.missing.reasons if m.startswith(("no approved status",
                                                               "no approved milestone"))]
        if gaps:
            notes.append("missing: " + "; ".join(gaps))
        a = plan.first
        if a is not None:
            reason = next((r for r in a.reasons if r.startswith("unblocks")), a.reasons[1]
                          if len(a.reasons) > 1 else a.reasons[0])
            out.append(Line(kind="plan", id=a.id, title=p.name, reason=reason,
                            source=a.evidence[0].ref.strip("[]"), next_action=a.text,
                            notes=notes, state=a.kind,
                            label=f"derived; effort {a.effort}; confidence {a.confidence}"))
        else:
            out.append(Line(kind="plan", id=p.id, title=p.name,
                            reason=f"no safe next action: {plan.no_action}", notes=notes,
                            label="derived"))
        if len(out) == limit:
            break
    return out
