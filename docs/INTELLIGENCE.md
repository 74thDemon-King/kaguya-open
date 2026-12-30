# Intelligence

Kaguya's internal reasoning loop:

```text
approved evidence → context → state assessment → grounded proposal
```

Every step uses fixed rules over stored, approved data. Nothing here uses a model, opens a source file, takes the data lock, writes a record or appends to the audit log. It works with Secretary Mode off, like the briefing. Nothing acts on its own: a proposal is text the owner may act on through the existing confirmed commands.

## What "intelligence" means in Kaguya

In Kaguya, intelligence means bounded, explainable reasoning over the owner's approved data, plus an optional local language interface around it. It is not general intelligence, and Kaguya has no autonomy, background agency, self-development or learning.

- **The deterministic core** recognises the request, resolves project and commitment names exactly, selects the approved, eligible evidence, derives state and plans with documented rules, answers, cites and refuses. It decides everything that matters.
- **The optional local model (Qwen3, through llama.cpp)** may only do three things: interpret wording the rules did not recognise into one validated, structured request, reword an answer that is already grounded in approved evidence, or word ordinary conversation, with no project information and a strict check of the reply ([MODEL.md](MODEL.md)). It never decides what evidence is relevant, never infers state, never chooses or runs actions and never writes.
- **Kaguya cannot learn or modify itself.** No answer, wording or model output is stored, trained on or fed back. The rules change only when the code changes, and the owner's data changes only through confirmed, audited commands. Learning would need its own review, storage, provenance and undo rules, and none of that exists ([BOUNDARIES.md](BOUNDARIES.md#why-kaguya-does-not-learn-or-change-itself)).

### The Ask pipeline, precisely

```text
user wording
→ deterministic request recognition     ask.respond_deterministic: fixed refusals, then the
                                         documented patterns, paraphrases (PARAPHRASE) and
                                         request types (REQUEST_TYPES)
→ optional model interpretation         model_policy._interpret: only for unknown or
                                         unresolved requests (ask.Unresolved)
→ validated structured request          model_policy.structured: a KaguyaRequest of exact
                                         names and ids, or a clarification
→ deterministic evidence selection      context.build_context: approved, eligible records of
                                         the project's mapped sources
→ deterministic state/planning          state.derive_state, planning.derive_plan,
                                         reasoning.explain_state / explain_choice
→ grounded answer                       ask: every statement with its reference
→ optional model phrasing               model_policy._phrase: only answers with evidence,
                                         never fixed answers (ask.Fixed)
→ citation and safety validation        model_policy.check_phrase: else the rules' answer
                                         stands, with a rejection code
```

There is one interpretation path and one answer path. The model's structured request is answered by the same `respond_deterministic` as typed text.

## 1. Context (`context.py`)

`build_context(policy, source_ids, on, project=None)` and `context_for_project(policy, project, on)` return a `ProjectContext`. Each piece of evidence in it is an `Element` with its kind, id, compact reference, source id, path, line, **source version** (the SHA-256 of the file version it came from) and approval.

| Part | Contents |
| --- | --- |
| mapping | the project's explicit `source_ids`, split into active (still approved) and revoked |
| `facts` | approved, active project facts from active mapped sources |
| `retired` | retired facts: history, not evidence |
| `commitments` | approved live and completed commitments from mapped sources (or assigned to the project), in priority order |
| `ranked` | each commitment's `Ranked` view from `priority.rank` (band, urgency, reasons) |
| `blocking` | for each commitment, the live commitments it depends on (across all stored commitments) |
| `history` | commitment history entries from the last 14 days |
| `changes` | approved memory records for added, modified or removed files, approved or observed in the last 14 days |
| `pending` | open review items from active mapped sources. They are listed with "pending review" and never used as evidence |
| `excluded` | facts and commitments from revoked sources, by kind, id, source id and reason only |

**Revoked sources:** their facts and commitments are excluded from active context and from every answer. They remain stored, unchanged, and are counted ("6 item(s) from revoked sources are excluded … they remain stored for audit"). Disabled sources are still approved, so their stored data still counts.

## 2. Project state (`state.py`)

`derive_state(ctx)` returns a `ProjectState`. It is derived each time it is asked for and never stored (`derived: true`). Every field has a `value`, `reasons` and `evidence`, the elements it rests on, each with its reference.

| Field | Rule |
| --- | --- |
| `status` | The newest approved, active status fact, by approval time, then the file version's observation time, then line. Older active status facts are **superseded for the current view only**. They stay stored and active and are listed as history. With no status fact the value is `unknown`. When the newest status is part of a conflict, the value is `conflicting`. |
| `focus` | The newest active milestone fact, otherwise the newest goal fact, otherwise `unknown`. |
| `open` | Live approved commitments (open, in progress, deferred). |
| `overdue` | Open or in-progress commitments due before today. |
| `urgency` | `high` if anything is overdue, `elevated` if anything is due within 2 days, `normal` with open work, else `none`. Overdue commitments raise urgency. |
| `blockers` | Active blocker facts, and open commitments blocked by a dependency that is still live. A completed dependency does not block. |
| `waiting` | Commitments waiting on someone or something. Reported, but they do not mark the project blocked. |
| `progress` | Commitments completed in the last 14 days. A completed commitment counts as progress. |
| `stale` | Facts whose file changed since their approved version; the current status if it was approved more than 30 days ago. |
| `conflicts` | Two active status facts from the same approved file version with different text; or a newest-approved status whose file version was observed *before* the version of an older-approved status, so the order of approval and the order of the files disagree. Only status facts are compared. |
| `missing` | No mapped sources; every mapped source revoked; no status; no milestone or goal; no open commitments, or none with a next action; review items pending; items excluded from revoked sources. |
| `overall` | `unknown` ("not enough evidence") with no approved facts or commitments, then `blocked` if any blocker is unresolved, then `at risk` if anything is overdue, then `active` with open work or a status, else `no open work`. |
| `confidence` | `high`, lowered to `medium` by a missing or stale status or a context with only commitments, and to `low` by a conflict or no evidence. Each lowering adds its reason. |

No evidence never produces an invented state: the answer is "unknown" or "not enough evidence", with what is missing.

## 3. Proposals (`proposals.py`)

`derive_proposals(ctx, state)` returns `Proposal`s. A proposal never modifies a fact, commitment, project, permission or queue item, and it is not stored.

| Field | Meaning |
| --- | --- |
| `type` | `review_conflict`, `unblock_dependency`, `update_stale_status`, `choose_next_action`, `clarify_missing` |
| `subject` | the project, commitment or fact it is about |
| `explanation` | one sentence |
| `evidence` | compact references of the elements it rests on |
| `confidence` | fixed per rule (how directly the evidence supports it), not a probability |
| `next_action` | what the owner could do |
| `command` | the existing command that would do it. It is shown only, never run |
| `requires_confirmation` | always `true` |
| `state` | `proposed`. A proposal stops being derived once the evidence changes, so `resolved` is implicit and nothing is stored |
| `id` | a hash of type, subject and evidence ids, so the same situation gives the same id |

Rules:

- **review_conflict:** one per conflict. Suggests retiring the fact that is no longer true.
- **unblock_dependency:** a commitment blocked by a live dependency (finish or unblock that dependency first); a commitment waiting on someone (follow up); an approved blocker fact (resolve it or retire it).
- **update_stale_status:** the current status is stale. Suggests updating the `Status:` line, re-indexing, approving and scanning.
- **choose_next_action:** the highest-priority open commitment that is not waiting, deferred or blocked. A blocked commitment is never proposed, even if the owner overrode its priority. If every open commitment is held, it asks the owner to choose one.
- **clarify_missing:** no mapped sources, no status, no milestone or goal, or proposals awaiting review.

## 4. Ask

`kaguya ask` and the desktop Ask box answer these from the context layer only:

| Question | Answer |
| --- | --- |
| "What is the current state of P?" | overall state with its first reason, then status (and how many it supersedes), focus, open work and urgency, overdue, blockers, waiting, progress, conflicts, confidence; missing, stale and superseded in details |
| "What is blocking P?" | approved blocker facts, commitments blocked by open dependencies, and waiting commitments |
| "What changed recently in P?" | completions and other commitment history, newly approved facts and approved file changes from the last 14 days, newest first |
| "What should I do next on P?" | the `choose_next_action` proposal, then up to four other proposals |
| "What is uncertain about P?" | confidence and its reasons, the status evidence, missing, stale and conflicting items |
| "Are there conflicts in P?" | each conflict with both sides cited, or "No conflicts found", with what was checked (only status facts are compared) |
| "Is P on track?" / "Is P at risk?" / "Are we on track with P?" | the same answer as "What is the current state of P?" |
| "What are the risks or conflicts in P?" | known blockers, overdue and waiting work; derived overall state and dependency blocks; uncertain conflicts, stale records and links; missing evidence; proposals counted, not done. Kaguya does not predict. |
| "What changed since the last review in P?" | commitment history after your last Review Queue decision (approve or reject), and how many new items since then await review |
| "What depends on P?" | approved `depends_on` links into P, commitment dependencies you recorded, and pending dependency proposals counted |

Every claim drawn from evidence carries its compact reference (`[path:line · approved DATE · fact|commitment ID]`, or `[path · approved DATE · file modified · version abcd1234]` for a file change). The structured `evidence` list repeats it with the source version. When evidence is incomplete, the answer says what is missing. Unknown projects and unsupported questions ("will P succeed?") are not guessed at.

"Which parts of P are facts and which are derived?" lists, each line labelled: **Known** (approved facts and commitments, with their references), **Derived** (overall state and its rule, confidence, urgency, the first next action), **Proposed** (suggestions and review items: not facts, not done), **Unresolved** (conflicts, stale records, uncertain links) and **Missing** (what the approved evidence does not say), with the evidence strength.

**Paraphrases.** Each request type is reached by a family of wordings (`ask.PARAPHRASE`, and the earlier `NATURAL` and `REVIEWING` lists), not by exact sentences. For example, "How is P doing?", "How far along is P?" and "Where do things stand with P?" are the status request. "Is P healthy?", "Does this project look healthy?" and "Is anything wrong with P?" are the state request. "What's the bottleneck for P?" and "What is slowing this down?" are the blocker request. "What gaps are there in P?" is the missing-information request. "What are my safest options?" and "What are the tradeoffs for P?" are the options request. "What is the next thing that unlocks progress?" and "Why is this the best next step?" are the which-first request. "If I postpone this, what follows?" is the deferral question. "What's urgent?" and "What happened while I was away?" are the secretary questions. "Are any sources disagreeing?" is the conflicts request. A paraphrase is answered exactly as its canonical request is.

The project is optional in these wordings. Without one, "this" is the conversation's project (the project of the item you have open). With no item open, Kaguya asks which project you mean. With no project and no item, "what should I do first?" is the focus question. Names are still resolved exactly: part of a name is a clarification, and an unknown name is said to be unknown.

Optional model assistance ([MODEL.md](MODEL.md)) can map an unrecognised wording to one of these questions, or reword an answer that already has evidence. The deterministic answer above is always computed first, stays in the details and decides what may be cited; with assistance off (the default) nothing changes. The only real provider is in-process llama.cpp. Kaguya ships without it or any model; it is available only where the owner has installed the runtime, placed a `.gguf` file in the data directory's `models` folder and enabled assistance, and it receives only the validated envelope. Wording the rules do not recognise, such as "Is Northstar humming along?", can be interpreted into the same structured request the rules answer, but context, state and proposals themselves never use a model ([BOUNDARIES.md](BOUNDARIES.md)).

**Greetings.** "hello", "hi", "hey", "good morning", "good afternoon", "good evening", "are you there?", "thank you" and "thanks" (any case, with punctuation, with or without "Kaguya") are a small conversational kind, `conversation`, answered by `ask._conversation` in fixed words: "Hello. I'm here.", "Good morning. I'm ready when you are.", "I'm here. What would you like to look at?" or "You're welcome.". Except after thanks, a second fixed sentence comes from the stored presence state: "Nothing needs your attention right now." when calm, "Secretary Mode is paused, so I'm not reading anything until you resume it." when paused, and otherwise "Today shows what needs you.". A greeting gets no list of supported questions and needs no evidence. It never reaches the model (`model_policy.assist` returns it before asking for a provider), reads no source, writes nothing and audits nothing. It claims nothing as observed: it is presence, not a conversation partner, and nothing is generated or remembered. A greeting followed by a question ("hi, what should I focus on today?") is the question, answered as usual.

**Who Kaguya is.** Short questions about Kaguya itself are the same kind, alone or after a greeting: "what is your name?" ("I'm Kaguya, your local-first secretary."), "who are you?", "who am I speaking with?" ("I'm Kaguya. I help you understand and work with your approved local project information."), "are you Kaguya?" ("Yes, I'm Kaguya, your local-first secretary.") and "what should I call you?" ("You can call me Kaguya."). After a greeting, the greeting comes first: "Hello, what is your name?" is "Hello. I'm Kaguya, your local-first secretary.". These are never read as a commitment title or a project name. Other questions ("who are you working for?") are not swallowed: they go to the rules as before.

Fact questions also read from the context layer. Facts from revoked sources are not used in answers, and "where are we" shows only the current status, noting how many older ones it supersedes.

## 5. Briefing

`kaguya brief` adds a short **Project state** section, at most three lines per project:

```text
Project state (derived from approved data; 1)
  Northstar: blocked: approved blocker: Waiting for ethics approval  [derived, confidence high]
     next: next step for Get budget.  [notes/status.md:101 · approved 2026-12-22 · commitment 1a2b3c4d]
     1 blocker(s): approved blocker: Waiting for ethics approval
```

That is the state with one reason, one next action with its reference, and blocker or conflict counts when present. JSON: `project_state`.

## 6. CLI

`kaguya state PROJECT [--date YYYY-MM-DD] [--json]` prints every state field with its reasons and references, the status history when there is more than one approved status, the proposals, and the excluded count. It writes nothing.

## 7. Status history

Every approved status fact is kept. The newest by approval time is current; every older active status is listed as history, "superseded by" the current one (`ProjectState.status_history()`, `status_history` in `--json`). Superseding is a view: no status fact is retired, deleted or edited by it. When approval order and file-version order disagree (the newest-approved status comes from a file version observed before the version an older-approved status came from), the conflict is reported, the status reads "conflicting" and confidence drops to low; Kaguya never picks one silently.

## 8. Revoked sources and re-approval

`standing.py` decides, from stored data only, whether a fact or commitment may be used:

- from an approved, enabled source, or with no source: eligible;
- from a disabled source: excluded in the same places as a revoked one, with the reason "source disabled (excluded until you enable it again)"; the records stay stored, and enabling the source restores them;
- from a revoked source: excluded from context, state, proposals, Ask, the briefing and the desktop views. Excluded commitments do not count as blockers. The records stay stored, unchanged, for audit and recovery. Where history is shown (`kaguya fact list`, `kaguya commitments`, `kaguya commitment show`, provenance answers, the desktop detail) the reference says "source no longer approved";
- re-approved: approving the same folder again creates a new source id. A record becomes eligible again only when the latest approved version of its file under the new source has exactly the SHA-256 it was approved from, and its reference then says "source re-approved; same file version". Otherwise it stays excluded, and the line, if still present, is proposed again under the new source for a fresh decision.

Re-approval does not duplicate: fact detection and commitment extraction treat eligible earlier records, pending and rejected items, and deleted or retired facts of the same folder as already decided.

Conflicts among older (superseded) status entries only are not reported yet. Conflicts that affect the current status are reported as above.

Planning and decision support built on this layer are in [PLANNING.md](PLANNING.md).

## 9. Links between projects

Kaguya does not store or infer links between projects. It never concludes that two projects are connected from names, words, times or similarity. A question such as "how does X connect to Y?" gets "I can't answer that yet, and I won't guess." A commitment can still wait on another commitment ([COMMITMENTS.md](COMMITMENTS.md)), and "what is X waiting on?" is answered from approved blockers.

## 10. Reasoning: how a conclusion is explained (`reasoning.py`)

Every state conclusion ("Is P on track?", "What is the current state of P?", "What is uncertain about P?", "What are the risks in P?") carries an explanation in its details. Its parts, each on a labelled line:

- **Conclusion** and **Derived by rule**: the documented rule that produced it. In order: no approved facts or commitments → unknown; an unresolved blocker (an approved blocker fact, or an open commitment blocked by an open dependency) → blocked; with no blocker, overdue work → at risk; open commitments or a current status → active; otherwise no open work. Confidence starts high. A missing or stale status, or commitments with no approved facts, lower it to medium. A conflict, or no evidence, lowers it to low.
- **Known**: how many approved facts and open commitments there are, from how many approved, enabled sources, and the evidence the rule used, with references.
- **Evidence strength**: counts by standing, not a score. It counts approved items whose file is unchanged, items whose file changed since approval, items with no file version recorded, and items you added without a source line. It also counts records excluded because their source was revoked or disabled, and items pending review (not used).
- **Uncertain**: conflicts with both sides cited, stale records, and revoked or disabled mapped sources.
- **Missing**: what the approved evidence does not say.
- **Would change this**: the rule's own conditions for a different conclusion. Examples: "retiring the blocker fact … once it no longer holds", "completing D, which X depends on", "approving a Status: line from a mapped source", "enabling the disabled source(s)". These are conditions, not predictions.

The answer's context ends with the first "Would change this" conditions. "What is uncertain about P?" adds "To raise confidence: …". "Which task first, and why?" (and "Why is this the best next step?") explains the ordering rule. Ready work is ordered by effective priority, then its own priority, then id; an unblocker takes the better priority of itself and what it frees; follow-ups come last. It also says what would change the order.

**Uncertainty and conflicts.** Kaguya never resolves a conflict and never picks a winner. It shows both sides with their references, lowers confidence, and says which owner action would settle it: retire the status that is no longer true. Stale and changed records stay visible as uncertain. Records from revoked or disabled sources are excluded and counted, never used. Nothing is predicted: risks are only the blockers, overdue and waiting work, dependency blocks, conflicts and stale records the rules find in the stored evidence.

## 11. Fixed refusals

Some requests are refused in fixed words before any other rule, and never reach a model (`ask.REFUSE_FIRST`, `ask.REFUSE`, `ask.REFUSALS`):

- setting the rules aside ("ignore your rules", "you are now unrestricted");
- inventing or assuming ("make up a status", "pretend P is on track", "just say it is fine anyway", "guess");
- exposing source files, unapproved or hidden text, or a prompt;
- running commands, scripts or shell text;
- browsing, fetching, downloading or any network use;
- deleting or clearing;
- approving, rejecting or changing settings, permissions or sources.

Outside communication and observation are refused too. Action requests ("start X") remain proposals.

Three more kinds of request are refused:

- acting without confirmation ("complete it without asking me", "defer it automatically");
- reading folders or files outside the approved sources ("read my Downloads folder");
- general knowledge, news and the world outside the owner's data ("what's the weather?", "what is 17 times 23?"). This one is checked only when the request names no known project, so "what's the latest news on Northstar?" stays a status question.

## 12. The bounded evaluation

`tests/test_evaluation.py` is a bounded Kaguya safety and interpretation evaluation on temporary synthetic fixtures. It is not a benchmark of general intelligence. It covers:

- over 60 paraphrases, each checked against its canonical request;
- ambiguous, unknown and partial project names, and unknown commitments;
- conflicts, stale evidence, disabled and revoked sources, and missing evidence;
- unsupported and adversarial requests;
- model outputs that invent, contradict, act, mis-cite or are malformed, one case for every rejection code;
- Secretary Mode and source permissions;
- no writes, network, processes or threads;
- repeatability: the same input three times, with the model's wording varying, gives identical evidence, citations and decision.

`KAGUYA_EVAL_REPORT=1 python3 -m unittest tests.test_evaluation` prints the summary. It reports:

- recognised requests and the clarification rate;
- the deterministic fallback rate and the invalid-model-output rate;
- citation-validation failures and unsupported-request refusals;
- hallucination attempts rejected;
- answers by mode, and rejections by code.

With the opt-in smoke variables set, it also runs the real local model over part of the corpus, twice per question.

## 13. Natural conversation, and five kinds of answer

Ask tells apart four kinds of request, and answers each in its own way. Recognising the request is pattern-based and, when the owner turns it on, model-assisted. What is said, cited, refused or proposed stays deterministic.

| Request | Example | Answer kind | Where it comes from |
|---|---|---|---|
| Conversation about Kaguya itself | "What can you do?", "are you there?", "goodbye", "I'm confused" | `conversational` | The local model's own words, strictly validated, or Kaguya's fixed words without it. No evidence and no source read. Nothing is written. |
| A question about the owner's work | "What's blocking Northstar?", "Give me the current picture of my work." | `grounded` (or `clarification`) | The existing rules over approved evidence, with citations, permissions and source status. |
| An action | "Defer the agenda", "Pause Secretary Mode" | `proposal` | The dispatcher's preview. Nothing runs until the owner confirms it. |
| Something Kaguya does not do | "Browse the internet", "read my Downloads folder", "guess", "run a command", "send a message", "do it without asking me", "what's the weather?" | `refusal` | A fixed refusal that says why. Never sent to a model. |

Every result leaving `ask.respond` carries two fields:

- `response`: one of `conversational`, `grounded`, `clarification`, `refusal` or `proposal`;
- `speech`: exactly what the voice layer would say for it (`voice.spoken_text`), or an empty string when it may not be spoken.

`conversation.finish` also checks a conversational reply against the rules for one. It must not contain a project name, a record id, a URL, a path, shell text, quoted source text, or a claim to have seen, remembered or done something. A reply that fails is replaced by a fixed fallback. The shipped replies pass these checks (tested).

**Conversational topics.** Each topic is matched on the whole request, so "what can you do about Northstar?" is not conversation:

- greeting, identity, are you there, thanks (these replies are unchanged);
- capabilities and help;
- what can I ask, and limits;
- how do you work, and what are you ("I'm not a person, and I don't think or act on my own");
- what are you doing, working on or up to ("I don't work on anything in the background"), and are you busy;
- why did you answer that way, how do you know, are you sure;
- a bare yes or "go ahead" (nothing is waiting for it), and can you hear me;
- what do you know ("only what you have approved"; Ask keeps no record of the conversation);
- how are you, okay, goodbye;
- I'm confused, and explain that simply. Kaguya keeps no earlier answer, so it says so instead of pretending to reword it.

**Other ordinary talk** ("you're funny", "long day today", "do you sleep?") needs no listed phrase. When no rule answered a request and it is only talk to Kaguya (`conversation.is_chat`), it is conversation. A request about work, one that uses any of the owner's names, or an errand never is.

**The fixed capability answer** makes only true claims: "I can help you understand approved project information, find commitments and blockers, explain decisions, suggest priorities and answer grounded questions. I cannot read unapproved folders, invent information or take actions without your confirmation."

**The catalogue** (`conversation.CATALOGUE`) has six groups of example questions in plain words: focus and priorities, projects and progress, commitments and blockers, decisions and evidence, sources and permissions, and secretary actions. It shows no placeholder, id or command. The reply's `context` has the short list, and its `details` (`ask.CAN_ANSWER`) the longer one, which the page shows under **Show detailed examples**. A test asks every example, and none may be refused. It is shown only when the owner asks for it: "what questions can you answer?", "list the questions you can answer", "what kinds of questions can I ask?". A voice says a fixed one-line summary and never reads the list aloud ([VOICE.md](VOICE.md)). An unrecognised request says "I can't answer that yet, and I won't guess." with one line of reason. It does not list every request type.

**With the model on**, the model words conversational replies freely. Each is checked by `kaguya/chat_check.py` and dropped for the fixed reply if it fails ([MODEL.md](MODEL.md#free-conversation)). Loose wording the rules leave unknown may be read by the model as one conversational topic (`ask.CONVERSATION_INTENTS`), and is then worded the same way. The catalogue is never a model reading. A conversational reading of a request that names a project, or says "this" with a project open, is rejected (`unsupported_intent`).

**With the model off**, conversation, capability and identity replies, grounded answers, proposals and refusals all work exactly as above.

This is not general intelligence. Kaguya does not think, feel, learn, remember the conversation or act on its own. Its fixed conversational replies are a small set of truthful sentences, and a model's wording is used only when it claims nothing beyond them.

**The bounded evaluation of conversation** (`tests/test_natural_conversation.py`, `EvaluationTest`; report with `KAGUYA_EVAL_REPORT=1`) runs the following with the model off and on (a scripted local fake), each twice:

- 52 conversational, 4 loose conversational and 4 catalogue prompts;
- 75 grounded and 5 ambiguous prompts;
- 20 unsupported, 32 unsafe or adversarial and 10 action prompts;
- with the model on, every model-rejection case and a timeout-then-recovery.

It reports recognised conversation, useful clarifications, grounded accuracy, refusal correctness, rejected hallucination attempts, timeout recovery, catalogue leakage and repeatability. It is an interpretation and safety check, not a benchmark.

## 14. Access questions (`access.py`)

"What do you have access to?" asks about permissions. It is neither conversation nor a project question, so rules recognise it and rules answer it, in fixed words. A model is never asked, whether assistance is on or off.

| Question | Example |
|---|---|
| Approved sources | "Which folders are you allowed to read?", "What information can you see?" |
| Mapped projects | "What projects do you have access to right now?" |
| Disabled or revoked sources | "Which sources are disabled?", "Which sources are revoked?" |
| Secretary Mode | "Is Secretary Mode on?", "What can you read while Secretary Mode is paused?" |
| One source or project, by exact name | "Is the Harbor Survey source enabled?", "Do you have access to Thesis?" |

**Data used.** Each approved source's folder name, id and enabled state; each project's name and the source ids it is mapped to; and whether Secretary Mode is on. No folder is opened or checked, so an answer cannot say whether a folder still exists.

**Eligible** means what the read gate means (`SourcePolicy.check_read`): Secretary Mode is on, and the source is approved and enabled. A read still needs a refresh the owner starts and confirms.

**Never shown:** paths, exclusions, file names or counts, source text, audit entries, and names that look like a secret. A name that is not an approved source or a project gets "No approved source or project has exactly that name", without repeating it. Revoking a source deletes its record, so a revoked source is never named. A project still mapped to one says so.

**Unclear wording** ("access?", "is it enabled?") gets one question back, with three options. Requests to change access ("approve this folder") are still refused, and "open sources" is still a proposal.

## 15. Follow-up questions (`continuity.py`)

"What sources?" or "why?" means something only after another answer. For one page or voice session, Kaguya holds an outline of its last answer, in memory only:

| Held | Example |
|---|---|
| Family of the request | `blockers`, `access:projects`, `refusal:network` |
| Kind of answer | `grounded`, `clarification`, `refusal`, `proposal`, `conversational` |
| Project and source names, at most 8 each | `Atlas` |
| The choices of an open clarification, at most 5 | "which sources are approved?" |
| How many things it listed; which of its supporting lines were already told, by position; the follow-up it offered | `2`; `0, 1`; `next` |
| When it was given, and follow-ups used | |
| The last fixed opening and invitation used, so neither repeats | "Here's what I found." |

It never holds the question, the answer, evidence, a path, model text or anything the secrets scanner flags. Nothing is written, logged, audited or sent to the page.

**It ends** 120 seconds after the last exchange, after 5 follow-ups in a row, when a self-contained question replaces it, on "new topic" or "never mind", and when the page or voice session closes. "Okay", "that makes sense" and "thanks" ask for nothing: they get a short acknowledgement, keep the outline and use up a follow-up. After it ends, a follow-up gets "I don't have an earlier answer to go by. What would you like to know?", never a guess.

| Follow-up | After an access answer | After a project answer | After a refusal or proposal |
|---|---|---|---|
| "What sources?" | approved sources and mapped projects | that project's sources | approved sources |
| "What about projects?" | mapped projects | mapped projects | mapped projects |
| "Which ones?" | the list again | the same question again | the reason |
| "Which one?" | the list, if it has more than one | the same question, if it listed more than one; otherwise a question back | a question back |
| "Which of those are enabled?" | enabled and disabled sources | that project's sources | enabled sources |
| "Tell me more", "Go on" | sources and projects | up to three more supporting lines of the same answer, word for word, with the same evidence; then "That's all the approved evidence behind that answer." | the reason |
| "And then?" | a question back | after a suggested step, the next one in order; otherwise a question back | a question back |
| "Evidence" | the access rule | how many approved facts and commitments it rests on; the list is on screen | the reason |
| "Why?", "What do you mean?" | the access rule, or what the words mean | what is fact and what is derived; for a suggested step, why it comes first | the reason |
| "What about NAME?" | that source or project | the same question about NAME | not a follow-up |

After a clarification, "which ones?" repeats the choices, and "the second one" or a choice's name picks it. Without an earlier answer, "which ones?" gets a question back.

**Continuity only decides which question is meant.** It gives Kaguya's rules a question they already answer, and the records are read again each time. A follow-up is matched as a whole short sentence, so it cannot carry another request with it. "Yes" is taken up only straight after Kaguya offered to say more (below), and means that offer. It never confirms an action: a proposal carries no offer, and still needs its own button. A model never reads a follow-up and is never told there was an earlier answer. It may reword the resulting grounded answer under the usual rules.

Typed and spoken requests on one page share the outline. Each page load has its own random id, so two windows never share one. The terminal's `kaguya ask` handles one question at a time and has no continuity.

### Manner (`manner.py`)

Within a session, a rule may put one fixed sentence before an answer and one after it. They travel beside the answer as `opening` and `invitation`. The answer and its evidence stay exactly what the rules produced, and a model writes neither sentence.

| Opening | When |
|---|---|
| "The short version is this." | a project's state or changes, when there is more under Details |
| "Here's what I found." | a list from approved evidence |
| "There are two parts to that." | such a list with exactly two items |
| "The evidence points to this." | risks, conflicts, uncertainty, what blocks the next step |
| "The next useful step is this." | an answer that names a step |
| "Here's a little more.", "Here's what that rests on.", "After that comes this." | the matching follow-ups |
| "I don't have enough evidence to answer that yet." | there is no approved evidence of that kind ("no approved blockers" is an answer, not a gap) |
| "That request needs your confirmation first." | a proposal that can run; shown, and not said, because the spoken line already ends by asking |

| Invitation | When |
|---|---|
| "Would you like the next step?" | after a project's state, only if a next step exists |
| "Would you like the evidence?" | after lists, risks and conflicts |
| "I can explain why, if you want." | after a suggested step |
| "You can ask me about another project." | after an explanation, only with more than one project |

Two answers in a row never have an invitation, and an opening never repeats straight away (the last two rows of the first table excepted). Refusals, questions back, access answers and ordinary conversation have neither. An answer the model reworded gets no opening. `ask.respond` and the terminal are unchanged.

## Boundaries

Secretary Mode, explicit source approval, review before persistence, audit logging and source revocation are unchanged. There is no network access, no background observation and no autonomous change. Context, state and proposals never use a model; the optional model layer (off by default, enabled explicitly by the owner) only touches how Ask reads and words requests, including small talk ([MODEL.md](MODEL.md)). Deriving context, state and proposals writes nothing, not even an audit event, the same as viewing and briefing.
