"""Source-permission model and the secretary-mode switch.

``SourcePolicy`` is the single authority on whether a path may be read:

1. secretary mode must be on;
2. the path must lie inside an approved, enabled source;
3. the path must not match a locked, default or source-specific exclusion.

Approving a source reads nothing in it. Every configuration change, and
every refusal, is written to the audit log.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from .audit import EventType, Outcome
from .errors import (
    PathExcluded,
    SecretaryModeOff,
    SourceNotApproved,
    UnsafeOverride,
    UnsafeSource,
)
from .models import QueueStatus, Source, now_iso
from .safety import exclusion_reason, locked_reason, validate_allow_patterns
from .store import Store, locked

# Folders that are never approvable as a whole: they are too broad, or hold
# system or application data rather than the owner's work.
_BROAD_FOLDERS = ("/", "/Users", "/Volumes", "/System", "/Library",
                  "/Applications", "/private", "/var", "/etc", "/tmp")


def normalize(path: str) -> str:
    """Absolute, normalized path text. Does not touch the filesystem."""
    return os.path.normpath(os.path.abspath(os.path.expanduser(path)))


def unsafe_root_reason(path: str) -> Optional[str]:
    """Why a normalized folder can never be approved, or None. Text only: no file access."""
    return _unsafe_root_reason(path)


def _unsafe_root_reason(path: str) -> Optional[str]:
    home = normalize("~")
    if path in _BROAD_FOLDERS:
        return "a system or top-level folder"
    if path == home or home.startswith(path.rstrip(os.sep) + os.sep):
        return "the home folder or one of its parents"
    if path == os.path.join(home, "Library") or path.startswith(
        os.path.join(home, "Library") + os.sep
    ):
        return "inside ~/Library (application data)"
    for part in Path(path).parts[1:]:
        if locked_reason(part):
            return f"inside a locked location ({part})"
    return None


class SourcePolicy:
    def __init__(self, store: Store):
        self.store = store

    # --- state ------------------------------------------------------------

    @property
    def secretary_mode(self) -> bool:
        return bool(self.store.load_config()["secretary_mode"])

    def sources(self) -> List[Source]:
        return list(self.store.load_config()["sources"])

    def get(self, source_id: str) -> Source:
        for source in self.sources():
            if source.id == source_id:
                return source
        raise SourceNotApproved(f"No approved source with id {source_id}")

    def find(self, ref: str) -> Source:
        """Find a source by id, unique id prefix (4+ characters) or exact path."""
        sources = self.sources()
        for source in sources:
            if source.id == ref:
                return source
        if os.sep in ref or ref.startswith("~") or ref == ".":
            path = normalize(ref)
            for source in sources:
                if source.path == path:
                    return source
            raise SourceNotApproved(
                f"{path} is not an approved source. "
                f"Approve it first with: kaguya source approve {path}"
            )
        matches = [s for s in sources if len(ref) >= 4 and s.id.startswith(ref)]
        if len(matches) == 1:
            return matches[0]
        raise SourceNotApproved(f"No single approved source matches {ref!r}")

    def _save(self, sources: List[Source], secretary_mode: Optional[bool] = None) -> None:
        mode = self.secretary_mode if secretary_mode is None else secretary_mode
        self.store.save_config(mode, sources)

    # --- owner actions ----------------------------------------------------

    @locked
    def set_secretary_mode(self, on: bool) -> None:
        self._save(self.sources(), secretary_mode=on)
        self.store.audit.append(
            EventType.SECRETARY_MODE_ON if on else EventType.SECRETARY_MODE_OFF,
            "system",
            Outcome.SUCCESS,
        )

    @locked
    def approve_source(
        self,
        path: str,
        exclusions: Sequence[str] = (),
        label: str = "",
        allow: Sequence[str] = (),
    ) -> Source:
        """Explicitly approve one folder. This is the only way a source is created.

        Reads nothing inside the folder; it only checks that the folder exists.
        """
        normalized = normalize(path)
        reason = _unsafe_root_reason(normalized)
        if reason is None and not os.path.isdir(normalized):
            reason = "not an existing folder"
        if reason is None:
            try:
                allow = validate_allow_patterns(allow)
            except UnsafeOverride as exc:
                self._refuse_source(normalized, str(exc))
                raise
        if reason:
            self._refuse_source(normalized, reason)
            raise UnsafeSource(f"Refusing to approve {normalized}: {reason}")

        sources = self.sources()
        for existing in sources:
            if existing.path == normalized:
                return existing
        source = Source(path=normalized, exclusions=list(exclusions),
                        allow=list(allow), label=label)
        sources.append(source)
        self._save(sources)
        self.store.audit.append(
            EventType.SOURCE_APPROVED,
            normalized,
            Outcome.SUCCESS,
            {"source_id": source.id, "exclusions": list(exclusions), "allow": list(allow)},
        )
        return source

    def set_enabled(self, source_id: str, enabled: bool) -> Source:
        return self._update(
            source_id,
            "enabled",
            bool(enabled),
            EventType.SOURCE_ENABLED if enabled else EventType.SOURCE_DISABLED,
        )

    def set_exclusions(self, source_id: str, exclusions: Sequence[str]) -> Source:
        return self._update(
            source_id, "exclusions", list(exclusions), EventType.SOURCE_EXCLUSIONS_CHANGED
        )

    @locked
    def set_allow(self, source_id: str, allow: Sequence[str]) -> Source:
        """Lift default exclusions for one source. Locked ones cannot be lifted."""
        source = self.get(source_id)
        try:
            cleaned = validate_allow_patterns(allow)
        except UnsafeOverride as exc:
            self._refuse_source(source.path, str(exc))
            raise
        return self._update(source_id, "allow", cleaned, EventType.SOURCE_ALLOW_CHANGED)

    @locked
    def revoke_source(self, source_id: str) -> None:
        """Forget a source, its snapshot, its exceptions and undecided queue items."""
        source = self.get(source_id)
        self._save([s for s in self.sources() if s.id != source_id])
        self.store.delete_snapshot(source_id)
        exceptions = self.store.exceptions()
        dropped = [e.id for e in exceptions if e.source_id == source_id]
        if dropped:
            self.store.save_exceptions([e for e in exceptions if e.source_id != source_id])
            self.store.audit.append(
                EventType.EXCEPTION_REVOKED, source.path, Outcome.SUCCESS,
                {"source_id": source_id, "exceptions": dropped, "reason": "source revoked"},
            )
        items = self.store.queue_items()
        withdrawn = 0
        for item in items:
            if item.source_id == source_id and item.status in QueueStatus.OPEN:
                item.status = QueueStatus.WITHDRAWN
                item.decided_at = now_iso()
                withdrawn += 1
        if withdrawn:
            self.store.save_queue_items(items)
            self.store.audit.append(
                EventType.QUEUE_WITHDRAWN, source.path, Outcome.SUCCESS,
                {"source_id": source_id, "items": withdrawn},
            )
        self.store.audit.append(
            EventType.SOURCE_REVOKED, source.path, Outcome.SUCCESS, {"source_id": source_id}
        )

    @locked
    def _update(self, source_id: str, attr: str, value, event_type: str) -> Source:
        sources = self.sources()
        for source in sources:
            if source.id == source_id:
                setattr(source, attr, value)
                self._save(sources)
                self.store.audit.append(
                    event_type, source.path, Outcome.SUCCESS, {"source_id": source_id, attr: value}
                )
                return source
        raise SourceNotApproved(f"No approved source with id {source_id}")

    def _refuse_source(self, path: str, reason: str) -> None:
        self.store.audit.append(
            EventType.SOURCE_REFUSED, path, Outcome.REFUSED, {"reason": reason}
        )

    # --- the read gate ----------------------------------------------------

    def check_read(self, path: str) -> Tuple[Source, str]:
        """Return (source, relative path) if ``path`` may be read; raise otherwise.

        Performs no filesystem access. Refusals are audited.
        """
        normalized = normalize(path)
        if not self.secretary_mode:
            self.refuse_read(normalized, "secretary mode off")
            raise SecretaryModeOff("Secretary mode is off; source reads are disabled")

        source, relative = self._containing_source(normalized)
        if source is None:
            self.refuse_read(normalized, "not in an approved source")
            raise SourceNotApproved(f"{normalized} is not inside an approved source")
        if not source.enabled:
            self.refuse_read(normalized, "source disabled")
            raise SourceNotApproved(f"Source {source.path} is disabled")
        if relative:
            reason = exclusion_reason(relative, source.exclusions, source.allow)
            if reason:
                self.refuse_read(normalized, f"excluded ({reason})")
                raise PathExcluded(f"{normalized} is excluded ({reason})")
        return source, relative

    def locate(self, path: str) -> Tuple[Source, str]:
        """Return (source, relative path) for a path inside an approved source.

        Applies no gates and touches no files; use ``check_read`` before reading.
        """
        source, relative = self._containing_source(normalize(path))
        if source is None:
            raise SourceNotApproved(f"{normalize(path)} is not inside an approved source")
        return source, relative

    def _containing_source(self, normalized: str) -> Tuple[Optional[Source], str]:
        for source in self.sources():
            root = source.path
            if normalized == root:
                return source, ""
            if normalized.startswith(root.rstrip(os.sep) + os.sep):
                return source, os.path.relpath(normalized, root)
        return None, ""

    def refuse_read(self, path: str, reason: str) -> None:
        self.store.audit.append(
            EventType.READ_REFUSED, path, Outcome.REFUSED, {"reason": reason}
        )
