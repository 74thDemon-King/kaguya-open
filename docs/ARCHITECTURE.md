# Architecture

## Scope

Kaguya is a local-first, privacy-preserving secretary prototype. It is deterministic and evidence-grounded by default, and every action needs the owner's confirmation. Its parts:

- **Safe local foundation:** permissions, exclusions, data models, persistence and an audit log, with a review queue, change detection, a local secrets scanner, hash-bound owner exceptions, memory deletion, inter-process locking and metadata retention.
- **Extraction:** deterministic, rule-based extraction of commitment candidates from approved Markdown memory ([EXTRACTION.md](EXTRACTION.md)).
- **Commitments:** a commitment lifecycle, proposed closures and explainable priority ([COMMITMENTS.md](COMMITMENTS.md)).
- **Briefing:** a deterministic briefing and an interactive item command ([BRIEFING.md](BRIEFING.md)).
- **Refresh:** a supervised `refresh` workflow, including a fact stage, and an explicit `init` ([REFRESH.md](REFRESH.md)).
- **Desktop interface:** a local window, shared read models and actions, layered text requests and owner-named projects ([INTERFACE_ARCHITECTURE.md](INTERFACE_ARCHITECTURE.md)). It is the normal operating surface: approving and revoking sources, the refresh stages, review, initiatives and bounded actions all run there ([COMMAND_CENTER.md](COMMAND_CENTER.md)).
- **Reviewed project facts:** short factual lines detected by fixed rules in approved Markdown, stored only after the owner approves each one, and grounded answers that cite them ([FACTS.md](FACTS.md)).
- **Intelligence:** a context layer over approved stored data that excludes revoked and disabled sources, a derived project state, grounded proposals, paraphrase coverage for every request type, fixed refusals, explained conclusions (`reasoning.py`), rejection codes for model output and a bounded evaluation suite ([INTELLIGENCE.md](INTELLIGENCE.md)).
- **Planning and decision support** ([PLANNING.md](PLANNING.md)).
- **Bounded initiative:** the secretary brief, initiative lifecycle and delivery settings ([SECRETARY.md](SECRETARY.md)).
- **Bounded automation:** an action registry, permission tiers and a single dispatcher ([AUTOMATION.md](AUTOMATION.md)). The desktop and `kaguya item` use the same dispatcher, so there is one mutation path for every interface (see [Mutation paths](#mutation-paths)).
- **Controlled environment access:** opening an allowlisted application and one explicitly confirmed screen capture ([ENVIRONMENT.md](ENVIRONMENT.md)).
- **Voice:** the voice session, the Vosk and AVSpeech adapters, a microphone and speaker adapter, push to talk on the main screen, and spoken answers to typed questions ([VOICE.md](VOICE.md)).
- **The core:** the animated geometric core as Kaguya's presence, the full-screen layout, and a distinct look for each state ([INTERFACE_ARCHITECTURE.md](INTERFACE_ARCHITECTURE.md)).
- **Conversation:** five kinds of answer, validated conversational wording by the local model, access questions and short-term follow-ups ([INTELLIGENCE.md](INTELLIGENCE.md), sections 13 to 15).
- **Source Details:** a summary of one source from stored records only ([INTERFACE_ARCHITECTURE.md](INTERFACE_ARCHITECTURE.md#source-details)).

There is no outbound network access, background or continuous observation, OCR or external integration. Voice is local push to talk, off by default. Its logic is tested with fake devices; the real microphone and Vosk hearing the owner are not verified yet ([VOICE.md](VOICE.md) lists what is proven and how). The only contact with the screen is one capture at a time, when the owner asks and confirms; the image is deleted when the action ends and nothing about it is stored. The desktop interface listens only on 127.0.0.1. Model assistance for Ask is optional, local, off by default and ships with no model ([MODEL.md](MODEL.md)): every rule stays deterministic and authoritative. It is a language interface around the deterministic core, never its replacement; the roles and the request pipeline are in [BOUNDARIES.md](BOUNDARIES.md). The one real provider, in-process llama.cpp (`llama_cpp`), works only where the owner installs llama-cpp-python and names a `.gguf` file in the data directory's `models` folder. If assistance is disabled, unavailable, invalid or unsafe, or the output is invalid, Ask falls back to the deterministic answer. The code has been exercised against synthetic fixtures; real sources are run only by the owner.

## Stack

| Choice | Reason |
| --- | --- |
| Python 3.9+ (macOS system Python) | Runs on a stock Mac and needs no installs. Every rule is deterministic. (An optional local-model boundary exists for Ask, off by default, with no model, runtime or dependency shipped: see [MODEL.md](MODEL.md).) |
| Standard library only | No dependency supply chain, and nothing that can reach the network on its own. The scanner uses `re`, hashing uses `hashlib`, the CLI uses `argparse`. |
| JSON + JSON Lines files | Readable with `cat`, easy to diff, and easy to migrate into SQLite later. |
| `unittest` | Built in, so tests run without installing anything. |

## Modules

```text
kaguya/
  models.py       Source, Project, ContextRecord, Commitment,
                  ProjectFact, AuditEvent, QueueItem
  safety.py       exclusion tiers, allow-pattern validation, secrets gate
  secret_scan.py  RegexSecretsScanner (standard library)
  permissions.py  SourcePolicy: approved sources, secretary mode, read gate
  indexer.py      scan_source, compare, run_index (preview or commit)
  review.py       ReviewQueue: add, list, approve, reject, defer
  store.py        JSON persistence with approval-gated memory writes
  audit.py        append-only, hash-chained audit log
  model_provider.py  optional local model boundary: Envelope, ProviderResult, NullProvider,
                  registry, the no-network/no-process/no-write Guard and bounded call()
  model_policy.py    model assistance for Ask: setting, grounding, validation, fallback
  reasoning.py    explanations of derived conclusions: rule, known, evidence strength,
                  uncertain, missing, what would change it
  model_llama.py     optional on-device provider: llama.cpp in process (llama-cpp-python),
                  one owner-named GGUF file in <data>/models, JSON grammar, deadline
  overrides.py    ExceptionRegistry: hash-bound owner exceptions for flagged files
  extraction.py   rule-based candidate extraction from approved Markdown memory
  facts.py        rule-based project-fact proposals, FactBook (retire, restore, delete),
                  provenance references
  commitments.py  CommitmentBook: lifecycle transitions, edits, deletion (no source reads)
  closures.py     proposed closures from approved new versions of source files
  priority.py     explainable ranking: a pure view, never writes
  briefing.py     build_briefing: a pure function over stored commitments and queue items
  refresh.py      Refresh: staged, confirmed workflow over index, approval, extraction, facts,
                  closures
  suppression.py  durable rejections of candidates and facts, kept past queue purges
  standing.py     Standing: whether a record's source is still approved and enabled
  locking.py      FileLock: fcntl.flock lock for the data directory
  projects.py     ProjectBook: owner-named projects with a stage (explicit commands only);
                  projects_named: the one exact-name rule
  context.py      build_context: approved stored data for a project, with provenance and versions
  state.py        derive_state: rule-based project state, never stored
  proposals.py    derive_proposals: grounded, non-mutating proposals
  next_actions.py ordered next actions with reasons, evidence and the command each needs
  planning.py     derive_plan / plan_for_project: plans, decision support, execution class
  initiative.py   initiative triggers, rules, lifecycle and the secretary brief
  delivery.py     delivery settings, quiet hours, and require_data_dir for every new writer
  views.py        read models for the desktop views, Kaguya's presence state, Today's orbit,
                  project state and empty-state guidance; detail() on request
  actions.py      the item protocol (desktop, kaguya item): offered actions, input forms and
                  prompts; it prepares and confirms, and hands every change to automation.run
  automation.py   bounded automation: the action registry (every interface mutation), permission
                  tiers, preview and the single dispatcher (run, cancel), plan classification
  launcher.py     the macOS platform adapter and the only process start: /usr/bin/open for an
                  allowlisted application; one /usr/sbin/screencapture into a temporary
                  folder that is always deleted
  ask.py          deterministic text requests answered in layers, grounded in approved facts
                  and commitments with a reference per statement (the voice entry point)
  voice.py        voice: state machine, guarded local provider interfaces, explicit
                  utterances, final-answer-only speech, visual state events (VOICE.md)
  voice_profile.py  bounded presentation profiles and visual behavior contracts
  voice_vosk.py   speech-to-text adapter (Vosk, in process; the owner installs the runtime)
  voice_avspeech.py text-to-speech adapter (AVSpeechSynthesizer via PyObjC)
  voice_avaudio.py  microphone and speaker (AVAudioEngine via PyObjC; in memory, bounded,
                  opened only by an explicit Start Listening)
  voice_config.py voice settings (off by default), status and recovery sentences
  voice_mainloop.py the main thread's run loop, lent to one speech render at a time
  conversation.py the five answer kinds, conversational topics and the question catalogue
  chat_check.py   the validator for conversational replies a model wrote
  continuity.py   short-term follow-ups, in memory only
  manner.py       the fixed openings and invitations beside an answer
  access.py       access questions, from stored permission records
  source_summary.py  Source Details: one source, from stored records only
  cli.py          python3 -m kaguya
  errors.py       one exception type per refusal reason

kaguya_desktop/   python3 -m kaguya_desktop (separate package: it is the only code that
  server.py       opens a socket, a listening one on 127.0.0.1, token- and Host-checked)
  static/         index.html, app.css, app.js, core-mark.svg (the tab icon) and core/ (the
                  WebGL2 core); no external assets. The core fills the page, with overlays
  phone.py        only with --phone-core: a second, read-only listener on one private address
                  of the Mac, which serves the core and one word of state (PHONE.md)
  phone/          that page: index.html, phone.css, phone.js
```

## Flow

```text
source approve PATH       (no read; refuses broad or locked folders)
mode on
index PATH                 dry run: scan + compare, print, save nothing
index PATH --commit        scan + compare → queue items (pending) + snapshot
queue approve ID           queue item → approved ContextRecord (memory)
queue reject ID            closed; never becomes memory
queue defer ID             stays open
```

### Scanning a source (`scan_source`)

1. Secretary mode must be on; otherwise `SecretaryModeOff`, with no filesystem access.
2. The source must be approved and enabled; otherwise `SourceNotApproved`, with no filesystem access.
3. Walk the folder without following symlinks. Directories excluded by any tier are pruned, so they are never entered.
4. Every remaining file passes `SourcePolicy.check_read`.
5. Each file's bytes are read locally (up to 5 MiB), hashed with SHA-256 and passed through `require_clean_content`. The file is **withheld** if the scanner flags it, if it is too large to scan, or if it cannot be read. The one exception: the scanner flags it, but an owner exception matches its exact path and hash.
6. Only path, size, modification time and hash are kept. The bytes are discarded.

### Change detection (`compare`)

Each scan is compared with the source's last **committed** snapshot (`snapshots.json`):

- **added:** in this scan, not in the snapshot;
- **modified:** in both, with a different SHA-256;
- **removed:** in the snapshot, not in this scan, and not withheld now. A file that becomes withheld is reported as withheld, not as removed;
- **unchanged:** same hash. These are not queued.

A dry run never updates the snapshot, so repeated previews compare against the same baseline.

### Review queue

`review_queue.json` holds `QueueItem`s with source id, source root, relative path, change kind, candidate reason, scan time, run id, metadata after the change and metadata before it. Queue items are **not memory**: they record what the owner has been asked to decide.

Statuses are `pending`, `deferred` (both open), `approved`, `rejected`, `superseded` and `withdrawn`:

- **superseded:** a newer committed run produced an item for the same path;
- **withdrawn:** the source was revoked before a decision.

A closed item cannot be decided again. Approval refuses items whose source is no longer approved.

On approval, a `ContextRecord` is created with `source_id`, `source_root`, `path`, `run_id`, `review_item_id`, `change`, `observed_at` (the scan time), `origin=observed` and the metadata. The record's id equals the queue item's id, so a retried approval cannot create a duplicate. The store refuses a context record that is unapproved or lacks a source and path.

### Extraction (`extraction.py`)

```text
extract PATH [--commit]
  1. secretary mode on; source approved and enabled           (no reads otherwise)
  2. select the latest approved ContextRecord per Markdown path (stored data only)
  3. for each: check_read → size ≤ 5 MiB → read → SHA-256 must equal the approved
     hash → secrets scan must pass (owner exceptions ignored) → UTF-8 decode
  4. apply line rules (checkbox, marker, ownership, deadline) → candidates
  5. drop duplicates by fingerprint (source, path, rule, normalised title)
  6. preview: print; --commit: add as `candidate` queue items under the lock
  7. audit extract.preview / extract.run (paths and counts, never line text)
```

Other Markdown files known from the snapshot and the queue (pending, deferred, rejected, withheld, never queued) are reported as skipped **without being opened**.

A `candidate` queue item (`QueueItem.kind`) holds the candidate in `data`:
- source path and hash, line number and exact line text;
- rule, type, title and next action;
- due date, date text and date note;
- owner and its basis;
- confidence, `status: proposed`, the label and the fingerprint.

Candidate items never supersede other items. On approval they become a `Commitment`, never a ContextRecord:

| Commitment field | Value |
| --- | --- |
| `id` | the queue item's id |
| `origin` | `rule_detected` |
| `owner` | `None` when unassigned |
| provenance | `source_id`, `source_path`, `source_root`, `source_hash`, `line`, `source_text`, `rule`, `fingerprint`, `review_item_id` |

`Store.save_commitment` refuses an id that already exists, so an approved commitment is never overwritten automatically. A bare deadline has no next action and is refused until the owner supplies one (`--next-action`).

### Project facts (`facts.py`)

See [FACTS.md](FACTS.md). `run_facts` uses the same gates as extraction (`approved_markdown`, `read_approved`) and adds `fact` items to the Review Queue; `ReviewQueue._approve_fact` is the only path that stores a `ProjectFact`, and `Store.save_fact` refuses an unapproved fact or one without provenance. `project_id` is set only when exactly one project maps the source. `FactBook` retires, restores and deletes (to a content-free tombstone). Answers and the briefing read `facts.json` and compare each fact's file hash with the latest approved version from `context_records.json`, to mark a reference "file changed since".

### Context, state and proposals (`context.py`, `state.py`, `proposals.py`)

See [INTELLIGENCE.md](INTELLIGENCE.md). `build_context` reads `config.json`, `projects.json`, `facts.json`, `commitments.json`, `context_records.json` and `review_queue.json` without the lock, reuses `rank()`, `approved_versions` and the fact provenance references, and returns elements that each keep source id, path, line, file version and approval. Facts and commitments from revoked sources are listed in `excluded` and kept out of everything downstream. `derive_state` and `derive_proposals` are pure functions over the context. Ask's project questions and the briefing's Project state section use them; nothing in the path writes.

### Initiative and delivery (`initiative.py`, `delivery.py`)

See [SECRETARY.md](SECRETARY.md). `evaluate` builds the context for every approved source and each project's plan, applies the trigger rules, merges by subject, orders by urgency, and classifies each initiative against its stored lifecycle record and the delivery settings. It writes nothing. `deliver` (called by `kaguya secretary brief` only when delivery is on, Secretary Mode is on and the date is today) and `Lifecycle` (acknowledge, snooze, dismiss) are the only writers, under the lock, to `initiatives.json` and `settings.json`, each transition audited. Neither ever changes a commitment, fact, project or source.

### Bounded automation (`automation.py`, `launcher.py`)

See [AUTOMATION.md](AUTOMATION.md). `instances` derives every action that could run now from stored data (views, projects, eligible approved commitments, open review items, the Secretary Mode switches, current initiatives, allowlisted applications and the screen), each with a two-part id over its type, target and target version. `preview` writes nothing. `run` is the only path that executes: it re-validates everything immediately before calling the registered executor, which is an existing core function (`CommitmentBook` lifecycle, edit and delete methods, `ReviewQueue` approve, reject, defer and add, `SourcePolicy.set_secretary_mode`, `initiative.Lifecycle`, or the `launcher` adapter). It writes the audit events and `actions.json`. Permission tiers and the application allowlist live in `settings.json` and change only through `Permissions`, with confirmation and audit. `launcher.py` is the one module exempt from the subprocess ban; it runs fixed `/usr/bin/open` and `/usr/sbin/screencapture` argument lists without a shell. For `capture_screen_once`, the executor checks screen access again, then holds `launcher.captured_screen()` open just long enough for one fixed `screencapture` call, and the adapter deletes its temporary folder on every exit. Its audit events hold only id, type, tier, display, state and error type. See [ENVIRONMENT.md](ENVIRONMENT.md).

### Commitment lifecycle (`commitments.py`)

`CommitmentBook` is the only code that changes an approved commitment, and it does so only on an explicit owner command. States are `open`, `in_progress`, `deferred`, `completed` and `deleted`; `proposed` and `rejected` are the candidate's queue statuses. Allowed transitions are one table (`TRANSITIONS`); anything else is refused and audited as `commitment.refused`.

Each change:
1. appends `{at, action, changes: {field: [old, new]}, reason}` to the commitment's `history`, so prior values stay with the record;
2. writes it with `Store.replace_commitment`, which refuses an id that does not exist and an unapproved record. Creation still goes only through `save_commitment`, which never overwrites;
3. audits `commitment.changed` with the id, action, **field names** (not values), state transition and reason.

Only `title`, `owner`, `due` and `next_action` are editable. Provenance (`source_id`, `source_path`, `source_root`, `source_hash`, `line`, `source_text`, `rule`, `fingerprint`, `review_item_id`, `origin`) is refused. Deletion needs `confirmed=True`, replaces the record with a tombstone (id, fingerprint, review-item id, times, `state: deleted`, no content), removes its candidate and closure queue items, and audits `commitment.deleted` with a `record_sha256`. The tombstone's fingerprint stops extraction from proposing the same line again.

None of this reads a source, so it works with secretary mode off.

### Proposed closures (`closures.py`)

```text
closures PATH [--commit]
  1. secretary mode on; source approved and enabled                  (no reads otherwise)
  2. for each live, rule-detected commitment of the source:
       approved record says the file was removed  → file_removed (no read)
       approved record hash = commitment hash     → still present (no read)
       otherwise read the approved version (same gates as extraction) and compare:
         same fingerprint found      → still present (moved lines are fine)
         same checkbox, now ticked   → checked
         title still in a line       → candidate_changed
         otherwise                   → line_removed
  3. dedupe by (commitment, kind, current file hash) against every closure item
  4. preview: print; --commit: add `closure` queue items under the lock
  5. audit closures.preview / closures.run (ids, kinds and counts; no line text)
```

An unapproved new version of the file is never read: the commitment is skipped with "changed since it was approved; re-index and approve the new version first". Approving a closure item calls `CommitmentBook.complete` with a note naming the closure; it is refused if the commitment is no longer live. Rejecting it leaves the commitment unchanged, and the same proposal is not repeated for that file version.

### Supervised refresh (`refresh.py`)

`Refresh.preflight` uses only stored data: the data directory must exist (it is never created; `kaguya init` creates it), secretary mode must be on, and the path must be an enabled approved source or not overlap any approved source. The owner then types the folder name; until then the folder is not touched, not even with `stat`. Approving a new folder happens on that confirmation, through `approve_source`.

Each later stage first runs the existing function as a dry run, then asks for its own confirmation before the committing call: `run_index(commit=True)`, `ReviewQueue.approve` for this source's pending file items, `run_extraction(commit=True)` and `run_closures(commit=True)`. `y` saves, `s` skips, anything else stops. The CLI refuses to run it without a terminal.

`Scan.excluded_paths` (new) records each excluded file or pruned folder with its tier and pattern, so the preview can say why it was not read. `read_approved` (used by extraction and closures) now compares the file's size with the approved size before opening it; a different size is skipped unopened.

### Briefing (`briefing.py`) and the item command

`briefing_from_store` reads `config.json`, `commitments.json` and `review_queue.json` with plain reads, without the lock, and passes them to `build_briefing(commitments, queue_items, today, horizon_days, focus_limit)`, a pure function that returns sections of `Line`s (id, title, reason, source reference, label). It uses `rank()` for focus and ordering. Nothing in the path opens a source, creates the data directory, takes the lock or appends to the audit log; tests compare every data file's bytes and modification time before and after. The CLI renders text (5 entries per section unless `--all`) or JSON.

`kaguya item ID` resolves an id against commitments and open queue items (falling back to closed items), shows it, and lists the allowed actions (those whose registered action type applies to the item's state; the commitment transitions come from `TRANSITIONS`). In a terminal it collects inputs, prepares the action (`actions.perform` without a confirmation, which writes nothing and returns the prompt and action id), asks for confirmation (a typed id for delete, `y` otherwise), and confirms that action id through the automation dispatcher, which calls the existing `CommitmentBook` or `ReviewQueue` method. When not in a terminal it changes nothing.

### Desktop interface (`views.py`, `actions.py`, `ask.py`, `kaguya_desktop`)

See [INTERFACE_ARCHITECTURE.md](INTERFACE_ARCHITECTURE.md). The animated geometric core fills the window (a WebGL2 drawing in `static/core/`, shared with the render study, showing Kaguya's state and up to four of Today's items on their Now, Soon and Later rings). Above it are a minimal top bar, the microphone button, one answer card, and overlays the owner opens: Views, the chosen view, the selected item, Privacy and Secretary Mode, and Ask. `presence()` derives Kaguya's state (Paused, Alert, Review, Focused, Calm; Paused first) and `today()` adds the orbit placement with each item's reason and group (project, or else source folder), project or source state and the empty-state guidance with one next step, so the browser decides nothing about the work. `app.js` passes the core what it is given: the server's state word and its ring placement. The core draws a per-state look (a 4.4–8 s breath, slow turn and orbits), holds completely still when Paused or under Reduce Motion, and reads, requests, stores and acts on nothing. The views build dictionaries from stored data using `briefing_from_store`, `rank`, snapshots and the audit log; level-3 data (provenance, history, evidence, allowed actions) comes only from `detail()`. `POST /api/action` is the only way the interface changes anything. It goes through `actions.perform`, which checks the action against the item's state and, without `confirm`, returns the prompt and the action id and writes nothing. The confirmation must carry that action id; `actions.perform` then hands it to the automation dispatcher (`automation.run`), which re-checks the tier, Secretary Mode, the target's version and inputs and runs the registered executor, which calls the same `CommitmentBook`, `ReviewQueue` or `SourcePolicy` method as the CLI. `kaguya item` uses the same path. The server handles one API request at a time, because `FileLock` serialises processes, not threads. `ask.respond` computes the deterministic answer (`respond_deterministic`) and passes it to `model_policy.assist`, which returns it unchanged unless model assistance is on and a validated model result applies ([MODEL.md](MODEL.md)). The pipeline is: the rules first; model interpretation only of unknown or unresolved requests (`ask.Unresolved`) into a structured `KaguyaRequest`; the rules' answer to it; and model phrasing only of answers with approved evidence ([BOUNDARIES.md](BOUNDARIES.md)). No core module imports the model layer.

### Mutation paths

Every change Kaguya makes on behalf of an interface runs through one dispatcher, `automation.run`, as a registered action type:

| Entry point | Path |
| --- | --- |
| Desktop (`POST /api/action`) | `actions.perform` (prepare, then confirm with the action id) → `automation.run` → executor → core |
| Desktop refresh (`POST /api/refresh`, then `/api/action`) | `actions.prepare_stage` → `refresh.preview_stage` (the core's dry run; nothing saved); confirm with the prepared id → `automation.run` → `refresh.commit_stage` (repeats the dry run, refuses a changed digest) → core |
| `kaguya item ID` | the same as the desktop |
| `kaguya action run ID`, `kaguya screen capture` | `automation.run` → executor → core or `launcher` |
| Ask, planning, the secretary brief | propose only: they return an action id and command, and never call `run` |

Below the dispatcher, business rules live only in the core (`CommitmentBook`, `ReviewQueue`, `SourcePolicy`, `initiative.Lifecycle`, `launcher`). The dispatcher adds permission tiers, Secretary Mode for tier 3, stale-target and permission re-checks immediately before execution, confirmation, `action.*` audit events and the `actions.json` ledger. `actions.py` holds presentation only (labels, consequences, prompts); which actions an item offers and their inputs come from the registry, so the two cannot drift (`tests/test_action_paths.py`).

**Direct terminal commands bypass the automation tiers and the action ledger**, by design. The owner's terminal commands that name a record directly (`kaguya commitment start ID`, `kaguya queue approve ID`, `kaguya fact retire ID`, `kaguya mode on`, `kaguya source approve`, `kaguya secretary ack ID` and the others) call the core directly. They are the core's own terminal front end, with its confirmations (`--yes`, typed ids) and audit, and they are not interface mutations: permission tiers do not apply to them, as tiers govern what the interfaces and automation may carry out. They write no `action.*` events and no `actions.json` entry; the core's own audit events, confirmations, Secretary Mode for source reads and every core rule (including the required completion note) still apply. They remain as an explicit, owner-controlled lower-level path for setup, diagnostics, recovery and advanced administration; the full list is in [COMMAND_CENTER.md](COMMAND_CENTER.md#the-two-audit-decisions). Settings changes (`kaguya action tier`, `action app`, `screen enable`, `secretary set`) go through their own confirmed, audited owner functions (`automation.Permissions`, `delivery.Settings`).

### Priority (`priority.py`)

`rank(commitments, today)` is a pure function over stored commitments: it returns `Ranked` views with a band, a score, separate urgency and importance labels and plain-language reasons. It never writes, so ranking can never reorder, change or delete stored data. Points, thresholds and examples are in [COMMITMENTS.md](COMMITMENTS.md).

## Exclusion tiers

Matching is case-insensitive and applies to every path component. Allow and source patterns are also matched against the whole relative path.

| Tier | Contents | Can the owner lift it? |
| --- | --- | --- |
| Locked | `.env*`, `*.env`, keys and certificates (`*.pem`, `*.key`, `*.p12`, `id_rsa*`, …), password databases, `.ssh`, `.gnupg`, `.aws`, `.kube`, `.docker`, `.netrc`, `.npmrc`, `.git-credentials`, `.git`, `.obsidian`, Keychains; config/data files whose name has a sensitive **token** (see below), such as `client_secret.json` or `db-password.txt`; bare files or folders named exactly `secrets`, `credentials`, `token`, … | No |
| Default | every hidden file and folder (`.*`), `node_modules`, `vendor`, `venv`, `__pycache__`, `dist`, `build`, `out`, `target`, `.next`, `Pods`, `DerivedData`, `coverage`, `Thumbs.db`, … | Yes, per source, with `--allow PATTERN` |
| Source | patterns the owner adds with `--exclude` | They are the owner's own |

How lifting is kept safe:
- The locked tier is checked **before** allow patterns, so nothing can lift it.
- `validate_allow_patterns` also refuses allow patterns that name a locked item, or that match everything (`*`, `**`). Those patterns would have no effect, so refusing them gives a clear error instead of a silent no-op.
- Every allow change is audited, and active allow patterns are shown by `kaguya sources`.

### How specific cases are handled

- **Hidden files:** default-tier, so `.github/` can be allowed per source. Hidden items that can hold credentials (`.ssh`, `.aws`, `.git`, `.obsidian`, `.env`, …) are in the locked tier.
- **Names containing `token`, `secret`, `password` and `credential`:** only config and data files (`.json`, `.yaml`, `.txt`, `.plist`, …) and exact bare names are locked. Prose and code such as `tokenizer.py` or `secret-santa.md` are indexed, and their **content** is scanned instead.
- **Broad folders:** `/`, `/Users`, the home folder and its parents, `~/Library`, and any path inside a locked folder cannot be approved.

## Secrets scanner

`RegexSecretsScanner` reports rule names, never matched text, so findings can be logged safely.

| Rule | Example shape |
| --- | --- |
| `private-key-block` | `-----BEGIN … PRIVATE KEY-----` |
| `aws-access-key-id` | `AKIA` + 16 characters |
| `github-token` | `ghp_…`, `github_pat_…` |
| `slack-token` | `xoxb-…` |
| `api-key-sk` | `sk-…`, `sk-ant-…`, `sk-proj-…` |
| `stripe-live-key` | `sk_live_…` |
| `google-api-key` | `AIza…` |
| `jwt` | `eyJ….eyJ….…` |
| `url-credentials` | `scheme://user:password@host` |
| `quoted-secret-assignment` | a sensitive name assigned a quoted value of 8+ characters with no spaces: `api_key = "…"`, `"client_secret": "…"`, `--password="…"` |
| `env-secret-assignment` | an upper-case sensitive name assigned an unquoted 8+ character value at the end of a line: `export SERVICE_TOKEN=…` |

### Token-aware keyword matching

The two assignment rules, and the locked name rule, decide whether a *name* is sensitive by splitting it into word tokens. Matching parts of words was dropped after it withheld Kaguya's own `SECRETARY_MODE_ON = "secretary_mode.on"`.

- **Splitting:** names split on any non-alphanumeric character and on camelCase boundaries. `client_secret` → client, secret; `apiSecretKey` → api, secret, key; `SECRETARY_MODE_ON` → secretary, mode, on.
- **Sensitive if** a whole token is one of `secret(s)`, `password(s)`, `passwd`, `pwd`, `passphrase`, `credential(s)`, `token(s)`, `apikey(s)`, or two adjacent tokens are `api key`, `api keys`, `access key` or `private key`.
- **Environment names** also count a lone `key` (`STRIPE_KEY`) but not `pwd`, because the shell's `PWD` holds a directory.
- **Not sensitive** merely by containing a fragment: `secretary`, `secretariat`, `tokenizer`, `passwordless`, `credentialing`, `monkey`, `keyboard`.
- **Fail-closed behaviour is unchanged.** Every assignment in a file is checked, so a harmless `secretary` line does not hide a real `secret_key = "…"` elsewhere in the same file.
- **Defensive guard.** The regex also refuses to start a name in the middle of a word. Python's regex already takes the leftmost match, so this guard has no observable effect today; it is kept against future pattern changes.

Fail-closed behaviour:
- A flagged file is withheld: not indexed, not queued and not in the snapshot.
- Files over 5 MiB and unreadable files are withheld.
- With no scanner configured, `require_clean_content` refuses all content.
- If the scanner raises an error, the index run aborts and nothing is queued.

### Known false positives (accepted)

- Placeholder values that look real, such as `password = "changeme123"`, or example keys in documentation and tests.
- Long random-looking strings assigned to names with a sensitive token, such as `csrf_token = "test-fixture-1"`, or, in environment files, a `*_KEY` cache key.
- Notes that discuss credentials and quote a realistic sample.
- Every file over 5 MiB (videos, large PDFs, datasets) is withheld regardless of content.
- Locked-by-name config files such as `token-budget.json` or `password-policy.txt`. Whole-token matching keeps these locked, while `secretary-notes.txt` and `tokenizer_config.json` are no longer locked.

Withheld files are listed with their rule names and hash in the index output and the audit log, so the owner can inspect them by hand and, if appropriate, grant an owner exception (below).

### Owner exceptions (`overrides.py`)

A scanner finding can be lifted for one file, only by `kaguya exception grant FILE --sha256 HASH --reason TEXT`. Granting:

1. Refuses any path with a locked component (`.env`, `.ssh`, `*.pem`, `.git`, …). Locked locations can never be covered.
2. Applies every read gate: secretary mode on; source approved and enabled; path not excluded. An exception never lifts an exclusion.
3. Re-reads the file and requires that the scanner flags it. Files withheld as too large or unreadable cannot be excepted.
4. Requires the owner to supply the SHA-256 shown by the preview: the full hash, or at least 12 hex characters of it. If the file changed after the owner reviewed it, the grant is refused.
5. Stores the **full** hash, the rule names and the reason in `exceptions.json`, replacing any earlier exception for the same path. The grant is audited with path, hash, rules and reason.

At index time a flagged file is indexed only when an exception matches its source, path **and** current hash. Its metadata then carries `secrets_exception: <id>`, which flows into queue items and approved memory. If the content changes, the file is withheld again with a message that it must be re-approved. Revoking an exception or its source withholds the file again; both are audited.

### Known false negatives

Secrets in formats not covered above, base64-encoded or split secrets, unquoted YAML values, and secrets inside compressed or binary files (PDFs, archives, images).

## Memory deletion

`kaguya memory delete ID` asks the owner to type the record's short id; non-interactive use needs `--yes`. `Store.delete_context_record(ref, confirmed=True)` is the only deletion path. An unconfirmed call is refused and audited.

Deletion removes:
- the record from `context_records.json`;
- the approved queue item it came from, which held the same path and metadata.

The `record.deleted` audit event keeps only:
- the record id, source id and review-item id;
- `record_sha256`, a SHA-256 of the deleted record's JSON, which proves what was deleted without keeping it;
- the deletion time.

It does **not** keep the path, size or file hash.

Two things are deliberately unchanged:
- **The snapshot.** It still lists the file, so an unchanged file is not proposed again; if the file changes, it is proposed as *modified*.
- **Earlier audit events,** such as `queue.added` and `queue.approved`, which name the path. The audit log is append-only and is never rewritten, so a path that was once approved stays visible in history. Removing it would require a separate, audited log-compaction design (deferred).

## Locking (`locking.py`)

Every write to a JSON file, and every audit append or read, happens while holding `<data dir>/.lock` through `fcntl.flock`.

Operations that read, change and write back hold the lock for the whole sequence. These are policy changes, queue add/approve/reject/defer/purge, a committed index (compare, queue, snapshot), exception grant/revoke and memory deletion. The lock is re-entrant within one process.

- **Contention:** a second process waits up to 10 s (configurable) and then fails with "Another Kaguya process is writing…; nothing was changed".
- **Stale locks:** the kernel releases a flock when its holder exits or is killed, so a leftover `.lock` file never blocks; its pid and time text is informational only. The file is never deleted, which avoids a race between two lock files with the same name.
- **Safe recovery:** JSON writes go to a temporary file and are renamed into place only after `fsync`. A failed write leaves the previous file intact and no temporary file, and always releases the lock.
- **Limits:** the lock is not thread-aware, and flock is unreliable on network or cloud-synced folders. Keep the data directory on a local disk, outside iCloud Drive.

## Metadata retention

| Store | What it keeps | Kept until |
| --- | --- | --- |
| `review_queue.json` | file items: source id and root, relative path, change kind, reason, scan time, run id, size, mtime, SHA-256 (before and after), status, decision time. Candidate items: the candidate fields above, **including the exact source line** | Pending: until decided. Approved: until its memory record is deleted. Rejected/superseded/withdrawn/deferred: until purged |
| `snapshots.json` | per source: every indexed file's path, size, mtime, SHA-256; withheld paths with reason, rule names and SHA-256 | Replaced by each committed index; deleted when the source is revoked |
| `exceptions.json` | source id, path, full SHA-256, rule names, reason, grant time | Until revoked, or until the source is revoked |
| `context_records.json` | approved memory with provenance | Until deleted with `memory delete` |
| `commitments.json` | approved commitments, including the exact source line of rule-detected ones, and each one's change history with prior values | Until deleted with `commitment delete`, which leaves a content-free tombstone (id, fingerprint, times) |
| `review_queue.json` fact items | category, **the exact source line**, line number, rule, confidence, file SHA-256, fingerprint, version key | Pending: until decided. Approved: until the fact is deleted. Rejected/deferred: until purged (a purged rejection may be proposed again) |
| `facts.json` | approved project facts, **including the exact source line**, with source, path, line, rule, file hash, approval time, state and history | Until deleted with `fact delete`, which leaves a content-free tombstone (id, category, rule, source id, project id, fingerprint, approval and deletion times). Retired facts are kept as history |
| `review_queue.json` closure items | commitment id and title, original and evidence line text, file hashes before and now | Until purged; removed when their commitment is deleted |
| `initiatives.json` | per initiative: id, type, subject kind and id, evidence key, state, reason, snooze time, transition history. No titles, messages or source text | Kept; a record whose evidence no longer applies is marked resolved |
| `settings.json` | delivery settings, permission tiers, the application allowlist (names and bundle ids) screen access (on/off and the display number) and model assistance (on/off, provider name, timeout, model file name, context size) changed by the owner, and the time of the last delivery. Never an image, a path, text, a prompt or model output | Until changed by a confirmed owner action |
| `actions.json` | action ledger: per action id, its type, target kind and id (an application identifier for apps), standing (confirmed, completed, cancelled, failed) and history. No titles, reasons or text | Kept; it is what makes repeats idempotent and cancellations stick |
| `audit.jsonl` | every event, including paths in index, queue and exception events | Forever (append-only) |

`kaguya queue purge` previews by default. With `--yes`, it removes items whose status is rejected, superseded or withdrawn; deferred items are removed only when named with `--status deferred`, and `--older-than DAYS` limits it by decision time. Approved and pending items cannot be purged (refused before any change), so approved memory and its provenance link cannot be removed by accident. Purges are audited with counts by status and item ids, not paths.

Purging a rejected item does not cause it to be proposed again: the snapshot still lists the file, so it returns only if the file changes.

## Audit log

Each event has `timestamp`, `event_type`, `source` (a path or `system`), `outcome`, `details`, `prev_hash` and `hash`. The file is opened only for appending, with mode 0600; `AuditLog` has no update or delete method; a corrupt line fails closed and blocks further writes.

Events recorded:

| Area | Events |
| --- | --- |
| Sources | `source.approved`, `.enabled`, `.disabled`, `.revoked`, `.exclusions_changed`, `.allow_changed`, `.refused` |
| Secretary mode | `secretary_mode.on`, `secretary_mode.off` |
| Indexing | `index.preview` (dry run), `index.run` (commit), with counts and withheld paths and rules |
| Queue | `queue.added` (with superseded ids), `.approved`, `.rejected`, `.deferred`, `.withdrawn`, `.refused` |
| Persistence | `record.persisted`, `record.refused`, `record.deleted` (tombstone) |
| Retention | `queue.purged` |
| Extraction | `extract.preview`, `extract.run` (files read, skipped with reasons, counts, queued ids; no line text) |
| Commitments | `commitment.changed` (id, action, field names, from/to state, reason), `commitment.deleted` (id, `record_sha256`, queue items removed, reason), `commitment.refused` |
| Facts | `fact.preview`, `fact.run` (files read, skipped with reasons, counts, queued ids; no line text), `fact.changed` (retire, restore, with reason), `fact.deleted` (id, `record_sha256`, queue items removed, reason), `fact.refused` |
| Closures | `closures.preview`, `closures.run` (files read, skipped with reasons, proposed ids and kinds; no line text) |
| Exceptions | `exception.granted` (path, hash, rules, reason), `exception.revoked`, `exception.refused` |
| Actions | `action.attempted`, `.confirmed`, `.completed`, `.cancelled`, `.refused`, `.failed` (id, type, tier, target kind and id or application identifier; reason or error type; never titles or text) |
| Voice | `voice.utterance`, only when an interface passes the audit log to a voice session, as the desktop server does (correlation id, a fixed reason word, the states visited; never audio, transcripts or answers); voice setting changes as `settings.changed` / `settings.refused` |
| Reads | `read.refused`: secretary mode off, unapproved path, disabled source, excluded path |

**Remaining limitation:** the hash chain detects editing, deleting or reordering of any event *before* the newest one, but not deletion of the newest events, since nothing outside the file records where the chain should end. `kaguya audit --verify` prints the current head hash so the owner can note it elsewhere; a later run with a different head and fewer events shows that events were removed. A test (`test_tail_truncation_is_a_known_limitation`) documents this.

## Data directory

`--data-dir`, else `$KAGUYA_DATA_DIR`, else `~/.kaguya`. Created with mode 0700; files 0600.

```text
.lock                  inter-process lock (never deleted)
exceptions.json        owner exceptions
config.json            secretary mode + approved sources (with exclude/allow)
review_queue.json      queue items (metadata only)
snapshots.json         last committed scan per source: path → size, mtime, sha256; withheld paths
context_records.json   approved context records only
commitments.json       approved commitments only
facts.json             approved project facts and fact tombstones only
suppressions.json      rejections kept past queue purges (no excerpts)
initiatives.json       secretary initiative lifecycle (ids, types, states; no titles or text)
settings.json          delivery settings, permission tiers, application allowlist, screen access,
                       model assistance, last delivery
models/                optional, created by the owner: the one .gguf file named by
                       `kaguya model file` (never listed, never written by Kaguya)
actions.json           action ledger (ids, types, targets, states; no titles or text)
projects.json          projects
audit.jsonl            one AuditEvent per line
```

Every JSON file carries `schema_version`. Files are written atomically. Revoking a source deletes its snapshot and withdraws its open queue items; approved context records remain until a future delete flow.

## Assumptions

1. **Approval is an explicit owner command.** `source approve`, `queue approve` and `record.approve()` stand in for owner actions; nothing calls them automatically.
2. **Listing a folder counts as reading it.** Secretary mode off blocks directory listing, `stat` and file reads.
3. **Reading for safety is acceptable.** Kaguya reads the bytes of approved, non-excluded files locally to hash and scan them. The bytes are discarded immediately and never stored, logged or transmitted.
4. **Queue items and snapshots are not memory.** They hold paths, sizes, times and hashes, so the owner can decide; memory is only `context_records.json`, `commitments.json` and `facts.json`. They are still personal metadata, so they stay in the owner-only data directory.
5. **Reviewing does not require secretary mode.** Approving, rejecting and deferring use stored metadata and read no source, so they work while secretary mode is off.
6. **A single local user.** Processes are serialised by the data-directory lock.
7. **Hashes of flagged files are kept.** Snapshots and exceptions keep the SHA-256 of withheld files so an exception can be bound to an exact version. The hash of a whole file does not reveal its contents in practice. A file whose entire content is a short, guessable value could in principle be confirmed by hashing guesses; this is accepted.
8. **Candidate items hold one line of source text.** File items hold only metadata, but a candidate keeps its exact line, up to 500 characters, so the owner can judge it. The line comes only from an approved, scanner-clean version of an approved Markdown file, and it never enters the audit log.
9. **Reviewing commitments does not require secretary mode.** Listing, showing, editing, completing, deferring and deleting use stored data only. Checking for closures reads source files, so it requires secretary mode.
10. **Owner reasons may enter the audit log.** Reasons for defer, reopen, importance, overrides and deletion are recorded in `commitment.changed` events; field values (titles, owners, dates) are not. Do not put sensitive text in a reason.
11. **Importance is never inferred.** Unrated commitments count as normal and the explanation says so.
12. **Generating a briefing is not an auditable event.** It reads only stored data and changes nothing, so, like `commitments` and `queue list`, it writes no audit record. Acting on an item through `item` is audited as the equivalent command, plus the dispatcher's `action.*` events.
13. **A preview is audited but saves nothing else.** "Saves nothing" means no queue item, snapshot, memory, commitment or configuration; the audit event recording the read is still written.
14. **`init` is the only command meant to create a data directory.** `refresh` refuses without one. Some other commands (`source approve`, `mode on`) create it on their first write; see deferred decisions.
15. **Viewing is not an auditable event.** Opening a view, a detail or an answer writes nothing; reading the audit log takes the shared lock briefly, which rewrites only the holder note in `.lock`. Actions taken in the window are audited as the equivalent commands, plus the dispatcher's `action.*` events and an `actions.json` ledger record. Preparing an action (the prompt) writes nothing; declining at the prompt writes nothing either.
16. **The loopback interface is trusted to the owner's login session.** The token stops other web pages and other users' browsers; it does not stop software already running as the owner, which could read the data directory directly anyway.
17. **Approved fact excerpts are stored locally after explicit approval.** A fact item in the queue holds one exact line, like a candidate. Approving it stores that line in `facts.json`, in the owner-only data directory, until the owner deletes the fact. The line comes only from an approved, unchanged, scanner-clean version of an approved Markdown file. It never enters the audit log and is never sent anywhere.
18. **Answers cite, they do not infer.** `ask.py` uses only approved facts, approved commitments and stored project and source metadata, and attaches a path, line and approval status to every statement drawn from a fact or commitment. Pending proposals are counted, never used.
19. **State and proposals are derived, never stored.** Project state and proposals are computed from approved data each time they are asked for. They write nothing, not even an audit event, and are not memory. A proposal only describes an existing confirmed command; nothing runs it.
20. **Revoked sources leave active context.** Facts and commitments from a revoked source stay stored but are excluded from context, state, proposals and project answers, and are counted as excluded.

## Deferred decisions

- **Large and binary files.** Files over 5 MiB are always withheld; there is no text extraction from PDFs and similar formats.
- **Automatic closure.** Closures are only proposed; there is no setting to apply them automatically, by design.
- **Closures for owner-edited titles.** Detection compares the original source line; if the owner edited the title, `candidate_changed` still looks for the original wording.
- **History redaction.** A commitment's history keeps prior values until the commitment is deleted; there is no per-entry redaction.
- **Recurring commitments and reminders.** Not modelled.
- **Data-directory creation by other commands.** `refresh` and the secretary, settings, permissions and action-dispatcher writers refuse a missing data directory through `delivery.require_data_dir`. Other commands (`source approve`, `mode on`, the commitment and queue commands) create it on their first write. Making every command require `init` is a small, separate change.
- **Per-file approval inside refresh.** Stage 2b approves all pending file items of the source at once or none; one-by-one review uses `kaguya item`.
- **Scheduled briefings.** The briefing runs only when asked; there is no daily job or notification.
- **Briefing configuration file.** The horizon is set per run or by `$KAGUYA_BRIEF_HORIZON`; it is not stored, because storing it would make a briefing setting a write.
- **Audit compaction.** Paths in past audit events survive memory deletion; a redaction design is deferred.
- **Audit tail anchoring.** No automatic external anchor for the head hash.
- **Threads.** The lock serialises processes, not threads in one process. The desktop server works around this by handling one API request at a time.
- **Storage engine.** SQLite migration, storage limits and consolidation remain deferred.
- **Projects.** A commitment belongs to a project through its source; there is no per-commitment project assignment yet, and projects are created only in the terminal.
- **Native window.** The interface runs in the browser (or as a Safari dock app); a native shell is deferred.
- **Core rendering.** The core is a WebGL2 drawing with an overlay of real buttons for keyboard and screen-reader use, and a text-and-buttons fallback without WebGL2. It is tested mostly through the `data-*` state it reports in headless Chrome (state, motion, loop, frames, selection, voice), with a few coarse pixel checks (the centre is lit, never blank or blown out) rather than image comparison.
- **Refresh from the window.** Available, one confirmed stage at a time through the dispatcher. Per-file approval inside a refresh is all-or-none (one-by-one review is in the Review Queue).
- **Voice.** Push to talk works through the one voice session and the installed adapters. Still deferred: a wake word (not planned), an avatar, lip-sync and the humming sound. Checks with the real microphone and Vosk are the owner's to run ([VOICE.md](VOICE.md)).
- **Tiers and direct terminal commands.** Permission tiers gate the dispatcher (desktop, `kaguya item`, `kaguya action run`), not the owner's direct terminal commands (see [Mutation paths](#mutation-paths)). This is deliberate: direct commands are the owner's lower-level path and bypass tiers and the ledger.
- **Fact retirement suggestions.** A newer `Status:` line does not retire an older one; the owner retires facts. A rule that proposes retirement when a fact's line disappears (as closures do for commitments) is deferred.
- **Fact actions in the window.** Retire and delete are terminal-only; the desktop can approve, reject and defer fact proposals.
- **Facts from revoked sources.** Excluded from context and answers, but still stored. Whether revocation should also retire or delete them is undecided.
- **Proposal decisions.** Planning proposals are not stored, so they cannot be dismissed or snoozed; one disappears only when its evidence changes. Secretary initiatives are different: they can be acknowledged, snoozed and dismissed.
- **Conflict rules beyond status.** Only status facts are compared. Contradictions between decisions, blockers and completed work are not detected.
- **Intelligence in the window.** Project state is shown in Projects → Details and in Ask's answers.
- **Default data location.** `~/.kaguya` versus `~/Library/Application Support/Kaguya` is undecided.
