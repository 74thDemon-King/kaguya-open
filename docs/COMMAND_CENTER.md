# The command center as the operating surface

The local command center (`python3 -m kaguya_desktop --open`) is where ordinary work happens. The terminal stays for setup (`kaguya init`), diagnostics (`kaguya status`, `audit --verify`), recovery and advanced administration (permission tiers, the application allowlist, screen access, delivery settings, source exclusions and allow patterns, projects).

The desktop opens on a full-screen animated core, and every workflow below lives in an overlay above it: **Views** (top bar) lists the views; a view opens on the right; an item selected on the core opens in the details overlay; **Privacy and Secretary Mode**, at the end of Views and in the Secretary Mode control, opens privacy and boundaries; **Ask** opens the typed Ask at the bottom. The microphone button is on the main screen, and every answer, typed or spoken, opens in one card over the core. Escape closes the overlay opened last. Where the table says "Sources → Details", open Views, choose Sources, then Details on the card. The layout is in [INTERFACE_ARCHITECTURE.md](INTERFACE_ARCHITECTURE.md#layout-core-first).

The window does not change *how* Kaguya decides. Every change from the window is a registered action, carried out by the one dispatcher (`automation.run`), whose executors call the existing core (`SourcePolicy`, `run_index`, `ReviewQueue`, `run_extraction`, `run_facts`, `run_closures`, `CommitmentBook`, `initiative.Lifecycle`). The server returns read models (`kaguya/views.py`) and prepared action proposals (`kaguya/actions.py`). The page lays them out and sends back the owner's confirmation with the prepared id. It decides nothing about urgency, state, provenance or permissions.

## Workflows in the window

| Workflow | Where | Through |
| --- | --- | --- |
| Approve a folder as a source | Sources → Approve a folder | `source.approve` (tier 2). The prompt shows the exact folder, what a refresh would read and what it never reads. Approving reads nothing (the core checks only that the folder exists, on confirmation). Confirmed by **typing the folder's name**. Unsafe, overlapping and relative paths are shown as not possible before anything is asked |
| See what a source is and gives | Sources → Details | a summary from stored records only, with the indexed file names closed at the end ([INTERFACE_ARCHITECTURE.md](INTERFACE_ARCHITECTURE.md#source-details)) |
| Disable, enable, revoke a source | Sources → Details | `source.disable`, `source.enable` (tier 2), `source.revoke` (typed folder name; cannot be undone). Disabling and revoking narrow access, so no tier refuses them, the same rule that keeps pausing Secretary Mode always possible |
| Start a supervised refresh | Sources → Refresh | five stages, each previewed and confirmed separately; see below |
| Preview and confirm index changes | Refresh, stage 1 | `refresh.index`: the files, their status (approved, changed, pending, rejected, new), excluded and withheld files with reasons, and the changes since the last index |
| Review proposed commitments and facts | Refresh stages 3 and 4, then Review Queue | `refresh.candidates`, `refresh.facts` queue them; `review.approve`, `review.reject` and `review.defer` decide them. The Review Queue can show one kind at a time |
| Inspect a review item | Review Queue → Details | the exact source line, rule, confidence, file hash and the item's label |
| Project state and grounded evidence | Projects → Details | the derived project state (overall, status, focus, blockers, waiting, progress, missing, conflicts, urgency, confidence), each with its reason and evidence references (`path:line`), the status history (current and superseded), blockers, sources and evidence files. Derived on request, never stored |
| Initiatives | Initiatives | what Kaguya would bring up now, what was shown earlier, what is held back and why, and what you set aside; acknowledge, snooze and dismiss (`initiative.*`, tier 1), which change only the reminder |
| Preview and run bounded actions | Actions | every allowlisted application and the one screen capture, each with its preview; every registered action type with whether it may run now and **why or why not** (tier off, Secretary Mode paused, screen access off), and the permission tiers |
| The exact confirmation state | every prompt | the prompt, the tier, the risk, how to undo it (or that it cannot be undone), how to confirm, whether it reads the source, what blocks it, and "Nothing has changed yet" |

Commitment and Secretary Mode actions use the same dispatcher ([ARCHITECTURE.md](ARCHITECTURE.md#mutation-paths)).

## The protocol

1. **Prepare.** `POST /api/action` without `confirm` writes nothing. It returns `needs_confirmation`: the prompt, the dispatcher's preview (`automation.preview`), the problems that would refuse it (`can_confirm` is false if there are any) and a **prepared id**.
2. **Prepared ids are bound to the target and the inputs.** The id has three parts, `TTTTTTTT-EEEEEE-IIIIII`: the action and target, the target's current version, and a key over the inputs exactly as the dispatcher will use them (`automation.bind`). The dispatcher refuses a confirmation whose inputs differ from those prepared ("the inputs differ from the ones you prepared") and one whose target changed ("stale"). The server refuses a confirmation without a three-part id.
3. **Confirm.** The page sends the same inputs, the prepared id and the answer: `yes`, the commitment's 8-character id (delete), or the folder's name (approve or revoke a source). The dispatcher re-checks the target, tier, Secretary Mode and inputs immediately before executing, then writes `action.*` audit events and the `actions.json` ledger, as for every other interface.

### A refresh, one stage at a time

`POST /api/refresh {"source", "stage"}` runs one stage's preview: the core's own dry run (`refresh.preview_stage`, which calls `run_index`, `run_extraction`, `run_facts` or `run_closures` with `commit=False`). It needs Secretary Mode on and the source approved and enabled; otherwise it refuses, and a refusal while paused is audited as `read.refused` with nothing read. The preview saves nothing: the queue, snapshot, records and ledger are untouched, and the only write is the core's existing read audit entry (`index.preview`, `extract.preview`, `fact.preview`, `closures.preview`), as in the terminal. The file-approval stage reads nothing at all.

If the stage would save anything, the reply also carries the prepared confirmation, with the preview's digest as its one input. On confirmation the executor (`refresh.commit_stage`) **repeats the dry run first**. If the source no longer gives the same result, it refuses ("preview it again") and saves nothing. Otherwise it saves through the same core call the terminal uses. A forged digest is refused the same way, because the executor compares it with what the source gives now. Pausing Secretary Mode, turning tier 2 off, disabling or revoking the source between preview and confirmation all refuse.

| Stage | Reads | Saves on confirmation |
| --- | --- | --- |
| Index | every non-excluded file, to hash and scan it (contents discarded) | the file changes as review items, and the file list with sizes and hashes |
| File approval | nothing | the pending file items, approved as metadata-only memory |
| Proposed commitments | approved, unchanged, scanner-clean Markdown | candidates, queued for review (never commitments) |
| Proposed facts | the same | fact proposals, queued for review (never stored facts) |
| Possible closures | the files of the source's live commitments (nothing if there are none) | closure suggestions, queued for review (nothing completed) |

Skip moves to the next stage without saving. Each stage is a separate action type (`refresh.index` … `refresh.closures`), so its tier, audit and ledger entry are its own.

## Safety boundaries

- **The browser never reads source folders.** The page has no file APIs (no file inputs, pickers, `FileReader`, `file://`), makes requests only to its own `/api/` routes, and sends a folder only as text to approve. Views, details and prompts never touch a source folder (`tests/test_command_center.py` fails if they list, stat or open one). The only route that reads a source is `/api/refresh`, and only through the core's dry runs.
- **The browser makes no decisions.** Urgency tags, refresh availability and its reason, what blocks an action, which actions an item offers and every count come from the server.
- **Audit records hold ids, types, tiers and states.** No titles, source lines, excerpts, secrets or image bytes. An approval's action events name a hash of the folder (`folder-…`), never the path; the core's own `source.approved` event records the path, as it always has.
- **Nothing runs by itself.** There is no background loop, timer, scheduler, network access, voice or screen monitoring. A refresh reads only when the owner presses Preview, and saves only on Confirm.

## The two audit decisions

1. **Direct terminal commands stay a lower-level, owner-controlled path.** `kaguya commitment …`, `kaguya queue approve|reject|defer`, `kaguya fact …`, `kaguya mode on|off`, `kaguya source approve|enable|disable|revoke|exclude|allow`, `kaguya refresh PATH`, `kaguya index|extract|closures`, `kaguya secretary ack|snooze|dismiss` and `kaguya project …` call the core directly. They **bypass the automation permission tiers and the action ledger**: they write the core's own audit events, but no `action.*` events and no `actions.json` row, and a tier turned off does not stop them. The core's rules (Secretary Mode for reads, source permissions, exclusions, the scanner, required reasons, typed ids, confirmations, locking) still apply in full. They exist for setup, recovery and administration by the owner at the terminal. Every window, `kaguya item`, `kaguya action run`, Ask proposals and planning go through the dispatcher.
2. **A completion note is required everywhere.** The rule lives in the core (`CommitmentBook.transition`: "complete requires a reason", refused and audited as `commitment.refused`, like defer and reopen), so every path applies it the same way: `kaguya commitment complete ID --note TEXT` (`--note` is required), `kaguya item`, the desktop and `kaguya action run` (which refuse before the core is reached when the note is missing). An approved closure supplies its own note ("closed by approved closure …").

## Limitations

- A stage commit reads the source twice (the check, then the save). If a file changes in the moment between them, the save holds what it found, and the message says so, as in the terminal.
- Tiers, the application allowlist, screen access and delivery settings are shown, not changed, in the window; they change only in the terminal, with confirmation and audit.
- Projects are still created in the terminal (`kaguya project add`).
- The registry's `source.approve` and `refresh.*` types are meant for the window: `kaguya action run` has no flags for a folder path or a preview digest, so it refuses them with the missing input named. In the terminal, use `kaguya refresh PATH` and `kaguya source …`.
- The Actions view runs applications and the screen capture; item actions stay on their items.

## Design choices and deferred work

- **The core's renderer is shared.** It lives in `kaguya_desktop/static/core/` and is the primary visual presence, driven by the server's state and ring placement, and by the real voice session's events. The 3D render study (`kaguya_desktop/static/render-study/`) loads the same renderer with sample data and sample voice events, and is kept for reference. The design is a runic construct that turns through 360 degrees and breathes per state, with paused stillness, reduced motion and a validated voice hook.
- **The layout is full-screen and core-first:** the core is the page, and the views, details, privacy, answers and Ask are overlays above it.
- **Voice first.** The microphone button and the answer card are on the main screen, and typed questions are spoken too when voice is ready. Voice is off by default. The real microphone and Vosk recognition are not verified yet ([VOICE.md](VOICE.md)). There is no wake word, continuous listening or lip-sync.
- **There is no avatar.** The animated core is Kaguya's presence. A figure would be a separate later project with its own art direction.
- Changing tiers and settings from the window, creating projects from the window, and running a whole refresh in one confirmation are all deliberately not offered.
