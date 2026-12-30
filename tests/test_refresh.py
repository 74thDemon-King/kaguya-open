"""Supervised refresh: staged previews, separate confirmations, no surprise writes."""

import builtins
import io
import os
import stat
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from kaguya import cli
from kaguya.audit import EventType
from kaguya.models import CommitmentState as S, ItemKind, QueueStatus

from .helpers import FixtureCase
from .test_extraction_run import PLAN

KAGUYA_ROOT = Path(__file__).resolve().parent.parent
NAME = "fixture_project"  # the folder name the owner types to confirm


class RefreshCase(FixtureCase):
    def setUp(self):
        super().setUp()
        self.write("notes/plan.md", PLAN)
        self.path = str(self.fixture_root)

    # --- helpers -----------------------------------------------------------------

    def cli(self, *argv, answers=(), tty=True):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdin.isatty", return_value=tty), \
                mock.patch("builtins.input", side_effect=list(answers)), redirect_stderr(err):
            code = cli.main(["--data-dir", str(self.data_dir), *argv], out=out)
        return code, out.getvalue(), err.getvalue()

    def refresh(self, *answers, extra=()):
        return self.cli("refresh", self.path, *extra, answers=answers)

    def ready(self):
        """Explicit setup the owner does once: create the data dir, secretary mode on."""
        self.assertEqual(self.cli("init")[0], 0)
        self.policy.set_secretary_mode(True)

    def files_state(self, skip=("audit.jsonl", ".lock")):
        if not self.data_dir.exists():
            return None
        return {p.name: p.read_bytes() for p in sorted(self.data_dir.iterdir())
                if p.name not in skip}

    def events(self, event_type=None):
        return [e.event_type for e in self.store.audit.read_all()
                if event_type is None or e.event_type == event_type]

    def items(self, kind, status=None):
        return [i for i in self.store.queue_items() if i.kind == kind
                and (status is None or i.status == status)]

    def walk_spy(self):
        return mock.patch("os.walk", side_effect=AssertionError("source was listed"))


class PreconditionTest(RefreshCase):
    def test_missing_data_dir_is_never_created(self):
        with self.walk_spy():
            code, _, err = self.refresh(NAME, "y")
        self.assertEqual(code, 2)
        self.assertIn("does not exist", err)
        self.assertIn("kaguya --data-dir", err)
        self.assertFalse(self.data_dir.exists())

    def test_non_interactive_refuses_before_anything(self):
        code, _, err = self.cli("refresh", self.path, tty=False)
        self.assertEqual(code, 2)
        self.assertIn("interactive", err)
        self.assertFalse(self.data_dir.exists())

    def test_secretary_mode_off_refuses_without_reading(self):
        self.assertEqual(self.cli("init")[0], 0)
        with self.walk_spy():
            code, _, err = self.refresh(NAME)
        self.assertEqual(code, 2)
        self.assertIn("kaguya mode on", err)
        self.assertEqual(self.events(EventType.READ_REFUSED), [EventType.READ_REFUSED])
        self.assertEqual(self.policy.sources(), [])

    def test_overlapping_and_disabled_sources_are_refused(self):
        self.ready()
        inner = self.fixture_root / "notes"
        self.policy.approve_source(str(inner))
        with self.walk_spy():
            code, _, err = self.refresh(NAME)
        self.assertEqual(code, 2)
        self.assertIn("contains approved source", err)
        code, _, err = self.cli("refresh", str(inner / "sub"), answers=["sub"])
        self.assertEqual(code, 2)
        self.assertIn("is inside approved source", err)
        source = self.policy.find(str(inner))
        self.policy.set_enabled(source.id, False)
        with mock.patch("builtins.input") as asked, mock.patch("sys.stdin.isatty", return_value=True), \
                redirect_stderr(io.StringIO()) as err:
            code = cli.main(["--data-dir", str(self.data_dir), "refresh", str(inner)],
                            out=io.StringIO())
        self.assertEqual(code, 2)
        self.assertIn("kaguya source enable", err.getvalue())  # refused in preflight
        asked.assert_not_called()  # before the owner is even asked to confirm

    def test_unsafe_folder_is_refused_after_confirmation_without_reading(self):
        self.ready()
        home = str(Path.home())
        with self.walk_spy():
            code, _, err = self.cli("refresh", home, answers=[os.path.basename(home)])
        self.assertEqual(code, 2)
        self.assertIn("Refusing to approve", err)
        self.assertEqual(self.policy.sources(), [])

    def test_init_is_explicit_owner_only_and_idempotent(self):
        code, out, _ = self.cli("init")
        self.assertEqual(code, 0)
        self.assertEqual(stat.S_IMODE(self.data_dir.stat().st_mode), 0o700)
        self.assertFalse(self.policy.secretary_mode)
        self.assertEqual(self.policy.sources(), [])
        self.assertEqual(self.events(), [EventType.SYSTEM_INITIALIZED])
        before = self.files_state(skip=())
        code, out, _ = self.cli("init")
        self.assertIn("already exists; nothing changed", out)
        self.assertEqual(self.files_state(skip=()), before)


class CancellationTest(RefreshCase):
    def setUp(self):
        super().setUp()
        self.ready()

    def test_stop_at_source_confirmation_reads_and_saves_nothing(self):
        for answer in ("", "wrong-name", "y"):
            with self.subTest(answer=answer):
                before = self.files_state(skip=())
                with self.walk_spy(), mock.patch("os.stat", wraps=os.stat) as st, \
                        mock.patch("os.path.isdir", wraps=os.path.isdir) as isdir:
                    code, out, _ = self.refresh(answer)
                touched = [c.args[0] for c in st.call_args_list + isdir.call_args_list
                           if str(c.args[0]).startswith(str(self.fixture_root))]
                self.assertEqual(touched, [])
                self.assertEqual(code, 0)
                self.assertIn("Stopped at: source confirmation (nothing in the folder was read)",
                              out)
                self.assertIn("Nothing was saved.", out)
                self.assertEqual(self.files_state(skip=()), before)

    def test_stop_at_index_commit(self):
        code, out, _ = self.refresh(NAME, "")
        self.assertEqual(code, 0)
        self.assertIn("Stopped at: index commit", out)
        self.assertIn("Saved so far: approved source", out)
        self.assertIsNone(self.store.snapshot(self.policy.find(self.path).id))
        self.assertEqual(self.store.queue_items(), [])
        self.assertIn(EventType.INDEX_PREVIEW, self.events())
        self.assertNotIn(EventType.INDEX_RUN, self.events())

    def test_stop_at_file_approval(self):
        code, out, _ = self.refresh(NAME, "y", "n")
        self.assertIn("Stopped at: file approval", out)
        self.assertTrue(self.items(ItemKind.FILE, QueueStatus.PENDING))
        self.assertEqual(self.store.context_records(), [])

    def test_stop_at_candidate_queueing(self):
        code, out, _ = self.refresh(NAME, "y", "y", "")
        self.assertIn("Stopped at: candidate queueing", out)
        self.assertEqual(self.items(ItemKind.CANDIDATE), [])
        self.assertIn(EventType.EXTRACT_PREVIEW, self.events())
        self.assertNotIn(EventType.EXTRACT_RUN, self.events())

    def test_stop_at_closure_queueing(self):
        self.refresh(NAME, "y", "y", "y")
        draft = next(i for i in self.items(ItemKind.CANDIDATE) if "Draft" in i.data["title"])
        self.queue.approve(draft.id)
        self.write("notes/plan.md", PLAN.replace("- [ ] Draft", "- [x] Draft"))
        code, out, _ = self.refresh(NAME, "y", "y", "")
        self.assertIn("Stopped at: closure queueing", out)
        self.assertEqual(self.items(ItemKind.CLOSURE), [])
        self.assertNotIn(EventType.CLOSURES_RUN, self.events())

    def test_skip_saves_nothing_but_continues(self):
        code, out, _ = self.refresh(NAME, "s")
        self.assertEqual(code, 0)
        self.assertIn("Skipped; nothing saved for this step.", out)
        self.assertIn("Refresh finished. Saved: approved source", out)
        self.assertEqual(self.store.queue_items(), [])


class PreviewWritesNothingTest(RefreshCase):
    def setUp(self):
        super().setUp()
        self.ready()
        self.policy.approve_source(self.path, ["private"])

    def test_previews_only_append_their_audit_entries(self):
        before = self.files_state()
        audit_before = self.events()
        code, out, _ = self.refresh(NAME, "s")  # preview index, skip, preview the rest
        self.assertEqual(code, 0)
        self.assertEqual(self.files_state(), before)
        new_events = self.events()[len(audit_before):]
        self.assertEqual(set(new_events), {EventType.INDEX_PREVIEW, EventType.EXTRACT_PREVIEW,
                                           EventType.FACT_PREVIEW})
        self.assertIn("Nothing was saved.", out)
        self.store.audit.verify()

    def test_preview_shows_counts_sizes_statuses_exclusions_and_withheld(self):
        code, out, _ = self.refresh(NAME, "")
        self.assertIn("Index preview (dry run: nothing queued, no snapshot saved)", out)
        self.assertRegex(out, r"files to index: 5 \(\d+ B\); excluded: \d+; withheld: 1")
        self.assertIn("status: approved 0, changed 0, pending 0, rejected 0, new 5", out)
        self.assertIn("new       notes/plan.md", out)
        for path, reason in ((".env", "locked:"), ("node_modules/", "default:node_modules"),
                             ("private/", "source:private"), (".git/", "locked:.git"),
                             ("config/", None)):
            if reason:
                self.assertRegex(out, rf"\n    {path.replace('.', '[.]')}  \[{reason}")
        self.assertIn("notes/leaked.md  [likely secret: aws-access-key-id]", out)
        self.assertIn("withheld files: 1 (not indexed; check them by hand: notes/leaked.md)", out)
        self.assertNotIn("AKIA", out)


class WorkflowTest(RefreshCase):
    def setUp(self):
        super().setUp()
        self.ready()

    def test_complete_supervised_workflow(self):
        code, out, _ = self.refresh(NAME, "y", "y", "y")
        self.assertEqual(code, 0)
        source = self.policy.find(self.path)
        self.assertEqual(source.exclusions, [])
        # index committed, files approved as memory (metadata only)
        self.assertIsNotNone(self.store.snapshot(source.id))
        self.assertEqual({r.path for r in self.store.context_records()},
                         {"README.md", "notes/plan.md", "src/app.py", "src/tokenizer.py",
                          "notes/secret-santa.md", "private/diary.md"})  # no --exclude given
        # candidates queued, shown with path, line, exact text, rule, confidence
        self.assertIn("notes/plan.md:2  rule checkbox  confidence 0.9", out)
        self.assertIn("text: - [ ] Draft introduction due 2027-01-10", out)
        self.assertIn("next action: (none; you must supply one)", out)  # bare deadline
        self.assertEqual(len(self.items(ItemKind.CANDIDATE, QueueStatus.PENDING)), 4)
        self.assertEqual(self.store.commitments(), [])  # suggestions, never commitments
        self.assertIn("No open commitments come from this source", out)
        self.assertIn("Refresh finished. Saved: approved source", out)
        self.assertIn("next decision: review queued items", out)
        for line in ("source scope", "excluded files", "withheld files", "candidates",
                     "possible closures", "next decision"):
            self.assertIn(f"  - {line}: ", out)
        self.store.audit.verify()

    def test_new_source_takes_exclusions_existing_source_refuses_them(self):
        self.refresh(NAME, "", extra=("--exclude", "private"))
        self.assertEqual(self.policy.find(self.path).exclusions, ["private"])
        code, _, err = self.refresh(NAME, extra=("--exclude", "src"))
        self.assertEqual(code, 2)
        self.assertIn("kaguya source exclude", err)

    def test_second_run_shows_statuses_and_up_to_date_index(self):
        self.refresh(NAME, "y", "y", "y")
        self.write("README.md", "changed readme\n")
        code, out, _ = self.refresh(NAME, "s")
        self.assertIn("status: approved 5, changed 1, pending 0, rejected 0, new 0", out)
        self.assertIn("changed   README.md", out)
        self.refresh(NAME, "y", "s")
        _, out, _ = self.refresh(NAME, "")
        self.assertIn("pending   README.md", out)

    def test_extraction_reads_only_approved_unchanged_markdown(self):
        self.write("notes/other.md", "TODO: unapproved task\n")
        self.refresh(NAME, "y", "y", "s")
        self.write("notes/plan.md", PLAN + "TODO: added after approval\n")
        self.write("notes/third.md", "TODO: brand new\n")
        opened = []
        real_open = builtins.open

        def spy(path, *a, **k):
            opened.append(str(path))
            return real_open(path, *a, **k)

        with mock.patch("kaguya.extraction.open", spy, create=True):
            code, out, _ = self.refresh(NAME, "s", "s")  # skip index commit and approval
        read = sorted(p for p in opened if p.startswith(str(self.fixture_root)))
        allowed = sorted(str(self.fixture_root / p) for p in
                         ("README.md", "notes/other.md", "notes/secret-santa.md",
                          "private/diary.md"))
        # the extraction stage and the fact stage each read exactly the same files
        self.assertEqual(read, sorted(allowed * 2))
        self.assertIn("notes/plan.md  [changed since it was approved", out)
        self.assertNotIn("added after approval", out)
        self.assertNotIn("brand new", out)
        self.assertNotIn("notes/leaked.md:", out)

    def test_withheld_file_never_extracted_even_if_markdown(self):
        self.write("notes/leaked.md", "TODO: rotate keys\n" + (self.fixture_root / "notes/leaked.md")
                   .read_text())
        code, out, _ = self.refresh(NAME, "y", "y", "y")
        self.assertNotIn("rotate keys", out)
        self.assertIn("notes/leaked.md  [withheld by the safety scanner at index time]", out)
        self.assertFalse([i for i in self.store.queue_items() if i.path == "notes/leaked.md"])

    def test_closure_suggestions_remain_proposals(self):
        self.refresh(NAME, "y", "y", "y")
        draft = next(i for i in self.items(ItemKind.CANDIDATE) if "Draft" in i.data["title"])
        self.queue.approve(draft.id)
        self.write("notes/plan.md", PLAN.replace("- [ ] Draft", "- [x] Draft"))
        commitments_before = (self.data_dir / "commitments.json").read_bytes()
        code, out, _ = self.refresh(NAME, "y", "y", "y")
        self.assertEqual(code, 0)
        self.assertIn("checked: Draft introduction due 2027-01-10", out)
        [closure] = self.items(ItemKind.CLOSURE)
        self.assertEqual(closure.status, QueueStatus.PENDING)
        self.assertEqual((self.data_dir / "commitments.json").read_bytes(), commitments_before)
        self.assertEqual(self.store.commitments()[0].state, S.OPEN)

    def test_unchanged_commitment_source_is_still_present(self):
        self.refresh(NAME, "y", "y", "y")
        draft = next(i for i in self.items(ItemKind.CANDIDATE) if "Draft" in i.data["title"])
        self.queue.approve(draft.id)
        code, out, _ = self.refresh(NAME)  # nothing to commit or approve; no new candidates
        self.assertEqual(code, 0)
        self.assertIn("The index is up to date", out)
        self.assertIn("still present: 1; possible closures: 0", out)


class NoHardCodedPathTest(RefreshCase):
    def test_real_source_path_is_not_in_code_or_defaults(self):
        for path in sorted((KAGUYA_ROOT / "kaguya").glob("*.py")):
            text = path.read_text()
            for forbidden in ("/Users/", "/home/", "Documents/", "Desktop/"):
                self.assertNotIn(forbidden, text, f"{forbidden!r} in {path.name}")

    def test_refresh_requires_an_explicit_path(self):
        with self.assertRaises(SystemExit) as caught, redirect_stderr(io.StringIO()):
            cli.main(["--data-dir", str(self.data_dir), "refresh"], out=io.StringIO())
        self.assertEqual(caught.exception.code, 2)
        parser = cli.build_parser()
        refresh = parser._subparsers._group_actions[0].choices["refresh"]
        positional = [a for a in refresh._actions if a.dest == "path"][0]
        self.assertIsNone(positional.default)
        self.assertTrue(positional.required)


class ChangedFileGateTest(RefreshCase):
    """Extraction never uses a changed file; a different size means it is not even opened."""

    def setUp(self):
        super().setUp()
        self.ready()
        self.refresh(NAME, "y", "y", "s")

    def extraction_opens(self):
        from kaguya.extraction import run_extraction
        opened = []
        real_open = builtins.open

        def spy(path, *a, **k):
            opened.append(str(path))
            return real_open(path, *a, **k)

        with mock.patch("kaguya.extraction.open", spy, create=True):
            report = run_extraction(self.policy, self.policy.find(self.path).id)
        return report, [p for p in opened if p.endswith("notes/plan.md")]

    def test_different_size_is_skipped_without_opening(self):
        self.write("notes/plan.md", PLAN + "TODO: more\n")
        report, opened = self.extraction_opens()
        self.assertEqual(opened, [])
        self.assertIn("changed since it was approved", report.skipped["notes/plan.md"])

    def test_same_size_change_is_hashed_then_discarded(self):
        self.write("notes/plan.md", PLAN.replace("Priya", "Mira!"))
        report, opened = self.extraction_opens()
        self.assertEqual(len(opened), 1)  # opened only to compute the hash
        self.assertIn("changed since it was approved", report.skipped["notes/plan.md"])
        self.assertNotIn("notes/plan.md", [f.path for f in report.read])
