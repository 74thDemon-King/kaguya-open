"""Core data models.

Every model is a plain dataclass that round-trips through a JSON-compatible
dict, so the on-disk format stays inspectable and easy to migrate.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


def now_iso() -> str:
    """Current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def new_id() -> str:
    return uuid.uuid4().hex


class ReviewStatus:
    """Review state of anything that may become enduring memory."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class Origin:
    """Whether a record was directly observed or inferred (safety invariant 6)."""

    OBSERVED = "observed"
    INFERRED = "inferred"
    # Matched by a deterministic extraction rule: the text was observed, but
    # treating it as a commitment is the rule's interpretation.
    RULE_DETECTED = "rule_detected"


class _Model:
    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]):
        return cls(**data)


@dataclass
class Source(_Model):
    """An owner-approved local folder.

    A Source exists only because the owner approved it. ``enabled`` lets the
    owner pause a source without forgetting its configuration. ``allow``
    lifts default (never locked) exclusions for this source only.
    """

    path: str
    exclusions: List[str] = field(default_factory=list)
    allow: List[str] = field(default_factory=list)
    enabled: bool = True
    label: str = ""
    id: str = field(default_factory=new_id)
    approved_at: str = field(default_factory=now_iso)


@dataclass
class Project(_Model):
    """A named body of work linked to one or more sources."""

    name: str
    source_ids: List[str] = field(default_factory=list)
    id: str = field(default_factory=new_id)
    created_at: str = field(default_factory=now_iso)
    stage: Optional[str] = None  # set by the owner, never inferred
    updated_at: Optional[str] = None


@dataclass
class _Reviewable(_Model):
    """Mixin for records that need owner approval before persistence."""

    def approve(self) -> None:
        """Record the owner's explicit approval. Call only on an owner action."""
        self.status = ReviewStatus.APPROVED
        self.approved_at = now_iso()

    def reject(self) -> None:
        self.status = ReviewStatus.REJECTED
        self.approved_at = None

    @property
    def is_approved(self) -> bool:
        return self.status == ReviewStatus.APPROVED and bool(self.approved_at)


@dataclass
class ContextRecord(_Reviewable):
    """An observed item with provenance.

    A context record describes file metadata (size, modification time and
    content hash); file contents are never stored. ``source_root``,
    ``run_id``, ``review_item_id`` and ``change`` record where and how the
    item was observed.
    """

    source_id: str
    path: str  # relative to the source root
    kind: str = "file_metadata"
    data: Dict[str, Any] = field(default_factory=dict)
    origin: str = Origin.OBSERVED
    project_id: Optional[str] = None
    status: str = ReviewStatus.PENDING
    approved_at: Optional[str] = None
    id: str = field(default_factory=new_id)
    observed_at: str = field(default_factory=now_iso)
    source_root: str = ""
    run_id: Optional[str] = None
    review_item_id: Optional[str] = None
    change: Optional[str] = None


class CommitmentState:
    """Lifecycle of a commitment (see docs/COMMITMENTS.md).

    PROPOSED and REJECTED describe a candidate in the review queue; a
    Commitment record exists only from OPEN onwards. DELETED records are
    content-free tombstones.
    """

    PROPOSED = "proposed"
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    DEFERRED = "deferred"
    COMPLETED = "completed"
    REJECTED = "rejected"
    DELETED = "deleted"

    ACTIVE = (OPEN, IN_PROGRESS)
    LIVE = (OPEN, IN_PROGRESS, DEFERRED)
    STORED = (OPEN, IN_PROGRESS, DEFERRED, COMPLETED, DELETED)


@dataclass
class Commitment(_Reviewable):
    """A proposed or approved obligation with a next action.

    ``owner`` is None unless ownership was explicit; an unassigned task is
    never assumed to belong to the owner. The provenance fields record where
    a rule-detected commitment came from.
    """

    title: str
    next_action: str = ""
    source_id: Optional[str] = None
    source_path: Optional[str] = None
    due: Optional[str] = None
    origin: str = Origin.OBSERVED
    project_id: Optional[str] = None
    status: str = ReviewStatus.PENDING
    approved_at: Optional[str] = None
    id: str = field(default_factory=new_id)
    created_at: str = field(default_factory=now_iso)
    owner: Optional[str] = None
    source_root: str = ""
    source_hash: Optional[str] = None
    line: Optional[int] = None
    source_text: Optional[str] = None
    rule: Optional[str] = None
    fingerprint: Optional[str] = None
    review_item_id: Optional[str] = None
    root_key: Optional[str] = None  # identity without the source id; kept by a tombstone
    # lifecycle (owner-controlled; see commitments.py)
    state: str = CommitmentState.OPEN
    updated_at: Optional[str] = None
    history: List[Dict[str, Any]] = field(default_factory=list)  # prior values
    deferred_reason: Optional[str] = None
    defer_until: Optional[str] = None
    waiting_on: Optional[str] = None
    depends_on: List[str] = field(default_factory=list)
    importance: Optional[str] = None  # set only by the owner: high | normal | low
    importance_reason: Optional[str] = None
    priority_override: Optional[str] = None  # critical | high | normal | low
    override_reason: Optional[str] = None
    completed_at: Optional[str] = None
    completion_note: Optional[str] = None
    deleted_at: Optional[str] = None


class FactCategory:
    """The only kinds of project fact Kaguya may propose (see docs/FACTS.md)."""

    STATUS = "status"
    DECISION = "decision"
    BLOCKER = "blocker"
    MILESTONE = "milestone"
    PLAN = "plan"
    GOAL = "goal"

    ALL = (STATUS, DECISION, BLOCKER, MILESTONE, PLAN, GOAL)


class FactState:
    """Lifecycle of an approved fact. Proposed and rejected facts live only in the queue."""

    ACTIVE = "active"    # approved and current
    RETIRED = "retired"  # the owner marked it no longer current; kept as history
    DELETED = "deleted"  # a content-free tombstone

    STORED = (ACTIVE, RETIRED, DELETED)


FACT_SCHEMA_VERSION = 1


@dataclass
class ProjectFact(_Reviewable):
    """A short factual line from approved Markdown, stored only after owner approval.

    ``excerpt`` is the exact source line, never rewritten or summarised;
    ``text`` is the same line with its list marker and label removed, for
    display. The provenance fields (source, path, line, excerpt, rule, hash,
    fingerprint, review item) are never edited after approval. ``project_id``
    is set at approval only when exactly one project's approved source mapping
    contains the source; otherwise the fact is source-level context.
    """

    category: str
    excerpt: str
    text: str
    source_id: str
    source_path: str
    line: int
    rule: str
    confidence: float
    source_hash: str
    project_id: Optional[str] = None
    source_root: str = ""
    fingerprint: Optional[str] = None
    review_item_id: Optional[str] = None
    origin: str = Origin.RULE_DETECTED
    status: str = ReviewStatus.PENDING
    approved_at: Optional[str] = None
    state: str = FactState.ACTIVE
    root_key: Optional[str] = None  # identity without the source id; kept by a tombstone
    id: str = field(default_factory=new_id)
    created_at: str = field(default_factory=now_iso)
    updated_at: Optional[str] = None
    retired_reason: Optional[str] = None
    deleted_at: Optional[str] = None
    history: List[Dict[str, Any]] = field(default_factory=list)
    schema_version: int = FACT_SCHEMA_VERSION


@dataclass
class AuditEvent(_Model):
    """One entry in the append-only audit log.

    ``source`` names what the event concerns: a source path, or ``"system"``.
    ``prev_hash`` and ``hash`` chain the events so tampering is detectable.
    """

    event_type: str
    source: str
    outcome: str
    details: Dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=now_iso)
    id: str = field(default_factory=new_id)
    prev_hash: str = ""
    hash: str = ""


class QueueStatus:
    PENDING = "pending"
    DEFERRED = "deferred"
    APPROVED = "approved"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"  # a later index run produced a newer item for the path
    WITHDRAWN = "withdrawn"  # the source was revoked before a decision

    OPEN = (PENDING, DEFERRED)


class Change:
    ADDED = "added"
    MODIFIED = "modified"
    REMOVED = "removed"
    UNCHANGED = "unchanged"


@dataclass
class ItemKind:
    FILE = "file"  # an indexing result; approval creates a ContextRecord
    CANDIDATE = "candidate"  # a rule-detected candidate; approval creates a Commitment
    CLOSURE = "closure"  # a proposed closure; approval completes a Commitment
    FACT = "fact"  # a rule-detected project fact; approval creates a ProjectFact


@dataclass
class QueueItem(_Model):
    """An item awaiting the owner's decision.

    A queue item is not memory. A ``file`` item becomes a ContextRecord, and
    a ``candidate`` item becomes a Commitment, only when the owner approves it.
    """

    source_id: str
    source_root: str
    path: str  # relative to the source root
    change: str
    reason: str
    scanned_at: str
    run_id: str
    data: Dict[str, Any] = field(default_factory=dict)  # metadata after the change
    previous: Optional[Dict[str, Any]] = None  # metadata before the change
    status: str = QueueStatus.PENDING
    decided_at: Optional[str] = None
    context_record_id: Optional[str] = None
    id: str = field(default_factory=new_id)
    created_at: str = field(default_factory=now_iso)
    kind: str = ItemKind.FILE
    commitment_id: Optional[str] = None
    fact_id: Optional[str] = None  # set when an approved fact item was stored


@dataclass
class SecretException(_Model):
    """An owner's recorded decision to index one file the scanner flagged.

    Bound to one source, one relative path and one exact SHA-256. If the
    file's content changes, the exception no longer applies and the file is
    withheld again until the owner re-approves it.
    """

    source_id: str
    path: str  # relative to the source root
    sha256: str
    rules: List[str]
    reason: str
    id: str = field(default_factory=new_id)
    granted_at: str = field(default_factory=now_iso)
