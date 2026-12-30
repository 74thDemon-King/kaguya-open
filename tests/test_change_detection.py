"""Change detection between two committed index runs."""

import os

from kaguya.indexer import compare, run_index
from kaguya.models import QueueStatus

from .helpers import FAKE_AWS_KEY, INDEXED, FixtureCase, paths_with


class ChangeDetectionTest(FixtureCase):
    def setUp(self):
        super().setUp()
        self.policy.set_secretary_mode(True)
        self.source = self.approve_fixture()
        self.first = run_index(self.policy, self.source.id, commit=True)

    def kinds(self, report):
        return {c.path: c.kind for c in report.changes}

    def test_first_run_reports_everything_added(self):
        self.assertTrue(self.first.first_run)
        self.assertEqual(sorted(self.kinds(self.first)), paths_with(INDEXED))
        self.assertEqual(set(self.kinds(self.first).values()), {"added"})

    def test_no_changes_means_all_unchanged_and_nothing_queued(self):
        before = len(self.store.queue_items())
        second = run_index(self.policy, self.source.id, commit=True)
        self.assertFalse(second.first_run)
        self.assertEqual(second.changes, [])
        self.assertEqual(sorted(second.unchanged), paths_with(INDEXED))
        self.assertEqual(len(self.store.queue_items()), before)

    def test_added_modified_removed_unchanged(self):
        self.write("notes/new.md", "new\n")
        self.write("notes/plan.md", "a different plan\n")
        os.remove(self.fixture_root / "src/app.py")
        second = run_index(self.policy, self.source.id, commit=True)
        self.assertEqual(self.kinds(second), {
            "notes/new.md": "added",
            "notes/plan.md": "modified",
            "src/app.py": "removed",
        })
        self.assertIn("README.md", second.unchanged)

    def test_change_items_keep_provenance(self):
        self.write("notes/plan.md", "a different plan\n")
        os.remove(self.fixture_root / "src/app.py")
        second = run_index(self.policy, self.source.id, commit=True)
        open_items = {i.path: i for i in self.queue.list() if i.run_id == second.scan.run_id}
        modified = open_items["notes/plan.md"]
        self.assertEqual(modified.change, "modified")
        self.assertNotEqual(modified.previous["sha256"], modified.data["sha256"])
        removed = open_items["src/app.py"]
        self.assertEqual(removed.change, "removed")
        self.assertEqual(removed.source_root, self.source.path)
        self.assertEqual(removed.scanned_at, second.scan.scanned_at)

    def test_newer_change_supersedes_open_item(self):
        old = next(i for i in self.queue.list() if i.path == "notes/plan.md")
        self.write("notes/plan.md", "a different plan\n")
        run_index(self.policy, self.source.id, commit=True)
        self.assertEqual(self.queue.get(old.id).status, QueueStatus.SUPERSEDED)
        open_paths = [i.path for i in self.queue.list()]
        self.assertEqual(open_paths.count("notes/plan.md"), 1)

    def test_change_requires_approval_before_memory(self):
        self.write("notes/plan.md", "a different plan\n")
        run_index(self.policy, self.source.id, commit=True)
        self.assertEqual(self.store.context_records(), [])
        item = next(i for i in self.queue.list() if i.change == "modified")
        record = self.queue.approve(item.id)
        self.assertEqual(record.change, "modified")
        self.assertEqual(len(self.store.context_records()), 1)

    def test_dry_run_does_not_move_the_baseline(self):
        self.write("notes/new.md", "new\n")
        preview = run_index(self.policy, self.source.id)
        self.assertEqual(self.kinds(preview), {"notes/new.md": "added"})
        again = run_index(self.policy, self.source.id)
        self.assertEqual(self.kinds(again), {"notes/new.md": "added"})

    def test_file_that_becomes_secret_is_withheld_not_removed(self):
        self.write("notes/plan.md", f"key {FAKE_AWS_KEY}\n")
        second = run_index(self.policy, self.source.id, commit=True)
        self.assertNotIn("notes/plan.md", self.kinds(second))
        self.assertIn("notes/plan.md", second.scan.withheld)

    def test_compare_is_pure(self):
        prev = {"a": {"sha256": "1"}, "b": {"sha256": "2"}, "c": {"sha256": "3"}}
        cur = {"a": {"sha256": "1"}, "b": {"sha256": "9"}, "d": {"sha256": "4"}}
        changes, unchanged = compare(prev, cur, withheld={})
        self.assertEqual({c.path: c.kind for c in changes},
                         {"b": "modified", "c": "removed", "d": "added"})
        self.assertEqual(unchanged, ["a"])
