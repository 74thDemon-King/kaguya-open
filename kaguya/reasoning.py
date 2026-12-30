"""Deterministic explanations of Kaguya's derived conclusions (docs/INTELLIGENCE.md).

``explain_state(ctx, state)`` and ``explain_choice(plan)`` say, for one conclusion:

- **known:** what the approved evidence is (approved facts and commitments, with their
  references);
- **derived:** which documented rule produced the conclusion from that evidence;
- **evidence:** how strong the evidence is, by its standing: approved with the file
  unchanged, file changed since approval, no file version recorded, added by you; and what
  is excluded (revoked or disabled sources) or pending (not used);
- **uncertain:** what lowers confidence (conflicts, stale or changed records, exclusions);
- **missing:** what the approved evidence does not say;
- **would change:** which stored, owner-made change would change the conclusion. These are
  the rule's own conditions, never a prediction of what will happen.

Everything here is computed from a context and a state that were already derived from
approved data. Nothing is read from a source, nothing is stored, and no model is used.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

from .models import FactCategory as C
from .standing import DISABLED, REVOKED
from .state import UNKNOWN

# The documented rule behind each overall state (docs/INTELLIGENCE.md), in the order the
# rules are applied.
OVERALL_RULES = {
    UNKNOWN: "no approved facts or commitments, so the state is unknown",
    "blocked": "an unresolved blocker (an approved blocker fact, or an open commitment "
               "blocked by an open dependency) makes a project blocked",
    "at risk": "with no blocker, an open commitment past its due date makes a project at risk",
    "active": "with no blocker or overdue work, open approved commitments or a current "
              "status make a project active",
    "no open work": "with no open approved commitment and no current status, only completed "
                    "work remains",
}
CONFIDENCE_RULE = ("confidence starts high; a missing or stale status, or commitments without "
                   "any approved facts, lower it to medium; a conflict or no evidence lowers "
                   "it to low")
CHOICE_RULE = ("ready work (no open dependency, not waiting on anyone) is ordered by effective "
               "priority, then its own priority, then id; an unblocker takes the better "
               "priority of itself and the work it frees; follow-ups come last")


@dataclass
class Reasoning:
    conclusion: str
    rule: str
    known: List[str] = field(default_factory=list)
    evidence: str = ""
    uncertain: List[str] = field(default_factory=list)
    missing: List[str] = field(default_factory=list)
    would_change: List[str] = field(default_factory=list)

    def lines(self) -> List[str]:
        """The explanation, one labelled line per part."""
        out = [f"Conclusion: {self.conclusion}.", f"Derived by rule: {self.rule}."]
        out += [f"Known: {k}" for k in self.known]
        if self.evidence:
            out.append(f"Evidence strength: {self.evidence}")
        out += [f"Uncertain: {u}" for u in self.uncertain]
        out += [f"Missing: {m}" for m in self.missing]
        out += [f"Would change this: {w}" for w in self.would_change]
        return out


def evidence_strength(ctx) -> str:
    """Counts of the project's evidence by standing. Not a score: each count is a rule."""
    items = list(ctx.facts) + list(ctx.live())
    changed = [e for e in items if "file changed since" in e.notes]
    owner = [e for e in items if not e.path]
    unversioned = [e for e in items if e.path and not e.version and e not in changed]
    fresh = [e for e in items if e not in changed and e not in owner and e not in unversioned
             and not e.notes]
    revoked = [x for x in ctx.excluded if x.get("reason", "").startswith(REVOKED)]
    disabled = [x for x in ctx.excluded if x.get("reason", "").startswith(DISABLED)]
    parts = [f"{len(fresh)} approved item(s) whose file is unchanged since approval"]
    if changed:
        parts.append(f"{len(changed)} whose file changed since approval")
    if unversioned:
        parts.append(f"{len(unversioned)} with no file version recorded")
    if owner:
        parts.append(f"{len(owner)} added by you without a source line")
    if revoked:
        parts.append(f"{len(revoked)} excluded because their source was revoked")
    if disabled:
        parts.append(f"{len(disabled)} excluded because their source is disabled (they "
                     "return when you enable it)")
    if ctx.pending:
        parts.append(f"{len(ctx.pending)} pending review, not used")
    return "; ".join(parts) + "."


def _uncertain(ctx, state) -> List[str]:
    out = [f"conflict: {c.explanation} " + " ".join(e.ref for e in c.evidence)
           for c in state.conflict_list]
    out += [f"stale: {r} {e.ref}" for r, e in zip(state.stale.reasons, state.stale.evidence)]
    if ctx.revoked_source_ids:
        out.append(f"{len(ctx.revoked_source_ids)} mapped source(s) revoked: their records are "
                   "not used")
    if ctx.disabled_source_ids:
        out.append(f"{len(ctx.disabled_source_ids)} mapped source(s) disabled: their records "
                   "are not used until you enable them")
    return out


def _confidence_changes(ctx, state) -> List[str]:
    reasons = " ".join(state.confidence.reasons)
    out = []
    if state.conflict_list:
        out.append("retiring the status fact that is no longer true would remove the conflict "
                   "(kaguya fact retire ID --reason TEXT)")
    if "no approved status fact" in reasons:
        out.append("approving a Status: line from a mapped source would give a current status")
    if "stale" in reasons:
        out.append("approving a newer status, or re-scanning and approving the changed file, "
                   "would make the status current")
    if "commitments only" in reasons:
        out.append("approving facts (a status, milestone or goal) from a mapped source would "
                   "raise confidence")
    if ctx.disabled_source_ids:
        out.append("enabling the disabled source(s) would bring their approved records back")
    return out


def explain_state(ctx, state) -> Reasoning:
    """Why the project's overall state is what it is, and what would change it."""
    o = state.overall
    rule = OVERALL_RULES.get(o.value, "documented state rules")
    known = []
    facts = len(ctx.facts)
    live = len(ctx.live())
    known.append(f"{facts} approved fact(s) and {live} approved open commitment(s) from "
                 f"{len(ctx.active_source_ids)} approved, enabled source(s).")
    known += [f"{r} {e.ref}" for r, e in zip(o.reasons, o.evidence[:3])]
    change: List[str] = []
    if o.value == UNKNOWN:
        change.append("approving a status fact or a commitment from a source mapped to "
                      f"{ctx.label} would give a state")
    elif o.value == "blocked":
        for e in ctx.facts_of(C.BLOCKER)[:3]:
            change.append(f"retiring the blocker fact \u201c{e.obj.text}\u201d once it no "
                          f"longer holds {e.ref}")
        for e in state.blockers.evidence:
            deps = ctx.blocking.get(e.id) or []
            if e.kind == "commitment" and deps:
                change.append(f"completing {', '.join(d.title for d in deps)}, which "
                              f"{e.obj.title} depends on {e.ref}")
        nxt = "at risk" if state.overdue.value else "active"
        change.append(f"with every blocker resolved, the rules would give \u201c{nxt}\u201d")
    elif o.value == "at risk":
        for e in state.overdue.evidence[:3]:
            change.append(f"completing, deferring or re-dating {e.obj.title} (due "
                          f"{e.obj.due}) {e.ref}")
        change.append("an approved blocker would make it \u201cblocked\u201d instead")
    elif o.value == "active":
        change.append("an approved blocker fact, or a dependency on open work, would make it "
                      "\u201cblocked\u201d")
        change.append("an open commitment passing its due date would make it \u201cat "
                      "risk\u201d")
    else:
        change.append("a new approved open commitment would make it \u201cactive\u201d")
    change += _confidence_changes(ctx, state)
    missing = list(state.missing.reasons) if state.missing.value else []
    return Reasoning(
        f"{ctx.label} is {o.value} (confidence {state.confidence.value})",
        rule + "; " + CONFIDENCE_RULE, known, evidence_strength(ctx), _uncertain(ctx, state),
        missing, change)


def explain_choice(plan) -> Optional[Reasoning]:
    """Why the first suggested action comes first, and what would change the order."""
    a = plan.first
    if a is None:
        return None
    known = [f"{a.subject.get('title', a.text)}: " + "; ".join(
        r for r in a.reasons if not r.startswith("effort ")) + " "
        + " ".join(e.ref for e in a.evidence[:2])]
    change = [f"completing or deferring {a.subject.get('title', 'it')} would move the next "
              "ready commitment first"]
    if a.kind == "do":
        change.append("a new open dependency, or waiting on someone, would hold it back")
    elif a.kind == "unblock":
        change.append("finishing it frees: " + ", ".join(u["title"] for u in a.unblocks))
    else:
        change.append("the person or thing it waits on answering would make the work ready")
    change.append("an owner priority change or an earlier due date on other ready work could "
                  "put that work first")
    missing = list(plan.state.missing.reasons) if plan.state.missing.value else []
    return Reasoning(f"do first: {a.text.rstrip('.')}", CHOICE_RULE, known,
                     "the order uses only approved commitments, their recorded priority, due "
                     f"date and dependencies; action confidence {a.confidence:.1f} is fixed "
                     "per rule and capped by the project's confidence, not a probability.",
                     [f"the project's confidence is {plan.state.confidence.value}"]
                     if plan.state.confidence.value != "high" else [], missing, change)
