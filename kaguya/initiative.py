"""Initiative: considerate secretary suggestions from approved, stored data (Milestone 9).

``evaluate(policy, now)`` derives initiatives with fixed rules. It reads stored
data only, through the context layer (``context.py``), so it uses only
approved facts and commitments of approved, enabled sources, never pending,
rejected, deleted, revoked or disabled evidence. It opens no source file,
takes no lock and writes nothing, so it works, and observes nothing, while
Secretary Mode is off (paused). Triggers (docs/SECRETARY.md):

- ``overdue`` and ``approaching``: active commitments past due, or due within
  ``APPROACH_DAYS``;
- ``priority_change``: an active commitment now ranked critical or high that
  ranked lower at the start of the window;
- ``follow_up``: waiting work whose due date is near, or that has waited at
  least ``FOLLOW_UP_DAYS``; one per person or thing waited on;
- ``deferred_review``: deferred work whose review date has arrived;
- ``blocked_project``, ``stale_status`` (stale or conflicting status),
  ``no_next_action`` and ``inactive_project``: from each project's derived
  state and plan (docs/PLANNING.md);
- ``source_changed`` and ``newly_approved``: approved file changes, and facts
  or commitments approved, since the last delivery.

Rules:

- one initiative per subject: reminders about the same commitment, project,
  source or person are merged into one ("also: ...");
- urgency first, then confidence, then the newest evidence: urgent work
  outranks older low-priority reminders;
- low confidence together with low urgency is held back, never surfaced;
- every initiative states why it appeared and cites its evidence;
- the id is a hash of type and subject; the evidence key is a hash of the
  urgency and the exact evidence versions. While the key is unchanged, an
  initiative you acknowledged or dismissed is not shown again, a snoozed one
  waits for its review time, and a shown one is repeated only after the
  reminder interval.

Lifecycle (``initiatives.json``, no titles or text): proposed, shown,
acknowledged, snoozed (reason or review time), dismissed (reason), resolved
(its evidence no longer applies). Acknowledging, snoozing and dismissing
change only the initiative's own record, never a commitment, fact, project
or source. Each transition is audited with ids, types and states only.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from . import delivery
from .audit import EventType, Outcome
from .context import Element, build_context, context_for_project, day_of
from .errors import KaguyaError, RecordNotFound
from .models import CommitmentState as S, now_iso
from .planning import derive_plan
from .priority import BAND_ORDER, rank
from .standing import Standing

URGENCY = delivery.URGENCY
TYPES = ("overdue", "approaching", "priority_change", "follow_up", "deferred_review",
         "blocked_project", "stale_status", "no_next_action", "inactive_project",
         "source_changed", "newly_approved")
PROPOSED, SHOWN, ACKNOWLEDGED, SNOOZED, DISMISSED, RESOLVED = (
    "proposed", "shown", "acknowledged", "snoozed", "dismissed", "resolved")
STATES = (PROPOSED, SHOWN, ACKNOWLEDGED, SNOOZED, DISMISSED, RESOLVED)
APPROACH_DAYS = 3
FOLLOW_UP_DAYS = 7
INACTIVE_DAYS = 14
DEFAULT_SINCE_DAYS = 7
MAX_SINCE_DAYS = 14  # the context layer keeps 14 days of changes
LOW_CONFIDENCE = 0.6
# Fixed per rule: how directly the evidence supports the initiative, not a probability.
CONFIDENCE = {"overdue": 0.95, "approaching": 0.9, "priority_change": 0.8, "follow_up": 0.7,
              "deferred_review": 0.9, "blocked_project": 0.8, "stale": 0.7, "conflict": 0.9,
              "no_next_action": 0.7, "inactive_project": 0.6, "source_changed": 0.8,
              "newly_approved": 0.9}
CAP = {"high": 1.0, "medium": 0.7, "low": 0.5}  # capped by the project state's confidence
NOTHING_OBSERVED = ("Nothing was observed while Secretary Mode was off: Kaguya reads a "
                    "folder only when you run an index or refresh with Secretary Mode on.")


class InitiativeError(KaguyaError):
    """A refused initiative transition."""


def _hash(*parts: str) -> str:
    return hashlib.sha256("\x00".join(parts).encode("utf-8")).hexdigest()


def _token(e: Element) -> str:
    o = e.obj
    when = getattr(o, "updated_at", None) or getattr(o, "approved_at", None) or e.at or ""
    return ":".join(str(x) for x in (e.kind, e.id, e.version or "", when,
                                     getattr(o, "state", ""), getattr(o, "due", "") or ""))


def _dt(stamp: Optional[str]) -> Optional[datetime]:
    """Parse a stored ISO timestamp; naive ones are taken as UTC."""
    if not stamp:
        return None
    try:
        d = datetime.fromisoformat(str(stamp))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _after(stamp: Optional[str], since: datetime) -> bool:
    d = _dt(stamp)
    return d is not None and d > since


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


@dataclass
class Initiative:
    type: str
    subject: Dict[str, str]  # kind (commitment | project | source | person), id, label
    message: str
    reasons: List[str]
    evidence: List[Element]
    urgency: str
    confidence: float
    next_action: str
    command: str
    at: Optional[str] = None  # when the triggering evidence happened
    project: Optional[str] = None
    requires_confirmation: bool = True
    state: str = PROPOSED
    note: Optional[str] = None  # why it is in that state (shown earlier, snoozed until ...)
    merged: List[str] = field(default_factory=list)
    id: str = ""
    evidence_key: str = ""

    def seal(self) -> "Initiative":
        self.id = _hash("initiative", self.type, self.subject["kind"], self.subject["id"])[:16]
        self.evidence_key = _hash(self.type, self.urgency,
                                  *sorted(_token(e) for e in self.evidence))[:24]
        return self

    @property
    def reason(self) -> str:
        return self.reasons[0] if self.reasons else ""

    @property
    def refs(self) -> List[str]:
        return [e.ref for e in self.evidence]

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "type": self.type, "subject": dict(self.subject),
                "project": self.project, "message": self.message, "reason": self.reason,
                "reasons": list(self.reasons), "evidence": self.refs,
                "evidence_ids": [e.id for e in self.evidence], "urgency": self.urgency,
                "confidence": self.confidence, "next_action": self.next_action,
                "command": self.command, "requires_confirmation": self.requires_confirmation,
                "timestamp": self.at, "state": self.state, "note": self.note,
                "merged": list(self.merged), "evidence_key": self.evidence_key}


# --- triggers --------------------------------------------------------------------------------

def _commitment_subject(e: Element) -> Dict[str, str]:
    return {"kind": "commitment", "id": e.id, "label": e.obj.title}


def _derive(policy, now: datetime, since: datetime) -> Tuple[List[Initiative], Dict[str, str]]:
    today = now.date()
    store = policy.store
    sources = policy.sources()
    ctx = build_context(policy, [s.id for s in sources], today, label="all approved sources")
    projects = sorted(store.projects(), key=lambda p: (p.name.lower(), p.id))
    project_of: Dict[str, str] = {}
    for s in sources:
        names = [p.name for p in projects if s.id in p.source_ids]
        if len(names) == 1:
            project_of[s.id] = names[0]
    out: List[Initiative] = []

    def add(i: Initiative) -> None:
        out.append(i)

    # commitments ------------------------------------------------------------------------------
    then = {r.commitment.id: r.band for r in rank(Standing(store).keep(store.commitments()),
                                                    since.date())}
    waiting: Dict[str, List[Element]] = {}
    follow_why: Dict[str, str] = {}
    for e in ctx.live():
        c, r = e.obj, ctx.ranked.get(e.id)
        proj = project_of.get(c.source_id)
        held = []
        if c.waiting_on:
            held.append(f"waiting on {c.waiting_on}")
        if ctx.blocking.get(e.id):
            held.append("blocked by " + ", ".join(d.title for d in ctx.blocking[e.id]))
        if c.state in S.ACTIVE and c.due:
            days = (date.fromisoformat(c.due) - today).days
            if days < 0:
                add(Initiative(
                    "overdue", _commitment_subject(e), f"{c.title} is overdue",
                    [f"due {c.due}, {_plural(-days, 'day')} ago, and still "
                     f"{'in progress' if c.state == S.IN_PROGRESS else 'open'}"] + held,
                    [e], "urgent", CONFIDENCE["overdue"], c.next_action,
                    f"kaguya item {c.id[:8]}", c.due, proj))
            elif days <= APPROACH_DAYS:
                when = "today" if days == 0 else f"in {_plural(days, 'day')}"
                band = r.band if r else "normal"
                urgency = ("urgent" if band == "critical" else "high" if days <= 1
                           else "normal")
                add(Initiative(
                    "approaching", _commitment_subject(e), f"{c.title} is due {when}",
                    [f"due {when} ({c.due}), within {APPROACH_DAYS} days"] + held, [e],
                    urgency, CONFIDENCE["approaching"], c.next_action,
                    f"kaguya item {c.id[:8]}", c.due, proj))
        due_reminder = c.state in S.ACTIVE and c.due and \
            (date.fromisoformat(c.due) - today).days <= APPROACH_DAYS
        # A rise explained by a near due date is already the due-date reminder.
        if c.state in S.ACTIVE and r and r.band in ("critical", "high") and not due_reminder:
            before = then.get(e.id)
            if before and BAND_ORDER.index(before) > BAND_ORDER.index(r.band):
                add(Initiative(
                    "priority_change", _commitment_subject(e),
                    f"{c.title} rose to {r.band} priority",
                    [f"priority {before} on {since.date().isoformat()}, {r.band} now: "
                     + "; ".join(r.reasons[1:2])], [e],
                    "urgent" if r.band == "critical" else "high",
                    CONFIDENCE["priority_change"], c.next_action, f"kaguya item {c.id[:8]}",
                    now.astimezone(timezone.utc).isoformat(), proj))
        if c.state in S.ACTIVE and c.waiting_on and not ctx.blocking.get(e.id):
            waited = [day_of(h.get("at")) for h in c.history if h.get("action") == "wait"]
            started = max([d for d in waited if d] or [day_of(c.approved_at) or today])
            days_due = (date.fromisoformat(c.due) - today).days if c.due else None
            why = []
            if days_due is not None and days_due < 0:
                why.append(f"{c.title} was due {c.due}")
            elif days_due is not None and days_due <= APPROACH_DAYS:
                why.append(f"{c.title} is due {c.due}")
            if (today - started).days >= FOLLOW_UP_DAYS:
                why.append(f"{c.title} has waited since {started.isoformat()} "
                           f"({(today - started).days} days)")
            if why:
                key = re.sub(r"\s+", " ", c.waiting_on.lower()).strip()
                waiting.setdefault(key, []).append(e)
                follow_why[e.id] = "; ".join(why)
        if c.state == S.DEFERRED and c.defer_until and c.defer_until <= today.isoformat():
            add(Initiative(
                "deferred_review", _commitment_subject(e),
                f"{c.title}: its review date has arrived",
                [f"deferred until {c.defer_until}: {c.deferred_reason or '(no reason)'}"], [e],
                "normal", CONFIDENCE["deferred_review"], "resume, complete or defer it again",
                f"kaguya commitment resume {c.id[:8]}", c.defer_until, proj))
    for key, items in sorted(waiting.items()):
        who = items[0].obj.waiting_on
        overdue = any(x.obj.due and x.obj.due < today.isoformat() for x in items)
        titles = ", ".join(x.obj.title for x in items)
        add(Initiative(
            "follow_up", {"kind": "person", "id": _hash("person", key)[:16], "label": who},
            f"Follow up with {who}", [f"waiting on {who}: {titles}"]
            + [follow_why[x.id] for x in items], items,
            "high" if overdue else "normal", CONFIDENCE["follow_up"],
            f"Follow up with {who} about {titles}; Kaguya sends nothing itself",
            f"kaguya commitment wait {items[0].id[:8]} --clear --reason TEXT (once resolved)",
            max(x.obj.updated_at or x.obj.approved_at or "" for x in items),
            project_of.get(items[0].obj.source_id)))

    # sources: what changed or was approved since the last delivery ---------------------------
    for s in sources:
        label = os.path.basename(s.path.rstrip(os.sep)) or s.path
        proj = project_of.get(s.id)
        changes = [e for e in ctx.changes if e.source_id == s.id and _after(e.at, since)]
        if changes:
            add(Initiative(
                "source_changed", {"kind": "source", "id": s.id, "label": label},
                f"{_plural(len(changes), 'approved file change')} in {label}",
                [f"approved since {since.date().isoformat()}: "
                 + ", ".join(f"{e.path} ({e.notes[0]})" for e in changes[:3])], changes[:10],
                "low", CONFIDENCE["source_changed"], "review what changed",
                f"kaguya ask \"what changed recently in {proj}?\"" if proj
                else "kaguya memory list", max(e.at or "" for e in changes), proj))
        fresh = [e for e in ctx.facts + ctx.commitments
                 if e.source_id == s.id and _after(e.obj.approved_at, since)]
        if fresh:
            nf = sum(1 for e in fresh if e.kind == "fact")
            add(Initiative(
                "newly_approved", {"kind": "source", "id": s.id, "label": label},
                f"{_plural(len(fresh), 'newly approved item')} in {label}",
                [f"approved since {since.date().isoformat()}: {_plural(nf, 'fact')}, "
                 f"{_plural(len(fresh) - nf, 'commitment')}"], fresh[:10], "low",
                CONFIDENCE["newly_approved"], "check they are what you meant to approve",
                "kaguya fact list" if nf else "kaguya commitments",
                max(e.obj.approved_at or "" for e in fresh), proj))

    # projects: derived state and plan ---------------------------------------------------------
    for p in projects:
        pctx = context_for_project(policy, p, today)
        plan = derive_plan(pctx)
        st = plan.state
        cap = CAP.get(st.confidence.value, 0.5)
        subject = {"kind": "project", "id": p.id, "label": p.name}
        if st.overall.value == "blocked":
            hot = any(e.kind == "commitment" and e.obj.due and e.obj.due < today.isoformat()
                      for e in st.blockers.evidence)
            first = plan.first
            add(Initiative(
                "blocked_project", subject, f"{p.name} is blocked",
                st.blockers.reasons[:2], list(st.blockers.evidence),
                "high" if hot else "normal", min(CONFIDENCE["blocked_project"], cap),
                first.text if first else "decide how to unblock it",
                first.command if first else f"kaguya plan \"{p.name}\"",
                max((e.at or "" for e in st.blockers.evidence), default=None), p.name))
        if st.conflicts.value or st.stale.value:
            conflict = bool(st.conflicts.value)
            ev = ([x for c in st.conflict_list for x in c.evidence] if conflict
                  else list(st.stale.evidence))
            add(Initiative(
                "stale_status", subject,
                f"{p.name}'s status {'conflicts' if conflict else 'may be out of date'}",
                (st.conflicts.reasons if conflict else st.stale.reasons)[:2], ev,
                "normal" if conflict else "low",
                CONFIDENCE["conflict" if conflict else "stale"],
                "retire the status that is no longer true, or approve the new version",
                "kaguya fact retire ID --reason TEXT",
                max((e.at or "" for e in ev), default=None), p.name))
        if plan.open and plan.first is None:
            add(Initiative(
                "no_next_action", subject, f"{p.name} has no clear next action",
                [plan.no_action or "nothing can be suggested"], list(plan.open[:5]), "normal",
                min(CONFIDENCE["no_next_action"], cap),
                "choose one commitment to move forward, or add a next action",
                f"kaguya plan \"{p.name}\"", None, p.name))
        if plan.open:
            dated = [(max(filter(None, (getattr(e.obj, "updated_at", None),
                                        getattr(e.obj, "completed_at", None),
                                        e.obj.approved_at, e.at)), default=""), e)
                     for e in pctx.commitments + pctx.facts]
            dated += [(e.at or "", e) for e in pctx.changes]
            last, latest = max(dated, key=lambda t: t[0]) if dated else ("", None)
            last_day = day_of(last)
            if latest is not None and last_day and (today - last_day).days >= INACTIVE_DAYS:
                add(Initiative(
                    "inactive_project", subject, f"{p.name} has been quiet",
                    [f"no approved activity since {last_day.isoformat()} "
                     f"({(today - last_day).days} days) with "
                     f"{_plural(len(plan.open), 'open commitment')}"], [latest], "low",
                    min(CONFIDENCE["inactive_project"], cap),
                    "decide whether it is still active: resume, defer or complete its work",
                    f"kaguya plan \"{p.name}\"", last, p.name))
    labels = {"since": since.isoformat()}
    return out, labels


def _merge(items: List[Initiative]) -> List[Initiative]:
    """One initiative per subject; the most urgent type leads, the others are cited.

    A due-date reminder about work that waits on someone is folded into the follow-up
    for that person: following up is the step that can move it.
    """
    covered = {e.id: i for i in items if i.type == "follow_up" for e in i.evidence}
    kept = []
    for i in items:
        f = covered.get(i.subject["id"]) if i.type in ("overdue", "approaching") else None
        if f is None:
            kept.append(i)
            continue
        f.reasons.append(f"also: {i.message} ({i.reason})")
        f.merged.append(i.type)
        if URGENCY.index(i.urgency) > URGENCY.index(f.urgency):
            f.urgency = i.urgency
    groups: Dict[Tuple[str, str], List[Initiative]] = {}
    for i in kept:
        groups.setdefault((i.subject["kind"], i.subject["id"]), []).append(i)
    out = []
    for group in groups.values():
        group.sort(key=lambda i: (-URGENCY.index(i.urgency), TYPES.index(i.type)))
        lead = group[0]
        for other in group[1:]:
            lead.reasons.append(f"also: {other.message} ({other.reason})")
            lead.merged.append(other.type)
            lead.evidence += [e for e in other.evidence
                              if all(e.id != x.id for x in lead.evidence)]
            lead.confidence = max(lead.confidence, other.confidence)
            lead.at = max(filter(None, (lead.at, other.at)), default=None)
        out.append(lead.seal())
    return out


def _order(items: List[Initiative]) -> List[Initiative]:
    items = sorted(items, key=lambda i: (i.at or "", i.id), reverse=True)  # newest first ...
    return sorted(items, key=lambda i: (-URGENCY.index(i.urgency), -i.confidence))  # ... within


# --- evaluation ------------------------------------------------------------------------------

@dataclass
class Evaluation:
    now: str
    since: str
    settings: Dict[str, Any]
    secretary_mode: bool
    surfaced: List[Initiative] = field(default_factory=list)  # in the brief, in order
    deliver: List[Initiative] = field(default_factory=list)  # what delivery would record
    open_shown: List[Initiative] = field(default_factory=list)  # shown, unchanged, not due
    held: List[Tuple[Initiative, str]] = field(default_factory=list)  # not surfaced, why
    suppressed: List[Tuple[Initiative, str]] = field(default_factory=list)  # by your choice
    resolved: List[Dict[str, Any]] = field(default_factory=list)  # records no longer applying
    delivery_note: str = ""
    can_deliver: bool = False
    focus_element: Optional[Element] = None  # set by brief(); not serialised

    def to_dict(self) -> Dict[str, Any]:
        return {"now": self.now, "since": self.since, "settings": dict(self.settings),
                "secretary_mode": self.secretary_mode, "can_deliver": self.can_deliver,
                "delivery_note": self.delivery_note,
                "surfaced": [i.to_dict() for i in self.surfaced],
                "would_record_shown": [i.id for i in self.deliver],
                "shown_earlier": [i.to_dict() for i in self.open_shown],
                "held": [{**i.to_dict(), "held_because": why} for i, why in self.held],
                "suppressed": [{**i.to_dict(), "suppressed_because": why}
                               for i, why in self.suppressed],
                "would_resolve": [{"id": r["id"], "type": r["type"]} for r in self.resolved],
                "nothing_observed": NOTHING_OBSERVED, "stored": "lifecycle only"}


def default_since(store, now: datetime) -> datetime:
    last = delivery.last_delivered(store)
    floor = now - timedelta(days=MAX_SINCE_DAYS)
    if last:
        try:
            when = datetime.fromisoformat(last)
            return max(when, floor)
        except ValueError:
            pass
    return now - timedelta(days=DEFAULT_SINCE_DAYS)


def local_now() -> datetime:
    return datetime.now().astimezone()


def evaluate(policy, now: Optional[datetime] = None, since: Optional[datetime] = None,
             today_only: bool = True) -> Evaluation:
    """Derive and classify initiatives. Reads stored data only; writes nothing."""
    now = now or local_now()
    store = policy.store
    settings = delivery.load(store)
    since = since or default_since(store, now)
    mode = policy.secretary_mode
    ev = Evaluation(now.isoformat(), since.isoformat(), settings, mode)
    items, _ = _derive(policy, now, since)
    items = _order(_merge(items))
    records = {r["id"]: r for r in store.initiative_records()}
    interval = timedelta(hours=settings["reminder_interval_hours"])
    minimum = URGENCY.index(settings["minimum_urgency"])
    quiet, quiet_end = delivery.in_quiet_hours(settings, now)

    if not settings["delivery"]:
        ev.delivery_note = ("delivery is off (the default): nothing is recorded as shown, so "
                            "reminders may repeat; turn it on with kaguya secretary set "
                            "delivery on")
    elif not mode:
        ev.delivery_note = ("Secretary Mode is paused: nothing is delivered or recorded, and "
                            "nothing was observed")
    elif not today_only:
        ev.delivery_note = "a briefing for another date is a view only: nothing is recorded"
    elif not store.data_dir.exists():
        ev.delivery_note = "the data directory does not exist (kaguya init): nothing recorded"
    else:
        ev.can_deliver = True
        ev.delivery_note = (f"quiet hours until {quiet_end}: only urgent initiatives are "
                            "delivered now" if quiet else "delivered initiatives are recorded "
                            "as shown and not repeated while their evidence is unchanged")

    derived_ids = set()
    for i in items:
        derived_ids.add(i.id)
        if i.confidence < LOW_CONFIDENCE and i.urgency == "low":
            i.note = (f"not surfaced: low confidence ({i.confidence}) and low urgency")
            ev.held.append((i, i.note))
            continue
        rec = records.get(i.id)
        same = rec is not None and rec.get("evidence_key") == i.evidence_key
        if rec and rec["state"] == SNOOZED and rec.get("snoozed_until") and \
                now < (_dt(rec["snoozed_until"]) or now):
            i.state, i.note = SNOOZED, (f"snoozed until {rec['snoozed_until'][:16]}"
                                        + (f": {rec['reason']}" if rec.get("reason") else ""))
            ev.suppressed.append((i, i.note))
            continue
        if same and rec["state"] in (ACKNOWLEDGED, DISMISSED):
            i.state = rec["state"]
            i.note = (f"you {rec['state']} it on {rec['updated_at'][:10]}"
                      + (f" ({rec['reason']})" if rec.get("reason") else "")
                      + "; its evidence has not changed")
            ev.suppressed.append((i, i.note))
            continue
        if same and rec["state"] == SHOWN:
            last = rec.get("last_shown_at") or ""
            due = ((_dt(last) or now) + interval) if last else now
            if now < due:
                i.state, i.note = SHOWN, f"shown {last[:16]}; reminder after {due.isoformat()[:16]}"
                ev.open_shown.append(i)
                continue
            i.note = f"reminder: shown {last[:16]}, evidence unchanged"
        elif rec and not same and rec["state"] != RESOLVED:
            i.note = f"evidence changed since you saw it ({rec['state']})"
        if URGENCY.index(i.urgency) < minimum:
            ev.held.append((i, f"below your minimum urgency ({settings['minimum_urgency']})"))
            continue
        if ev.can_deliver and quiet and i.urgency != "urgent":
            ev.held.append((i, f"quiet hours until {quiet_end}; delivered after they end"))
            continue
        ev.surfaced.append(i)
        if ev.can_deliver:
            ev.deliver.append(i)
    ev.resolved = [r for r in records.values()
                   if r["id"] not in derived_ids and r["state"] != RESOLVED]
    return ev


# --- delivery and lifecycle (the only writes) -------------------------------------------------

def _record(i: Initiative, old: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    rec = dict(old or {"id": i.id, "created_at": now_iso(), "history": []})
    rec.update({"type": i.type, "subject_kind": i.subject["kind"],
                "subject_id": i.subject["id"], "evidence_key": i.evidence_key})
    return rec


def _transition(store, rec: Dict[str, Any], to: str, reason: Optional[str] = None,
                until: Optional[str] = None) -> None:
    at = now_iso()
    frm = rec.get("state", PROPOSED)
    rec["history"] = list(rec.get("history", [])) + [
        {"at": at, "from": frm, "to": to, "reason": reason, "until": until}]
    rec.update({"state": to, "updated_at": at, "reason": reason,
                "snoozed_until": until if to == SNOOZED else None})
    if to == SHOWN:
        rec["last_shown_at"] = at
        rec.setdefault("first_shown_at", at)
    store.audit.append(EventType.INITIATIVE_CHANGED, "system", Outcome.SUCCESS,
                       {"id": rec["id"], "type": rec["type"],
                        "subject_kind": rec["subject_kind"], "subject_id": rec["subject_id"],
                        "from_state": frm, "to_state": to, "reason": reason, "until": until})


def deliver(policy, ev: Evaluation) -> Dict[str, int]:
    """Record delivered initiatives as shown, and resolved ones as resolved. Audited."""
    if not ev.can_deliver:
        return {"shown": 0, "resolved": 0}
    store = policy.store
    delivery.require_data_dir(store)
    with store.lock:
        records = {r["id"]: r for r in store.initiative_records()}
        for i in ev.deliver:
            rec = _record(i, records.get(i.id))
            _transition(store, rec, SHOWN)
            records[i.id] = rec
        for old in ev.resolved:
            rec = records[old["id"]]
            _transition(store, rec, RESOLVED, "its evidence no longer applies")
        store.save_initiative_records(sorted(records.values(), key=lambda r: r["id"]))
        doc = store.settings()
        doc["state"]["last_delivered_at"] = ev.now
        store.save_settings(doc["delivery"], doc["state"])
        store.audit.append(EventType.SECRETARY_DELIVERED, "system", Outcome.SUCCESS,
                           {"shown": [i.id for i in ev.deliver],
                            "resolved": [r["id"] for r in ev.resolved],
                            "held": len(ev.held)})
    return {"shown": len(ev.deliver), "resolved": len(ev.resolved)}


def find(ev: Evaluation, ref: str) -> Initiative:
    every = ev.surfaced + ev.open_shown + [i for i, _ in ev.held] + [i for i, _ in ev.suppressed]
    exact = [i for i in every if i.id == ref]
    matches = exact or [i for i in every if len(ref) >= 4 and i.id.startswith(ref)]
    if len(matches) != 1:
        raise RecordNotFound(f"no single current initiative matches {ref!r} "
                             "(see kaguya secretary preview)")
    return matches[0]


class Lifecycle:
    """The owner's actions on initiatives. Never touches the underlying records."""

    def __init__(self, policy, now: Optional[datetime] = None):
        self.policy = policy
        self.store = policy.store
        self.now = now

    def _act(self, ref: str, to: str, reason: Optional[str] = None,
             until: Optional[str] = None) -> Tuple[Initiative, Dict[str, Any]]:
        delivery.require_data_dir(self.store)
        ev = evaluate(self.policy, self.now)
        try:
            i = find(ev, ref)
        except RecordNotFound:
            self.store.audit.append(EventType.INITIATIVE_REFUSED, "system", Outcome.REFUSED,
                                    {"ref": ref[:16], "to_state": to,
                                     "reason": "no current initiative"})
            raise
        with self.store.lock:
            records = {r["id"]: r for r in self.store.initiative_records()}
            rec = _record(i, records.get(i.id))
            _transition(self.store, rec, to, reason, until)
            records[i.id] = rec
            self.store.save_initiative_records(sorted(records.values(), key=lambda r: r["id"]))
        return i, rec

    def _refuse(self, ref: str, to: str, why: str) -> None:
        self.store.audit.append(EventType.INITIATIVE_REFUSED, "system", Outcome.REFUSED,
                                {"ref": ref[:16], "to_state": to, "reason": why})
        raise InitiativeError(why)

    def acknowledge(self, ref: str):
        return self._act(ref, ACKNOWLEDGED)

    def dismiss(self, ref: str, reason: str):
        if not (reason or "").strip():
            self._refuse(ref, DISMISSED, "dismissing needs a reason (--reason TEXT)")
        return self._act(ref, DISMISSED, reason.strip())

    def snooze(self, ref: str, reason: str = "", until: Optional[str] = None):
        now = self.now or local_now()
        reason = (reason or "").strip()
        if until:
            try:
                when = datetime.fromisoformat(until)
            except ValueError:
                self._refuse(ref, SNOOZED, "--until must be YYYY-MM-DD or YYYY-MM-DDTHH:MM")
            if when.tzinfo is None:
                when = when.replace(tzinfo=now.tzinfo)
            if when <= now:
                self._refuse(ref, SNOOZED, "the review time must be in the future")
        elif reason:
            when = now + timedelta(hours=delivery.load(self.store)["snooze_hours"])
        else:
            self._refuse(ref, SNOOZED, "snoozing needs a reason (--reason) or a review time "
                                       "(--until)")
        stamp = when.astimezone(timezone.utc).isoformat(timespec="minutes")
        return self._act(ref, SNOOZED, reason or None, stamp)


# --- for Ask: when was Secretary Mode off? -----------------------------------------------------

def mode_off_periods(store, since: datetime, now: datetime) -> List[Tuple[str, Optional[str]]]:
    """(from, to) periods with Secretary Mode off that overlap the window; to=None is now."""
    events = [e for e in store.audit.read_all()
              if e.event_type in (EventType.SECRETARY_MODE_ON, EventType.SECRETARY_MODE_OFF)]
    periods: List[Tuple[str, Optional[str]]] = []
    off_at: Optional[datetime] = None  # off from the start: the default is off
    state_on = False
    for e in events:
        at = _dt(e.timestamp) or now
        if e.event_type == EventType.SECRETARY_MODE_OFF and state_on:
            off_at, state_on = at, False
        elif e.event_type == EventType.SECRETARY_MODE_ON:
            if not state_on and at > since:
                periods.append((max(off_at or since, since).astimezone(now.tzinfo).isoformat(),
                                at.astimezone(now.tzinfo).isoformat()))
            state_on, off_at = True, None
    if not state_on:
        periods.append((max(off_at or since, since).astimezone(now.tzinfo).isoformat(), None))
    return periods


# --- the secretary brief ---------------------------------------------------------------------

BRIEF_ORDER = ("focus", "urgent", "approaching", "changes", "blockers", "follow_ups", "review",
               "next_step")
SECTION_OF = {"approaching": "approaching", "overdue": "approaching",
              "source_changed": "changes", "newly_approved": "changes",
              "priority_change": "changes", "blocked_project": "blockers",
              "stale_status": "blockers", "no_next_action": "blockers",
              "inactive_project": "blockers", "follow_up": "follow_ups",
              "deferred_review": "follow_ups"}
BRIEF_LIMIT = 3


def brief(policy, ev: Evaluation, today: date) -> Dict[str, Any]:
    """A short daily briefing from an evaluation. Pure: writes nothing."""
    from .briefing import briefing_from_store
    from .models import ItemKind, QueueStatus

    sections: Dict[str, List[Initiative]] = {k: [] for k in BRIEF_ORDER[1:6]}
    for i in ev.surfaced:
        sections["urgent" if i.urgency == "urgent" else SECTION_OF[i.type]].append(i)
    # Focus goes through the planner, so blocked work is never the focus: the ready
    # step that unblocks it is (docs/PLANNING.md).
    ctx = build_context(policy, [s.id for s in policy.sources()], today,
                        label="all approved sources")
    plan = derive_plan(ctx)
    hot = {e.id: i for i in ev.surfaced if i.urgency in ("urgent", "high")
           for e in i.evidence if e.kind == "commitment"}
    doable = [a for a in plan.actions if a.kind != "follow_up"] or plan.actions
    pick = next((a for a in doable if any(e.id in hot for e in a.evidence)),
                doable[0] if doable else None)
    if pick is not None:
        why = [r for r in pick.reasons if not r.startswith(("effort ", "confidence capped"))]
        cause = next((hot[e.id] for e in pick.evidence if e.id in hot), None)
        if cause is not None:
            why.insert(0, f"{cause.message}: {cause.reason}")
        ev.focus_element = pick.evidence[0]
        focus_line = {"title": pick.subject["label"], "next_action": pick.text,
                      "reason": "; ".join(why), "ref": pick.evidence[0].ref,
                      "initiative": cause.id if cause else None, "command": pick.command}
    else:
        b = briefing_from_store(policy.store, today, 7, 1)
        f = b.focus[0] if b.focus else None
        focus_line = ({"title": f.title, "next_action": f.next_action, "reason": f.reason,
                       "ref": f"[{f.source}]" if f.source else None, "initiative": None,
                       "command": f"kaguya item {f.id[:8]}"} if f else None)
    open_items = [i for i in policy.store.queue_items() if i.status in QueueStatus.OPEN]
    review = {k: sum(1 for i in open_items if i.kind == k)
              for k in (ItemKind.CLOSURE, ItemKind.CANDIDATE, ItemKind.FACT, ItemKind.FILE)}
    top = ev.surfaced[0] if ev.surfaced else None
    next_step = ({"text": focus_line["next_action"], "command": focus_line["command"],
                  "initiative": focus_line["initiative"], "why": focus_line["reason"]}
                 if focus_line else
                 {"text": top.next_action, "command": top.command, "initiative": top.id,
                  "why": top.reason} if top else None)
    return {"as_of": today.isoformat(), "now": ev.now, "since": ev.since,
            "secretary_mode": ev.secretary_mode, "focus": focus_line,
            "sections": {k: [i.to_dict() for i in v[:BRIEF_LIMIT]] for k, v in sections.items()},
            "more": {k: max(0, len(v) - BRIEF_LIMIT) for k, v in sections.items()},
            "review": review, "next_step": next_step,
            "shown_earlier": len(ev.open_shown), "held": len(ev.held),
            "suppressed": len(ev.suppressed), "delivery": ev.delivery_note,
            "can_deliver": ev.can_deliver, "nothing_observed": NOTHING_OBSERVED,
            "order": list(BRIEF_ORDER), "derived": True}
