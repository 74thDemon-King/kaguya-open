"""Proposed closures: detected through the queue, never applied automatically."""

import builtins
import io
import os
from contextlib import redirect_stderr
from unittest import mock

from kaguya import cli
from kaguya.audit import EventType
from kaguya.closures import LABEL, run_closures
from kaguya.errors import ReviewError, SecretaryModeOff, SourceNotApproved
from kaguya.indexer import run_index
from kaguya.models import CommitmentState as S, ItemKind, QueueStatus

from .test_commitments import CommitmentCase
from .test_extraction_run import PLAN


class ClosureCase(CommitmentCase):
    def change_plan(self, text, approve=True):
        """Edit notes/plan.md, re-index, and (by default) approve the new version."""
        self.write("notes/plan.md", text)
        run_index(self.policy, self.source.id, commit=True)
        if approve:
            self.approve_file("notes/plan.md")

    def closures(self, status=None):
        return [i for i in self.store.queue_items() if i.kind == ItemKind.CLOSURE
                and (status is None or i.status == status)]

    def kinds(self, report):
        return {i.data["commitment_id"]: i.data["closure_kind"] for i in report.proposals}

    def state(self, c):
        return self.book.get(c.id, include_deleted=True).state


class DetectionTest(ClosureCase):
    def test_unchanged_file_proposes_nothing(self):
        report = run_closures(self.policy, self.source.id)
        self.assertEqual(report.proposals, [])
        self.assertEqual(len(report.still_present), 3)
        self.assertIn("file unchanged", report.still_present[0][1])

    def test_checked_box(self):
        self.change_plan(PLAN.replace("- [ ] Draft", "- [x] Draft"))
        kinds = self.kinds(run_closures(self.policy, self.source.id))
        self.assertEqual(kinds, {self.draft.id: "checked"})

    def test_line_removed(self):
        self.change_plan(PLAN.replace("I will send the slides to Priya\n", ""))
        report = run_closures(self.policy, self.source.id)
        self.assertEqual(self.kinds(report), {self.slides.id: "line_removed"})
        item = report.proposals[0]
        self.assertIsNone(item.data["evidence_line"])
        self.assertEqual(item.data["original_text"], "I will send the slides to Priya")
        self.assertNotEqual(item.data["source_hash_before"], item.data["source_hash_now"])

    def test_candidate_changed(self):
        self.change_plan(PLAN.replace("TODO: email tutor", "Emailed: email tutor"))
        report = run_closures(self.policy, self.source.id)
        self.assertEqual(self.kinds(report), {self.email.id: "candidate_changed"})
        self.assertEqual(report.proposals[0].data["evidence_line"], 4)

    def test_moved_line_is_still_present(self):
        lines = PLAN.splitlines(keepends=True)
        moved = lines[:1] + ["\nNew intro paragraph.\n\n"] + lines[1:]
        self.change_plan("".join(moved))
        report = run_closures(self.policy, self.source.id)
        self.assertEqual(report.proposals, [])
        self.assertTrue(all("file changed" in where for _, where in report.still_present))

    def test_file_removed_is_proposed_without_reading(self):
        os.remove(self.fixture_root / "notes/plan.md")
        run_index(self.policy, self.source.id, commit=True)
        self.approve_file("notes/plan.md")
        opened = []
        real_open = builtins.open

        def spy(path, *a, **k):
            opened.append(str(path))
            return real_open(path, *a, **k)

        with mock.patch("builtins.open", spy):
            report = run_closures(self.policy, self.source.id)
        self.assertEqual(set(self.kinds(report).values()), {"file_removed"})
        self.assertEqual(len(report.proposals), 3)
        self.assertFalse([p for p in opened if p.startswith(str(self.fixture_root))])

    def test_unapproved_new_version_is_not_read(self):
        self.change_plan(PLAN.replace("- [ ] Draft", "- [x] Draft"), approve=False)
        report = run_closures(self.policy, self.source.id)
        self.assertEqual(report.proposals, [])
        self.assertEqual(report.files_read, [])
        self.assertTrue(report.skipped)
        self.assertEqual(set(report.skipped.values()),
                         {"changed since it was approved; re-index and approve the new version first"})

    def test_only_live_commitments_are_checked(self):
        self.book.complete(self.draft.id, "done")
        self.book.delete(self.email.id, confirmed=True)
        self.change_plan("# empty now\n")
        report = run_closures(self.policy, self.source.id)
        self.assertEqual(self.kinds(report), {self.slides.id: "line_removed"})


class NeverAutomaticTest(ClosureCase):
    def test_preview_writes_nothing_but_audit(self):
        self.change_plan(PLAN.replace("- [ ] Draft", "- [x] Draft"))
        queue_before = (self.data_dir / "review_queue.json").read_text()
        commitments_before = self.stored_raw()
        report = run_closures(self.policy, self.source.id)
        self.assertTrue(report.dry_run)
        self.assertEqual(len(report.proposals), 1)
        self.assertEqual((self.data_dir / "review_queue.json").read_text(), queue_before)
        self.assertEqual(self.stored_raw(), commitments_before)
        self.assertEqual(self.store.audit.read_all()[-1].event_type, EventType.CLOSURES_PREVIEW)

    def test_commit_queues_but_does_not_close(self):
        self.change_plan(PLAN.replace("- [ ] Draft", "- [x] Draft"))
        commitments_before = self.stored_raw()
        run_closures(self.policy, self.source.id, commit=True)
        self.assertEqual(self.stored_raw(), commitments_before)
        self.assertEqual(self.state(self.draft), S.OPEN)
        [item] = self.closures()
        self.assertEqual(item.status, QueueStatus.PENDING)
        self.assertEqual(item.data["label"], LABEL)
        self.assertIn("stays open until you approve", item.reason)
        self.assertEqual(self.store.audit.read_all()[-1].event_type, EventType.CLOSURES_RUN)

    def test_approving_the_closure_completes_the_commitment(self):
        self.change_plan(PLAN.replace("- [ ] Draft", "- [x] Draft"))
        run_closures(self.policy, self.source.id, commit=True)
        [item] = self.closures()
        c = self.queue.approve(item.id)
        self.assertEqual(c.state, S.COMPLETED)
        self.assertIn("closed by approved closure", c.completion_note)
        self.assertEqual(c.history[-1]["action"], "complete")
        self.assertEqual(self.closures()[0].status, QueueStatus.APPROVED)
        # provenance is preserved: the record still points at the original line
        self.assertEqual(c.source_text, "- [ ] Draft introduction due 2027-01-10")

    def test_rejecting_keeps_it_open_and_is_not_reproposed(self):
        self.change_plan(PLAN.replace("- [ ] Draft", "- [x] Draft"))
        run_closures(self.policy, self.source.id, commit=True)
        [item] = self.closures()
        self.queue.reject(item.id)
        self.assertEqual(self.state(self.draft), S.OPEN)
        report = run_closures(self.policy, self.source.id, commit=True)
        self.assertEqual(report.proposals, [])
        self.assertIn("already proposed for this file version (rejected)", report.duplicates[0][1])
        self.assertEqual(len(self.closures()), 1)

    def test_repeat_runs_do_not_duplicate(self):
        self.change_plan(PLAN.replace("- [ ] Draft", "- [x] Draft"))
        run_closures(self.policy, self.source.id, commit=True)
        run_closures(self.policy, self.source.id, commit=True)
        self.assertEqual(len(self.closures()), 1)

    def test_new_file_version_can_propose_again(self):
        self.change_plan(PLAN.replace("- [ ] Draft", "- [x] Draft"))
        run_closures(self.policy, self.source.id, commit=True)
        self.queue.reject(self.closures()[0].id)
        self.change_plan(PLAN.replace("- [ ] Draft", "- [x] Draft") + "More notes.\n")
        report = run_closures(self.policy, self.source.id, commit=True)
        self.assertEqual(self.kinds(report), {self.draft.id: "checked"})

    def test_closure_for_already_completed_commitment_is_refused(self):
        self.change_plan(PLAN.replace("- [ ] Draft", "- [x] Draft"))
        run_closures(self.policy, self.source.id, commit=True)
        self.book.complete(self.draft.id, "did it myself")
        [item] = self.closures()
        with self.assertRaisesRegex(ReviewError, "already completed"):
            self.queue.approve(item.id)
        self.assertEqual(self.book.get(self.draft.id).completion_note, "did it myself")

    def test_closure_rejects_a_next_action(self):
        self.change_plan(PLAN.replace("- [ ] Draft", "- [x] Draft"))
        run_closures(self.policy, self.source.id, commit=True)
        with self.assertRaises(ReviewError):
            self.queue.approve(self.closures()[0].id, next_action="x")
        self.assertEqual(self.state(self.draft), S.OPEN)

    def test_deleting_the_commitment_removes_its_closure_items(self):
        self.change_plan(PLAN.replace("- [ ] Draft", "- [x] Draft"))
        run_closures(self.policy, self.source.id, commit=True)
        self.book.delete(self.draft.id, confirmed=True)
        self.assertEqual(self.closures(), [])


class GateTest(ClosureCase):
    def test_secretary_mode_off_refuses_before_any_read(self):
        self.policy.set_secretary_mode(False)
        with mock.patch("kaguya.closures.read_approved") as reader:
            with self.assertRaises(SecretaryModeOff):
                run_closures(self.policy, self.source.id)
            reader.assert_not_called()
        last = self.store.audit.read_all()[-1]
        self.assertEqual(last.event_type, EventType.READ_REFUSED)
        self.assertIn("secretary mode off (closures)", str(last.details))

    def test_disabled_and_unknown_sources_are_refused(self):
        self.policy.set_enabled(self.source.id, False)
        with self.assertRaises(SourceNotApproved):
            run_closures(self.policy, self.source.id)
        with self.assertRaises(SourceNotApproved):
            run_closures(self.policy, "no-such-source")

    def test_withheld_new_version_is_not_used(self):
        from .helpers import FAKE_AWS_KEY
        self.write("notes/plan.md", PLAN.replace("- [ ] Draft", "- [x] Draft")
                   + f"key {FAKE_AWS_KEY}\n")
        run_index(self.policy, self.source.id, commit=True)
        report = run_closures(self.policy, self.source.id, commit=True)
        self.assertEqual(report.proposals, [])
        self.assertEqual(self.closures(), [])


class CliTest(ClosureCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stderr(err):
            code = cli.main(["--data-dir", str(self.data_dir), *argv], out=out)
        return code, out.getvalue(), err.getvalue()

    def test_closures_preview_commit_and_approve(self):
        self.change_plan(PLAN.replace("- [ ] Draft", "- [x] Draft"))
        code, out, _ = self.run_cli("closures", str(self.fixture_root))
        self.assertEqual(code, 0)
        self.assertIn("checked", out)
        self.assertEqual(self.closures(), [])
        code, out, _ = self.run_cli("closures", str(self.fixture_root), "--commit")
        self.assertEqual(code, 0)
        [item] = self.closures()
        code, out, _ = self.run_cli("queue", "list")
        self.assertIn("closure", out)
        code, out, _ = self.run_cli("queue", "approve", item.id[:8])
        self.assertEqual(code, 0)
        self.assertIn("is now completed", out)
        self.assertEqual(self.state(self.draft), S.COMPLETED)

    def test_closures_cli_refused_with_secretary_mode_off(self):
        self.policy.set_secretary_mode(False)
        code, _, err = self.run_cli("closures", str(self.fixture_root))
        self.assertNotEqual(code, 0)
        self.assertIn("ecretary", err)
