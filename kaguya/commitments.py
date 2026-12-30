"""Commitment lifecycle: every change is an explicit, audited owner action.

States (see docs/COMMITMENTS.md)::

    proposed ──approve──▶ open ◀──pause── in_progress
        │                 │  ▲ ──start──▶     │
      reject              │  └──resume── deferred ◀──defer── open / in_progress
        ▼                 ▼
    rejected          completed ──reopen──▶ open
                          (any stored state) ──delete (confirmed)──▶ deleted

``proposed`` and ``rejected`` are states of a candidate in the review queue.
Nothing here reads a source file, so none of it needs secretary mode.

Every change appends ``{at, action, changes: {field: [old, new]}, reason}``
to the commitment's own ``history`` (prior values are kept with the record)
and writes a ``commitment.changed`` audit event naming the action, the fields
changed, the state transition and the owner's reason, but not field values.
Provenance fields (source, path, line, source text, rule, fingerprint, hash)
can never be edited. Deletion replaces the record with a content-free
tombstone that keeps only its id, fingerprint and time, so the same source
line is not proposed again.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Dict, Iterable, List, Optional

from .audit import EventType, Outcome
from .errors import ConfirmationRequired, KaguyaError, RecordNotFound
from .models import Commitment, CommitmentState as S, ItemKind, QueueStatus, now_iso
from .permissions import SourcePolicy
from .store import locked, record_fingerprint


class LifecycleError(KaguyaError):
    """An action is not allowed in the commitment's current state."""


# action -> {from_state: to_state}
TRANSITIONS: Dict[str, Dict[str, str]] = {
    "start": {S.OPEN: S.IN_PROGRESS},
    "pause": {S.IN_PROGRESS: S.OPEN},
    "defer": {S.OPEN: S.DEFERRED, S.IN_PROGRESS: S.DEFERRED},
    "resume": {S.DEFERRED: S.OPEN},
    "complete": {S.OPEN: S.COMPLETED, S.IN_PROGRESS: S.COMPLETED, S.DEFERRED: S.COMPLETED},
    "reopen": {S.COMPLETED: S.OPEN},
}

EDITABLE = ("title", "owner", "due", "next_action")
IMPORTANCE = ("high", "normal", "low")
BANDS = ("critical", "high", "normal", "low")
_SELF = {"me", "self", "myself", "i"}
_NONE = {"none", "unassigned", "clear", ""}


def parse_iso_date(value: str, label: str = "date") -> Optional[str]:
    """Validate YYYY-MM-DD, or ``none`` to clear. Never guesses."""
    value = value.strip()
    if value.lower() in _NONE:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise LifecycleError(f"{label} must be YYYY-MM-DD (or 'none'), not {value!r}")


class CommitmentBook:
    def __init__(self, policy: SourcePolicy):
        self.policy = policy
        self.store = policy.store

    # --- reading -------------------------------------------------------------

    def all(self) -> List[Commitment]:
        return self.store.commitments()

    def list(self, states: Optional[Iterable[str]] = S.LIVE) -> List[Commitment]:
        wanted = None if states is None else set(states)
        return [c for c in self.all() if wanted is None or c.state in wanted]

    def get(self, ref: str, include_deleted: bool = False) -> Commitment:
        pool = [c for c in self.all() if include_deleted or c.state != S.DELETED]
        matches = [c for c in pool if c.id == ref] or [
            c for c in pool if len(ref) >= 4 and c.id.startswith(ref)
        ]
        if len(matches) != 1:
            raise RecordNotFound(f"No single commitment matches {ref!r}")
        return matches[0]

    # --- state transitions --------------------------------------------------------

    @locked
    def transition(self, ref: str, action: str, reason: str = "",
                   until: Optional[str] = None) -> Commitment:
        c = self.get(ref)
        table = TRANSITIONS[action]
        if c.state not in table:
            self._refuse(c, action, f"cannot {action} a commitment that is {c.state}")
        # A completion note is required everywhere (terminal, desktop, item, dispatcher):
        # completing, like deferring and reopening, records why.
        if action in ("defer", "reopen", "complete") and not reason.strip():
            self._refuse(c, action, f"{action} requires a reason")
        new_state = table[c.state]
        changes: Dict[str, List[Any]] = {"state": [c.state, new_state]}
        if action == "defer":
            until_iso = parse_iso_date(until, "--until") if until else None
            changes.update(deferred_reason=[c.deferred_reason, reason.strip()],
                           defer_until=[c.defer_until, until_iso])
        if action == "resume":
            changes.update(deferred_reason=[c.deferred_reason, None],
                           defer_until=[c.defer_until, None])
        if action == "complete":
            changes.update(completed_at=[c.completed_at, now_iso()],
                           completion_note=[c.completion_note, reason.strip() or None])
        if action == "reopen":
            changes.update(completed_at=[c.completed_at, None],
                           completion_note=[c.completion_note, None])
        return self._apply(c, action, changes, reason)

    def start(self, ref): return self.transition(ref, "start")
    def pause(self, ref): return self.transition(ref, "pause")
    def defer(self, ref, reason, until=None): return self.transition(ref, "defer", reason, until)
    def resume(self, ref, reason=""): return self.transition(ref, "resume", reason)
    def complete(self, ref, note): return self.transition(ref, "complete", note)
    def reopen(self, ref, reason): return self.transition(ref, "reopen", reason)

    # --- edits ---------------------------------------------------------------------

    @locked
    def edit(self, ref: str, reason: str = "", **fields: Optional[str]) -> Commitment:
        """Edit title, owner, due or next_action. Provenance cannot be edited."""
        c = self.get(ref)
        self._require_live(c, "edit")
        unknown = set(fields) - set(EDITABLE)
        if unknown:
            self._refuse(c, "edit", f"cannot edit {', '.join(sorted(unknown))} "
                                    "(provenance and state are not editable)")
        changes: Dict[str, List[Any]] = {}
        for name, raw in fields.items():
            if raw is None:
                continue
            if name in ("title", "next_action"):
                value: Optional[str] = raw.strip()
                if not value:
                    self._refuse(c, "edit", f"{name} cannot be empty")
            elif name == "owner":
                value = (None if raw.strip().lower() in _NONE
                         else "self" if raw.strip().lower() in _SELF else raw.strip())
            else:
                value = parse_iso_date(raw, "due")
            if getattr(c, name) != value:
                changes[name] = [getattr(c, name), value]
        if not changes:
            self._refuse(c, "edit", "nothing to change")
        return self._apply(c, "edit", changes, reason)

    @locked
    def set_waiting(self, ref: str, on: Optional[str], reason: str = "") -> Commitment:
        c = self.get(ref)
        self._require_live(c, "wait")
        value = on.strip() if on and on.strip() else None
        if value == c.waiting_on:
            self._refuse(c, "wait", "nothing to change")
        return self._apply(c, "wait", {"waiting_on": [c.waiting_on, value]}, reason)

    @locked
    def set_dependencies(self, ref: str, on: List[str], reason: str = "") -> Commitment:
        c = self.get(ref)
        self._require_live(c, "depend")
        ids = []
        for other_ref in on:
            other = self.get(other_ref)
            if other.id == c.id:
                self._refuse(c, "depend", "a commitment cannot depend on itself")
            ids.append(other.id)
        if self._creates_cycle(c.id, ids):
            self._refuse(c, "depend", "that dependency would create a cycle")
        return self._apply(c, "depend", {"depends_on": [list(c.depends_on), ids]}, reason)

    @locked
    def set_importance(self, ref: str, level: str, reason: str) -> Commitment:
        c = self.get(ref)
        self._require_live(c, "importance")
        level = level.lower()
        value = None if level in ("unrated", "none", "clear") else level
        if value is not None and value not in IMPORTANCE:
            self._refuse(c, "importance", f"importance must be one of {', '.join(IMPORTANCE)}")
        if not reason.strip():
            self._refuse(c, "importance", "setting importance requires a reason")
        return self._apply(c, "importance", {
            "importance": [c.importance, value],
            "importance_reason": [c.importance_reason, reason.strip() if value else None],
        }, reason)

    @locked
    def override_priority(self, ref: str, band: str, reason: str) -> Commitment:
        c = self.get(ref)
        self._require_live(c, "override")
        band = band.lower()
        value = None if band in ("clear", "none") else band
        if value is not None and value not in BANDS:
            self._refuse(c, "override", f"priority must be one of {', '.join(BANDS)} or clear")
        if not reason.strip():
            self._refuse(c, "override", "a priority override requires a reason")
        return self._apply(c, "override", {
            "priority_override": [c.priority_override, value],
            "override_reason": [c.override_reason, reason.strip() if value else None],
        }, reason)

    # --- deletion ------------------------------------------------------------------

    @locked
    def delete(self, ref: str, confirmed: bool = False, reason: str = "") -> Dict[str, Any]:
        """Replace a commitment with a content-free tombstone. Needs confirmation."""
        c = self.get(ref)
        if not confirmed:
            self._refuse(c, "delete", "deletion not confirmed", error=ConfirmationRequired)
        from .extraction import commitment_root_key  # local import: extraction imports review

        fingerprint_of_record = record_fingerprint(c.to_dict())
        tombstone = Commitment(
            id=c.id, title="", next_action="", fingerprint=c.fingerprint,
            root_key=commitment_root_key(c),  # so the line is not proposed again after re-approval
            review_item_id=c.review_item_id, origin=c.origin,
            status=c.status, approved_at=c.approved_at, created_at=c.created_at,
            state=S.DELETED, deleted_at=now_iso(), updated_at=now_iso(),
        )
        self.store.replace_commitment(tombstone)
        # Queue items about this commitment hold its source line; remove them.
        items = self.store.queue_items()
        kept = [i for i in items
                if not (i.id == c.review_item_id
                        or (i.kind == ItemKind.CLOSURE and i.data.get("commitment_id") == c.id))]
        removed = len(items) - len(kept)
        if removed:
            self.store.save_queue_items(kept)
        details = {"id": c.id, "from_state": c.state, "record_sha256": fingerprint_of_record,
                   "queue_items_removed": removed, "reason": reason.strip() or None}
        self.store.audit.append(EventType.COMMITMENT_DELETED, "system", Outcome.SUCCESS, details)
        return details

    # --- helpers --------------------------------------------------------------------

    def _apply(self, c: Commitment, action: str, changes: Dict[str, List[Any]],
               reason: str) -> Commitment:
        at = now_iso()
        for name, (_, new) in changes.items():
            setattr(c, name, new)
        c.updated_at = at
        c.history.append({"at": at, "action": action, "changes": changes,
                          "reason": reason.strip() or None})
        self.store.replace_commitment(c)
        state = changes.get("state")
        self.store.audit.append(
            EventType.COMMITMENT_CHANGED, c.source_root or "system", Outcome.SUCCESS,
            {"id": c.id, "action": action, "fields": sorted(changes),
             "from_state": state[0] if state else c.state,
             "to_state": state[1] if state else c.state,
             "reason": reason.strip() or None},
        )
        return c

    def _require_live(self, c: Commitment, action: str) -> None:
        if c.state not in S.LIVE:
            self._refuse(c, action, f"cannot {action} a commitment that is {c.state}; "
                                    "reopen it first")

    def _refuse(self, c: Commitment, action: str, why: str, error=LifecycleError) -> None:
        self.store.audit.append(EventType.COMMITMENT_REFUSED, "system", Outcome.REFUSED,
                                {"id": c.id, "action": action, "reason": why})
        raise error(f"Cannot {action} commitment {c.id[:8]}: {why}")

    def _creates_cycle(self, start: str, deps: List[str]) -> bool:
        graph = {c.id: list(c.depends_on) for c in self.all()}
        graph[start] = deps
        stack, seen = list(deps), set()
        while stack:
            node = stack.pop()
            if node == start:
                return True
            if node not in seen:
                seen.add(node)
                stack.extend(graph.get(node, []))
        return False
