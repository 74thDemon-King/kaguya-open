"""Read models for the desktop interface (and any future voice layer).

Every function here reads stored data only: config, commitments, the review
queue, projects, snapshots, context records and the audit log. Nothing here
writes stored data, opens a source file or creates the data directory. The
one side effect is the core's own: reading the audit log briefly takes the
shared data-directory lock (so a half-written line is never read), which
updates only the holder note in ``.lock``. A missing data directory is never
read at all.

Progressive disclosure:

- view functions (``today``, ``projects``, ``commitments``, ``review``,
  ``sources``, ``initiatives``, ``actions_overview``, ``activity``, ``status``)
  return level 1 (what matters now) and level 2 (``why``: the reasons) for
  each card;
- ``detail`` returns level 3 (evidence, provenance, history, allowed actions)
  for one item, only when asked.

No section returns more than ``LIMIT`` cards without saying how many more
there are, and the interface shows at most ``LIMIT`` before "Show more".
"""

from __future__ import annotations

import os
from datetime import date, datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from . import actions, automation, source_summary
from .audit import EventType
from .briefing import Line, briefing_from_store
from .errors import RecordNotFound, SourceNotApproved
from .models import Commitment, CommitmentState as S, ItemKind, QueueItem, QueueStatus
from .permissions import SourcePolicy
from .priority import Ranked, rank
from .standing import Standing, active_commitments
from .projects import ProjectBook

LIMIT = 5
MAX_SUGGESTIONS = 3  # primary focus included
READ_EVENTS = (EventType.INDEX_RUN, EventType.INDEX_PREVIEW, EventType.EXTRACT_RUN,
               EventType.EXTRACT_PREVIEW, EventType.CLOSURES_RUN, EventType.CLOSURES_PREVIEW,
               EventType.FACT_RUN, EventType.FACT_PREVIEW)


# --- small helpers -------------------------------------------------------------------

def _exists(policy: SourcePolicy) -> bool:
    return policy.store.data_dir.is_dir()


def _section(cards: List[Dict[str, Any]], empty: str) -> Dict[str, Any]:
    return {"items": cards[:LIMIT], "total": len(cards), "more": max(0, len(cards) - LIMIT),
            "empty": None if cards else empty}


def _owner(c: Commitment) -> str:
    return "you" if c.owner == "self" else (c.owner or "unassigned")


def _reasons(ranked: Dict[str, Ranked], cid: str) -> List[str]:
    r = ranked.get(cid)
    return [x for x in r.reasons[1:]] if r else []


def _card(c: Commitment, ranked: Dict[str, Ranked], line: str,
          lead: Optional[str] = None) -> Dict[str, Any]:
    r = ranked.get(c.id)
    why = ([lead] if lead else []) + [x for x in _reasons(ranked, c.id) if x != lead]
    repeats = c.next_action.strip().lower() == c.title.strip().lower()
    return {"kind": "commitment", "id": c.id, "short_id": c.id[:8], "title": c.title,
            "line": line, "state": c.state, "band": r.band if r else None,
            "due": c.due, "owner": _owner(c),
            "next_action": None if repeats else c.next_action,  # never just the title again
            "why": why}


def _focus_line(c: Commitment, ranked: Dict[str, Ranked]) -> str:
    """The next action, unless it only repeats the title; then the urgency."""
    if c.next_action.strip().lower() != c.title.strip().lower():
        return f"Next: {c.next_action}"
    r = ranked.get(c.id)
    urgency = next((x for x in (r.reasons if r else []) if x.startswith("urgency: ")), "")
    text = urgency[len("urgency: "):] or "No due date"
    return text[0].upper() + text[1:]


def _from_line(line: Line, by_id: Dict[str, Commitment], ranked) -> Dict[str, Any]:
    c = by_id[line.id]
    return _card(c, ranked, line.reason, lead=line.reason)


def _ago(timestamp: str, now: Optional[datetime] = None) -> str:
    try:
        then = datetime.fromisoformat(timestamp)
    except ValueError:
        return timestamp
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    seconds = int(((now or datetime.now(timezone.utc)) - then).total_seconds())
    if seconds < 90:
        return "just now"
    if seconds < 5400:
        return f"{seconds // 60} minutes ago"
    if seconds < 129600:
        return f"{round(seconds / 3600)} hours ago"
    return f"{round(seconds / 86400)} days ago"


def _events(policy: SourcePolicy):
    return policy.store.audit.read_all() if _exists(policy) else []


# --- status panel ---------------------------------------------------------------------

PRESENCE = {
    "calm": "Calm", "focused": "Focused", "review": "Review", "alert": "Alert", "paused": "Paused",
}


def _plural(n: int, word: str, plural: Optional[str] = None) -> str:
    return f"{n} {word if n == 1 else (plural or word + 's')}"


def _names(names: List[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _home(path) -> str:
    text, home = str(path), os.path.expanduser("~")
    return "~" + text[len(home):] if text == home or text.startswith(home + os.sep) else text


def presence(policy: SourcePolicy, on: Optional[date] = None) -> Dict[str, Any]:
    """Kaguya's state in one word, from stored data only.

    Paused (Secretary Mode off) comes first, because what Kaguya may read matters
    more than any item. Then Alert (an active commitment is overdue or critical),
    Review (suggestions await a decision), Focused (there is something you can act
    on now) and Calm (nothing needs you).
    """
    on = on or date.today()
    store = policy.store
    active = [r for r in rank(active_commitments(store), on) if r.commitment.state in S.ACTIVE]
    alert = [r for r in active if r.urgency == "overdue" or r.band == "critical"]
    pending = sum(i.status in QueueStatus.OPEN for i in store.queue_items())
    focus = briefing_from_store(store, on, 7, 1).focus
    attention = f" {_plural(len(alert), 'commitment')} overdue or critical." if alert else ""
    if not policy.secretary_mode:
        state = "paused"
        sentence = ("Secretary Mode is paused, so Kaguya reads nothing. Your stored work is "
                    "still shown." + attention)
    elif alert:
        state = "alert"
        sentence = (f"{_plural(len(alert), 'commitment')} "
                    f"{'is' if len(alert) == 1 else 'are'} overdue or critical.")
    elif pending:
        state = "review"
        sentence = f"{_plural(pending, 'suggestion')} await{'s' if pending == 1 else ''} your decision."
    elif focus:
        state, sentence = "focused", "There is one clear focus today, and nothing is overdue."
    else:
        state, sentence = "calm", "Nothing needs you right now."
    return {"state": state, "label": PRESENCE[state], "sentence": sentence,
            "counts": {"review": pending, "commitments": len(active), "alert": len(alert)}}


def status(policy: SourcePolicy, now: Optional[datetime] = None,
           on: Optional[date] = None) -> Dict[str, Any]:
    """What Kaguya can and cannot do right now. Never claims a capability it lacks."""
    on_mode = bool(policy.secretary_mode)
    on = on or (now.date() if now else date.today())
    sources = policy.sources()
    last = next((e for e in reversed(_events(policy)) if e.event_type in READ_EVENTS), None)
    if last is None:
        activity = "No source has been read."
    else:
        verb = {"index": "indexed", "extract": "checked for tasks",
                "closures": "checked for closures",
                "fact": "checked for project facts"}[last.event_type.split(".")[0]]
        activity = (f"Last read {_ago(last.timestamp, now)}: "
                    f"{os.path.basename(last.source.rstrip(os.sep)) or last.source} {verb}"
                    f"{' (preview)' if last.event_type.endswith('preview') else ''}.")
    where = _home(policy.store.data_dir)
    from . import voice_config
    # The same readiness as `kaguya voice status`: settings, availability and, with voice on,
    # macOS's microphone permission setting (read only: nothing is opened or asked)
    voice_now = voice_config.status(policy, microphone=voice_config.settings(policy.store)["enabled"])
    return {
        "presence": presence(policy, on),
        "secretary_mode": {
            "on": on_mode,
            "label": "On" if on_mode else "Paused",
            "sentence": ("Kaguya may read approved sources, but only when you start a refresh. "
                         "It does not watch folders in the background."
                         if on_mode else "Kaguya is not reading any source. Nothing is observed "
                                         "until you turn Secretary Mode on."),
            "actions": actions.describe("system", on_mode),
        },
        "microphone": _microphone(voice_now),
        "screen": _screen(policy),
        "cloud": {"active": False, "available": False, "label": "None",
                  "sentence": "Everything stays on this Mac; nothing is sent anywhere."},
        "voice": {"available": voice_now["ready"], "label": voice_now["label"],
                  "state": voice_now["state"], "sentence": voice_now["sentence"],
                  "max_seconds": voice_now["max_seconds"], "enabled": voice_now["enabled"],
                  "roles": voice_now["roles"],
                  "microphone_permission": voice_now.get("microphone_permission")},
        "privacy": (f"Everything Kaguya keeps stays in {where} on this Mac. "
                    + ("It reads only approved folders, and only when you start a refresh "
                       "and confirm each stage." if on_mode else
                       "While paused it reads no folder at all.")),
        "sources": {"approved": len(sources), "enabled": sum(s.enabled for s in sources),
                    "activity": activity},
        "data_directory": {"exists": _exists(policy), "path": str(policy.store.data_dir)},
    }


def _microphone(voice_now) -> Dict[str, Any]:
    """The microphone as stored settings and availability say: never open between requests."""
    if voice_now["ready"]:
        return {"active": False, "available": True, "label": "Push to talk",
                "sentence": "Opens only when you press Start Listening, for one request."}
    if voice_now["state"] == "paused":
        return {"active": False, "available": False, "label": "Off",
                "sentence": "Secretary Mode is paused, so the microphone stays off."}
    return {"active": False, "available": False, "label": "Unavailable",
            "sentence": "There is no microphone access: voice is off or not ready."}


def _screen(policy) -> Dict[str, Any]:
    """The real screen-access setting (Milestone 11). Never 'active': Kaguya never watches;
    at most it captures one image when you confirm it, and deletes it at once."""
    from . import automation
    st = automation.capture_status(policy)
    if not st["screen_access"]:
        return {"active": False, "available": False, "label": "No access",
                "sentence": "Screen access is off. Kaguya cannot see your screen."}
    return {"active": False, "available": st["available"],
            "label": "One capture when you confirm" if st["available"] else "Allowed, unavailable",
            "sentence": ("Kaguya never watches your screen. When you ask and confirm, it captures "
                         f"one image of {st['display_label']} and deletes it at once."
                         + ("" if st["available"] else
                            " It cannot capture now: " + "; ".join(st["unavailable_because"])
                            + "."))}


# --- Today ----------------------------------------------------------------------------

def today(policy: SourcePolicy, on: Optional[date] = None, horizon_days: int = 7
          ) -> Dict[str, Any]:
    on = on or date.today()
    store = policy.store
    commitments = active_commitments(store)
    by_id = {c.id: c for c in commitments}
    ranked = {r.commitment.id: r for r in rank(commitments, on)}
    b = briefing_from_store(store, on, horizon_days, MAX_SUGGESTIONS)

    focus = [_card(by_id[line.id], ranked, _focus_line(by_id[line.id], ranked), lead=line.reason)
             for line in b.focus]
    overdue_ids = {line.id for line in b.sections["overdue"]}
    for card in focus:
        card["overdue"] = card["id"] in overdue_ids
    primary = focus[0] if focus else None
    suggestions = focus[1:]
    review_items = b.sections["review"]
    if review_items and len(suggestions) < MAX_SUGGESTIONS - 1:
        n = len(review_items)
        suggestions.append({"kind": "review", "id": "review", "title": f"Review {n} suggestion"
                            f"{'' if n == 1 else 's'}", "line": "Approve, reject or defer.",
                            "why": [f"{n} rule-detected suggestion{'' if n == 1 else 's'} "
                                    "await your decision; nothing becomes a commitment or "
                                    "closes until you approve"]})
    deferred = b.sections["deferred"]
    if deferred and len(suggestions) < MAX_SUGGESTIONS - 1:
        c = by_id[deferred[0].id]
        suggestions.append(_card(c, ranked, "Resume, complete or defer again.",
                                 lead=deferred[0].reason))
    suggestions = suggestions[:MAX_SUGGESTIONS - 1]

    urgent_lines = list(b.sections["overdue"])
    upcoming_lines = []
    for line in b.sections["due_soon"]:
        days = (date.fromisoformat(line.due) - on).days
        (urgent_lines if days <= 2 else upcoming_lines).append(line)
    shown = {c["id"] for c in ([primary] if primary else []) + suggestions}
    urgent = [_from_line(line, by_id, ranked) for line in urgent_lines if line.id not in shown]
    for card in urgent:
        card["overdue"] = card["id"] in overdue_ids
    upcoming = [_from_line(line, by_id, ranked) for line in upcoming_lines
                if line.id not in shown]
    waiting = [_from_line(line, by_id, ranked) for line in b.sections["waiting"]]
    some_above = bool(shown & {line.id for line in urgent_lines + upcoming_lines})
    pending = [i for i in store.queue_items() if i.status in QueueStatus.OPEN]
    project_view = projects(policy, on)
    source_cards = _source_state(policy, commitments)
    active = [c for c in commitments if c.state in S.ACTIVE]
    return {
        "date": on.isoformat(),
        "status": status(policy, on=on),
        "orbit": _orbit(primary, suggestions, urgent_lines, upcoming_lines, overdue_ids,
                        b.sections["waiting"], deferred, len(pending),
                        _groups(policy, commitments)),
        "projects": {"items": project_view["items"][:3], "total": project_view["total"],
                     "more": max(0, project_view["total"] - 3), "empty": project_view["empty"]},
        "sources": {"items": source_cards[:3], "total": len(source_cards),
                    "more": max(0, len(source_cards) - 3)},
        "empty_state": None if primary else _empty_state(
            source_cards, active, commitments, len(pending), len(b.sections["waiting"]),
            len(deferred)),
        "primary": primary,
        "primary_empty": None if primary else b.empty_message("focus"),
        "suggestions": suggestions,
        "urgent": _section(urgent, "Nothing else is urgent; anything urgent is shown above."
                           if some_above else "Nothing is overdue or due in the next two days."),
        "upcoming": _section(upcoming, f"Nothing else is due in the next {horizon_days} days."),
        "waiting": _section(waiting, "Nothing is waiting or blocked."),
        "deferred_due": _section([_card(by_id[x.id], ranked, x.reason, lead=x.reason)
                                  for x in deferred], b.empty_message("deferred")),
        "review": {
            "pending": len(pending),
            "candidates": sum(i.kind == ItemKind.CANDIDATE for i in pending),
            "closures": sum(i.kind == ItemKind.CLOSURE for i in pending),
            "facts": sum(i.kind == ItemKind.FACT for i in pending),
            "files": sum(i.kind == ItemKind.FILE for i in pending),
            "empty": None if pending else "Nothing is awaiting review.",
        },
    }


RINGS = (("now", "Now", "overdue or due within two days"),
         ("soon", "Soon", "your focus and what is due this week"),
         ("later", "Later", "waiting, deferred, or awaiting review"))
RING_LIMIT = 6


def _orbit(primary, suggestions, urgent_lines, upcoming_lines, overdue_ids, waiting, deferred,
           pending: int, groups: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Place today's items on three rings by urgency. The center is the primary focus.

    ``group`` names the project (or, without one, the source) an item belongs to, so the
    interface can light up related items together; ``line`` is the item's reason.
    """
    groups = groups or {}
    rings: Dict[str, List[Dict[str, Any]]] = {key: [] for key, _, _ in RINGS}
    placed = set()

    def put(ring, item_id, title, tone, line, kind="commitment"):
        if item_id in placed:
            return
        placed.add(item_id)
        rings[ring].append({"id": item_id, "title": title, "tone": tone, "kind": kind,
                            "line": line, "group": groups.get(item_id)})

    if primary:
        placed.add(primary["id"])
    for line in urgent_lines:
        put("now", line.id, line.title, "urgent" if line.id in overdue_ids else "moon",
            line.reason)
    for card in suggestions:
        if card["kind"] == "commitment":
            put("soon", card["id"], card["title"], "moon", card["why"][0] if card["why"] else "")
    for line in upcoming_lines:
        put("soon", line.id, line.title, "moon", line.reason)
    for line in list(waiting) + list(deferred):
        put("later", line.id, line.title, "quiet", line.reason)
    if pending:
        put("later", "review", f"{_plural(pending, 'suggestion')} to review", "quiet",
            "rule-detected suggestions await your decision", "review")
    return {
        "center": ({"id": primary["id"], "title": primary["title"],
                    "tone": "urgent" if primary.get("overdue") else "moon",
                    "line": primary["line"], "group": groups.get(primary["id"])}
                   if primary else None),
        "rings": [{"key": key, "label": label, "meaning": meaning,
                   "items": rings[key][:RING_LIMIT], "total": len(rings[key])}
                  for key, label, meaning in RINGS],
    }


def _groups(policy: SourcePolicy, commitments: List[Commitment]) -> Dict[str, str]:
    """Commitment id -> the project holding its source, or else the source's folder name."""
    by_source = {}
    for s in policy.sources():
        by_source[s.id] = os.path.basename(s.path.rstrip(os.sep)) or s.path
    for p in reversed(ProjectBook(policy).list()):  # first project by name wins
        for sid in p.source_ids:
            by_source[sid] = p.name
    return {c.id: by_source[c.source_id] for c in commitments if c.source_id in by_source}


def _source_state(policy: SourcePolicy, commitments: List[Commitment]) -> List[Dict[str, Any]]:
    cards = []
    for s in policy.sources():
        snap = policy.store.snapshot(s.id)
        open_n = sum(c.source_id == s.id and c.state in S.ACTIVE for c in commitments)
        cards.append({
            "kind": "source", "id": s.id, "title": os.path.basename(s.path.rstrip(os.sep)) or s.path,
            "indexed": bool(snap), "files": len(snap["files"]) if snap else 0,
            "open": open_n, "enabled": s.enabled,
            "line": ((f"{_plural(len(snap['files']), 'file')} indexed {_ago(snap['scanned_at'])}"
                      if snap else "Approved, not indexed yet")
                     + f" · {_plural(open_n, 'open commitment')}"),
        })
    return cards


NUMBER_WORDS = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
                "ten")


def _count(n: int, word: str) -> str:
    return f"{NUMBER_WORDS[n] if n < len(NUMBER_WORDS) else n} {word if n == 1 else word + 's'}"


def _empty_state(source_cards, active, commitments, pending: int, waiting: int,
                 deferred: int) -> Dict[str, Any]:
    """When there is no focus: say why in one sentence, and name one next useful step."""
    sources_action = {"label": "Open Sources", "target": "view:sources"}

    def state(headline, sentence, next_step, command, action):
        return {"headline": headline, "sentence": sentence, "next_step": next_step,
                "command": command, "actions": [action]}

    if not source_cards:
        return state("Nothing to work on yet.",
                     "No folder is approved, so Kaguya knows nothing about your work yet.",
                     "Approve one folder with a supervised refresh in the terminal.",
                     "kaguya refresh PATH", sources_action)
    if pending:
        return state("Nothing is urgent today.",
                     f"{_plural(pending, 'suggestion')} from your sources "
                     f"await{'s' if pending == 1 else ''} review.",
                     "Review them: nothing becomes a commitment until you approve it.",
                     None, {"label": "Open Review Queue", "target": "view:review"})
    if active:
        parts = [p for p in (_plural(waiting, "item") + " waiting or blocked" if waiting else "",
                             _plural(deferred, "deferral") + " to revisit" if deferred else "")
                 if p]
        return state("Nothing you can act on right now.",
                     "Your open commitments are low priority or waiting on others"
                     + (f" ({'; '.join(parts)})" if parts else "") + ".",
                     "Check whether any of them can move.",
                     None, {"label": "Open Commitments", "target": "view:commitments"})
    indexed = [c["title"] for c in source_cards if c["indexed"]]
    waiting_index = [c["title"] for c in source_cards if not c["indexed"]]
    if indexed:
        done = any(c.state == S.COMPLETED for c in commitments)
        found = ("every commitment found so far is complete" if done
                 else "no actionable commitments were found")
        return state("Nothing is urgent today.",
                     f"Kaguya has indexed {_count(len(indexed), 'approved source')} "
                     f"({_names(indexed)}), but {found}.",
                     "Review or add a commitment: commitments come from TODOs, checkboxes and "
                     "deadlines in approved notes, found when you run a refresh.",
                     "kaguya refresh PATH", sources_action)
    verb = "is" if len(waiting_index) == 1 else "are"
    return state("Nothing is urgent today.",
                 f"{_names(waiting_index)} {verb} approved but not indexed yet.",
                 "Run a supervised refresh to index it." if len(waiting_index) == 1
                 else "Run a supervised refresh to index them.",
                 "kaguya refresh PATH", sources_action)


# --- Projects ---------------------------------------------------------------------------

def _project_commitments(project, commitments: Iterable[Commitment]) -> List[Commitment]:
    return [c for c in commitments if c.source_id in project.source_ids
            or (c.project_id and c.project_id == project.id)]


def projects(policy: SourcePolicy, on: Optional[date] = None) -> Dict[str, Any]:
    on = on or date.today()
    commitments = active_commitments(policy.store)
    ranked_list = rank(commitments, on)
    cards = []
    for p in ProjectBook(policy).list():
        mine = {c.id for c in _project_commitments(p, commitments)}
        live = [r for r in ranked_list if r.commitment.id in mine]
        overdue = sum(r.urgency == "overdue" and r.commitment.state in S.ACTIVE for r in live)
        waiting = sum(r.band == "waiting" for r in live)
        parts = [f"{len(live)} open"] if live else []
        if overdue:
            parts.append(f"{overdue} overdue")
        if waiting:
            parts.append(f"{waiting} waiting")
        actionable = [r for r in live if r.commitment.state in S.ACTIVE
                      and r.band not in ("waiting", "deferred")]
        nxt = actionable[0] if actionable else None
        why = ([f"next action comes from the highest-priority commitment you can act on: "
                f"{nxt.commitment.title}"] + nxt.reasons[1:] if nxt else
               ["no open commitment you can act on now"])
        cards.append({
            "kind": "project", "id": p.id, "short_id": p.id[:8], "title": p.name,
            "stage": p.stage or "Stage not set",
            "line": " · ".join(parts) if parts else "No open commitments.",
            "next_action": nxt.commitment.next_action if nxt else None,
            "next_commitment": nxt.commitment.id if nxt else None,
            "why": why,
        })
    return {"items": cards, "total": len(cards), "limit": LIMIT,
            "empty": None if cards else ("No projects yet. Name one in the terminal: "
                                         "kaguya project add NAME --source SOURCE")}


# --- Commitments ---------------------------------------------------------------------

def commitments(policy: SourcePolicy, on: Optional[date] = None) -> Dict[str, Any]:
    on = on or date.today()
    all_c = active_commitments(policy.store)
    ranked = rank(all_c, on)
    by_rank = {r.commitment.id: r for r in ranked}
    cards = []
    for r in ranked:
        c = r.commitment
        due = f"due {c.due}" if c.due else "no due date"
        cards.append(_card(c, by_rank, f"{c.state.replace('_', ' ')} · {due} · {_owner(c)}"))
    done = sum(c.state == S.COMPLETED for c in all_c)
    return {"items": cards, "total": len(cards), "limit": LIMIT, "completed": done,
            "empty": None if cards else "No open commitments.",
            "note": "Priority is computed for display; it never reorders or changes anything."}


# --- Review queue -----------------------------------------------------------------------

def _review_card(i: QueueItem) -> Dict[str, Any]:
    d = i.data
    if i.kind == ItemKind.CLOSURE:
        title = f"Close: {d.get('commitment_title', '')}"
        source = (f"{i.path}:{d['evidence_line']}" if d.get("evidence_line") else i.path)
        reason, confidence = d.get("explanation", ""), "rule signal"
        label = "Suggestion: the commitment stays open until you approve."
    elif i.kind == ItemKind.CANDIDATE:
        title, source = d.get("title", ""), f"{i.path}:{d.get('line')}"
        reason = f"found by rule {d.get('rule')}"
        if not d.get("next_action"):
            reason += "; needs a next action before it can be approved"
        confidence, label = d.get("confidence"), "Rule-detected suggestion, not a commitment."
    elif i.kind == ItemKind.FACT:
        title, source = f"{d.get('category', '').capitalize()}: {d.get('text', '')}", \
            f"{i.path}:{d.get('line')}"
        reason, confidence = f"found by rule {d.get('rule')}", d.get("confidence")
        label = "Rule-detected fact. Approving stores this exact line and where it came from."
    else:
        title, source = f"File {i.change}: {i.path}", i.path
        reason, confidence = i.reason, None
        label = "Approving keeps metadata only (path, size, time, hash)."
    return {"kind": "queue", "item_kind": i.kind, "id": i.id, "short_id": i.id[:8],
            "title": title, "source": source, "line": reason, "confidence": confidence,
            "label": label, "status": i.status, "actions": actions.allowed("queue", i),
            "why": [reason, label]}


def review(policy: SourcePolicy) -> Dict[str, Any]:
    order = {ItemKind.CLOSURE: 0, ItemKind.CANDIDATE: 1, ItemKind.FACT: 2,
             ItemKind.FILE: 3}
    items = sorted((i for i in policy.store.queue_items() if i.status in QueueStatus.OPEN),
                   key=lambda i: (order.get(i.kind, 3), i.path, i.data.get("line") or 0, i.id))
    cards = [_review_card(i) for i in items]
    labels = {ItemKind.CLOSURE: "Proposed closures", ItemKind.CANDIDATE: "Proposed commitments",
              ItemKind.FACT: "Proposed facts", ItemKind.FILE: "Files to approve"}
    groups = [{"kind": k, "label": labels[k], "total": sum(c["item_kind"] == k for c in cards)}
              for k in (ItemKind.CANDIDATE, ItemKind.FACT, ItemKind.CLOSURE,
                        ItemKind.FILE)]
    return {"items": cards, "total": len(cards), "limit": LIMIT,
            "groups": [g for g in groups if g["total"]],
            "empty": None if cards else "Nothing is awaiting review."}


# --- Sources ----------------------------------------------------------------------------

def sources(policy: SourcePolicy) -> Dict[str, Any]:
    on = bool(policy.secretary_mode)
    records = policy.store.context_records()
    cards = []
    for s in policy.sources():
        snap = policy.store.snapshot(s.id)
        if not s.enabled:
            privacy = "Disabled: never read."
        elif not on:
            privacy = "Not readable now: Secretary Mode is paused."
        else:
            privacy = "Readable on request: only when you start a refresh and confirm it."
        scan = ({"last_indexed": snap["scanned_at"], "files": len(snap["files"]),
                 "withheld": len(snap["withheld"])} if snap else None)
        cards.append({
            "kind": "source", "id": s.id, "short_id": s.id[:8],
            "title": os.path.basename(s.path.rstrip(os.sep)) or s.path, "path": s.path,
            "enabled": s.enabled, "exclusions": list(s.exclusions), "allow": list(s.allow),
            "scan": scan,
            "line": (f"Indexed {_ago(snap['scanned_at'])}: {len(snap['files'])} files, "
                     f"{len(snap['withheld'])} withheld" if snap else "Never indexed."),
            "privacy": privacy,
            "memory_records": sum(r.source_id == s.id for r in records),
            "refresh_command": f"kaguya refresh \"{s.path}\"",
            "actions": actions.describe("source", s),
            "refresh": _refresh_state(policy, s),
            "why": [privacy, "Kaguya reads a source only in a supervised refresh, one "
                             "confirmed stage at a time; this window itself never reads "
                             "files."],
        })
    approve = automation.REGISTRY["source.approve"]
    return {"items": cards, "total": len(cards), "limit": LIMIT,
            "secretary_mode": on,
            # no longer approved, with approved records still stored: named, never readable
            "revoked": [{"kind": "source", **x, "line": "No longer approved. Records you approved "
                         "from it are kept and not used."} for x in source_summary.revoked(policy)],
            "approve": {"label": approve.name, "inputs": approve.to_dict()["inputs"],
                        "sentence": "Name one folder. Approving reads nothing in it; you "
                                    "confirm by typing its name."},
            "empty": None if cards else ("No approved sources yet. Approve one folder "
                                         "below, then start a supervised refresh.")}


def _refresh_state(policy, s) -> Dict[str, Any]:
    """Whether a refresh can start, and why not. Reads nothing."""
    from .refresh import STAGES, STAGE_INFO
    if not s.enabled:
        why = "the source is disabled; enable it to refresh it"
    elif not policy.secretary_mode:
        why = "Secretary Mode is paused: Kaguya reads no source while paused"
    else:
        why = automation.permission_problem(
            policy, automation.instance_for(policy, "refresh.index", s.id))
    return {"available": why is None, "unavailable_because": why,
            "stages": [{"stage": st, "label": STAGE_INFO[st][0], "reads": STAGE_INFO[st][1],
                        "saves": STAGE_INFO[st][2]} for st in STAGES]}


# --- Initiatives (Milestone 9, in the command center from Milestone 12) ---------------------

def initiatives(policy: SourcePolicy, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Current initiatives from stored data. Evaluating writes nothing; only acknowledge,
    snooze and dismiss (through the dispatcher) change a reminder, never its records."""
    from .initiative import NOTHING_OBSERVED, evaluate
    ev = evaluate(policy, now)

    def card(i, group, held=None):
        return {"kind": "initiative", "id": i.id, "short_id": i.id[:8], "title": i.message,
                "line": i.reason, "type": i.type, "urgency": i.urgency,
                "band": i.urgency,  # the tag shown on the card: decided here, not in the page
                "confidence": i.confidence, "state": i.state, "note": held or i.note,
                "evidence": i.refs[:5], "next_action": i.next_action, "group": group,
                "why": list(i.reasons) + [f"urgency {i.urgency}, confidence {i.confidence}"]
                + ([held] if held else []),
                "actions": actions.describe("initiative", i)}

    sections = [
        ("now", "Now", "Reminders Kaguya would bring up now.",
         [card(i, "now") for i in ev.surfaced]),
        ("shown", "Shown earlier", "Already shown; not repeated until a reminder is due.",
         [card(i, "shown") for i in ev.open_shown]),
        ("held", "Held back", "Below your minimum urgency, in quiet hours, or low confidence.",
         [card(i, "held", why) for i, why in ev.held]),
        ("set_aside", "Set aside by you", "Acknowledged, snoozed or dismissed; they return "
         "when their evidence changes or their review time comes.",
         [card(i, "set_aside", why) for i, why in ev.suppressed]),
    ]
    total = sum(len(x[3]) for x in sections)
    return {"sections": [{"key": k, "label": label, "description": d, **_section(items,
                          f"Nothing {label.lower()}.")} for k, label, d, items in sections],
            "total": total, "delivery_note": ev.delivery_note,
            "observed_note": None if policy.secretary_mode else NOTHING_OBSERVED,
            "empty": None if total else "No initiatives: nothing in your stored work needs a "
                                        "reminder now."}


# --- Actions: what Kaguya may do, and why or why not (Milestone 12) ---------------------------

def actions_overview(policy: SourcePolicy) -> Dict[str, Any]:
    """Every registered action type with whether it may run now and why; and the actions
    the Actions view can run directly (applications and one capture). Writes nothing."""
    perms = automation.tiers(policy.store)
    tiers = [{"tier": n, "name": automation.TIER_NAMES[n], "on": perms.get(n, False),
              "changeable": n in automation.TIER_DEFAULTS,
              "command": (f"kaguya action tier {n} {'off' if perms.get(n) else 'on'}"
                          if n in automation.TIER_DEFAULTS else None)} for n in range(5)]
    catalogue = []
    for t, spec in automation.REGISTRY.items():
        problem = automation.type_problem(policy, t)
        catalogue.append({
            "type": t, "name": spec.name, "tier": spec.tier, "risk": spec.risk,
            "confirmation": spec.confirmation, "reversible": spec.reversible,
            "allowed": problem is None,
            "why": problem or ("allowed: the owner can always narrow access"
                               if spec.owner_control else
                               "allowed: it runs only after your confirmation"
                               if spec.confirmation != automation.NONE else
                               "allowed: it only shows something")})
    runnable = []
    for inst in automation.instances(policy, include_excluded=False, initiatives=False):
        if inst.target_kind not in ("application", "screen"):
            continue
        pv = automation.preview(policy, inst.id)
        runnable.append({"kind": "action", "id": inst.id, "type": inst.type,
                         "title": pv["intent"], "line": f"tier {pv['tier']} · risk {pv['risk']}",
                         "allowed": pv["ok"], "problems": pv["problems"],
                         "why": pv["problems"] or ["allowed: it runs only after your "
                                                   "confirmation"]})
    return {"secretary_mode": bool(policy.secretary_mode), "tiers": tiers,
            "catalogue": catalogue, "runnable": runnable,
            "note": "Tiers change only in the terminal (kaguya action tier N on|off), with "
                    "confirmation and audit. Every action runs through the same dispatcher.",
            "empty": None if runnable else "No application is on your allowlist; the one "
                                           "screen capture is listed when its settings exist."}


# --- Activity ---------------------------------------------------------------------------

CATEGORIES = (
    ("observed", "Observed", "Files Kaguya hashed and scanned in an approved source."),
    ("inferred", "Inferred", "Rule-based detection of tasks, closures and project facts."),
    ("proposed", "Proposed", "Suggestions added to your review queue."),
    ("approved", "Approved", "Things you approved."),
    ("acted", "Acted", "Changes made on your instruction."),
    ("discarded", "Discarded", "Rejected, withdrawn or refused."),
)


def category_of(event_type: str, outcome: str = "success") -> str:
    if outcome == "refused" or event_type.endswith(".refused"):
        return "discarded"
    if event_type.startswith("index."):
        return "observed"
    if event_type in (EventType.FACT_RUN, EventType.FACT_PREVIEW):
        return "inferred"
    if event_type.startswith(("extract.", "closures.")):
        return "inferred"
    if event_type == EventType.QUEUE_ADDED:
        return "proposed"
    if event_type in (EventType.QUEUE_APPROVED, EventType.SOURCE_APPROVED,
                      EventType.EXCEPTION_GRANTED, EventType.RECORD_PERSISTED):
        return "approved"
    if event_type in (EventType.QUEUE_REJECTED, EventType.QUEUE_WITHDRAWN,
                      EventType.QUEUE_PURGED):
        return "discarded"
    return "acted"


def _summary(e) -> str:
    d, name = e.details or {}, os.path.basename((e.source or "").rstrip(os.sep)) or e.source
    t = e.event_type
    if t.startswith("index."):
        return (f"{'Previewed' if t.endswith('preview') else 'Indexed'} {name}: "
                f"{d.get('indexed', 0)} files, {len(d.get('withheld', {}))} withheld")
    if t.startswith("extract."):
        return (f"{'Previewed' if t.endswith('preview') else 'Ran'} task detection on {name}: "
                f"{len(d.get('files_read', []) or [])} file(s) read")
    if t.startswith("closures."):
        return (f"{'Previewed' if t.endswith('preview') else 'Ran'} closure check on {name}: "
                f"{len(d.get('proposed', []) or [])} suggestion(s)")
    if t in (EventType.FACT_RUN, EventType.FACT_PREVIEW):
        return (f"{'Previewed' if t.endswith('preview') else 'Ran'} fact detection on {name}: "
                f"{len(d.get('files_read', []) or [])} file(s) read")
    if t == EventType.FACT_CHANGED:
        return f"Fact {str(d.get('id', ''))[:8]}: {d.get('action')} " \
               f"({d.get('from_state')} → {d.get('to_state')})"
    if t == EventType.FACT_DELETED:
        return f"Fact {str(d.get('id', ''))[:8]} deleted; a content-free tombstone remains"
    if t == EventType.COMMITMENT_CHANGED:
        return f"Commitment {str(d.get('id', ''))[:8]}: {d.get('action')} " \
               f"({d.get('from_state')} → {d.get('to_state')})"
    if t == EventType.SECRETARY_MODE_ON:
        return "Secretary Mode turned on"
    if t == EventType.SECRETARY_MODE_OFF:
        return "Secretary Mode paused"
    if t == EventType.READ_REFUSED:
        return f"Read refused for {name}: {d.get('reason', '')}"
    words = t.replace(".", " ").replace("_", " ")
    return f"{words[0].upper()}{words[1:]}" + (f": {name}" if name and name != "system" else "")


def activity(policy: SourcePolicy) -> Dict[str, Any]:
    events = list(reversed(_events(policy)))
    groups = {key: [] for key, _, _ in CATEGORIES}
    for e in events:
        groups[category_of(e.event_type, e.outcome)].append(e)
    out = []
    for key, label, description in CATEGORIES:
        items = [{"id": e.hash, "time": e.timestamp, "ago": _ago(e.timestamp),
                  "summary": _summary(e), "event_type": e.event_type} for e in groups[key]]
        out.append({"key": key, "label": label, "description": description,
                    **_section(items, f"Nothing {label.lower()} yet.")})
    return {"categories": out, "total": len(events),
            "empty": None if events else "No activity recorded yet."}


# --- Level 3: details on request -------------------------------------------------------------

def detail(policy: SourcePolicy, kind: str, ref: str, on: Optional[date] = None
           ) -> Dict[str, Any]:
    on = on or date.today()
    if kind in ("commitment", "queue"):
        found_kind, obj = actions.resolve(policy, ref)
        if found_kind == "commitment":
            return _commitment_detail(policy, obj, on)
        return _queue_detail(obj)
    if kind == "project":
        return _project_detail(policy, ProjectBook(policy).get(ref), on)
    if kind == "source":
        return _source_detail(policy, ref, on)
    if kind == "event":
        for e in _events(policy):
            if e.hash == ref:
                return {"kind": "event", "id": e.hash, "time": e.timestamp,
                        "event_type": e.event_type, "outcome": e.outcome, "source": e.source,
                        "details": e.details, "category": category_of(e.event_type, e.outcome)}
        raise RecordNotFound(f"No audit event {ref!r}")
    raise RecordNotFound(f"Unknown kind {kind!r}")


def _commitment_detail(policy, c: Commitment, on: date) -> Dict[str, Any]:
    ranked = {r.commitment.id: r for r in rank(active_commitments(policy.store), on)}
    r = ranked.get(c.id)
    deleted = c.state == S.DELETED
    return {
        "kind": "commitment", "id": c.id, "title": c.title, "state": c.state,
        "fields": {} if deleted else {
            "next_action": c.next_action, "due": c.due, "owner": _owner(c),
            "waiting_on": c.waiting_on, "depends_on": [d[:8] for d in c.depends_on],
            "deferred": c.deferred_reason, "defer_until": c.defer_until,
            "importance": c.importance, "importance_reason": c.importance_reason,
            "override": c.priority_override, "override_reason": c.override_reason,
            "completed_at": c.completed_at, "completion_note": c.completion_note},
        "provenance": None if deleted else {
            "origin": c.origin, "rule": c.rule, "source_id": c.source_id,
            "file": c.source_path, "line": c.line, "source_text": c.source_text,
            "source_sha256": c.source_hash, "review_item": c.review_item_id,
            "approved_at": c.approved_at, "editable": False,
            "standing": Standing(policy.store).check(c)[1]},  # e.g. source no longer approved
        "priority": {"band": r.band, "urgency": r.urgency, "importance": r.importance,
                     "reasons": r.reasons} if r else None,
        "history": [] if deleted else c.history,
        "actions": actions.describe("commitment", c),
    }


def _queue_detail(i: QueueItem) -> Dict[str, Any]:
    d = i.data
    evidence: Dict[str, Any] = {"path": i.path, "change": i.change, "status": i.status,
                                "scanned_at": i.scanned_at}
    if i.kind == ItemKind.CANDIDATE:
        evidence.update(line=d.get("line"), source_text=d.get("source_text"),
                        rule=d.get("rule"), confidence=d.get("confidence"), due=d.get("due"),
                        date_text=d.get("date_text"), date_note=d.get("date_note"),
                        owner=d.get("owner") or "unassigned", owner_basis=d.get("owner_basis"),
                        next_action=d.get("next_action"), source_sha256=d.get("source_hash"))
    elif i.kind == ItemKind.FACT:
        evidence.update(line=d.get("line"), excerpt=d.get("excerpt"), category=d.get("category"),
                        rule=d.get("rule"), confidence=d.get("confidence"),
                        source_sha256=d.get("source_hash"))
    elif i.kind == ItemKind.CLOSURE:
        evidence.update(commitment=d.get("commitment_id"), signal=d.get("closure_kind"),
                        explanation=d.get("explanation"), original_line=d.get("original_line"),
                        original_text=d.get("original_text"),
                        evidence_line=d.get("evidence_line"),
                        evidence_text=d.get("evidence_text"),
                        hash_before=d.get("source_hash_before"),
                        hash_now=d.get("source_hash_now"))
    else:
        evidence.update(size_bytes=d.get("size_bytes"), sha256=d.get("sha256"),
                        previous_sha256=(i.previous or {}).get("sha256"))
    return {"kind": "queue", "item_kind": i.kind, "id": i.id, "title": _review_card(i)["title"],
            "label": d.get("label") or _review_card(i)["label"], "evidence": evidence,
            "actions": actions.describe("queue", i)}


def _project_detail(policy, p, on: date) -> Dict[str, Any]:
    store = policy.store
    known = {s.id: s for s in policy.sources()}
    mine = _project_commitments(p, active_commitments(store))
    ranked = rank(active_commitments(store), on)
    blockers = []
    for r in ranked:
        if r.commitment in mine and r.band == "waiting":
            blockers.append({"id": r.commitment.id, "title": r.commitment.title,
                             "why": [x for x in r.reasons if x.startswith(("waiting", "blocked"))]})
    evidence = sorted(({"path": rec.path, "source": rec.source_id[:8],
                        "approved_at": rec.approved_at}
                       for rec in store.context_records() if rec.source_id in p.source_ids),
                      key=lambda x: x["path"])
    files = []
    for sid in p.source_ids:
        snap = store.snapshot(sid)
        files.append({"source": sid[:8],
                      "path": known[sid].path if sid in known else "(source no longer approved)",
                      "indexed_files": len(snap["files"]) if snap else 0,
                      "withheld": sorted(snap["withheld"]) if snap else [],
                      "last_indexed": snap["scanned_at"] if snap else None})
    history = [{"time": e.timestamp, "event": e.event_type, "details": e.details}
               for e in _events(policy)
               if e.event_type in (EventType.PROJECT_CREATED, EventType.PROJECT_CHANGED)
               and (e.details or {}).get("id") == p.id]
    from .context import context_for_project
    from .state import derive_state
    st = derive_state(context_for_project(policy, p, on))
    state = {name: {"value": getattr(st, name).value, "reasons": getattr(st, name).reasons,
                    "evidence": getattr(st, name).refs()[:5]}
             for name in ("overall", "status", "focus", "blockers", "waiting", "progress",
                          "missing", "conflicts", "urgency", "confidence")}
    return {"kind": "project", "id": p.id, "title": p.name, "stage": p.stage,
            "actions": [],
            "state": state, "status_history": st.status_history()[:5],
            "state_note": "Derived from approved stored data on request; never stored.",
            "blockers": blockers, "evidence": evidence[:50], "evidence_total": len(evidence),
            "files": files, "history": history,
            "commitments": [{"id": c.id, "title": c.title, "state": c.state} for c in mine]}


def _source_detail(policy, ref: str, on: date) -> Dict[str, Any]:
    """Source Details, from stored records only (source_summary.py)."""
    try:
        s = policy.find(ref)
    except SourceNotApproved:
        # revoked: described while an approved record of its own remains
        gone = [x for x in source_summary.revoked(policy) if x["id"] == ref]
        if not gone:
            raise
        why = {"available": False, "unavailable_because": "the source is no longer approved"}
        return {**source_summary.detail(policy, None, ref, why, {}, title=gone[0]["title"]),
                "actions": []}
    # what waits, and why: the same ranking the project's own blockers use
    blocked = {r.commitment.id: why for r in rank(active_commitments(policy.store), on)
               if r.commitment.source_id == s.id and r.band == "waiting"
               for why in [[x for x in r.reasons if x.startswith(("waiting", "blocked"))]]}
    return {**source_summary.detail(policy, s, s.id, _refresh_state(policy, s), blocked),
            "actions": actions.describe("source", s)}
