"""Bounded automation: a registry of safe local actions and one dispatcher (Milestone 10).

Kaguya may carry out only the action types registered here, and only through
``run``. There is no shell, no free-form command string and no background
loop: an action runs when the owner runs it, after its preview and the
confirmation it declares.

**Registry.** Each ``ActionType`` declares its stable type, name, risk,
permission tier, target, inputs, preview text, confirmation, whether it can
be undone and how, its executor and the audit event its effect writes.

**Permission tiers** (``tier`` and ``kaguya action tier``):

- 0: read-only derived results (open a Kaguya view or detail). Always on;
- 1: Kaguya's own presentation state (acknowledge, snooze, dismiss an
  initiative). On by default;
- 2: stored Kaguya records (start, defer, complete a commitment; create a
  review proposal). On by default. These are exactly the changes the
  existing confirmed commands already make, so nothing is widened;
- 3: controlled local environment access (Milestone 11): opening an
  application from the owner's allowlist, and one explicitly confirmed screen
  capture, which also needs the separate screen-access setting (off by
  default). Tier 3 is off by default and refused while Secretary Mode is
  paused;
- 4: reserved for external communication and continuous or hidden
  observation. Always refused.

**Action ids** have two parts, ``TTTTTTTT-EEEEEE``: a hash of the type and
target, and a key over the target's current version (state, last change,
file version). A changed target gives a new id, so an id seen in a preview is
refused as stale once its object has changed.

**Protocol** (``preview``, ``run``, ``cancel``): preview writes nothing.
``run`` re-validates the type, inputs, tier, allowlist, target state and
evidence immediately before executing, requires the declared confirmation
(``actions.YES``, the same protocol as the CLI and the desktop), and records
attempted, confirmed, completed, cancelled, refused or failed in the audit log
and the action ledger (``actions.json``), with ids, types, tiers, target ids
and, for applications, the application identifier only. Never titles,
reasons or source text. A completed action is not repeated: running it again
reports that it is already done. A cancelled action is refused until its
target changes. A failure returns a recovery instruction. Each executor makes
one atomic core change, so there are no partial writes.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import launcher
from .audit import EventType, Outcome
from .commitments import EDITABLE, TRANSITIONS
from .delivery import require_data_dir
from .errors import ConfirmationRequired, KaguyaError, RecordNotFound
from .models import CommitmentState as S, ItemKind, QueueItem, QueueStatus, now_iso
from .store import locked

# The confirmation protocol, shared by every interface (``actions`` re-exports these):
YES = "yes"  # every confirmed action: the answer "yes"
TYPED_ID = "typed_id"  # deleting a commitment: the commitment's 8-character id, typed
TYPED_NAME = "typed_name"  # approving or revoking a source: the folder's name, typed
NONE = "none"  # confirmation for tier 0: nothing changes
TYPED_INPUT = "_typed"  # the typed answer, handed to the executor (never an owner input)


@dataclass(frozen=True)
class Field:
    """One input of an action, for forms (desktop) and prompts (CLI)."""
    name: str
    label: str
    required: bool = False
    choices: Tuple[str, ...] = ()
    current: bool = False  # show the item's current value as the default


RISKS = ("none", "low", "medium", "high")
TIER_NAMES = {0: "read-only derived results", 1: "Kaguya's own presentation state",
              2: "stored Kaguya records",
              3: "local environment access: allowlisted applications and one-shot screen "
                 "capture",
              4: "external communication and continuous or hidden observation (reserved; "
                 "always refused)"}
TIER_DEFAULTS = {1: True, 2: True, 3: False}
VIEWS = ("today", "projects", "commitments", "review", "sources", "activity")
VIEW_TERMINAL = {"today": "kaguya brief", "projects": "kaguya project list",
                 "commitments": "kaguya commitments", "review": "kaguya queue list",
                 "sources": "kaguya sources", "activity": "kaguya audit"}
# Ledger states.
ATTEMPTED, CONFIRMED, COMPLETED, CANCELLED, REFUSED, FAILED = (
    "attempted", "confirmed", "completed", "cancelled", "refused", "failed")


class AutomationError(KaguyaError):
    """An action that cannot be offered or run (always with the reason)."""


def _hash(*parts: Any) -> str:
    return hashlib.sha256("\x00".join(str(p) for p in parts).encode("utf-8")).hexdigest()


# --- the registry ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ActionType:
    type: str
    name: str
    risk: str
    tier: int
    target: str  # view | project | commitment | queue | system | initiative | application
    #              | screen | source | folder
    inputs: Tuple[Field, ...]
    preview: str  # what Kaguya intends to do; {label} is the target
    confirmation: str  # YES, TYPED_ID (delete), or NONE for tier 0
    reversible: bool
    reversal: str  # how to undo it, or why it cannot be undone
    executor: Callable[..., Dict[str, Any]]
    audit_event: str  # the event the effect itself writes
    repeatable: bool = False  # safe to run again (navigation, opening an app)
    states: Tuple[str, ...] = ()  # target states it applies to (commitment, queue, system)
    done_state: Optional[str] = None  # target state that means "already done"
    owner_control: bool = False  # reduces access (pause, disable, revoke): never tier-refused
    reads_sources: bool = False  # reads an approved source: refused while Secretary Mode is off

    def to_dict(self) -> Dict[str, Any]:
        return {"type": self.type, "name": self.name, "risk": self.risk, "tier": self.tier,
                "target": self.target,
                "inputs": [{"name": f.name, "label": f.label, "required": f.required}
                           for f in self.inputs],
                "preview": self.preview, "confirmation": self.confirmation,
                "reversible": self.reversible, "reversal": self.reversal,
                "audit_event": self.audit_event, "repeatable": self.repeatable}


def _view(policy, inst, inputs, now=None):
    name = inst.target_id
    return {"navigate": f"view:{name}", "terminal": VIEW_TERMINAL[name],
            "message": f"Open the {name.capitalize()} view: in the desktop it is the "
                       f"{name.capitalize()} tab; in the terminal, {VIEW_TERMINAL[name]}."}


def _project(policy, inst, inputs, now=None):
    return {"navigate": f"project:{inst.target_id}",
            "terminal": f"kaguya plan \"{inst.target_label}\"",
            "message": f"Open project {inst.target_label}: kaguya plan \"{inst.target_label}\"."}


def _commitment_detail(policy, inst, inputs, now=None):
    short = inst.target_id[:8]
    return {"navigate": f"commitment:{inst.target_id}",
            "terminal": f"kaguya commitment show {short}",
            "message": f"Open commitment {short}: kaguya commitment show {short}."}


def _initiative(action):
    def run(policy, inst, inputs, now=None):
        from .initiative import Lifecycle
        life = Lifecycle(policy, now)
        if action == "acknowledge":
            life.acknowledge(inst.target_id)
        elif action == "dismiss":
            life.dismiss(inst.target_id, inputs.get("reason", ""))
        else:
            life.snooze(inst.target_id, inputs.get("reason", ""), inputs.get("until") or None)
        return {"message": f"Initiative {inst.target_id[:8]}: {action} done. Only the "
                           "reminder changed."}
    return run


def _commitment(action):
    """Every commitment change, through ``CommitmentBook`` (which enforces reasons,
    transitions, provenance and audit). The only caller is the dispatcher."""
    def run(policy, inst, inputs, now=None):
        from .commitments import CommitmentBook
        book, cid = CommitmentBook(policy), inst.target_id
        reason = inputs.get("reason", "")
        if action in ("start", "pause", "resume"):
            c = book.transition(cid, action, reason)
        elif action == "defer":
            c = book.defer(cid, reason, inputs.get("until") or None)
        elif action == "complete":
            c = book.complete(cid, reason)
        elif action == "reopen":
            c = book.reopen(cid, reason)
        elif action == "edit":
            c = book.edit(cid, reason, **{k: inputs[k] for k in EDITABLE if inputs.get(k)})
        elif action == "wait":
            on = inputs.get("on", "")
            c = book.set_waiting(cid, None if on.lower() == "clear" else on, reason)
        elif action == "depend":
            on = inputs.get("on", "")
            c = book.set_dependencies(cid, [] if on.lower() == "clear" else on.split(), reason)
        elif action == "importance":
            c = book.set_importance(cid, inputs.get("level", ""), reason)
        else:
            c = book.override_priority(cid, inputs.get("band", ""), reason)
        changed = ", ".join(sorted(c.history[-1].get("changes", {})))
        return {"message": f"{c.id[:8]}: {action} done; state {c.state}; changed {changed}. "
                           "Prior values are kept in its history.",
                "state": c.state, "item": {"id": c.id, "state": c.state}}
    return run


def _delete(policy, inst, inputs, now=None):
    """The core decides: a wrong typed id is refused and audited by CommitmentBook."""
    from .commitments import CommitmentBook
    short = inst.target_id[:8]
    CommitmentBook(policy).delete(inst.target_id,
                                  confirmed=inputs.get(TYPED_INPUT, "").strip() == short,
                                  reason=inputs.get("reason", ""))
    return {"message": f"Deleted commitment {short}. A content-free tombstone keeps its id.",
            "item": {"id": inst.target_id, "state": S.DELETED}}


def _review(action):
    """Approve, reject or defer one Review Queue item, through ``ReviewQueue``."""
    def run(policy, inst, inputs, now=None):
        from .review import ReviewQueue
        queue, short = ReviewQueue(policy), inst.target_id[:8]
        item = next(i for i in policy.store.queue_items() if i.id == inst.target_id)
        if action == "reject":
            queue.reject(item.id)
            return {"message": f"Rejected {short}.", "item": {"id": item.id}}
        if action == "defer":
            queue.defer(item.id)
            return {"message": f"Deferred {short}.", "item": {"id": item.id}}
        record = queue.approve(item.id, (inputs.get("next_action") or "").strip() or None)
        if item.kind == ItemKind.CLOSURE:
            message = f"Approved {short}: commitment {record.id[:8]} is now completed."
        elif item.kind == ItemKind.CANDIDATE:
            message = f"Approved {short}: saved as commitment {record.id[:8]}."
        elif item.kind == ItemKind.FACT:
            message = (f"Approved {short}: stored fact {record.id[:8]} with its excerpt and "
                       "provenance.")
        else:
            message = f"Approved {short}: saved as context record {record.id[:8]}."
        return {"message": message, "item": {"id": record.id}}
    return run


def _secretary(on: bool):
    def run(policy, inst, inputs, now=None):
        policy.set_secretary_mode(on)  # audited by SourcePolicy
        return {"message": f"Secretary Mode is {'on' if on else 'paused'}."}
    return run


def _propose_closure(policy, inst, inputs, now=None):
    from .commitments import CommitmentBook
    from .review import ReviewQueue
    c = CommitmentBook(policy).get(inst.target_id)
    item = QueueItem(
        source_id=c.source_id or "system", source_root=c.source_root or "", path=c.source_path
        or "", change="closure", reason="owner-requested review: proposed through an action",
        scanned_at=now_iso(), run_id=f"action-{inst.id}", kind=ItemKind.CLOSURE,
        data={"commitment_id": c.id, "commitment_title": c.title,
              "closure_kind": "owner_requested",
              "explanation": "you proposed closing it; approve to complete it, reject to keep "
                             "it open",
              "original_line": c.line, "evidence_line": None, "evidence_text": None,
              "source_hash_before": c.source_hash, "source_hash_now": c.source_hash,
              "label": "owner-requested review", "status": "proposed"})
    with policy.store.lock:
        ReviewQueue(policy).add([item])
    return {"message": f"Review proposal {item.id[:8]} added to the Review Queue. Nothing is "
                       f"applied until you approve it (kaguya queue approve {item.id[:8]}).",
            "queue_item": item.id}


def _open_app(policy, inst, inputs, now=None):
    entry = next(a for a in applications(policy.store) if a["name"] == inst.target_id)
    launcher.open_application(entry["name"], entry.get("bundle_id"))
    return {"message": f"Asked macOS to open {entry['name']}.",
            "application": entry.get("bundle_id") or entry["name"]}


def _capture(policy, inst, inputs, now=None):
    """Exactly one capture of the selected display. The image lives only inside the
    ``with`` block, in launcher's temporary folder, and is deleted when it ends.
    Nothing reads, interprets or keeps it in this milestone."""
    # Checked again at the last moment: turning screen access off refuses at once.
    problem = _screen_problem(policy)
    if problem:
        raise AutomationError(problem)
    display = screen_settings(policy.store)["display"]
    with launcher.captured_screen(display):
        pass  # no OCR, no interpretation, no copy: the image is discarded unread
    return {"message": f"Captured one image of {_display_label(display)} and deleted it. "
                       "Nothing was read, interpreted or stored.",
            "display": display}


def _approve_folder(policy, inst, inputs, now=None):
    """``SourcePolicy.approve_source``: the only way a source is created. It reads nothing
    in the folder; it checks only that the folder exists (the core refuses and audits
    unsafe or missing folders)."""
    from .permissions import normalize
    from .refresh import RefreshError, overlap_problem
    path = normalize(inputs.get("path", ""))
    problem = overlap_problem(policy, path)
    if problem:
        raise RefreshError(problem)
    exclusions = inputs.get("exclusions", "").split()
    source = policy.approve_source(path, exclusions)
    return {"message": f"Approved {inst.target_label} as source {source.id[:8]}. Nothing in "
                       "it was read; start a refresh when you want Kaguya to read it.",
            "item": {"id": source.id}}


def _source(action):
    """Enable, disable or revoke an approved source, through ``SourcePolicy``."""
    def run(policy, inst, inputs, now=None):
        sid = inst.target_id
        if action == "revoke":
            policy.revoke_source(sid)
            return {"message": f"Revoked {inst.target_label}: its snapshot and undecided review "
                               "items are gone; stored records from it are excluded."}
        policy.set_enabled(sid, action == "enable")
        return {"message": f"{inst.target_label} is {action}d.",
                "item": {"id": sid, "state": f"{action}d"}}
    return run


def _refresh(stage):
    """One refresh stage, saved only if a fresh dry run still matches the preview."""
    def run(policy, inst, inputs, now=None):
        from .refresh import commit_stage
        return commit_stage(policy, policy.get(inst.target_id), stage, inputs.get("preview", ""))
    return run


_REASON = Field("reason", "Reason (optional)")
_REASON_REQUIRED = Field("reason", "Reason (required)", required=True)
REGISTRY: Dict[str, ActionType] = {a.type: a for a in (
    ActionType("view.open", "Open a Kaguya view", "none", 0, "view", (),
               "Open the {label} view in Kaguya.", NONE, True, "navigation only; nothing "
               "changes", _view, EventType.ACTION_COMPLETED, repeatable=True),
    ActionType("project.open", "Open a project in Kaguya", "none", 0, "project", (),
               "Open project {label} in Kaguya.", NONE, True, "navigation only; nothing "
               "changes", _project, EventType.ACTION_COMPLETED, repeatable=True),
    ActionType("commitment.open", "Open a commitment in Kaguya", "none", 0, "commitment", (),
               "Open commitment {label} in Kaguya.", NONE, True, "navigation only; nothing "
               "changes", _commitment_detail, EventType.ACTION_COMPLETED, repeatable=True,
               states=S.LIVE + (S.COMPLETED,)),
    ActionType("initiative.acknowledge", "Acknowledge an initiative", "low", 1, "initiative",
               (), "Mark the reminder \"{label}\" acknowledged.", YES, True,
               "it returns by itself when its evidence changes", _initiative("acknowledge"),
               EventType.INITIATIVE_CHANGED),
    ActionType("initiative.snooze", "Snooze an initiative", "low", 1, "initiative",
               (Field("reason", "Reason (a reason or a review time is required)"),
                Field("until", "Review time YYYY-MM-DD[THH:MM]")),
               "Snooze the reminder \"{label}\".", YES, True,
               "it returns at its review time", _initiative("snooze"),
               EventType.INITIATIVE_CHANGED),
    ActionType("initiative.dismiss", "Dismiss an initiative", "low", 1, "initiative",
               (_REASON_REQUIRED,), "Dismiss the reminder \"{label}\".", YES, True,
               "it returns by itself when its evidence changes", _initiative("dismiss"),
               EventType.INITIATIVE_CHANGED),
    # Lifecycle transitions: the states come from commitments.TRANSITIONS, so the registry
    # cannot offer a transition the core would refuse, or hide one it allows.
    ActionType("commitment.start", "Start a commitment", "low", 2, "commitment", (_REASON,),
               "Mark commitment {label} in progress.", YES, True,
               "kaguya commitment pause ID", _commitment("start"), EventType.COMMITMENT_CHANGED,
               states=tuple(TRANSITIONS["start"]), done_state=S.IN_PROGRESS),
    ActionType("commitment.pause", "Pause a commitment", "low", 2, "commitment", (_REASON,),
               "Return commitment {label} to open.", YES, True,
               "kaguya commitment start ID", _commitment("pause"), EventType.COMMITMENT_CHANGED,
               states=tuple(TRANSITIONS["pause"])),
    ActionType("commitment.defer", "Defer a commitment", "low", 2, "commitment",
               (_REASON_REQUIRED, Field("until", "Review date YYYY-MM-DD (optional)")),
               "Defer commitment {label}.", YES, True, "kaguya commitment resume ID",
               _commitment("defer"), EventType.COMMITMENT_CHANGED,
               states=tuple(TRANSITIONS["defer"]), done_state=S.DEFERRED),
    ActionType("commitment.resume", "Resume a deferred commitment", "low", 2, "commitment",
               (_REASON,), "End the deferral of commitment {label}.", YES, True,
               "kaguya commitment defer ID --reason TEXT", _commitment("resume"),
               EventType.COMMITMENT_CHANGED, states=tuple(TRANSITIONS["resume"])),
    ActionType("commitment.complete", "Complete a commitment", "medium", 2, "commitment",
               (Field("reason", "Completion note (required)", required=True),),
               "Mark commitment {label} completed.", YES, True,
               "kaguya commitment reopen ID --reason TEXT", _commitment("complete"),
               EventType.COMMITMENT_CHANGED, states=tuple(TRANSITIONS["complete"]),
               done_state=S.COMPLETED),
    ActionType("commitment.reopen", "Reopen a commitment", "low", 2, "commitment",
               (_REASON_REQUIRED,), "Return completed commitment {label} to open.", YES, True,
               "kaguya commitment complete ID --note TEXT", _commitment("reopen"),
               EventType.COMMITMENT_CHANGED, states=tuple(TRANSITIONS["reopen"])),
    # Edits of live commitments (prior values are kept in its history).
    ActionType("commitment.edit", "Edit a commitment", "low", 2, "commitment",
               (Field("title", "Title", current=True),
                Field("owner", "Owner (a name, me, none)", current=True),
                Field("due", "Due YYYY-MM-DD or none", current=True),
                Field("next_action", "Next action", current=True), _REASON),
               "Edit commitment {label}.", YES, True, "edit it back; prior values stay in "
               "its history", _commitment("edit"), EventType.COMMITMENT_CHANGED, states=S.LIVE),
    ActionType("commitment.wait", "Mark what a commitment is waiting on", "low", 2,
               "commitment", (Field("on", "Waiting on (text, or clear)", required=True),
                              _REASON),
               "Set what commitment {label} is waiting on.", YES, True,
               "set it again, or clear it", _commitment("wait"), EventType.COMMITMENT_CHANGED,
               states=S.LIVE),
    ActionType("commitment.depend", "Record a commitment's dependencies", "low", 2,
               "commitment",
               (Field("on", "Commitment ids separated by spaces, or clear", required=True),
                _REASON),
               "Set what commitment {label} depends on.", YES, True,
               "set them again, or clear them", _commitment("depend"),
               EventType.COMMITMENT_CHANGED, states=S.LIVE),
    ActionType("commitment.importance", "Rate a commitment's importance", "low", 2,
               "commitment",
               (Field("level", "Importance", True, ("high", "normal", "low", "unrated")),
                _REASON_REQUIRED),
               "Set your importance rating for commitment {label}.", YES, True,
               "rate it again", _commitment("importance"), EventType.COMMITMENT_CHANGED,
               states=S.LIVE),
    ActionType("commitment.override", "Override a commitment's priority", "low", 2,
               "commitment",
               (Field("band", "Priority", True, ("critical", "high", "normal", "low", "clear")),
                _REASON_REQUIRED),
               "Pin the priority band of commitment {label}.", YES, True,
               "override it again, or clear it", _commitment("override"),
               EventType.COMMITMENT_CHANGED, states=S.LIVE),
    ActionType("commitment.delete", "Delete a commitment", "high", 2, "commitment", (_REASON,),
               "Delete commitment {label}, leaving a content-free tombstone.", TYPED_ID, False,
               "cannot be undone: only the tombstone remains", _delete,
               EventType.COMMITMENT_DELETED, states=S.LIVE + (S.COMPLETED,)),
    # Review Queue decisions.
    ActionType("review.approve", "Approve a review item", "medium", 2, "queue",
               (Field("next_action", "Next action", current=True),),
               "Approve review item {label}.", YES, True,
               "delete or retire what it stored", _review("approve"), EventType.QUEUE_APPROVED,
               states=QueueStatus.OPEN, done_state=QueueStatus.APPROVED),
    ActionType("review.reject", "Reject a review item", "low", 2, "queue", (),
               "Reject review item {label}.", YES, False,
               "a rejection is kept so it is not proposed again", _review("reject"),
               EventType.QUEUE_REJECTED, states=QueueStatus.OPEN,
               done_state=QueueStatus.REJECTED),
    ActionType("review.defer", "Defer a review item", "low", 2, "queue", (),
               "Keep review item {label} for later.", YES, True, "approve or reject it later",
               _review("defer"), EventType.QUEUE_DEFERRED, states=(QueueStatus.PENDING,),
               done_state=QueueStatus.DEFERRED),
    # Secretary Mode: the owner's master switch. Never refused by a tier, so pausing is
    # always possible.
    ActionType("secretary.on", "Turn Secretary Mode on", "medium", 1, "system", (),
               "Turn {label} on: source reads are allowed when you run a refresh.",
               YES, True, "pause it again", _secretary(True), EventType.SECRETARY_MODE_ON,
               states=("off",), done_state="on", owner_control=True),
    ActionType("secretary.off", "Pause Secretary Mode", "low", 1, "system", (),
               "Pause {label}: every source read, capture and application opening is "
               "refused.", YES, True, "turn it on again", _secretary(False),
               EventType.SECRETARY_MODE_OFF, states=("on",), done_state="off",
               owner_control=True),
    ActionType("review.propose_closure", "Propose closing a commitment for review", "low", 2,
               "commitment", (), "Add a closure proposal for commitment {label} to the Review "
               "Queue, without applying it.", YES, True,
               "kaguya queue reject ID (the commitment stays open)", _propose_closure,
               EventType.QUEUE_ADDED, states=S.LIVE),
    # Sources (Milestone 12). Approving and enabling widen what Kaguya may read, so they
    # follow tier 2; disabling and revoking only narrow it, so no tier refuses them.
    ActionType("source.approve", "Approve a folder as a source", "medium", 2, "folder",
               (Field("path", "Folder (full path)", required=True),
                Field("exclusions", "Exclude (patterns separated by spaces, optional)")),
               "Approve the folder {label} as a source. Approving reads nothing in it.",
               TYPED_NAME, True, "revoke it (kaguya source revoke ID)", _approve_folder,
               EventType.SOURCE_APPROVED, states=("new",), done_state="approved"),
    ActionType("source.enable", "Enable a source", "medium", 2, "source", (),
               "Enable source {label}: it can be read again when you start a refresh.", YES,
               True, "disable it again", _source("enable"), EventType.SOURCE_ENABLED,
               states=("disabled",), done_state="enabled"),
    ActionType("source.disable", "Disable a source", "low", 2, "source", (),
               "Disable source {label}: it is never read, and records from it are excluded "
               "until you enable it.", YES, True, "enable it again", _source("disable"),
               EventType.SOURCE_DISABLED, states=("enabled",), done_state="disabled",
               owner_control=True),
    ActionType("source.revoke", "Revoke a source", "high", 2, "source", (),
               "Revoke source {label}: forget its snapshot, exceptions and undecided review "
               "items. Stored records from it are kept but excluded everywhere.", TYPED_NAME,
               False, "cannot be undone: approve the folder again and refresh it",
               _source("revoke"), EventType.SOURCE_REVOKED, states=("enabled", "disabled"),
               owner_control=True),
    # The supervised refresh, one confirmed stage at a time (Milestone 12). Each needs the
    # digest of its own preview; the executor repeats the dry run and refuses a mismatch.
    *(ActionType(f"refresh.{stage}", name, "medium" if stage == "index" else "low", 2,
                 "source", (Field("preview", "Preview digest (from the stage preview)",
                                  required=True),),
                 text, YES, True, undo, _refresh(stage), event, repeatable=True,
                 states=("enabled",), reads_sources=stage != "files")
      for stage, name, text, undo, event in (
          ("index", "Commit a source's index", "Commit the index of {label}: queue its file "
           "changes for review and save the file list with sizes and hashes (no contents).",
           "reject the queued file items", EventType.INDEX_RUN),
          ("files", "Approve a source's pending files", "Approve the pending file items of "
           "{label} as memory (path, size, time and hash only).",
           "revoke the source to forget them", EventType.QUEUE_APPROVED),
          ("candidates", "Queue proposed commitments", "Queue the rule-detected candidates "
           "from {label} for review. None becomes a commitment until you approve it.",
           "reject them in the Review Queue", EventType.EXTRACT_RUN),
          ("facts", "Queue proposed facts", "Queue the rule-detected facts from {label} for "
           "review. A fact is stored only when you approve it.",
           "reject them in the Review Queue", EventType.FACT_RUN),
          ("closures", "Queue closure suggestions", "Queue closure suggestions for {label}'s "
           "commitments. Nothing is completed.", "reject them in the Review Queue",
           EventType.CLOSURES_RUN))),
    ActionType("open_application", "Open an allowlisted application", "medium", 3, "application", (),
               "Open the application {label}.", YES, False,
               "Kaguya cannot close it for you; quit it yourself", _open_app,
               EventType.ACTION_COMPLETED, repeatable=True),
    ActionType("capture_screen_once", "Capture the screen once", "high", 3, "screen", (),
               "Capture one image of {label} now. It is kept only in a private temporary "
               "folder and deleted as soon as the action ends; nothing is read, interpreted "
               "or stored.", YES, False,
               "nothing to undo: the image is deleted when the action ends and nothing is "
               "kept", _capture, EventType.ACTION_COMPLETED, repeatable=True),
)}


# --- permission tiers and the application allowlist (confirmed owner actions) ---------------

def tiers(store) -> Dict[int, bool]:
    stored = store.settings()["permissions"]
    out = {0: True, 4: False}
    for n, default in TIER_DEFAULTS.items():
        value = stored.get(f"tier_{n}")
        out[n] = value if isinstance(value, bool) else default
    return dict(sorted(out.items()))


SCREEN_DEFAULTS = {"enabled": False, "display": "current"}
SCREEN_CONFIRMATION = "every capture"  # fixed: a capture is never confirmed in advance


def screen_settings(store) -> Dict[str, Any]:
    """Screen access (default off) and the display (default the current, main one)."""
    stored = store.settings()["screen"]
    enabled = stored.get("enabled")
    display = stored.get("display", "current")
    return {"enabled": enabled if isinstance(enabled, bool) else False,
            "display": display if launcher.valid_display(display) else "current",
            "confirmation": SCREEN_CONFIRMATION}


def _display_label(display) -> str:
    return "the current (main) display" if display in (None, "current") else f"display {display}"


def _screen_problem(policy) -> Optional[str]:
    if not policy.secretary_mode:
        return "Secretary Mode is paused: Kaguya captures nothing while paused"
    if not screen_settings(policy.store)["enabled"]:
        return "screen access is off (the default); turn it on with kaguya screen enable"
    return None


def capture_status(policy) -> Dict[str, Any]:
    """Read-only: whether a one-shot capture could run now, and why not."""
    s = screen_settings(policy.store)
    reasons = []  # every reason, not only the first
    if not policy.secretary_mode:
        reasons.append("Secretary Mode is paused: Kaguya captures nothing while paused")
    if not tiers(policy.store)[3]:
        reasons.append(f"tier 3 ({TIER_NAMES[3]}) is off; turn it on with kaguya action tier 3 on")
    if not s["enabled"]:
        reasons.append("screen access is off (the default); turn it on with kaguya screen enable")
    return {"secretary_mode": bool(policy.secretary_mode), "screen_access": s["enabled"],
            "display": s["display"], "display_label": _display_label(s["display"]),
            "tier_3": tiers(policy.store)[3], "confirmation": s["confirmation"],
            "available": not reasons, "unavailable_because": reasons}


def applications(store) -> List[Dict[str, str]]:
    return [a for a in store.settings()["applications"]
            if isinstance(a, dict) and launcher.valid_name(a.get("name", ""))
            and (a.get("bundle_id") is None or launcher.valid_bundle(a["bundle_id"]))]


class Permissions:
    """The owner's confirmed changes to tiers and the allowlist. Always audited."""

    def __init__(self, policy):
        self.policy = policy
        self.store = policy.store

    def _gate(self, setting: str, confirmed: bool, why: Optional[str] = None) -> None:
        if why or not confirmed:
            self.store.audit.append(EventType.SETTINGS_REFUSED, "system", Outcome.REFUSED,
                                    {"setting": setting, "reason": why or "not confirmed"})
            if why:
                raise AutomationError(why)
            raise ConfirmationRequired(f"changing {setting} needs your confirmation "
                                       "(answer yes, or pass --yes)")

    def set_tier(self, tier: int, on: bool, confirmed: bool = False) -> Tuple[bool, bool]:
        require_data_dir(self.store)
        return self._set_tier(tier, on, confirmed)

    @locked
    def _set_tier(self, tier: int, on: bool, confirmed: bool) -> Tuple[bool, bool]:
        setting = f"permission.tier_{tier}"
        if tier not in TIER_DEFAULTS:
            self._gate(setting, confirmed, "tier 0 is always on and tier 4 is reserved and "
                                           "always refused; only tiers 1, 2 and 3 can change")
        self._gate(setting, confirmed)
        old = tiers(self.store)[tier]
        perms = self.store.settings()["permissions"]
        perms[f"tier_{tier}"] = bool(on)
        self.store.save_settings(permissions=perms)
        self.store.audit.append(EventType.SETTINGS_CHANGED, "system", Outcome.SUCCESS,
                                {"setting": setting, "from": old, "to": bool(on)})
        return old, bool(on)

    def allow_app(self, name: str, bundle_id: Optional[str] = None,
                  confirmed: bool = False) -> Dict[str, str]:
        require_data_dir(self.store)
        return self._allow_app(name.strip(), (bundle_id or "").strip() or None, confirmed)

    @locked
    def _allow_app(self, name: str, bundle_id: Optional[str], confirmed: bool):
        if not launcher.valid_name(name):
            self._gate("applications", confirmed, "an application name is a plain name such as "
                                                  "Calendar: no paths, no leading dash")
        if bundle_id is not None and not launcher.valid_bundle(bundle_id):
            self._gate("applications", confirmed, "a bundle identifier looks like "
                                                  "com.apple.iCal")
        self._gate("applications", confirmed)
        apps = [a for a in applications(self.store) if a["name"] != name]
        entry = {"name": name, **({"bundle_id": bundle_id} if bundle_id else {})}
        apps.append(entry)
        self.store.save_settings(applications=sorted(apps, key=lambda a: a["name"].lower()))
        self.store.audit.append(EventType.SETTINGS_CHANGED, "system", Outcome.SUCCESS,
                                {"setting": "applications", "added": bundle_id or name})
        return entry

    def set_screen(self, enabled: bool, confirmed: bool = False) -> Tuple[bool, bool]:
        require_data_dir(self.store)
        return self._set_screen({"enabled": bool(enabled)}, "screen.enabled", confirmed)

    def set_display(self, display, confirmed: bool = False):
        require_data_dir(self.store)
        if isinstance(display, str) and display.isdigit():
            display = int(display)
        if not launcher.valid_display(display):
            self._gate("screen.display", confirmed, "the display is current, or a display "
                       f"number from 1 to {launcher.MAX_DISPLAY}")
        return self._set_screen({"display": display}, "screen.display", confirmed)

    @locked
    def _set_screen(self, change: Dict[str, Any], setting: str, confirmed: bool):
        self._gate(setting, confirmed)
        key, value = next(iter(change.items()))
        old = screen_settings(self.store)[key]
        stored = {k: v for k, v in screen_settings(self.store).items() if k in SCREEN_DEFAULTS}
        stored[key] = value
        self.store.save_settings(screen=stored)
        self.store.audit.append(EventType.SETTINGS_CHANGED, "system", Outcome.SUCCESS,
                                {"setting": setting, "from": old, "to": value})
        return old, value

    def remove_app(self, name: str, confirmed: bool = False) -> None:
        require_data_dir(self.store)
        self._remove_app(name.strip(), confirmed)

    @locked
    def _remove_app(self, name: str, confirmed: bool) -> None:
        apps = applications(self.store)
        if all(a["name"] != name for a in apps):
            self._gate("applications", confirmed, f"{name!r} is not on the allowlist")
        self._gate("applications", confirmed)
        self.store.save_settings(applications=[a for a in apps if a["name"] != name])
        self.store.audit.append(EventType.SETTINGS_CHANGED, "system", Outcome.SUCCESS,
                                {"setting": "applications", "removed": name})


# --- action instances ----------------------------------------------------------------------

@dataclass
class Instance:
    type: str
    target_kind: str
    target_id: str
    target_label: str
    version: str  # the target's current version (state, last change, file version)
    why: List[str] = field(default_factory=list)  # why it was proposed
    evidence: List[str] = field(default_factory=list)  # references
    state: Optional[str] = None  # the target's state (commitment, queue, system, initiative)
    standing: Optional[str] = None  # why a record's source no longer stands, if it does not
    problem: Optional[str] = None  # why it cannot run at all (a folder that cannot be approved)
    id: str = ""

    def __post_init__(self):
        self.id = (_hash("action", self.type, self.target_kind, self.target_id)[:8] + "-"
                   + _hash(self.version)[:6])

    @property
    def spec(self) -> ActionType:
        return REGISTRY[self.type]


def inputs_key(inputs: Optional[Dict[str, str]]) -> str:
    """Six hex characters over the inputs exactly as the dispatcher will use them."""
    clean = sorted((k, v.strip()) for k, v in (inputs or {}).items()
                   if v not in (None, "") and k != TYPED_INPUT and v.strip())
    return _hash("inputs", *(f"{k}={v}" for k, v in clean))[:6]


def bind(action_id: str, inputs: Optional[Dict[str, str]]) -> str:
    """A prepared id: the action id plus its inputs. Running it with any other inputs is
    refused, so what was confirmed is exactly what was prepared."""
    return f"{split_id(action_id)[0]}-{inputs_key(inputs)}"


def split_id(action_id: str) -> Tuple[str, str]:
    """(action id, inputs key or "") of ``TTTTTTTT-EEEEEE[-IIIIII]``."""
    parts = action_id.strip().lower().split("-")
    return "-".join(parts[:2]), (parts[2] if len(parts) > 2 else "")


def _folder_id(path: str) -> str:
    return "folder-" + _hash("folder", path)[:16]  # never the path itself: ids are audited


def folder_instance(policy, path: str) -> Instance:
    """Approving one named folder: built from the owner's input, never from a listing."""
    import os
    from .refresh import scope
    sc = scope(policy, path)
    state = "approved" if sc["approved"] else "new"
    return Instance("source.approve", "folder", _folder_id(sc["folder"]), sc["name"],
                    _hash(sc["folder"], sc["approved"]),
                    ["you named this folder"], [sc["folder"]], state, problem=sc["problem"])


def _commitment_version(c, standing: Optional[str] = None) -> str:
    # The source's standing is part of the version: revoking or disabling a source makes
    # an action proposed earlier stale.
    return _hash(c.id, c.state, c.updated_at or c.approved_at, c.due, c.waiting_on,
                 ",".join(c.depends_on), c.source_hash, c.defer_until, standing)


def _queue_label(i) -> str:
    title = i.data.get("title") or i.data.get("commitment_title") or i.path
    return f"{i.id[:8]} ({title})"


def _ref(c, policy) -> str:
    from .facts import evidence, ref
    return ref(evidence(policy, "commitment", c))


def instances(policy, now: Optional[datetime] = None, include_excluded: bool = False,
              initiatives: bool = True) -> List[Instance]:
    """Every action that could run now, from current stored data. Writes nothing.

    By default these are the actions Kaguya *offers* (action list, Ask, planning):
    records from a revoked or disabled source are left out. ``include_excluded``
    adds them, for an action the owner chose on that very record (the desktop or
    ``kaguya item``); the dispatcher looks ids up this way. Their standing is part
    of their version, so an id proposed before the source changed is stale.
    """
    from .initiative import evaluate, local_now
    from .standing import Standing

    store = policy.store
    out: List[Instance] = []
    for v in VIEWS:
        out.append(Instance("view.open", "view", v, v.capitalize(), "view"))
    for p in sorted(store.projects(), key=lambda p: (p.name.lower(), p.id)):
        out.append(Instance("project.open", "project", p.id, p.name,
                            _hash(p.name, ",".join(p.source_ids))))
    standing = Standing(store)
    for c in sorted(store.commitments(), key=lambda c: c.id):
        if not c.is_approved or c.state == S.DELETED:
            continue
        eligible, note = standing.check(c)
        if not eligible and not include_excluded:
            continue  # never offered from a revoked or disabled source
        version, label, ref = (_commitment_version(c, None if eligible else note),
                               f"{c.id[:8]} ({c.title})", _ref(c, policy))
        why = ["an approved commitment, now " + c.state.replace("_", " ")
               + (f", due {c.due}" if c.due else "")
               + (f", waiting on {c.waiting_on}" if c.waiting_on else "")]
        for t, spec in REGISTRY.items():
            if spec.target != "commitment":
                continue
            if c.state in spec.states or c.state == spec.done_state:
                out.append(Instance(t, "commitment", c.id, label, version, why, [ref], c.state,
                                    None if eligible else note))
    for i in sorted(store.queue_items(), key=lambda i: i.id):
        if i.status not in QueueStatus.OPEN:
            continue  # a decided item has no action; a repeat is answered by the ledger
        for t, spec in REGISTRY.items():
            if spec.target == "queue" and (i.status in spec.states
                                           or i.status == spec.done_state):
                out.append(Instance(t, "queue", i.id, _queue_label(i),
                                    _hash(i.id, i.status, i.decided_at),
                                    [f"awaiting your review ({i.kind}, {i.status})"],
                                    [f"{i.path}" + (f":{i.data['line']}" if i.data.get("line")
                                                     else "")], i.status))
    mode = "on" if policy.secretary_mode else "off"
    for t in ("secretary.on", "secretary.off"):
        out.append(Instance(t, "system", "secretary_mode", "Secretary Mode", _hash("mode", mode),
                            ["you asked for it"], [], mode))
    if initiatives:
        ev = evaluate(policy, now or local_now(), today_only=False)
        rows = ev.surfaced + ev.open_shown + [i for i, _ in ev.suppressed]
        # The last decision's time is part of the version: an initiative snoozed, back
        # once its review time passes, and snoozed again is a new request, not a repeat.
        decided = {r["id"]: r.get("updated_at") for r in store.initiative_records()}
        for i in rows:
            for t in ("initiative.acknowledge", "initiative.snooze", "initiative.dismiss"):
                out.append(Instance(t, "initiative", i.id, i.message,
                                    _hash(i.evidence_key, i.state, decided.get(i.id)),
                                    [f"{i.message}: {i.reason}"], i.refs[:3], i.state))
    for src in policy.sources():
        import os
        snap = store.snapshot(src.id)
        state = "enabled" if src.enabled else "disabled"
        version = _hash(src.id, src.enabled, ",".join(src.exclusions), ",".join(src.allow),
                        snap["scanned_at"] if snap else None)
        label = os.path.basename(src.path.rstrip(os.sep)) or src.path
        for t, spec in REGISTRY.items():
            if spec.target == "source" and (state in spec.states or state == spec.done_state):
                out.append(Instance(t, "source", src.id, label, version,
                                    [f"an approved source, {state}"], [src.path], state))
    for a in applications(store):
        out.append(Instance("open_application", "application", a["name"], a["name"],
                            _hash(a["name"], a.get("bundle_id"))))
    scr = screen_settings(store)
    # One capture action; the selected display is its state, so changing it makes an
    # earlier preview stale. Screen access on/off is checked at run time, not versioned.
    out.append(Instance("capture_screen_once", "screen", "screen",
                        _display_label(scr["display"]),
                        _hash("screen", scr["display"]),
                        ["you asked for one capture"],
                        [f"settings: screen access {'on' if scr['enabled'] else 'off'}, "
                         f"{_display_label(scr['display'])}"], str(scr["display"])))
    return out


def find(policy, action_id: str, now: Optional[datetime] = None,
         inputs: Optional[Dict[str, str]] = None) -> Tuple[Optional[Instance], str]:
    """(instance, problem). A full id must match the current version, or it is stale.
    A prepared id may carry a third part, the inputs key, which ``run`` checks."""
    action_id = action_id.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{4,8}(?:-[0-9a-f]{6}(?:-[0-9a-f]{6})?)?", action_id):
        return None, "not an action id (ids look like 1a2b3c4d-5e6f70; see kaguya action list)"
    head, _, version = split_id(action_id)[0].partition("-")
    # Records first (cheap); initiatives are evaluated only if no record matches.
    current = [i for i in instances(policy, now, include_excluded=True, initiatives=False)
               if i.id.startswith(head)]
    if not current and (inputs or {}).get("path"):  # approving a folder the owner named
        folder = folder_instance(policy, inputs["path"])
        current = [folder] if folder.id.startswith(head) else []
    if not current:
        current = [i for i in instances(policy, now, include_excluded=True)
                   if i.id.startswith(head)]
    if not current:
        return None, ("no current action has that id: its object may be gone, no longer "
                      "eligible, or in a state where the action does not apply")
    if len(current) > 1:
        return None, "ambiguous id; use all 8 characters before the dash"
    inst = current[0]
    if version and not inst.id.endswith(version):
        what = "screen settings" if inst.target_kind == "screen" else inst.target_kind
        return inst, (f"stale: the {what} changed since this action was proposed; "
                      f"preview it again (kaguya action preview {inst.id})")
    return inst, ""


def instance_for(policy, type_: str, target_id: str, now: Optional[datetime] = None,
                 include_excluded: bool = False) -> Optional[Instance]:
    return next((i for i in instances(policy, now, include_excluded,
                                      initiatives=REGISTRY[type_].target == "initiative")
                 if i.type == type_ and i.target_id == target_id), None)


# --- preview and the dispatcher ------------------------------------------------------------

def _state_problem(inst: Instance, store=None) -> Tuple[Optional[str], bool]:
    """(problem, already_done) for the target's current state."""
    spec = inst.spec
    if inst.problem and inst.state != spec.done_state:
        return inst.problem, False
    if spec.target == "initiative":
        done = {"initiative.acknowledge": "acknowledged", "initiative.dismiss": "dismissed"}
        return None, inst.state == done.get(spec.type)
    if spec.type == "review.propose_closure" and store is not None and any(
            i.kind == ItemKind.CLOSURE and i.status in QueueStatus.OPEN
            and i.data.get("commitment_id") == inst.target_id for i in store.queue_items()):
        return None, True  # a closure proposal for it is already awaiting review
    if not spec.states:
        return None, False
    if inst.state in spec.states:
        return None, False
    if inst.state == spec.done_state:
        return None, True
    return f"the {spec.target} is {inst.state}; {spec.name.lower()} does not apply", False


def _tier_problem(policy, spec: ActionType) -> Optional[str]:
    if spec.owner_control and spec.tier < 3:
        return None  # Secretary Mode switches: the owner can always pause
    if spec.tier >= 4:
        return f"tier {spec.tier} ({TIER_NAMES[4]}) is not available in this version"
    if not tiers(policy.store).get(spec.tier, False):
        return (f"tier {spec.tier} ({TIER_NAMES[spec.tier]}) is off; turn it on with "
                f"kaguya action tier {spec.tier} on")
    if spec.tier == 3 and not policy.secretary_mode:
        return ("Secretary Mode is paused: Kaguya opens no application and captures nothing "
                "while paused")
    if spec.reads_sources and not policy.secretary_mode:
        return "Secretary Mode is paused: Kaguya reads no source while paused"
    if spec.target == "screen":
        return _screen_problem(policy)
    return None


def _input_problem(spec: ActionType, inputs: Dict[str, str]) -> Optional[str]:
    names = {f.name for f in spec.inputs}
    extra = sorted(k for k, v in inputs.items() if v not in (None, "") and k not in names)
    if extra:
        return f"{spec.type} takes no input named {', '.join(extra)}"
    for f in spec.inputs:
        if f.required and not (inputs.get(f.name) or "").strip():
            # The core's own wording (e.g. "defer requires a reason"), for every interface.
            return f"{spec.type.rsplit('.', 1)[-1]} requires a {f.name.replace('_', ' ')}"
    if spec.type == "initiative.snooze" and not (inputs.get("reason") or inputs.get("until")):
        return "snoozing needs a reason (--reason) or a review time (--until)"
    if spec.type == "commitment.defer" and inputs.get("until"):
        try:
            date.fromisoformat(inputs["until"])
        except ValueError:
            return "--until must be YYYY-MM-DD"
    return None


def permission_problem(policy, inst: Instance) -> Optional[str]:
    """Tier, Secretary Mode and screen access for this action: what the dispatcher checks
    before confirmation, for interfaces that ask for confirmation themselves."""
    return _tier_problem(policy, inst.spec)


def type_problem(policy, type_: str) -> Optional[str]:
    """Why an action type is refused right now whatever its target (tier, Secretary Mode,
    screen access), or None. For the Actions view's "why allowed or refused"."""
    return _tier_problem(policy, REGISTRY[type_])


def preview(policy, action_id: str, inputs: Optional[Dict[str, str]] = None,
            now: Optional[datetime] = None) -> Dict[str, Any]:
    """What would happen, and what is needed. Writes nothing at all."""
    inputs = {k: v for k, v in (inputs or {}).items() if v not in (None, "")}
    inst, problem = find(policy, action_id, now, inputs)
    if inst is None:
        return {"ok": False, "id": action_id, "problem": problem}
    spec = inst.spec
    state_problem, done = _state_problem(inst, policy.store)
    record = _ledger(policy.store).get(inst.id)
    blockers = [p for p in (problem, _tier_problem(policy, spec), state_problem,
                            _input_problem(spec, inputs)) if p]
    if record and record["state"] == CANCELLED and not spec.repeatable:
        blockers.append("you cancelled this action; it is offered again when its target "
                        "changes")
    already = done or _was_done(spec, inst, record)
    return {
        "ok": not blockers, "id": inst.id, "type": spec.type, "name": spec.name,
        "intent": spec.preview.format(label=inst.target_label),
        "target": {"kind": inst.target_kind, "id": inst.target_id, "label": inst.target_label,
                   "state": inst.state if inst.target_kind != "screen" else None},
        "why": inst.why or ["you asked for it"], "evidence": inst.evidence,
        "tier": spec.tier, "tier_name": TIER_NAMES[spec.tier], "risk": spec.risk,
        "reversible": spec.reversible,
        "reversal": (spec.reversal.replace(" ID", " " + inst.target_id[:8])
                     if spec.reversal.startswith("kaguya commitment ") else spec.reversal),
        "confirmation": ("none: it only shows something" if spec.confirmation == NONE else
                         f"type {inst.target_id[:8]} (the id) when asked"
                         if spec.confirmation == TYPED_ID else
                         f"type {inst.target_label} (the folder's name) when asked"
                         if spec.confirmation == TYPED_NAME else
                         "yes: answer yes when asked, or pass --yes"),
        "confirmation_type": spec.confirmation,
        "inputs": spec.to_dict()["inputs"], "problems": blockers, "already_done": already,
        "prepared_id": bind(inst.id, inputs), "reads_sources": spec.reads_sources,
        "command": f"kaguya action run {inst.id}" + "".join(
            f" --{f.name} TEXT" for f in spec.inputs if f.required),
        "api": {"action": "run", "id": inst.id, "inputs": {f.name: "" for f in spec.inputs}},
        "writes_nothing": True,
    }


def _was_done(spec: ActionType, inst: Optional[Instance], record) -> bool:
    """Whether a completed ledger record still means "already done". For a type with a
    done state the target's current state decides: a source disabled, enabled and then
    disabled again (or a folder approved, revoked and approved again) comes back to an
    earlier version, and the earlier completion must not answer for the new request."""
    if not record or record["state"] != COMPLETED or spec.repeatable:
        return False
    return inst is None or spec.done_state is None or inst.state == spec.done_state


def _ledger(store) -> Dict[str, Dict[str, Any]]:
    return {r["id"]: r for r in store.action_records()}


@dataclass
class ActionResult:
    state: str  # completed | already_done | needs_confirmation | cancelled | refused | failed
    message: str
    id: str = ""
    result: Dict[str, Any] = field(default_factory=dict)
    recovery: Optional[str] = None
    preview: Optional[Dict[str, Any]] = None
    error: Optional[BaseException] = None  # the core's own refusal, for in-process callers

    @property
    def done(self) -> bool:
        return self.state in (COMPLETED, "already_done")

    def to_dict(self) -> Dict[str, Any]:
        return {"state": self.state, "done": self.done, "message": self.message, "id": self.id,
                "result": self.result, "recovery": self.recovery, "preview": self.preview}


def _record(store, inst: Optional[Instance], action_id: str, state: str,
            event: str, outcome: str, ledger: bool = True, **details: Any) -> None:
    """Audit every state. The ledger keeps an action's standing (confirmed, completed,
    cancelled, failed): attempts and refusals are audited only, so a refusal never
    overwrites a completion or a cancellation."""
    base = {"id": inst.id if inst else action_id[:15],
            "type": inst.type if inst else None,
            "tier": inst.spec.tier if inst else None,
            "target_kind": inst.target_kind if inst else None,
            "target_id": inst.target_id if inst and inst.target_kind != "application" else None}
    if inst and inst.target_kind == "application":
        entry = next((a for a in applications(store) if a["name"] == inst.target_id), {})
        base["application"] = entry.get("bundle_id") or inst.target_id
    if inst and inst.target_kind == "screen":
        # Only these, by rule: never a path, image bytes, pixels or text.
        audit = {"id": inst.id, "type": inst.type, "tier": inst.spec.tier,
                 "display": inst.state, "state": state,
                 **({"error": details["error"]} if details.get("error") else {})}
    else:
        audit = {**base, **details}
    store.audit.append(event, "system", outcome, audit)
    if inst is None or not ledger or state in (ATTEMPTED, REFUSED):
        return
    old = _ledger(store).get(inst.id) or {"id": inst.id, "created_at": now_iso(), "history": []}
    rec = {**old, "type": inst.type, "target_kind": inst.target_kind,
           "target_id": base["target_id"] or base.get("application"), "state": state,
           "updated_at": now_iso()}
    rec["history"] = list(old.get("history", [])) + [{"at": rec["updated_at"], "state": state}]
    store.save_action_record(rec)


def run(policy, action_id: str, inputs: Optional[Dict[str, str]] = None,
        confirm: Optional[str] = None, now: Optional[datetime] = None) -> ActionResult:
    """The single dispatcher. Executes only a registered action, after every check."""
    store = policy.store
    require_data_dir(store)
    inputs = {k: v.strip() for k, v in (inputs or {}).items() if v not in (None, "")}

    def refuse(inst, why, recovery=None, error=None):
        _record(store, inst, action_id, REFUSED, EventType.ACTION_REFUSED, Outcome.REFUSED,
                reason=why)
        return ActionResult(REFUSED, f"Refused: {why}. Nothing changed.",
                            inst.id if inst else action_id, recovery=recovery, error=error)

    inst, problem = find(policy, action_id, now, inputs)
    base, bound = split_id(action_id)
    _record(store, inst, action_id, ATTEMPTED, EventType.ACTION_ATTEMPTED, Outcome.SUCCESS)
    ledger = _ledger(store)
    given = ledger.get(base)
    if _was_done(REGISTRY[given["type"]] if given else None, inst, given):
        if inst is not None:
            _record(store, inst, action_id, COMPLETED, EventType.ACTION_COMPLETED,
                    Outcome.SUCCESS, already=True)
        return ActionResult("already_done", f"Already done ({given['updated_at'][:16]}); "
                                            "nothing changed.", given["id"])
    if inst is None:
        return refuse(None, problem, "kaguya action list shows the actions available now")
    if "-" not in action_id:
        return refuse(inst, "use the full action id from the preview, so Kaguya can check "
                            "that nothing changed since", f"kaguya action preview {inst.id}")
    if bound and bound != inputs_key(inputs):
        return refuse(inst, "the inputs differ from the ones you prepared; prepare the action "
                            "again", f"kaguya action preview {inst.id}")
    spec = inst.spec
    if spec.type not in REGISTRY or REGISTRY[spec.type] is not spec:
        return refuse(inst, "not a registered action")
    record = ledger.get(inst.id)
    if _was_done(spec, inst, record):
        _record(store, inst, action_id, COMPLETED, EventType.ACTION_COMPLETED, Outcome.SUCCESS,
                already=True)
        return ActionResult("already_done", f"Already done ({record['updated_at'][:16]}); nothing "
                                        "changed.", inst.id)
    if problem:
        return refuse(inst, problem, f"kaguya action preview {inst.id}")
    if record and record["state"] == CANCELLED and not spec.repeatable:
        return refuse(inst, "you cancelled this action; it is offered again when its target "
                            "changes", "or use the direct command for it")
    for why in (_tier_problem(policy, spec), _input_problem(spec, inputs)):
        if why:
            return refuse(inst, why)
    state_problem, done = _state_problem(inst, store)
    if state_problem:
        return refuse(inst, state_problem, f"kaguya item {inst.target_id[:8]}")
    if done:
        _record(store, inst, action_id, COMPLETED, EventType.ACTION_COMPLETED, Outcome.SUCCESS,
                already=True)
        return ActionResult("already_done", f"Already done: the {inst.target_kind} is "
                                            f"{inst.state or 'already proposed for review'}; "
                                            "nothing changed.", inst.id)
    if spec.confirmation in (YES, TYPED_ID, TYPED_NAME):
        if confirm is None:
            _record(store, inst, action_id, REFUSED, EventType.ACTION_REFUSED, Outcome.REFUSED,
                    reason="confirmation missing")
            how = {TYPED_ID: "type the id when asked; --yes is not enough",
                   TYPED_NAME: "type the folder's name when asked; --yes is not enough"}.get(
                       spec.confirmation, "answer yes, or pass --yes")
            return ActionResult(REFUSED, f"Refused: this action needs your confirmation ({how}). "
                                         "Nothing changed.", inst.id,
                            preview=preview(policy, inst.id, inputs, now))
        if spec.confirmation == TYPED_ID:
            # The typed id goes to the core, which refuses and audits a wrong one.
            inputs = {**inputs, TYPED_INPUT: confirm}
            if confirm.strip() == inst.target_id[:8]:
                _record(store, inst, action_id, CONFIRMED, EventType.ACTION_CONFIRMED,
                        Outcome.SUCCESS)
        elif spec.confirmation == TYPED_NAME:
            if confirm.strip() != inst.target_label:
                return refuse(inst, f"type the folder's name ({inst.target_label}) exactly to "
                                    "confirm")
            _record(store, inst, action_id, CONFIRMED, EventType.ACTION_CONFIRMED,
                    Outcome.SUCCESS)
        elif confirm.strip().lower() != YES:
            _record(store, inst, action_id, CANCELLED, EventType.ACTION_CANCELLED,
                    Outcome.SUCCESS, ledger=False, by="answer")  # declined now, not withdrawn
            return ActionResult(CANCELLED, "Cancelled; nothing changed.", inst.id)
        else:
            _record(store, inst, action_id, CONFIRMED, EventType.ACTION_CONFIRMED,
                    Outcome.SUCCESS)
    # Re-validate immediately before executing: the target must be exactly as previewed.
    fresh, problem = find(policy, inst.id, now, inputs)
    if fresh is None or problem:
        return refuse(fresh or inst, problem or "the target is gone",
                      "kaguya action list shows the actions available now")
    # ...and so must the permissions: a tier turned off, Secretary Mode paused or screen
    # access turned off after the confirmation still refuses.
    late = _tier_problem(policy, fresh.spec)
    if late:
        return refuse(fresh, late)
    try:
        result = spec.executor(policy, fresh, inputs, now)
    except launcher.ScreenAccessDenied as exc:  # the OS said no: explain, never work around it
        _record(store, fresh, action_id, REFUSED, EventType.ACTION_REFUSED, Outcome.REFUSED,
                reason="operating system denied screen recording", error=type(exc).__name__)
        return ActionResult(REFUSED, "Refused: macOS did not allow screen recording. No image "
                                     "was kept.", fresh.id, recovery=exc.recovery)
    except launcher.CaptureFailed as exc:
        _record(store, fresh, action_id, FAILED, EventType.ACTION_FAILED, Outcome.FAILURE,
                error=type(exc).__name__)
        return ActionResult(FAILED, f"Failed ({type(exc).__name__}): {exc}.", fresh.id,
                            recovery="No image was kept: its temporary folder was deleted. "
                                     "Check kaguya screen status, then try again.")
    except KaguyaError as exc:
        return refuse(fresh, f"the core refused it: {exc}", f"kaguya action preview {fresh.id}",
                      error=exc)
    except Exception as exc:  # report, never a traceback or file content
        _record(store, fresh, action_id, FAILED, EventType.ACTION_FAILED, Outcome.FAILURE,
                error=type(exc).__name__)
        recovery = ("No image was kept: its temporary folder was deleted. Check kaguya screen "
                    "status, then try again." if spec.target == "screen" else
                    "The application did not open; check it is installed, or remove it from "
                    "the allowlist (kaguya action app remove NAME)." if spec.tier == 3 else
                    f"Check the {fresh.target_kind} (kaguya action preview {fresh.id}); each "
                    "action makes one atomic change, so nothing was partly written.")
        return ActionResult(FAILED, f"Failed ({type(exc).__name__}).", fresh.id, recovery=recovery)
    _record(store, fresh, action_id, COMPLETED, EventType.ACTION_COMPLETED, Outcome.SUCCESS)
    return ActionResult(COMPLETED, result.get("message", "Done."), fresh.id, result=result)


def cancel(policy, action_id: str, now: Optional[datetime] = None) -> ActionResult:
    """Withdraw a proposed action: it is refused until its target changes. Audited."""
    store = policy.store
    require_data_dir(store)
    inst, problem = find(policy, split_id(action_id)[0], now)
    if inst is None or problem:
        _record(store, inst, action_id, REFUSED, EventType.ACTION_REFUSED, Outcome.REFUSED,
                reason=problem or "not found")
        return ActionResult(REFUSED, f"Refused: {problem}. Nothing changed.", action_id)
    record = _ledger(store).get(inst.id)
    if _was_done(inst.spec, inst, record):
        return ActionResult(REFUSED, "Refused: it is already done; cancelling does not undo it "
                                 f"({inst.spec.reversal}).", inst.id)
    _record(store, inst, action_id, CANCELLED, EventType.ACTION_CANCELLED, Outcome.SUCCESS,
            by="cancel")
    return ActionResult(CANCELLED, f"Cancelled {inst.id}; nothing changed. It is offered again "
                               "when its target changes.", inst.id)


# --- planning: what each next action needs -------------------------------------------------

INFORMATIONAL, OWNER, EXECUTABLE, UNSUPPORTED = (
    "informational", "owner_confirmation_required", "executable", "unsupported")


def classify(policy, action, now: Optional[datetime] = None) -> Dict[str, Any]:
    """How a planner action (next_actions.PlanAction) could be carried out."""
    cmd = action.command or ""
    target = action.subject.get("id", "")
    if action.kind == "follow_up":
        return {"category": UNSUPPORTED, "why": "following up means contacting someone; "
                "Kaguya sends no messages (a future, tier 4 capability)",
                "after": cmd}
    for prefix, type_ in (("kaguya commitment start ", "commitment.start"),
                          ("kaguya commitment complete ", "commitment.complete")):
        if cmd.startswith(prefix):
            inst = instance_for(policy, type_, target, now)
            if inst is None:
                break
            tier_problem = _tier_problem(policy, inst.spec)
            return {"category": EXECUTABLE if not tier_problem else OWNER,
                    "action_type": type_, "action_id": inst.id,
                    "command": preview(policy, inst.id, now=now)["command"],
                    "why": tier_problem or "a registered action; it runs only after you "
                                           "confirm it"}
    if cmd.startswith("kaguya "):
        return {"category": OWNER, "command": cmd,
                "why": "an owner decision through an existing confirmed command"}
    return {"category": INFORMATIONAL, "why": "nothing to run; it is information"}
