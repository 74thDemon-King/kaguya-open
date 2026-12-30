"""Memory deletion and review-queue retention."""

import io
import json
from contextlib import redirect_stderr
from unittest import mock

from kaguya import cli
from kaguya.audit import EventType
from kaguya.errors import ConfirmationRequired, RecordNotFound, ReviewError
from kaguya.indexer import run_index
from kaguya.models import QueueStatus

from .helpers import FixtureCase


class Base(FixtureCase):
    def setUp(self):
        super().setUp()
        self.policy.set_secretary_mode(True)
        self.source = self.approve_fixture()
        run_index(self.policy, self.source.id, commit=True)
        self.items = {i.path: i for i in self.queue.list()}

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stderr(err):
            code = cli.main(["--data-dir", str(self.data_dir), *argv], out=out)
        return code, out.getvalue(), err.getvalue()


class MemoryDeletionTest(Base):
    def setUp(self):
        super().setUp()
        self.record = self.queue.approve(self.items["README.md"].id)
        self.other = self.queue.approve(self.items["notes/plan.md"].id)

    def test_deletion_requires_confirmation(self):
        with self.assertRaises(ConfirmationRequired):
            self.store.delete_context_record(self.record.id)
        self.assertEqual(len(self.store.context_records()), 2)
        last = self.store.audit.read_all()[-1]
        self.assertEqual(last.event_type, EventType.RECORD_REFUSED)

    def test_confirmed_deletion_removes_record_and_queue_item(self):
        self.store.delete_context_record(self.record.id[:8], confirmed=True)
        self.assertEqual([r.id for r in self.store.context_records()], [self.other.id])
        self.assertNotIn(self.record.id, [i.id for i in self.store.queue_items()])

    def test_deletion_audit_shows_deletion_without_content(self):
        self.store.delete_context_record(self.record.id, confirmed=True)
        event = self.store.audit.read_all()[-1]
        self.assertEqual(event.event_type, EventType.RECORD_DELETED)
        self.assertEqual(event.details["id"], self.record.id)
        self.assertEqual(len(event.details["record_sha256"]), 64)
        payload = json.dumps(event.details)
        self.assertNotIn("README.md", payload)
        self.assertNotIn(self.record.data["sha256"], payload)
        self.assertEqual(self.store.audit.verify()[0], len(self.store.audit.read_all()))

    def test_unknown_record_is_refused(self):
        with self.assertRaises(RecordNotFound):
            self.store.delete_context_record("zzzz", confirmed=True)

    def test_deleted_unchanged_file_is_not_reproposed(self):
        self.store.delete_context_record(self.record.id, confirmed=True)
        report = run_index(self.policy, self.source.id, commit=True)
        self.assertNotIn("README.md", [c.path for c in report.changes])

    def test_cli_requires_yes_when_not_interactive(self):
        with mock.patch("sys.stdin") as stdin:
            stdin.isatty.return_value = False
            code, _, err = self.run_cli("memory", "delete", self.record.id[:8])
        self.assertEqual(code, 2)
        self.assertIn("confirmation", err)
        self.assertEqual(len(self.store.context_records()), 2)

    def test_cli_interactive_wrong_answer_refuses(self):
        with mock.patch("sys.stdin") as stdin, mock.patch("builtins.input", return_value="no"):
            stdin.isatty.return_value = True
            code, _, _ = self.run_cli("memory", "delete", self.record.id[:8])
        self.assertEqual(code, 2)
        self.assertEqual(len(self.store.context_records()), 2)

    def test_cli_interactive_typed_id_deletes(self):
        with mock.patch("sys.stdin") as stdin, \
                mock.patch("builtins.input", return_value=self.record.id[:8]):
            stdin.isatty.return_value = True
            code, _, _ = self.run_cli("memory", "delete", self.record.id[:8])
        self.assertEqual(code, 0)
        self.assertEqual(len(self.store.context_records()), 1)

    def test_cli_yes_deletes(self):
        code, out, _ = self.run_cli("memory", "delete", self.record.id[:8], "--yes")
        self.assertEqual(code, 0)
        self.assertIn("Deleted", out)
        code, out, _ = self.run_cli("memory", "list")
        self.assertNotIn("README.md", out)
        self.assertIn("notes/plan.md", out)


class RetentionTest(Base):
    def setUp(self):
        super().setUp()
        self.approved = self.queue.approve(self.items["README.md"].id)
        self.queue.reject(self.items["src/app.py"].id)
        self.queue.defer(self.items["notes/plan.md"].id)
        self.pending_id = self.items["src/tokenizer.py"].id

    def statuses(self):
        return {i.id: i.status for i in self.store.queue_items()}

    def test_default_purge_removes_only_closed_items(self):
        removed = self.queue.purge(confirmed=True)
        self.assertEqual([i.path for i in removed], ["src/app.py"])
        after = self.statuses()
        self.assertEqual(after[self.items["notes/plan.md"].id], QueueStatus.DEFERRED)
        self.assertEqual(after[self.pending_id], QueueStatus.PENDING)
        self.assertEqual(after[self.items["README.md"].id], QueueStatus.APPROVED)
        self.assertEqual([r.id for r in self.store.context_records()], [self.approved.id])

    def test_deferred_items_purged_only_when_named(self):
        self.queue.purge([QueueStatus.DEFERRED], confirmed=True)
        self.assertNotIn(self.items["notes/plan.md"].id, self.statuses())

    def test_approved_and_pending_cannot_be_purged(self):
        for status in (QueueStatus.APPROVED, QueueStatus.PENDING):
            with self.subTest(status=status):
                with self.assertRaises(ReviewError):
                    self.queue.purge([status], confirmed=True)
        self.assertEqual(len(self.store.context_records()), 1)

    def test_purge_requires_confirmation_and_is_audited(self):
        before = self.statuses()
        with self.assertRaises(ConfirmationRequired):
            self.queue.purge()
        self.assertEqual(self.statuses(), before)
        self.queue.purge(confirmed=True)
        event = self.store.audit.read_all()[-1]
        self.assertEqual(event.event_type, EventType.QUEUE_PURGED)
        self.assertEqual(event.details["by_status"], {"rejected": 1})
        self.assertNotIn("src/app.py", json.dumps(event.details))

    def test_older_than_filter(self):
        self.assertEqual(self.queue.purge(older_than_days=1, confirmed=True), [])
        self.assertEqual(len(self.queue.purge(older_than_days=0, confirmed=True)), 1)

    def test_superseded_and_withdrawn_are_purgeable(self):
        self.write("src/tokenizer.py", "changed\n")
        run_index(self.policy, self.source.id, commit=True)  # supersedes pending item
        self.assertEqual(self.statuses()[self.pending_id], QueueStatus.SUPERSEDED)
        self.queue.purge(confirmed=True)
        self.assertNotIn(self.pending_id, self.statuses())

    def test_cli_purge_previews_by_default(self):
        before = self.statuses()
        code, out, _ = self.run_cli("queue", "purge")
        self.assertEqual(code, 0)
        self.assertIn("Would remove 1", out)
        self.assertEqual(self.statuses(), before)
        code, out, _ = self.run_cli("queue", "purge", "--yes")
        self.assertIn("Removed 1", out)
        with self.assertRaises(SystemExit) as ctx:  # argparse refuses the choice
            self.run_cli("queue", "purge", "--status", "approved", "--yes")
        self.assertEqual(ctx.exception.code, 2)
        self.assertEqual(len(self.store.context_records()), 1)
