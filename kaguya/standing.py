"""Whether a stored fact or commitment may be used as active evidence.

Revoking a source never deletes or edits what was approved from it: facts and
commitments stay stored, unchanged, for audit and recovery. They are only
*excluded* from active use: context, state, proposals, Ask, the briefing and
the desktop views (docs/INTELLIGENCE.md, "Revoked sources").

The rule, applied to the stored record only (no source file is opened):

- no source (a manual commitment): eligible;
- its source is approved and enabled: eligible;
- its source is approved but disabled: excluded until you enable it again,
  noted "source disabled" (Milestone 8);
- its source was revoked: excluded, noted "source no longer approved"; unless
- the same folder has been approved again (a new source with the same root)
  **and** the latest approved version of the same file under the new source
  has exactly the SHA-256 the record was approved from. Then provenance still
  holds and the record is eligible again, noted "source re-approved; same
  file version". If the file has changed since, it stays excluded; the line,
  if still present, is proposed again for review under the new source.

Eligibility is derived on every read and never stored.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

REVOKED = "source no longer approved"
DISABLED = "source disabled"
REAPPROVED = "source re-approved; same file version"


def approved_versions(store) -> Dict[Tuple[str, str], str]:
    """(source id, path) -> SHA-256 of the latest approved version of the file."""
    latest: Dict[Tuple[str, str], Tuple[Tuple[str, str], str]] = {}
    for r in store.context_records():
        if not r.is_approved:
            continue
        key, order = (r.source_id, r.path), (r.observed_at or "", r.approved_at or "")
        if key not in latest or order > latest[key][0]:
            latest[key] = (order, r.data.get("sha256") or "")
    return {k: v[1] for k, v in latest.items()}


class Standing:
    """Eligibility of stored records, for one read of stored data."""

    def __init__(self, store, versions: Optional[Dict[Tuple[str, str], str]] = None):
        sources = store.load_config()["sources"]
        self.ids = {s.id for s in sources if s.enabled}
        self.disabled = {s.id for s in sources if not s.enabled}
        self.by_root = {s.path: s.id for s in sources if s.enabled}
        self.versions = approved_versions(store) if versions is None else versions

    def check(self, obj: Any) -> Tuple[bool, Optional[str]]:
        """(eligible, note). The note is None for a record of an approved source."""
        source_id = getattr(obj, "source_id", None)
        if not source_id or source_id in self.ids:
            return True, None
        if source_id in self.disabled:
            return False, DISABLED
        current = self.by_root.get(getattr(obj, "source_root", "") or "")
        path, sha = getattr(obj, "source_path", None), getattr(obj, "source_hash", None)
        if current and path and sha and self.versions.get((current, path)) == sha:
            return True, REAPPROVED
        return False, REVOKED

    def eligible(self, obj: Any) -> bool:
        return self.check(obj)[0]

    def current_source(self, obj: Any) -> Optional[str]:
        """The approved source id a record now stands on (its own, or the re-approved one)."""
        ok, note = self.check(obj)
        if not ok:
            return None
        return self.by_root[obj.source_root] if note == REAPPROVED else obj.source_id

    def keep(self, records: Iterable[Any]) -> List[Any]:
        return [r for r in records if self.eligible(r)]


def active_commitments(store, standing: Optional[Standing] = None) -> List[Any]:
    """Stored commitments that are not from a revoked or disabled source (any state)."""
    return (standing or Standing(store)).keep(store.commitments())


def active_facts(store, standing: Optional[Standing] = None) -> List[Any]:
    """Stored facts that are not from a revoked or disabled source (any state)."""
    return (standing or Standing(store)).keep(store.facts())
