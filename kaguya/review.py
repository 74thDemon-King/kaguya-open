"""The review queue: indexing results awaiting the owner's decision.

Queue items persist across restarts in ``review_queue.json``. They are not
memory. Decisions:

- **approve**: the item becomes an approved ContextRecord with full
  provenance (source, root, relative path, run, scan time, change), a
  Commitment (a candidate), a completed Commitment (a closure) or a stored
  ProjectFact (a fact, with its exact excerpt and provenance);
- **reject**: the item is closed and never becomes memory;
- **defer**: the item stays open for a later decision.

Every decision, and every refused decision, is written to the audit log.

Retention: closed items (rejected, superseded, withdrawn) and deferred items
can be purged with ``purge``. Purging a rejected fact or candidate item removes the visible
item only: its rejection lives on as a suppression record (``suppression.py``),
written at rejection time, or by the purge itself for items rejected before
suppression records existed. Approved items are never purged here; they are
the provenance link of a memory record and go only when that record is
deleted. Pending items must be decided first.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional, Sequence

from .audit import EventType, Outcome
from .errors import ConfirmationRequired, ReviewError, SourceNotApproved
from .models import (
    Commitment,
    ContextRecord,
    ItemKind,
    Origin,
    ProjectFact,
    QueueItem,
    QueueStatus,
    now_iso,
)
from .permissions import SourcePolicy
from .store import locked
from .suppression import item_keys, suppress

PURGEABLE = (
    QueueStatus.REJECTED,
    QueueStatus.SUPERSEDED,
    QueueStatus.WITHDRAWN,
    QueueStatus.DEFERRED,
)
DEFAULT_PURGE = (QueueStatus.REJECTED, QueueStatus.SUPERSEDED, QueueStatus.WITHDRAWN)


class ReviewQueue:
    def __init__(self, policy: SourcePolicy):
        self.policy = policy
        self.store = policy.store

    def list(self, statuses: Optional[Iterable[str]] = QueueStatus.OPEN) -> List[QueueItem]:
        items = self.store.queue_items()
        if statuses is None:
            return items
        wanted = set(statuses)
        return [i for i in items if i.status in wanted]

    @locked
    def add(self, new_items: Sequence[QueueItem]) -> List[QueueItem]:
        """Persist new pending items.

        A new *file* item supersedes open file items for the same path.
        Candidate items never supersede anything: duplicates are prevented
        by fingerprint before they are added (see extraction.py).
        """
        if not new_items:
            return []
        items = self.store.queue_items()
        keys = {(i.source_id, i.path) for i in new_items if i.kind == ItemKind.FILE}
        superseded = []
        for item in items:
            if (item.kind == ItemKind.FILE and item.status in QueueStatus.OPEN
                    and (item.source_id, item.path) in keys):
                item.status = QueueStatus.SUPERSEDED
                item.decided_at = now_iso()
                superseded.append(item.id)
        items.extend(new_items)
        self.store.save_queue_items(items)
        self.store.audit.append(
            EventType.QUEUE_ADDED,
            new_items[0].source_root,
            Outcome.SUCCESS,
            {"items": [i.id for i in new_items], "superseded": superseded,
             "run_id": new_items[0].run_id},
        )
        return list(new_items)

    def get(self, ref: str) -> QueueItem:
        """Find an item by id or unique id prefix (4+ characters)."""
        items = self.store.queue_items()
        exact = [i for i in items if i.id == ref]
        matches = exact or [i for i in items if len(ref) >= 4 and i.id.startswith(ref)]
        if len(matches) != 1:
            raise ReviewError(f"No single review item matches {ref!r}")
        return matches[0]

    # --- decisions --------------------------------------------------------

    @locked
    def approve(self, ref: str, next_action: Optional[str] = None):
        """Approve an item. Returns a ContextRecord (file) or a Commitment (candidate).

        ``next_action`` lets the owner supply or replace the next action of a
        candidate; a bare deadline has none and cannot be approved without it.
        """
        item = self._open_item(ref, "approve")
        try:
            source = self.policy.get(item.source_id)
        except SourceNotApproved:
            self._refuse(item, "approve", "source is no longer approved")
        if item.kind == ItemKind.CANDIDATE:
            return self._approve_candidate(item, source, next_action)
        if item.kind == ItemKind.FACT:
            if next_action:
                self._refuse(item, "approve", "a next action does not apply to a fact")
            return self._approve_fact(item, source)
        if item.kind == ItemKind.CLOSURE:
            if next_action:
                self._refuse(item, "approve", "a next action does not apply to a closure")
            return self._approve_closure(item)
        if next_action:
            self._refuse(item, "approve", "a next action applies only to candidates")
        record = ContextRecord(
            id=item.id,  # deterministic, so a retried approval cannot duplicate
            source_id=item.source_id,
            source_root=source.path,
            path=item.path,
            data=dict(item.data),
            origin=Origin.OBSERVED,
            observed_at=item.scanned_at,
            run_id=item.run_id,
            review_item_id=item.id,
            change=item.change,
        )
        record.approve()
        self.store.save_context_record(record)
        self._close(item, QueueStatus.APPROVED, EventType.QUEUE_APPROVED, record.id)
        return record

    def _approve_candidate(self, item: QueueItem, source, next_action: Optional[str]) -> Commitment:
        data = item.data
        action = (next_action or data.get("next_action") or "").strip()
        if not action:
            self._refuse(item, "approve",
                         "this candidate has no next action; supply one with --next-action")
        commitment = Commitment(
            id=item.id,  # a new id per candidate: never overwrites another commitment
            title=data["title"],
            next_action=action,
            source_id=item.source_id,
            source_path=item.path,
            source_root=source.path,
            due=data.get("due"),
            origin=Origin.RULE_DETECTED,
            owner=data.get("owner"),  # None stays None: unassigned is never assumed
            source_hash=data.get("source_hash"),
            line=data.get("line"),
            source_text=data.get("source_text"),
            rule=data.get("rule"),
            fingerprint=data.get("fingerprint"),
            review_item_id=item.id,
            root_key=item_keys(item)["root_key"],
        )
        commitment.approve()
        commitment.history.append({"at": commitment.approved_at, "action": "approved",
                                   "changes": {"state": ["proposed", "open"]},
                                   "reason": None})
        self.store.save_commitment(commitment)
        self._close(item, QueueStatus.APPROVED, EventType.QUEUE_APPROVED,
                    commitment_id=commitment.id)
        return commitment

    def _approve_fact(self, item: QueueItem, source) -> ProjectFact:
        """Store the exact excerpt and its provenance. The owner's approval is the only path.

        A project is recorded only when exactly one project's approved source
        mapping contains the source; otherwise the fact stays source-level.
        """
        data = item.data
        if any(f.fingerprint == data.get("fingerprint") for f in self.store.facts()):
            self._refuse(item, "approve", "the same fact is already stored")
        projects = [p for p in self.store.projects() if item.source_id in p.source_ids]
        fact = ProjectFact(
            id=item.id,  # deterministic, so a retried approval cannot duplicate
            category=data["category"],
            excerpt=data["excerpt"],
            text=data["text"],
            source_id=item.source_id,
            source_path=item.path,
            source_root=source.path,
            line=data["line"],
            rule=data["rule"],
            confidence=data["confidence"],
            source_hash=data["source_hash"],
            project_id=projects[0].id if len(projects) == 1 else None,
            fingerprint=data.get("fingerprint"),
            review_item_id=item.id,
            root_key=item_keys(item)["root_key"],
        )
        fact.approve()
        fact.history.append({"at": fact.approved_at, "action": "approved",
                             "changes": {"state": ["proposed", fact.state]}, "reason": None})
        self.store.save_fact(fact)
        self._close(item, QueueStatus.APPROVED, EventType.QUEUE_APPROVED, fact_id=fact.id)
        return fact

    def _approve_closure(self, item: QueueItem) -> Commitment:
        """Complete the commitment the closure refers to. The owner's approval is the action."""
        from .commitments import CommitmentBook  # local import: commitments imports review's deps
        from .errors import RecordNotFound
        from .models import CommitmentState

        book = CommitmentBook(self.policy)
        try:
            commitment = book.get(item.data["commitment_id"])
        except RecordNotFound:
            self._refuse(item, "approve", "the commitment no longer exists")
        if commitment.state not in CommitmentState.LIVE:
            self._refuse(item, "approve", f"the commitment is already {commitment.state}")
        commitment = book.complete(
            commitment.id, f"closed by approved closure {item.id[:8]}: {item.data['explanation']}")
        self._close(item, QueueStatus.APPROVED, EventType.QUEUE_APPROVED,
                    commitment_id=commitment.id)
        return commitment

    @locked
    def reject(self, ref: str) -> QueueItem:
        item = self._open_item(ref, "reject")
        item = self._close(item, QueueStatus.REJECTED, EventType.QUEUE_REJECTED)
        suppress(self.store, item, "rejected by you")
        return item

    @locked
    def defer(self, ref: str) -> QueueItem:
        item = self._open_item(ref, "defer")
        if item.status == QueueStatus.DEFERRED:
            return item
        return self._close(item, QueueStatus.DEFERRED, EventType.QUEUE_DEFERRED)

    # --- retention --------------------------------------------------------

    def purge_candidates(
        self, statuses: Sequence[str] = DEFAULT_PURGE, older_than_days: Optional[int] = None
    ) -> List[QueueItem]:
        bad = [s for s in statuses if s not in PURGEABLE]
        if bad:
            raise ReviewError(
                f"Cannot purge {', '.join(bad)} items: approved items are removed only "
                "with their memory record, and pending items must be decided first"
            )
        cutoff = None
        if older_than_days is not None:
            cutoff = datetime.now(timezone.utc) - timedelta(days=older_than_days)
        chosen = []
        for item in self.store.queue_items():
            if item.status not in statuses:
                continue
            when = item.decided_at or item.created_at
            if cutoff and datetime.fromisoformat(when) > cutoff:
                continue
            chosen.append(item)
        return chosen

    @locked
    def purge(
        self,
        statuses: Sequence[str] = DEFAULT_PURGE,
        older_than_days: Optional[int] = None,
        confirmed: bool = False,
    ) -> List[QueueItem]:
        """Remove closed or deferred queue items. Requires ``confirmed=True``."""
        chosen = self.purge_candidates(statuses, older_than_days)
        if not confirmed:
            self.store.audit.append(
                EventType.QUEUE_REFUSED, "system", Outcome.REFUSED,
                {"action": "purge", "reason": "not confirmed", "would_remove": len(chosen)},
            )
            raise ConfirmationRequired("Purging queue items requires explicit confirmation")
        kept = 0
        for item in chosen:  # the rejection outlives the visible item
            if suppress(self.store, item, "rejected; recorded when its queue item was purged"):
                kept += 1
        ids = {i.id for i in chosen}
        if ids:
            self.store.save_queue_items([i for i in self.store.queue_items() if i.id not in ids])
        by_status: Dict[str, int] = {}
        for item in chosen:
            by_status[item.status] = by_status.get(item.status, 0) + 1
        self.store.audit.append(
            EventType.QUEUE_PURGED, "system", Outcome.SUCCESS,
            {"statuses": list(statuses), "older_than_days": older_than_days,
             "removed": len(chosen), "by_status": by_status, "item_ids": sorted(ids),
             "suppressions_recorded": kept},
        )
        return chosen

    # --- helpers ----------------------------------------------------------

    def _open_item(self, ref: str, action: str) -> QueueItem:
        try:
            item = self.get(ref)
        except ReviewError:
            self.store.audit.append(EventType.QUEUE_REFUSED, "system", Outcome.REFUSED,
                                    {"ref": ref, "action": action, "reason": "not found"})
            raise
        if item.status not in QueueStatus.OPEN:
            self._refuse(item, action, f"item is already {item.status}")
        return item

    def _refuse(self, item: QueueItem, action: str, reason: str) -> None:
        self.store.audit.append(
            EventType.QUEUE_REFUSED, item.source_root, Outcome.REFUSED,
            {"item": item.id, "action": action, "reason": reason},
        )
        raise ReviewError(f"Cannot {action} {item.id[:8]}: {reason}")

    def _close(self, item: QueueItem, status: str, event: str,
               record_id: Optional[str] = None,
               commitment_id: Optional[str] = None,
               fact_id: Optional[str] = None) -> QueueItem:
        items = self.store.queue_items()
        for stored in items:
            if stored.id == item.id:
                stored.status = status
                stored.decided_at = now_iso()
                stored.context_record_id = record_id
                stored.commitment_id = commitment_id
                stored.fact_id = fact_id
                item = stored
        self.store.save_queue_items(items)
        self.store.audit.append(
            event, item.source_root, Outcome.SUCCESS,
            {"item": item.id, "path": item.path, "change": item.change,
             "kind": item.kind, "context_record_id": record_id,
             "commitment_id": commitment_id, "fact_id": fact_id},
        )
        return item
