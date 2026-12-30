"""Explainable, deterministic priority for commitments.

Priority is a *view* computed when commitments are listed. It never changes,
reorders, closes or deletes a stored commitment.

Two separate axes:

- **Urgency** comes only from dates (due date relative to today).
- **Importance** comes only from the owner (``commitment importance``).
  Kaguya never guesses importance; unrated counts as normal and says so.

Other factors: explicit ownership, in-progress state, waiting on someone or
something, open dependencies, deferral, and an owner override with a reason.
Every ranked commitment carries the list of reasons that produced its place.
See docs/COMMITMENTS.md for the exact points and thresholds.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Dict, List, Optional, Tuple

from .models import Commitment, CommitmentState as S

BAND_ORDER = ("critical", "high", "normal", "low", "waiting", "deferred")

URGENCY_POINTS = {"overdue": 40, "due within 2 days": 30, "due this week": 25,
                  "due within 30 days": 12, "due later": 5, "no due date": 0}
IMPORTANCE_POINTS = {"high": 25, "normal": 10, None: 10, "low": 0}
OWNER_POINTS = {"self": 5, "unassigned": 2, "other": 0}
IN_PROGRESS_POINTS = 3
HIGH_THRESHOLD = 30
NORMAL_THRESHOLD = 15


@dataclass
class Ranked:
    commitment: Commitment
    rank: int
    band: str
    computed_band: str
    score: int
    urgency: str
    importance: str
    reasons: List[str] = field(default_factory=list)

    def explanation(self) -> str:
        return "; ".join(self.reasons)


def urgency_of(c: Commitment, today: date) -> Tuple[str, str]:
    """Return (urgency label, plain-language reason)."""
    if not c.due:
        return "no due date", "urgency: no due date"
    due = date.fromisoformat(c.due)
    days = (due - today).days
    if days < 0:
        return "overdue", f"urgency: overdue by {-days} day{'s' if days != -1 else ''} (due {c.due})"
    if days == 0:
        return "due within 2 days", f"urgency: due today ({c.due})"
    if days <= 2:
        return "due within 2 days", f"urgency: due in {days} day{'s' if days > 1 else ''} ({c.due})"
    if days <= 7:
        return "due this week", f"urgency: due in {days} days ({c.due})"
    if days <= 30:
        return "due within 30 days", f"urgency: due in {days} days ({c.due})"
    return "due later", f"urgency: due in {days} days ({c.due})"


def _owner_factor(c: Commitment) -> Tuple[str, str]:
    if c.owner == "self":
        return "self", "owner: you (explicit)"
    if c.owner:
        return "other", f"owner: {c.owner}; your part may only be to follow up"
    return "unassigned", "owner: unassigned; decide who owns it"


def _open_dependencies(c: Commitment, by_id: Dict[str, Commitment]) -> Tuple[List[str], List[str]]:
    blocking, notes = [], []
    for dep in c.depends_on:
        other = by_id.get(dep)
        if other is None or other.state == S.DELETED:
            notes.append(f"depends on {dep[:8]}, which no longer exists (not blocking)")
        elif other.state in S.LIVE:
            blocking.append(f"{dep[:8]} ({other.title})")
        else:
            notes.append(f"dependency {dep[:8]} is {other.state} (not blocking)")
    return blocking, notes


def assess(c: Commitment, today: date, by_id: Dict[str, Commitment]) -> Ranked:
    urgency, urgency_reason = urgency_of(c, today)
    importance = c.importance or "unrated"
    reasons: List[str] = []

    if c.state == S.DEFERRED:
        why = f"deferred: {c.deferred_reason}" if c.deferred_reason else "deferred"
        if c.defer_until:
            passed = date.fromisoformat(c.defer_until) <= today
            why += (f" (until {c.defer_until}; that date has passed, so consider resuming it)"
                    if passed else f" (until {c.defer_until})")
        reasons = [why, urgency_reason]
        if c.priority_override:
            reasons.append(f"owner override to {c.priority_override} is kept but inactive "
                           "while deferred")
        return Ranked(c, 0, "deferred", "deferred", 0, urgency, importance, reasons)

    owner_key, owner_reason = _owner_factor(c)
    score = (URGENCY_POINTS[urgency] + IMPORTANCE_POINTS[c.importance] + OWNER_POINTS[owner_key]
             + (IN_PROGRESS_POINTS if c.state == S.IN_PROGRESS else 0))
    if urgency in ("overdue", "due within 2 days"):
        computed = "critical"
    elif score >= HIGH_THRESHOLD:
        computed = "high"
    elif score >= NORMAL_THRESHOLD:
        computed = "normal"
    else:
        computed = "low"

    reasons.append(urgency_reason)
    if c.importance:
        reasons.append(f"importance: {c.importance} (set by you: {c.importance_reason})")
    else:
        reasons.append("importance: not rated (treated as normal; Kaguya does not guess importance)")
    reasons.append(owner_reason)
    if c.state == S.IN_PROGRESS:
        reasons.append("already in progress")

    blocking, notes = _open_dependencies(c, by_id)
    reasons.extend(notes)
    band = computed
    if c.waiting_on or blocking:
        band = "waiting"
        if c.waiting_on:
            reasons.append(f"waiting on: {c.waiting_on}")
        if blocking:
            reasons.append("blocked by open commitment(s): " + ", ".join(blocking))
    if c.priority_override:
        reasons.append(f"owner override: {c.priority_override} ({c.override_reason}); "
                       f"computed priority would be {band}")
        band = c.priority_override
    else:
        reasons.append(f"computed priority: {band} (score {score})")
    return Ranked(c, 0, band, computed, score, urgency, importance, reasons)


def rank(commitments: List[Commitment], today: Optional[date] = None) -> List[Ranked]:
    """Rank live commitments. Completed and deleted ones are not ranked.

    Order: band, then score (high first), then due date (soonest first, none
    last), then creation time, then id, so the order is fully deterministic.
    """
    today = today or date.today()
    by_id = {c.id: c for c in commitments}
    assessed = [assess(c, today, by_id) for c in commitments if c.state in S.LIVE]
    assessed.sort(key=lambda r: (BAND_ORDER.index(r.band), -r.score,
                                 r.commitment.due or "9999-12-31",
                                 r.commitment.created_at, r.commitment.id))
    for position, item in enumerate(assessed, start=1):
        item.rank = position
        item.reasons.insert(0, f"rank {position} of {len(assessed)}")
    return assessed
