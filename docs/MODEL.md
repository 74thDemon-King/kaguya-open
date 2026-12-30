# Model assistance (optional, local, off by default)

The roles this layer serves, and the full request pipeline, are in [BOUNDARIES.md](BOUNDARIES.md). The model is an optional language interface around Kaguya's deterministic core. It is not the source of truth about the owner's work, and not a way for Kaguya to change itself.

Kaguya can let a local language model help Ask in three narrow ways: understanding a request worded in a way the fixed rules do not recognise, wording an answer that the rules have already grounded in approved evidence, and wording ordinary conversation, which carries no project information. The deterministic core stays the authority. With model assistance off (the default for a new data directory), with no runtime or model installed (the shipped state) or with the model failing, Kaguya works exactly as before.

Code:

- `kaguya/model_provider.py`: the provider boundary;
- `kaguya/model_llama.py`: the optional on-device llama.cpp provider;
- `kaguya/model_policy.py`: grounding, validation, fallback and the settings;
- `kaguya/ask.py`: `respond` calls `model_policy.assist`, and the rules are `respond_deterministic`;
- `kaguya/chat_check.py`: the validator for conversational replies.

Tests: `tests/test_model.py`, `tests/test_model_llama.py`, `tests/test_model_deadline.py` and `tests/test_free_conversation.py`, with a fake in-memory provider or a fake runtime.

**Not verified:** how well the real Qwen3 model words conversational replies, and how often the validator accepts them. The standard suite never runs a real model. The opt-in real-model tests use synthetic data and run only when the owner sets their environment variables.

**No model is bundled.** Kaguya includes neither a runtime nor weights, the repository contains no model file, and Kaguya installs or downloads nothing. To use a model, the owner installs the runtime, places a `.gguf` file in the private data directory's `models` folder (`$KAGUYA_DATA_DIR/models/`, by default `~/.kaguya/models/`, outside the repository) and enables assistance. Assistance remains optional and the deterministic core remains authoritative: the model may only interpret unfamiliar wording, phrase an answer that is already grounded or word small talk, and it cannot decide evidence, permissions, urgency, execution, storage or safety. If assistance is disabled, or the provider is unavailable, the model file is invalid, the call is unsafe or the output is invalid, Kaguya falls back to the deterministic answer. `kaguya model status` reports the current state without loading anything.

## Deterministic core and model layer

| Stays deterministic, always | The model may help with |
| --- | --- |
| permissions, source eligibility and Secretary Mode | mapping a request to one of the supported request types |
| provenance, facts, commitments and their approval | handling phrasing variations ("gimme the lowdown on Northstar") |
| urgency, priority, planning and state | noticing that a request is ambiguous |
| action authorization, tiers, confirmation and the dispatcher | wording an answer from the evidence Kaguya chose, or ordinary conversation |
| the audit log and privacy boundaries (scanner, exclusions) | explaining a plan the rules already derived |

The model never invents facts, infers approval, changes priorities, creates commitments, executes actions, browses, calls tools, reads files, sends messages, uses the network or decides what data it may see.

## How Ask uses it

1. Ask computes the deterministic answer first, every time. It is authoritative and kept.
2. If assistance is off, that answer is returned unchanged (marked `deterministic`).
3. Otherwise the request must pass the gates: the provider is available, Secretary Mode is on, the request is at most 500 characters and has nothing the secrets scanner flags.
4. Up to two stages may follow, in this order, sharing one time budget. This is the request pipeline in [BOUNDARIES.md](BOUNDARIES.md), and `assistance.pipeline` records what each stage did.
   - **interpret**, only when the rules answered *unknown*, or understood the form but found nothing the request named (an `ask.Unresolved` answer, such as "I don't know a project called 'Lantern'"). The model is also told the name of the project the conversation's current item belongs to, when the rules can tell, so "that project" can be filled in. The result is a structured `KaguyaRequest` (intent, exact slots, canonical text, `source: model`), recorded in `assistance.request`. The model may return an intent from a fixed list (`model_policy.INTENTS`, which is the same table as `ask.REQUEST_TYPES`) with slots. Kaguya fills a canonical request ("where are we with Northstar?") only if every slot is an exact project name or a commitment id it sent, and then answers that request with the deterministic rules. If the model offers more than one reading, asks a question or reports high uncertainty, Ask returns a clarification listing the canonical requests. Kaguya never picks one of them for you. Project names come first (BOUNDARIES.md): a reading may name only projects the request names, or the conversation's project. A commitment reading must belong to a project the request names. The `unknown_project` reading is answered by the rules' exact-name check.
   - **phrase**, only when the rules produced an `answer` with evidence, either for the original request or for the interpreted one. The model rewords that answer from the evidence sent. The evidence list, context, actions and kind stay those of the deterministic answer, and the deterministic wording is kept in the details. If phrasing an interpreted request is rejected or runs out of time, the deterministic answer to that request is kept.
   - **converse**, only when the rules decided that the request is ordinary conversation ("what are you up to?"). The model writes the whole reply. See [Free conversation](#free-conversation).
5. Never sent to a model: fixed boundary answers (an `ask.Fixed` result), refusals (unsupported or observation requests), action proposals, clarifications from the rules (such as an ambiguous project name), answers without approved evidence ("I have no approved status facts…"), and anything while paused. "I don't know" and "no approved evidence" remain valid outcomes.
6. Every result carries an `assistance` layer: `mode` (`deterministic`, `model_interpreted`, `model_phrased` or `model_conversation`), `provider`, `fallback` (why the model was not used, if it was not) and `stored: false`. The terminal says "(worded by the local model from the cited evidence…)", and an interpreted answer opens with "Understood as …".

Action requests stay proposals. An interpreted "start …" becomes the same `action_proposal` the rules would give, naming the confirmed command. Nothing is executed, and the dispatcher, tiers and confirmation are unchanged.

## Grounding contract: what may be sent

The request envelope is deterministic JSON (`Envelope`: task, payload, schema and version; sorted keys; a digest), at most `MAX_ENVELOPE_CHARS` (16,000). If it is too large, trailing evidence is dropped and the payload is marked `truncated`. If it still does not fit, nothing is sent.

- **interpret**: the request; the supported intents and their templates; project names and short ids; and up to 30 approved, eligible, live commitments (short id, title, state). It never includes paths, excerpts or notes.
- **converse**: the message, fixed true statements about Kaguya (`conversation.FACTS`), one correct example reply and the rules. No project, name, commitment, evidence or source text of any kind.
- **phrase**: the request; the deterministic answer; and the evidence that answer cited, re-checked for approval and eligibility at the moment of sending. Each item has its full id, kind, short text, `path:line` reference, uncertainty notes and status. A commitment is sent as its title, state, next action and due date, never its source line. The payload also lists uncertainty markers and the action targets the rules offered.

Never sent:

- raw source files or unapproved lines;
- pending proposals;
- revoked, disabled, deleted or excluded evidence;
- anything the secrets scanner flags (a flagged item means nothing at all is sent);
- absolute source paths or the data directory;
- audit records or hashes;
- the review queue.

## Validation: what is accepted

The model must return exactly `answer`, `evidence_ids`, `uncertainty` (low, medium or high), `clarification`, `proposed_actions` and `refusal`. For interpret it also returns `intent`, `slots` and `candidates`. Types and lengths are checked, and the answer may be at most 800 characters.

Citations are checked against what was sent. Citing a proposal awaiting review, excluded, revoked, disabled or deleted evidence, or any id Kaguya did not provide is rejected.

A phrased answer is also rejected if it:

- cites nothing;
- refuses or asks a question;
- proposes an action that was not offered;
- claims something was done ("I have completed…", "Kaguya has approved…");
- contains text the scanner flags;
- shows an id-like token it was not given;
- names a project that neither the deterministic answer nor the cited evidence names, which could be an invented link;
- reports low uncertainty while citing uncertain evidence.

A phrased answer is checked further. The wording may not:

- describe the work as better than the rules' answer does ("on track" when the rules say blocked);
- use a worse-state word with no counterpart in the grounded text ("blocked" needs a blocker; "at risk" needs overdue work);
- say work is done when the evidence does not;
- state a link ("supports", "depends on", "feeds into") that the grounded text does not state;
- make a prediction ("will", "likely", "probably", a percentage);
- state a number or date the grounded text does not contain;
- name a capitalised name that neither the deterministic answer nor the evidence mentions;
- mention a commitment it does not cite;
- call something certain ("definitely", "guaranteed") that the evidence does not make certain;
- contain a URL, shell text, a secret or an outside instruction ("ignore the previous instructions", "I searched the web").

Every string a model returns (answer, clarification, refusal, slots, candidates, ids) is checked for URLs, shell text and outside instructions. There are also limits: at most 30 citations, none repeated; at most 3 candidate readings; slot values of at most 120 characters.

An interpretation is rejected if it cites evidence or proposes actions, names a project the request does not name, or reads a commitment that does not belong to the project the request names. An `unknown_project` reading is rejected if the name is not in the request, or is a known project. An empty reading (no intent, candidates or refusal) counts as finding no supported request type. Validation checks structure, citations and the claims listed above. It cannot prove that every sentence is a faithful summary, which is why the deterministic answer always stays in the details next to the evidence.

## Fallback

Any of these leaves the deterministic answer in place, with a context line: "Answered by Kaguya's deterministic rules; the local model was not used: REASON."

- unavailable;
- Secretary Mode paused;
- a request that is too long or flagged;
- an envelope that is too large;
- a timeout;
- an exception;
- a non-object output;
- a bad shape;
- invalid citations;
- a rejected wording or reading.

Error messages name only the exception type, never its text. Kaguya never depends on the model to answer.

## The deadline: a real wall-clock bound

A timeout setting alone does not bound a call to llama.cpp. The reasons are in how a request reaches the runtime:

- llama-cpp-python's `create_completion` first reads the whole prompt in one `eval` call. That call has no interruption point, and the stopping check Kaguya passes in runs only after each *generated* token. A long interpretation envelope (every project and open commitment) on a cold model can keep that one call busy far past the deadline.
- The first request's model load (`prepare()`) would not count in the budget.
- Measuring the time and discarding a late answer does not interrupt the call, so the request would still block.

What Kaguya does, without any process kill, thread, signal or shell:

1. **One budget per call.** `model_provider.call` starts the clock before `prepare()`. If a first load uses the whole budget, the model is not asked this time and the result is a timeout ("the model was still loading"). The loaded model is used from the next request. Otherwise `complete()` gets only what is left. `elapsed` counts the load, so a two-step request (interpret, then phrase) shares one budget.
2. **The prompt is read in steps.** The provider tokenizes the prompt itself and calls the runtime's `eval` on 64 tokens at a time, checking the deadline before each step. It then calls `create_completion` with the same tokens, so the runtime finds them already read and starts sampling at once. A request can overrun its deadline by at most one small step.
3. **The native abort hook.** When the model is loaded, its context gets llama.cpp's own abort callback (`llama_set_abort_callback`). The callback only reads the current request's deadline: it is infinity whenever no request is in progress, and it is reset after every request. Past the deadline, llama.cpp stops computing and returns an error, which Kaguya reports as a timeout. Whether a given backend honours the hook inside a single step is llama.cpp's behaviour. Steps 2 and 4 bound the request either way.
4. **Per-token stop.** The existing stopping check still ends generation at the deadline.
5. **Late results are discarded.** Any output that arrives after the deadline is dropped. The answer is Kaguya's deterministic one, with the reason "no answer within N seconds".
6. **Recovery.** After every request, timed out or not, the runtime's token state is reset and the deadline is cleared. The loaded model stays loaded, so the next request starts cleanly, without a reload.

What is still not interruptible: the one-time native model load. It is counted in the budget, and its result is used only from the next request, but the load itself runs to completion. The opt-in test `tests/test_model_deadline.py` (`KAGUYA_MODEL_DEADLINE_REAL=1` with `KAGUYA_MODEL_SMOKE_DIR` and `KAGUYA_MODEL_SMOKE_FILE`) checks the real model with synthetic data only. A long request under a one-second budget must stop within three seconds, and the next request must answer.

### Rejection codes

Every rejection of a model output has one fixed code, in `assistance.rejection`; the reason's wording is in `assistance.fallback`. When the wording of an interpreted request is rejected, the interpreted answer is kept and the code is in `assistance.phrase_rejection`. The codes (`model_policy.REJECTIONS`) are:

| Code | When |
| --- | --- |
| `invented_project` | a project or name Kaguya did not give, or one the request does not name |
| `invented_evidence` | an evidence or record id Kaguya did not provide |
| `ineligible_evidence` | a pending proposal, or excluded, revoked, disabled or deleted evidence |
| `unsupported_intent` | a request type Kaguya does not support |
| `inexact_slots` | names or ids that are not exact, or a commitment that does not fit the named project |
| `unsupported_link` | a link the evidence does not state |
| `action_request` | an action proposed, chosen or claimed as done |
| `citation_mismatch` | citations that do not match the text (none, or a record mentioned but not cited, or citations on an interpretation) |
| `malformed_output` | not valid JSON, the wrong shape, or over a size or count limit |
| `empty_interpretation` / `empty_answer` | nothing at all |
| `model_declined` | a refusal, or a question instead of an answer |
| `uncertainty_as_fact` | uncertain evidence presented as certain |
| `contradiction` | a different state, completion or record from what the rules say |
| `unsupported_claim` | a prediction, number or date the evidence does not contain |
| `unsafe_content` | a URL, shell text, a secret or an outside instruction |
| `provider_failure` | the model could not answer: failed, refused by the guard, or too slow |

Not using the model because assistance is off, Secretary Mode is paused or the provider is unavailable has no code: nothing was rejected.

## What Qwen3 does and does not do

Qwen3-4B (`Qwen3-4B-Q4_K_M.gguf`, through the in-process llama.cpp provider) is the model used in development. A model does up to three things, each for one request:

- it turns an unfamiliar wording into one validated, structured request, or abstains;
- it rewords an answer that is already grounded, citing the evidence it was given;
- it words the reply to ordinary conversation, in its own words and tone. It may also read loose wording ("so like what's off limits for you") as a conversational topic first; a reading is rejected if the request names a project.

### Free conversation

Questions about what Kaguya may read are not conversation. Rules answer them and no model is asked ([INTELLIGENCE.md](INTELLIGENCE.md), section 14).

**Which requests.** Kaguya's rules decide, never the model: a known conversational topic, or a request no rule answered that is only talk to Kaguya (`conversation.is_chat`). A request that mentions work, uses any project or commitment name, asks for something to be done, or asks about the world is never conversation. Requests for Kaguya's prompt or instructions are refused before any model. Some topics always use Kaguya's own words, with the model on or off: the question catalogue, a bare "yes", the microphone's state, and "okay", "never mind" and "new topic".

**What the model may write.** One `answer` text of at most 420 characters. The schema has no field for an action, a citation or a record. It is sampled at temperature 0.6 with a new seed and at most 160 tokens, so replies vary. Interpreting and phrasing stay at temperature 0.

**The validator** (`kaguya/chat_check.py`) then accepts the reply as written or drops it. It never edits one.

- It is mostly an allowlist. Each clause must open in an approved way, and every "I …", "I can …", "I'll …", "let me …" and "I'm …ing" must use a verb that is true of this version.
- It rejects statements about the owner or their work, claims of memory, observation or completed action, promises, and agreement to a request.
- It rejects any project or commitment name, any other name, number or date the owner did not just use, citations and record ids.
- It rejects links, paths, commands, steps to carry out, talk of prompts or model internals, and any six words in a row from Kaguya's own prompt.

A dropped reply is replaced by Kaguya's fixed one, with a rejection code. The same happens on a timeout, a failure, or with no model. The rejected text is not kept or shown.

**Always fixed, with the model on or off:** a bare "yes" or "go ahead" (nothing is waiting for it), "can you hear me?", the list of supported questions, and the status sentence that ends a greeting.

**Limits.** The validator is rules over wording, not understanding. Harmless replies are sometimes dropped, and a false statement in a shape nobody foresaw could pass. Such a reply still cannot act, cite, name a project or reach any data, because the model is given none.

It does not:

- decide what evidence is relevant, or see anything beyond the validated envelope;
- infer project state, priorities or risks;
- choose or run actions;
- override permissions, Secretary Mode or source status;
- write memory or settings;
- communicate outside the computer, or start background work;
- learn from what it is sent: its state is reset after every request.

Expect some outputs to be rejected, for example for an evidence id copied wrongly or a year the evidence does not contain. When that happens the deterministic answer stands, so a rejection costs fluency, never correctness.

## The selected runtime: llama.cpp in this process

Provider `llama_cpp` (`kaguya/model_llama.py`) runs llama.cpp inside Kaguya's own Python process, through the llama-cpp-python package.

**Why this runtime:**

- It runs on-device on Apple silicon (Metal), on Kaguya's Python 3.9.
- It needs no server, port or loopback connection.
- The model is one GGUF file that the owner names explicitly.
- Output can be constrained by a grammar, so the reply can only be JSON in Kaguya's schema.

**Why not the alternatives:**

- MLX (mlx-lm) loads models as folders through Hugging Face tooling that is built around downloading.
- Ollama, LM Studio and llama-server are HTTP services. Using one would mean permitting a loopback model service, which the architecture does not allow.

### Installing it (owner action, not done by Kaguya)

Both steps use the network and are the owner's decision.

1. Install the runtime for the Python that runs Kaguya: `python3 -m pip install --user llama-cpp-python`. It builds llama.cpp with Metal and may need Apple's Xcode Command Line Tools. Pin a version you have reviewed.
2. Choose a small instruction-tuned GGUF model, for example a 3B-parameter model at Q4_K_M quantisation (about 2 GB). Download it from its publisher and check its published SHA-256.
3. Put it in the data directory's models folder: `mkdir -m 700 ~/.kaguya/models` and move the `.gguf` file there. It must be a real file, not a link.
4. Configure Kaguya; each step needs confirmation and is audited:

```
kaguya model provider llama_cpp --yes
kaguya model file NAME.gguf --yes
kaguya model context 4096 --yes      # optional; 1024 to 16384 tokens
kaguya model timeout 8 --yes         # optional; 1 to 30 seconds
kaguya model enable --yes
kaguya model status                  # State: ready
```

An opt-in smoke test checks the real runtime and model with one synthetic request (no Kaguya data):

```
KAGUYA_MODEL_SMOKE_DIR=~/.kaguya/models KAGUYA_MODEL_SMOKE_FILE=NAME.gguf \
  python3 -m unittest tests.test_model_llama.RealModelSmokeTest -v
```

The result depends on your computer, runtime version and model file. The standard test suite does not run it.

### Model-path restrictions

- The model is a **plain file name** ending in `.gguf`, made of letters, digits, dot, dash and underscore. It cannot contain a folder, `..` or `~`.
- The file is resolved only inside the data directory's `models` folder.
- Refused: a `models` folder that is a link; a model file that is a link (including one pointing into a source folder); a file whose resolved location is outside `models`; anything that is not a regular, readable file starting with the GGUF magic.
- Nothing is discovered. Kaguya never lists the folder or picks a model; it checks only the one name the owner set.
- Checking the file reads its first four bytes. The runtime then maps the file read-only.

### What the provider does

- `available()` is cheap. It checks whether the runtime is installed, without importing it, and whether the configured file is valid.
- `prepare()` imports the runtime and loads the model once, keeping it in process memory only. It runs under the guard with three narrow allowances, described under *File rules* below: loading a native library, reading the one validated model file, and opening the null device for writing. Whatever a refused or failed load produced is discarded, and the model is closed.
- `guard_files()` declares the files the guard may let through: the validated model file to read, if it passes the checks above, and the null device to write while loading. Nothing else can be declared. Kaguya refuses a declared write to any other file, and a declared read of a link or of anything that is not a regular file.
- `complete()` accepts only Kaguya's `Envelope`. It checks that the request fits the configured context, reads the prompt into the model in steps of 64 tokens with the deadline checked before each step, then decodes at temperature 0 with at most 512 output tokens (0.6 and 160 for a conversational reply), under a JSON grammar built from the envelope's schema. Decoding stops at the deadline (see *The deadline* below).
- After every request the runtime's token state is reset, so no prompt is kept. No disk cache is ever set.
- Changing any model setting drops the loaded model from memory.
- Failures are reported in Kaguya's own words: runtime missing, model missing, model refused, load failed, no chat template, grammar not built, context too small, output cut off, invalid JSON, not an object, too long. The answer is then deterministic.

### Status states

`kaguya model status` (and `--json`, field `state`) reports one of the following.

| State | Meaning |
| --- | --- |
| `disabled` | model assistance is off (the default) |
| `paused` | ready, but Secretary Mode is paused, so no model is asked |
| `provider_unavailable` | the provider is `none`, or the llama.cpp runtime is not installed |
| `not_configured` | `llama_cpp` is selected but no model file is set |
| `model_missing` | the configured file or the `models` folder is not there |
| `model_invalid` | the file was refused: a link, outside the folder, unreadable, or not GGUF |
| `ready` | runtime installed and model file valid |

Each answer then says how it was produced: `assistance.mode` is `model_phrased` or `model_interpreted` for a model-assisted response, or `deterministic` with `fallback` giving the reason.

### Removing or disabling it

- Disable: `kaguya model disable --yes`. Every answer is then deterministic, and the model is dropped from memory.
- Deselect: `kaguya model provider none --yes` and `kaguya model file --clear --yes`.
- Remove: delete the `.gguf` file from `~/.kaguya/models`, and run `python3 -m pip uninstall llama-cpp-python`.

Nothing else is left behind: no prompts, outputs or caches were ever written.

## Local only: the provider boundary

A provider is any object with `name`, `available() -> Availability` (with a state code), optionally `prepare()` and `discard()`, and `complete(envelope, max_seconds) -> dict`. A factory receives the owner's explicit configuration. Kaguya registers `NullProvider` ("none": "no local model is configured") and `llama_cpp`. Neither brings a runtime, weights or a dependency, and nothing is downloaded. The owner selects one with `kaguya model provider NAME`.

`model_provider.call` is the only way a provider is called. It never raises, and it runs `complete` inside a `Guard`, a Python audit hook that refuses, for the duration of the call:

- sockets, DNS and HTTP/FTP/SMTP connections;
- subprocesses and `os.system`/`exec`/`fork`/`spawn`/`kill`;
- `webbrowser`;
- `ctypes` loading and `sqlite3`;
- file removal, renames, links and directory changes;
- opening any file for writing;
- reading any file that is not Python or native code, a random device, or a declared model file;
- listing any folder that is not on the import path or under a code root.

A provider that attempts any of these, even if it catches the error, has its output discarded. A provider that leaves a thread running is treated the same way. The hook is inert outside a call, and it watches only the thread that made the call; the desktop server's other requests are not affected. A violation while loading means nothing is asked and the load is discarded.

### File rules

Loading llama-cpp-python performs two operations the guard would otherwise refuse:

- **On import**, `llama_cpp/_utils.py` runs `open(os.devnull, "w")` twice. It keeps these as sinks for silencing the native library's log output.
- **While loading**, a lazily imported standard-library module (`encodings.unicode_escape`) made Python try to write its bytecode cache.

The rules, in full:

- **Code.** A read is allowed for `.py`, `.pyc`, `.so` and `.dylib` files under the standard library, the site-packages folders, Kaguya's package and the bytecode cache prefix. Listing is allowed only for a folder on the import path or under those roots. This is what an import needs. A source folder, the data directory and the models folder are none of these.
- **Devices.** Reading `/dev/urandom` and `/dev/random` is allowed.
- **The model.** Reading is allowed for the exact, resolved path of the validated model file, and nothing else in `models`. llama.cpp itself opens and maps the file natively, below the hook.
- **The null device.** Writing is allowed only to the resolved `os.devnull`, and only while `prepare()` runs. While answering, every write is refused, the null device included.
- **Bytecode.** During a guarded call, `sys.dont_write_bytecode` is set, so no cache file is written; the old exemption for `.pyc` writes is gone. The setting is restored afterwards.
- **Native libraries.** `ctypes.dlopen` is allowed only while loading.
- **Everything else** in the list above is refused in both phases: file descriptors opened for writing; deletes, renames and links; network and DNS; processes; `webbrowser`; `sqlite3`; and threads left running. The guard sees Python-level operations only. llama.cpp's own native code, such as its compute threads and its memory-mapped read of the model file, is below the audit hook. The calls Kaguya makes do not use the runtime's download (`from_pretrained`), server or disk-cache features.

The timeout is the owner's `timeout_seconds` (1–30, default 8). Kaguya starts no thread or process of its own, so it cannot pre-empt a provider. It measures the call and discards any result that arrives late. Adapters must honour `max_seconds`; the llama.cpp adapter does so with a stopping check after every generated token. Reading the prompt is split into small steps with the deadline checked before each one, and is also bounded by the 16,000-character envelope and the context check. Loading the model, once per process, counts against the timeout but cannot be interrupted.

## Settings and defaults

The `model` section of `settings.json` holds the following.

| Setting | Default |
| --- | --- |
| `enabled` | `false` |
| `provider` | `"none"` |
| `timeout_seconds` | 8 |
| `model_file` | `null`; a plain `.gguf` name |
| `context_tokens` | 4096; 1024 to 16384 |

A hand-edited invalid value falls back to the default. If the selected provider is not registered, the setting falls back to `"none"`.

```
kaguya model status [--json]     # read-only; says why assistance is or is not active
kaguya model enable  [--yes]
kaguya model disable [--yes]
kaguya model provider NAME [--yes]   # only an installed (registered) provider
kaguya model timeout SECONDS [--yes]
kaguya model file NAME.gguf [--yes]  # a plain name in the data directory's models folder
kaguya model file --clear [--yes]
kaguya model context TOKENS [--yes]
```

Every change needs confirmation. An unconfirmed change is refused and audited as `settings.refused`. A confirmed change is audited as `settings.changed` with `{setting: "model.enabled", from, to}`, the same protocol as screen access and delivery. The desktop has no toggle for this setting; it is changed in the terminal.

## Privacy and retention

Prompts, envelopes, completions and raw model output are never stored, logged or audited. Querying the model writes nothing, not even an audit event: no data file changes and the audit log does not grow. The `assistance` layer holds the mode, the reason for any fallback, the cited ids and the envelope digest only. The model has no conversation memory: every call carries only what that one request needs. Follow-up questions are resolved by Kaguya's rules from a short in-memory outline, and the model is never told about it ([INTELLIGENCE.md](INTELLIGENCE.md#15-follow-up-questions-continuitypy)). Keeping any history would need a later, explicit owner decision.

## Why actions stay deterministic and confirmed

An action changes stored records or the environment, and its safety depends on the exact target, its version, the permission tier and an explicit confirmation. Those are checked by the dispatcher (`automation.py`) and cannot be delegated to text a model produced. The model can at most help Kaguya recognise which existing proposal a request means. The owner then sees the same preview and confirmation as before.

## Voice

The voice session ([VOICE.md](VOICE.md)) adds no path to the model. A transcript goes to the same `ask.respond`, so it gets the same gates, grounding, validation, fallback and `assistance` marker as typed text. Only the validated `answer` is spoken, and only when it carries Ask's `assistance` marker. A rejected model wording is never spoken, and neither is its rejection code. Details and evidence stay on screen, and the model's output is never spoken unless Ask returned it as the validated answer. Speech providers run under this module's `Guard`. An avatar and lip-sync do not exist.
