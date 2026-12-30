# Commitments: lifecycle, proposed closures and priority

All of this is deterministic and local, with no language model. Code: `kaguya/commitments.py`, `kaguya/closures.py`, `kaguya/priority.py`.

## Lifecycle

```text
 candidate (review queue)
   proposed ──queue approve──▶ open ◀──pause── in_progress
      │                         │ └──start──▶      │
   queue reject                 │                  │
      ▼                         ├──defer (reason)──┴──▶ deferred ──resume──▶ open
   rejected                     │
                                └──complete──▶ completed ──reopen (reason)──▶ open
                                   (also from in_progress and deferred)

 any stored state ──delete (confirmed)──▶ deleted (tombstone)
```

- **proposed** and **rejected** are a candidate's statuses in the review queue. A candidate is never a commitment until you approve it.
- **open** and **in progress** are *active*; **deferred** is *live* but not active.
- Any transition not in the diagram is refused and audited (`commitment.refused`), and nothing changes.

## Actions

| Action | CLI | Rules |
| --- | --- | --- |
| Start / pause | `commitment start\|pause ID` | open ↔ in progress |
| Defer | `commitment defer ID --reason TEXT [--until YYYY-MM-DD]` | A reason is required. `--until` is a reminder shown by priority; nothing resumes automatically |
| Resume | `commitment resume ID` | deferred → open; clears the reason and date |
| Complete | `commitment complete ID --note TEXT` | From open, in progress or deferred. The note is required everywhere |
| Reopen | `commitment reopen ID --reason TEXT` | completed → open |
| Edit | `commitment edit ID [--title] [--owner me\|NAME\|none] [--due YYYY-MM-DD\|none] [--next-action] [--reason]` | Only these four fields. Title and next action cannot be empty. Dates are never guessed |
| Waiting | `commitment wait ID --on TEXT` / `--clear` | Free text, such as "Sam's reply" |
| Depends on | `commitment depend ID --on ID [ID...]` / `--clear` | Other commitments; self-dependency and cycles are refused |
| Importance | `commitment importance ID high\|normal\|low\|unrated --reason TEXT` | Your rating; Kaguya never sets it |
| Override priority | `commitment override ID critical\|high\|normal\|low\|clear --reason TEXT` | Replaces the computed band; the explanation still shows the computed one |
| Delete | `commitment delete ID [--yes]` | Asks you to type the id; non-interactive use needs `--yes` |
| Show | `commitment show ID` | State, fields, provenance, priority reasons and history |
| List | `commitments [--state S]... [--why]` | Ranked live commitments by default; `--state completed`, `deleted`, `proposed`, `rejected` also work |

IDs may be shortened to a unique prefix of 4 or more characters. Edits, waiting, dependencies, importance and overrides apply only to live commitments; reopen a completed one first.

None of these actions reads a source file, so they all work with secretary mode off.

### What is kept

- **History.** Every change appends `{at, action, changes: {field: [old, new]}, reason}` to the commitment, starting with its approval (`proposed → open`). Prior values are never lost while the commitment exists.
- **Provenance** (source, file, line, exact source text, rule, fingerprint, source hash, review item, origin) cannot be edited by any command.
- **Audit.** Each change writes `commitment.changed` with the id, the action, the **names** of the fields changed, the state before and after, and your reason. Field values (titles, owners, dates) are not written to the audit log. Your reasons are, so keep sensitive detail out of them.

### Deletion

Deletion needs explicit confirmation. A confirmed delete:

1. replaces the commitment with a **tombstone** that keeps only its id, fingerprint, review-item id, origin and times, with `state: deleted`. Title, next action, source line, history and provenance are removed;
2. removes the candidate queue item it came from and any closure items for it, since they hold the source line;
3. audits `commitment.deleted` with a SHA-256 of the deleted record (proof of what was deleted, without keeping it).

The tombstone's fingerprint means extraction will not propose the same source line again ("deleted by the owner"). Earlier audit events, such as `queue.added`, still name the file path; the audit log is never rewritten.

## Proposed closures

```sh
python3 -m kaguya mode on
python3 -m kaguya index /path/to/source --commit
python3 -m kaguya queue approve <id of the changed file>     # approve the new version first
python3 -m kaguya closures /path/to/source                   # preview: nothing saved
python3 -m kaguya closures /path/to/source --commit          # queue proposals
python3 -m kaguya queue list
python3 -m kaguya queue approve <closure id>                 # completes the commitment
python3 -m kaguya queue reject <closure id>                  # keeps it open
```

Kaguya compares each live, rule-detected commitment with the **approved** version of its source file. The same read gates as extraction apply: secretary mode on, source approved and enabled, path not excluded, current hash equal to the approved hash, and the secrets scan passing. A new version you have not approved is never read; the commitment is skipped with "changed since it was approved; re-index and approve the new version first".

| Signal | When | Example |
| --- | --- | --- |
| (none) | The file hash is unchanged, or the same candidate is still produced anywhere in the file | A line moved down |
| `checked` | The original checkbox is now ticked | `- [ ] Draft intro` → `- [x] Draft intro` |
| `candidate_changed` | A line still mentions the task, but the rules no longer produce the same candidate | `TODO: email tutor` → `Emailed: email tutor` |
| `line_removed` | No line mentions the task any more | The line was deleted |
| `file_removed` | You approved the file's removal | The file was deleted; nothing is read |

Each proposal is a `closure` item in the review queue, labelled "proposed closure; the commitment stays open until you approve". It records the commitment, the original line and text, the evidence line and text, and the file hash before and now.

- **Approve:** the commitment becomes completed, with the note "closed by approved closure ⟨id⟩: ⟨reason⟩". This is refused if the commitment is no longer live (for example, you already completed it).
- **Reject:** the commitment is unchanged. The same proposal (commitment, signal, file version) is not made again; a later change to the file can produce a new one.
- Nothing is ever closed automatically, and a closure run never writes `commitments.json`.

## Priority

Priority is a **view**. `rank()` is computed each time you list or show commitments. It never writes, so it cannot reorder, change or delete anything stored. Only live commitments (open, in progress, deferred) are ranked.

### Urgency and importance are separate

- **Urgency** comes from the due date only.
- **Importance** comes only from you (`commitment importance`). Unrated commitments count as normal, and the explanation says "not rated (treated as normal; Kaguya does not guess importance)".

Both are shown for every commitment, so an urgent but unimportant task and an important task with no date are distinguishable.

### Points

| Factor | Points |
| --- | --- |
| Overdue | 40 |
| Due today to 2 days | 30 |
| Due in 3–7 days | 25 |
| Due in 8–30 days | 12 |
| Due later | 5 |
| No due date | 0 |
| Importance high / normal or unrated / low | 25 / 10 / 0 |
| Owner: you / unassigned / someone else | 5 / 2 / 0 |
| Already in progress | 3 |

### Bands, in display order

1. **critical:** overdue or due within 2 days, whatever the score.
2. **high:** score 30 or more. For example, high importance, owned by you, no date: 25 + 5 = 30.
3. **normal:** score 15–29.
4. **low:** score under 15.
5. **waiting:** waiting on something, or blocked by a live dependency.
6. **deferred:** always last. Shows the reason, and if the `--until` date has passed, suggests resuming.

An **owner override** replaces the band (except while deferred, when it is kept but inactive), and the explanation shows both: "owner override: critical (tutor asked); computed priority would be low".

Within a band, commitments are ordered by score (highest first), then due date, creation time and id. The order is deterministic.

### Example explanation

```text
 1. 4d8dfbc7  [critical] open  email tutor
      why: urgency: no due date; importance: not rated (treated as normal;
           Kaguya does not guess importance); owner: Sam; your part may only be to follow up;
           owner override: critical (tutor needs it before Friday); computed priority would be low
```

## Limitations

- Points and thresholds are fixed constants in `priority.py`, chosen by hand and not yet tuned with real use.
- Closure detection looks for the **original** source wording; if you edited the title, `candidate_changed` still searches for the old text.
- Commitments without a source line (none exist yet, since all come from extraction) are skipped by closure checks.
- No recurring commitments, reminders or notifications. `--until` is shown, never acted on.
- Dependencies are within Kaguya only; "waiting on" is free text.
- A commitment's history is removed only by deleting the commitment.
