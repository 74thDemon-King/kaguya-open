"""One source, summarised from stored records only (the desktop's Source Details).

What the owner sees first is a sentence and a few counts: whether the source is approved,
whether it can be refreshed now, what was indexed, and what it contributes. The approved facts
and open commitments follow, each with the same evidence reference it has everywhere else
(``facts.evidence``). Indexed file names come last.

Nothing here opens, lists or checks a folder, and nothing is written. The folder's location, the
owner's exclusion patterns, the names of withheld files, source excerpts and audit details are
never included. A number is given only when a stored record holds it.

A revoked source has no entry in the configuration (``SourcePolicy.revoke_source``). It can still
be described, as revoked, while an approved record of its own remains.
"""

from __future__ import annotations

import os
from collections import Counter
from typing import Any, Dict, List, Optional

from .audit import EventType, Outcome
from .facts import evidence, facts_for, mapped_projects, ref
from .models import CommitmentState, FactCategory as C, FactState
from .safety import exclusion_reason
from .secret_scan import RegexSecretsScanner
from .standing import Standing, approved_versions

MAX_ITEMS = 20    # shown per section; the rest are counted
MAX_FILES = 100
MAX_HISTORY = 10
NOT_CHECKED = ("This view uses stored records only. Kaguya has not checked whether the folder is "
               "still on disk.")
FILES_NOTE = ("These names are index metadata, stored at the last confirmed refresh. Opening this "
              "list reads no file, and the files' contents are not stored in it.")
REVOKED_NAME = "Revoked source"

SECTIONS = (("blockers", "Blockers", (C.BLOCKER,), "No approved blockers from this source."),
            ("decisions", "Decisions", (C.DECISION,), "No approved decisions from this source."),
            ("milestones", "Milestones", (C.MILESTONE,), "No approved milestones from this source."),
            ("facts", "Other approved facts", (C.STATUS, C.GOAL, C.PLAN),
             "No other approved facts from this source."))
HISTORY = {EventType.SOURCE_APPROVED: "Approved", EventType.SOURCE_ENABLED: "Enabled",
           EventType.SOURCE_DISABLED: "Disabled", EventType.SOURCE_REVOKED: "Revoked",
           EventType.SOURCE_EXCLUSIONS_CHANGED: "Exclusions changed",
           EventType.SOURCE_ALLOW_CHANGED: "Exclusions changed",
           EventType.INDEX_RUN: "Indexed in a refresh you confirmed"}


def _n(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def name_of(root: str) -> str:
    return os.path.basename((root or "").rstrip(os.sep))


def _records(store) -> List[Any]:
    return store.facts() + store.commitments() + store.context_records()


def revoked(policy) -> List[Dict[str, Any]]:
    """Sources no longer approved that approved records still name: id and folder name."""
    known = {s.id for s in policy.sources()}
    found: Dict[str, str] = {}
    for r in _records(policy.store):
        if r.source_id and r.source_id not in known and getattr(r, "state", "") != FactState.DELETED:
            found[r.source_id] = found.get(r.source_id) or name_of(getattr(r, "source_root", ""))
    return [{"id": i, "title": n or REVOKED_NAME} for i, n in sorted(found.items(), key=lambda x: x[1])]


def _withheld_reason(reason: Any) -> str:
    """A fixed phrase: the stored reason may name a pattern."""
    text = str(reason or "")
    for start, words in (("likely secret", "may contain a secret"), ("too large", "too large to scan"),
                         ("unreadable", "could not be read")):
        if text.startswith(start):
            return words
    return "withheld by a safety rule"


def _files(snap: Optional[Dict[str, Any]], source) -> Dict[str, Any]:
    names = sorted((snap or {}).get("files") or {})
    withheld = (snap or {}).get("withheld") or {}
    scan = RegexSecretsScanner()
    # an exclusion added since the last refresh applies to the stored names at once
    shown = [n for n in names if not exclusion_reason(n, source.exclusions, source.allow)
             and not scan.scan("name", n.encode("utf-8", "replace"))] if source else []
    reasons = Counter(_withheld_reason((w or {}).get("reason")) for w in withheld.values())
    return {"note": FILES_NOTE, "items": shown[:MAX_FILES], "total": len(names),
            "more": max(0, len(shown) - MAX_FILES), "hidden": len(names) - len(shown),
            "withheld": len(withheld),
            "withheld_reasons": [{"reason": r, "count": n} for r, n in sorted(reasons.items())],
            "empty": None if names else ("The last index found no files." if snap
                                         else "No files are indexed.")}


def _history(policy, source_id: str) -> List[Dict[str, str]]:
    """When it was approved, changed and indexed: a date and fixed words, nothing else."""
    if not policy.store.data_dir.is_dir():
        return []
    out = [{"time": e.timestamp, "label": HISTORY[e.event_type]}
           for e in policy.store.audit.read_all()
           if e.event_type in HISTORY and e.outcome == Outcome.SUCCESS
           and (e.details or {}).get("source_id") == source_id]
    return out[::-1][:MAX_HISTORY]


def _summary(title, state, on, refresh, snap, files, facts: int, commitments: int) -> str:
    said = []
    if state == "revoked":
        said.append(f"{title} is no longer approved. Kaguya may not read it.")
    elif state == "disabled":
        said.append(f"{title} is approved but disabled. Kaguya does not read it until you enable it.")
    elif not on:
        said.append(f"{title} is approved and enabled. Secretary Mode is paused, so it is not "
                    "eligible for a refresh now.")
    elif refresh["available"]:
        said.append(f"{title} is approved and enabled. It is eligible for a supervised refresh while "
                    "Secretary Mode is on.")
    else:
        said.append(f"{title} is approved and enabled, but it is not eligible for a refresh now: "
                    f"{refresh['unavailable_because']}.")
    if snap:
        said.append(f"Kaguya has indexed {_n(files['total'], 'file')}, with {files['withheld']} withheld.")
    elif state != "revoked":
        said.append("Kaguya has no stored index for it.")
    counts = f"{_n(facts, 'approved fact')} and {_n(commitments, 'open commitment')}"
    if state == "enabled":
        said.append(f"It currently contributes {counts}.")
    elif facts or commitments:
        said.append(f"Kaguya keeps {counts} from it, but does not use them"
                    + (" while it is disabled." if state == "disabled" else "."))
    return " ".join(said)


def _may(state: str) -> str:
    if state == "revoked":
        return ("Kaguya may do nothing with this folder. Records you approved earlier stay stored "
                "and are not used. To use the folder again, approve it again.")
    if state == "disabled":
        return ("Kaguya may only keep the records you already approved. It can't read the folder or "
                "use those records until you enable the source.")
    return ("Kaguya may read this folder only in a refresh you start and confirm, one stage at a "
            "time, and only while Secretary Mode is on. It never changes the folder. New facts and "
            "commitments wait for your approval.")


def detail(policy, source, source_id: str, refresh: Dict[str, Any], blocked: Dict[str, List[str]],
           title: str = "") -> Dict[str, Any]:
    """The summary of one source. ``source`` is None for a revoked one; ``refresh`` is the
    existing refresh standing; ``blocked`` maps a commitment id to why it is waiting."""
    store = policy.store
    state = "revoked" if source is None else "enabled" if source.enabled else "disabled"
    title = title or (name_of(source.path) if source else "") or REVOKED_NAME
    on = bool(policy.secretary_mode)
    snap = store.snapshot(source_id) if source else None
    files = _files(snap, source)
    versions = approved_versions(store)
    standing = Standing(store, versions)
    facts = [f for f in facts_for(store, [source_id]) if f.is_approved]
    mine = [c for c in store.commitments() if c.source_id == source_id and c.is_approved]
    open_ = [c for c in mine if c.state in CommitmentState.ACTIVE]
    deferred = sum(c.state == CommitmentState.DEFERRED for c in mine)
    changed = missing = 0

    def item(kind: str, obj: Any, text: str, line: str = "") -> Dict[str, Any]:
        e = evidence(policy, kind, obj, versions, standing)
        return {"kind": kind, "id": obj.id, "text": text, "line": line, "evidence": ref(e)}

    for kind, obj in [("fact", f) for f in facts] + [("commitment", c) for c in open_]:
        e = evidence(policy, kind, obj, versions, standing)
        indexed = ((snap or {}).get("files") or {}).get(e["path"]) or {}
        # changed: a newer approved version is stored, or the index holds another version
        changed += "file changed since" in e["notes"] or bool(
            obj.source_hash and indexed.get("sha256") and indexed["sha256"] != obj.source_hash)
        if snap and e["path"]:
            missing += (e["path"] not in (snap.get("files") or {})
                        and e["path"] not in (snap.get("withheld") or {}))

    sections = [{"key": "commitments", "label": "Open commitments",
                 "items": [item("commitment", c, c.title, f"Due {c.due}" if c.due else "") for c in open_],
                 "empty": "No open commitments from this source."}]
    for key, label, categories, empty in SECTIONS:
        items = [item("fact", f, f.text, f.category.capitalize() if key == "facts" else "")
                 for f in facts if f.category in categories]
        if key == "blockers":
            items += [item("commitment", c, c.title, "; ".join(blocked[c.id]))
                      for c in open_ if c.id in blocked]
        sections.append({"key": key, "label": label, "items": items, "empty": empty})
    for s in sections:
        s["total"] = len(s["items"])
        s["items"], s["more"] = s["items"][:MAX_ITEMS], max(0, s["total"] - MAX_ITEMS)

    notices = []
    if source and not snap:
        notices.append("Approved, but no index is stored"
                       + (", although records approved from it remain. A supervised refresh stores a "
                          "new one." if mine or facts else ". It has not been refreshed yet."))
    if snap and not files["total"]:
        notices.append("The last index found no files.")
    if source and not facts:
        notices.append("Approved, but no facts from it have been approved yet.")
    if files["withheld"]:
        notices.append(f"{_n(files['withheld'], 'file')} withheld from the index for safety.")
    if state != "revoked" and changed:
        notices.append(f"{_n(changed, 'record')} may be out of date: the file changed after approval.")
    if missing:
        notices.append(f"{_n(missing, 'record')} cite a file that is not in the latest index."
                       if missing != 1 else "1 record cites a file that is not in the latest index.")
    projects = [{"id": p.id, "name": p.name} for p in mapped_projects(store, source_id)]

    return {
        "kind": "source", "id": source_id, "title": title, "state": state,
        "enabled": state == "enabled", "summary": _summary(title, state, on, refresh, snap, files,
                                                           len(facts), len(open_)),
        "may": _may(state),
        "status": [
            {"label": "Approval", "value": "No longer approved" if source is None else
             f"Approved {source.approved_at[:10]}" if source.approved_at else "Approved"},
            {"label": "State", "value": state.capitalize()},
            {"label": "Refresh", "value": "Eligible now, when you start one" if refresh["available"]
             else "Not eligible now"},
            {"label": "Secretary Mode", "value": "On: a refresh you confirm may read approved sources"
             if on else "Paused: Kaguya reads no source"},
            {"label": "Last indexed", "value": snap.get("scanned_at") if snap else None,
             "empty": "The index was removed when it was revoked" if source is None else "Never, as far as stored records show"},
            {"label": "Projects", "value": ", ".join(p["name"] for p in projects) or None,
             "empty": "Not mapped to a project"}],
        # None where no stored record holds a number: shown as such, never as 0
        "counts": [{"key": "indexed", "label": "Indexed files", "value": files["total"] if snap else None},
                   {"key": "withheld", "label": "Withheld files", "value": files["withheld"] if snap else None},
                   {"key": "facts", "label": "Approved facts", "value": len(facts)},
                   {"key": "commitments", "label": "Open commitments", "value": len(open_)}],
        "deferred": deferred, "notices": notices, "not_checked": NOT_CHECKED,
        "projects": projects, "sections": sections, "history": _history(policy, source_id),
        "files": files, "files_total": files["total"],
        "last_indexed": snap.get("scanned_at") if snap else None}
