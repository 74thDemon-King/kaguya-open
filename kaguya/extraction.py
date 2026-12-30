"""Deterministic, rule-based extraction of commitment candidates.

No language model is involved: every candidate comes from a fixed rule that
matches explicit text at the start of a Markdown line. See docs/EXTRACTION.md
for the rules and their limits.

What may be read
----------------
Only Markdown files (``.md``, ``.markdown``) that the owner has approved as
memory, that is, files with an approved ContextRecord, and only the exact
approved version:

1. secretary mode must be on, and the source approved and enabled;
2. the file must pass ``SourcePolicy.check_read`` (exclusions still apply);
3. its current SHA-256 must equal the hash in the approved record (an
   edited file must be re-indexed and re-approved first);
4. it must pass the secrets scanner. An owner exception does *not* count
   here: a file that fails the scanner is never used for extraction.

Pending, deferred, rejected, withheld and never-queued files are never
opened; they are reported as skipped using stored metadata only.

What is produced
----------------
Candidates are queued only with ``commit=True``, as ``candidate`` review
items. Approving one creates a Commitment; nothing else is written.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Dict, List, Optional, Tuple

from .audit import EventType, Outcome
from .errors import PathExcluded, SecretaryModeOff, SecretsDetected, SourceNotApproved
from .models import ContextRecord, ItemKind, QueueItem, QueueStatus, Source, new_id, now_iso
from .permissions import SourcePolicy
from .review import ReviewQueue
from .safety import SecretsScanner, require_clean_content
from .secret_scan import MAX_SCAN_BYTES, RegexSecretsScanner
from .suppression import (candidate_root_key, candidate_version_key, item_keys,
                          root_version_key, suppressed_keys)

MARKDOWN_SUFFIXES = (".md", ".markdown")
MAX_TEXT = 500
MAX_TITLE = 120
LABEL = "rule-detected candidate; not an approved commitment"

# Confidence is fixed per rule (how explicit the signal is), not a probability.
CONFIDENCE = {
    "checkbox": 0.9,
    "marker": 0.8,
    "deadline": 0.7,
    "ownership": 0.6,
}

# --- Dates -------------------------------------------------------------------

DAY_FIRST = True  # numeric dates such as 03/04/2027 are read as day/month/year

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_MONTH = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|"
          r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
_ORD = r"(?:st|nd|rd|th)?"

_DATE_PATTERNS = (
    ("iso", re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")),
    ("numeric", re.compile(r"\b(\d{1,2})([/.-])(\d{1,2})\2(\d{4})\b")),
    ("day-month-year", re.compile(rf"\b(\d{{1,2}}){_ORD}\s+{_MONTH}\.?,?\s+(\d{{4}})\b", re.I)),
    ("month-day-year", re.compile(rf"\b{_MONTH}\.?\s+(\d{{1,2}}){_ORD},?\s+(\d{{4}})\b", re.I)),
    ("day-month", re.compile(rf"\b(\d{{1,2}}){_ORD}\s+{_MONTH}\b", re.I)),
    ("month-day", re.compile(rf"\b{_MONTH}\.?\s+(\d{{1,2}}){_ORD}\b", re.I)),
)


@dataclass
class ParsedDate:
    text: str
    iso: Optional[str]
    note: str


def find_date(text: str) -> Optional[ParsedDate]:
    """Return the first explicit date in ``text``.

    ``iso`` is set only when the date is complete and valid. Dates without a
    year, impossible dates (31/02/2027) and two-digit years are reported with
    ``iso=None`` and a note; they are never guessed.
    """
    best: Optional[Tuple[int, str, "re.Match[str]"]] = None
    for kind, pattern in _DATE_PATTERNS:
        match = pattern.search(text)
        if match and (best is None or match.start() < best[0]):
            best = (match.start(), kind, match)
    if best is None:
        return None
    _, kind, m = best
    g = m.groups()
    if kind == "iso":
        y, mo, d = int(g[0]), int(g[1]), int(g[2])
        note = "ISO date"
    elif kind == "numeric":
        first, second, y = int(g[0]), int(g[2]), int(g[3])
        d, mo = (first, second) if DAY_FIRST else (second, first)
        note = "numeric date read as day/month/year"
    elif kind == "day-month-year":
        d, mo, y = int(g[0]), _MONTHS[g[1][:3].lower()], int(g[2])
        note = "day month year"
    elif kind == "month-day-year":
        mo, d, y = _MONTHS[g[0][:3].lower()], int(g[1]), int(g[2])
        note = "month day year"
    else:
        return ParsedDate(m.group(0), None, "no year given; not parsed")
    try:
        return ParsedDate(m.group(0), date(y, mo, d).isoformat(), note)
    except ValueError:
        return ParsedDate(m.group(0), None, "invalid date; not parsed")


# --- Line rules ----------------------------------------------------------------

_BULLET = r"^[ \t]*(?:(?:[-*+]|\d+[.)])[ \t]+)?"
_BOLD = r"(?:\*\*|__)?"

CHECKBOX = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+\[(?P<mark>[ xX])\][ \t]+(?P<text>\S.*?)\s*$")
MARKER = re.compile(
    _BULLET + _BOLD
    + r"(?P<marker>TODO|FIXME|NEXT|[Nn]ext [Ss]tep|[Aa]ction|[Ff]ollow[ -][Uu]p)"
    + _BOLD + r"[ \t]*:" + _BOLD + r"[ \t]*(?P<text>\S.*?)\s*$"
)
DEADLINE = re.compile(
    _BULLET + _BOLD
    + r"(?P<marker>[Dd]eadline|[Dd]ue|[Ss]ubmit [Bb]y|[Bb]efore)"
    + _BOLD + r"[ \t]*:" + _BOLD + r"[ \t]*(?P<text>\S.*?)\s*$"
)
ON_DATE = re.compile(_BULLET + r"On[ \t]+(?P<text>\S.*?)\s*$")
OWNERSHIP = re.compile(_BULLET + r"I[ \t]+(?P<phrase>will|need to|must)[ \t]+(?P<text>\S.*?)\s*$")
OWNER_FIELD = re.compile(
    r"[(\[]?\b[Oo]wner[ \t]*:[ \t]*(?P<name>[A-Za-z][\w.'-]*(?:[ \t]+[A-Z][\w.'-]*)?)[)\]]?"
)
_SELF_NAMES = {"me", "i", "myself", "self"}


@dataclass
class Candidate:
    line: int
    source_text: str
    rule: str
    candidate_type: str  # task | deadline | commitment
    title: str
    next_action: str
    due: Optional[str]
    date_text: Optional[str]
    date_note: Optional[str]
    owner: Optional[str]
    owner_basis: str
    confidence: float
    label: str = LABEL
    status: str = "proposed"

    def to_dict(self) -> Dict[str, object]:
        return dict(self.__dict__)


def _clean(text: str) -> Tuple[str, Optional[str]]:
    """Remove an ``Owner: name`` field from text; return (text, owner name)."""
    owner = None
    match = OWNER_FIELD.search(text)
    if match:
        owner = match.group("name").strip()
        text = (text[: match.start()] + text[match.end():])
    text = re.sub(r"\s+[-–—|,;]+\s*$", "", text.strip())
    text = re.sub(r"\s{2,}", " ", text).strip()
    return text, owner


def _owner(field_owner: Optional[str]) -> Tuple[Optional[str], str]:
    if field_owner is None:
        return None, "unassigned"
    if field_owner.lower() in _SELF_NAMES:
        return "self", "Owner: field"
    return field_owner, "Owner: field"


def _match_line(raw: str, number: int) -> Optional[Candidate]:
    """Apply the rules to one line, highest precedence first. One candidate per line."""
    m = CHECKBOX.match(raw)
    if m:
        if m.group("mark") in "xX":
            return None  # completed: never an active commitment
        return _build(raw, number, "checkbox", "task", m.group("text"))
    m = MARKER.match(raw)
    if m:
        rule = "marker:" + m.group("marker").lower().replace("-", " ")
        return _build(raw, number, rule, "task", m.group("text"), confidence_key="marker")
    m = OWNERSHIP.match(raw)
    if m:
        rule = "ownership:i " + m.group("phrase")
        return _build(raw, number, rule, "commitment", m.group("text"),
                      confidence_key="ownership", self_owned=True)
    m = DEADLINE.match(raw)
    if m:
        marker = m.group("marker").lower()
        if marker == "before" and find_date(m.group("text")) is None:
            return None  # "Before:" without a date is ordinary prose (before/after notes)
        return _build(raw, number, "deadline:" + marker, "deadline",
                      f"{m.group('marker')}: {m.group('text')}", confidence_key="deadline")
    m = ON_DATE.match(raw)
    if m:
        found = find_date(m.group("text"))
        if found and m.group("text").startswith(found.text):
            return _build(raw, number, "deadline:on", "deadline", "On " + m.group("text"),
                          confidence_key="deadline")
    return None


def _build(raw, number, rule, ctype, text, confidence_key=None, self_owned=False) -> Optional[Candidate]:
    cleaned, field_owner = _clean(text)
    if not cleaned:
        return None
    owner, basis = _owner(field_owner)
    if self_owned:
        owner, basis = "self", "first-person phrase"
    found = find_date(cleaned)
    title = cleaned if len(cleaned) <= MAX_TITLE else cleaned[: MAX_TITLE - 1] + "…"
    return Candidate(
        line=number,
        source_text=raw[:MAX_TEXT],
        rule=rule,
        candidate_type=ctype,
        title=title,
        # A bare deadline names a date, not an action: the owner supplies one.
        next_action="" if ctype == "deadline" else cleaned,
        due=found.iso if found else None,
        date_text=found.text if found else None,
        date_note=found.note if found else None,
        owner=owner,
        owner_basis=basis,
        confidence=CONFIDENCE[confidence_key or rule],
    )


def extract_candidates(text: str) -> List[Candidate]:
    """Extract candidates from Markdown text. Pure: no I/O."""
    candidates: List[Candidate] = []
    lines = text.splitlines()
    in_fence: Optional[str] = None
    in_front_matter = bool(lines) and lines[0].strip() == "---"
    for index, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        if in_front_matter:
            if index > 1 and stripped in ("---", "..."):
                in_front_matter = False
            continue
        fence = re.match(r"^\s*(```|~~~)", raw)
        if fence:
            if in_fence is None:
                in_fence = fence.group(1)
            elif fence.group(1) == in_fence:
                in_fence = None
            continue
        if in_fence or raw.startswith(("    ", "\t")) and not re.match(r"^\s*([-*+]|\d+[.)])\s", raw):
            continue  # code: fenced or indented code block
        candidate = _match_line(raw, index)
        if candidate:
            candidates.append(candidate)
    return candidates


def fingerprint(source_id: str, path: str, candidate: Candidate) -> str:
    """Identity of a candidate across runs: source, file, rule and normalised text.

    Line numbers and file hashes are deliberately excluded, so moving a line or
    editing elsewhere in the file does not create a duplicate.
    """
    normalized = re.sub(r"\s+", " ", candidate.title.lower()).strip()
    key = "\x00".join((source_id, path, candidate.rule, normalized))
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


# --- Selecting and reading eligible files ---------------------------------------


@dataclass
class FileResult:
    path: str
    source_hash: str
    candidates: List[Candidate]


@dataclass
class ExtractionReport:
    source: Source
    run_id: str
    extracted_at: str
    dry_run: bool
    read: List[FileResult] = field(default_factory=list)
    skipped: Dict[str, str] = field(default_factory=dict)  # path -> reason
    new: List[QueueItem] = field(default_factory=list)
    duplicates: List[Tuple[str, int, str]] = field(default_factory=list)  # path, line, why

    @property
    def found(self) -> int:
        return sum(len(f.candidates) for f in self.read)


def _is_markdown(path: str) -> bool:
    return path.lower().endswith(MARKDOWN_SUFFIXES)


def approved_markdown(store, source: Source) -> Dict[str, ContextRecord]:
    """Latest approved memory record per Markdown path of the source."""
    latest: Dict[str, ContextRecord] = {}
    for record in store.context_records():
        if record.source_id != source.id or not record.is_approved or not _is_markdown(record.path):
            continue
        current = latest.get(record.path)
        if current is None or (record.observed_at, record.approved_at) > (
            current.observed_at, current.approved_at
        ):
            latest[record.path] = record
    return latest


def _unapproved_reasons(store, source: Source, approved: Dict[str, ContextRecord]) -> Dict[str, str]:
    """Why other known Markdown files were not read, from stored metadata only."""
    reasons: Dict[str, str] = {}
    snapshot = store.snapshot(source.id) or {"files": {}, "withheld": {}}
    for path in snapshot.get("withheld", {}):
        if _is_markdown(path):
            reasons[path] = "withheld by the safety scanner at index time"
    latest_status: Dict[str, str] = {}
    for item in store.queue_items():
        if item.source_id == source.id and item.kind == ItemKind.FILE:
            latest_status[item.path] = item.status
    for path in snapshot.get("files", {}):
        if _is_markdown(path) and path not in approved:
            status = latest_status.get(path)
            reasons[path] = (f"not approved as memory (review status: {status})" if status
                             else "not approved as memory (never queued)")
    return reasons


CHANGED_SINCE_APPROVAL = ("changed since it was approved; re-index and approve the new "
                          "version first")


def read_approved(policy: SourcePolicy, source: Source, record: ContextRecord,
                   scanner: SecretsScanner) -> Tuple[Optional[str], Optional[bytes], str]:
    """Read one approved file through every gate. Returns (reason or None, content, hash)."""
    if record.change == "removed":
        return "approved record says the file was removed", None, ""
    full = os.path.join(source.path, record.path)
    try:
        policy.check_read(full)
    except PathExcluded as exc:
        return f"now excluded ({exc})", None, ""
    try:
        size = os.stat(full, follow_symlinks=False).st_size
        if size > MAX_SCAN_BYTES:
            return "too large to scan", None, ""
        if os.path.islink(full):
            return "is a symbolic link", None, ""
        approved_size = record.data.get("size_bytes")
        if approved_size is not None and size != approved_size:
            # A different size proves the content changed: skip without opening it.
            return CHANGED_SINCE_APPROVAL, None, ""
        with open(full, "rb") as handle:
            content = handle.read(MAX_SCAN_BYTES + 1)
    except FileNotFoundError:
        return "file no longer exists", None, ""
    except OSError:
        return "unreadable", None, ""
    digest = hashlib.sha256(content).hexdigest()
    if digest != record.data.get("sha256"):
        return CHANGED_SINCE_APPROVAL, None, digest
    try:
        require_clean_content(record.path, content, scanner)
    except SecretsDetected as exc:
        return f"fails the secrets scan ({', '.join(exc.rules)}); never used for extraction", None, digest
    return None, content, digest


# --- Running an extraction -----------------------------------------------------


def run_extraction(
    policy: SourcePolicy,
    source_id: str,
    commit: bool = False,
    scanner: Optional[SecretsScanner] = None,
) -> ExtractionReport:
    store = policy.store
    if not policy.secretary_mode:
        policy.refuse_read(source_id, "secretary mode off (extraction)")
        raise SecretaryModeOff("Secretary mode is off; source reads are disabled")
    source = policy.get(source_id)
    if not source.enabled:
        policy.refuse_read(source.path, "source disabled (extraction)")
        raise SourceNotApproved(f"Source {source.path} is disabled")

    scanner = scanner or RegexSecretsScanner()
    report = ExtractionReport(source=source, run_id=new_id(), extracted_at=now_iso(),
                              dry_run=not commit)
    approved = approved_markdown(store, source)
    report.skipped.update(_unapproved_reasons(store, source, approved))

    for path in sorted(approved):
        reason, content, digest = read_approved(policy, source, approved[path], scanner)
        if reason:
            report.skipped[path] = reason
            continue
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            report.skipped[path] = "not valid UTF-8 text"
            continue
        finally:
            content = None
        report.read.append(FileResult(path, digest, extract_candidates(text)))

    if commit:
        with store.lock:
            _queue(policy, report)
    else:
        _classify(store, report)
    _audit(store, report)
    return report


def commitment_root_key(c) -> Optional[str]:
    """A commitment's source-independent identity: its stored key, or re-derived.

    Older commitments carry no key; it is re-derived from the stored exact
    source line with the same rule (the title may have been edited since).
    """
    if getattr(c, "root_key", None):
        return c.root_key
    if not (c.source_text and c.rule and c.source_path):
        return None
    for again in extract_candidates(c.source_text):
        if again.rule == c.rule:
            return candidate_root_key(c.source_root, c.source_path, c.rule, again.title)
    return None


def _known_fingerprints(store, source: Optional[Source] = None) -> Dict[str, str]:
    """Identities already decided or waiting, so repeat runs do not duplicate them.

    Keys: the fingerprint (source id, file, rule, title); the version key (the
    fingerprint at one file version); and the root keys, which use the folder
    path instead of the source id, so a folder revoked and approved again
    neither duplicates an eligible commitment nor brings back a rejected or
    deleted one. A rejection applies to one file version only: it is kept in
    ``suppressions.json`` and survives queue purges (``suppression.py``).
    """
    from .standing import Standing  # local import: standing reads stored data only

    rejected = "you rejected it for this version of the file"
    known: Dict[str, str] = {k: rejected for k in suppressed_keys(store, "candidate")}
    for item in store.queue_items():
        fp = item.data.get("fingerprint") if item.kind == ItemKind.CANDIDATE else None
        if not fp or item.status in (QueueStatus.SUPERSEDED, QueueStatus.WITHDRAWN):
            continue
        keys = item_keys(item)
        if item.status == QueueStatus.REJECTED:
            known[candidate_version_key(fp, item.data.get("source_hash", ""))] = rejected
            known[keys["root_version_key"]] = rejected
            continue
        why = f"already in the review queue ({item.status})"
        known[fp] = why
        known[keys["root_key"]] = why
    standing = Standing(store)
    for commitment in store.commitments():
        deleted = commitment.state == "deleted"
        why = ("deleted by the owner" if deleted
               else f"already an approved commitment ({commitment.state})")
        if commitment.fingerprint:
            known[commitment.fingerprint] = why
        key = commitment_root_key(commitment)
        # A commitment from a revoked folder whose file has changed is not eligible
        # again, so its line may be proposed afresh under the new source.
        if key and (deleted or standing.eligible(commitment)):
            known[key] = why
    return known


def _classify(store, report: ExtractionReport) -> List[QueueItem]:
    """Split found candidates into new items and duplicates (no writes)."""
    known = _known_fingerprints(store, report.source)
    report.new, report.duplicates = [], []
    seen: Dict[str, int] = {}
    for result in report.read:
        for c in result.candidates:
            fp = fingerprint(report.source.id, result.path, c)
            vkey = candidate_version_key(fp, result.source_hash)
            rkey = candidate_root_key(report.source.path, result.path, c.rule, c.title)
            rvkey = root_version_key(rkey, result.source_hash)
            why = known.get(fp) or known.get(vkey) or known.get(rkey) or known.get(rvkey)
            if why:
                report.duplicates.append((result.path, c.line, why))
                continue
            if fp in seen:
                report.duplicates.append((result.path, c.line, f"same text as line {seen[fp]}"))
                continue
            seen[fp] = c.line
            data = c.to_dict()
            data.update({"source_path": result.path, "source_hash": result.source_hash,
                         "fingerprint": fp, "version_key": vkey, "root_key": rkey,
                         "root_version_key": rvkey})
            report.new.append(QueueItem(
                source_id=report.source.id,
                source_root=report.source.path,
                path=result.path,
                change="candidate",
                reason=f"{LABEL} (rule {c.rule})",
                scanned_at=report.extracted_at,
                run_id=report.run_id,
                data=data,
                kind=ItemKind.CANDIDATE,
            ))
    return report.new


def _queue(policy: SourcePolicy, report: ExtractionReport) -> None:
    _classify(policy.store, report)
    report.new = ReviewQueue(policy).add(report.new)


def _audit(store, report: ExtractionReport) -> None:
    store.audit.append(
        EventType.EXTRACT_RUN if not report.dry_run else EventType.EXTRACT_PREVIEW,
        report.source.path,
        Outcome.SUCCESS,
        {
            "source_id": report.source.id,
            "run_id": report.run_id,
            "dry_run": report.dry_run,
            "files_read": [f.path for f in report.read],
            "skipped": report.skipped,
            "candidates_found": report.found,
            "new": len(report.new),
            "duplicates": len(report.duplicates),
            "queued": [i.id for i in report.new] if not report.dry_run else [],
        },
    )
