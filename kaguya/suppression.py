"""Durable memory of rejected candidates, separate from the review queue.

Rejecting a fact candidate or a commitment candidate closes its queue item and
writes a suppression
record to ``suppressions.json``. The record, not the queue item, is what
keeps the same candidate from returning, so purging the queue (which removes
the visible item) never forgets a rejection.

A suppression covers exactly one candidate at one file version under one
extraction rule: for a fact, the same folder, file, category, rule and
normalised text; for a commitment candidate, the same folder, file, rule and
normalised proposed title; in both cases at the same SHA-256. A new version of the file may produce the candidate
again. The keys do not depend on the source id, so revoking and approving the
same folder again does not bring a rejected candidate back either.

A record holds keys and provenance only (folder, file, category, rule, file
hash, review item, time), never the excerpt or its text. Each one is audited
(``fact.suppressed`` or ``candidate.suppressed``). Records are never removed
automatically.

``candidate_root_key`` is also the source-independent identity of an approved
commitment (``Commitment.root_key``), which its deletion tombstone keeps, so a
deleted commitment is not proposed again after its folder is revoked and
approved again.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, List, Optional

from .audit import EventType, Outcome
from .models import ItemKind, QueueItem, QueueStatus, new_id, now_iso


def root_key(root: str, path: str, category: str, rule: str, text: str) -> str:
    """Identity of a fact independent of the source id: folder, file, category, rule, text."""
    normalized = re.sub(r"\s+", " ", (text or "").lower()).strip()
    key = "\x00".join(("root", root or "", path or "", category or "", rule or "", normalized))
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def candidate_root_key(root: str, path: str, rule: str, title: str) -> str:
    """Identity of a commitment candidate independent of the source id."""
    normalized = re.sub(r"\s+", " ", (title or "").lower()).strip()
    key = "\x00".join(("candidate", root or "", path or "", rule or "", normalized))
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def root_version_key(key: str, source_hash: str) -> str:
    return hashlib.sha256(f"{key}\x00{source_hash or ''}".encode("utf-8")).hexdigest()


def item_keys(item: QueueItem) -> Dict[str, str]:
    """The root keys of a fact or candidate item, computed when an older item lacks them."""
    d = item.data
    if item.kind == ItemKind.CANDIDATE:
        key = d.get("root_key") or candidate_root_key(item.source_root, item.path,
                                                      d.get("rule", ""), d.get("title", ""))
    else:
        key = d.get("root_key") or root_key(item.source_root, item.path, d.get("category", ""),
                                            d.get("rule", ""), d.get("text", ""))
    return {"root_key": key,
            "root_version_key": d.get("root_version_key")
            or root_version_key(key, d.get("source_hash", ""))}


def candidate_version_key(fingerprint: str, source_hash: str) -> str:
    """A commitment candidate's fingerprint at one file version."""
    return root_version_key(fingerprint or "", source_hash)


def suppress(store, item: QueueItem, reason: str) -> Optional[Dict[str, Any]]:
    """Record a rejected fact candidate durably. Idempotent per review item.

    The caller holds the store lock. Returns the new record, or None when the
    item already has one or is not a rejected fact item.
    """
    if item.kind not in (ItemKind.FACT, ItemKind.CANDIDATE) \
            or item.status != QueueStatus.REJECTED:
        return None
    records = store.suppressions()
    if any(r.get("review_item_id") == item.id for r in records):
        return None
    d = item.data
    fact = item.kind == ItemKind.FACT
    version = (d.get("version_key") if fact
               else candidate_version_key(d.get("fingerprint", ""), d.get("source_hash", "")))
    record = {"id": new_id(), "kind": "fact" if fact else "candidate", "reason": reason,
              "version_key": version, **item_keys(item),
              "source_id": item.source_id, "source_root": item.source_root, "path": item.path,
              "category": d.get("category"), "rule": d.get("rule"),
              "source_hash": d.get("source_hash"), "review_item_id": item.id,
              "rejected_at": item.decided_at, "created_at": now_iso()}
    store.add_suppression(record)
    event = EventType.FACT_SUPPRESSED if fact else EventType.CANDIDATE_SUPPRESSED
    store.audit.append(event, item.source_root or "system", Outcome.SUCCESS,
                       {"suppression_id": record["id"], "review_item_id": item.id,
                        "path": item.path, "category": record["category"],
                        "rule": record["rule"], "source_hash": record["source_hash"],
                        "reason": reason})  # never the excerpt
    return record


def suppressed_keys(store, kind: str = "fact") -> List[str]:
    out: List[str] = []
    for r in store.suppressions():
        if r.get("kind", "fact") == kind:
            out += [k for k in (r.get("version_key"), r.get("root_version_key")) if k]
    return out
