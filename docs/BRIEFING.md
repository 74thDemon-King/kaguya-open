# Briefing and the item command

Deterministic, local and model-free. Code: `kaguya/briefing.py` (pure logic) and the `brief` and `item` commands in `kaguya/cli.py`.

## `kaguya brief`

```sh
python3 -m kaguya brief [--horizon DAYS] [--focus N] [--date YYYY-MM-DD] [--json] [--all]
```

The briefing is built from **stored data only**: `commitments.json`, `review_queue.json`, and `config.json` (to show the secretary-mode flag). It:

- opens no source file and lists no folder, so it works with secretary mode off;
- takes no lock and writes nothing: no memory, commitment, priority, queue or audit record. On a data directory that does not exist yet, it does not create one;
- changes nothing even in its suggestions: focus and priority are computed views.

Because it reads no source, it is only as fresh as your last `index`, `extract` and `closures` runs.

### Sections

Each commitment appears in at most one of the first three sections.

| Section | What is listed | Reason shown |
| --- | --- | --- |
| **Overdue** | Open or in-progress commitments with a due date before the briefing date. Waiting or blocked ones stay here, with an "also waiting on / blocked by" note | "due 2027-01-05, 5 days ago, and still open" |
| **Waiting or blocked** | Other open or in-progress commitments that are waiting on something, or that depend on a commitment that is still open, in progress or deferred | "waiting on: Sam's reply; due 2027-01-12 (in 2 days)" / "blocked by 15f99b3b "collect data" (open)" |
| **Due soon** | Other open or in-progress commitments due from today to the horizon (inclusive) | "due in 2 days (2027-01-14), within your 7-day horizon" |
| **Deferred: review date reached** | Deferred commitments whose `--until` date is today or earlier. Other deferrals are counted on one line (not yet due, with the next review date; no review date) | "review date 2027-01-03 arrived 7 days ago; deferred because: after exams; resume, complete or defer it again" |
| **Awaiting your review** | Open (pending or deferred) closure suggestions, then commitment candidates. File changes awaiting review are counted on one line | "suggests closing commitment 5b0f1d3e: the source checkbox is now ticked" / "proposed commitment found by a rule; rule marker:todo, owner unassigned" |
| **Suggested focus** | Up to `--focus` (default 3) open or in-progress commitments in priority order, skipping waiting, blocked, deferred and low-priority ones | "#1 in priority order among what you can act on now; overdue by 2 days; importance not rated; you own it; computed priority critical" |

Completed, deleted and rejected items never appear.

Every entry carries an id (8-character prefix in text, full id in JSON) and, where there is one, a source reference `path:line`. Every entry and every focus suggestion has a plain-language reason.

When a section is empty it says so: "Nothing is overdue.", "Nothing is waiting or blocked.", "Nothing is due in the next 7 days (apart from anything listed above).", "No deferral has reached its review date.", "Nothing is awaiting review.", and for focus, "No focus suggestion: nothing you can act on now is urgent, important or normal priority."

### Project context

After the sections, when there are any, the briefing lists approved **blocker** facts and then active **status** facts (see [FACTS.md](FACTS.md)), for example:

```text
Project context: approved blockers and status (2)
  1a2b3c4d  blocker: Waiting for ethics approval  [notes/status.md:6 · approved 2027-01-05]
  5e6f7a8b  status: pilot running in two teams  [notes/status.md:3 · approved 2027-01-05]
```

Each line gives the fact's text, `path:line` and approval date, plus "file changed since approval" when that applies. The raw excerpt is not shown (`kaguya fact show ID` shows it). Proposed facts are only counted, under "Awaiting your review". JSON: `facts` with `count`, `items`, `awaiting_review` and `empty`.

### Project state

A short **Project state** section gives, per project, at most three lines: the derived state with one reason, one next action with its reference, and blocker or conflict counts when there are any. It is derived from approved data when the briefing runs and is not stored. See [INTELLIGENCE.md](INTELLIGENCE.md).

### Suggestion versus fact

- Candidates are labelled "rule-detected suggestion, not an approved commitment".
- Closures are labelled "suggestion: the commitment stays open until you approve".
- Focus is headed "computed from stored priority; a suggestion, not a change".
- Importance is reported as "not rated" unless you set it; Kaguya never guesses it.
- An owner is shown only if one was recorded ("no owner recorded" or "unassigned" otherwise). Someone else's task is described as "your part may be to follow up".

### Options

| Option | Default | Notes |
| --- | --- | --- |
| `--horizon DAYS` | `$KAGUYA_BRIEF_HORIZON`, else **7** | 0 to 90. 0 means due today only. The flag wins over the environment variable; an invalid value in either is refused |
| `--focus N` | 3 | 1 to 10 |
| `--date YYYY-MM-DD` | today | Brief as of another date, for planning or reproducible output |
| `--all` | off | Text output shows at most 5 entries per section, then "... and N more" |
| `--json` | off | All entries, always (see below) |

### Order

The order is fully determined by the data and the date, so the same data gives the same briefing:

- **overdue and due soon:** due date, then priority rank, then id;
- **waiting:** priority rank, then id;
- **deferred:** review date, then id;
- **review:** closures (by creation time, then id), then candidates (by path, line, then id);
- **focus:** priority rank (see [COMMITMENTS.md](COMMITMENTS.md)).

### JSON

`--json` prints one object with sorted keys:

```json
{
  "schema_version": 1,
  "as_of": "2027-01-12",
  "horizon_days": 7,
  "focus_limit": 3,
  "secretary_mode": false,
  "read_only": true,
  "note": "Built from stored data only. Nothing was read from sources or written.",
  "sections": {
    "overdue":  {"count": 0, "items": [], "empty": "Nothing is overdue."},
    "waiting":  {"count": 1, "items": [{"id": "15f99b3b…", "short_id": "15f99b3b",
                 "kind": "commitment", "title": "send the slides to Priya",
                 "reason": "waiting on: Priya's reply", "source": "notes/plan.md:4",
                 "state": "open", "due": null, "owner": "you",
                 "next_action": "send the slides to Priya", "notes": [],
                 "commitment_id": null, "label": null}], "empty": null},
    "due_soon": {"…": "…"}, "deferred": {"…": "…"}, "review": {"…": "…"}
  },
  "other_deferred": {"not_yet_due": 0, "next_review": null, "no_review_date": 0},
  "files_awaiting_review": 0,
  "focus": {"count": 2, "items": ["…"], "empty": null}
}
```

`empty` holds the empty-state message when `count` is 0, and is `null` otherwise. There is no generation timestamp, so identical data gives identical JSON.

### Example (fixture data)

```text
Kaguya briefing for 2027-01-12  (stored data only; secretary mode off; no source was read and nothing was changed)

Overdue (0)
  Nothing is overdue.

Waiting or blocked (1)
  15f99b3b  send the slides to Priya  [notes/plan.md:4]
            waiting on: Priya's reply; owner you; next: send the slides to Priya

Due soon (next 7 days) (1)
  42fcd5f0  Book library room due 2027-01-14  [notes/plan.md:5]
            due in 2 days (2027-01-14), within your 7-day horizon; owner unassigned; next: Book library room due 2027-01-14

Deferred: review date reached (0)
  No deferral has reached its review date.

Awaiting your review (1)
  1c19bc14  candidate: Deadline: 20/01/2027  [notes/plan.md:6]
            proposed commitment found by a rule; rule deadline:deadline, due 2027-01-20, owner unassigned, needs a next action to approve  [rule-detected suggestion, not an approved commitment]

Suggested focus (computed from stored priority; a suggestion, not a change)
  1. 42fcd5f0  Book library room due 2027-01-14  [notes/plan.md:5]
     why: #1 in priority order among what you can act on now; due in 2 days; importance not rated; no owner recorded; computed priority critical
  2. 4d8dfbc7  email tutor  [notes/plan.md:3]
     why: #2 in priority order among what you can act on now; no due date; importance not rated; owned by Sam, so your part may be to follow up; you set its priority to critical (tutor needs it before Friday)

Act on one entry: kaguya item <id>
```

## `kaguya item ID`

Shows one commitment or review item by id (or a unique prefix of 4+ characters), lists the actions allowed in its current state with the equivalent command for each, and, in an interactive terminal, lets you choose one.

- **Commitments:** the full `commitment show` view (provenance, priority reasons, history). The allowed actions are those of the lifecycle table (start, pause, defer, resume, complete, reopen), plus edit, wait, depend, importance and override while it is live, plus delete. A deleted commitment has no actions.
- **Review items** (candidate, closure, file): the item's details and label. Open items allow approve and reject, and pending ones also defer. Closed items have no actions.
- **Resolving the id:** an approved commitment shares its id with the closed candidate item it came from; the commitment is shown.

Choosing an action (by number or name) asks for its inputs, then for confirmation:

| Action | Inputs | Confirmation |
| --- | --- | --- |
| delete | reason (optional) | type the commitment's 8-character id. Anything else is refused and audited as `commitment.refused` (exit 2), as with `commitment delete` |
| edit | new title, owner, due, next action (Enter keeps each), reason | type `y` |
| complete | note (required) | type `y` |
| defer | reason (required), review date (optional) | type `y` |
| reopen, importance, override | reason (required) and value | type `y` |
| start, pause, resume, wait, depend | value where needed, reason (optional) | type `y` |
| approve | for a candidate, the next action (required if it has none; Enter keeps the existing one) | type `y` |
| reject, defer (queue) | none | type `y` |

Declining (anything other than `y`) prints "Cancelled; nothing changed." and writes nothing. After confirmation, `item` sends the action, with the id shown at the prompt, to the automation dispatcher ([AUTOMATION.md](AUTOMATION.md)), whose executors call the same `CommitmentBook` and `ReviewQueue` methods as the individual commands. Every existing rule still applies (required reasons, allowed transitions, provenance protection, delete confirmation and the core's audit events), and the dispatcher adds permission tiers, a stale-target re-check, `action.*` audit events and an `actions.json` ledger row. If the item changed while the prompt was open, the action is refused as stale. When stdin is not a terminal, `item` only shows the item and its commands, and changes nothing.

`item` reads no source, so it works with secretary mode off.

## Limitations

- The briefing reflects stored data; it does not notice a file change until you run `index`, `extract` or `closures` with secretary mode on.
- The section limit (5) and focus bands (critical, high, normal) are fixed constants.
- There is no notification, schedule or daily run: the briefing appears only when you ask for it.
- Due-soon counts calendar days, not working days.
