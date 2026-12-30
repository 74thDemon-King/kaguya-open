"""Minimal command-line interface.

    python3 -m kaguya [--data-dir DIR] COMMAND ...

Data directory: ``--data-dir``, else ``$KAGUYA_DATA_DIR``, else ``~/.kaguya``.

The CLI never scans anything on its own: ``index`` needs the explicit path of
an approved source and is a dry run unless ``--commit`` is given. Errors are
reported as one line without a traceback; set ``KAGUYA_DEBUG=1`` to see one.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path
from typing import List, Optional, TextIO

from .audit import EventType, Outcome
from .briefing import DEFAULT_FOCUS, MAX_FOCUS, SECTIONS, briefing_from_store, resolve_horizon
from .errors import KaguyaError, SourceNotApproved
from .closures import run_closures
from . import actions
from .commitments import CommitmentBook
from .extraction import run_extraction
from .indexer import run_index
from .models import ItemKind, QueueStatus
from .overrides import ExceptionRegistry
from .permissions import SourcePolicy
from .priority import rank
from .projects import ProjectBook
from .refresh import Refresh
from .review import DEFAULT_PURGE, PURGEABLE, ReviewQueue
from .store import Store

LIST_LIMIT = 50
BRIEF_LIMIT = 5  # lines per briefing section unless --all


def default_data_dir() -> Path:
    return Path(os.environ.get("KAGUYA_DATA_DIR") or Path.home() / ".kaguya")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kaguya", description="Kaguya local foundation")
    parser.add_argument("--data-dir", type=Path, help="where Kaguya keeps its records")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create the data directory (Kaguya never creates it for refresh)")
    sub.add_parser("status", help="show secretary mode, sources and queue counts")
    sub.add_parser("sources", help="list approved sources")

    source = sub.add_parser("source", help="approve or change one source")
    source_sub = source.add_subparsers(dest="action", required=True)
    approve = source_sub.add_parser("approve", help="approve one folder (reads nothing)")
    approve.add_argument("path")
    approve.add_argument("--exclude", action="append", default=[], metavar="PATTERN")
    approve.add_argument("--allow", action="append", default=[], metavar="PATTERN",
                         help="lift a default (never a locked) exclusion")
    approve.add_argument("--label", default="")
    for name in ("enable", "disable", "revoke"):
        source_sub.add_parser(name).add_argument("source", help="id, id prefix or path")
    for name in ("exclude", "allow"):
        p = source_sub.add_parser(name, help=f"replace the source's {name} patterns")
        p.add_argument("source")
        p.add_argument("patterns", nargs="*")

    mode = sub.add_parser("mode", help="show or set secretary mode")
    mode.add_argument("state", nargs="?", choices=["on", "off"])

    index = sub.add_parser("index", help="preview (default) or commit an index of one source")
    index.add_argument("path", help="explicit path of an approved source")
    index.add_argument("--commit", action="store_true",
                       help="add changes to the review queue and record the snapshot")

    extract = sub.add_parser(
        "extract", help="preview (default) or queue rule-detected candidates from one source")
    extract.add_argument("path", help="explicit path of an approved source")
    extract.add_argument("--commit", action="store_true",
                         help="add new candidates to the review queue")

    commitments = sub.add_parser(
        "commitments", help="list commitments, ranked with reasons (no source reads)")
    commitments.add_argument("--state", action="append",
                             choices=["proposed", "open", "in_progress", "deferred",
                                      "completed", "rejected", "deleted"],
                             help="default: open, in_progress, deferred (ranked)")
    commitments.add_argument("--why", action="store_true", help="show every ranking reason")

    cm = sub.add_parser("commitment", help="show or change one commitment (no source reads)")
    cm_sub = cm.add_subparsers(dest="action", required=True)
    cm_sub.add_parser("show", help="full provenance, history and priority").add_argument("id")
    for name in ("start", "pause", "resume"):
        q = cm_sub.add_parser(name)
        q.add_argument("id")
        q.add_argument("--reason", default="")
    q = cm_sub.add_parser("complete")
    q.add_argument("id")
    q.add_argument("--note", required=True, help="completion note (required, as everywhere)")
    q = cm_sub.add_parser("reopen")
    q.add_argument("id")
    q.add_argument("--reason", required=True)
    q = cm_sub.add_parser("defer")
    q.add_argument("id")
    q.add_argument("--reason", required=True)
    q.add_argument("--until", metavar="YYYY-MM-DD")
    q = cm_sub.add_parser("edit", help="title, owner, due or next action")
    q.add_argument("id")
    q.add_argument("--title")
    q.add_argument("--owner", help="a name, 'me', or 'none' for unassigned")
    q.add_argument("--due", help="YYYY-MM-DD or 'none'")
    q.add_argument("--next-action")
    q.add_argument("--reason", default="")
    q = cm_sub.add_parser("wait", help="mark as waiting on someone or something")
    q.add_argument("id")
    g = q.add_mutually_exclusive_group(required=True)
    g.add_argument("--on", metavar="TEXT")
    g.add_argument("--clear", action="store_true")
    q.add_argument("--reason", default="")
    q = cm_sub.add_parser("depend", help="set the commitments this one depends on")
    q.add_argument("id")
    g = q.add_mutually_exclusive_group(required=True)
    g.add_argument("--on", nargs="+", metavar="ID")
    g.add_argument("--clear", action="store_true")
    q.add_argument("--reason", default="")
    q = cm_sub.add_parser("importance", help="owner-rated importance")
    q.add_argument("id")
    q.add_argument("level", choices=["high", "normal", "low", "unrated"])
    q.add_argument("--reason", required=True)
    q = cm_sub.add_parser("override", help="pin the priority band, with a reason")
    q.add_argument("id")
    q.add_argument("band", choices=["critical", "high", "normal", "low", "clear"])
    q.add_argument("--reason", required=True)
    q = cm_sub.add_parser("delete", help="delete (asks you to type the id, or --yes)")
    q.add_argument("id")
    q.add_argument("--yes", action="store_true")
    q.add_argument("--reason", default="")

    project = sub.add_parser("project", help="owner-named projects (groups of approved sources)")
    project_sub = project.add_subparsers(dest="action")
    project_sub.add_parser("list")
    q = project_sub.add_parser("add", help="name a project and link approved sources")
    q.add_argument("name")
    q.add_argument("--source", action="append", default=[], metavar="SOURCE",
                   help="approved source id, prefix or path (repeatable)")
    q.add_argument("--stage", help="your word for where the work is")
    q = project_sub.add_parser("stage", help="set or clear (none) the stage")
    q.add_argument("project")
    q.add_argument("stage")
    q = project_sub.add_parser("sources", help="replace the linked sources")
    q.add_argument("project")
    q.add_argument("--source", action="append", default=[], metavar="SOURCE")

    refresh = sub.add_parser(
        "refresh", help="supervised refresh of one source: preview and confirm each stage")
    refresh.add_argument("path", help="explicit path of the source folder (no default)")
    refresh.add_argument("--exclude", action="append", default=[], metavar="PATTERN",
                         help="exclusions, only when this refresh approves a new source")

    brief = sub.add_parser(
        "brief", help="briefing from stored data (no source reads, writes nothing)")
    brief.add_argument("--horizon", type=int, metavar="DAYS",
                       help="due-soon window (default $KAGUYA_BRIEF_HORIZON or 7; 0-90)")
    brief.add_argument("--focus", type=int, default=DEFAULT_FOCUS, metavar="N",
                       help=f"number of focus suggestions (1-{MAX_FOCUS}, default {DEFAULT_FOCUS})")
    brief.add_argument("--date", metavar="YYYY-MM-DD", help="brief as of this date (default today)")
    brief.add_argument("--json", action="store_true", help="machine-readable output")
    brief.add_argument("--all", action="store_true",
                       help=f"list every entry (default: {BRIEF_LIMIT} per section)")

    fact = sub.add_parser("fact", help="reviewed project facts (docs/FACTS.md)")
    fact_sub = fact.add_subparsers(dest="action", required=True)
    q = fact_sub.add_parser("scan", help="preview (default) or queue proposed facts for one source")
    q.add_argument("path", help="explicit path of an approved source")
    q.add_argument("--commit", action="store_true", help="add new proposals to the review queue")
    q = fact_sub.add_parser("list", help="approved facts (provenance; no excerpts)")
    q.add_argument("--project", help="only facts from this project's mapped sources")
    q.add_argument("--all", action="store_true", help="include retired and deleted facts")
    q = fact_sub.add_parser("show", help="one fact with its exact excerpt and history")
    q.add_argument("id")
    q = fact_sub.add_parser("retire", help="mark a fact no longer current (kept as history)")
    q.add_argument("id")
    q.add_argument("--reason", required=True)
    q = fact_sub.add_parser("restore", help="make a retired fact current again")
    q.add_argument("id")
    q.add_argument("--reason", default="")
    q = fact_sub.add_parser("delete", help="delete, leaving a content-free tombstone")
    q.add_argument("id")
    q.add_argument("--yes", action="store_true")
    q.add_argument("--reason", default="")

    st = sub.add_parser("state", help="derived project state and proposals (writes nothing)")
    st.add_argument("project", help="project name or id")
    st.add_argument("--date", metavar="YYYY-MM-DD", help="as of this date (default today)")
    st.add_argument("--json", action="store_true")

    sec = sub.add_parser("secretary", help="secretary initiatives: brief, preview, settings")
    sec_sub = sec.add_subparsers(dest="action", required=True)
    q = sec_sub.add_parser("brief", help="the short daily brief; records delivery if it is on")
    q.add_argument("--date", metavar="YYYY-MM-DD", help="as of this date (a view only)")
    q.add_argument("--json", action="store_true")
    q = sec_sub.add_parser("preview", help="what would be delivered, held or resolved, and "
                                           "why (writes nothing)")
    q.add_argument("--json", action="store_true")
    sec_sub.add_parser("settings", help="show the delivery settings")
    q = sec_sub.add_parser("set", help="change one delivery setting (needs confirmation)")
    q.add_argument("name")
    q.add_argument("value")
    q.add_argument("--yes", action="store_true")
    q = sec_sub.add_parser("ack", help="acknowledge an initiative")
    q.add_argument("id")
    q = sec_sub.add_parser("snooze", help="snooze an initiative with a reason or review time")
    q.add_argument("id")
    q.add_argument("--reason", default="")
    q.add_argument("--until", metavar="YYYY-MM-DD[THH:MM]")
    q = sec_sub.add_parser("dismiss", help="dismiss an initiative with a reason")
    q.add_argument("id")
    q.add_argument("--reason", default="")

    act = sub.add_parser("action", help="registered local actions: list, preview, run, cancel")
    act_sub = act.add_subparsers(dest="action", required=True)
    q = act_sub.add_parser("list", help="action types and the actions available now")
    q.add_argument("--all", action="store_true", help="every available action, not only "
                                                     "the suggested ones")
    q.add_argument("--json", action="store_true")
    q = act_sub.add_parser("preview", help="what an action would do (writes nothing)")
    q.add_argument("id")
    q.add_argument("--reason", default="")
    q.add_argument("--until", default="")
    q.add_argument("--json", action="store_true")
    q = act_sub.add_parser("run", help="run one action after its confirmation")
    q.add_argument("id")
    q.add_argument("--reason", default="")
    q.add_argument("--until", default="")
    q.add_argument("--yes", action="store_true")
    q.add_argument("--json", action="store_true")
    q = act_sub.add_parser("cancel", help="withdraw a proposed action")
    q.add_argument("id")
    q = act_sub.add_parser("tier", help="show or change permission tiers (needs confirmation)")
    q.add_argument("tier", nargs="?", type=int)
    q.add_argument("state", nargs="?", choices=["on", "off"])
    q.add_argument("--yes", action="store_true")
    q = act_sub.add_parser("app", help="the owner-managed application allowlist")
    q.add_argument("op", choices=["list", "allow", "remove"])
    q.add_argument("name", nargs="?")
    q.add_argument("--bundle", metavar="BUNDLE.ID", help="a registered bundle identifier")
    q.add_argument("--yes", action="store_true")

    md = sub.add_parser("model", help="optional local model assistance for Ask (off by "
                                      "default; docs/MODEL.md)")
    md_sub = md.add_subparsers(dest="op", required=True)
    q = md_sub.add_parser("status", help="whether assistance would be used now, and why not")
    q.add_argument("--json", action="store_true")
    for name, text in (("enable", "let a local model interpret and phrase Ask answers "
                                  "(needs confirmation)"),
                       ("disable", "answer every request deterministically (needs "
                                   "confirmation)")):
        q = md_sub.add_parser(name, help=text)
        q.add_argument("--yes", action="store_true")
    q = md_sub.add_parser("provider", help="choose an installed local provider by name")
    q.add_argument("name")
    q.add_argument("--yes", action="store_true")
    q = md_sub.add_parser("timeout", help="seconds a model may take (1 to 30)")
    q.add_argument("seconds")
    q.add_argument("--yes", action="store_true")
    q = md_sub.add_parser("file", help="the .gguf file name in the data directory's models "
                                       "folder (or --clear)")
    q.add_argument("name", nargs="?")
    q.add_argument("--clear", action="store_true")
    q.add_argument("--yes", action="store_true")
    q = md_sub.add_parser("context", help="the model's context in tokens (1024 to 16384)")
    q.add_argument("tokens")
    q.add_argument("--yes", action="store_true")

    vc = sub.add_parser("voice", help="push-to-talk voice: status and settings (off by "
                                      "default; docs/VOICE.md)")
    vc_sub = vc.add_subparsers(dest="op", required=True)
    q = vc_sub.add_parser("status", help="whether voice could be used now, each provider, and "
                                         "macOS's microphone permission (read only)")
    q.add_argument("--json", action="store_true")
    for name, text in (("enable", "allow push-to-talk voice (needs confirmation)"),
                       ("disable", "turn voice off: no microphone, no speech (needs "
                                   "confirmation)")):
        q = vc_sub.add_parser(name, help=text)
        q.add_argument("--yes", action="store_true")
    q = vc_sub.add_parser("stt", help="speech-to-text provider: vosk or none")
    q.add_argument("name")
    q.add_argument("--yes", action="store_true")
    q = vc_sub.add_parser("tts", help="text-to-speech provider: avspeech or none")
    q.add_argument("name")
    q.add_argument("--yes", action="store_true")
    q = vc_sub.add_parser("vosk-model", help="the vosk-model-... folder name in the data "
                                             "directory's models folder (or --clear)")
    q.add_argument("name", nargs="?")
    q.add_argument("--clear", action="store_true")
    q.add_argument("--yes", action="store_true")
    q = vc_sub.add_parser("tts-voice", help="a macOS voice identifier (or --clear for the "
                                            "default en-US voice)")
    q.add_argument("name", nargs="?")
    q.add_argument("--clear", action="store_true")
    q.add_argument("--yes", action="store_true")

    sc = sub.add_parser("screen", help="one-shot screen capture: status, permission, capture")
    sc_sub = sc.add_subparsers(dest="op", required=True)
    q = sc_sub.add_parser("status", help="whether a capture could run now, and why not")
    q.add_argument("--json", action="store_true")
    for name, text in (("enable", "allow one-shot captures (needs confirmation)"),
                       ("disable", "refuse every capture (needs confirmation)")):
        q = sc_sub.add_parser(name, help=text)
        q.add_argument("--yes", action="store_true")
    q = sc_sub.add_parser("display", help="capture the current (main) display, or display N")
    q.add_argument("value", help="current, or a display number")
    q.add_argument("--yes", action="store_true")
    q = sc_sub.add_parser("preview", help="what a capture would do (captures nothing)")
    q.add_argument("--json", action="store_true")
    q = sc_sub.add_parser("capture", help="capture one image now, after your confirmation")
    q.add_argument("--yes", action="store_true")
    q.add_argument("--json", action="store_true")

    pl = sub.add_parser("plan", help="derived plan and ordered next actions (writes nothing)")
    pl.add_argument("project", help="project name or id")
    pl.add_argument("--date", metavar="YYYY-MM-DD", help="as of this date (default today)")
    pl.add_argument("--json", action="store_true")

    ask_p = sub.add_parser("ask", help="ask a question answered from approved data only")
    ask_p.add_argument("text")
    ask_p.add_argument("--context", metavar="ID", help="the commitment or fact you mean by 'this'")
    ask_p.add_argument("--json", action="store_true")

    item = sub.add_parser(
        "item", help="show one commitment or review item and choose an allowed action")
    item.add_argument("id", help="commitment or review-item id (4+ character prefix)")

    closures = sub.add_parser(
        "closures", help="preview (default) or queue proposed closures for one source")
    closures.add_argument("path", help="explicit path of an approved source")
    closures.add_argument("--commit", action="store_true",
                          help="add new closure proposals to the review queue")

    queue = sub.add_parser("queue", help="inspect or decide review-queue items")
    queue_sub = queue.add_subparsers(dest="action")
    lst = queue_sub.add_parser("list")
    lst.add_argument("--status", default="open",
                     choices=["open", "all"] + [
                         QueueStatus.PENDING, QueueStatus.DEFERRED, QueueStatus.APPROVED,
                         QueueStatus.REJECTED, QueueStatus.SUPERSEDED, QueueStatus.WITHDRAWN])
    for name in ("approve", "reject", "defer"):
        decide = queue_sub.add_parser(name)
        decide.add_argument("items", nargs="+", help="item id or prefix")
        if name == "approve":
            decide.add_argument("--next-action", metavar="TEXT",
                                help="next action for a candidate (required for bare deadlines)")
    purge = queue_sub.add_parser(
        "purge", help="remove closed or deferred items (preview unless --yes)")
    purge.add_argument("--status", action="append", choices=list(PURGEABLE),
                       help=f"default: {', '.join(DEFAULT_PURGE)}")
    purge.add_argument("--older-than", type=int, metavar="DAYS")
    purge.add_argument("--yes", action="store_true", help="confirm removal")

    memory = sub.add_parser("memory", help="inspect or delete approved memory")
    memory_sub = memory.add_subparsers(dest="action")
    memory_sub.add_parser("list")
    delete = memory_sub.add_parser("delete", help="delete one approved memory record")
    delete.add_argument("record", help="record id or prefix")
    delete.add_argument("--yes", action="store_true", help="confirm deletion")

    exc = sub.add_parser("exception", help="owner exceptions for scanner-flagged files")
    exc_sub = exc.add_subparsers(dest="action")
    exc_sub.add_parser("list")
    grant = exc_sub.add_parser("grant", help="index one flagged file at one exact hash")
    grant.add_argument("path", help="path of the flagged file")
    grant.add_argument("--sha256", required=True,
                       help="hash shown by the index preview (12+ characters)")
    grant.add_argument("--reason", required=True)
    revoke = exc_sub.add_parser("revoke")
    revoke.add_argument("exception", help="exception id or prefix")
    revoke.add_argument("--reason", default="")

    audit = sub.add_parser("audit", help="show recent audit events")
    audit.add_argument("-n", type=int, default=20, help="number of events")
    audit.add_argument("--verify", action="store_true", help="check the hash chain")
    return parser


class App:
    def __init__(self, data_dir: Path, out: TextIO):
        self.store = Store(data_dir)
        self.policy = SourcePolicy(self.store)
        self.queue = ReviewQueue(self.policy)
        self.book = CommitmentBook(self.policy)
        self.out = out

    def say(self, text: str = "") -> None:
        print(text, file=self.out)

    # --- commands -----------------------------------------------------------

    def status(self, args) -> int:
        sources = self.policy.sources()
        open_items = self.queue.list()
        self.say(f"secretary mode: {'on' if self.policy.secretary_mode else 'off'}")
        self.say(f"sources: {len(sources)} ({sum(s.enabled for s in sources)} enabled)")
        self.say(f"review queue: {len(open_items)} open")
        self.say(f"memory: {len(self.store.context_records())} context records, "
                 f"{len(self.store.commitments())} commitments")
        self.say(f"data dir: {self.store.data_dir}")
        return 0

    def sources(self, args) -> int:
        sources = self.policy.sources()
        if not sources:
            self.say("No approved sources.")
            return 0
        for s in sources:
            state = "enabled" if s.enabled else "disabled"
            self.say(f"{s.id[:8]}  {state:8}  {s.path}")
            if s.exclusions:
                self.say(f"          exclude: {', '.join(s.exclusions)}")
            if s.allow:
                self.say(f"          allow (lifts defaults): {', '.join(s.allow)}")
        return 0

    def source(self, args) -> int:
        if args.action == "approve":
            s = self.policy.approve_source(args.path, args.exclude, args.label, args.allow)
            self.say(f"Approved {s.path} as {s.id[:8]}. Nothing was read.")
            self.say(f"Preview it with: kaguya index {s.path}")
            return 0
        s = self.policy.find(args.source)
        if args.action in ("enable", "disable"):
            self.policy.set_enabled(s.id, args.action == "enable")
            self.say(f"{args.action.capitalize()}d {s.path}.")
        elif args.action == "revoke":
            self.policy.revoke_source(s.id)
            self.say(f"Revoked {s.path}; its snapshot and open queue items were withdrawn.")
        elif args.action == "exclude":
            self.policy.set_exclusions(s.id, args.patterns)
            self.say(f"Exclusions for {s.path}: {', '.join(args.patterns) or '(none)'}")
        elif args.action == "allow":
            self.policy.set_allow(s.id, args.patterns)
            self.say(f"Allow patterns for {s.path}: {', '.join(args.patterns) or '(none)'}")
        return 0

    def mode(self, args) -> int:
        if args.state:
            self.policy.set_secretary_mode(args.state == "on")
        self.say(f"secretary mode: {'on' if self.policy.secretary_mode else 'off'}")
        return 0

    def index(self, args) -> int:
        try:
            source = self.policy.find(args.path if os.sep in args.path else "./" + args.path)
        except SourceNotApproved:
            self.policy.refuse_read(args.path, "index requested for a path that is not an approved source")
            raise
        report = run_index(self.policy, source.id, commit=args.commit)
        scan = report.scan
        label = "Committed index" if args.commit else "Preview (dry run)"
        self.say(f"{label} of {source.path}")
        self.say(f"  indexable files: {len(scan.files)}   excluded: {scan.excluded}   "
                 f"withheld: {len(scan.withheld)}")
        counts = {}
        for c in report.changes:
            counts[c.kind] = counts.get(c.kind, 0) + 1
        self.say(f"  since last commit{' (none yet)' if report.first_run else ''}: "
                 f"added {counts.get('added', 0)}, modified {counts.get('modified', 0)}, "
                 f"removed {counts.get('removed', 0)}, unchanged {len(report.unchanged)}")
        for c in report.changes[:LIST_LIMIT]:
            self.say(f"  {c.kind:9} {c.path}")
        if len(report.changes) > LIST_LIMIT:
            self.say(f"  ... and {len(report.changes) - LIST_LIMIT} more")
        if scan.withheld:
            self.say("  withheld (not indexed, not queued):")
            for path, info in sorted(scan.withheld.items())[:LIST_LIMIT]:
                digest = f"  sha256 {info['sha256'][:16]}" if info.get("sha256") else ""
                self.say(f"    {path}  [{info['reason']}]{digest}")
        applied = sorted(p for p, m in scan.files.items() if "secrets_exception" in m)
        if applied:
            self.say("  indexed under an owner exception: " + ", ".join(applied))
        if args.commit:
            self.say(f"Queued {len(report.queued)} item(s) for review: kaguya queue list")
        else:
            self.say("Nothing was queued or saved. Re-run with --commit to queue "
                     f"{len(report.changes)} item(s) for review.")
        return 0

    def queue_cmd(self, args) -> int:
        action = args.action or "list"
        if action == "purge":
            return self.purge(args)
        if action == "list":
            status = getattr(args, "status", "open")
            statuses = (QueueStatus.OPEN if status == "open"
                        else None if status == "all" else (status,))
            items = self.queue.list(statuses)
            if not items:
                self.say("Review queue is empty.")
                return 0
            for i in items:
                if i.kind == "closure":
                    d = i.data
                    self.say(f"{i.id[:8]}  {i.status:10} closure   {d['closure_kind']:17} "
                             f"commitment {d['commitment_id'][:8]}: {d['commitment_title']}")
                    self.say(f"          {d['explanation']}  [{d['label']}]")
                    continue
                if i.kind == "fact":
                    d = i.data
                    self.say(f"{i.id[:8]}  {i.status:10} fact      {d['category']:10} "
                             f"{i.path}:{d['line']}  {d['text']}")
                    self.say(f"          rule {d['rule']}, confidence {d['confidence']}"
                             f"  [{d['label']}]")
                    continue
                if i.kind == "candidate":
                    d = i.data
                    self.say(f"{i.id[:8]}  {i.status:10} candidate {d['candidate_type']:10} "
                             f"{i.path}:{d['line']}  {d['title']}")
                    self.say(f"          rule {d['rule']}, confidence {d['confidence']}, "
                             f"due {d['due'] or '-'}, owner {d['owner'] or 'unassigned'}"
                             f"  [{d['label']}]")
                    continue
                self.say(f"{i.id[:8]}  {i.status:10} {i.change:9} {i.path}  "
                         f"(source {i.source_id[:8]}, scanned {i.scanned_at[:19]})")
            return 0
        failures = 0
        for ref in args.items:
            try:
                if action == "approve":
                    record = self.queue.approve(ref, getattr(args, "next_action", None))
                    if record.__class__.__name__ == "ProjectFact":
                        where = (f"project {record.project_id[:8]}" if record.project_id
                                 else "source-level (no single mapped project)")
                        self.say(f"Approved {ref}: stored fact {record.id[:8]} with its excerpt "
                                 f"and provenance ({where}).")
                    elif record.__class__.__name__ != "Commitment":
                        self.say(f"Approved {ref}: saved as context record {record.id[:8]}.")
                    elif record.state == "completed":
                        self.say(f"Approved {ref}: commitment {record.id[:8]} is now completed.")
                    else:
                        self.say(f"Approved {ref}: saved as commitment {record.id[:8]}.")
                elif action == "reject":
                    item = self.queue.reject(ref)
                    tail = (" It will not be proposed again for this version of the file."
                            if item.kind == ItemKind.FACT else "")
                    self.say(f"Rejected {ref}: it will not become memory.{tail}")
                else:
                    self.queue.defer(ref)
                    self.say(f"Deferred {ref}.")
            except KaguyaError as exc:
                print(f"kaguya: {exc}", file=sys.stderr)
                failures += 1
        return 2 if failures else 0

    def purge(self, args) -> int:
        statuses = tuple(args.status or DEFAULT_PURGE)
        if not args.yes:
            chosen = self.queue.purge_candidates(statuses, args.older_than)
            self.say(f"Would remove {len(chosen)} queue item(s) with status "
                     f"{', '.join(statuses)}. Approved items and memory are never touched.")
            for i in chosen[:LIST_LIMIT]:
                self.say(f"  {i.id[:8]}  {i.status:10} {i.path}")
            self.say("Nothing was removed. Re-run with --yes to remove them.")
            return 0
        removed = self.queue.purge(statuses, args.older_than, confirmed=True)
        self.say(f"Removed {len(removed)} queue item(s).")
        return 0

    def memory(self, args) -> int:
        if (args.action or "list") == "list":
            records = self.store.context_records()
            if not records:
                self.say("No approved memory.")
            for r in records:
                self.say(f"{r.id[:8]}  {r.change or '-':9} {r.path}  "
                         f"(source {r.source_id[:8]}, approved {str(r.approved_at)[:19]})")
            return 0
        record = self.store.find_context_record(args.record)
        confirmed = args.yes
        if not confirmed and sys.stdin.isatty():
            answer = input(f"Delete memory record {record.id[:8]} ({record.path})? "
                           f"Type {record.id[:8]} to confirm: ")
            confirmed = answer.strip() == record.id[:8]
        if not confirmed:
            self.store.delete_context_record(record.id, confirmed=False)  # audits, raises
        self.store.delete_context_record(record.id, confirmed=True)
        self.say(f"Deleted memory record {record.id[:8]}. "
                 "The audit log records the deletion, not the content.")
        return 0

    def exception(self, args) -> int:
        registry = ExceptionRegistry(self.policy)
        action = args.action or "list"
        if action == "list":
            items = registry.list()
            if not items:
                self.say("No owner exceptions.")
            for e in items:
                self.say(f"{e.id[:8]}  {e.path}  sha256 {e.sha256[:16]}  "
                         f"rules: {', '.join(e.rules)}  reason: {e.reason}")
            return 0
        if action == "grant":
            e = registry.grant(args.path, args.sha256, args.reason)
            self.say(f"Exception {e.id[:8]} granted for {e.path} at sha256 {e.sha256[:16]}. "
                     "It stops applying if the file changes.")
            return 0
        e = registry.revoke(args.exception, args.reason)
        self.say(f"Revoked exception {e.id[:8]} for {e.path}.")
        return 0

    def extract(self, args) -> int:
        try:
            source = self.policy.find(args.path if os.sep in args.path else "./" + args.path)
        except SourceNotApproved:
            self.policy.refuse_read(args.path, "extract requested for a path that is not an approved source")
            raise
        report = run_extraction(self.policy, source.id, commit=args.commit)
        label = "Queued extraction" if args.commit else "Extraction preview (dry run)"
        self.say(f"{label} for {source.path}")
        self.say(f"  files read: {len(report.read)} (approved Markdown only)   "
                 f"candidates found: {report.found}   new: {len(report.new)}   "
                 f"duplicates: {len(report.duplicates)}")
        for item in report.new[:LIST_LIMIT]:
            d = item.data
            due = f"  due {d['due']}" if d["due"] else (
                f"  date '{d['date_text']}' ({d['date_note']})" if d["date_text"] else "")
            owner = f"  owner {d['owner']}" if d["owner"] else "  owner unassigned"
            self.say(f"  {item.path}:{d['line']}  [{d['rule']}] {d['candidate_type']}: "
                     f"{d['title']}{due}{owner}")
        if len(report.new) > LIST_LIMIT:
            self.say(f"  ... and {len(report.new) - LIST_LIMIT} more")
        for path, line, why in report.duplicates[:LIST_LIMIT]:
            self.say(f"  duplicate {path}:{line}  ({why})")
        if report.skipped:
            self.say("  skipped (not read for extraction):")
            for path, reason in sorted(report.skipped.items())[:LIST_LIMIT]:
                self.say(f"    {path}  [{reason}]")
        self.say("  Every candidate is rule-detected, not an approved commitment.")
        if args.commit:
            self.say(f"Queued {len(report.new)} candidate(s): kaguya queue list")
        else:
            self.say("Nothing was queued or saved. Re-run with --commit to queue "
                     f"{len(report.new)} candidate(s) for review.")
        return 0

    # --- reviewed project facts ----------------------------------------------

    def fact(self, args) -> int:
        from .facts import FactBook, approved_versions, evidence, ref, run_facts

        book = FactBook(self.policy)
        if args.action == "scan":
            try:
                source = self.policy.find(args.path if os.sep in args.path else "./" + args.path)
            except SourceNotApproved:
                self.policy.refuse_read(args.path, "fact scan requested for a path that is "
                                        "not an approved source")
                raise
            report = run_facts(self.policy, source.id, commit=args.commit)
            label = "Queued fact proposals" if args.commit else "Fact preview (dry run)"
            self.say(f"{label} for {source.path}")
            self.say(f"  files read: {len(report.read)} (approved, unchanged Markdown only)   "
                     f"facts found: {report.found}   new: {len(report.new)}   "
                     f"duplicates: {len(report.duplicates)}")
            for item in report.new[:LIST_LIMIT]:
                d = item.data
                self.say(f"  {item.path}:{d['line']}  [{d['rule']}] {d['category']}: {d['text']}")
            if len(report.new) > LIST_LIMIT:
                self.say(f"  ... and {len(report.new) - LIST_LIMIT} more")
            for path, line, why in report.duplicates[:LIST_LIMIT]:
                self.say(f"  duplicate {path}:{line}  ({why})")
            if report.skipped:
                self.say("  skipped (not read):")
                for path, reason in sorted(report.skipped.items())[:LIST_LIMIT]:
                    self.say(f"    {path}  [{reason}]")
            self.say("  Every proposal is rule-detected; nothing is stored until you approve it.")
            if args.commit:
                self.say(f"Queued {len(report.new)} proposal(s): kaguya queue list")
            else:
                self.say("Nothing was queued or saved. Re-run with --commit to queue "
                         f"{len(report.new)} proposal(s) for review.")
            return 0
        if args.action == "list":
            facts = book.list(None if args.all else ("active", "retired"))
            if args.project:
                p = ProjectBook(self.policy).get(args.project)
                facts = [f for f in facts if f.source_id in p.source_ids]
            if not facts:
                self.say("No approved facts.")
            versions = approved_versions(self.store)
            for f in sorted(facts, key=lambda f: (f.category, f.source_path, f.line)):
                if f.state == "deleted":
                    self.say(f"{f.id[:8]}  [deleted] {f.category}  (content deleted "
                             f"{str(f.deleted_at)[:10]})")
                    continue
                state = "" if f.state == "active" else f" [{f.state}]"
                self.say(f"{f.id[:8]}  {f.category:9} {f.text}{state}")
                self.say(f"          {ref(evidence(self.policy, 'fact', f, versions))}")
            return 0
        if args.action == "show":
            f = book.get(args.id, include_deleted=True)
            self.say(f"Fact {f.id}  ({f.category}, {f.state})")
            if f.state == "deleted":
                self.say(f"  deleted {str(f.deleted_at)[:19]}; its excerpt, path and line are "
                         "not kept. Approved " + str(f.approved_at)[:10] + f", rule {f.rule}.")
                return 0
            self.say(f"  excerpt: {f.excerpt.strip()}")
            self.say(f"  {ref(evidence(self.policy, 'fact', f))}")
            self.say(f"  rule {f.rule}; confidence {f.confidence}; file sha256 "
                     f"{f.source_hash[:16]}; source {f.source_id[:8]}")
            self.say(f"  project: {f.project_id[:8] if f.project_id else 'none recorded'}")
            for h in f.history:
                self.say(f"  {h['at'][:19]}  {h['action']}"
                         + (f": {h['reason']}" if h.get("reason") else ""))
            return 0
        if args.action == "retire":
            f = book.retire(args.id, args.reason)
            self.say(f"Retired fact {f.id[:8]}. It is kept as history and no longer used "
                     "in answers.")
        elif args.action == "restore":
            f = book.restore(args.id, args.reason)
            self.say(f"Restored fact {f.id[:8]}.")
        else:
            f = book.get(args.id)
            confirmed = args.yes
            if not confirmed and sys.stdin.isatty():
                answer = input(f"Delete fact {f.id[:8]} ({f.category}: {f.text})? "
                               f"Type {f.id[:8]} to confirm: ")
                confirmed = answer.strip() == f.id[:8]
            book.delete(f.id, confirmed=confirmed, reason=args.reason)  # refuses if not
            self.say(f"Deleted fact {f.id[:8]}. A content-free tombstone remains, so it is "
                     "never proposed again; the audit log records the deletion, not the content.")
        return 0

    def state(self, args) -> int:
        """Derived from stored, approved data on request. Opens no source, writes nothing."""
        from .context import context_for_project
        from .proposals import derive_proposals
        from .state import derive_state

        today = date.fromisoformat(args.date) if args.date else date.today()
        project = ProjectBook(self.policy).get(args.project)
        ctx = context_for_project(self.policy, project, today)
        st = derive_state(ctx)
        proposals = derive_proposals(ctx, st)
        if args.json:
            self.say(json.dumps({"state": st.to_dict(),
                                 "proposals": [p.to_dict() for p in proposals],
                                 "excluded": ctx.excluded}, indent=2, sort_keys=True))
            return 0
        self.say(f"{project.name}: {st.overall.value} (confidence {st.confidence.value}; derived "
                 "from approved data, not stored)")
        for name in st.FIELDS[1:]:
            f = getattr(st, name)
            self.say(f"  {name}: {f.value}  ({'; '.join(f.reasons)})")
            for e in f.evidence[:5]:
                self.say(f"      {e.ref}")
        history = st.status_history()
        if len(history) > 1:
            self.say("Status history (every approved status is kept; the newest is current)")
            for h in history:
                label = ("current" if h["role"] == "current"
                         else f"superseded by {h['superseded_by'][:8]}")
                self.say(f"  {label:20} {h['text']}  {h['ref']}")
        self.say("Proposals (nothing changes until you act; each needs your confirmation)")
        if not proposals:
            self.say("  none")
        for p in proposals:
            self.say(f"  {p.id[:8]}  {p.type}: {p.next_action}")
            self.say(f"            {p.explanation}  confidence {p.confidence}"
                     + (f"; via: {p.command}" if p.command else ""))
            for r in p.refs[:3]:
                self.say(f"            {r}")
        if ctx.excluded:
            self.say(f"Excluded: {len(ctx.excluded)} item(s) from revoked or disabled sources (kept stored).")
        return 0

    def secretary(self, args) -> int:
        from . import delivery, initiative as ini

        if args.action == "settings":
            s = delivery.load(self.store)
            self.say("Delivery settings (local only: nothing is sent anywhere, no system "
                     "notifications)")
            for name in delivery.DEFAULTS:
                mark = "" if s[name] == delivery.DEFAULTS[name] else "  (changed by you)"
                self.say(f"  {name}: {delivery.show(s[name])}{mark}")
            self.say("Change one with: kaguya secretary set NAME VALUE (asks to confirm)")
            return 0
        if args.action == "set":
            settings = delivery.Settings(self.policy)
            new = delivery.parse(args.name, args.value)  # refuse a bad value before asking
            old = settings.current()[args.name]
            confirmed = args.yes
            if not confirmed and sys.stdin.isatty():
                answer = input(f"Change {args.name} from {delivery.show(old)} to "
                               f"{delivery.show(new)}? [y/N] ")
                confirmed = answer.strip().lower() in ("y", "yes")
            if not confirmed and not args.yes and sys.stdin.isatty():
                self.say("Cancelled; nothing changed.")
                return 0
            old, new = settings.change(args.name, args.value, confirmed=confirmed)
            self.say(f"Changed {args.name}: {delivery.show(old)} -> {delivery.show(new)} "
                     "(audited).")
            return 0
        if args.action in ("ack", "snooze", "dismiss"):
            life = ini.Lifecycle(self.policy)
            if args.action == "ack":
                i, rec = life.acknowledge(args.id)
                done = "Acknowledged"
            elif args.action == "dismiss":
                i, rec = life.dismiss(args.id, args.reason)
                done = "Dismissed"
            else:
                i, rec = life.snooze(args.id, args.reason, args.until)
                done = f"Snoozed until {rec['snoozed_until'][:16]} UTC:"
            self.say(f"{done} {i.id[:8]} ({i.type}). Only the reminder changed; the "
                     f"{i.subject['kind']} it is about is untouched. It returns if its "
                     "evidence changes.")
            return 0
        today = date.today()
        if getattr(args, "date", None):
            try:
                today = date.fromisoformat(args.date)
            except ValueError:
                raise KaguyaError(f"--date must be YYYY-MM-DD, not {args.date!r}")
        now = ini.local_now()
        if today != now.date():
            now = now.replace(year=today.year, month=today.month, day=today.day)
        ev = ini.evaluate(self.policy, now, today_only=today == date.today())
        if args.action == "preview":
            return self._secretary_preview(ev, args.json)
        b = ini.brief(self.policy, ev, today)
        result = ini.deliver(self.policy, ev)  # records only when delivery may happen
        b["delivered"] = result
        if args.json:
            self.say(json.dumps(b, indent=2, sort_keys=True))
            return 0
        mode = "on" if b["secretary_mode"] else "paused (off)"
        self.say(f"Secretary brief for {b['as_of']} (from stored, approved data; Secretary "
                 f"Mode {mode}; no source was read)")
        self.say(f"  {ini.NOTHING_OBSERVED}")
        f = b["focus"]
        self.say("Recommended focus")
        self.say(f"  {f['title']}: {f['next_action']}  {f['ref'] or ''}".rstrip() if f
                 else "  Nothing you can act on now needs focus.")
        if f:
            self.say(f"     why: {f['reason']}")
        titles = {"urgent": "Urgent", "approaching": "Approaching",
                  "changes": "Meaningful changes", "blockers": "Blockers and conflicts",
                  "follow_ups": "Follow-ups and reviews due"}
        for name, title in titles.items():
            items = b["sections"][name]
            if not items:
                continue
            self.say(title)
            for i in items:
                self.say(f"  {i['id'][:8]}  {i['message']}  {i['evidence'][0] if i['evidence'] else ''}")
                self.say(f"            why: {i['reason']}")
            if b["more"][name]:
                self.say(f"  ... and {b['more'][name]} more (kaguya secretary preview)")
        r = b["review"]
        if any(r.values()):
            self.say("Awaiting your review: " + ", ".join(f"{n} {k}" for k, n in r.items() if n)
                     + " (kaguya queue list)")
        if b["next_step"]:
            n = b["next_step"]
            self.say(f"One next step: {n['text']}"
                     + (f"  (via: {n['command']}; needs your confirmation)" if n["command"]
                        else ""))
        quiet = []
        if b["shown_earlier"]:
            quiet.append(f"{b['shown_earlier']} shown earlier and unchanged")
        if b["suppressed"]:
            quiet.append(f"{b['suppressed']} acknowledged, snoozed or dismissed")
        if b["held"]:
            quiet.append(f"{b['held']} held back")
        if quiet:
            self.say("Not repeated: " + "; ".join(quiet) + " (kaguya secretary preview)")
        self.say(f"Delivery: {b['delivery']}."
                 + (f" Recorded {result['shown']} as shown, {result['resolved']} resolved."
                    if b["can_deliver"] else ""))
        return 0

    def _secretary_preview(self, ev, as_json: bool) -> int:
        """Writes nothing: no record, no setting, no audit event."""
        from . import initiative as ini

        if as_json:
            self.say(json.dumps(ev.to_dict(), indent=2, sort_keys=True))
            return 0
        self.say(f"Secretary preview at {ev.now[:16]} (since {ev.since[:16]}; nothing is "
                 "delivered, recorded or changed)")
        self.say(f"  {ini.NOTHING_OBSERVED}")
        self.say(f"  Delivery: {ev.delivery_note}.")
        self.say(f"Would surface ({len(ev.surfaced)}), in order")
        for i in ev.surfaced:
            mark = "record as shown" if i in ev.deliver else "view only"
            self.say(f"  {i.id[:8]}  [{i.urgency}; confidence {i.confidence}] {i.type}: "
                     f"{i.message}  ({mark})")
            for r in i.reasons:
                self.say(f"            why: {r}")
            for ref in i.refs[:3]:
                self.say(f"            {ref}")
            self.say(f"            next: {i.next_action}  (via: {i.command}; needs your "
                     "confirmation)")
            if i.note:
                self.say(f"            note: {i.note}")
        for title, rows in (("Shown earlier, evidence unchanged",
                             [(i, i.note) for i in ev.open_shown]),
                            ("Held back", ev.held), ("Acknowledged, snoozed or dismissed",
                                                     ev.suppressed)):
            if rows:
                self.say(f"{title} ({len(rows)})")
                for i, why in rows:
                    self.say(f"  {i.id[:8]}  {i.type}: {i.message}  ({why})")
        if ev.resolved:
            self.say(f"Would resolve ({len(ev.resolved)}): their evidence no longer applies")
            for r in ev.resolved:
                self.say(f"  {r['id'][:8]}  {r['type']}")
        return 0

    def _confirmed(self, args, prompt: str) -> Optional[str]:
        """The existing protocol: --yes, or a typed y in a terminal; None if neither."""
        if args.yes:
            return actions.YES
        if sys.stdin.isatty():
            answer = input(f"{prompt} Type y to confirm: ").strip().lower()
            return actions.YES if answer in ("y", "yes") else "no"
        return None

    def _typed(self, args, intent: str, expected: str) -> Optional[str]:
        """The typed id or folder name, for the core to check. --yes is never an answer: it is
        looked at before any prompt, so it gives None, which the core refuses and audits."""
        if getattr(args, "yes", False) or not sys.stdin.isatty():
            return None
        return input(f"{intent} Type {expected} to confirm: ")

    def action(self, args) -> int:
        from . import automation as au

        if args.action == "tier":
            perms = au.Permissions(self.policy)
            if args.tier is None:
                for n, on in au.tiers(self.store).items():
                    self.say(f"  tier {n}: {'on ' if on else 'off'}  {au.TIER_NAMES[n]}")
                return 0
            if args.state is None:
                raise KaguyaError("say on or off: kaguya action tier N on|off")
            confirm = self._confirmed(args, f"Turn tier {args.tier} {args.state}?")
            if confirm == "no":
                self.say("Cancelled; nothing changed.")
                return 0
            old, new = perms.set_tier(args.tier, args.state == "on", confirm == actions.YES)
            self.say(f"Tier {args.tier}: {'on' if old else 'off'} -> {'on' if new else 'off'} "
                     "(audited).")
            return 0
        if args.action == "app":
            perms = au.Permissions(self.policy)
            if args.op == "list":
                apps = au.applications(self.store)
                if not apps:
                    self.say("No applications are allowed (the default). Add one with: "
                             "kaguya action app allow NAME [--bundle ID]")
                for a in apps:
                    self.say(f"  {a['name']}" + (f"  ({a['bundle_id']})" if a.get("bundle_id")
                                                  else ""))
                return 0
            if not args.name:
                raise KaguyaError("name the application: kaguya action app allow NAME")
            verb = "Allow Kaguya to open" if args.op == "allow" else "Remove from the allowlist"
            confirm = self._confirmed(args, f"{verb} {args.name}?")
            if confirm == "no":
                self.say("Cancelled; nothing changed.")
                return 0
            if args.op == "allow":
                perms.allow_app(args.name, args.bundle, confirm == actions.YES)
                self.say(f"Allowed {args.name}. Opening it still needs tier 3 on and your "
                         "confirmation each time (audited).")
            else:
                perms.remove_app(args.name, confirm == actions.YES)
                self.say(f"Removed {args.name} from the allowlist (audited).")
            return 0
        if args.action == "list":
            return self._action_list(args)
        inputs = {"reason": getattr(args, "reason", ""), "until": getattr(args, "until", "")}
        if args.action == "preview":
            p = au.preview(self.policy, args.id, inputs)
            if args.json:
                self.say(json.dumps(p, indent=2, sort_keys=True))
                return 0 if p["ok"] or p.get("type") else 2
            return self._action_preview(p)
        if args.action == "cancel":
            r = au.cancel(self.policy, args.id)
            self.say(r.message)
            return 0 if r.state == "cancelled" else 2
        p = au.preview(self.policy, args.id, inputs)
        confirm = None
        if p.get("ok") and p.get("confirmation", "").startswith("yes") and not p.get(
                "already_done"):
            if not args.json:
                self._action_preview(p)
            confirm = self._confirmed(args, f"{p['intent']}")
        elif p.get("ok") and p.get("confirmation_type") == au.TYPED_ID:
            # Deleting: the typed id, as everywhere else; --yes is not enough.
            if not args.json:
                self._action_preview(p)
            confirm = self._typed(args, p["intent"], p["target"]["id"][:8])
        elif p.get("ok") and p.get("confirmation_type") == au.TYPED_NAME:
            # Approving or revoking a source: the folder's name, typed; --yes is not enough.
            if not args.json:
                self._action_preview(p)
            confirm = self._typed(args, p["intent"], p["target"]["label"])
        r = au.run(self.policy, args.id, inputs, confirm)
        if args.json:
            self.say(json.dumps(r.to_dict(), indent=2, sort_keys=True))
        else:
            self.say(r.message)
            if r.result.get("terminal"):
                self.say(f"  In the terminal: {r.result['terminal']}")
            if r.recovery:
                self.say(f"  Recovery: {r.recovery}")
        return 0 if r.done or r.state == "cancelled" else 2

    def model(self, args) -> int:
        from . import model_policy as mpol

        if args.op == "status":
            st = mpol.status(self.policy)
            if args.json:
                self.say(json.dumps(st, indent=2, sort_keys=True))
                return 0
            labels = {mpol.DISABLED: "disabled", mpol.PAUSED: "paused (Secretary Mode)",
                      mpol.PROVIDER_UNAVAILABLE: "provider unavailable",
                      mpol.NOT_CONFIGURED: "provider configured, no model file set",
                      mpol.MODEL_MISSING: "provider configured, model missing",
                      mpol.MODEL_INVALID: "provider configured, model refused",
                      mpol.READY: "ready"}
            self.say(f"State: {labels[st['state']]}")
            self.say(f"Model assistance: {'on' if st['enabled'] else 'off'}")
            self.say(f"Provider: {st['provider']} ("
                     + ("available" if st["provider_available"] else
                        f"unavailable: {st['provider_reason']}") + ")")
            self.say(f"Model file: {st['model_file'] or 'not set'} (in the data directory's "
                     "models folder; nothing is discovered)")
            self.say(f"Context: {st['context_tokens']} tokens")
            self.say(f"Timeout: {st['timeout_seconds']} seconds")
            self.say(f"Secretary Mode: {'on' if st['secretary_mode'] else 'paused'}")
            if st["active"]:
                self.say("Ask may use the local model to interpret requests and phrase "
                         "grounded answers; every answer is checked against its evidence.")
            else:
                self.say("Ask answers deterministically")
                for why in st["inactive_because"]:
                    self.say(f"  because {why}")
            self.say("Prompts and model output are never stored, logged or audited.")
            return 0
        book = mpol.ModelSettings(self.policy)
        prompt = {"enable": "Let a local model interpret requests and phrase grounded Ask "
                            "answers (the deterministic rules stay authoritative)?",
                  "disable": "Answer every Ask request deterministically?",
                  "provider": f"Use the local provider {getattr(args, 'name', '')}?",
                  "timeout": f"Allow a model {getattr(args, 'seconds', '')} seconds per "
                             "request?",
                  "file": ("Stop using a model file?" if getattr(args, "clear", False) else
                           f"Use the model file models/{getattr(args, 'name', '')}?"),
                  "context": f"Give the model a context of {getattr(args, 'tokens', '')} "
                             "tokens?"}[args.op]
        if args.op == "file" and not args.clear and not args.name:
            raise KaguyaError("name a .gguf file in the models folder, or pass --clear")
        confirm = self._confirmed(args, prompt)
        if confirm == "no":
            self.say("Cancelled; nothing changed.")
            return 0
        ok = confirm == actions.YES
        if args.op in ("enable", "disable"):
            old, new = book.set_enabled(args.op == "enable", ok)
            what = "assistance"
        elif args.op == "provider":
            old, new = book.set_provider(args.name, ok)
            what = "provider"
        elif args.op == "file":
            old, new = book.set_model_file(None if args.clear else args.name, ok)
            what = "file"
        elif args.op == "context":
            old, new = book.set_context(args.tokens, ok)
            what = "context"
        else:
            old, new = book.set_timeout(args.seconds, ok)
            what = "timeout"
        self.say(f"Model {what}: {old} -> {new} (audited).")
        return 0

    def voice(self, args) -> int:
        from . import voice_config as vc

        if args.op == "status":
            st = vc.status(self.policy, microphone=True)
            if args.json:
                self.say(json.dumps(st, indent=2, sort_keys=True, default=str))
                return 0
            self.say(f"Voice: {st['label']} ({st['state']})")
            self.say(f"  {st['sentence']}")
            s = st["settings"]
            self.say(f"Voice setting: {'on' if s['enabled'] else 'off'}")
            self.say(f"Speech to text: {s['stt']}"
                     + (f", model folder models/{s['vosk_model']}" if s["vosk_model"] else
                        ", no model folder set" if s["stt"] == "vosk" else ""))
            self.say(f"Text to speech: {s['tts']}" + (f", voice {s['tts_voice']}" if s["tts_voice"] else ""))
            for role in vc.ROLES:
                r = st["roles"][role]
                self.say(f"{vc.ROLE_NAMES[role]}: {r['provider']} ("
                         + ("available" if r["available"] else f"unavailable: {r['reason']}") + ")")
            words = {"authorized": "allowed", "denied": "refused (System Settings, Privacy & "
                     "Security, Microphone)", "restricted": "restricted on this Mac",
                     "not_determined": "not asked yet (macOS asks the first time you press "
                     "Start Listening)", "unknown": "unknown (the macOS audio bindings are not "
                     "installed)"}
            self.say(f"Microphone permission: {words[st['microphone_permission']]}")
            self.say(f"Secretary Mode: {'on' if st['secretary_mode'] else 'paused'}")
            self.say("Push to talk only: no wake word, no background listening, nothing "
                     "recorded to disk, no transcript or speech kept.")
            return 0
        book = vc.VoiceSettings(self.policy)
        name = getattr(args, "name", "") or ""
        clear = getattr(args, "clear", False)
        prompt = {"enable": "Allow push-to-talk voice (the microphone opens only when you press "
                            "Start Listening)?",
                  "disable": "Turn voice off?",
                  "stt": f"Use the speech-to-text provider {name}?",
                  "tts": f"Use the text-to-speech provider {name}?",
                  "vosk-model": ("Stop using a Vosk model folder?" if clear else
                                 f"Use the Vosk model folder models/{name}?"),
                  "tts-voice": ("Use the default voice?" if clear else f"Use the voice {name}?")}[args.op]
        if args.op in ("vosk-model", "tts-voice") and not clear and not name:
            raise KaguyaError("name it, or pass --clear")
        confirm = self._confirmed(args, prompt)
        if confirm == "no":
            self.say("Cancelled; nothing changed.")
            return 0
        ok = confirm == actions.YES
        if args.op in ("enable", "disable"):
            old, new = book.set_enabled(args.op == "enable", ok)
        elif args.op == "stt":
            old, new = book.set_stt(name, ok)
        elif args.op == "tts":
            old, new = book.set_tts(name, ok)
        elif args.op == "vosk-model":
            old, new = book.set_vosk_model(None if clear else name, ok)
        else:
            old, new = book.set_tts_voice(None if clear else name, ok)
        self.say(f"Voice {args.op}: {old} -> {new} (audited).")
        return 0

    def screen(self, args) -> int:
        from . import automation as au

        if args.op == "status":
            st = au.capture_status(self.policy)
            if args.json:
                self.say(json.dumps(st, indent=2, sort_keys=True))
                return 0
            self.say(f"Secretary Mode: {'on' if st['secretary_mode'] else 'paused'}")
            self.say(f"Screen access: {'on' if st['screen_access'] else 'off'}")
            self.say(f"Display: {st['display_label']}")
            self.say(f"Tier 3 (local environment access): {'on' if st['tier_3'] else 'off'}")
            self.say(f"Confirmation: required for {st['confirmation']}")
            if st["available"]:
                self.say("Capture: available now, one image at a time, after your confirmation")
            else:
                self.say("Capture: unavailable")
                for why in st["unavailable_because"]:
                    self.say(f"  because {why}")
            self.say("Kaguya never captures on a timer, in the background, or without asking.")
            return 0
        perms = au.Permissions(self.policy)
        if args.op in ("enable", "disable", "display"):
            if args.op == "display":
                prompt = f"Capture display {args.value} from now on?"
            else:
                prompt = ("Allow one-shot screen captures (each still needs your confirmation)?"
                          if args.op == "enable" else "Refuse every screen capture?")
            confirm = self._confirmed(args, prompt)
            if confirm == "no":
                self.say("Cancelled; nothing changed.")
                return 0
            if args.op == "display":
                old, new = perms.set_display(args.value, confirm == actions.YES)
            else:
                old, new = perms.set_screen(args.op == "enable", confirm == actions.YES)
            self.say(f"Screen {'display' if args.op == 'display' else 'access'}: {old} -> {new} "
                     "(audited).")
            return 0
        inst = next(i for i in au.instances(self.policy) if i.type == "capture_screen_once")
        p = au.preview(self.policy, inst.id)
        if args.op == "preview":
            if args.json:
                self.say(json.dumps(p, indent=2, sort_keys=True))
                return 0 if p["ok"] else 2
            return self._action_preview(p)
        confirm = None
        if p["ok"]:
            if not args.json:
                self._action_preview(p)
            # asked here, immediately before the capture, every time
            confirm = self._confirmed(args, f"Capture one image of {p['target']['label']} now?")
        r = au.run(self.policy, inst.id, {}, confirm)
        if args.json:
            self.say(json.dumps(r.to_dict(), indent=2, sort_keys=True))
        else:
            self.say(r.message)
            if r.recovery:
                self.say(f"  Recovery: {r.recovery}")
        return 0 if r.done or r.state == "cancelled" else 2

    def _action_preview(self, p) -> int:
        if not p.get("type"):
            self.say(f"No action: {p['problem']}")
            return 2
        self.say(f"Preview {p['id']}: {p['intent']}  (writes nothing)")
        t = p["target"]
        self.say(f"  affects: {t['kind']} {t['label']}"
                 + (f" (now {t['state']})" if t.get("state") else ""))
        for w in p["why"]:
            self.say(f"  why: {w}")
        for e in p["evidence"]:
            self.say(f"  {e}")
        self.say(f"  tier {p['tier']} ({p['tier_name']}); risk {p['risk']}; "
                 + ("reversible: " if p["reversible"] else "not reversible: ") + p["reversal"])
        self.say(f"  confirmation: {p['confirmation']}")
        if p["already_done"]:
            self.say("  already done: running it again changes nothing")
        for prob in p["problems"]:
            self.say(f"  cannot run now: {prob}")
        self.say(f"  to run: {p['command']}")
        return 0 if p["ok"] else 2

    def _action_list(self, args) -> int:
        from . import automation as au
        from .planning import plan_for_project

        tiers = au.tiers(self.store)
        suggested = []
        today = date.today()
        for p in sorted(self.store.projects(), key=lambda p: p.name.lower()):
            plan = plan_for_project(self.policy, p, today, execution=True)
            for a, x in zip(plan.actions, plan.execution):
                if x["category"] == "executable":
                    suggested.append((x["action_id"], f"{p.name}: {a.text}", "plan"))
        every = au.instances(self.policy)
        for i in every:
            if i.type == "initiative.acknowledge" and i.state in ("proposed", "shown"):
                suggested.append((i.id, f"acknowledge: {i.target_label}", "initiative"))
        if args.json:
            self.say(json.dumps({"types": [t.to_dict() for t in au.REGISTRY.values()],
                                 "tiers": {str(k): v for k, v in tiers.items()},
                                 "suggested": [{"id": a, "label": b, "from": c}
                                               for a, b, c in suggested],
                                 "available": [{"id": i.id, "type": i.type,
                                                "target_kind": i.target_kind,
                                                "target_id": i.target_id} for i in every]
                                 if args.all else None}, indent=2, sort_keys=True))
            return 0
        self.say("Action types (nothing runs without its preview and confirmation)")
        for t in au.REGISTRY.values():
            state = "on" if tiers.get(t.tier) else "off"
            self.say(f"  {t.type:24} tier {t.tier} ({state}); risk {t.risk}; "
                     f"{'reversible' if t.reversible else 'not reversible'}  {t.name}")
        self.say("  tier 4 (external or screen actions) is reserved and always refused")
        self.say("Suggested now")
        if not suggested:
            self.say("  none")
        for a, b, c in suggested:
            self.say(f"  {a}  {b}  (from {c}; kaguya action preview {a})")
        if args.all:
            self.say("Available now")
            for i in every:
                self.say(f"  {i.id}  {i.type:24} {i.target_kind} {i.target_label}")
        return 0

    def plan(self, args) -> int:
        """Derived from stored, approved data on request. Opens no source, writes nothing."""
        from .planning import plan_for_project

        today = date.fromisoformat(args.date) if args.date else date.today()
        project = ProjectBook(self.policy).get(args.project)
        plan = plan_for_project(self.policy, project, today, execution=True)
        if args.json:
            self.say(json.dumps(plan.to_dict(), indent=2, sort_keys=True))
            return 0
        st = plan.state
        self.say(f"Plan for {project.name} on {plan.on} (derived from approved data, not "
                 "stored; nothing changes until you act)")

        def field(name, f, refs=3):
            self.say(f"  {name}: {f.value}  ({'; '.join(f.reasons)})")
            for e in f.evidence[:refs]:
                self.say(f"      {e.ref}")

        field("goal", plan.goal)
        field("state", st.overall, 0)
        field("status", st.status)
        self.say(f"  confidence: {st.confidence.value}  ({'; '.join(st.confidence.reasons)})")
        self.say(f"  open work: {len(plan.open)}")
        for e in plan.open:
            self.say(f"      {e.id[:8]}  {e.obj.state:11} {e.obj.title}  {e.ref}")
        self.say(f"  dependencies: {len(plan.dependencies) or 'none'}")
        for d in plan.dependencies:
            self.say(f"      {d['title']} depends on {d['depends_on_title']} "
                     f"({d['dependency_state']})  {d['ref']}")
        for name in ("blockers", "waiting", "progress", "stale", "conflicts", "missing"):
            field(name, getattr(st, name))
        self.say("Next actions, in order (each needs your confirmation)")
        if not plan.actions:
            self.say(f"  no safe next action: {plan.no_action}")
        for i, a in enumerate(plan.actions, 1):
            self.say(f"  {i}. {a.id[:8]}  {a.text}")
            self.say(f"       {a.kind}; effort {a.effort}; urgency {a.urgency}; "
                     f"confidence {a.confidence}; state {a.state}")
            for r in a.reasons:
                self.say(f"       why: {r}")
            for r in a.refs:
                self.say(f"       {r}")
            self.say(f"       via: {a.command}  (requires your confirmation)")
            if i - 1 < len(plan.execution):
                x = plan.execution[i - 1]
                how = {"executable": f"executable: kaguya action run {x.get('action_id')}",
                       "owner_confirmation_required": "owner confirmation required",
                       "unsupported": "unsupported now", "informational": "informational"}
                self.say(f"       execution: {how[x['category']]} ({x['why']})")
        if plan.held:
            self.say("Held back (not suggested)")
            for h in plan.held:
                self.say(f"  {h['title']}: {h['why']}  {h['ref']}")
        self.say("Proposals (derived; each names the command or decision it needs)")
        if not plan.proposals:
            self.say("  none")
        for p in plan.proposals:
            self.say(f"  {p.id[:8]}  {p.type}: {p.next_action}")
            self.say(f"            {p.explanation}  confidence {p.confidence}"
                     + (f"; via: {p.command}" if p.command else ""))
            for r in p.refs[:3]:
                self.say(f"            {r}")
        if plan.excluded:
            self.say(f"Excluded: {plan.excluded} item(s) from revoked or disabled sources "
                     "(kept stored).")
        return 0

    def ask(self, args) -> int:
        from . import ask

        r = ask.respond(self.policy, args.text, args.context)
        if args.json:
            self.say(json.dumps(r, indent=2, sort_keys=True))
            return 0
        self.say(r["answer"])
        mode = (r.get("assistance") or {}).get("mode")
        if mode == "model_phrased":
            self.say("  (worded by the local model from the cited evidence; the deterministic "
                     "answer is in the details)")
        for line in r["context"]:
            self.say(f"  {line}")
        for line in r["details"]:
            self.say(f"    {line}")
        for o in r["options"]:
            self.say(f"  option: {o['label']}  (kaguya ask \"{o['request']}\")")
        return 0

    def commitments(self, args) -> int:
        states = args.state or ["open", "in_progress", "deferred"]
        shown = 0
        live = [st for st in states if st in ("open", "in_progress", "deferred")]
        if live:
            from .standing import Standing
            standing = Standing(self.store)
            ranked = [r for r in rank(self.book.all()) if r.commitment.state in live]
            for r in ranked:
                c = r.commitment
                note = standing.check(c)[1]
                mark = (f"  [{note}; not used in briefings or answers]"
                        if note in ("source no longer approved", "source disabled") else "")
                self.say(f"{r.rank:>2}. {c.id[:8]}  [{r.band}] {c.state:11} {c.title}{mark}")
                self.say(f"      next: {c.next_action}   due {c.due or '-'}   "
                         f"owner {c.owner or 'unassigned'}   urgency: {r.urgency}   "
                         f"importance: {r.importance}")
                reasons = r.reasons[1:] if args.why else r.reasons[1:2] + r.reasons[-1:]
                self.say("      why: " + "; ".join(reasons))
            shown += len(ranked)
        for st in ("completed", "deleted"):
            if st in states:
                for c in self.book.list([st]):
                    when = c.completed_at if st == "completed" else c.deleted_at
                    label = c.title if st == "completed" else "(content deleted)"
                    self.say(f"    {c.id[:8]}  [{st}] {label}  ({str(when)[:19]})")
                    shown += 1
        for st, status in (("proposed", ("pending", "deferred")), ("rejected", ("rejected",))):
            if st in states:
                for i in self.queue.list(status):
                    if i.kind == "candidate":
                        self.say(f"    {i.id[:8]}  [{st}] {i.data['title']}  "
                                 f"({i.path}:{i.data['line']}; review with kaguya queue)")
                        shown += 1
        if not shown:
            self.say("No commitments in the selected states.")
        if live:
            self.say("Priority is a view: it is computed on display and never changes, "
                     "reorders or deletes a stored commitment.")
        return 0

    def commitment(self, args) -> int:
        book, action = self.book, args.action
        if action == "show":
            return self._show_commitment(book.get(args.id, include_deleted=True))
        if action in ("start", "pause", "resume"):
            c = book.transition(args.id, action, args.reason)
        elif action == "complete":
            c = book.complete(args.id, args.note)
        elif action == "reopen":
            c = book.reopen(args.id, args.reason)
        elif action == "defer":
            c = book.defer(args.id, args.reason, args.until)
        elif action == "edit":
            c = book.edit(args.id, args.reason, title=args.title, owner=args.owner,
                          due=args.due, next_action=args.next_action)
        elif action == "wait":
            c = book.set_waiting(args.id, None if args.clear else args.on, args.reason)
        elif action == "depend":
            c = book.set_dependencies(args.id, [] if args.clear else args.on, args.reason)
        elif action == "importance":
            c = book.set_importance(args.id, args.level, args.reason)
        elif action == "override":
            c = book.override_priority(args.id, args.band, args.reason)
        else:
            return self._delete_commitment(args)
        last = c.history[-1]
        self.say(f"{c.id[:8]}: {action} done; state {c.state}; changed "
                 f"{', '.join(sorted(last['changes']))}. Prior values are kept in its history.")
        return 0

    def _delete_commitment(self, args) -> int:
        c = self.book.get(args.id)
        confirmed = args.yes
        if not confirmed and sys.stdin.isatty():
            answer = input(f"Delete commitment {c.id[:8]} ({c.title})? "
                           f"Type {c.id[:8]} to confirm: ")
            confirmed = answer.strip() == c.id[:8]
        self.book.delete(c.id, confirmed=confirmed, reason=args.reason)
        self.say(f"Deleted commitment {c.id[:8]}. A content-free tombstone keeps its id so "
                 "the same source line is not proposed again.")
        return 0

    def _show_commitment(self, c) -> int:
        self.say(f"Commitment {c.id}")
        self.say(f"  state: {c.state}")
        if c.state == "deleted":
            self.say(f"  deleted at {c.deleted_at}; its content was removed.")
            return 0
        for label, value in (("title", c.title), ("next action", c.next_action),
                             ("due", c.due), ("owner", c.owner or "unassigned"),
                             ("waiting on", c.waiting_on),
                             ("depends on", ", ".join(d[:8] for d in c.depends_on)),
                             ("deferred", c.deferred_reason and
                              f"{c.deferred_reason} (until {c.defer_until or '-'})"),
                             ("completed", c.completed_at and
                              f"{c.completed_at[:19]} {c.completion_note or ''}"),
                             ("importance", c.importance and f"{c.importance} ({c.importance_reason})"),
                             ("override", c.priority_override and
                              f"{c.priority_override} ({c.override_reason})")):
            if value:
                self.say(f"  {label}: {value}")
        self.say("  provenance (not editable):")
        self.say(f"    origin {c.origin}; rule {c.rule or '-'}; source {c.source_id}")
        self.say(f"    file {c.source_root}/{c.source_path} line {c.line}")
        self.say(f"    source sha256 {c.source_hash}")
        self.say(f"    source text: {c.source_text}")
        self.say(f"    review item {c.review_item_id}; approved {c.approved_at}")
        from .standing import Standing
        note = Standing(self.store).check(c)[1]
        if note:
            self.say(f"    standing: {note}"
                     + ("; kept for audit and recovery, not used in briefings or answers"
                        if note in ("source no longer approved", "source disabled") else ""))
        ranked = {r.commitment.id: r for r in rank(self.book.all())}
        if c.id in ranked:
            r = ranked[c.id]
            self.say(f"  priority: {r.band} (urgency {r.urgency}; importance {r.importance})")
            for reason in r.reasons:
                self.say(f"    - {reason}")
        else:
            self.say("  priority: not ranked (only open, in-progress and deferred commitments are)")
        self.say("  history:")
        for h in c.history:
            changes = ", ".join(f"{k}: {v[0]!r} -> {v[1]!r}" for k, v in h["changes"].items())
            reason = f"  reason: {h['reason']}" if h.get("reason") else ""
            self.say(f"    {h['at'][:19]}  {h['action']}  {changes}{reason}")
        return 0

    def closures(self, args) -> int:
        try:
            source = self.policy.find(args.path if os.sep in args.path else "./" + args.path)
        except SourceNotApproved:
            self.policy.refuse_read(args.path, "closures requested for a path that is not an approved source")
            raise
        report = run_closures(self.policy, source.id, commit=args.commit)
        label = "Queued closure check" if args.commit else "Closure check preview (dry run)"
        self.say(f"{label} for {source.path}")
        self.say(f"  files read: {len(report.files_read)} (approved Markdown only)   "
                 f"still present: {len(report.still_present)}   "
                 f"proposed closures: {len(report.proposals)}   "
                 f"duplicates: {len(report.duplicates)}   skipped: {len(report.skipped)}")
        for item in report.proposals:
            d = item.data
            where = f"line {d['evidence_line']}" if d["evidence_line"] else "no matching line"
            self.say(f"  {d['commitment_id'][:8]}  {d['closure_kind']}: {d['commitment_title']}"
                     f"  ({d['explanation']}; {item.path} {where})")
        for cid, why in report.duplicates:
            self.say(f"  duplicate {cid[:8]}  ({why})")
        for cid, why in sorted(report.skipped.items()):
            self.say(f"  skipped {cid[:8]}  [{why}]")
        self.say("  Nothing is closed automatically; approve a closure to complete its commitment.")
        if args.commit:
            self.say(f"Queued {len(report.proposals)} closure proposal(s): kaguya queue list")
        else:
            self.say("Nothing was queued or saved. Re-run with --commit to queue "
                     f"{len(report.proposals)} closure proposal(s).")
        return 0

    def project(self, args) -> int:
        book, action = ProjectBook(self.policy), args.action or "list"
        if action == "list":
            projects = book.list()
            if not projects:
                self.say("No projects yet. Create one with: kaguya project add NAME --source SOURCE")
            for p in projects:
                self.say(f"{p.id[:8]}  {p.name}  stage: {p.stage or 'not set'}  "
                         f"sources: {', '.join(s[:8] for s in p.source_ids) or '-'}")
            return 0
        if action == "add":
            p = book.add(args.name, args.source, args.stage)
            self.say(f"Created project {p.id[:8]} ({p.name}).")
        elif action == "stage":
            stage = None if args.stage.strip().lower() == "none" else args.stage
            p = book.set_stage(args.project, stage)
            self.say(f"{p.name}: stage {p.stage or 'not set'}.")
        else:
            p = book.set_sources(args.project, args.source)
            self.say(f"{p.name}: sources {', '.join(s[:8] for s in p.source_ids) or '-'}.")
        return 0

    # --- data directory and supervised refresh ---------------------------------

    def init(self, args) -> int:
        data_dir = self.store.data_dir
        if data_dir.exists():
            self.say(f"Data directory {data_dir} already exists; nothing changed.")
            return 0
        data_dir.mkdir(mode=0o700, parents=True)
        self.store.save_config(False, [])
        self.store.audit.append(EventType.SYSTEM_INITIALIZED, "system", Outcome.SUCCESS,
                                {"data_dir": str(data_dir)})
        self.say(f"Created {data_dir} (owner-only). Secretary mode is off and no source "
                 "is approved.")
        return 0

    def refresh(self, args) -> int:
        """Interactive only: every save needs a typed confirmation."""
        if not sys.stdin.isatty():
            raise KaguyaError("refresh is interactive; run it in a terminal. Nothing was read. "
                              "For scripted dry runs use kaguya index, extract and closures.")
        return Refresh(self.policy, args.path, input, self.say, args.exclude).run()

    # --- briefing -------------------------------------------------------------

    def brief(self, args) -> int:
        """Read stored data only. Opens no source, takes no lock, writes nothing."""
        if args.date:
            try:
                today = date.fromisoformat(args.date)
            except ValueError:
                raise KaguyaError(f"--date must be YYYY-MM-DD, not {args.date!r}")
        else:
            today = date.today()
        b = briefing_from_store(self.store, today, resolve_horizon(args.horizon), args.focus)
        if args.json:
            self.say(json.dumps(b.to_dict(), indent=2, sort_keys=True))
            return 0
        mode = "on" if b.secretary_mode else "off"
        self.say(f"Kaguya briefing for {b.as_of}  (stored data only; secretary mode {mode}; "
                 "no source was read and nothing was changed)")
        titles = {"overdue": "Overdue", "waiting": "Waiting or blocked",
                  "due_soon": f"Due soon (next {b.horizon_days} days)",
                  "deferred": "Deferred: review date reached",
                  "review": "Awaiting your review"}
        for name in SECTIONS:
            lines = b.sections[name]
            self.say("")
            self.say(f"{titles[name]} ({len(lines)})")
            if not lines:
                self.say(f"  {b.empty_message(name)}")
            shown = lines if args.all else lines[:BRIEF_LIMIT]
            for line in shown:
                self._brief_line(line)
            if len(lines) > len(shown):
                more = "kaguya queue list" if name == "review" else "kaguya brief --all"
                self.say(f"  ... and {len(lines) - len(shown)} more ({more})")
            if name == "deferred":
                o = b.other_deferred
                if o["not_yet_due"] or o["no_review_date"]:
                    nxt = f", next review {o['next_review']}" if o["next_review"] else ""
                    self.say(f"  Also deferred: {o['not_yet_due']} not yet due for review{nxt}; "
                             f"{o['no_review_date']} with no review date.")
            if name == "review" and b.files_awaiting_review:
                self.say(f"  Also {b.files_awaiting_review} file change(s) awaiting review "
                         "(kaguya queue list).")
            if name == "review" and b.facts_awaiting_review:
                self.say(f"  Also {b.facts_awaiting_review} proposed fact(s) awaiting review "
                         "(kaguya queue list); not used until you approve them.")
        if b.project_state:
            self.say("")
            self.say(f"Project state (derived from approved data; {len(b.project_state)})")
            shown = b.project_state if args.all else b.project_state[:BRIEF_LIMIT]
            planned = {line.title for line in b.planning}
            for line in shown:
                self.say(f"  {line.title}: {line.reason}  [{line.label}]")
                if line.next_action and line.title not in planned:  # else shown under Plan
                    where = f"  [{line.source}]" if line.source else ""
                    self.say(f"     next: {line.next_action}{where}")
                for note in line.notes:
                    self.say(f"     {note}")
            if len(b.project_state) > len(shown):
                self.say(f"  ... and {len(b.project_state) - len(shown)} more (kaguya brief --all)")
        if b.planning:
            self.say("")
            self.say(f"Plan: one suggested next action per project ({len(b.planning)}; "
                     "derived, nothing changes until you act; details: kaguya plan PROJECT)")
            shown = b.planning if args.all else b.planning[:BRIEF_LIMIT]
            for line in shown:
                if line.next_action:
                    self.say(f"  {line.title}: {line.next_action}  [{line.source}]")
                    self.say(f"     why: {line.reason}")
                else:
                    self.say(f"  {line.title}: {line.reason}")
                for note in line.notes:
                    self.say(f"     {note}")
        if b.facts:
            self.say("")
            self.say(f"Project context: approved blockers and status ({len(b.facts)})")
            shown = b.facts if args.all else b.facts[:BRIEF_LIMIT]
            for line in shown:
                extra = "".join(f" · {n}" for n in line.notes)
                self.say(f"  {line.short_id}  {line.reason.split()[1]}: {line.title}  "
                         f"[{line.source} · {line.label}{extra}]")
            if len(b.facts) > len(shown):
                self.say(f"  ... and {len(b.facts) - len(shown)} more (kaguya brief --all)")
        self.say("")
        self.say("Suggested focus (computed from stored priority; a suggestion, not a change)")
        if not b.focus:
            self.say(f"  {b.empty_message('focus')}")
        for n, line in enumerate(b.focus, start=1):
            where = f"  [{line.source}]" if line.source else ""
            self.say(f"  {n}. {line.short_id}  {line.next_action}{where}")
            self.say(f"     why: {line.reason}")
        self.say("")
        self.say("Act on one entry: kaguya item <id>")
        return 0

    def _brief_line(self, line) -> None:
        where = f"  [{line.source}]" if line.source else ""
        if line.kind == "commitment":
            self.say(f"  {line.short_id}  {line.title}{where}")
            self.say(f"            {line.reason}; owner {line.owner}; next: {line.next_action}")
        else:
            self.say(f"  {line.short_id}  {line.kind}: {line.title}{where}")
            self.say(f"            {line.reason}  [{line.label}]")
        for note in line.notes:
            self.say(f"            also {note}")

    # --- one item, interactively (through kaguya.actions to the dispatcher) ------------------

    HINTS = {"defer": " --reason TEXT [--until DATE]", "reopen": " --reason TEXT",
             "complete": " --note TEXT", "edit": " [--title ...] [--due ...]",
             "wait": " --on TEXT|--clear", "depend": " --on ID...|--clear",
             "importance": " LEVEL --reason TEXT", "override": " BAND --reason TEXT",
             "delete": " [--yes]"}

    def _show_queue_item(self, i) -> None:
        d = i.data
        self.say(f"Review item {i.id}  ({i.kind}, {i.status})")
        if i.kind == ItemKind.CANDIDATE:
            self.say(f"  proposed commitment: {d.get('title')}")
            self.say(f"  source: {i.path}:{d.get('line')}  text: {d.get('source_text')}")
            self.say(f"  rule {d.get('rule')}; due {d.get('due') or '-'}; "
                     f"owner {d.get('owner') or 'unassigned'}; "
                     f"next action: {d.get('next_action') or '(none; you must supply one)'}")
            self.say(f"  [{d.get('label')}]")
        elif i.kind == ItemKind.FACT:
            self.say(f"  proposed {d.get('category')} fact: {d.get('text')}")
            self.say(f"  source: {i.path}:{d.get('line')}  excerpt: {d.get('excerpt', '').strip()}")
            self.say(f"  rule {d.get('rule')}; confidence {d.get('confidence')}; "
                     f"file sha256 {str(d.get('source_hash'))[:12]}")
            self.say(f"  [{d.get('label')}]")
        elif i.kind == ItemKind.CLOSURE:
            self.say(f"  suggests completing commitment {d['commitment_id'][:8]}: "
                     f"{d['commitment_title']}")
            self.say(f"  why: {d['explanation']}")
            self.say(f"  original: {i.path}:{d['original_line']}  {d['original_text']}")
            evidence = (f"{i.path}:{d['evidence_line']}  {d['evidence_text']}"
                        if d.get("evidence_line") else "(no matching line)")
            self.say(f"  now: {evidence}")
            self.say(f"  [{d['label']}]")
        else:
            self.say(f"  file {i.path} ({i.change}); scanned {i.scanned_at[:19]}")

    def item(self, args) -> int:
        kind, obj = actions.resolve(self.policy, args.id)
        if kind == "commitment":
            self._show_commitment(obj)
        else:
            self._show_queue_item(obj)
        offered = actions.describe(kind, obj)
        self.say("")
        if not offered:
            self.say("No actions are allowed for this item in its current state.")
            return 0
        self.say("Allowed actions:")
        short = obj.id[:8]
        for n, a in enumerate(offered, start=1):
            name = a["action"]
            hint = (f"kaguya commitment {name} {short}{self.HINTS.get(name, '')}"
                    if kind == "commitment" else f"kaguya queue {name} {short}")
            self.say(f"  {n}. {name:11} {hint}")
        if not sys.stdin.isatty():
            self.say("Not an interactive terminal, so nothing was changed. "
                     "Run one of the commands above.")
            return 0
        choice = input("Choose a number (Enter to leave unchanged): ").strip()
        if not choice:
            self.say("Nothing changed.")
            return 0
        names = [a["action"] for a in offered]
        if choice.isdigit() and 1 <= int(choice) <= len(offered):
            chosen = offered[int(choice) - 1]
        elif choice in names:
            chosen = offered[names.index(choice)]
        else:
            raise KaguyaError(f"{choice!r} is not one of the allowed actions; nothing changed")
        inputs = {}
        for f in chosen["inputs"]:
            keep = f" [{f['current']}] (Enter keeps)" if f["current"] else ""
            inputs[f["name"]] = input(f"{f['label']}{keep}: ")
        ref = "" if kind == "system" else obj.id
        first = actions.perform(self.policy, kind, ref, chosen["action"], inputs)  # writes nothing
        prompt = first.needs_confirmation
        if prompt["type"] in (actions.TYPED_ID, actions.TYPED_NAME):
            confirm = input(prompt["prompt"] + " ")
        elif input(f"{prompt['prompt']} Type y to confirm: ").strip().lower() in ("y", "yes"):
            confirm = actions.YES
        else:
            self.say("Cancelled; nothing changed.")
            return 0
        result = actions.perform(self.policy, kind, ref, chosen["action"], inputs, confirm,
                                 prompt["action_id"])
        self.say(result.message)
        return 0 if result.done else 2

    def audit(self, args) -> int:
        if args.verify:
            count, head = self.store.audit.verify()
            self.say(f"Audit chain intact: {count} events. Head hash: {head}")
            self.say("Note the head hash somewhere outside Kaguya to detect "
                     "deletion of the newest events later.")
            return 0
        for e in self.store.audit.tail(args.n):
            self.say(f"{e.timestamp[:19]}  {e.event_type:24} {e.outcome:8} {e.source}")
        return 0


def main(argv: Optional[List[str]] = None, out: TextIO = sys.stdout) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    app = App(args.data_dir or default_data_dir(), out)
    handler = {
        "status": app.status, "sources": app.sources, "source": app.source,
        "mode": app.mode, "index": app.index, "extract": app.extract,
        "commitments": app.commitments,
        "commitment": app.commitment, "closures": app.closures,
        "brief": app.brief, "item": app.item, "refresh": app.refresh, "init": app.init,
        "project": app.project, "queue": app.queue_cmd, "audit": app.audit,
        "memory": app.memory, "exception": app.exception,
        "fact": app.fact, "ask": app.ask, "state": app.state, "plan": app.plan,
        "secretary": app.secretary, "action": app.action, "screen": app.screen,
        "model": app.model, "voice": app.voice,
    }[args.command]
    try:
        return handler(args)
    except KaguyaError as exc:
        print(f"kaguya: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # never dump a traceback or file data by default
        if os.environ.get("KAGUYA_DEBUG"):
            raise
        print(f"kaguya: unexpected error ({type(exc).__name__}). "
              "Nothing was sent anywhere. Set KAGUYA_DEBUG=1 for details.", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
