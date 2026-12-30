# Initiative and secretary behaviour

Kaguya can now take a small, considerate initiative. It looks over the approved data it already has and suggests what deserves your attention. It does this only when you ask: through `kaguya secretary brief`, `kaguya secretary preview`, or Ask. It never runs in the background, sends nothing, shows no system notifications and executes nothing.

## 1. Where initiatives come from

`initiative.evaluate(policy, now)` reads stored data only, through the context layer (docs/INTELLIGENCE.md). Its evidence is therefore limited to approved facts and approved commitments from approved, enabled sources. It never uses evidence that is pending, rejected, deleted, unapproved, or from a revoked or disabled source. It opens no source file, takes no lock and writes nothing, so it observes nothing whether Secretary Mode is on or off (paused).

| Type | Fires when | Urgency |
| --- | --- | --- |
| `overdue` | an open or in-progress commitment is past its due date | urgent |
| `approaching` | an active commitment is due within 3 days | urgent if its priority is critical, high if due within a day, otherwise normal |
| `priority_change` | an active commitment ranks critical or high now but ranked lower at the start of the window, and the rise is not explained by a near due date | urgent (critical) or high |
| `follow_up` | waiting work that is due within 3 days or overdue, or that has waited 7 days or more; one per person or thing waited on | high if any of it is overdue, otherwise normal |
| `deferred_review` | a deferred commitment's review date has arrived | normal |
| `blocked_project` | a project's derived state is blocked | high if blocked work is overdue, otherwise normal |
| `stale_status` | a project's current status is conflicting or stale | normal (conflict) or low (stale) |
| `no_next_action` | a project has open work but no safe next action (docs/PLANNING.md) | normal |
| `inactive_project` | a project has open work and no approved activity for 14 days | low |
| `source_changed` | approved file changes in a source since the last delivery | low |
| `newly_approved` | facts or commitments approved since the last delivery | low |

"The window" runs from the last delivery, or the last 7 days if there has been none, and never reaches back more than 14 days.

Every initiative has these fields:
- `id`: a hash of its type and subject;
- `type` and `subject` (a commitment, project, source or person);
- `message` and `reason` (the first of its `reasons`);
- `evidence`: references in the form `[path:line · approved DATE · kind ID]`;
- `urgency` and `confidence`. Confidence is fixed per rule and capped by the project state's confidence; it is not a probability;
- `next_action` and the existing `command` that would carry it out;
- `requires_confirmation: true`;
- `timestamp`: when the triggering evidence happened;
- lifecycle `state`.

## 2. Rules

- **One reminder per subject.** Reminders about the same commitment, project, source or person merge into one. The most urgent type leads and the others are cited as "also: …". A due-date reminder about work that waits on someone is folded into the follow-up for that person, because following up is the step that can move it.
- **Urgency first.** Initiatives are ordered by urgency, then confidence, then the newest evidence. Urgent work always outranks older low-priority reminders.
- **Weak items are held back.** An initiative with confidence below 0.6 and low urgency is never surfaced. The preview lists it with that reason.
- **No repeats while the evidence is unchanged.** The evidence key is a hash of the initiative's urgency and the exact versions of its evidence: file hash, last change and state. While the key stays the same:
  - an initiative you acknowledged or dismissed is not shown again;
  - a snoozed one waits until its review time;
  - a shown one is repeated only as a reminder, once the reminder interval has passed.

  When the evidence changes, the initiative comes back, marked "evidence changed since you saw it".
- **Every initiative says why it appeared:** its reasons, its evidence and its trigger.

## 3. Lifecycle

| State | How it is reached |
| --- | --- |
| proposed | derived, with no record yet, or its evidence changed since the record |
| shown | `kaguya secretary brief` delivered it (only when delivery is on) |
| acknowledged | `kaguya secretary ack ID` |
| snoozed | `kaguya secretary snooze ID --reason TEXT` (for the default snooze length) or `--until YYYY-MM-DD[THH:MM]`. Needs at least one |
| dismissed | `kaguya secretary dismiss ID --reason TEXT`. The reason is required |
| resolved | at delivery, a recorded initiative whose evidence no longer applies, such as the commitment being completed |

Records are kept in `initiatives.json`: the id, type, subject kind and id, evidence key, state, your reason, the snooze time and the transition history. Titles, messages and source text are never stored there.

Each transition is audited as `initiative.changed`, with the details `id`, `type`, `subject_kind`, `subject_id`, `from_state`, `to_state`, `reason` and `until`. A refused transition is audited as `initiative.refused`, and each delivery as `secretary.delivered` (the ids only).

Acknowledging, snoozing and dismissing change only the initiative's own record. The commitment, fact, project or source it is about is never touched.

## 4. Delivery settings

Delivery means only that `kaguya secretary brief` records what it showed, so it is not repeated. Nothing is sent and nothing pops up. macOS notifications are not integrated.

| Setting | Default | Meaning |
| --- | --- | --- |
| `delivery` | `off` | Off: the brief is a read-only view and records nothing (reminders may repeat) |
| `quiet_hours` | `22:00-07:00` | During quiet hours only urgent initiatives are delivered; the others are held until the quiet hours end. `off` disables quiet hours |
| `minimum_urgency` | `low` | Initiatives below it are held back |
| `reminder_interval_hours` | `24` | A shown, unchanged initiative is repeated only after this long |
| `snooze_hours` | `24` | The snooze length when you give a reason but no time |

`kaguya secretary settings` shows the settings. `kaguya secretary set NAME VALUE` changes one. It asks for confirmation in a terminal, or needs `--yes`, and it refuses invalid values. Every change and every refusal is audited (`settings.changed` with from and to, or `settings.refused`).

Nothing is ever written to a data directory that does not exist: `kaguya init` creates it.

**Delivery happens only when all of these hold:**
- delivery is on;
- Secretary Mode is on;
- the brief is for today;
- the data directory exists.

In every other case the brief is a view only.

## 5. The secretary brief and the preview

`kaguya secretary brief [--date D] [--json]` stays short: at most three entries per section. The sections come in this order:
1. Recommended focus
2. Urgent
3. Approaching
4. Meaningful changes
5. Blockers and conflicts
6. Follow-ups and reviews due
7. Awaiting your review (counts only)
8. One next step

The focus and the next step go through the planner (docs/PLANNING.md), so blocked work is never the focus: the ready step that unblocks it is. The brief ends with what it did not repeat and why, and with the delivery result.

`kaguya secretary preview [--json]` lists, with the reason for each:
- every initiative that would be surfaced;
- which ones delivery would record;
- the ones shown earlier;
- the ones held back;
- the ones acknowledged, snoozed or dismissed;
- the records that would be resolved.

It never delivers, records or writes anything, not even an audit event.

## 6. Ask

"I'm back", "what did I miss?", "what needs my attention?" and "what should I focus on now?" are answered from the same evaluation, read-only: they record nothing, not even "shown".
- **"I'm back" and "what did I miss?"** give the meaningful changes since the last delivery and what needs attention.
- **"What needs my attention?"** lists the surfaced initiatives in order.
- **"What should I focus on now?"** gives the brief's recommended focus.

Each answer names the periods when Secretary Mode was off, taken from the audit log, and states: "Nothing was observed while Secretary Mode was off: Kaguya reads a folder only when you run an index or refresh with Secretary Mode on." "What should I focus on today?" keeps its own answer, from the ranked commitments.

## Boundaries

Unchanged: Secretary Mode, explicit source permissions, review before persistence, audit logging, and the handling of revoked and disabled sources. Initiatives use no network access, no model, no background process, no timer and no notification, and nothing is executed autonomously. Every suggested action names an existing confirmed command. The desktop answers the four questions too, typed or spoken, because it calls the same core. It also lists initiatives in Views → Initiatives.
