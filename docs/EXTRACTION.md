# Rule-based extraction

Kaguya can propose **commitment candidates** from explicit text in your approved Markdown notes. It uses fixed Python rules only: no language model, no network. Every candidate is labelled *rule-detected candidate; not an approved commitment* and becomes a commitment only if you approve it.

Project facts (status, decision, blocker, milestone, plan, goal) are detected by a separate set of rules over the same approved files, through the same read gate below; see [FACTS.md](FACTS.md). A checkbox or a line a commitment rule matches is never also proposed as a fact.

## What is read

Only Markdown files (`.md`, `.markdown`) that you have **approved as memory**, in the exact version you approved. A file is read only if all of these hold:

1. Secretary mode is on, and the source is approved and enabled.
2. The file still passes the source's exclusions.
3. Its current SHA-256 equals the hash in the approved memory record. An edited file must be re-indexed and re-approved first.
4. It passes the secrets scanner. An owner exception does **not** count here: a file with a likely secret is never used for extraction.

Pending, deferred, rejected, withheld and never-queued files are never opened. They are listed as skipped, with the reason taken from stored metadata.

## Rules

Each rule applies at the **start of a line**, optionally after a list bullet (`-`, `*`, `+`, `1.`) and `**bold**`. A line yields at most one candidate; rules are tried in this order:

| Order | Rule | Matches | Candidate type | Confidence |
| --- | --- | --- | --- | --- |
| 1 | `checkbox` | `- [ ] text` (unchecked only; `[x]` and `[X]` are ignored) | task | 0.9 |
| 2 | `marker:…` | `TODO:`, `FIXME:`, `NEXT:` (upper case); `Next step:`, `Action:`, `Follow up:`, `Follow-up:` | task | 0.8 |
| 3 | `ownership:i …` | `I will …`, `I need to …`, `I must …` | commitment (owner: self) | 0.6 |
| 4 | `deadline:…` | `Deadline:`, `Due:`, `Submit by:`, `Before:` (needs a date), `On <date> …` | deadline | 0.7 |

Confidence is fixed per rule and reflects how explicit the signal is. It is not a probability.

### Dates

The first date in a candidate's text becomes its `due` date when it is complete and valid:

| Accepted | Example | Parsed |
| --- | --- | --- |
| ISO | `2027-01-10` | 2027-01-10 |
| Numeric, **day first** | `10/01/2027`, `3.4.2027`, `03-04-2027` | 2027-01-10, 2027-04-03 |
| Day month year | `10 January 2027`, `10th Jan 2027` | 2027-01-10 |
| Month day year | `January 10, 2027`, `Sept 3rd 2027` | |

A date is never guessed. Each of these is recorded as text with a note, and `due` stays empty:

| Case | Example |
| --- | --- |
| no year | `12 Jan` |
| impossible date | `31/02/2027`, `2027-02-30` |
| two-digit year | `03/04/27` |
| relative or weekday | `Friday`, `tomorrow`, `next week` |

### Ownership

| Text | Owner |
| --- | --- |
| `I will …`, `I need to …`, `I must …` | `self` (first-person phrase) |
| `… Owner: Sam` or `(Owner: Sam Patel)` on the same line | `Sam`, `Sam Patel` |
| `Owner: me` | `self` |
| anything else | **unassigned**. An unassigned task is never assumed to be yours. |

### Never extracted

- checked boxes;
- ordinary prose: "We will…", "Then I will…" (not at line start), "The club secretary will decide.", "On the other hand…";
- `Before:` without a date;
- a standalone `Owner: Sam` line;
- YAML front matter;
- fenced code blocks (```` ``` ```` or `~~~`);
- indented code blocks.

## Recorded for each candidate

- source path, source SHA-256 and line number;
- exact line text (up to 500 characters);
- rule, candidate type, title and proposed next action;
- parsed date, plus the date text and a note;
- owner and the basis for it;
- confidence, `status: proposed` and the label.

A **bare deadline** has no next action. To approve it you must supply one with `--next-action`.

## Review

```sh
python3 -m kaguya extract /path/to/approved/source            # preview: nothing saved
python3 -m kaguya extract /path/to/approved/source --commit   # queue new candidates
python3 -m kaguya queue list
python3 -m kaguya queue approve <id> [--next-action "…"]       # creates a Commitment
python3 -m kaguya queue reject <id>                            # or defer
python3 -m kaguya commitments
```

A file whose size differs from its approved version is skipped without being opened; a same-size file is opened, hashed and skipped if the hash differs. `kaguya refresh` runs extraction as one supervised stage ([REFRESH.md](REFRESH.md)).

Approval creates a new commitment with full provenance and origin `rule_detected`. It never overwrites an existing commitment, and it writes no memory record. Managing it afterwards (complete, edit, defer, delete, priority) and proposed closures are described in [COMMITMENTS.md](COMMITMENTS.md).

## Duplicates

A candidate's identity (fingerprint) is source, file, rule and normalised title. Line number and file hash are not part of it, so:

- **Repeat runs** do not queue a candidate that is already pending, deferred, approved or rejected, or that is already an approved commitment (in any state, including a deleted commitment's tombstone). A rejected candidate is not proposed again for the same file version: the rejection is kept as a suppression record (kind `candidate`, without the excerpt or title, audited as `candidate.suppressed`) that survives a queue purge. A changed file version may propose it again. A deleted commitment's tombstone keeps a folder-based key, so it is not proposed again even after its source is revoked and the folder approved again (docs/PLANNING.md section 7).
- **The same text twice in one file** gives one candidate; later lines are reported as duplicates.
- **Moving a line**, or editing elsewhere in the file, does not create a new candidate.

## Known false positives

- `I will`, `I need to` or `I must` at the start of a line in a diary or quotation ("I will never forget that summer").
- `Action:` or `Due:` used as ordinary labels, such as `Action: none required` or `Due: n/a`.
- Day-first reading of US-style dates: `03/04/2027` is taken as 3 April.
- A list item that copies a TODO from someone else's notes.
- A *candidate* still pending after its checkbox is ticked stays pending; reject it by hand. (An *approved commitment* in that situation gets a proposed closure: see COMMITMENTS.md.)

## Known false negatives

- Tasks without an explicit marker ("email the tutor"), lowercase `todo:`, `I'll` and `I'm going to`.
- Markers inside headings (`## TODO: …`) or mid-sentence.
- Tasks in non-Markdown files, in files not approved as memory, or in files that fail the scanner.
- Relative dates ("tomorrow", "next Friday"), dates without a year, and two-digit years.
- A standalone `Owner:` line meant for the task above it.
- Lines inside indented blocks that are not list items.
- An edited task line gets a new fingerprint, so it becomes a new candidate. The old one is not superseded and must be rejected by hand. If the old one was already approved, `closures` proposes closing it (`candidate_changed`).
