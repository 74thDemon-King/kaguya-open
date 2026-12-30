# Reviewed project facts

Kaguya can answer "where are we with this project?" from evidence the owner has approved, and say where every part of the answer came from.

A **project fact** is one short line copied exactly from approved Markdown, such as `Status: pilot running in two teams` or `- **Decision:** use the small room`, stored with its provenance once the owner approves it. Kaguya can detect such lines, but nothing becomes stored context without the owner's approval.

**Approved fact excerpts are stored locally after explicit approval.** The exact line is kept in `facts.json` in the owner-only data directory (mode 0600) until the owner deletes the fact. It is never sent anywhere.

## What stays the same

Fact detection uses no language model, network access, screen access or background monitoring. It runs only when the owner asks (`kaguya fact scan`). Secretary Mode, source permissions, exclusions, the secrets scanner, audit logging and the confirmation rules are unchanged, and facts pass through all of them. The project ownership rules are unchanged too: a project is linked to its sources only by the owner's `kaguya project add` and `project sources`.

## Categories

There are exactly six categories: `status`, `decision`, `blocker`, `milestone`, `plan` and `goal`.

## Rules (`facts.py`)

Detection is deterministic: fixed patterns, no model, no inference from general prose. The excerpt is the exact source line, never summarised, shortened or rewritten.

| Rule | Matches | Confidence |
| --- | --- | --- |
| `marker:<category>` | A line that starts with an explicit label and a colon, optionally after a list marker or heading marks and with optional bold: `Status:`, `Current status:`, `Project status:`, `Decision:`, `Decisions:`, `Decided:`, `Blocker:`, `Blockers:`, `Blocked by:`, `Milestone:`, `Milestones:`, `Next milestone:`, `Plan:`, `Goal:`, `Goals:`. The label must be written as shown or in capitals (`STATUS:`). | 0.85 |
| `heading:<category>`, list | List items under a heading that names exactly one category: `Status`, `Current status`, `Project status`, `Decision(s)`, `Decision log`, `Key decisions`, `Blocker(s)`, `Open blockers`, `Blocked by`, `Milestone(s)`, `Next milestone(s)`, `Upcoming milestones`, `Plan`, `Project plan`, `Goal(s)`, `Project goals`. Case-insensitive; bold and a trailing colon are ignored. | 0.75 |
| `heading:<category>`, line | A single one-line paragraph directly under such a heading. | 0.7 |

Confidence is fixed per rule. It records how explicit the signal was, not a probability.

### Not matched (conservative by design)

- lower-case labels (`status:` is common in configuration snippets);
- general prose, even when it says "we decided";
- a label with no text, or no colon (`Status - pilot`);
- headings that only contain a category word (`## Status update`);
- checkboxes and lines a commitment rule matches (`- [ ] …`, `TODO: …`) under a category heading, because these are tasks, which commitment extraction handles;
- multi-line paragraphs, tables and quotations (each ends a heading section);
- front matter, fenced code and indented code;
- lines longer than 500 characters: they are skipped, never truncated.

## What is read

Fact detection reads exactly what commitment extraction may read, through the same `read_approved` gate:

- Secretary Mode is on, and the source is approved and enabled;
- the path is not excluded;
- the file is Markdown, and its latest version was approved in the Review Queue;
- the file has the approved size (otherwise it is skipped unopened) and the approved SHA-256;
- the file passes the secrets scan (owner exceptions do not apply to extraction).

A file that changed since approval is skipped until its new version is re-indexed and approved. No unapproved file is opened. `kaguya fact scan PATH` is a dry run. With `--commit`, new proposals are added to the Review Queue. Both write a `fact.preview` or `fact.run` audit event with file paths, skip reasons and counts, never the line text.

## Review

Every detected fact enters the existing Review Queue as a `fact` item, labelled "rule-detected fact; not stored until you approve it". The item holds the category, the exact excerpt, the line number, the rule, the confidence, the file's SHA-256, a fingerprint and a version key.

- **Approve** (`kaguya queue approve ID`, `kaguya item ID`, or the desktop Review view with confirmation) stores a `ProjectFact` whose id equals the item's id. Approval is the only way a fact is stored: the store refuses an unapproved fact, a fact without provenance or an exact excerpt, and an id that already exists. A next action is refused for facts.
- **Reject** closes the item and writes a suppression record (`suppressions.json`, audited as `fact.suppressed`). The same fact (same folder, file, category, rule and text) at the same file version is not proposed again. If the file later changes and its new version is approved, it may be proposed once more for a fresh decision.
- **Defer** keeps it open.

Duplicates are never proposed:

- not while the item is pending or deferred;
- not once the fact is stored (active, retired or deleted, whatever the file version);
- not twice within one file.

## Rejections outlive queue purges

Purging a rejected item with `kaguya queue purge` removes the visible queue item only. The rejection is kept in `suppressions.json` (`suppression.py`), separately from the queue:

- one record per rejected item: its keys, folder, file, category, rule, file SHA-256, review item id and times, never the excerpt or its text;
- written when you reject; for an item rejected before suppression records existed, the purge writes it before removing the item (the `queue.purged` event counts `suppressions_recorded`);
- never removed automatically.

The keys use the folder path rather than the source id, so a rejection also holds after the folder is revoked and approved again. Commitment candidates do not have suppression records yet: purging a rejected commitment candidate still forgets that rejection.

## Detection in refresh

`kaguya refresh PATH` runs fact detection as its own stage, after commitment extraction and before closure checks (docs/REFRESH.md). It previews first, reads only through the same gate, and asks separately before queueing anything. `kaguya fact scan` remains available for one source.

## Stored fact (`ProjectFact`, `facts.json`)

| Field | Meaning |
| --- | --- |
| `id` | stable id (equals the review item's id) |
| `project_id` | the project, when exactly one project's approved source mapping contained the source at approval; otherwise `null` |
| `category` | one of the six categories |
| `excerpt` | the exact source line |
| `text` | the line without list marker and label, for display |
| `source_id`, `source_root`, `source_path`, `line` | where it came from |
| `rule`, `confidence` | how it was detected |
| `source_hash` | SHA-256 of the approved file version it was read from |
| `status`, `approved_at` | the owner's approval |
| `state` | `active`, `retired` or `deleted` |
| `fingerprint`, `review_item_id` | duplicate prevention and the provenance link |
| `history`, `retired_reason`, `updated_at`, `deleted_at`, `created_at` | lifecycle |
| `schema_version` | 1 |

Provenance cannot be edited. `replace_fact` refuses any change to the source, path, line, excerpt, rule, hash, category, fingerprint or review item of a live fact.

## Lifecycle

| Command | Effect | Audit |
| --- | --- | --- |
| `kaguya fact retire ID --reason TEXT` | The fact is no longer current. It is kept as history; answers stop using it. | `fact.changed` |
| `kaguya fact restore ID` | A retired fact becomes current again. | `fact.changed` |
| `kaguya fact delete ID` (type the id, or `--yes`) | Replaces the fact with a content-free **tombstone**: it keeps the id, category, rule, source id, project id, approval time and fingerprint, and removes the excerpt, text, path, line, file hash and history. The approved queue item, which also held the excerpt, is removed. The tombstone stops the same line from ever being proposed again. Unconfirmed deletion is refused. | `fact.deleted` with a SHA-256 of the deleted record (proof of what was deleted, without the content); `fact.refused` |

## Project association

A fact belongs to a project only through the owner's explicit source mapping (`kaguya project add NAME --source SOURCE`). Kaguya never infers that a folder or file belongs to a project, even if the folder has the project's name.

- `project_id` is recorded at approval only when exactly one project maps the source. A source mapped to no project, or to several, gives a source-level fact (`project_id: null`).
- Answers use the **current** mapping: a project's facts are the active facts from its mapped sources. Remove a source from a project and its facts stop answering for that project.
- When no project matches a question but an approved source's folder has exactly that name, the answer is source-level context and says so.
- Facts from a revoked source are excluded from answers (they stay stored), and "where are we" shows only the newest approved status, noting how many older ones it supersedes ([INTELLIGENCE.md](INTELLIGENCE.md)).

## Grounded answers (`ask.py`)

`kaguya ask "TEXT"` and the desktop Ask box answer:

| Question | Uses |
| --- | --- |
| "Where are we with P?" / "How is P going?" / "Update on P" | stage (set by you), counts from approved commitments, the next action, active status facts, active blocker facts |
| "What is the status of P?" | active status facts |
| "What decisions have we made about P?" | active decision facts |
| "What is blocking P?" | active blocker facts and approved commitments waiting on someone |
| "What are the next milestones for P?" | active milestone facts |
| "What is the plan for P?" / "What are the goals for P?" | plan / goal facts |
| "Where did this come from?" (with an open commitment or fact), "where did ID come from?", "where does WORDS come from?" | one fact or commitment's provenance; the exact excerpt in details |

Answers use only approved project facts, approved commitments, and stored project and source metadata. Pending proposals are counted ("2 proposed fact(s) await your review. I don't use them until you approve them.") but never used.

Every statement from a fact or commitment carries a compact reference with the source path, line number and approval status:

```text
Status: pilot running in two teams [notes/status.md:3 · approved 2027-01-05 · fact 1a2b3c4d]
```

A reference also notes `file changed since`, `source no longer approved` or `retired by you` when one applies. The response's `evidence` list repeats each reference in structured form.

Raw excerpts appear only in `details`, which the interface shows on request. When there is no evidence, the answer says so plainly, for example "I have no approved decisions for Northstar." An unknown project, or a question outside the list above, is not guessed at.

## Briefing

`kaguya brief` adds a "Project context: approved blockers and status" section when there are active blocker or status facts. Each line shows the text, `path:line` and approval date, never the raw excerpt. `kaguya fact show ID` shows the excerpt. Proposed facts awaiting review are only counted, in the review section. The JSON form has a `facts` object. The briefing still reads stored data only and writes nothing.

## Desktop

Fact proposals appear in the Review view and are approved, rejected or deferred through the same confirmed actions. Today's review summary counts proposed facts. Retiring and deleting facts are terminal-only for now.
