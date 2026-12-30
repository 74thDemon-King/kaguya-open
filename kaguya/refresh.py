"""Supervised refresh of one source: preview, then confirm each stage separately.

    kaguya refresh PATH

Stages (docs/REFRESH.md):

0. **Scope.** Show the exact folder and what will be read and stored, then
   ask the owner to type the folder's name. Nothing in the folder is touched
   (not even ``stat``) before that confirmation. An unapproved folder is
   approved by the same confirmation; approving reads nothing.
1. **Index preview.** Hash and scan the files (``run_index`` dry run). Show
   files with size and status (approved, changed, pending, rejected, new),
   excluded files with reasons and withheld files with reasons. Queue and
   snapshot are untouched.
2. **Index approval.** Confirm to commit the index (queue changes, save the
   snapshot). Then, separately, confirm to approve the pending file items as
   memory so they become eligible for extraction.
3. **Extraction preview.** ``run_extraction`` dry run over approved,
   unchanged, scanner-clean Markdown only. Confirm separately to queue the
   candidates for review; they never become commitments here.
4. **Fact preview.** ``run_facts`` dry run over the same approved, unchanged,
   scanner-clean Markdown. Shows each proposed fact with its exact line, rule
   and confidence, and the duplicates it skipped (pending, approved, retired,
   deleted, or rejected for this file version). Confirm separately to queue
   the proposals for review; a fact is stored only when you approve its item.
   With no new proposal there is no prompt.
5. **Closure preview.** ``run_closures`` dry run for live commitments of the
   source. Confirm separately to queue the suggestions; nothing is completed.

After each stage a short checklist is printed. At every prompt, ``y``
confirms, ``s`` skips the save and continues, and anything else (including
Enter) stops. Every step uses the existing functions, so secretary mode,
permissions, exclusions, the scanner, provenance, locking and audit rules
apply unchanged. Previews write only their usual audit entries.
"""

from __future__ import annotations

import os
from typing import Callable, Dict, List, Optional, Tuple

from .closures import run_closures
from .errors import KaguyaError, SecretaryModeOff
from .extraction import run_extraction
from .facts import run_facts
from .indexer import run_index
from .models import CommitmentState, ItemKind, QueueStatus, Source
from .permissions import SourcePolicy, normalize
from .review import ReviewQueue

LIST_LIMIT = 200


class RefreshError(KaguyaError):
    """Refresh cannot start; nothing was read or saved."""


class Stopped(Exception):
    """The owner stopped the workflow at a prompt."""


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB"):
        if n < 1024 or unit == "MB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n} B"  # pragma: no cover


def overlap_problem(policy: SourcePolicy, path: str) -> Optional[str]:
    """Why ``path`` cannot be a source of its own: it lies inside, or contains, another
    approved source. String comparison only: nothing on disk is touched."""
    path = normalize(path)
    for s in policy.sources():
        if s.path == path:
            continue
        if path.startswith(s.path.rstrip(os.sep) + os.sep):
            return (f"{path} is inside approved source {s.path} ({s.id[:8]}). Refresh that "
                    "source instead.")
        if s.path.startswith(path.rstrip(os.sep) + os.sep):
            return (f"{path} contains approved source {s.path} ({s.id[:8]}). Overlapping "
                    "sources are not allowed.")
    return None


def file_statuses(store, source_id: str, scan) -> Dict[str, str]:
    """Per scanned path: approved (as memory at this exact version), pending, changed,
    rejected or new. From stored records only."""
    info: Dict[str, Dict[str, object]] = {}
    for r in store.context_records():
        if r.source_id == source_id and r.is_approved:
            cur = info.setdefault(r.path, {})
            if (r.observed_at or "") >= str(cur.get("approved_at", "")):
                cur["approved_sha"] = r.data.get("sha256")
                cur["approved_at"] = r.observed_at or ""
    for i in store.queue_items():
        if i.source_id == source_id and i.kind == ItemKind.FILE:
            info.setdefault(i.path, {})["item"] = i

    def status(path: str, sha: str) -> str:
        known = info.get(path, {})
        item = known.get("item")
        if known.get("approved_sha") == sha:
            return "approved"
        if item is not None and item.status in QueueStatus.OPEN and item.data.get("sha256") == sha:
            return "pending"
        if "approved_sha" in known:
            return "changed"
        if item is not None and item.status == QueueStatus.REJECTED and \
                item.data.get("sha256") == sha:
            return "rejected"
        return "new"

    return {p: status(p, str(m.get("sha256"))) for p, m in scan.files.items()}


class Refresh:
    def __init__(self, policy: SourcePolicy, path: str, ask: Callable[[str], str],
                 say: Callable[[str], None], exclusions: Optional[List[str]] = None):
        self.policy = policy
        self.store = policy.store
        self.queue = ReviewQueue(policy)
        self.path = normalize(path)
        self.ask = ask
        self.say = say
        self.exclusions = list(exclusions or [])
        self.source: Optional[Source] = None
        self.saved: List[str] = []
        self.check: Dict[str, str] = {
            "source scope": "not confirmed",
            "excluded files": "not previewed yet",
            "withheld files": "not previewed yet",
            "candidates": "not previewed yet",
            "fact proposals": "not previewed yet",
            "possible closures": "not previewed yet",
        }

    # --- driver ----------------------------------------------------------------

    def preflight(self) -> Optional[Source]:
        """Checks that read only Kaguya's own stored data. Raises RefreshError."""
        if not self.store.data_dir.is_dir():
            raise RefreshError(
                f"Data directory {self.store.data_dir} does not exist. Kaguya does not create "
                f"it automatically; create it with: kaguya --data-dir '{self.store.data_dir}' init")
        if not self.policy.secretary_mode:
            self.policy.refuse_read(self.path, "secretary mode off (refresh)")
            raise SecretaryModeOff("Secretary mode is off; source reads are disabled. "
                                   "Turn it on with: kaguya mode on")
        exact = [s for s in self.policy.sources() if s.path == self.path]
        problem = overlap_problem(self.policy, self.path)
        if problem:
            raise RefreshError(problem)
        if exact:
            if not exact[0].enabled:
                raise RefreshError(f"Source {self.path} is disabled; enable it with: "
                                   f"kaguya source enable {exact[0].id[:8]}")
            if self.exclusions:
                raise RefreshError("--exclude applies only when approving a new source; use "
                                   f"kaguya source exclude {exact[0].id[:8]} PATTERN...")
            return exact[0]
        return None

    def run(self) -> int:
        existing = self.preflight()
        try:
            self.scope(existing)
            self.index_stage()
            self.approval_stage()
            self.extraction_stage()
            self.fact_stage()
            self.closure_stage()
        except Stopped as stop:
            self.say("")
            self.say(f"Stopped at: {stop}. "
                     + ("Saved so far: " + "; ".join(self.saved) + "."
                        if self.saved else "Nothing was saved."))
            self.checklist(f"run kaguya refresh '{self.path}' again when ready")
            return 0
        self.say("")
        self.say("Refresh finished. " + ("Saved: " + "; ".join(self.saved) + "."
                                         if self.saved else "Nothing was saved."))
        self.checklist("review queued items with kaguya queue list or kaguya item ID, "
                       "then read kaguya brief")
        return 0

    # --- prompts and checklist ---------------------------------------------------

    def choose(self, stage: str, question: str) -> bool:
        """True to save, False to skip; raises Stopped for anything else."""
        answer = self.ask(f"{question}\n  y = yes, s = skip and continue, Enter = stop: ")
        answer = answer.strip().lower()
        if answer in ("y", "yes"):
            return True
        if answer in ("s", "skip"):
            self.say("  Skipped; nothing saved for this step.")
            return False
        raise Stopped(stage)

    def checklist(self, next_decision: str) -> None:
        self.say("Checklist")
        for name, value in self.check.items():
            self.say(f"  - {name}: {value}")
        self.say(f"  - next decision: {next_decision}")

    # --- stage 0: scope --------------------------------------------------------

    def scope(self, existing: Optional[Source]) -> None:
        name = os.path.basename(self.path.rstrip(os.sep)) or self.path
        self.say("Supervised refresh. Each stage is previewed; nothing is saved without "
                 "your confirmation.")
        self.say("")
        self.say("Source scope")
        self.say(f"  folder: {self.path}")
        if existing:
            self.say(f"  status: approved source {existing.id[:8]}, enabled; "
                     f"exclude: {', '.join(existing.exclusions) or '-'}; "
                     f"allow: {', '.join(existing.allow) or '-'}")
        else:
            self.say("  status: not an approved source yet. Confirming approves exactly this "
                     "folder" + (f" with exclusions {', '.join(self.exclusions)}"
                                 if self.exclusions else "")
                     + " (approval itself reads nothing)")
        self.say("  will read: every non-excluded file in this folder and its subfolders, "
                 "locally, to hash it and scan it for secrets; contents are discarded")
        self.say("  will not read: anything outside this folder, excluded or locked items "
                 "(hidden folders such as .obsidian, keys, .env), symbolic links")
        self.say("  preview stores: nothing except audit entries recording each read")
        self.say(f"  data directory: {self.store.data_dir}")
        answer = self.ask(f"Type the folder name \"{name}\" to confirm this exact source "
                          "(Enter to stop): ")
        if answer.strip() != name:
            raise Stopped("source confirmation (nothing in the folder was read)")
        if existing is None:
            existing = self.policy.approve_source(self.path, self.exclusions)
            self.saved.append(f"approved source {existing.id[:8]}")
        self.source = existing
        self.check["source scope"] = f"{self.path} (source {existing.id[:8]}, confirmed)"

    # --- stage 1 and 2: index ------------------------------------------------------

    def index_stage(self) -> None:
        report = run_index(self.policy, self.source.id, commit=False)
        scan = report.scan
        statuses = file_statuses(self.store, self.source.id, scan)
        total = sum(int(m.get("size_bytes", 0)) for m in scan.files.values())
        counts = {k: sum(1 for v in statuses.values() if v == k)
                  for k in ("approved", "changed", "pending", "rejected", "new")}
        self.say("")
        self.say("Index preview (dry run: nothing queued, no snapshot saved)")
        self.say(f"  files to index: {len(scan.files)} ({_size(total)}); "
                 f"excluded: {len(scan.excluded_paths)}; withheld: {len(scan.withheld)}")
        self.say("  status: " + ", ".join(f"{k} {v}" for k, v in counts.items())
                 + "  (approved = approved as memory at this exact version)")
        for path in sorted(scan.files)[:LIST_LIMIT]:
            md = "  markdown" if path.lower().endswith((".md", ".markdown")) else ""
            self.say(f"    {statuses[path]:9} {path}  {_size(int(scan.files[path].get('size_bytes', 0)))}{md}")
        if len(scan.files) > LIST_LIMIT:
            self.say(f"    ... and {len(scan.files) - LIST_LIMIT} more")
        if scan.excluded_paths:
            self.say("  excluded (not read; folders are not entered):")
            for path, why in sorted(scan.excluded_paths.items())[:LIST_LIMIT]:
                self.say(f"    {path}  [{why}]")
        if scan.withheld:
            self.say("  withheld (scanned locally, not indexed, never extracted):")
            for path, w in sorted(scan.withheld.items()):
                digest = f"  sha256 {w['sha256'][:16]}" if w.get("sha256") else ""
                self.say(f"    {path}  [{w['reason']}]{digest}")
        kinds = {}
        for c in report.changes:
            kinds[c.kind] = kinds.get(c.kind, 0) + 1
        self.say(f"  since last committed index{' (none yet)' if report.first_run else ''}: "
                 f"added {kinds.get('added', 0)}, modified {kinds.get('modified', 0)}, "
                 f"removed {kinds.get('removed', 0)}, unchanged {len(report.unchanged)}")
        self.check["excluded files"] = (f"{len(scan.excluded_paths)} (not read)"
                                        if scan.excluded_paths else "none")
        self.check["withheld files"] = (
            f"{len(scan.withheld)} (not indexed; check them by hand: "
            + ", ".join(sorted(scan.withheld)[:5]) + ")" if scan.withheld else "none")
        if not report.changes:
            self.say("  The index is up to date; there is nothing to commit.")
            self.checklist("approve pending files, then preview extraction")
            return
        self.checklist(f"commit the index (queues {len(report.changes)} change(s) for review)")
        if not self.choose("index commit",
                           f"Commit the index? Queues {len(report.changes)} change(s) for review "
                           "and saves the file list with sizes and hashes (no contents)."):
            return
        committed = run_index(self.policy, self.source.id, commit=True)
        self.saved.append(f"committed index ({len(committed.queued)} queued)")
        if ({(c.path, c.kind) for c in committed.changes}
                != {(c.path, c.kind) for c in report.changes}):
            self.say("  Note: files changed between the preview and the commit; the queue "
                     "holds what was found at commit time.")
        self.say(f"  Committed. {len(committed.queued)} item(s) queued for review.")

    def approval_stage(self) -> None:
        pending = [i for i in self.queue.list()
                   if i.source_id == self.source.id and i.kind == ItemKind.FILE]
        self.say("")
        self.say("File approval (memory holds metadata only: path, size, time, hash)")
        if not pending:
            self.say("  No file items are awaiting review for this source.")
            return
        for i in pending[:LIST_LIMIT]:
            self.say(f"    {i.id[:8]}  {i.change:9} {i.path}")
        if len(pending) > LIST_LIMIT:
            self.say(f"    ... and {len(pending) - LIST_LIMIT} more")
        self.checklist(f"approve {len(pending)} file item(s) as memory, or review them "
                       "one by one with kaguya item ID")
        if not self.choose("file approval",
                           f"Approve these {len(pending)} file item(s)? Approved Markdown "
                           "becomes eligible for rule extraction."):
            return
        for i in pending:
            self.queue.approve(i.id)
        self.saved.append(f"approved {len(pending)} file item(s)")
        self.say(f"  Approved {len(pending)} file item(s).")

    # --- stage 3: extraction --------------------------------------------------------

    def extraction_stage(self) -> None:
        report = run_extraction(self.policy, self.source.id, commit=False)
        self.say("")
        self.say("Extraction preview (dry run: nothing queued)")
        self.say(f"  read: {len(report.read)} approved, unchanged, scanner-clean Markdown "
                 f"file(s); candidates found: {report.found}; new: {len(report.new)}; "
                 f"duplicates: {len(report.duplicates)}")
        for item in report.new[:LIST_LIMIT]:
            d = item.data
            self.say(f"    {item.path}:{d['line']}  rule {d['rule']}  confidence {d['confidence']}")
            self.say(f"      text: {d['source_text']}")
            due = d["due"] or (f"'{d['date_text']}' ({d['date_note']})" if d["date_text"] else "-")
            self.say(f"      proposed {d['candidate_type']}: {d['title']}; due {due}; "
                     f"owner {d['owner'] or 'unassigned'}; next action: "
                     f"{d['next_action'] or '(none; you must supply one)'}")
        if len(report.new) > LIST_LIMIT:
            self.say(f"    ... and {len(report.new) - LIST_LIMIT} more")
        if report.skipped:
            self.say("  skipped (not read):")
            for path, why in sorted(report.skipped.items())[:LIST_LIMIT]:
                self.say(f"    {path}  [{why}]")
        self.check["candidates"] = (f"{len(report.new)} new rule-detected suggestion(s) "
                                    f"from {len(report.read)} file(s)")
        if not report.new:
            self.checklist("preview fact proposals")
            return
        self.checklist(f"queue {len(report.new)} candidate(s) for review")
        if not self.choose("candidate queueing",
                           f"Queue these {len(report.new)} candidate(s) for review? They become "
                           "pending suggestions, not commitments."):
            self.check["candidates"] += "; not queued"
            return
        committed = run_extraction(self.policy, self.source.id, commit=True)
        self.saved.append(f"queued {len(committed.new)} candidate(s)")
        self.check["candidates"] += f"; {len(committed.new)} queued for review"
        self.say(f"  Queued {len(committed.new)} candidate(s). Approve or reject each with "
                 "kaguya item ID.")

    # --- stage 4: facts -----------------------------------------------------------------

    def fact_stage(self) -> None:
        report = run_facts(self.policy, self.source.id, commit=False)
        self.say("")
        self.say("Fact preview (dry run: nothing queued, nothing stored)")
        self.say(f"  read: {len(report.read)} approved, unchanged, scanner-clean Markdown "
                 f"file(s); facts found: {report.found}; new: {len(report.new)}; "
                 f"duplicates: {len(report.duplicates)}")
        for item in report.new[:LIST_LIMIT]:
            d = item.data
            self.say(f"    {item.path}:{d['line']}  {d['category']}  rule {d['rule']}  "
                     f"confidence {d['confidence']}")
            self.say(f"      line: {d['excerpt'].strip()}")
        if len(report.new) > LIST_LIMIT:
            self.say(f"    ... and {len(report.new) - LIST_LIMIT} more")
        for path, line, why in report.duplicates[:LIST_LIMIT]:
            self.say(f"    not proposed again {path}:{line}  [{why}]")
        if report.skipped:
            self.say("  skipped (not read):")
            for path, why in sorted(report.skipped.items())[:LIST_LIMIT]:
                self.say(f"    {path}  [{why}]")
        self.check["fact proposals"] = (f"{len(report.new)} new rule-detected fact(s) "
                                        f"from {len(report.read)} file(s)")
        if not report.new:
            self.say("  No new fact proposals; nothing to queue.")
            self.checklist("preview closures")
            return
        self.checklist(f"queue {len(report.new)} fact proposal(s) for review")
        if not self.choose("fact queueing",
                           f"Queue these {len(report.new)} fact proposal(s) for review? They "
                           "become pending review items; a fact is stored only when you "
                           "approve it."):
            self.check["fact proposals"] += "; not queued"
            return
        committed = run_facts(self.policy, self.source.id, commit=True)
        self.saved.append(f"queued {len(committed.new)} fact proposal(s)")
        self.check["fact proposals"] += f"; {len(committed.new)} queued for review"
        if ({(i.path, i.data["line"]) for i in committed.new}
                != {(i.path, i.data["line"]) for i in report.new}):
            self.say("  Note: files changed between the preview and the queueing; the queue "
                     "holds what was found at queueing time.")
        self.say(f"  Queued {len(committed.new)} fact proposal(s). Approve or reject each with "
                 "kaguya item ID.")

    # --- stage 5: closures ----------------------------------------------------------

    def closure_stage(self) -> None:
        self.say("")
        self.say("Closure preview (dry run: nothing queued, nothing completed)")
        live = [c for c in self.store.commitments()
                if c.source_id == self.source.id and c.state in CommitmentState.LIVE]
        if not live:
            self.say("  No open commitments come from this source; nothing to check.")
            self.check["possible closures"] = "none (no open commitments from this source)"
            return
        report = run_closures(self.policy, self.source.id, commit=False)
        self.say(f"  checked {len(live)} commitment(s); still present: "
                 f"{len(report.still_present)}; possible closures: {len(report.proposals)}; "
                 f"duplicates: {len(report.duplicates)}; skipped: {len(report.skipped)}")
        for item in report.proposals:
            d = item.data
            where = (f"{item.path}:{d['evidence_line']}" if d.get("evidence_line")
                     else f"{item.path} (no matching line)")
            self.say(f"    {d['commitment_id'][:8]}  {d['closure_kind']}: {d['commitment_title']}")
            self.say(f"      {d['explanation']}; {where}")
        for cid, why in sorted(report.skipped.items()):
            self.say(f"    skipped {cid[:8]}  [{why}]")
        self.check["possible closures"] = f"{len(report.proposals)} suggestion(s)"
        if not report.proposals:
            return
        self.checklist(f"queue {len(report.proposals)} closure suggestion(s) for review")
        if not self.choose("closure queueing",
                           f"Queue these {len(report.proposals)} closure suggestion(s)? "
                           "Nothing is completed; each needs your approval."):
            self.check["possible closures"] += "; not queued"
            return
        committed = run_closures(self.policy, self.source.id, commit=True)
        self.saved.append(f"queued {len(committed.proposals)} closure suggestion(s)")
        self.check["possible closures"] += f"; {len(committed.proposals)} queued for review"
        self.say(f"  Queued {len(committed.proposals)} suggestion(s). Approving one completes "
                 "its commitment; rejecting keeps it open.")


# --- the same stages one at a time, for the command center (Milestone 12) ------------------
#
# The desktop runs a refresh as separate steps: a stage preview (the core's own dry run,
# which reads only what that stage reads and writes only the core's read audit entry),
# then a confirmed commit through the automation dispatcher. The preview's digest is bound
# to the prepared action, and ``commit_stage`` repeats the dry run first: if the source no
# longer gives the same result, the commit is refused as stale and nothing is saved.

STAGES = ("index", "files", "candidates", "facts", "closures")
STAGE_INFO = {
    "index": ("Index", "Hashes and scans every non-excluded file in this folder, locally; "
              "contents are discarded.",
              "Queues the file changes for review and saves the file list with sizes and "
              "hashes (no contents)."),
    "files": ("File approval", "Reads nothing: it uses the files already queued for review.",
              "Approves the pending file items as memory (path, size, time, hash). Approved "
              "Markdown becomes eligible for rule extraction."),
    "candidates": ("Proposed commitments", "Reads approved, unchanged, scanner-clean Markdown "
                   "only.", "Queues the candidates for review. None becomes a commitment "
                   "until you approve it."),
    "facts": ("Proposed facts", "Reads approved, unchanged, scanner-clean Markdown only.",
              "Queues the fact proposals for review. A fact is stored only when you approve "
              "it."),
    "closures": ("Possible closures", "Reads the files of this source's live commitments.",
                 "Queues closure suggestions for review. Nothing is completed."),
}


class StalePreview(KaguyaError):
    """The source no longer gives the result that was previewed; nothing was saved."""


def _digest(rows) -> str:
    import hashlib
    text = "\n".join("\x1f".join(str(x) for x in row) for row in sorted(rows, key=repr))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def scope(policy: SourcePolicy, path: str) -> Dict[str, object]:
    """What approving ``path`` means. Reads nothing: not even a stat of the folder."""
    from .permissions import unsafe_root_reason
    raw = (path or "").strip()
    folder = normalize(raw) if raw else ""
    name = os.path.basename(folder.rstrip(os.sep)) or folder
    existing = next((s for s in policy.sources() if s.path == folder), None)
    if not raw:
        problem = "name a folder"
    elif not (raw.startswith(os.sep) or raw.startswith("~")):
        problem = "give the full folder path (starting with / or ~)"
    else:
        reason = unsafe_root_reason(folder)
        problem = (f"cannot be approved: {reason}" if reason
                   else overlap_problem(policy, folder))
    return {"folder": folder, "name": name,
            "approved": existing.id if existing else None, "problem": problem,
            "will_read": "after approval, and only when you start a refresh: every "
                         "non-excluded file in this folder and its subfolders, locally, to "
                         "hash it and scan it for secrets; contents are discarded",
            "will_not_read": "anything outside this folder, excluded or locked items (hidden "
                             "folders such as .obsidian, keys, .env), symbolic links",
            "approval_reads": "nothing: approving only records the folder (it checks that "
                              "the folder exists when you confirm)",
            "data_directory": str(policy.store.data_dir)}


def _index(policy, source) -> Tuple[Dict[str, object], str, int]:
    report = run_index(policy, source.id, commit=False)
    scan = report.scan
    statuses = file_statuses(policy.store, source.id, scan)
    kinds: Dict[str, int] = {}
    for c in report.changes:
        kinds[c.kind] = kinds.get(c.kind, 0) + 1
    files = [{"path": p, "status": statuses[p], "size": _size(int(m.get("size_bytes", 0))),
              "markdown": p.lower().endswith((".md", ".markdown"))}
             for p, m in sorted(scan.files.items())]
    payload = {
        "files": files[:LIST_LIMIT], "files_total": len(files),
        "size_total": _size(sum(int(m.get("size_bytes", 0)) for m in scan.files.values())),
        "status_counts": {k: sum(v == k for v in statuses.values())
                          for k in ("approved", "changed", "pending", "rejected", "new")},
        "excluded": [{"path": p, "reason": w}
                     for p, w in sorted(scan.excluded_paths.items())[:LIST_LIMIT]],
        "excluded_total": len(scan.excluded_paths),
        "withheld": [{"path": p, "reason": w["reason"]} for p, w in sorted(scan.withheld.items())],
        "changes": {"added": kinds.get("added", 0), "modified": kinds.get("modified", 0),
                    "removed": kinds.get("removed", 0), "unchanged": len(report.unchanged),
                    "first_run": report.first_run},
    }
    digest = _digest([(c.path, c.kind, (c.after or {}).get("sha256")) for c in report.changes]
                     + [("withheld", p) for p in scan.withheld])
    return payload, digest, len(report.changes)


def _files(policy, source) -> Tuple[Dict[str, object], str, int]:
    pending = [i for i in ReviewQueue(policy).list()
               if i.source_id == source.id and i.kind == ItemKind.FILE]
    rows = [{"id": i.id, "short_id": i.id[:8], "change": i.change, "path": i.path}
            for i in pending]
    return ({"items": rows[:LIST_LIMIT], "total": len(rows)},
            _digest([(i.id, i.status, i.data.get("sha256")) for i in pending]), len(pending))


def _candidates(policy, source) -> Tuple[Dict[str, object], str, int]:
    report = run_extraction(policy, source.id, commit=False)
    rows = []
    for item in report.new:
        d = item.data
        due = d.get("due") or (f"'{d['date_text']}' ({d['date_note']})"
                               if d.get("date_text") else None)
        rows.append({"path": item.path, "line": d.get("line"), "rule": d.get("rule"),
                     "confidence": d.get("confidence"), "text": d.get("source_text"),
                     "type": d.get("candidate_type"), "title": d.get("title"), "due": due,
                     "owner": d.get("owner") or "unassigned",
                     "next_action": d.get("next_action")})
    payload = {"items": rows[:LIST_LIMIT], "total": len(rows), "read": len(report.read),
               "found": report.found, "duplicates": len(report.duplicates),
               "skipped": [{"path": p, "reason": w}
                           for p, w in sorted(report.skipped.items())[:LIST_LIMIT]]}
    digest = _digest([(i.path, i.data.get("line"), i.data.get("rule"),
                       i.data.get("source_hash"), i.data.get("title")) for i in report.new])
    return payload, digest, len(report.new)


def _facts(policy, source) -> Tuple[Dict[str, object], str, int]:
    report = run_facts(policy, source.id, commit=False)
    rows = [{"path": i.path, "line": i.data.get("line"), "category": i.data.get("category"),
             "rule": i.data.get("rule"), "confidence": i.data.get("confidence"),
             "text": (i.data.get("excerpt") or "").strip()} for i in report.new]
    payload = {"items": rows[:LIST_LIMIT], "total": len(rows), "read": len(report.read),
               "found": report.found,
               "duplicates": [{"path": p, "line": n, "why": w}
                              for p, n, w in report.duplicates[:LIST_LIMIT]],
               "skipped": [{"path": p, "reason": w}
                           for p, w in sorted(report.skipped.items())[:LIST_LIMIT]]}
    digest = _digest([(i.path, i.data.get("line"), i.data.get("category"), i.data.get("rule"),
                       i.data.get("source_hash"), i.data.get("excerpt")) for i in report.new])
    return payload, digest, len(report.new)


def _closures(policy, source) -> Tuple[Dict[str, object], str, int]:
    live = [c for c in policy.store.commitments()
            if c.source_id == source.id and c.state in CommitmentState.LIVE]
    if not live:  # nothing to check, so nothing is read
        return ({"items": [], "total": 0, "checked": 0,
                 "note": "No open commitments come from this source; nothing to check."},
                _digest([]), 0)
    report = run_closures(policy, source.id, commit=False)
    rows = []
    for item in report.proposals:
        d = item.data
        rows.append({"commitment": d["commitment_id"][:8], "kind": d["closure_kind"],
                     "title": d["commitment_title"], "explanation": d["explanation"],
                     "where": (f"{item.path}:{d['evidence_line']}" if d.get("evidence_line")
                               else f"{item.path} (no matching line)")})
    payload = {"items": rows[:LIST_LIMIT], "total": len(rows), "checked": len(live),
               "still_present": len(report.still_present),
               "duplicates": len(report.duplicates),
               "skipped": [{"commitment": cid[:8], "reason": w}
                           for cid, w in sorted(report.skipped.items())]}
    digest = _digest([(i.data["commitment_id"], i.data["closure_kind"],
                       i.data.get("evidence_line"), i.data.get("source_hash_now"))
                      for i in report.proposals])
    return payload, digest, len(report.proposals)


_DRY = {"index": _index, "files": _files, "candidates": _candidates, "facts": _facts,
        "closures": _closures}


def _ready(policy: SourcePolicy, source: Source, stage: str) -> None:
    if stage not in STAGES:
        raise RefreshError(f"unknown refresh stage {stage!r}")
    if not policy.store.data_dir.is_dir():
        raise RefreshError(f"Data directory {policy.store.data_dir} does not exist; Kaguya "
                           "does not create it automatically (kaguya init)")
    if not policy.secretary_mode:
        policy.refuse_read(source.path, "secretary mode off (refresh)")
        raise SecretaryModeOff("Secretary Mode is paused: Kaguya reads no source while "
                               "paused. Turn it on to refresh.")
    if not source.enabled:
        raise RefreshError(f"source {source.id[:8]} is disabled; enable it to refresh it")


def preview_stage(policy: SourcePolicy, source: Source, stage: str) -> Dict[str, object]:
    """One stage's dry run, as data. Saves nothing: the queue, snapshot and records are
    untouched; only the core's own read audit entry is written."""
    _ready(policy, source, stage)
    payload, digest, n = _DRY[stage](policy, source)
    label, reads, saves = STAGE_INFO[stage]
    return {"stage": stage, "label": label, "source_id": source.id,
            "source": os.path.basename(source.path.rstrip(os.sep)) or source.path,
            "reads": reads, "saves": saves, "to_save": n, "nothing_to_save": n == 0,
            "digest": digest, "next": STAGES[STAGES.index(stage) + 1]
            if stage != STAGES[-1] else None, **payload}


def commit_stage(policy: SourcePolicy, source: Source, stage: str,
                 digest: str) -> Dict[str, object]:
    """Save exactly what was previewed, or nothing. The dry run is repeated first: a
    different result is refused as stale."""
    _ready(policy, source, stage)
    _, fresh, n = _DRY[stage](policy, source)
    if fresh != (digest or "").strip():
        raise StalePreview(f"the source no longer gives the {STAGE_INFO[stage][0].lower()} "
                           "result you previewed; preview it again")
    if n == 0:
        raise RefreshError("there is nothing to save for this stage")
    if stage == "index":
        saved = len(run_index(policy, source.id, commit=True).queued)
        message = f"Committed the index: {saved} change(s) queued for review."
    elif stage == "files":
        queue = ReviewQueue(policy)
        pending = [i for i in queue.list()
                   if i.source_id == source.id and i.kind == ItemKind.FILE]
        for i in pending:
            queue.approve(i.id)
        saved = len(pending)
        message = f"Approved {saved} file item(s) as memory."
    elif stage == "candidates":
        saved = len(run_extraction(policy, source.id, commit=True).new)
        message = f"Queued {saved} candidate(s) for review. None is a commitment yet."
    elif stage == "facts":
        saved = len(run_facts(policy, source.id, commit=True).new)
        message = f"Queued {saved} fact proposal(s) for review. No fact is stored yet."
    else:
        saved = len(run_closures(policy, source.id, commit=True).proposals)
        message = f"Queued {saved} closure suggestion(s) for review. Nothing was completed."
    if saved != n:
        message += (" Note: files changed between the check and the save; the queue holds "
                    "what was found when saving.")
    return {"message": message, "stage": stage, "saved": saved}
