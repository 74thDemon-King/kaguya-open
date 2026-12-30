# Bounded automation

Every desktop and `kaguya item` action is registered here, including `open_application` and `capture_screen_once` (see [ENVIRONMENT.md](ENVIRONMENT.md)), so this dispatcher is the one mutation path for every interface (see [ARCHITECTURE.md](ARCHITECTURE.md#mutation-paths)).

Kaguya can carry out a small, fixed set of local actions. Every action is registered in `kaguya/automation.py` and runs only through one dispatcher, `automation.run`. The CLI (`kaguya action run`, `kaguya screen capture`, `kaguya item`) and the desktop (`POST /api/action`, through `actions.perform`) use it, and so does the voice session (`actions.run_by_id`). There is no shell, no free-form command string and no background loop. An action runs only when you run it, after you have seen its preview and given the confirmation it needs.

## Action registry

Each `ActionType` declares the following:

- its stable type and human name;
- its risk (none, low, medium or high) and the permission tier it needs;
- its target kind (view, project, commitment, queue item, system, initiative, application, screen) and its inputs: plain record fields only (`reason`, `until`, and for the item actions `title`, `owner`, `due`, `next_action`, `on`, `level`, `band`). Nothing takes a command, a path or a URL;
- its preview text and the confirmation it needs: `none` for tier 0, the typed 8-character id for deleting a commitment, the folder's name for approving or revoking a source, otherwise `yes`;
- the target states it applies to, and the state that means it is already done;
- whether it can be undone, and how;
- its executor;
- the audit event its effect writes.

| Type | Tier | Risk | Inputs | Undo | Effect |
| --- | --- | --- | --- | --- | --- |
| `view.open` | 0 | none | | navigation only | names the view and its terminal command |
| `project.open` | 0 | none | | navigation only | names the project and `kaguya plan` |
| `commitment.open` | 0 | none | | navigation only | names the commitment and `kaguya commitment show` |
| `initiative.acknowledge` | 1 | low | | returns when its evidence changes | `initiative.Lifecycle.acknowledge` |
| `initiative.snooze` | 1 | low | reason or until | returns at its review time | `Lifecycle.snooze` |
| `initiative.dismiss` | 1 | low | reason (required) | returns when its evidence changes | `Lifecycle.dismiss` |
| `commitment.start` | 2 | low | reason (optional) | `kaguya commitment pause ID` | `CommitmentBook.start` |
| `commitment.defer` | 2 | low | reason (required), until | `kaguya commitment resume ID` | `CommitmentBook.defer` |
| `commitment.complete` | 2 | medium | reason (required) | `kaguya commitment reopen ID --reason` | `CommitmentBook.complete` |
| `review.propose_closure` | 2 | low | | `kaguya queue reject ID` | adds an owner-requested closure to the Review Queue; nothing is applied until you approve it |
| `commitment.pause`, `.resume`, `.reopen` (reason required) | 2 | low | reason | the opposite transition | `CommitmentBook.transition` / `reopen` |
| `commitment.edit` | 2 | low | title, owner, due, next action, reason | edit it back; history keeps prior values | `CommitmentBook.edit` |
| `commitment.wait`, `.depend` | 2 | low | on (required), reason | set or clear again | `set_waiting` / `set_dependencies` |
| `commitment.importance`, `.override` | 2 | low | level or band (required), reason (required) | rate or override again | `set_importance` / `override_priority` |
| `commitment.delete` | 2 | high | reason | cannot be undone (tombstone) | `CommitmentBook.delete`; confirmed by the typed id |
| `review.approve`, `.reject`, `.defer` | 2 | medium, low, low | next action (approve) | delete or retire what was stored / kept rejection / decide later | `ReviewQueue.approve` / `reject` / `defer` |
| `secretary.on`, `secretary.off` | 1 (owner control) | medium, low | | the other switch | `SourcePolicy.set_secretary_mode` |

| `open_application` | 3 | medium | | cannot be undone; quit it yourself | opens an allowlisted application |
| `capture_screen_once` | 3 | high | | nothing kept to undo | one image of one display, deleted when the action ends; also needs screen access on (see [ENVIRONMENT.md](ENVIRONMENT.md)) |
| `source.approve` | 2 | medium | path (required), exclusions | `kaguya source revoke`, or revoke in the window | `SourcePolicy.approve_source`; confirmed by typing the folder's name; refused for unsafe roots, relative paths and overlaps |
| `source.enable`, `source.disable` | 2 (disable is an owner control) | low | | the other switch | `SourcePolicy.set_enabled` |
| `source.revoke` | 2 (owner control) | high | | cannot be undone; approve the folder again | `SourcePolicy.revoke_source`; confirmed by typing the folder's name |
| `refresh.index`, `.files`, `.candidates`, `.facts`, `.closures` | 2 (reads the source; needs Secretary Mode) | medium | preview (the stage preview's digest, required) | per stage: reject or delete what was saved | `refresh.commit_stage`, which repeats the core's dry run and refuses when the digest changed |

The commitment transitions take their states from `commitments.TRANSITIONS`, so the registry can never offer a transition the core would refuse, or hide one it allows. `commitment.complete` applies to open, in-progress and deferred commitments. Its completion note is required by the core itself, so `kaguya commitment complete ID --note TEXT` needs it too.

`source.disable` and `source.revoke` are owner controls like the Secretary Mode switches: no tier setting can stop the owner from withdrawing access. Types marked *reads the source* are refused while Secretary Mode is off. `source.approve` and `refresh.*` need inputs that `kaguya action run` cannot supply (a folder path, a preview digest), so they are run from the window; in the terminal use `kaguya source approve` and `kaguya refresh PATH`.

Each executor calls the existing core function, which makes one atomic, audited change. There is no second implementation of any lifecycle rule.

## Permission tiers

| Tier | What it covers | Default |
| --- | --- | --- |
| 0 | read-only derived results: open a Kaguya view or a detail | always on |
| 1 | Kaguya's own presentation state: acknowledge, snooze or dismiss an initiative | on |
| 2 | stored Kaguya records: start, defer or complete a commitment; create a review proposal | on |
| 3 | local environment access: opening an application from your allowlist; one confirmed screen capture (which also needs screen access on) | **off** |
| 4 | reserved for external communication and continuous or hidden observation | always refused |

Tiers 1 and 2 are on by default. The confirmed commands `kaguya secretary ack` and `kaguya commitment start` already make these same changes, so no permission is widened.

Tier 3 is refused while Secretary Mode is paused. The two Secretary Mode switches are owner controls: they are never refused by a tier setting, so pausing is always possible. `kaguya action tier N on|off` changes a tier. It needs confirmation and is audited as a `settings.changed` event (`permission.tier_N`, with the old and new values). Tiers 0 and 4 cannot be changed.

## Action ids

An id looks like `1a2b3c4d-5e6f70`:

- the first part is a hash of the type and the target;
- the second part is a key over the target's current version.
  - For a commitment, this covers its state, last change, due date, waiting, dependencies, source file version and deferral.
  - For an initiative, it covers its evidence key and state.
  - For a review item, its status and decision time; for Secretary Mode, whether it is on; for the screen capture, the selected display.
  - For a commitment, also its source's standing: revoking or disabling the source makes an id proposed earlier stale.
  - For a source, whether it is enabled, its exclusions and allow patterns, and its last scan; a folder to approve is named by a hash of its path (`folder-…`), never the path.

A *prepared* id adds a third part, `TTTTTTTT-EEEEEE-IIIIII`: a key over the exact inputs the preview was made with (`automation.bind`). The desktop and `kaguya item` confirm only with a prepared id, and the dispatcher refuses one whose inputs differ from those sent ("the inputs differ from the ones you prepared; prepare the action again"). The ledger and the audit record the two-part id.

Commitments from a revoked or disabled source are never *offered* (the action list, Ask and planning leave them out), but the owner can still act on such a record from its detail view or `kaguya item`, for example to delete it.

When the target changes, its id changes too. So an id you saw in a preview is refused as **stale** once its object has changed. `run` refuses the short form (the part before the dash) for the same reason. Ids are derived from current stored data every time; nothing stores a proposal.

## Protocol

1. **Preview** (`automation.preview`, `kaguya action preview ID`) writes nothing. It states:
   - what Kaguya intends to do and the affected object;
   - why it was proposed, with evidence references;
   - the tier and risk;
   - whether and how it can be undone;
   - the confirmation required;
   - the exact command and API call that would run it;
   - anything that currently prevents it.
2. **Confirmation** uses the one protocol (`automation.YES`, `TYPED_ID` and `TYPED_NAME`, re-exported by `actions.py`), the same in the `item` command, the desktop and `kaguya action run`: `confirm=None` means not yet confirmed, `"yes"` confirms, and any other answer declines. In the CLI that is the existing "Type y to confirm" prompt, or `--yes`. With no terminal and no `--yes`, the action is refused.
3. **Run** (`automation.run`, `kaguya action run ID`) checks, in this order:
   - the data directory exists (it is never created);
   - the id names a current registered action, in full;
   - not already completed;
   - for a prepared id, the inputs match the ones it was prepared with;
   - not stale;
   - not cancelled;
   - the tier is on (and Secretary Mode is on, for tier 3 and for types that read a source);
   - the inputs are valid;
   - the target is in a state where the action applies;
   - confirmation.

   It then looks the action up again, immediately before executing, and refuses if anything changed. It also re-checks the tier, Secretary Mode and, for a capture, screen access. Only then does it call the executor.
4. **Cancellation.**
   - Answering anything other than yes at the prompt declines that one run and records `action.cancelled` (`by: answer`). In the item protocol (desktop, `kaguya item`) a decline is answered before the dispatcher, with nothing written, as before.
   - `kaguya action cancel ID` withdraws the proposal (`by: cancel`): that action is refused until its target changes and it gets a new id.
5. **Idempotency.** Running a completed action again reports "already done" and changes nothing. So does running the same action on a target that is already in the resulting state: started, deferred, completed, acknowledged, dismissed, or with a closure proposal awaiting review. Navigation and opening an application can be repeated. For a type with a done state, the target's current state decides: a source disabled, enabled and disabled again, or a folder approved, revoked and approved again, is a new request even though its id repeats, and an initiative's id includes the time of its last decision.
6. **Failure.** If an executor raises, the dispatcher records `action.failed` with the exception's type name only and returns a recovery instruction. Each executor makes one atomic core change, so nothing is partly written. If the core refuses (`KaguyaError`), the dispatcher records a refusal that gives the reason.

## Audit and ledger

Each step is audited:

| Event | When |
| --- | --- |
| `action.attempted` | every run |
| `action.confirmed` | you confirmed |
| `action.completed` | it ran, or was already done (`already: true`) |
| `action.cancelled` | declined at the prompt, or cancelled |
| `action.refused` | with the reason |
| `action.failed` | with the error type |

The details hold the action id, type, tier, target kind and target id. For an application they hold only its identifier: the bundle id, or else its name. They never hold titles, reasons, messages or source text. The effect itself is audited by the existing event (`commitment.changed`, `initiative.changed`, `queue.added`).

`actions.json` is the action ledger. For each action id it keeps the type, target kind and id, standing (confirmed, completed, cancelled or failed) and a timestamped history. Attempts and refusals are audited only, so a refusal never overwrites a completion or a cancellation.

## Application allowlist

- It is empty by default and owner-managed:
  - `kaguya action app allow NAME [--bundle ID] [--yes]`;
  - `kaguya action app remove NAME [--yes]`;
  - `kaguya action app list`.
- Each change needs confirmation and is audited.
- A name is a plain application name of up to 64 characters (letters, digits, space, `.`, `_`, `-`). It has no leading dash, no `..`, no path and no shell characters.
- A bundle id is a reverse-DNS identifier such as `com.apple.iCal`.
- An application that is not on the allowlist has no action, so it is refused.
- Opening one is tier 3, off by default, needs confirmation and is refused while Secretary Mode is paused.

`kaguya/launcher.py` is the only module that may start a process. For applications it runs only `subprocess.run(["/usr/bin/open", "-a", NAME])` or `["/usr/bin/open", "-b", BUNDLE_ID]`. Its only other command is the one-shot screen capture ([ENVIRONMENT.md](ENVIRONMENT.md)). It uses no shell (`shell=False`), no input or output, a 15-second timeout and a re-validated identifier. `test_invariants.NoNetworkTest` exempts `launcher.py` from the `subprocess` ban and no other module. `test_automation.LauncherTest` checks the call's structure. No test launches an application: tests replace `open_application` and `subprocess.run` with fakes.

## Ask

Ask answers "start the memo", "complete the memo", "defer ...", "acknowledge ...", "snooze ...", "dismiss ..." and "open review / PROJECT / APP" with an **action proposal**. The proposal gives:

- the action and its preview;
- the confirmation required;
- the command (`kaguya action run ID ...`) and API call that would run it.

Ask never executes an action, and it writes nothing.

- "open" followed by a path, `~`, a leading dash or an application not on the allowlist is refused.
- Requests to email, send, message, call, post, reply, forward, browse or search the web are answered as unsupported (tier 4).
- "take one screenshot" gets a `capture_screen_once` proposal, and requests to watch, monitor, record or repeatedly capture the screen or browser are refused with the one-shot explanation ([ENVIRONMENT.md](ENVIRONMENT.md)).

## Planning

`kaguya plan` (and `plan_for_project(..., execution=True)`) classifies each next action into one of four groups:

- **executable** through the registry, with its action id and command;
- **owner confirmation required**: an existing confirmed command, or a registered action whose tier is off;
- **informational**: nothing to run;
- **unsupported**: a follow-up means contacting someone, which is a future tier 4 capability.

The JSON plan carries this under `execution` on each action.

## Unsupported

- Email, messaging, calls, posting or any other external communication.
- Network or external APIs.
- Continuous, timed, background or hidden screen or browser observation; OCR. (One confirmed capture is supported.)
- Confirming an action by voice. A spoken request can lead to a proposal, but only the on-screen answer runs it ([VOICE.md](VOICE.md#confirmation)).
- Cloud processing.
- Arbitrary shell or command execution.
- Background or scheduled execution.

Permission tiers govern the dispatcher. The owner's direct terminal commands (`kaguya commitment start ID` and the like) call the core directly and are not gated by tiers; see [ARCHITECTURE.md](ARCHITECTURE.md#mutation-paths).
