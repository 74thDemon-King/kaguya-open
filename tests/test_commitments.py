"""Commitment lifecycle: transitions, edits, audit history, deletion, no overwrite."""

import builtins
import io
from contextlib import redirect_stderr
from unittest import mock

from kaguya import cli
from kaguya.audit import EventType
from kaguya.commitments import TRANSITIONS, CommitmentBook, LifecycleError
from kaguya.errors import ConfirmationRequired, KaguyaError, RecordNotFound
from kaguya.extraction import run_extraction
from kaguya.models import Commitment, CommitmentState as S, ItemKind, QueueStatus

from .test_extraction_run import ExtractionCase

PROVENANCE = ("source_id", "source_path", "source_root", "source_hash", "line",
              "source_text", "rule", "fingerprint", "review_item_id", "origin")


class CommitmentCase(ExtractionCase):
    """Fixture with three approved, rule-detected commitments from notes/plan.md."""

    def setUp(self):
        super().setUp()
        run_extraction(self.policy, self.source.id, commit=True)
        self.book = CommitmentBook(self.policy)
        self.draft = self.approve_candidate("Draft introduction")
        self.email = self.approve_candidate("email tutor")
        self.slides = self.approve_candidate("send the slides to Priya")

    def approve_candidate(self, title_part, next_action=None):
        item = next(i for i in self.candidates() if title_part in i.data["title"])
        return self.queue.approve(item.id, next_action=next_action)

    def events(self, event_type=None):
        entries = self.store.audit.read_all()
        return [e for e in entries if event_type is None or e.event_type == event_type]

    def reload(self, c):
        return self.book.get(c.id, include_deleted=True)

    def stored_raw(self):
        return (self.data_dir / "commitments.json").read_text()


class TransitionTest(CommitmentCase):
    def test_approval_is_the_proposed_to_open_transition(self):
        c = self.reload(self.draft)
        self.assertEqual(c.state, S.OPEN)
        self.assertEqual(c.history[0]["action"], "approved")
        self.assertEqual(c.history[0]["changes"], {"state": ["proposed", "open"]})

    def test_every_allowed_transition(self):
        c = self.draft.id
        steps = [("start", S.IN_PROGRESS), ("pause", S.OPEN), ("start", S.IN_PROGRESS),
                 ("defer", S.DEFERRED), ("resume", S.OPEN), ("defer", S.DEFERRED),
                 ("complete", S.COMPLETED), ("reopen", S.OPEN), ("complete", S.COMPLETED)]
        for action, expected in steps:
            with self.subTest(action=action):
                self.book.transition(c, action, reason="because")
                self.assertEqual(self.book.get(c).state, expected)
        # complete from in_progress too
        self.book.reopen(c, "not done after all")
        self.book.start(c)
        self.book.complete(c, "done")
        self.assertEqual(self.book.get(c).state, S.COMPLETED)

    def test_every_disallowed_transition_is_refused_and_audited(self):
        states = [S.OPEN, S.IN_PROGRESS, S.DEFERRED, S.COMPLETED]
        setups = {
            S.OPEN: [],
            S.IN_PROGRESS: [("start", "")],
            S.DEFERRED: [("defer", "later")],
            S.COMPLETED: [("complete", "finished")],
        }
        for state in states:
            for action, table in TRANSITIONS.items():
                if state in table:
                    continue
                with self.subTest(state=state, action=action):
                    c = self.approve_fresh()
                    for a, r in setups[state]:
                        self.book.transition(c.id, a, reason=r)
                    before = self.book.get(c.id).to_dict()
                    with self.assertRaises(LifecycleError):
                        self.book.transition(c.id, action, reason="x")
                    self.assertEqual(self.book.get(c.id).to_dict(), before)
        refused = self.events(EventType.COMMITMENT_REFUSED)
        self.assertTrue(refused)
        self.assertTrue(all(e.outcome == "refused" for e in refused))

    def approve_fresh(self):
        c = Commitment(title="extra", next_action="do", source_id=self.source.id)
        c.approve()
        self.store.save_commitment(c)
        return c

    def test_complete_requires_a_note_from_every_path(self):
        before = self.book.get(self.draft.id).to_dict()
        for note in ("", "   "):
            with self.assertRaisesRegex(LifecycleError, "complete requires a reason"):
                self.book.complete(self.draft.id, note)
        self.assertEqual(self.book.get(self.draft.id).to_dict(), before)
        refused = self.events(EventType.COMMITMENT_REFUSED)
        self.assertEqual(refused[-1].details.get("action"), "complete")
        c = self.book.complete(self.draft.id, "sent it")
        self.assertEqual(c.completion_note, "sent it")

    def test_defer_and_reopen_require_a_reason(self):
        with self.assertRaisesRegex(LifecycleError, "defer requires a reason"):
            self.book.defer(self.draft.id, "  ")
        self.book.complete(self.draft.id, "done")
        with self.assertRaisesRegex(LifecycleError, "reopen requires a reason"):
            self.book.reopen(self.draft.id, "")

    def test_defer_records_reason_and_until_and_resume_clears_them(self):
        c = self.book.defer(self.draft.id, "after exams", until="2027-02-01")
        self.assertEqual((c.deferred_reason, c.defer_until), ("after exams", "2027-02-01"))
        with self.assertRaises(LifecycleError):
            self.book.defer(self.email.id, "x", until="next week")  # dates are never guessed
        c = self.book.resume(self.draft.id)
        self.assertEqual((c.deferred_reason, c.defer_until), (None, None))
        self.assertEqual(c.history[-2]["changes"]["deferred_reason"], [None, "after exams"])

    def test_complete_records_note_and_reopen_keeps_it_in_history(self):
        c = self.book.complete(self.draft.id, "sent to tutor")
        self.assertEqual(c.completion_note, "sent to tutor")
        self.assertIsNotNone(c.completed_at)
        c = self.book.reopen(self.draft.id, "tutor wants changes")
        self.assertIsNone(c.completed_at)
        self.assertEqual(c.history[-1]["changes"]["completion_note"], ["sent to tutor", None])


class EditTest(CommitmentCase):
    def test_edit_keeps_prior_values_in_history(self):
        c = self.book.edit(self.draft.id, reason="clearer", title="Draft the introduction",
                           due="2027-01-12", owner="me", next_action="Write 200 words")
        self.assertEqual((c.title, c.due, c.owner, c.next_action),
                         ("Draft the introduction", "2027-01-12", "self", "Write 200 words"))
        last = c.history[-1]
        self.assertEqual(last["action"], "edit")
        self.assertEqual(last["reason"], "clearer")
        self.assertEqual(last["changes"]["title"], ["Draft introduction due 2027-01-10", "Draft the introduction"])
        self.assertEqual(last["changes"]["due"], ["2027-01-10", "2027-01-12"])
        self.assertEqual(last["changes"]["owner"], [None, "self"])

    def test_owner_can_be_cleared_and_due_removed(self):
        c = self.book.edit(self.email.id, owner="none", due="none")
        self.assertIsNone(c.owner)
        self.assertEqual(c.history[-1]["changes"]["owner"], ["Sam", None])

    def test_invalid_edits_are_refused(self):
        bad = [dict(title="  "), dict(next_action=""), dict(due="tomorrow"),
               dict(title="Draft introduction due 2027-01-10")]  # no-op
        for fields in bad:
            with self.subTest(fields=fields):
                before = self.reload(self.draft).to_dict()
                with self.assertRaises(LifecycleError):
                    self.book.edit(self.draft.id, **fields)
                self.assertEqual(self.reload(self.draft).to_dict(), before)

    def test_provenance_is_not_editable(self):
        before = self.reload(self.draft).to_dict()
        for name in PROVENANCE + ("state", "history", "id"):
            with self.subTest(field=name):
                with self.assertRaisesRegex(LifecycleError, "not editable"):
                    self.book.edit(self.draft.id, **{name: "forged"})
        self.assertEqual(self.reload(self.draft).to_dict(), before)

    def test_edits_preserve_provenance(self):
        before = self.reload(self.draft)
        self.book.edit(self.draft.id, title="New title")
        self.book.start(self.draft.id)
        self.book.set_importance(self.draft.id, "high", "thesis chapter")
        after = self.reload(self.draft)
        for name in PROVENANCE:
            self.assertEqual(getattr(after, name), getattr(before, name), name)

    def test_completed_commitments_cannot_be_edited_until_reopened(self):
        self.book.complete(self.draft.id, "done")
        with self.assertRaisesRegex(LifecycleError, "reopen it first"):
            self.book.edit(self.draft.id, title="x")
        for call in (lambda: self.book.set_waiting(self.draft.id, "Sam"),
                     lambda: self.book.override_priority(self.draft.id, "high", "r"),
                     lambda: self.book.set_importance(self.draft.id, "high", "r")):
            with self.assertRaises(LifecycleError):
                call()


class PriorityInputsTest(CommitmentCase):
    def test_importance_and_override_need_reasons(self):
        with self.assertRaisesRegex(LifecycleError, "requires a reason"):
            self.book.set_importance(self.draft.id, "high", "")
        with self.assertRaisesRegex(LifecycleError, "requires a reason"):
            self.book.override_priority(self.draft.id, "critical", " ")
        with self.assertRaises(LifecycleError):
            self.book.override_priority(self.draft.id, "urgent!!", "r")
        c = self.book.override_priority(self.draft.id, "critical", "tutor asked")
        self.assertEqual((c.priority_override, c.override_reason), ("critical", "tutor asked"))
        c = self.book.override_priority(self.draft.id, "clear", "no longer needed")
        self.assertEqual((c.priority_override, c.override_reason), (None, None))
        self.assertEqual(c.history[-1]["changes"]["priority_override"], ["critical", None])

    def test_dependencies_refuse_self_and_cycles(self):
        with self.assertRaisesRegex(LifecycleError, "itself"):
            self.book.set_dependencies(self.draft.id, [self.draft.id])
        self.book.set_dependencies(self.draft.id, [self.email.id])
        self.book.set_dependencies(self.email.id, [self.slides.id])
        with self.assertRaisesRegex(LifecycleError, "cycle"):
            self.book.set_dependencies(self.slides.id, [self.draft.id])
        with self.assertRaises(RecordNotFound):
            self.book.set_dependencies(self.draft.id, ["nonexistent-id"])

    def test_waiting_set_and_cleared(self):
        c = self.book.set_waiting(self.email.id, "Sam's reply")
        self.assertEqual(c.waiting_on, "Sam's reply")
        c = self.book.set_waiting(self.email.id, None)
        self.assertIsNone(c.waiting_on)


class AuditTest(CommitmentCase):
    def test_every_change_is_audited_without_field_values(self):
        self.book.edit(self.draft.id, reason="clearer", title="Draft the PRIVATE introduction")
        self.book.defer(self.draft.id, "after exams")
        self.book.complete(self.draft.id, "sent")
        changed = [e for e in self.events(EventType.COMMITMENT_CHANGED)
                   if e.details["id"] == self.draft.id]
        self.assertEqual([e.details["action"] for e in changed], ["edit", "defer", "complete"])
        self.assertEqual(changed[0].details["fields"], ["title"])
        self.assertEqual(changed[1].details["from_state"], "open")
        self.assertEqual(changed[1].details["to_state"], "deferred")
        self.assertEqual(changed[1].details["reason"], "after exams")
        audit_text = (self.data_dir / "audit.jsonl").read_text()
        self.assertNotIn("PRIVATE", audit_text)
        self.store.audit.verify()

    def test_history_is_append_only_and_ordered(self):
        self.book.start(self.draft.id)
        self.book.pause(self.draft.id)
        self.book.edit(self.draft.id, owner="me")
        actions = [h["action"] for h in self.reload(self.draft).history]
        self.assertEqual(actions, ["approved", "start", "pause", "edit"])


class DeletionTest(CommitmentCase):
    def test_unconfirmed_delete_is_refused_and_audited(self):
        before = self.stored_raw()
        with self.assertRaises(ConfirmationRequired):
            self.book.delete(self.draft.id)
        self.assertEqual(self.stored_raw(), before)
        refused = self.events(EventType.COMMITMENT_REFUSED)[-1]
        self.assertEqual(refused.details["action"], "delete")

    def test_confirmed_delete_leaves_content_free_tombstone(self):
        details = self.book.delete(self.draft.id, confirmed=True, reason="duplicate")
        tomb = self.reload(self.draft)
        self.assertEqual(tomb.state, S.DELETED)
        self.assertEqual((tomb.title, tomb.next_action, tomb.source_text, tomb.history),
                         ("", "", None, []))
        self.assertEqual(tomb.fingerprint, self.draft.fingerprint)
        self.assertNotIn("Draft introduction", self.stored_raw())
        self.assertEqual(details["from_state"], "open")
        event = self.events(EventType.COMMITMENT_DELETED)[-1]
        self.assertEqual(event.details["reason"], "duplicate")
        self.assertIn("record_sha256", event.details)

    def test_delete_removes_the_originating_queue_item(self):
        self.book.delete(self.draft.id, confirmed=True)
        ids = {i.id for i in self.store.queue_items()}
        self.assertNotIn(self.draft.review_item_id, ids)
        self.assertNotIn("Draft introduction", (self.data_dir / "review_queue.json").read_text())

    def test_deleted_commitment_is_hidden_and_inert(self):
        self.book.delete(self.draft.id, confirmed=True)
        with self.assertRaises(RecordNotFound):
            self.book.get(self.draft.id)
        with self.assertRaises(RecordNotFound):
            self.book.complete(self.draft.id, "done")
        self.assertNotIn(self.draft.id, [c.id for c in self.book.list()])

    def test_deleted_line_is_not_proposed_again(self):
        self.book.delete(self.draft.id, confirmed=True)
        report = run_extraction(self.policy, self.source.id, commit=True)
        self.assertFalse([i for i in report.new if "Draft introduction" in i.data["title"]])
        self.assertIn(("notes/plan.md", 2, "deleted by the owner"), report.duplicates)


class NoOverwriteTest(CommitmentCase):
    def test_save_commitment_refuses_an_existing_id(self):
        forged = Commitment(id=self.draft.id, title="forged", next_action="x",
                            source_id=self.source.id)
        forged.approve()
        with self.assertRaises(KaguyaError):
            self.store.save_commitment(forged)
        self.assertEqual(self.reload(self.draft).title, "Draft introduction due 2027-01-10")

    def test_replace_requires_an_existing_approved_record(self):
        ghost = Commitment(title="ghost", next_action="x", source_id=self.source.id)
        ghost.approve()
        with self.assertRaises(KaguyaError):
            self.store.replace_commitment(ghost)
        unapproved = Commitment(id=self.draft.id, title="x", next_action="x",
                                source_id=self.source.id)
        with self.assertRaises(KaguyaError):
            self.store.replace_commitment(unapproved)
        self.assertEqual(self.reload(self.draft).title, "Draft introduction due 2027-01-10")

    def test_reextraction_does_not_touch_approved_commitments(self):
        before = self.stored_raw()
        run_extraction(self.policy, self.source.id, commit=True)
        self.assertEqual(self.stored_raw(), before)


class NoSourceReadsTest(CommitmentCase):
    def test_lifecycle_works_with_secretary_mode_off_and_opens_no_source(self):
        self.policy.set_secretary_mode(False)
        opened = []
        real_open = builtins.open

        def spy(path, *args, **kwargs):
            opened.append(str(path))
            return real_open(path, *args, **kwargs)

        with mock.patch("builtins.open", spy):
            self.book.start(self.draft.id)
            self.book.edit(self.draft.id, title="t2")
            self.book.defer(self.draft.id, "later")
            self.book.complete(self.draft.id, "done")
            self.book.delete(self.email.id, confirmed=True)
            self.book.list()
        self.assertFalse([p for p in opened if p.startswith(str(self.fixture_root))])


class ProposedAndRejectedTest(CommitmentCase):
    def test_candidate_is_not_a_commitment_until_approved_and_rejection_stores_none(self):
        ids_before = {c.id for c in self.book.all()}
        item = next(i for i in self.candidates() if "Pick topic" in i.data["title"]) \
            if any("Pick topic" in i.data["title"] for i in self.candidates()) else None
        deadline = next(i for i in self.candidates() if i.data["rule"].startswith("deadline"))
        self.assertEqual(deadline.status, QueueStatus.PENDING)
        self.queue.reject(deadline.id)
        self.assertEqual({c.id for c in self.book.all()}, ids_before)
        self.assertIsNone(item)  # checked boxes are never proposed


class CliTest(CommitmentCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stderr(err):
            code = cli.main(["--data-dir", str(self.data_dir), *argv], out=out)
        return code, out.getvalue(), err.getvalue()

    def test_list_and_show_without_secretary_mode(self):
        self.policy.set_secretary_mode(False)
        code, out, _ = self.run_cli("commitments", "--why")
        self.assertEqual(code, 0)
        self.assertIn("Draft introduction", out)
        self.assertIn("Priority is a view", out)
        code, out, _ = self.run_cli("commitment", "show", self.draft.id[:8])
        self.assertEqual(code, 0)
        for text in ("notes/plan.md", "checkbox", "not editable", "approved", "urgency"):
            self.assertIn(text, out)

    def test_cli_lifecycle(self):
        cid = self.draft.id[:8]
        self.assertEqual(self.run_cli("commitment", "start", cid)[0], 0)
        self.assertEqual(self.run_cli("commitment", "defer", cid, "--reason", "exams",
                                      "--until", "2027-02-01")[0], 0)
        self.assertEqual(self.run_cli("commitment", "edit", cid, "--title", "Intro v2")[0], 0)
        self.assertEqual(self.run_cli("commitment", "override", cid, "high",
                                      "--reason", "tutor")[0], 0)
        self.assertEqual(self.run_cli("commitment", "complete", cid, "--note", "done")[0], 0)
        c = self.reload(self.draft)
        self.assertEqual((c.state, c.title, c.completion_note), (S.COMPLETED, "Intro v2", "done"))

    def test_cli_refusals_exit_nonzero(self):
        cid = self.draft.id[:8]
        code, _, err = self.run_cli("commitment", "pause", cid)
        self.assertNotEqual(code, 0)
        self.assertIn("cannot pause", err)
        with self.assertRaises(SystemExit):  # reason is required by argparse
            self.run_cli("commitment", "defer", cid)

    def test_cli_delete_needs_confirmation(self):
        cid = self.draft.id[:8]
        with mock.patch("sys.stdin.isatty", return_value=False):
            code, _, err = self.run_cli("commitment", "delete", cid)
        self.assertEqual(code, 2)
        self.assertEqual(self.reload(self.draft).state, S.OPEN)
        with mock.patch("sys.stdin.isatty", return_value=True), \
                mock.patch("builtins.input", return_value="wrong"):
            code, _, _ = self.run_cli("commitment", "delete", cid)
        self.assertNotEqual(code, 0)
        self.assertEqual(self.reload(self.draft).state, S.OPEN)
        code, _, _ = self.run_cli("commitment", "delete", cid, "--yes")
        self.assertEqual(code, 0)
        self.assertEqual(self.reload(self.draft).state, S.DELETED)
