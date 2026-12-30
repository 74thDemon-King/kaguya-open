"""Append-only audit log stored as JSON Lines.

Each event carries the hash of the previous event, so editing, deleting or
reordering an earlier line is detected by ``verify()``. The class offers no
way to change or remove an event: the file is only ever opened in append
mode for writing.

Known limitation: the chain cannot detect deletion of the newest events,
because nothing outside the file records where the chain should end.
``verify()`` returns the head hash so the owner can note it elsewhere and
compare later.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .errors import AuditIntegrityError
from .locking import FileLock
from .models import AuditEvent

GENESIS_HASH = "0" * 64


class EventType:
    SOURCE_APPROVED = "source.approved"
    SOURCE_ENABLED = "source.enabled"
    SOURCE_DISABLED = "source.disabled"
    SOURCE_REVOKED = "source.revoked"
    SOURCE_EXCLUSIONS_CHANGED = "source.exclusions_changed"
    SOURCE_ALLOW_CHANGED = "source.allow_changed"
    SOURCE_REFUSED = "source.refused"
    SECRETARY_MODE_ON = "secretary_mode.on"
    SECRETARY_MODE_OFF = "secretary_mode.off"
    INDEX_RUN = "index.run"
    INDEX_PREVIEW = "index.preview"
    QUEUE_ADDED = "queue.added"
    QUEUE_APPROVED = "queue.approved"
    QUEUE_REJECTED = "queue.rejected"
    QUEUE_DEFERRED = "queue.deferred"
    QUEUE_WITHDRAWN = "queue.withdrawn"
    QUEUE_REFUSED = "queue.refused"
    READ_REFUSED = "read.refused"
    RECORD_PERSISTED = "record.persisted"
    RECORD_REFUSED = "record.refused"
    SYSTEM_INITIALIZED = "system.initialized"
    RECORD_DELETED = "record.deleted"
    QUEUE_PURGED = "queue.purged"
    EXCEPTION_GRANTED = "exception.granted"
    EXCEPTION_REVOKED = "exception.revoked"
    EXCEPTION_REFUSED = "exception.refused"
    EXTRACT_PREVIEW = "extract.preview"
    EXTRACT_RUN = "extract.run"
    COMMITMENT_CHANGED = "commitment.changed"  # details.action names the change
    COMMITMENT_DELETED = "commitment.deleted"
    COMMITMENT_REFUSED = "commitment.refused"
    FACT_PREVIEW = "fact.preview"
    FACT_RUN = "fact.run"
    FACT_CHANGED = "fact.changed"  # details.action names the change (retire, restore)
    FACT_DELETED = "fact.deleted"
    FACT_REFUSED = "fact.refused"
    FACT_SUPPRESSED = "fact.suppressed"  # a rejected fact candidate, remembered past queue purges
    CANDIDATE_SUPPRESSED = "candidate.suppressed"  # the same, for a commitment candidate
    CLOSURES_PREVIEW = "closures.preview"
    CLOSURES_RUN = "closures.run"
    PROJECT_CREATED = "project.created"
    PROJECT_CHANGED = "project.changed"
    # Milestone 9: the initiative layer. Details carry ids, types and states only: no
    # titles, messages or source text.
    INITIATIVE_CHANGED = "initiative.changed"  # details.to_state names the transition
    INITIATIVE_REFUSED = "initiative.refused"
    SECRETARY_DELIVERED = "secretary.delivered"
    SETTINGS_CHANGED = "settings.changed"
    SETTINGS_REFUSED = "settings.refused"
    # Milestone 10: the action dispatcher. Details carry ids, types, tiers, target ids
    # and, for applications, the application identifier only.
    ACTION_ATTEMPTED = "action.attempted"
    ACTION_CONFIRMED = "action.confirmed"
    ACTION_COMPLETED = "action.completed"
    ACTION_CANCELLED = "action.cancelled"
    ACTION_REFUSED = "action.refused"
    ACTION_FAILED = "action.failed"
    # Milestone 15: voice. Only when an interface passes an audit log to the session, one
    # event per utterance: correlation id, a fixed reason word and the states visited.
    # Never audio, transcripts, prompts, answers or source text.
    VOICE_UTTERANCE = "voice.utterance"


class Outcome:
    SUCCESS = "success"
    REFUSED = "refused"
    FAILURE = "failure"


def _event_hash(event: AuditEvent) -> str:
    body = event.to_dict()
    body.pop("hash", None)
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class AuditLog:
    def __init__(self, path: Path, lock: Optional[FileLock] = None):
        """``lock`` must be the data directory's shared lock (see Store)."""
        self.path = Path(path)
        self._lock = lock or FileLock(self.path.with_name(".lock"))

    def append(
        self,
        event_type: str,
        source: str,
        outcome: str,
        details: Optional[Dict[str, Any]] = None,
    ) -> AuditEvent:
        with self._lock:
            return self._append(event_type, source, outcome, details)

    def _append(self, event_type, source, outcome, details) -> AuditEvent:
        events = self._read_all()
        prev = events[-1].hash if events else GENESIS_HASH
        event = AuditEvent(
            event_type=event_type,
            source=source,
            outcome=outcome,
            details=dict(details or {}),
            prev_hash=prev,
        )
        event.hash = _event_hash(event)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        line = json.dumps(event.to_dict(), sort_keys=True) + "\n"
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
        return event

    def read_all(self) -> List[AuditEvent]:
        if not self.path.exists():
            return []
        with self._lock:  # never read a half-written line
            return self._read_all()

    def _read_all(self) -> List[AuditEvent]:
        if not self.path.exists():
            return []
        events = []
        with open(self.path, "r", encoding="utf-8") as handle:
            for number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                try:
                    events.append(AuditEvent.from_dict(json.loads(line)))
                except (ValueError, TypeError) as exc:
                    raise AuditIntegrityError(
                        f"Audit log line {number} is unreadable"
                    ) from exc
        return events

    def tail(self, count: int) -> List[AuditEvent]:
        return self.read_all()[-count:] if count > 0 else []

    def verify(self) -> Tuple[int, str]:
        """Check the hash chain. Returns (events verified, head hash)."""
        prev = GENESIS_HASH
        events = self.read_all()
        for index, event in enumerate(events):
            if event.prev_hash != prev:
                raise AuditIntegrityError(f"Chain broken at event {index}")
            if _event_hash(event) != event.hash:
                raise AuditIntegrityError(f"Event {index} was modified")
            prev = event.hash
        return len(events), prev
