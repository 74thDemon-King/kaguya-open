"""Local JSON persistence.

Layout of a data directory::

    .lock                  inter-process lock (see locking.py)
    config.json            secretary mode + approved sources
    projects.json          projects
    review_queue.json      indexing results awaiting a decision (not memory)
    snapshots.json         last committed index state per source (metadata and hashes)
    exceptions.json        owner exceptions for scanner-flagged files
    context_records.json   approved context records (memory)
    commitments.json       approved commitments
    facts.json             approved project facts (exact excerpts, stored only on approval)
    suppressions.json      rejections kept past queue purges (no excerpts)
    initiatives.json       lifecycle of secretary initiatives (ids, types, states; no text)
    settings.json          delivery settings, permission tiers, model assistance and the application
                           allowlist, changed only by confirmed owner actions
    actions.json           action ledger: ids, types, targets and states (no text)
    audit.jsonl            append-only audit log

Every JSON file carries ``schema_version`` so a later migration (for example
to SQLite) can read it unambiguously. Writes go to a temporary file first and
are then atomically renamed into place, while holding the data-directory
lock. Callers that read, change and write back must hold ``store.lock`` for
the whole sequence. The directory is created owner-only.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from .audit import AuditLog, EventType, Outcome
from .errors import ApprovalRequired, ConfirmationRequired, RecordNotFound
from .locking import FileLock
from .models import (
    Commitment,
    ContextRecord,
    FactState,
    Project,
    ProjectFact,
    QueueItem,
    SecretException,
    Source,
    now_iso,
)

SCHEMA_VERSION = 1
# Fields that tie a fact to its exact origin. Required to store it; never editable.
FACT_PROVENANCE = ("source_id", "source_path", "line", "excerpt", "rule", "source_hash",
                   "category")


def locked(method):
    """Run a method of an object with a ``store`` attribute under the data lock."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self.store.lock:
            return method(self, *args, **kwargs)

    return wrapper


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _read_json(path: Path, default: Dict[str, Any]) -> Dict[str, Any]:
    if not path.exists():
        return default
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def record_fingerprint(record: Dict[str, Any]) -> str:
    """SHA-256 of a record's canonical JSON: proves what was deleted without keeping it."""
    canonical = json.dumps(record, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class Store:
    def __init__(self, data_dir: Path, lock_timeout: Optional[float] = None):
        self.data_dir = Path(data_dir)
        self.lock = FileLock(self.data_dir / ".lock")
        if lock_timeout is not None:
            self.lock.timeout = lock_timeout
        self.audit = AuditLog(self.data_dir / "audit.jsonl", self.lock)

    @property
    def store(self) -> "Store":  # lets @locked decorate Store methods too
        return self

    # --- configuration ----------------------------------------------------

    @property
    def _config_path(self) -> Path:
        return self.data_dir / "config.json"

    def load_config(self) -> Dict[str, Any]:
        """Default configuration: secretary mode off, zero approved sources."""
        config = _read_json(
            self._config_path,
            {"schema_version": SCHEMA_VERSION, "secretary_mode": False, "sources": []},
        )
        config["sources"] = [Source.from_dict(s) for s in config.get("sources", [])]
        return config

    @locked
    def save_config(self, secretary_mode: bool, sources: List[Source]) -> None:
        _write_json(
            self._config_path,
            {
                "schema_version": SCHEMA_VERSION,
                "secretary_mode": bool(secretary_mode),
                "sources": [s.to_dict() for s in sources],
            },
        )

    # --- record collections ----------------------------------------------

    def _load(self, name: str) -> List[Dict[str, Any]]:
        data = _read_json(
            self.data_dir / f"{name}.json",
            {"schema_version": SCHEMA_VERSION, "records": []},
        )
        return data["records"]

    @locked
    def _save(self, name: str, records: List[Dict[str, Any]]) -> None:
        _write_json(
            self.data_dir / f"{name}.json",
            {"schema_version": SCHEMA_VERSION, "records": records},
        )

    @locked
    def _upsert(self, name: str, record: Dict[str, Any]) -> None:
        records = [r for r in self._load(name) if r["id"] != record["id"]]
        records.append(record)
        self._save(name, records)

    def projects(self) -> List[Project]:
        return [Project.from_dict(r) for r in self._load("projects")]

    def save_project(self, project: Project) -> None:
        self._upsert("projects", project.to_dict())

    def context_records(self) -> List[ContextRecord]:
        return [ContextRecord.from_dict(r) for r in self._load("context_records")]

    def commitments(self) -> List[Commitment]:
        return [Commitment.from_dict(r) for r in self._load("commitments")]

    def facts(self) -> List[ProjectFact]:
        return [ProjectFact.from_dict(r) for r in self._load("facts")]

    # --- rejection suppressions (kept when queue items are purged) ----------

    def suppressions(self) -> List[Dict[str, Any]]:
        return list(self._load("suppressions"))

    @locked
    def add_suppression(self, record: Dict[str, Any]) -> None:
        """Append one suppression record. Records are never edited or removed here."""
        records = self._load("suppressions")
        if any(r["id"] == record["id"] for r in records):
            self._refuse("suppression", record["id"], "a suppression with this id exists")
        records.append(record)
        self._save("suppressions", records)

    # --- initiative lifecycle and delivery settings (Milestone 9) ---------

    def initiative_records(self) -> List[Dict[str, Any]]:
        return list(self._load("initiatives"))

    @locked
    def save_initiative_records(self, records: List[Dict[str, Any]]) -> None:
        self._save("initiatives", records)

    SETTINGS_SECTIONS = ("delivery", "state", "permissions", "applications", "screen", "model",
                         "voice")

    def settings(self) -> Dict[str, Any]:
        """The stored settings document, one entry per section (empty when unset):
        ``delivery`` and ``state`` (Milestone 9), ``permissions`` and ``applications``
        (Milestone 10), ``screen`` (Milestone 11: whether screen access is on and which
        display; never an image, a path or text), ``model`` (whether optional model
        assistance is on, the provider's name, the timeout, the model file's
        plain name and the context size; never a prompt or output), ``voice`` (Milestone
        21: whether voice is on, the provider names, the Vosk model folder's plain name and a
        voice identifier; never audio, a transcript or speech)."""
        data = _read_json(self.data_dir / "settings.json", {"schema_version": SCHEMA_VERSION})
        out: Dict[str, Any] = {k: dict(data.get(k) or {}) for k in ("delivery", "state",
                                                                    "permissions", "screen",
                                                                    "model")}
        voice = data.get("voice")      # a malformed voice section reads as voice off
        out["voice"] = dict(voice) if isinstance(voice, dict) else {}
        out["applications"] = list(data.get("applications") or [])
        return out

    @locked
    def save_settings(self, delivery: Optional[Dict[str, Any]] = None,
                      state: Optional[Dict[str, Any]] = None, **sections: Any) -> None:
        """Replace the named sections; every other section is kept as it is."""
        doc = self.settings()
        if delivery is not None:
            doc["delivery"] = delivery
        if state is not None:
            doc["state"] = state
        for name, value in sections.items():
            if name not in self.SETTINGS_SECTIONS:
                raise ValueError(f"unknown settings section {name!r}")
            doc[name] = value
        _write_json(self.data_dir / "settings.json", {"schema_version": SCHEMA_VERSION, **doc})

    # --- action ledger (Milestone 10): ids, types, targets and states only ---

    def action_records(self) -> List[Dict[str, Any]]:
        return list(self._load("actions"))

    @locked
    def save_action_record(self, record: Dict[str, Any]) -> None:
        self._upsert("actions", record)

    # --- review queue (pending results, not memory) -----------------------

    def queue_items(self) -> List[QueueItem]:
        return [QueueItem.from_dict(r) for r in self._load("review_queue")]

    def save_queue_items(self, items: List[QueueItem]) -> None:
        self._save("review_queue", [i.to_dict() for i in items])

    # --- index snapshots ---------------------------------------------------

    def snapshot(self, source_id: str) -> Optional[Dict[str, Any]]:
        for record in self._load("snapshots"):
            if record["id"] == source_id:
                return record
        return None

    def save_snapshot(self, source_id: str, run_id: str, scanned_at: str,
                      files: Dict[str, Any], withheld: Dict[str, Any]) -> None:
        self._upsert("snapshots", {
            "id": source_id, "run_id": run_id, "scanned_at": scanned_at,
            "files": files, "withheld": withheld,
        })

    @locked
    def delete_snapshot(self, source_id: str) -> None:
        records = self._load("snapshots")
        kept = [r for r in records if r["id"] != source_id]
        if len(kept) != len(records):
            self._save("snapshots", kept)

    # --- owner exceptions ----------------------------------------------------

    def exceptions(self) -> List[SecretException]:
        return [SecretException.from_dict(r) for r in self._load("exceptions")]

    def exception_for(self, source_id: str, path: str) -> Optional[SecretException]:
        for exc in self.exceptions():
            if exc.source_id == source_id and exc.path == path:
                return exc
        return None

    def save_exceptions(self, exceptions: List[SecretException]) -> None:
        self._save("exceptions", [e.to_dict() for e in exceptions])

    # --- approval-gated writes -------------------------------------------

    @locked
    def save_context_record(self, record: ContextRecord) -> None:
        """Persist a context record as memory. Requires approval and provenance."""
        if not record.is_approved:
            self._refuse("context_record", record.id, "not approved")
        if not (record.source_id and record.path):
            self._refuse("context_record", record.id, "no provenance")
        self._upsert("context_records", record.to_dict())
        self._persisted("context_record", record.id)

    @locked
    def save_commitment(self, commitment: Commitment) -> None:
        """Persist a commitment. Requires approval, a source and a next action."""
        if not commitment.is_approved:
            self._refuse("commitment", commitment.id, "not approved")
        if not (commitment.source_id or commitment.source_path):
            self._refuse("commitment", commitment.id, "no source")
        if not commitment.next_action.strip():
            self._refuse("commitment", commitment.id, "no next action")
        if any(c["id"] == commitment.id for c in self._load("commitments")):
            self._refuse("commitment", commitment.id,
                         "a commitment with this id exists; it is never overwritten automatically")
        self._upsert("commitments", commitment.to_dict())
        self._persisted("commitment", commitment.id)

    @locked
    def replace_commitment(self, commitment: Commitment) -> None:
        """Replace an existing commitment after an explicit owner action.

        Only the lifecycle module calls this. Creation goes through
        ``save_commitment``, which never overwrites.
        """
        records = self._load("commitments")
        if not any(r["id"] == commitment.id for r in records):
            self._refuse("commitment", commitment.id, "no such commitment to update")
        if not commitment.is_approved:
            self._refuse("commitment", commitment.id, "not approved")
        if commitment.state != "deleted":
            if not (commitment.source_id or commitment.source_path):
                self._refuse("commitment", commitment.id, "no source")
            if not commitment.next_action.strip():
                self._refuse("commitment", commitment.id, "no next action")
        self._save("commitments", [commitment.to_dict() if r["id"] == commitment.id else r
                                   for r in records])

    @locked
    def save_fact(self, fact: ProjectFact) -> None:
        """Persist a project fact. Requires approval, full provenance and an exact excerpt."""
        if not fact.is_approved:
            self._refuse("fact", fact.id, "not approved")
        missing = [name for name in FACT_PROVENANCE if getattr(fact, name) in (None, "")]
        if missing:
            self._refuse("fact", fact.id, "no provenance (" + ", ".join(missing) + ")")
        if fact.state != FactState.ACTIVE:
            self._refuse("fact", fact.id, "a new fact must be active")
        if any(f["id"] == fact.id for f in self._load("facts")):
            self._refuse("fact", fact.id,
                         "a fact with this id exists; it is never overwritten automatically")
        self._upsert("facts", fact.to_dict())
        self._persisted("fact", fact.id)

    @locked
    def replace_fact(self, fact: ProjectFact) -> None:
        """Replace a stored fact after an explicit owner action (retire, restore, delete).

        Only the fact book calls this. Provenance can never change: a live fact
        must keep every provenance field exactly; a tombstone may only drop them.
        """
        records = self._load("facts")
        old = next((r for r in records if r["id"] == fact.id), None)
        if old is None:
            self._refuse("fact", fact.id, "no such fact to update")
        if fact.state != FactState.DELETED:
            changed = [n for n in FACT_PROVENANCE + ("fingerprint", "review_item_id", "root_key")
                       if old.get(n) != getattr(fact, n)]
            if changed:
                self._refuse("fact", fact.id,
                             "provenance cannot be edited (" + ", ".join(changed) + ")")
        self._save("facts", [fact.to_dict() if r["id"] == fact.id else r for r in records])

    # --- deletion ----------------------------------------------------------

    def find_context_record(self, ref: str) -> ContextRecord:
        records = self.context_records()
        matches = [r for r in records if r.id == ref] or [
            r for r in records if len(ref) >= 4 and r.id.startswith(ref)
        ]
        if len(matches) != 1:
            raise RecordNotFound(f"No single memory record matches {ref!r}")
        return matches[0]

    @locked
    def delete_context_record(self, ref: str, confirmed: bool = False) -> Dict[str, Any]:
        """Delete one approved memory record and the queue item it came from.

        Requires ``confirmed=True``. The audit entry keeps the record's id,
        source id and a fingerprint of the deleted record, but not its path
        or metadata.
        """
        record = self.find_context_record(ref)
        if not confirmed:
            self.audit.append(
                EventType.RECORD_REFUSED, "system", Outcome.REFUSED,
                {"kind": "context_record", "id": record.id,
                 "reason": "deletion not confirmed"},
            )
            raise ConfirmationRequired(
                f"Deleting memory record {record.id[:8]} requires explicit confirmation"
            )
        raw = next(r for r in self._load("context_records") if r["id"] == record.id)
        self._save("context_records",
                   [r for r in self._load("context_records") if r["id"] != record.id])
        removed_queue_item = False
        if record.review_item_id:
            items = self._load("review_queue")
            kept = [i for i in items if i["id"] != record.review_item_id]
            removed_queue_item = len(kept) != len(items)
            if removed_queue_item:
                self._save("review_queue", kept)
        tombstone = {
            "kind": "context_record",
            "id": record.id,
            "source_id": record.source_id,
            "review_item_id": record.review_item_id,
            "record_sha256": record_fingerprint(raw),
            "queue_item_removed": removed_queue_item,
            "deleted_at": now_iso(),
        }
        self.audit.append(EventType.RECORD_DELETED, "system", Outcome.SUCCESS, tombstone)
        return tombstone

    # --- helpers -------------------------------------------------------------

    def _refuse(self, kind: str, record_id: str, reason: str) -> None:
        self.audit.append(
            EventType.RECORD_REFUSED,
            "system",
            Outcome.REFUSED,
            {"kind": kind, "id": record_id, "reason": reason},
        )
        raise ApprovalRequired(f"{kind} {record_id} refused: {reason}")

    def _persisted(self, kind: str, record_id: str) -> None:
        self.audit.append(
            EventType.RECORD_PERSISTED,
            "system",
            Outcome.SUCCESS,
            {"kind": kind, "id": record_id},
        )
