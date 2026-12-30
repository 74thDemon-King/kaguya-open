# Supervised refresh of one source

`kaguya refresh PATH` walks one source folder through index, file approval, rule extraction and closure checks. Each stage is previewed first, and each save needs its own confirmation. It adds no new way to read or save: every stage calls the existing `run_index`, `ReviewQueue.approve`, `run_extraction` and `run_closures`, so secretary mode, permissions, exclusions, the secrets scanner, provenance, locking and audit rules apply unchanged.


The same stages also run from the desktop's Sources view, one at a time: Preview calls `refresh.preview_stage` (the core's dry run; only its read audit entry is written), and Confirm sends the prepared action id to the dispatcher, whose `refresh.*` executor calls `refresh.commit_stage`. That repeats the dry run and refuses ("the source no longer gives the … result you previewed; preview it again") when the result differs from what was previewed, and refuses a stage with nothing to save. Secretary Mode, the source's permissions and the tiers are checked again at confirmation. See [COMMAND_CENTER.md](COMMAND_CENTER.md#a-refresh-one-stage-at-a-time).
## Before the first run

```sh
python3 -m kaguya init        # only if the data directory does not exist yet
python3 -m kaguya mode on     # source reads need secretary mode
python3 -m kaguya refresh "/path/to/one/folder"
python3 -m kaguya mode off    # when you are done
```

- **No data directory is created by `refresh`.** If it is missing, `refresh` stops and tells you to run `kaguya init`, which creates it owner-only (0700) with secretary mode off and no sources.
- **Secretary mode is not switched on for you.** If it is off, `refresh` refuses (and audits the refusal) before anything else.
- **The path has no default** and must be typed explicitly. It must not be inside, or contain, another approved source.
- **`refresh` is interactive.** Without a terminal it refuses before reading anything; use `index`, `extract` and `closures` for scripted dry runs.

## Stages

At every prompt: `y` saves and continues, `s` skips the save and continues, and anything else (including Enter) stops. After a stop or at the end, `refresh` prints what was saved so far, or "Nothing was saved."

| Stage | What happens | What is read | What is saved |
| --- | --- | --- | --- |
| 0. Source scope | Shows the exact folder, whether it is approved (with its exclusions), what will and will not be read, and the data directory. You type the folder's name to confirm. | Nothing. Not even `stat` on the folder until you confirm | If the folder was not yet approved, confirming approves exactly this folder (`--exclude` patterns apply only here) |
| 1. Index preview | Hashes and scans each non-excluded file. Lists files with size and status, excluded files and folders with their tier and pattern, withheld files with the scanner rule, the total size, and changes since the last committed index | Every non-excluded file, locally, to hash and scan it; contents discarded | Only `index.preview` in the audit log |
| 2a. Index commit | "Commit the index?" | The folder again (a fresh scan at commit time; a note is shown if it differs from the preview) | Queue items for added, modified and removed files; the snapshot (paths, sizes, times, hashes) |
| 2b. File approval | Lists this source's pending file items; "Approve these N file item(s)?" | Nothing | Approved context records (metadata only). Approved Markdown becomes eligible for extraction |
| 3. Extraction preview | For each new candidate: path, line, exact text, rule, confidence, proposed title, due date, owner and next action. Skipped files with reasons | Approved, unchanged, scanner-clean Markdown only | Only `extract.preview`; then "Queue these N candidate(s)?" queues them as pending suggestions, never commitments |
| 4. Fact preview | For each new fact proposal: path, line, category, rule, confidence and the exact line. Lines not proposed again (pending, approved, retired, deleted, or rejected for this file version) with the reason. Skipped files with reasons. With no new proposal there is no prompt | The same approved, unchanged, scanner-clean Markdown as stage 3 (the same read gate) | Only `fact.preview`; then "Queue these N fact proposal(s) for review?" queues them as pending `fact` items. A fact is stored only when you approve its item |
| 5. Closure preview | Only when open commitments come from this source: possible closures with the evidence line | The approved version of those commitments' files | Only `closures.preview`; then "Queue these N closure suggestion(s)?" queues them; nothing is completed |

File statuses in the preview:

| Status | Meaning |
| --- | --- |
| approved | approved as memory at exactly this version (same hash) |
| changed | an earlier version was approved; this version is not |
| pending | this version is waiting in the review queue |
| rejected | this version was rejected |
| new | never queued or approved |

After each stage a checklist is printed:

```text
Checklist
  - source scope: /path/to/folder (source 1e3cbfbe, confirmed)
  - excluded files: 13 (not read)
  - withheld files: 1 (not indexed; check them by hand: notes/leaked.md)
  - candidates: 4 new rule-detected suggestion(s) from 3 file(s); 4 queued for review
  - fact proposals: 2 new rule-detected fact(s) from 3 file(s); 2 queued for review
  - possible closures: none (no open commitments from this source)
  - next decision: review queued items with kaguya queue list or kaguya item ID, then read kaguya brief
```

## What "preview saves nothing" means

A preview writes no queue item, snapshot, memory record, commitment or configuration. It does append its usual audit event (`index.preview`, `extract.preview`, `fact.preview`, `closures.preview`), because every source read is audited. Tests check that every other data file is byte-identical after a run in which every save is skipped.

## Reading only approved, unchanged files

Extraction (stage 3), fact detection (stage 4) and closure checks (stage 5) use only the latest approved version of each Markdown file:

- **Size differs from the approved version:** the file is skipped without being opened.
- **Same size:** the file is opened and hashed. If the hash differs, the bytes are discarded without decoding or extracting anything, and the file is skipped as "changed since it was approved".
- Unapproved, pending, rejected, deferred and withheld files are never opened by extraction.

To use a changed file, commit the index (2a) and approve its new version (2b) in the same or a later refresh.

## Limitations

- Bulk file approval (2b) approves every pending file item of the source at once; to decide them one by one, skip it and use `kaguya item ID`.
- On a cloud-synced folder (for example iCloud Drive "Desktop & Documents"), reading a file that is stored only in the cloud makes macOS download it. Kaguya itself sends nothing anywhere.
- Files over 5 MiB (large PDFs, images, recordings) are withheld as "too large to scan".
- The file list is capped at 200 lines per section.
