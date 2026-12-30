"""Owner exceptions for files the secrets scanner flagged.

An exception lets one flagged file be indexed. It is granted only by an
explicit owner action and is bound to:

- one approved source;
- one relative path;
- one exact SHA-256 of the file's content.

Granting re-reads the file through every gate (secretary mode, approved and
enabled source, exclusions), confirms the scanner still flags it, and
requires the owner to supply the hash (or a 12+ character prefix) that they
reviewed. If the file has changed since then, the grant is refused. If it
changes later, the indexer withholds it again until the owner re-approves.

Exceptions only lift a scanner finding. They never lift an exclusion, and a
path in a locked credential location is refused outright. Every grant,
refusal and revocation is audited with the owner's reason.
"""

from __future__ import annotations

import os
from pathlib import PurePath
from typing import Optional

from .audit import EventType, Outcome
from .errors import RecordNotFound, UnsafeOverride
from .indexer import inspect_file
from .models import SecretException
from .permissions import SourcePolicy
from .safety import SecretsScanner, locked_reason
from .secret_scan import RegexSecretsScanner
from .store import locked

MIN_HASH_PREFIX = 12


class ExceptionRegistry:
    def __init__(self, policy: SourcePolicy):
        self.policy = policy
        self.store = policy.store

    def list(self):
        return self.store.exceptions()

    @locked
    def grant(
        self,
        path: str,
        sha256: str,
        reason: str,
        scanner: Optional[SecretsScanner] = None,
    ) -> SecretException:
        """Grant an exception for the file at ``path`` (absolute or ~-relative)."""
        source, rel = self.policy.locate(path)
        target = os.path.join(source.path, rel)
        if not rel:
            self._refuse(target, "an exception must name a single file")
        for part in PurePath(rel).parts:
            hit = locked_reason(part)
            if hit:
                self._refuse(target, f"locked credential location ({hit}); "
                                     "exceptions can never cover it")
        if not reason.strip():
            self._refuse(target, "a reason is required")
        wanted = sha256.strip().lower()
        if len(wanted) < MIN_HASH_PREFIX:
            self._refuse(target, f"give at least {MIN_HASH_PREFIX} characters of the "
                                 "SHA-256 shown by the index preview")

        # Every read gate applies; exclusions are never lifted by an exception.
        self.policy.check_read(target)
        scanner = scanner or RegexSecretsScanner()
        meta, withheld = inspect_file(target, rel, scanner)
        if withheld is None:
            self._refuse(target, "the scanner does not flag this file; no exception is needed")
        if not withheld.get("rules"):
            self._refuse(target, f"file is withheld as {withheld['reason']!r}, "
                                 "which an exception cannot lift")
        actual = str(withheld["sha256"])
        if not actual.startswith(wanted):
            self._refuse(target, "the file's content does not match the hash you "
                                 "reviewed; preview it again and re-check")

        exceptions = self.store.exceptions()
        replaced = [e.id for e in exceptions if e.source_id == source.id and e.path == rel]
        record = SecretException(
            source_id=source.id, path=rel, sha256=actual,
            rules=list(withheld["rules"]), reason=reason.strip(),
        )
        kept = [e for e in exceptions if e.id not in replaced]
        self.store.save_exceptions(kept + [record])
        self.store.audit.append(
            EventType.EXCEPTION_GRANTED, target, Outcome.SUCCESS,
            {"exception_id": record.id, "source_id": source.id, "path": rel,
             "sha256": actual, "rules": record.rules, "reason": record.reason,
             "replaced": replaced},
        )
        return record

    @locked
    def revoke(self, ref: str, reason: str = "") -> SecretException:
        exceptions = self.store.exceptions()
        matches = [e for e in exceptions if e.id == ref] or [
            e for e in exceptions if len(ref) >= 4 and e.id.startswith(ref)
        ]
        if len(matches) != 1:
            raise RecordNotFound(f"No single exception matches {ref!r}")
        target = matches[0]
        self.store.save_exceptions([e for e in exceptions if e.id != target.id])
        self.store.audit.append(
            EventType.EXCEPTION_REVOKED, target.path, Outcome.SUCCESS,
            {"exception_id": target.id, "source_id": target.source_id,
             "path": target.path, "reason": reason.strip() or "owner revoked"},
        )
        return target

    def _refuse(self, target: str, why: str) -> None:
        self.store.audit.append(
            EventType.EXCEPTION_REFUSED, target, Outcome.REFUSED, {"reason": why}
        )
        raise UnsafeOverride(f"Exception refused for {target}: {why}")
