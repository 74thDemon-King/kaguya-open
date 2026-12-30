"""Reviewed project facts: short factual lines from approved Markdown.

No language model is involved, and nothing is summarised or rewritten. A fact
is one exact source line matched by a fixed rule (docs/FACTS.md):

- **marker:** a line that starts with an explicit label and a colon, such as
  ``Status: pilot running``, ``- **Decision:** use the small room`` or
  ``## Blocker: waiting for ethics approval``;
- **heading:** a heading that names exactly one category (``## Status``,
  ``## Decisions``, ``### Next milestones``), followed by list items, or by a
  single one-line paragraph, up to the next heading.

Six categories only: status, decision, blocker, milestone, plan, goal.
Everything else, including general prose, is ignored.

What may be read: exactly what commitment extraction may read (the same
``read_approved`` gates): secretary mode on, the source approved and enabled,
exclusions, approved Markdown only, the exact approved version (hash), and a
clean secrets scan. Unapproved files are never opened.

What is written: with ``commit=True``, new proposals are added to the Review
Queue as ``fact`` items. A fact is stored in ``facts.json`` only when the owner
approves the item, with the exact excerpt and its provenance. A rejection is
remembered for that file version and rule in ``suppressions.json``, which a
queue purge never touches (``suppression.py``); an approved, pending, retired
or deleted fact is never proposed again. These identities also hold across a
revocation and re-approval of the same folder: a fact that is eligible again
(``standing.py``) is not proposed twice, and a rejection still applies.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .audit import EventType, Outcome
from .errors import (ConfirmationRequired, KaguyaError, RecordNotFound, SecretaryModeOff,
                     SourceNotApproved)
from .extraction import _match_line as commitment_rule
from .extraction import approved_markdown, read_approved, _unapproved_reasons
from .models import (FactCategory as C, FactState, ItemKind, ProjectFact, QueueItem,
                     QueueStatus, Source, new_id, now_iso)
from .permissions import SourcePolicy
from .review import ReviewQueue
from .safety import SecretsScanner
from .secret_scan import RegexSecretsScanner
from .standing import REAPPROVED, REVOKED, Standing, approved_versions  # noqa: F401
from .store import locked, record_fingerprint
from .suppression import item_keys, root_key, root_version_key, suppressed_keys

LABEL = "rule-detected fact; not stored until you approve it"
MAX_EXCERPT = 500  # longer lines are not proposed: an excerpt is never truncated

# Confidence is fixed per rule (how explicit the signal is), not a probability.
CONFIDENCE = {"marker": 0.85, "heading-list": 0.75, "heading-line": 0.7}

# Inline labels, matched only as written here or in capitals ("Status:", "STATUS:").
# Lower-case "status:" is deliberately not a marker: it is common in config snippets.
MARKER_LABELS = {
    C.STATUS: ("Status", "Current status", "Project status"),
    C.DECISION: ("Decision", "Decisions", "Decided"),
    C.BLOCKER: ("Blocker", "Blockers", "Blocked by"),
    C.MILESTONE: ("Milestone", "Milestones", "Next milestone"),
    C.PLAN: ("Plan",),
    C.GOAL: ("Goal", "Goals"),
}
# Headings that name a category exactly (compared case-insensitively).
HEADING_LABELS = {
    C.STATUS: ("status", "current status", "project status"),
    C.DECISION: ("decision", "decisions", "decision log", "key decisions"),
    C.BLOCKER: ("blocker", "blockers", "open blockers", "blocked by"),
    C.MILESTONE: ("milestone", "milestones", "next milestone", "next milestones",
                  "upcoming milestones"),
    C.PLAN: ("plan", "project plan"),
    C.GOAL: ("goal", "goals", "project goals"),
}

_LABEL_TO_CATEGORY = {}
for _cat, _labels in MARKER_LABELS.items():
    for _label in _labels:
        _LABEL_TO_CATEGORY[_label] = _cat
        _LABEL_TO_CATEGORY[_label.upper()] = _cat
_HEADING_TO_CATEGORY = {h: cat for cat, hs in HEADING_LABELS.items() for h in hs}

_BOLD = r"(?:\*\*|__)?"
_PREFIX = r"^[ \t]*(?:#{1,6}[ \t]+|(?:[-*+]|\d+[.)])[ \t]+)?"
MARKER = re.compile(
    _PREFIX + _BOLD
    + "(?P<label>" + "|".join(re.escape(k) for k in sorted(_LABEL_TO_CATEGORY, key=len,
                                                           reverse=True)) + ")"
    + _BOLD + r"[ \t]*:" + _BOLD + r"[ \t]*(?P<text>\S.*?)\s*$")
HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+(?P<title>.+?)[ \t]*#*[ \t]*$")
LIST_ITEM = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+(?P<text>\S.*?)\s*$")
CHECKBOX_ITEM = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+\[[ xX]\]")


@dataclass
class FactCandidate:
    line: int
    excerpt: str  # the exact source line
    text: str  # the line without list marker and label, for display
    category: str
    rule: str
    confidence: float

    def to_dict(self) -> Dict[str, Any]:
        return dict(self.__dict__)


def _heading_category(title: str) -> Optional[str]:
    plain = re.sub(r"[*_`]", "", title).strip().rstrip(":").strip().lower()
    return _HEADING_TO_CATEGORY.get(plain)


def _content_lines(text: str) -> List[Tuple[int, str, bool]]:
    """(number, raw, is_content) per line: front matter and code are never content."""
    out: List[Tuple[int, str, bool]] = []
    lines = text.splitlines()
    in_fence: Optional[str] = None
    in_front_matter = bool(lines) and lines[0].strip() == "---"
    for number, raw in enumerate(lines, start=1):
        if in_front_matter:
            if number > 1 and raw.strip() in ("---", "..."):
                in_front_matter = False
            out.append((number, raw, False))
            continue
        fence = re.match(r"^\s*(```|~~~)", raw)
        if fence:
            if in_fence is None:
                in_fence = fence.group(1)
            elif fence.group(1) == in_fence:
                in_fence = None
            out.append((number, raw, False))
            continue
        code = in_fence or (raw.startswith(("    ", "\t")) and not LIST_ITEM.match(raw))
        out.append((number, raw, not code))
    return out


def extract_facts(text: str) -> List[FactCandidate]:
    """Extract fact candidates from Markdown text. Pure: no I/O."""
    found: List[FactCandidate] = []
    lines = _content_lines(text)

    def add(number, raw, body, category, rule, kind):
        if len(raw) > MAX_EXCERPT or not body.strip():
            return  # never truncate an excerpt: a line too long is not proposed
        found.append(FactCandidate(number, raw, body.strip(), category, rule,
                                   CONFIDENCE[kind]))

    section: Optional[str] = None  # category of the heading we are under
    seen_content = False
    for pos, (number, raw, content) in enumerate(lines):
        if not content:
            continue
        stripped = raw.strip()
        marker = MARKER.match(raw)
        if marker and not re.search(r"\w", marker.group("text")):
            marker = None  # "**Blockers:**" is a heading label, not a fact with text
        if marker:
            category = _LABEL_TO_CATEGORY[marker.group("label")]
            add(number, raw, marker.group("text"), category, "marker:" + category, "marker")
            if HEADING.match(raw):
                section, seen_content = None, False  # "## Status: x" opens no section
            else:
                seen_content = True
            continue
        heading = HEADING.match(raw)
        if heading:
            section, seen_content = _heading_category(heading.group("title")), False
            continue
        if section is None or not stripped:
            continue
        item = LIST_ITEM.match(raw)
        if item:
            seen_content = True
            # A checkbox or a TODO is a task: it is a commitment candidate, not a fact.
            if CHECKBOX_ITEM.match(raw) or commitment_rule(raw, number) is not None:
                continue
            add(number, raw, item.group("text"), section, "heading:" + section, "heading-list")
            continue
        if raw.lstrip().startswith(("|", ">")):
            section = None  # tables and quotations end the section
            continue
        # A plain paragraph: only a single line directly under the heading counts.
        nxt = lines[pos + 1] if pos + 1 < len(lines) else None
        single = nxt is None or not nxt[1].strip() or HEADING.match(nxt[1])
        if not seen_content and single and commitment_rule(raw, number) is None:
            add(number, raw, stripped, section, "heading:" + section, "heading-line")
        section = None  # prose ends the section either way
    return found


# --- identity and duplicates ---------------------------------------------------------

def fact_key(source_id: str, path: str, c: FactCandidate) -> str:
    """Identity across runs: source, file, category, rule and normalised text."""
    normalized = re.sub(r"\s+", " ", c.text.lower()).strip()
    key = "\x00".join((source_id, path, c.category, c.rule, normalized))
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def version_key(key: str, source_hash: str) -> str:
    """The same fact at one exact file version: what a rejection is remembered by."""
    return hashlib.sha256(f"{key}\x00{source_hash}".encode("utf-8")).hexdigest()


def fact_root_key(f: ProjectFact) -> Optional[str]:
    """A stored fact's source-independent identity (computed for older facts)."""
    if f.root_key:
        return f.root_key
    if f.state == FactState.DELETED or not f.source_root:
        return None  # a tombstone from before root keys keeps only its fingerprint
    return root_key(f.source_root, f.source_path, f.category, f.rule, f.text)


def _known(store) -> Dict[str, str]:
    """Identities already decided or waiting, keyed by fingerprint, version or root key."""
    known: Dict[str, str] = {}
    rejected = "you rejected it for this version of the file"
    for key in suppressed_keys(store):  # survives queue purges
        known[key] = rejected
    for item in store.queue_items():
        if item.kind != ItemKind.FACT:
            continue
        if item.status in QueueStatus.OPEN:
            why = f"already in the review queue ({item.status})"
            known[item.data["fingerprint"]] = why
            known[item_keys(item)["root_key"]] = why
        elif item.status == QueueStatus.REJECTED:
            known[item.data["version_key"]] = rejected
            known[item_keys(item)["root_version_key"]] = rejected
    standing = Standing(store)
    for f in store.facts():
        why = {FactState.ACTIVE: "already an approved fact",
               FactState.RETIRED: "an approved fact you retired",
               FactState.DELETED: "deleted by you"}[f.state]
        known[f.fingerprint] = why
        rk = fact_root_key(f)
        # An approved fact from a revoked source whose file has since changed is not
        # eligible again, so its line may be proposed afresh under the new source.
        if rk and (f.state != FactState.ACTIVE or standing.eligible(f)):
            known[rk] = why
    return known


# --- running a detection -----------------------------------------------------------------

@dataclass
class FactFile:
    path: str
    source_hash: str
    facts: List[FactCandidate]


@dataclass
class FactReport:
    source: Source
    run_id: str
    found_at: str
    dry_run: bool
    read: List[FactFile] = field(default_factory=list)
    skipped: Dict[str, str] = field(default_factory=dict)
    new: List[QueueItem] = field(default_factory=list)
    duplicates: List[Tuple[str, int, str]] = field(default_factory=list)

    @property
    def found(self) -> int:
        return sum(len(f.facts) for f in self.read)


def run_facts(policy: SourcePolicy, source_id: str, commit: bool = False,
              scanner: Optional[SecretsScanner] = None) -> FactReport:
    """Preview (default) or queue fact proposals for one approved source."""
    store = policy.store
    if not policy.secretary_mode:
        policy.refuse_read(source_id, "secretary mode off (facts)")
        raise SecretaryModeOff("Secretary mode is off; source reads are disabled")
    source = policy.get(source_id)
    if not source.enabled:
        policy.refuse_read(source.path, "source disabled (facts)")
        raise SourceNotApproved(f"Source {source.path} is disabled")
    scanner = scanner or RegexSecretsScanner()
    report = FactReport(source=source, run_id=new_id(), found_at=now_iso(), dry_run=not commit)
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
        report.read.append(FactFile(path, digest, extract_facts(text)))
    if commit:
        with store.lock:
            _classify(store, report)
            report.new = ReviewQueue(policy).add(report.new)
    else:
        _classify(store, report)
    store.audit.append(
        EventType.FACT_RUN if commit else EventType.FACT_PREVIEW, source.path, Outcome.SUCCESS,
        {"source_id": source.id, "run_id": report.run_id, "dry_run": not commit,
         "files_read": [f.path for f in report.read], "skipped": report.skipped,
         "facts_found": report.found, "new": len(report.new),
         "duplicates": len(report.duplicates),
         "queued": [i.id for i in report.new] if commit else []})  # never excerpts
    return report


def _classify(store, report: FactReport) -> None:
    known = _known(store)
    report.new, report.duplicates = [], []
    seen: Dict[str, int] = {}
    for f in report.read:
        for c in f.facts:
            key = fact_key(report.source.id, f.path, c)
            vkey = version_key(key, f.source_hash)
            rkey = root_key(report.source.path, f.path, c.category, c.rule, c.text)
            rvkey = root_version_key(rkey, f.source_hash)
            why = known.get(key) or known.get(vkey) or known.get(rkey) or known.get(rvkey)
            if why:
                report.duplicates.append((f.path, c.line, why))
                continue
            if key in seen:
                report.duplicates.append((f.path, c.line, f"same text as line {seen[key]}"))
                continue
            seen[key] = c.line
            data = c.to_dict()
            data.update(title=c.text, source_path=f.path, source_hash=f.source_hash,
                        fingerprint=key, version_key=vkey, root_key=rkey,
                        root_version_key=rvkey, label=LABEL)
            report.new.append(QueueItem(
                source_id=report.source.id, source_root=report.source.path, path=f.path,
                change="fact", reason=f"{LABEL} (rule {c.rule})", scanned_at=report.found_at,
                run_id=report.run_id, data=data, kind=ItemKind.FACT))


# --- project association ------------------------------------------------------------------

def mapped_projects(store, source_id: str) -> List[Any]:
    """Projects whose explicitly approved source mapping contains the source."""
    return [p for p in store.projects() if source_id in p.source_ids]


def facts_for(store, source_ids: Iterable[str], categories: Optional[Iterable[str]] = None,
              states: Iterable[str] = (FactState.ACTIVE,)) -> List[ProjectFact]:
    """Facts from the given sources only: association is by explicit source mapping."""
    ids, cats, wanted = set(source_ids), set(categories or C.ALL), set(states)
    found = [f for f in store.facts()
             if f.source_id in ids and f.category in cats and f.state in wanted]
    return sorted(found, key=lambda f: (f.source_path, f.line, f.id))


def pending_facts(store, source_ids: Iterable[str],
                  categories: Optional[Iterable[str]] = None) -> List[QueueItem]:
    ids, cats = set(source_ids), set(categories or C.ALL)
    return [i for i in store.queue_items() if i.kind == ItemKind.FACT
            and i.status in QueueStatus.OPEN and i.source_id in ids
            and i.data.get("category") in cats]


# --- provenance -----------------------------------------------------------------------------

def evidence(policy: SourcePolicy, kind: str, obj: Any,
             versions: Optional[Dict[Tuple[str, str], str]] = None,
             standing: Optional[Standing] = None) -> Dict[str, Any]:
    """A compact, checkable provenance record for one fact or commitment."""
    versions = approved_versions(policy.store) if versions is None else versions
    standing = standing or Standing(policy.store, versions)
    path = getattr(obj, "source_path", None)
    line = getattr(obj, "line", None)
    notes = []
    if kind == "fact" and obj.state == FactState.RETIRED:
        notes.append("retired by you")
    eligible, standing_note = standing.check(obj)
    if path and obj.source_hash and eligible:
        current = standing.current_source(obj)
        if versions.get((current, path), obj.source_hash) != obj.source_hash:
            notes.append("file changed since")
    if standing_note:
        notes.append(standing_note)
    approval = f"approved {str(obj.approved_at)[:10]}" if obj.is_approved else "not approved"
    return {"kind": kind, "id": obj.id, "path": path, "line": line, "approval": approval,
            "notes": notes}


def ref(e: Dict[str, Any]) -> str:
    """``[notes/plan.md:12 · approved 2027-01-05 · fact 1a2b3c4d]``"""
    where = f"{e['path']}:{e['line']}" if e.get("path") else "no source line recorded"
    return "[" + " · ".join([where, e["approval"]] + e["notes"]
                            + [f"{e['kind']} {e['id'][:8]}"]) + "]"


# --- the owner's actions on stored facts ----------------------------------------------------

class FactError(KaguyaError):
    """An action on a fact was refused."""


class FactBook:
    def __init__(self, policy: SourcePolicy):
        self.policy = policy
        self.store = policy.store

    def list(self, states: Optional[Iterable[str]] = (FactState.ACTIVE, FactState.RETIRED)
             ) -> List[ProjectFact]:
        wanted = None if states is None else set(states)
        return [f for f in self.store.facts() if wanted is None or f.state in wanted]

    def get(self, ref_: str, include_deleted: bool = False) -> ProjectFact:
        pool = self.list(None if include_deleted else (FactState.ACTIVE, FactState.RETIRED))
        matches = [f for f in pool if f.id == ref_] or [
            f for f in pool if len(ref_) >= 4 and f.id.startswith(ref_)]
        if len(matches) != 1:
            raise RecordNotFound(f"No single fact matches {ref_!r}")
        return matches[0]

    @locked
    def retire(self, ref_: str, reason: str) -> ProjectFact:
        """Mark a fact no longer current. It stays as history; answers stop using it."""
        return self._move(ref_, "retire", FactState.ACTIVE, FactState.RETIRED, reason, True)

    @locked
    def restore(self, ref_: str, reason: str = "") -> ProjectFact:
        return self._move(ref_, "restore", FactState.RETIRED, FactState.ACTIVE, reason, False)

    def _move(self, ref_, action, from_state, to_state, reason, needs_reason) -> ProjectFact:
        f = self.get(ref_)
        if f.state != from_state:
            self._refuse(f, action, f"cannot {action} a fact that is {f.state}")
        if needs_reason and not reason.strip():
            self._refuse(f, action, f"{action} requires a reason")
        at = now_iso()
        f.history.append({"at": at, "action": action, "changes": {"state": [f.state, to_state]},
                          "reason": reason.strip() or None})
        f.state, f.updated_at = to_state, at
        f.retired_reason = reason.strip() if to_state == FactState.RETIRED else None
        self.store.replace_fact(f)
        self.store.audit.append(EventType.FACT_CHANGED, f.source_root or "system",
                                Outcome.SUCCESS,
                                {"id": f.id, "action": action, "from_state": from_state,
                                 "to_state": to_state, "reason": reason.strip() or None})
        return f

    @locked
    def delete(self, ref_: str, confirmed: bool = False, reason: str = "") -> Dict[str, Any]:
        """Replace a fact with a content-free tombstone. Needs confirmation.

        The excerpt, text, path, line and file hash are removed, not edited. The
        tombstone keeps the id, category, rule, source id, approval time and the
        fingerprint, so the same line is never proposed again. The audit event
        keeps a SHA-256 of the deleted record, proving what was deleted without
        keeping it.
        """
        f = self.get(ref_)
        if not confirmed:
            self._refuse(f, "delete", "deletion not confirmed", error=ConfirmationRequired)
        sha = record_fingerprint(f.to_dict())
        tombstone = ProjectFact(
            id=f.id, category=f.category, excerpt="", text="", source_id=f.source_id,
            source_path="", line=0, rule=f.rule, confidence=f.confidence, source_hash="",
            project_id=f.project_id, fingerprint=f.fingerprint, review_item_id=f.review_item_id,
            root_key=fact_root_key(f), origin=f.origin, status=f.status, approved_at=f.approved_at,
            state=FactState.DELETED, created_at=f.created_at, updated_at=now_iso(),
            deleted_at=now_iso())
        self.store.replace_fact(tombstone)
        items = self.store.queue_items()  # the approved queue item holds the excerpt too
        kept = [i for i in items if i.id != f.review_item_id]
        if len(kept) != len(items):
            self.store.save_queue_items(kept)
        details = {"id": f.id, "category": f.category, "from_state": f.state,
                   "record_sha256": sha, "queue_items_removed": len(items) - len(kept),
                   "reason": reason.strip() or None}
        self.store.audit.append(EventType.FACT_DELETED, "system", Outcome.SUCCESS, details)
        return details

    def _refuse(self, f: ProjectFact, action: str, why: str, error=FactError) -> None:
        self.store.audit.append(EventType.FACT_REFUSED, "system", Outcome.REFUSED,
                                {"id": f.id, "action": action, "reason": why})
        raise error(f"Cannot {action} fact {f.id[:8]}: {why}")


def source_name(policy: SourcePolicy, source_id: str) -> str:
    for s in policy.sources():
        if s.id == source_id:
            return os.path.basename(s.path.rstrip(os.sep)) or s.path
    return f"source {source_id[:8]} (no longer approved)"
