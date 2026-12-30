"""Indexer for one approved source: scan, compare, and (optionally) queue.

``scan_source`` lists the files of one approved, enabled source. For each
file that survives the exclusion tiers it reads the bytes locally to compute
a SHA-256 hash and to run the secrets scanner. Contents are never stored or
transmitted: only path, size, modification time and hash are kept. Files the
scanner flags, files too large to scan and unreadable files are *withheld*,
unless the owner has recorded an exception for that exact path and hash.

``compare`` diffs a scan against the source's last committed snapshot.

``run_index`` ties the two together. By default it is a dry run (preview):
nothing is queued and the snapshot is not updated. With ``commit=True``,
added, modified and removed files enter the review queue as pending items.
Nothing becomes memory until the owner approves a queue item.

Symbolic links are skipped, so an approved folder cannot lead outside itself.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from .audit import EventType, Outcome
from .errors import SecretaryModeOff, SecretsDetected, SourceNotApproved
from .models import Change, QueueItem, Source, new_id, now_iso
from .permissions import SourcePolicy
from .review import ReviewQueue
from .safety import SecretsScanner, exclusion_reason, require_clean_content
from .secret_scan import MAX_SCAN_BYTES, RegexSecretsScanner

FileMeta = Dict[str, object]

REASONS = {
    Change.ADDED: "new file in approved source",
    Change.MODIFIED: "file content changed since last committed index",
    Change.REMOVED: "file no longer present (or now excluded)",
}


@dataclass
class Scan:
    source: Source
    run_id: str
    scanned_at: str
    files: Dict[str, FileMeta] = field(default_factory=dict)
    # path -> {"reason": str, "rules": [...], "sha256": str (when readable)}
    withheld: Dict[str, Dict[str, object]] = field(default_factory=dict)
    excluded: int = 0
    # relative path -> reason; directories end with "/" and are never entered
    excluded_paths: Dict[str, str] = field(default_factory=dict)


@dataclass
class FileChange:
    path: str
    kind: str
    before: Optional[FileMeta]
    after: Optional[FileMeta]


@dataclass
class IndexReport:
    scan: Scan
    changes: List[FileChange]
    unchanged: List[str]
    dry_run: bool
    first_run: bool
    queued: List[QueueItem] = field(default_factory=list)


def scan_source(
    policy: SourcePolicy, source_id: str, scanner: Optional[SecretsScanner] = None
) -> Scan:
    # Gate 1: secretary mode, checked before any filesystem access.
    if not policy.secretary_mode:
        policy.refuse_read(source_id, "secretary mode off")
        raise SecretaryModeOff("Secretary mode is off; source reads are disabled")

    # Gate 2: the source must be approved and enabled.
    source = policy.get(source_id)
    if not source.enabled:
        policy.refuse_read(source.path, "source disabled")
        raise SourceNotApproved(f"Source {source.path} is disabled")

    scanner = scanner or RegexSecretsScanner()
    scan = Scan(source=source, run_id=new_id(), scanned_at=now_iso())

    for dirpath, dirnames, filenames in os.walk(source.path, followlinks=False):
        rel_dir = os.path.relpath(dirpath, source.path)
        rel_dir = "" if rel_dir == "." else rel_dir

        # Prune excluded directories and links so they are never entered.
        kept = []
        for name in dirnames:
            rel = os.path.join(rel_dir, name)
            why = exclusion_reason(rel, source.exclusions, source.allow) or (
                "symbolic link" if os.path.islink(os.path.join(dirpath, name)) else None)
            if why:
                scan.excluded += 1
                scan.excluded_paths[rel + "/"] = why
            else:
                kept.append(name)
        dirnames[:] = sorted(kept)

        for name in sorted(filenames):
            rel = os.path.join(rel_dir, name)
            full = os.path.join(dirpath, name)
            why = exclusion_reason(rel, source.exclusions, source.allow) or (
                "symbolic link" if os.path.islink(full) else None)
            if why:
                scan.excluded += 1
                scan.excluded_paths[rel] = why
                continue
            # Gate 3: every individual file passes the policy check.
            policy.check_read(full)
            meta, withheld = inspect_file(full, rel, scanner)
            if withheld is None:
                scan.files[rel] = meta
                continue
            exception = policy.store.exception_for(source.id, rel)
            if exception and withheld.get("rules") and exception.sha256 == withheld.get("sha256"):
                meta["secrets_exception"] = exception.id
                scan.files[rel] = meta
            else:
                if exception and withheld.get("rules"):
                    withheld["reason"] += (
                        "; the owner exception covers a different version of this "
                        "file, so it must be re-approved"
                    )
                scan.withheld[rel] = withheld
    return scan


def inspect_file(
    full: str, rel: str, scanner: SecretsScanner
) -> Tuple[FileMeta, Optional[Dict[str, object]]]:
    """Hash and scan one file locally. The caller must have passed check_read.

    Returns (metadata, None) for a clean file, or (metadata, withheld info).
    The content is discarded before returning; it is never stored.
    """
    try:
        stat = os.stat(full, follow_symlinks=False)
        if stat.st_size > MAX_SCAN_BYTES:
            return {}, {"reason": "too large to scan", "rules": []}
        with open(full, "rb") as handle:
            content = handle.read(MAX_SCAN_BYTES + 1)
    except OSError:
        return {}, {"reason": "unreadable", "rules": []}
    meta: FileMeta = {
        "size_bytes": stat.st_size,
        "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
        "sha256": hashlib.sha256(content).hexdigest(),
    }
    try:
        require_clean_content(rel, content, scanner)
    except SecretsDetected as exc:
        return meta, {"reason": "likely secret: " + ", ".join(exc.rules),
                      "rules": list(exc.rules), "sha256": meta["sha256"]}
    finally:
        del content
    return meta, None


def compare(
    previous: Optional[Dict[str, FileMeta]],
    current: Dict[str, FileMeta],
    withheld: Dict[str, object],
) -> Tuple[List[FileChange], List[str]]:
    """Diff two runs. Files now withheld are neither "removed" nor queued."""
    previous = previous or {}
    changes: List[FileChange] = []
    unchanged: List[str] = []
    for path in sorted(current):
        before, after = previous.get(path), current[path]
        if before is None:
            changes.append(FileChange(path, Change.ADDED, None, after))
        elif before.get("sha256") != after.get("sha256"):
            changes.append(FileChange(path, Change.MODIFIED, before, after))
        else:
            unchanged.append(path)
    for path in sorted(set(previous) - set(current) - set(withheld)):
        changes.append(FileChange(path, Change.REMOVED, previous[path], None))
    return changes, unchanged


def run_index(
    policy: SourcePolicy,
    source_id: str,
    commit: bool = False,
    scanner: Optional[SecretsScanner] = None,
) -> IndexReport:
    store = policy.store
    scan = scan_source(policy, source_id, scanner)
    if commit:
        # Compare, queue and save the snapshot as one locked step, so two
        # concurrent commits cannot both queue the same change.
        with store.lock:
            report = _compare(store, scan, commit=True)
            report.queued = ReviewQueue(policy).add(
                [_queue_item(scan, c) for c in report.changes]
            )
            store.save_snapshot(scan.source.id, scan.run_id, scan.scanned_at,
                                scan.files, scan.withheld)
    else:
        report = _compare(store, scan, commit=False)
    _audit_run(store, report)
    return report


def _compare(store, scan: Scan, commit: bool) -> IndexReport:
    snapshot = store.snapshot(scan.source.id)
    changes, unchanged = compare(
        snapshot["files"] if snapshot else None, scan.files, scan.withheld
    )
    return IndexReport(scan, changes, unchanged, dry_run=not commit,
                       first_run=snapshot is None)


def _queue_item(scan: Scan, c: FileChange) -> QueueItem:
    return QueueItem(
        source_id=scan.source.id,
        source_root=scan.source.path,
        path=c.path,
        change=c.kind,
        reason=REASONS[c.kind],
        scanned_at=scan.scanned_at,
        run_id=scan.run_id,
        data=dict(c.after or c.before or {}),
        previous=dict(c.before) if c.before and c.after else None,
    )


def _audit_run(store, report: IndexReport) -> None:
    scan, changes, commit = report.scan, report.changes, not report.dry_run
    counts = {k: sum(1 for c in changes if c.kind == k)
              for k in (Change.ADDED, Change.MODIFIED, Change.REMOVED)}
    store.audit.append(
        EventType.INDEX_RUN if commit else EventType.INDEX_PREVIEW,
        scan.source.path,
        Outcome.SUCCESS,
        {
            "source_id": scan.source.id,
            "run_id": scan.run_id,
            "dry_run": not commit,
            "indexed": len(scan.files),
            "excluded": scan.excluded,
            "withheld": {p: w["reason"] for p, w in scan.withheld.items()},
            "exceptions_applied": sorted(
                p for p, m in scan.files.items() if "secrets_exception" in m),
            "unchanged": len(report.unchanged),
            **counts,
            "queued": len(report.queued),
        },
    )
