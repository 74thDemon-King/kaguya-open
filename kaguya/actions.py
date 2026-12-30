"""The item protocol for every interface: which actions an item offers, and how they are asked.

The desktop interface (``POST /api/action``) and the CLI ``item`` command use
this module. It is presentation only: labels, consequences, input forms and
confirmation prompts. Every change is carried out by the bounded automation
dispatcher (``automation.run``), the one mutation path for every interface, so
item actions get the same permission tiers, Secretary Mode rules, stale-target
re-checks, confirmation, audit (``action.*`` events) and action ledger as
``kaguya action run``. What an action may do is still decided by the core
(``CommitmentBook``, ``ReviewQueue``, ``SourcePolicy``), which enforces reasons,
transitions, provenance and its own audit exactly as before.

Each item action names one registered action type (``Spec.type``). Which
actions an item offers, and their inputs, come from that type's registry
entry, so this module cannot offer what the dispatcher would refuse.

Kinds of item: ``commitment``, ``queue`` (a review item), ``system`` (Secretary
Mode), and from Milestone 12 ``source`` (enable, disable, revoke), ``folder``
(approve a folder you name), ``refresh`` (one stage of a supervised refresh of
a source), ``initiative`` (acknowledge, snooze, dismiss) and ``action`` (any
registered action by its id, from the Actions view). Deleting a commitment needs its
8-character id, typed.

Confirmation (the same as the CLI's):

- ``perform(..., confirm=None)`` changes and writes nothing. It returns
  ``needs_confirmation`` with a prompt, the dispatcher's preview (tier, risk,
  reversibility, what is checked) and the prepared ``action_id`` of what was
  shown. A prepared id is bound to its target's version *and* to the inputs
  (``automation.bind``), so a changed item or changed inputs are refused;
- ``perform(..., confirm, action_id=ID)`` runs that exact action. The desktop
  always sends the id; in-process callers that prepare and confirm in one
  step may omit it;
- delete needs ``confirm`` equal to the commitment's 8-character id. Any other
  answer reaches ``CommitmentBook.delete(confirmed=False)``, which refuses and
  audits. Approving or revoking a source needs the folder's name, typed; the
  dispatcher refuses and audits any other answer;
- every other action needs ``confirm == "yes"``. Any other answer cancels here,
  before the dispatcher, with nothing written.

Nothing here reads a source file. ``prepare_stage`` runs a refresh stage's
preview, which is the core's own dry run (``refresh.preview_stage``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from . import automation
from .automation import TYPED_ID, TYPED_NAME, YES, Field  # noqa: F401  (the shared protocol)
from .commitments import CommitmentBook
from .errors import KaguyaError, RecordNotFound
from .models import CommitmentState as S, ItemKind
from .permissions import SourcePolicy
from .review import ReviewQueue


class ActionError(KaguyaError):
    """The action is not offered for this item in its current state."""


class ActionRefused(KaguyaError):
    """The dispatcher refused the action (tier, Secretary Mode, stale target, inputs)."""


@dataclass(frozen=True)
class Spec:
    action: str
    label: str
    type: str  # the registered automation action type that carries it out
    consequence: str = ""

    @property
    def registered(self) -> "automation.ActionType":
        return automation.REGISTRY[self.type]

    @property
    def inputs(self) -> Tuple[Field, ...]:
        return self.registered.inputs

    @property
    def confirm(self) -> str:
        return self.registered.confirmation


COMMITMENT_SPECS: Dict[str, Spec] = {s.action: s for s in (
    Spec("start", "Start", "commitment.start", "marks it in progress"),
    Spec("pause", "Pause", "commitment.pause", "returns it to open"),
    Spec("defer", "Defer", "commitment.defer", "sets it aside until you resume it"),
    Spec("resume", "Resume", "commitment.resume", "ends the deferral"),
    Spec("complete", "Complete", "commitment.complete",
         "marks it completed; you can reopen it later"),
    Spec("reopen", "Reopen", "commitment.reopen", "returns it to open"),
    Spec("edit", "Edit", "commitment.edit",
         "changes the fields you fill in; prior values stay in history"),
    Spec("wait", "Waiting on", "commitment.wait", "marks what it is waiting for"),
    Spec("depend", "Depends on", "commitment.depend", "records what must finish first"),
    Spec("importance", "Importance", "commitment.importance",
         "sets your own importance rating"),
    Spec("override", "Override priority", "commitment.override", "pins its priority band"),
    Spec("delete", "Delete", "commitment.delete",
         "replaces it with a content-free tombstone; cannot be undone"),
)}
QUEUE_SPECS: Dict[str, Spec] = {s.action: s for s in (
    Spec("approve", "Approve", "review.approve", "accepts it"),
    Spec("reject", "Reject", "review.reject", "discards the suggestion"),
    Spec("defer", "Defer", "review.defer", "keeps it for later"),
)}
SYSTEM_SPECS: Dict[str, Spec] = {s.action: s for s in (
    Spec("secretary_on", "Turn Secretary Mode on", "secretary.on",
         "allows source reads when you run a refresh"),
    Spec("secretary_off", "Pause Secretary Mode", "secretary.off", "blocks all source reads"),
)}
SOURCE_SPECS: Dict[str, Spec] = {s.action: s for s in (
    Spec("enable", "Enable", "source.enable", "lets Kaguya read it again when you refresh it"),
    Spec("disable", "Disable", "source.disable",
         "stops every read of it and excludes its records until you enable it"),
    Spec("revoke", "Revoke", "source.revoke",
         "forgets its snapshot and undecided review items; cannot be undone"),
)}
FOLDER_SPECS: Dict[str, Spec] = {s.action: s for s in (
    Spec("approve", "Approve", "source.approve",
         "records the folder as a source; approving reads nothing in it"),
)}
REFRESH_SPECS: Dict[str, Spec] = {s.action: s for s in (
    Spec("index", "Commit the index", "refresh.index",
         "queues the file changes for review and saves sizes and hashes, never contents"),
    Spec("files", "Approve the files", "refresh.files",
         "approves the pending file items as memory (metadata only)"),
    Spec("candidates", "Queue the candidates", "refresh.candidates",
         "queues them for review; none becomes a commitment yet"),
    Spec("facts", "Queue the facts", "refresh.facts",
         "queues them for review; no fact is stored yet"),
    Spec("closures", "Queue the closures", "refresh.closures",
         "queues them for review; nothing is completed"),
)}
INITIATIVE_SPECS: Dict[str, Spec] = {s.action: s for s in (
    Spec("acknowledge", "Acknowledge", "initiative.acknowledge",
         "marks the reminder seen; only the reminder changes"),
    Spec("snooze", "Snooze", "initiative.snooze",
         "hides the reminder until its review time; only the reminder changes"),
    Spec("dismiss", "Dismiss", "initiative.dismiss",
         "hides the reminder until its evidence changes; only the reminder changes"),
)}
LIVE_ONLY = ("edit", "wait", "depend", "importance", "override")
TABLES = {"commitment": COMMITMENT_SPECS, "queue": QUEUE_SPECS, "system": SYSTEM_SPECS,
          "source": SOURCE_SPECS, "folder": FOLDER_SPECS, "refresh": REFRESH_SPECS,
          "initiative": INITIATIVE_SPECS}
INITIATIVE_DONE = {"acknowledge": "acknowledged", "dismiss": "dismissed"}


@dataclass
class Result:
    done: bool
    message: str
    needs_confirmation: Optional[Dict[str, Any]] = None
    item: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {"done": self.done, "message": self.message,
                "needs_confirmation": self.needs_confirmation, "item": self.item}


def resolve(policy: SourcePolicy, ref: str) -> Tuple[str, Any]:
    """("commitment", Commitment) or ("queue", QueueItem). Open items win over closed ones."""
    def match(objs):
        exact = [o for o in objs if o.id == ref]
        return exact or [o for o in objs if len(ref) >= 4 and o.id.startswith(ref)]

    book, queue = CommitmentBook(policy), ReviewQueue(policy)
    found = ([("commitment", c) for c in match(book.all())]
             + [("queue", i) for i in match(queue.list())])
    if not found:
        found = [("queue", i) for i in match(queue.list(None))]
    if len(found) != 1:
        raise RecordNotFound(f"No single commitment or review item matches {ref!r}"
                             + (" (ambiguous; use more characters)" if found else ""))
    return found[0]


def _state(kind: str, obj: Any) -> Optional[str]:
    if kind == "commitment":
        return obj.state
    if kind == "queue":
        return obj.status
    if kind == "system":
        return "on" if obj else "off"
    if kind in ("source", "refresh"):
        return "enabled" if obj.enabled else "disabled"
    if kind == "folder":
        return "approved" if obj["approved"] else "new"
    if kind == "initiative":
        return obj.state
    raise ActionError(f"Unknown item kind {kind!r}")


def allowed(kind: str, obj: Any) -> List[str]:
    """Action names offered for this item in its current state, in a stable order: the
    actions whose registered type applies to that state."""
    if kind not in TABLES:
        raise ActionError(f"Unknown item kind {kind!r}")
    state = _state(kind, obj)
    if kind == "commitment" and state == S.DELETED:
        return []
    if kind == "initiative":  # every reminder action, except the state it is already in
        return [name for name in TABLES[kind] if INITIATIVE_DONE.get(name) != state]
    return [name for name, s in TABLES[kind].items() if state in s.registered.states]


def spec(kind: str, action: str) -> Spec:
    return TABLES[kind][action]


def describe(kind: str, obj: Any) -> List[Dict[str, Any]]:
    """Allowed actions with their inputs, for forms (UI) and prompts (CLI)."""
    out = []
    for name in allowed(kind, obj):
        s = spec(kind, name)
        inputs = []
        for f in s.inputs:
            current = getattr(obj, f.name, None) if f.current and kind == "commitment" else None
            if kind == "queue" and f.name == "next_action":
                current = obj.data.get("next_action") or None
            inputs.append({"name": f.name, "label": f.label, "required": f.required,
                           "choices": list(f.choices), "current": current})
        if kind == "queue" and name == "approve" and obj.kind == ItemKind.CANDIDATE \
                and not obj.data.get("next_action"):
            inputs[0]["required"] = True
        if kind == "queue" and name == "approve" and obj.kind != ItemKind.CANDIDATE:
            inputs = []
        if kind == "refresh":
            inputs = []  # the preview digest is supplied by the stage preview, never typed
        if kind == "folder":
            inputs = [i for i in inputs if i["name"] != "path"]  # the folder is the item
        out.append({"action": name, "label": s.label, "inputs": inputs,
                    "confirm": s.confirm, "consequence": s.consequence})
    return out


def confirmation_prompt(kind: str, obj: Any, action: str) -> Dict[str, Any]:
    s = spec(kind, action)
    if kind in ("source", "refresh", "folder"):
        import os
        path = obj["folder"] if kind == "folder" else obj.path
        name = os.path.basename(path.rstrip(os.sep)) or path
        what = (f"Approve the folder {path} as a source" if kind == "folder" else
                f"{s.label} for source {name} ({path})" if kind == "refresh" else
                f"{s.label} source {name} ({path})")
        tail = (f" If the source changed since the preview, nothing is saved." if kind ==
                "refresh" else "")
        if s.confirm == TYPED_NAME:
            return {"type": TYPED_NAME, "expected_hint": "the folder's name",
                    "prompt": f"{what}? This {s.consequence}.{tail} Type {name} to confirm."}
        return {"type": YES, "prompt": f"{what}? This {s.consequence}.{tail}"}
    if kind == "initiative":
        return {"type": YES, "prompt": f"{s.label} the reminder \"{obj.message}\"? This "
                                       f"{s.consequence}."}
    if kind == "commitment":
        what = f"{s.label} commitment {obj.id[:8]} ({obj.title})"
    elif kind == "queue":
        title = obj.data.get("title") or obj.data.get("commitment_title") or obj.path
        what = f"{s.label} review item {obj.id[:8]} ({title})"
    else:
        what = s.label
    if kind == "queue" and action == "approve" and obj.kind == ItemKind.FACT:
        d = obj.data
        return {"type": YES, "prompt": f"Approve {d.get('category')} fact {obj.id[:8]} "
                                       f"({d.get('category', '').capitalize()}: {d.get('text')})? "
                                       f"This stores the exact line from {obj.path}:"
                                       f"{d.get('line')} with its provenance, on this computer."}
    if s.confirm == TYPED_ID:
        return {"type": TYPED_ID, "prompt": f"{what}? This {s.consequence}. "
                                            f"Type {obj.id[:8]} to confirm."}
    return {"type": YES, "prompt": f"{what}? This {s.consequence}."}


def _item(policy: SourcePolicy, kind: str, ref: str) -> Tuple[str, Any, str]:
    """(kind, object, dispatcher target id) for an item the owner chose."""
    if kind == "system":
        return kind, policy.secretary_mode, "secretary_mode"
    if kind in ("source", "refresh"):
        source = policy.find(ref)
        return kind, source, source.id
    if kind == "folder":
        # The owner's text itself is the target: the scope check (full path, unsafe or
        # overlapping folders) must see it as typed, before any normalisation.
        from .refresh import scope
        return kind, scope(policy, ref), ref
    if kind == "initiative":
        from .initiative import evaluate, find
        i = find(evaluate(policy), ref)
        return kind, i, i.id
    if kind in ("commitment", "queue"):
        kind, obj = resolve(policy, ref)
        return kind, obj, obj.id
    raise ActionError(f"Unknown item kind {kind!r}")


def _instance(policy: SourcePolicy, kind: str, type_: str, target_id: str):
    if kind == "folder":
        return automation.folder_instance(policy, target_id)
    return automation.instance_for(policy, type_, target_id, include_excluded=True)


# How the owner confirms, in an interface's words (the terminal says "answer yes").
CONFIRM_BY = {YES: "Confirm, after reading this", TYPED_ID: "typing the item's 8-character id",
              TYPED_NAME: "typing the folder's name", automation.NONE: "nothing: it only shows "
              "something"}


def _prompt(policy, kind: str, obj: Any, action: str, inst, inputs: Dict[str, str],
            prepared: str) -> Dict[str, Any]:
    """The exact confirmation state: the prompt, the prepared id, and the dispatcher's own
    preview of tier, risk, reversibility and what blocks it, if anything."""
    pv = automation.preview(policy, prepared, inputs)
    pv["confirmation"] = CONFIRM_BY.get(pv.get("confirmation_type"), pv.get("confirmation"))
    prompt = confirmation_prompt(kind, obj, action)
    prompt.update(action_id=prepared, inputs=dict(inputs), problems=pv.get("problems", []),
                  can_confirm=bool(pv.get("ok")),
                  preview={k: pv.get(k) for k in ("intent", "tier", "tier_name", "risk",
                                                  "reversible", "reversal", "confirmation",
                                                  "reads_sources", "why", "evidence")},
                  nothing_changed=True)
    if kind == "folder":
        prompt["scope"] = obj  # what approving means; nothing was read to say so
    return prompt


def perform(policy: SourcePolicy, kind: str, ref: str, action: str,
            inputs: Optional[Dict[str, str]] = None, confirm: Optional[str] = None,
            action_id: Optional[str] = None) -> Result:
    """Prepare (``confirm=None``) or carry out one allowed action, through the dispatcher."""
    inputs = {k: (v if v is not None else "") for k, v in (inputs or {}).items()}
    kind, obj, target_id = _item(policy, kind, ref)
    if action not in allowed(kind, obj):
        raise ActionError(f"{action!r} is not allowed for this item in its current state; "
                          "nothing changed")
    s = spec(kind, action)
    if kind == "commitment" and action == "complete" and inputs.get("note") \
            and not inputs.get("reason"):
        inputs["reason"] = inputs.pop("note")  # the item protocol before Milestone 11
    inputs.pop("note", None)
    if kind == "folder":
        inputs["path"] = target_id  # the folder is the item itself, never a free input
    inputs = {k: v.strip() for k, v in inputs.items() if (v or "").strip()}
    inst = _instance(policy, kind, s.type, target_id)
    if inst is None:  # allowed() and the registry agree, so this means it just changed
        raise ActionRefused(f"{action!r} is no longer available for this item; nothing "
                            "changed")
    prepared = automation.bind(inst.id, inputs)
    if confirm is None:
        problem = automation.permission_problem(policy, inst)
        if problem:
            raise ActionRefused(f"{problem}; nothing changed")
        return Result(False, "Confirmation needed; nothing changed yet.",
                      _prompt(policy, kind, obj, action, inst, inputs, prepared))
    if action_id and action_id.strip().lower().split("-")[0] != inst.id.split("-")[0]:
        raise ActionRefused("that action id belongs to a different item or action; prepare "
                            "the action again; nothing changed")
    if s.confirm not in (TYPED_ID, TYPED_NAME) and confirm.strip().lower() != YES:
        return Result(False, "Cancelled; nothing changed.")  # declined: nothing to dispatch
    r = automation.run(policy, action_id or prepared, inputs, confirm)
    if r.done:
        return Result(True, r.message, item=r.result.get("item", {}))
    if r.state == automation.CANCELLED:
        return Result(False, "Cancelled; nothing changed.")
    if r.error is not None:
        raise r.error  # the core's own refusal (reason, transition, typed id), unchanged
    raise ActionRefused(r.message[len("Refused: "):] if r.message.startswith("Refused: ")
                        else r.message)


def prepare_stage(policy: SourcePolicy, ref: str, stage: str) -> Dict[str, Any]:
    """Preview one refresh stage (the core's dry run) and, if it would save anything,
    prepare its confirmation, bound to that exact preview. Saves nothing."""
    from .refresh import STAGES, preview_stage
    if stage not in STAGES:
        raise ActionError(f"unknown refresh stage {stage!r}")
    source = policy.find(ref)
    pv = preview_stage(policy, source, stage)
    if pv["nothing_to_save"]:
        return {"preview": pv, "needs_confirmation": None}
    r = perform(policy, "refresh", source.id, stage, {"preview": pv["digest"]})
    return {"preview": pv, "needs_confirmation": r.needs_confirmation}


def run_by_id(policy: SourcePolicy, action_id: str, inputs: Optional[Dict[str, str]] = None,
              confirm: Optional[str] = None) -> Dict[str, Any]:
    """The Actions view: preview any registered action by its id (``confirm=None``, writes
    nothing), or run it with the prepared id and the owner's answer, through the
    dispatcher."""
    inputs = {k: v.strip() for k, v in (inputs or {}).items() if (v or "").strip()}
    base = automation.split_id(action_id)[0]
    if confirm is None:
        pv = automation.preview(policy, base, inputs)
        if not pv.get("id") or "type" not in pv:
            return {"done": False, "error": pv.get("problem") or "no such action",
                    "preview": pv, "needs_confirmation": None}
        spec_ = automation.REGISTRY[pv["type"]]
        pv["confirmation"] = CONFIRM_BY.get(spec_.confirmation, pv["confirmation"])
        ask = {"type": spec_.confirmation, "prompt": f"{pv['intent']}",
               "action_id": automation.bind(pv["id"], inputs), "inputs": inputs,
               "problems": pv["problems"], "can_confirm": pv["ok"] and not pv["already_done"],
               "preview": {k: pv.get(k) for k in ("intent", "tier", "tier_name", "risk",
                                                 "reversible", "reversal", "confirmation",
                                                 "reads_sources", "why", "evidence")},
               "nothing_changed": True}
        return {"done": False, "message": "Confirmation needed; nothing changed yet.",
                "needs_confirmation": ask, "preview": pv}
    if automation.split_id(action_id)[1] == "":
        return {"done": False, "error": "confirm the action from its preview (the request has "
                                        "no prepared id); nothing changed"}
    spec_type = automation.find(policy, base, None, inputs)[0]
    if spec_type is not None and spec_type.spec.confirmation == YES \
            and confirm.strip().lower() != YES:
        return {"done": False, "message": "Cancelled; nothing changed."}
    r = automation.run(policy, action_id, inputs, confirm)
    out = r.to_dict()
    if not r.done:
        out["error"] = r.message
    return out
