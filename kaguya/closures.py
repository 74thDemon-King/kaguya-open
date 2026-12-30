"""Proposed closures: notice when a commitment's source line no longer stands.

For each live, rule-detected commitment of one source, compare its recorded
source line with the **approved memory version** of the same file (the same
read gates as extraction: secretary mode, approved and enabled source,
exclusions, approved hash, secrets scan). Unapproved new versions are never
read: re-index and approve them first.

Signals (each becomes a ``closure`` review item; nothing is closed here):

- ``checked``: the checkbox is now ticked;
- ``line_removed``: no line in the file mentions the task any more;
- ``candidate_changed``: a line still mentions it, but the rules no longer
  produce the same candidate (marker removed, text edited, moved into code);
- ``file_removed``: the owner approved the file's removal.

A commitment is never closed automatically. Approving a closure item
completes the commitment; rejecting it leaves the commitment open, and the
same proposal is not repeated for that file version.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .audit import EventType, Outcome
from .errors import SecretaryModeOff, SourceNotApproved
from .extraction import (
    CHECKBOX,
    approved_markdown,
    extract_candidates,
    fingerprint,
    read_approved,
)
from .models import Commitment, CommitmentState as S, ItemKind, QueueItem, Source, new_id, now_iso
from .permissions import SourcePolicy
from .review import ReviewQueue
from .safety import SecretsScanner
from .secret_scan import RegexSecretsScanner

LABEL = "proposed closure; the commitment stays open until you approve"
REASONS = {
    "checked": "the source checkbox is now ticked",
    "line_removed": "the source line no longer exists",
    "candidate_changed": "the source line changed and no longer matches the original candidate",
    "file_removed": "the source file was removed (removal approved)",
}


@dataclass
class ClosureReport:
    source: Source
    run_id: str
    checked_at: str
    dry_run: bool
    files_read: List[str] = field(default_factory=list)
    still_present: List[Tuple[str, str]] = field(default_factory=list)  # id, where
    skipped: Dict[str, str] = field(default_factory=dict)  # commitment id -> reason
    proposals: List[QueueItem] = field(default_factory=list)
    duplicates: List[Tuple[str, str]] = field(default_factory=list)  # id, why


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _original(c: Commitment):
    found = extract_candidates((c.source_text or "") + "\n")
    return found[0] if found else None


def detect(c: Commitment, source_id: str, text: str) -> Tuple[Optional[str], Optional[int], Optional[str]]:
    """Classify one commitment against current approved text.

    Returns (closure kind or None, evidence line number, evidence text).
    ``None`` kind with a line number means the candidate is still present.
    """
    lines = text.splitlines()
    for cand in extract_candidates(text):
        if fingerprint(source_id, c.source_path, cand) == c.fingerprint:
            return None, cand.line, cand.source_text
    original = _original(c)
    if original is not None and original.rule == "checkbox":
        for number, raw in enumerate(lines, start=1):
            m = CHECKBOX.match(raw)
            if m and m.group("mark") in "xX":
                as_open = raw[: m.start("mark")] + " " + raw[m.end("mark"):]
                for cand in extract_candidates(as_open + "\n"):
                    if fingerprint(source_id, c.source_path, cand) == c.fingerprint:
                        return "checked", number, raw
    needle = _norm(original.title if original else c.title)
    if needle:
        for number, raw in enumerate(lines, start=1):
            if needle in _norm(raw):
                return "candidate_changed", number, raw
    return "line_removed", None, None


def run_closures(policy: SourcePolicy, source_id: str, commit: bool = False,
                 scanner: Optional[SecretsScanner] = None) -> ClosureReport:
    store = policy.store
    if not policy.secretary_mode:
        policy.refuse_read(source_id, "secretary mode off (closures)")
        raise SecretaryModeOff("Secretary mode is off; source reads are disabled")
    source = policy.get(source_id)
    if not source.enabled:
        policy.refuse_read(source.path, "source disabled (closures)")
        raise SourceNotApproved(f"Source {source.path} is disabled")
    scanner = scanner or RegexSecretsScanner()
    report = ClosureReport(source, new_id(), now_iso(), dry_run=not commit)

    live = [c for c in store.commitments()
            if c.source_id == source.id and c.state in S.LIVE]
    approved = approved_markdown(store, source)
    texts: Dict[str, Tuple[Optional[str], Optional[str], str]] = {}  # path -> (reason, text, hash)
    found: List[Tuple[Commitment, str, Optional[int], Optional[str], str]] = []

    for c in live:
        if not (c.fingerprint and c.source_path and c.source_text):
            report.skipped[c.id] = "no rule-detected source line to check"
            continue
        record = approved.get(c.source_path)
        if record is None:
            report.skipped[c.id] = "its file has no approved memory version to check"
            continue
        if record.change == "removed":
            found.append((c, "file_removed", None, None, record.data.get("sha256") or "removed"))
            continue
        if c.source_path not in texts:
            reason, content, digest = read_approved(policy, source, record, scanner)
            text = None
            if reason is None:
                try:
                    text = content.decode("utf-8")
                except UnicodeDecodeError:
                    reason = "not valid UTF-8 text"
                report.files_read.append(c.source_path)
            texts[c.source_path] = (reason, text, digest)
        reason, text, digest = texts[c.source_path]
        if reason:
            report.skipped[c.id] = reason
            continue
        if digest == c.source_hash:
            report.still_present.append((c.id, f"{c.source_path}:{c.line} (file unchanged)"))
            continue
        kind, line, evidence = detect(c, source.id, text)
        if kind is None:
            report.still_present.append((c.id, f"{c.source_path}:{line} (file changed)"))
            continue
        found.append((c, kind, line, evidence, digest))

    if commit:
        with store.lock:
            _propose(policy, report, found)
    else:
        _classify(store, report, found)
    store.audit.append(
        EventType.CLOSURES_RUN if commit else EventType.CLOSURES_PREVIEW,
        source.path, Outcome.SUCCESS,
        {"source_id": source.id, "run_id": report.run_id, "dry_run": not commit,
         "files_read": report.files_read, "checked": len(live),
         "still_present": len(report.still_present), "skipped": report.skipped,
         "proposed": [(i.data["commitment_id"], i.data["closure_kind"]) for i in report.proposals],
         "duplicates": len(report.duplicates)},
    )
    return report


def _known(store) -> Dict[Tuple[str, str, str], str]:
    known = {}
    for item in store.queue_items():
        if item.kind == ItemKind.CLOSURE:
            d = item.data
            known[(d["commitment_id"], d["closure_kind"], d["source_hash_now"])] = item.status
    return known


def _classify(store, report: ClosureReport, found) -> None:
    known = _known(store)
    report.proposals, report.duplicates = [], []
    for c, kind, line, evidence, digest in found:
        status = known.get((c.id, kind, digest))
        if status is not None:
            report.duplicates.append((c.id, f"already proposed for this file version ({status})"))
            continue
        report.proposals.append(QueueItem(
            source_id=c.source_id, source_root=report.source.path, path=c.source_path,
            change="closure", reason=f"{LABEL}: {REASONS[kind]}",
            scanned_at=report.checked_at, run_id=report.run_id, kind=ItemKind.CLOSURE,
            data={"commitment_id": c.id, "commitment_title": c.title,
                  "closure_kind": kind, "explanation": REASONS[kind],
                  "original_line": c.line, "original_text": c.source_text,
                  "evidence_line": line, "evidence_text": evidence,
                  "source_hash_before": c.source_hash, "source_hash_now": digest,
                  "label": LABEL, "status": "proposed"},
        ))


def _propose(policy: SourcePolicy, report: ClosureReport, found) -> None:
    _classify(policy.store, report, found)
    report.proposals = ReviewQueue(policy).add(report.proposals)
