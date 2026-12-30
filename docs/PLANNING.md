# Planning and decision support

Kaguya can suggest what to do next on a project and explain why. It works only from approved data, and it never stores, executes or changes anything. It extends the pipeline in [INTELLIGENCE.md](INTELLIGENCE.md):

approved facts and commitments → context (`context.py`) → state (`state.py`) → ordered next actions (`next_actions.py`) → plan, proposals and answers (`planning.py`, `proposals.py`, `ask.py`, `briefing.py`)

## 1. What a plan is

`planning.derive_plan(ctx)` returns a `Plan` for one project. It is built from the project's context only: the approved facts and commitments of sources that are explicitly mapped to the project, approved and enabled. The plan contains:

| Part | Where it comes from |
| --- | --- |
| goal | the state's focus: the newest approved milestone, otherwise the newest approved goal |
| state, status, confidence | `derive_state` (docs/INTELLIGENCE.md) |
| open work | approved commitments that are open, in progress or deferred |
| dependencies | every open commitment that depends on other open work |
| blockers, waiting, progress | state fields, with their evidence |
| stale, conflicts, missing | state fields: what is out of date, what disagrees, what is not known |
| actions | ordered next actions (section 2) |
| held | open work that is not suggested, with the reason |
| no safe action | why nothing can be suggested, when that is the case |
| proposals | bounded proposals (section 4) |
| excluded | how many records from revoked or disabled sources were left out |

**The plan is not stored.** It is derived again on every request: `kaguya plan`, Ask and the briefing each compute it fresh. A stored plan would be wrong as soon as a fact, commitment or source changed, and it would be a second copy of data the store already holds. The plan is a view of the evidence, not a record. Every JSON form says `"stored": false`.

## 2. Ordered next actions (`next_actions.py`)

`order_actions(ctx, state)` applies fixed rules. It does not use a model and it never guesses.

**Eligible work.** Only approved commitments of the project that are open or in progress can be suggested.
- Completed and deleted work never appears.
- Deferred work is held, with "deferred until DATE: REASON".
- Work from revoked or disabled sources is already missing from the context, so it cannot appear.

**Ready work.** A commitment is ready when it has no open dependency and is not waiting on anyone. Only ready work is suggested as something to do.

**Dependencies.** Blocked work is never suggested itself.
- The planner follows the commitment's dependency chain down to the ready work at the end. That step is suggested instead, as "unblocks X (priority …; …)".
- An unblocking step takes the better of two ranks: its own, and the rank of the work it unblocks. Each rank is computed as if nothing blocked the work. The ranking puts blocked work in its "waiting" band, so the unblocked rank is the one that counts here.
- A chain that cannot move is held, with its reason. The reasons are: the chain is a cycle, it reaches deferred work, it reaches work waiting on someone, or it reaches work outside the project's approved context.
- `kaguya commitment depend` refuses cycles when they are entered. A cycle that is already stored is still held and is never suggested.

**Waiting.** Work that waits on someone becomes one "Follow up with WHO about …" action per person or thing. These actions come after every ready action. Kaguya sends nothing itself.

**Order.** Actions are sorted by:
1. effective rank;
2. their own rank;
3. id.

Follow-ups come last.

**Duplicates.** When two ready commitments have the same next action (ignoring case and spacing), they become one action that cites both, with the reason "also covers …".

**Effort.** Each action gets a rule estimate based on the first word or words of its action text:
- *quick*: email, call, send, ask, book, confirm, follow up, and similar;
- *substantial*: write, draft, build, research, prepare, plan, and similar;
- *moderate*: anything else (the default).

Every estimate says it is a rule, not a measurement.

**Urgency.** Taken from the commitment's priority (due date, overdue).

**Confidence.** A fixed value per rule: do 0.8, unblock 0.8, follow up 0.6. It is capped by the project state's confidence: high allows 1.0, medium 0.7, low 0.5. When the cap applies, the action's reasons say so. Confidence measures how directly the evidence supports the suggestion. It is not a probability of success.

**Each action has:**
- a stable id: a hash of its kind, the commitment it acts on, and its text, so the same situation gives the same id;
- the project and commitment it refers to;
- its text and its reasons;
- evidence references, as `[path:line · approved DATE · commitment ID]`;
- its dependencies and the work it unblocks;
- its effort, urgency and confidence;
- the existing command that would carry it out (`kaguya commitment start|complete|wait …`);
- `requires_confirmation: true`;
- lifecycle state `proposed`.

A suggestion has no other lifecycle state. When you act on it, or the evidence changes, it stops being derived.

**No safe next action.** When nothing is ready and nobody is waited on, the result says why instead of suggesting held work:
- every mapped source is revoked or disabled;
- no source is mapped;
- there are no approved open commitments;
- every open commitment is deferred or blocked, with the list.

## 3. Decision support in Ask

The six questions below are answered from the plan. They work in the terminal (`kaguya ask`) and in the desktop Ask box, which calls the same `ask.respond`. Without a project name, Kaguya uses the project of the commitment you are looking at, or asks which project you mean.

| Question | Answer |
| --- | --- |
| What should I do next on P? | The first action, why, its effort, urgency, confidence and command, the next two actions, any uncertainty, and other proposals |
| What are my options for P? | Every action in order, the work that is not an option yet and why, and the owner decisions (defer or reprioritise, unblock) |
| What is blocking the next step (on P)? | Whether the top step is free, waits on someone, or is held up by a dependency, plus held work and approved blocker facts |
| What information is missing for P? | Missing state, stale and conflicting evidence, open work without a due date, and the clarifying proposals. Kaguya does not fill any of these in |
| Which task should I do first (on P), and why? | The first action and its reasons, and why it comes before the next one |
| What happens if I defer X? | `planning.if_deferred` (below). X is a commitment id, prefix or title, or "this" |

**The defer question.** `if_deferred` works on an in-memory copy of the context and changes nothing. It reports:
- that the due date stays where it is;
- which work stays blocked because it depends on X;
- what the suggestion would become if X is the current one;
- the command that would defer it.

It does not predict how the work will go.

**Rules for every answer:**
- Every factual statement carries its source reference, and the answer's evidence list names each element it used.
- When confidence is below high, or a conflict affects the current status, the answer says so ("Uncertain: …").
- An unknown project or commitment, or a question with no evidence, is said plainly and never guessed.

## 4. Proposals

`proposals.py` derives these types. Each names the existing command or owner decision it needs, and each changes nothing.

| Type | Proposal | Command or decision |
| --- | --- | --- |
| `choose_next_action` | the planner's first non-follow-up action, with "it unblocks …" when that applies | `kaguya item ID` |
| `unblock_dependency` | resolve a dependency, a wait or a blocker fact | `kaguya item ID`, `kaguya fact retire ID --reason TEXT` |
| `update_stale_status` | review a status from a changed or old file version | `kaguya fact retire ID --reason TEXT` |
| `review_conflict` | resolve conflicting status facts | `kaguya fact retire ID --reason TEXT` |
| `clarify_missing` | approve or add the missing status, milestone or goal | `kaguya fact scan SOURCE --commit` |
| `defer_or_reprioritize` | active overdue work that is blocked or waiting and cannot move | `kaguya commitment defer ID --reason TEXT --until YYYY-MM-DD`, or `kaguya commitment override ID BAND --reason TEXT` |

Proposals are derived fresh, not stored. Nothing in the architecture needs a stored proposal: a proposal is accepted by running an existing confirmed and audited command, and that command's record is the durable trace. A stored proposal would also go stale as soon as its evidence changed. The review queue stays reserved for what really needs persistence before approval: files, candidates, facts and closures.

`choose_next_action` and `kaguya plan` use the same planner, so `kaguya state`, `kaguya plan`, Ask and the briefing never disagree about the next step.

## 5. Briefing

`kaguya brief` has a **Plan** section. It shows one line per project that has approved open work, up to five projects. Each line has:
- the recommended next action, with its source reference;
- one reason (what it unblocks, otherwise its priority);
- a "blocked: …" note when other work is held behind a blocker;
- a "missing: …" note when there is no approved status, milestone or goal.

A project with open work but nothing safe to suggest shows "no safe next action: …" instead. When a project has a Plan line, the Project state section does not repeat its "next:" line. `--json` adds a `planning` section.

## 6. CLI

```sh
kaguya plan PROJECT [--date YYYY-MM-DD] [--json]
```

This prints:
- the goal, state, status and confidence;
- open work, dependencies, blockers, waiting work, progress, stale information, conflicts and missing information, each with reasons and references;
- the ordered actions, each with its id, kind, effort, urgency, confidence, lifecycle state, reasons, evidence references and command;
- held work, proposals and the excluded count.

It opens no source, takes no lock, writes nothing (not even an audit event), and works with Secretary Mode off.

## 7. Decisions settled first

1. **Durable suppression of rejected commitment candidates.** Rejecting a candidate writes a suppression record (`suppressions.json`, kind `candidate`) and audits `candidate.suppressed`. The record holds:
   - the folder-based candidate key: root, path, rule and normalised title, hashed;
   - that key combined with the source version;
   - a version key;
   - path, rule, source hash and review item id.

   It never holds the excerpt or the title. A queue purge removes the item but not the rejection, so the same file version never proposes it again. A changed file version may propose it again, for a fresh decision. The same key is used for fact suppression.
2. **Deleted commitments stay deleted.** A deletion tombstone keeps a key that does not depend on the source id: the folder-based candidate key, `root_key`. A revoked source that is approved again, which gets a new source id, never proposes a deleted commitment again.
3. **Disabled sources are excluded until enabled again.** Their facts and commitments are left out of context, state, Ask, the briefing, the desktop views, proposals and plans. The reason given is "source disabled (excluded until you enable it again)". The records stay stored and unchanged, for audit. Enabling the source restores them.
4. **Conflicts within older status history are not reported.** Kaguya detects conflicts that affect the current status (docs/INTELLIGENCE.md section 7). Disagreements only among superseded statuses are left out.
5. **Re-approved records stay eligible only at the matching hash.** See docs/INTELLIGENCE.md section 8: if the newly approved file version has a different SHA-256, the record stays excluded and the line goes through fresh extraction.

## Execution classification

`kaguya plan` and `plan_for_project(..., execution=True)` add an `execution` entry to each next action: **executable** (a registered action, with its action id and `kaguya action run` command), **owner confirmation required** (an existing confirmed command, or a registered action whose tier is off), **informational**, or **unsupported** (a follow-up means contacting someone, which is refused as tier 4). Classifying runs nothing; see [AUTOMATION.md](AUTOMATION.md).

## Boundaries

Planning reads stored data only. It adds no network access, no model, no observation of the screen or browser, no notification and no autonomous execution, and it grants no permission. Secretary Mode, explicit source permissions, review before persistence and audit logging are unchanged. The desktop answers the same questions, typed or spoken, because it calls the same core.
