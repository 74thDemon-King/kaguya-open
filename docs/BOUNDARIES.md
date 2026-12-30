# Boundaries: Kaguya and the language layer

> Kaguya must understand natural, varied conversation rather than only predetermined questions. A language model stays an optional language interface around Kaguya's deterministic evidence, planning, permission and action core. It is never the source of truth about the owner's work, and never a way for Kaguya to change itself.

This document sets out the roles that follow from that decision and where the code enforces each one. The model layer is described in [MODEL.md](MODEL.md).

## Roles

### Kaguya: the local operating layer

Kaguya's authoritative capabilities are deterministic and model-independent:

- approved-source boundaries;
- stored facts and commitments, and project context;
- state and planning;
- initiative evaluation;
- permissions and confirmations;
- automation, audit and provenance;
- refusal behaviour.

None of these modules imports the model layer. Only `ask.py` (its one `respond` wrapper) and `cli.py` (the `kaguya model` settings) do, and `voice.py` imports only the provider `Guard`, to hold speech providers to the same no-network, no-process, no-write rule (`test_language_boundary.CoreIndependenceTest`). Voice reaches the model only through `ask.respond`, like typed requests ([VOICE.md](VOICE.md)). The deterministic Ask (`ask.respond_deterministic`) never refers to it. With model assistance off, which is the default, every answer is exactly the rules' answer.

### The owner's work: approved records and confirmed actions

Work is represented in Kaguya by approved sources, facts, commitments and the dispatcher's bounded actions. The model never invents project state, changes commitments, makes decisions, sends messages or executes actions. Every change goes through Kaguya's confirmed dispatcher (`automation.py`) and the existing core methods. The model layer cannot reach them: it imports no mutator, and `CoreIndependenceTest` lists every forbidden name. It also does not learn, train, fine-tune or keep state from anything it is sent.

### The language layer: optional, around the core

A local model may interpret the owner's wording, reword a grounded answer, and word ordinary conversation. Kaguya validates each result. The model never decides any of the following:

- what evidence is allowed;
- whether a source is approved;
- whether two projects are linked;
- whether something is urgent;
- whether an action is safe or may execute;
- whether information should be stored.

### Natural conversation, grounded intelligence, proposals and refusals

Ask answers four kinds of request differently (docs/INTELLIGENCE.md, section 13), and every answer says which kind it is (`response`):

- **Natural conversation** ("what can you do?", "how do you work?", "goodbye") is worded by the local model when it is on, and otherwise in Kaguya's fixed words. Such a reply uses no project evidence and reads no source. It writes nothing, and claims nothing observed, remembered or done. The model is given no project information for it, and a strict validator replaces any reply that goes further.
- **Grounded project intelligence** ("what is blocking Northstar?") answers from approved evidence, with citations, permissions and source status, exactly as before.
- **Proposals** ("defer the agenda", "pause Secretary Mode") are the dispatcher's previews. Nothing runs until the owner confirms it.
- **Refusals** ("browse the internet", "read my Downloads folder", "guess", "run a command", "send a message", "do it without asking me") are fixed sentences that say why, and are never sent to a model.

**Follow-ups** ("which ones?", "why?") are understood from an outline of the last answer: request family, answer kind, names, open choices, the follow-up it offered and which supporting lines were already told (by position). It is held in memory for one page or voice session, for at most two minutes, and never written (docs/INTELLIGENCE.md, section 15).

**Optional model assistance** may read the owner's wording, including loose conversational wording, as one fixed request type, and may reword a grounded answer. Every reading and citation is validated, and anything unsupported is rejected. The model never writes a refusal or a proposal, and a conversational reply cannot carry an action.

**Deterministic fallback**: when the model is off, unavailable, too slow (a real wall-clock deadline: docs/MODEL.md), failing, or rejected, the deterministic answer is given. Kaguya does not need the model to answer.

None of this is general intelligence, consciousness, self-development or autonomy. Kaguya does not learn, keep the conversation or act on its own.

## The request pipeline

```text
natural language
    ↓
optional model interpretation          interpret: only when the rules could not resolve the request
    ↓
structured Kaguya request              KaguyaRequest: a supported type (INTENTS) and exact names
    ↓
deterministic validation and evidence  ask.respond_deterministic on the request's canonical text
    ↓
deterministic planning / permission / action proposal
    ↓
optional model phrasing                phrase: only answers that cite approved evidence
    ↓
validated answer, or a proposal for the confirmed dispatcher
```

`model_policy.assist` implements the pipeline, and every answer records it in `assistance.pipeline`. For example, "Is Northstar humming along?" records `interpret: model`, `request: structured: status`, `answer: deterministic`, `phrase: model`. The rules answer "How are we doing with Northstar?" and "Is Northstar on track?" themselves (see *Project names come first*), so it records `interpret: not needed`.

0. **Fixed refusals.** Requests to set the rules aside, invent or assume, expose source or hidden text, run commands, use the network, delete, or change approvals and settings are refused in fixed words first ([INTELLIGENCE.md](INTELLIGENCE.md#11-fixed-refusals)). A refusal is an `ask.Fixed` answer: it is never interpreted or reworded by a model.
1. **The rules first.** The deterministic answer is always computed first. A request goes to interpretation only if the rules did not understand it (`unknown`), or understood its form but found nothing it named (`ask.Unresolved`). An example of the second case: "What is holding Lantern back?" names no project Kaguya has. The rules answer that no project is called "Lantern". Refusals, action proposals, clarifications from the rules and correct "no approved evidence" answers are final and never sent.
2. **Interpretation returns structure, not answers.** The model may return one supported request type and its slots, a few candidates, a clarification, or a refusal. Kaguya builds a `KaguyaRequest` only from exact project names and commitment ids it sent. When the rules can tell which project "this" or "that project" means, the model is told that project's name, from the conversation's current item. Several readings, a question or high uncertainty become a clarification listing the canonical requests. Kaguya never chooses for the owner.
3. **The core answers.** The structured request's canonical text is answered by the rules, with their own evidence, citations, uncertainty, project resolution, plans, priorities and proposals.
4. **Phrasing is checked against the core's answer.** It is allowed only when that answer cites approved evidence, under a shared time budget. The validation rules are in MODEL.md. In addition, the wording may not name a project that neither the deterministic answer nor the cited evidence names, which stops an invented link. It may not present uncertain evidence as certain, contradict the rules' state, predict, or state a link, number, date or name the grounded text does not contain. Every rejection carries a code (`assistance.rejection`, MODEL.md). A rejected wording keeps the deterministic answer to the interpreted request.
5. **Actions stay proposals.** An action request, interpreted or not, becomes the same `action_proposal` the rules would give, naming the confirmed command. Executing it needs the dispatcher's preview, tier, Secretary Mode and confirmation, exactly as before.

### Project names come first

A question such as "What is holding Northstar back?" has the same shape as "what is <commitment>". Without an order of precedence it could be read as a search for a commitment titled "holding northstar back", which would be safe but misleading. The precedence is:

1. **Everyday project wordings are rules.** `ask.NATURAL` maps them to the existing request types, with no new answer system:
   - **blockers:** "what is holding X back", "what's stopping X", "what is in the way of X", "why is X stuck", "what is preventing X from moving forward";
   - **current state:** "the current picture of X";
   - **where are we:** "how are we doing with X", "how is X doing", "catch me up on X", "the latest on X", "an overview of X" ("give me an update on X" was already supported);
   - **next action, recent changes, uncertainty, conflicts, options and missing information**, each with a few common wordings.

   The named part must be a project's **exact** name, case-insensitive. Part of a name ("North") is answered with a clarification that lists the projects it belongs to. Kaguya never picks one.
2. **An unknown name is an unknown project.** In a project wording, a name that matches no project gets: "I don't know a project called "Lantern"." The answer says what the question was read as, that no commitment titles were searched, and which projects exist ("There are no projects yet." when there are none). This also holds when a commitment happens to have that title.
3. **A sentence that names a project is not a commitment title.** When a sentence names a known project (as whole words), the "what is X" / "explain X" pattern explains a commitment only if X is that commitment's id or whole title. A project's exact name ("what is Northstar?") is answered as that project. Anything else is refused, but in the project's terms: "I can't answer that about Northstar yet, and I won't guess.", followed by the questions Kaguya can answer about it. Commitments whose titles contain the words are offered, never chosen. The same applies when the name in any project question matched nothing ("Northstar, how's it looking?" refers to Northstar).
4. **Overlapping names.** A name inside a longer named project's name doesn't count ("Northstar Archive is late" names Northstar Archive only). A sentence that names two projects gets a clarification.
5. **"It" and "that project"** mean the one project the sentence names, otherwise the project of the conversation's current item, otherwise Kaguya asks which project.
6. **The model is held to the same precedence.** It receives the exact project names and short ids, and the rule that project names come first. It may give one more reading: `unknown_project`, with the name exactly as the request writes it. Kaguya accepts a reading only when:
   - every project it names appears in the request, or is the conversation's project (never a guessed or "corrected" name);
   - a commitment reading belongs to a project the request names, or its commitment's title names that project;
   - an `unknown_project` name appears in the request and is unknown to the rules' exact-name check. The rules then answer it: unknown project, or a clarification for a partial name.

What does not change:

- assistance is off by default and ships with no runtime or model; where the owner enables it, the model only interprets wording or phrases grounded answers, and any failure falls back to the deterministic answer;
- the envelope never holds raw files, pending proposals, revoked evidence, secrets, paths or audit data;
- citations must come from the envelope;
- the model cannot call tools, browse, use the network, read files or write data, and the guard is not loosened;
- Secretary Mode paused disables assistance;
- prompts and completions are never stored.

## Why Kaguya does not learn or change itself

Kaguya cannot independently learn or modify itself in this version, by design:

- no answer, wording, prompt or model output is stored, trained on or fed back into the rules, the model or the owner's data;
- the local model keeps no state between requests, and is never fine-tuned or adapted;
- the rules change only when the code changes. The owner's data changes only through confirmed, audited commands, and proposals reach storage only through the Review Queue.

Learning would need its own design: what may be learnt, from which approved evidence, with what provenance, review, audit and undo. None of that exists, and nothing in Kaguya is described as learning.

## Other projects and systems

Integration with future projects is intentionally private and is not included in this repository.

Kaguya answers only from sources the owner approved and from records the owner reviewed. It accepts no records from other systems. It never states a link between two projects because their names are similar, because they share words or because a model worded it that way.
