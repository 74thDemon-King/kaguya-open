"""Review queue: persistence, decisions, provenance, and no unauthorised memory."""

from kaguya.audit import EventType
from kaguya.errors import ApprovalRequired, ReviewError
from kaguya.indexer import run_index
from kaguya.models import Commitment, QueueStatus
from kaguya.permissions import SourcePolicy
from kaguya.review import ReviewQueue
from kaguya.store import Store

from .helpers import INDEXED, FixtureCase, paths_with


class ReviewQueueTest(FixtureCase):
    def setUp(self):
        super().setUp()
        self.policy.set_secretary_mode(True)
        self.source = self.approve_fixture()

    def commit(self):
        return run_index(self.policy, self.source.id, commit=True)

    def item_for(self, path):
        return next(i for i in self.queue.list() if i.path == path)

    def test_dry_run_queues_and_saves_nothing(self):
        report = run_index(self.policy, self.source.id)
        self.assertTrue(report.dry_run)
        self.assertEqual(len(report.changes), len(paths_with(INDEXED)))
        self.assertEqual(report.queued, [])
        files = self.data_files()
        self.assertNotIn("review_queue.json", files)
        self.assertNotIn("snapshots.json", files)

    def test_commit_queues_pending_items_with_provenance(self):
        report = self.commit()
        items = self.queue.list()
        self.assertEqual(sorted(i.path for i in items), paths_with(INDEXED))
        for item in items:
            self.assertEqual(item.status, QueueStatus.PENDING)
            self.assertEqual(item.source_id, self.source.id)
            self.assertEqual(item.source_root, self.source.path)
            self.assertEqual(item.scanned_at, report.scan.scanned_at)
            self.assertEqual(item.run_id, report.scan.run_id)
            self.assertEqual(item.change, "added")
            self.assertTrue(item.reason)
            self.assertEqual(set(item.data), {"size_bytes", "modified_at", "sha256"})

    def test_queue_survives_restart(self):
        self.commit()
        ids = sorted(i.id for i in self.queue.list())
        fresh = ReviewQueue(SourcePolicy(Store(self.data_dir)))
        self.assertEqual(sorted(i.id for i in fresh.list()), ids)
        fresh.defer(ids[0])
        again = ReviewQueue(SourcePolicy(Store(self.data_dir)))
        self.assertEqual(again.get(ids[0]).status, QueueStatus.DEFERRED)

    def test_queue_contains_no_file_content(self):
        self.commit()
        raw = (self.data_dir / "review_queue.json").read_text()
        self.assertNotIn("fixture content", raw)

    def test_approve_creates_context_record_with_provenance(self):
        report = self.commit()
        item = self.item_for("README.md")
        record = self.queue.approve(item.id[:8])
        stored = self.store.context_records()
        self.assertEqual([r.id for r in stored], [record.id])
        r = stored[0]
        self.assertTrue(r.is_approved)
        self.assertEqual(r.source_id, self.source.id)
        self.assertEqual(r.source_root, self.source.path)
        self.assertEqual(r.path, "README.md")
        self.assertEqual(r.run_id, report.scan.run_id)
        self.assertEqual(r.observed_at, report.scan.scanned_at)
        self.assertEqual(r.review_item_id, item.id)
        self.assertEqual(r.change, "added")
        self.assertEqual(r.origin, "observed")
        self.assertEqual(r.data["sha256"], item.data["sha256"])
        self.assertEqual(self.queue.get(item.id).status, QueueStatus.APPROVED)

    def test_reject_never_becomes_memory(self):
        self.commit()
        item = self.item_for("README.md")
        self.queue.reject(item.id)
        self.assertEqual(self.store.context_records(), [])
        with self.assertRaises(ReviewError):
            self.queue.approve(item.id)
        self.assertEqual(self.store.context_records(), [])

    def test_defer_keeps_item_open_and_writes_no_memory(self):
        self.commit()
        item = self.item_for("README.md")
        self.queue.defer(item.id)
        self.assertEqual(self.store.context_records(), [])
        self.assertIn(item.id, [i.id for i in self.queue.list()])
        self.queue.approve(item.id)
        self.assertEqual(len(self.store.context_records()), 1)

    def test_decided_items_cannot_be_decided_again(self):
        self.commit()
        item = self.item_for("README.md")
        self.queue.approve(item.id)
        for action in (self.queue.approve, self.queue.reject, self.queue.defer):
            with self.assertRaises(ReviewError):
                action(item.id)
        self.assertEqual(len(self.store.context_records()), 1)
        self.assertEqual(self.store.audit.read_all()[-1].event_type, EventType.QUEUE_REFUSED)

    def test_unknown_or_ambiguous_ref_is_refused(self):
        self.commit()
        for ref in ("nope-nope", "", "a"):
            with self.assertRaises(ReviewError):
                self.queue.approve(ref)

    def test_revoke_withdraws_open_items(self):
        self.commit()
        item = self.item_for("README.md")
        self.policy.revoke_source(self.source.id)
        self.assertEqual(self.queue.list(), [])
        self.assertEqual(self.queue.get(item.id).status, QueueStatus.WITHDRAWN)
        with self.assertRaises(ReviewError):
            self.queue.approve(item.id)
        self.assertEqual(self.store.context_records(), [])
        self.assertIsNone(self.store.snapshot(self.source.id))

    def test_decisions_are_audited(self):
        self.commit()
        a, b, c = self.queue.list()[:3]
        self.queue.approve(a.id)
        self.queue.reject(b.id)
        self.queue.defer(c.id)
        types = [e.event_type for e in self.store.audit.read_all()]
        for expected in (EventType.QUEUE_APPROVED, EventType.QUEUE_REJECTED,
                         EventType.QUEUE_DEFERRED, EventType.RECORD_PERSISTED):
            self.assertIn(expected, types)

    def test_approval_writes_no_commitment(self):
        self.commit()
        self.queue.approve(self.item_for("README.md").id)
        self.assertEqual(self.store.commitments(), [])
        self.assertNotIn("commitments.json", self.data_files())
        with self.assertRaises(ApprovalRequired):
            self.store.save_commitment(Commitment(title="x", next_action="y", source_id="s"))
