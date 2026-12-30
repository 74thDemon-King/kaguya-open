"""Extraction runs: read gates, queueing, provenance, duplicates, approval, CLI."""

import builtins
import hashlib
import io
import json
from contextlib import redirect_stderr
from unittest import mock

from kaguya import cli
from kaguya.audit import EventType
from kaguya.errors import ApprovalRequired, ReviewError, SecretaryModeOff, SourceNotApproved
from kaguya.extraction import LABEL, run_extraction
from kaguya.indexer import run_index
from kaguya.models import Commitment, ItemKind, Origin
from kaguya.overrides import ExceptionRegistry

from .helpers import FAKE_AWS_KEY, FixtureCase

PLAN = (
    "# Essay plan\n"                                  # 1
    "- [ ] Draft introduction due 2027-01-10\n"       # 2
    "- [x] Pick topic\n"                              # 3
    "TODO: email tutor (Owner: Sam)\n"                # 4
    "Deadline: 14/02/2027\n"                          # 5
    "I will send the slides to Priya\n"               # 6
    "The club secretary will decide.\n"               # 7
)


class ExtractionCase(FixtureCase):
    def setUp(self):
        super().setUp()
        self.write("notes/plan.md", PLAN)
        self.write("src/app.py", "TODO: not markdown\n")
        self.write("README.md", "TODO: readme task\n")
        self.policy.set_secretary_mode(True)
        self.source = self.approve_fixture()
        run_index(self.policy, self.source.id, commit=True)
        self.approve_file("notes/plan.md")
        self.approve_file("src/app.py")

    def approve_file(self, path):
        item = next(i for i in self.queue.list() if i.path == path and i.kind == ItemKind.FILE)
        return self.queue.approve(item.id)

    def file_item(self, path):
        return next(i for i in self.queue.list() if i.path == path and i.kind == ItemKind.FILE)

    def candidates(self, **filters):
        return [i for i in self.store.queue_items() if i.kind == ItemKind.CANDIDATE
                and all(i.data.get(k) == v for k, v in filters.items())]

    def opened_paths(self, commit=False):
        """Run an extraction while recording every file the extractor opens."""
        opened = []
        real_open = builtins.open

        def spy(path, *args, **kwargs):
            opened.append(str(path))
            return real_open(path, *args, **kwargs)

        with mock.patch("kaguya.extraction.open", spy, create=True):
            report = run_extraction(self.policy, self.source.id, commit=commit)
        return report, [p for p in opened if p.startswith(str(self.fixture_root))]


class ReadGateTest(ExtractionCase):
    def test_only_approved_markdown_is_read(self):
        report, opened = self.opened_paths()
        self.assertEqual(opened, [str(self.fixture_root / "notes/plan.md")])
        self.assertEqual([f.path for f in report.read], ["notes/plan.md"])
        self.assertIn("not approved as memory (review status: pending)", report.skipped["README.md"])
        self.assertNotIn("src/app.py", report.skipped)  # not Markdown: out of scope

    def test_rejected_and_deferred_files_are_never_read(self):
        self.queue.reject(self.file_item("README.md").id)
        self.queue.defer(self.file_item("notes/secret-santa.md").id)
        report, opened = self.opened_paths()
        self.assertEqual(opened, [str(self.fixture_root / "notes/plan.md")])
        self.assertIn("rejected", report.skipped["README.md"])
        self.assertIn("deferred", report.skipped["notes/secret-santa.md"])

    def test_withheld_files_are_never_read(self):
        report, opened = self.opened_paths()
        self.assertNotIn(str(self.fixture_root / "notes/leaked.md"), opened)
        self.assertIn("withheld by the safety scanner", report.skipped["notes/leaked.md"])

    def test_file_with_owner_exception_still_fails_scanner_for_extraction(self):
        self.write("notes/leaked.md", f"TODO: rotate key\nkey {FAKE_AWS_KEY}\n")
        sha = hashlib.sha256((self.fixture_root / "notes/leaked.md").read_bytes()).hexdigest()
        ExceptionRegistry(self.policy).grant(str(self.fixture_root / "notes/leaked.md"), sha, "test")
        run_index(self.policy, self.source.id, commit=True)
        self.approve_file("notes/leaked.md")
        report = run_extraction(self.policy, self.source.id, commit=True)
        self.assertIn("fails the secrets scan", report.skipped["notes/leaked.md"])
        self.assertEqual(self.candidates(source_path="notes/leaked.md"), [])

    def test_file_changed_since_approval_is_not_read_for_extraction(self):
        self.write("notes/plan.md", PLAN + "TODO: new unapproved task\n")
        report = run_extraction(self.policy, self.source.id, commit=True)
        self.assertIn("changed since it was approved", report.skipped["notes/plan.md"])
        self.assertEqual(self.candidates(), [])
        # After re-indexing and approving the new version, it is read again.
        run_index(self.policy, self.source.id, commit=True)
        self.approve_file("notes/plan.md")
        report = run_extraction(self.policy, self.source.id)
        self.assertIn("new unapproved task", [i.data["title"] for i in report.new])

    def test_secretary_mode_off_prevents_reads(self):
        self.policy.set_secretary_mode(False)
        with mock.patch("kaguya.extraction.open", create=True) as opener, \
                mock.patch("kaguya.extraction.os.stat") as stat:
            for commit in (False, True):
                with self.assertRaises(SecretaryModeOff):
                    run_extraction(self.policy, self.source.id, commit=commit)
            opener.assert_not_called()
            stat.assert_not_called()
        self.assertEqual(self.candidates(), [])
        last = self.store.audit.read_all()[-1]
        self.assertEqual(last.event_type, EventType.READ_REFUSED)
        self.assertEqual(last.details["reason"], "secretary mode off (extraction)")

    def test_disabled_or_unapproved_source_is_refused(self):
        self.policy.set_enabled(self.source.id, False)
        with self.assertRaises(SourceNotApproved):
            run_extraction(self.policy, self.source.id)
        with self.assertRaises(SourceNotApproved):
            run_extraction(self.policy, "not-a-source")

    def test_newly_excluded_file_is_not_read(self):
        self.policy.set_exclusions(self.source.id, ["private", "notes"])
        report, opened = self.opened_paths()
        self.assertEqual(opened, [])
        self.assertIn("now excluded", report.skipped["notes/plan.md"])


class QueueingTest(ExtractionCase):
    def test_preview_writes_nothing(self):
        before = self.store.queue_items()
        report = run_extraction(self.policy, self.source.id)
        self.assertEqual(report.found, 4)
        self.assertEqual(len(report.new), 4)
        self.assertEqual(self.store.queue_items(), before)
        self.assertNotIn("commitments.json", self.data_files())

    def test_commit_queues_candidates_with_full_provenance(self):
        run_extraction(self.policy, self.source.id, commit=True)
        sha = hashlib.sha256(PLAN.encode()).hexdigest()
        items = {i.data["line"]: i for i in self.candidates()}
        self.assertEqual(sorted(items), [2, 4, 5, 6])  # checked box (3) and prose (7) skipped
        for line, item in items.items():
            d = item.data
            self.assertEqual(item.status, "pending")
            self.assertEqual(item.path, "notes/plan.md")
            self.assertEqual(item.source_root, self.source.path)
            self.assertEqual(d["source_path"], "notes/plan.md")
            self.assertEqual(d["source_hash"], sha)
            self.assertEqual(d["source_text"], PLAN.splitlines()[line - 1])
            self.assertEqual((d["status"], d["label"]), ("proposed", LABEL))
            self.assertIn("rule-detected", item.reason)
            for key in ("rule", "candidate_type", "title", "next_action", "due",
                        "confidence", "fingerprint"):
                self.assertIn(key, d)
        self.assertEqual(items[2].data["due"], "2027-01-10")
        self.assertEqual((items[4].data["owner"], items[4].data["title"]), ("Sam", "email tutor"))
        self.assertIsNone(items[2].data["owner"])
        self.assertEqual(items[6].data["owner"], "self")

    def test_no_direct_memory_or_commitment_writes(self):
        memory_before = [r.id for r in self.store.context_records()]
        run_extraction(self.policy, self.source.id, commit=True)
        self.assertEqual([r.id for r in self.store.context_records()], memory_before)
        self.assertEqual(self.store.commitments(), [])
        self.assertNotIn("commitments.json", self.data_files())

    def test_candidates_do_not_supersede_file_items(self):
        pending_readme = self.file_item("README.md")
        run_extraction(self.policy, self.source.id, commit=True)
        self.assertEqual(self.queue.get(pending_readme.id).status, "pending")

    def test_candidates_do_not_supersede_open_file_item_for_same_path(self):
        # Version B is indexed and awaits review; the file is then restored to
        # the approved version A, so extraction may read it.
        self.write("notes/plan.md", PLAN + "extra line\n")
        run_index(self.policy, self.source.id, commit=True)
        pending_b = self.file_item("notes/plan.md")
        self.assertEqual(pending_b.change, "modified")
        self.write("notes/plan.md", PLAN)
        report = run_extraction(self.policy, self.source.id, commit=True)
        self.assertEqual(len(report.new), 4)
        self.assertEqual(self.queue.get(pending_b.id).status, "pending")

    def test_audit_records_runs_without_candidate_text(self):
        run_extraction(self.policy, self.source.id)
        run_extraction(self.policy, self.source.id, commit=True)
        events = [e for e in self.store.audit.read_all() if e.event_type.startswith("extract.")]
        self.assertEqual([e.event_type for e in events],
                         [EventType.EXTRACT_PREVIEW, EventType.EXTRACT_RUN])
        self.assertEqual(events[1].details["files_read"], ["notes/plan.md"])
        self.assertEqual(events[1].details["new"], 4)
        raw = json.dumps([e.details for e in events])
        self.assertNotIn("email tutor", raw)


class DuplicateTest(ExtractionCase):
    def test_repeat_extraction_does_not_duplicate(self):
        run_extraction(self.policy, self.source.id, commit=True)
        second = run_extraction(self.policy, self.source.id, commit=True)
        self.assertEqual(second.found, 4)
        self.assertEqual(second.new, [])
        self.assertEqual(len(second.duplicates), 4)
        self.assertEqual(len(self.candidates()), 4)

    def test_decided_candidates_are_not_reproposed(self):
        run_extraction(self.policy, self.source.id, commit=True)
        by_line = {i.data["line"]: i for i in self.candidates()}
        self.queue.approve(by_line[2].id)
        self.queue.reject(by_line[4].id)
        self.queue.defer(by_line[6].id)
        again = run_extraction(self.policy, self.source.id, commit=True)
        self.assertEqual(again.new, [])
        reasons = {line: why for _, line, why in again.duplicates}
        self.assertIn("approved", reasons[2])
        self.assertIn("rejected", reasons[4])
        self.assertIn("deferred", reasons[6])

    def test_same_text_twice_in_a_file_is_one_candidate(self):
        self.write("notes/plan.md", "TODO: email tutor\nfiller\nTODO: email tutor\n")
        run_index(self.policy, self.source.id, commit=True)
        self.approve_file("notes/plan.md")
        report = run_extraction(self.policy, self.source.id, commit=True)
        self.assertEqual([i.data["line"] for i in report.new], [1])
        self.assertEqual(report.duplicates, [("notes/plan.md", 3, "same text as line 1")])

    def test_moved_lines_are_not_new_candidates(self):
        run_extraction(self.policy, self.source.id, commit=True)
        self.write("notes/plan.md", "\n\nIntro added later.\n" + PLAN)
        run_index(self.policy, self.source.id, commit=True)
        self.approve_file("notes/plan.md")
        again = run_extraction(self.policy, self.source.id, commit=True)
        self.assertEqual(again.new, [])
        self.assertEqual(len(self.candidates()), 4)


class ApprovalTest(ExtractionCase):
    def setUp(self):
        super().setUp()
        run_extraction(self.policy, self.source.id, commit=True)
        self.by_line = {i.data["line"]: i for i in self.candidates()}

    def test_approval_creates_commitment_with_provenance(self):
        item = self.by_line[2]
        commitment = self.queue.approve(item.id)
        self.assertIsInstance(commitment, Commitment)
        stored = self.store.commitments()
        self.assertEqual([c.id for c in stored], [item.id])
        c = stored[0]
        self.assertTrue(c.is_approved)
        self.assertEqual(c.origin, Origin.RULE_DETECTED)
        self.assertEqual((c.source_id, c.source_path, c.source_root),
                         (self.source.id, "notes/plan.md", self.source.path))
        self.assertEqual((c.line, c.rule, c.source_text),
                         (2, "checkbox", "- [ ] Draft introduction due 2027-01-10"))
        self.assertEqual(c.source_hash, item.data["source_hash"])
        self.assertEqual((c.due, c.owner), ("2027-01-10", None))
        self.assertEqual(c.review_item_id, item.id)
        self.assertEqual(self.queue.get(item.id).commitment_id, c.id)
        self.assertEqual(len(self.store.context_records()), 2)  # no memory added

    def test_bare_deadline_needs_owner_supplied_next_action(self):
        item = self.by_line[5]
        with self.assertRaises(ReviewError):
            self.queue.approve(item.id)
        self.assertEqual(self.store.commitments(), [])
        c = self.queue.approve(item.id, next_action="Book a slot with the tutor")
        self.assertEqual((c.next_action, c.due), ("Book a slot with the tutor", "2027-02-14"))

    def test_existing_commitment_is_never_overwritten(self):
        c = self.queue.approve(self.by_line[2].id)
        clash = Commitment(id=c.id, title="other", next_action="other", source_id="s")
        clash.approve()
        with self.assertRaises(ApprovalRequired):
            self.store.save_commitment(clash)
        self.assertEqual(self.store.commitments()[0].title, c.title)

    def test_reject_writes_no_commitment(self):
        self.queue.reject(self.by_line[6].id)
        self.assertEqual(self.store.commitments(), [])


class ExtractCliTest(ExtractionCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stderr(err):
            code = cli.main(["--data-dir", str(self.data_dir), *argv], out=out)
        return code, out.getvalue(), err.getvalue()

    def test_preview_is_default_and_reports_counts_and_skips(self):
        code, out, _ = self.run_cli("extract", str(self.fixture_root))
        self.assertEqual(code, 0)
        self.assertIn("Extraction preview (dry run)", out)
        self.assertIn("files read: 1", out)
        self.assertIn("candidates found: 4", out)
        self.assertIn("README.md  [not approved as memory", out)
        self.assertIn("notes/leaked.md  [withheld by the safety scanner", out)
        self.assertIn("Nothing was queued", out)
        self.assertEqual(self.candidates(), [])

    def test_commit_flag_queues_and_approve_with_next_action(self):
        code, out, _ = self.run_cli("extract", str(self.fixture_root), "--commit")
        self.assertIn("Queued 4 candidate(s)", out)
        code, out, _ = self.run_cli("queue", "list")
        self.assertIn("candidate", out)
        self.assertIn("owner unassigned", out)
        deadline = next(i for i in self.candidates() if i.data["line"] == 5)
        code, _, err = self.run_cli("queue", "approve", deadline.id[:8])
        self.assertEqual(code, 2)
        self.assertIn("--next-action", err)
        code, out, _ = self.run_cli("queue", "approve", deadline.id[:8],
                                    "--next-action", "Book a slot")
        self.assertIn("saved as commitment", out)
        code, out, _ = self.run_cli("commitments")
        self.assertIn("Book a slot", out)

    def test_permissions_enforced(self):
        self.run_cli("mode", "off")
        code, _, err = self.run_cli("extract", str(self.fixture_root))
        self.assertEqual(code, 2)
        self.assertIn("Secretary mode is off", err)
        self.run_cli("mode", "on")
        code, _, err = self.run_cli("extract", str(self.tmp))
        self.assertEqual(code, 2)
        self.assertIn("not an approved source", err)
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                cli.main(["--data-dir", str(self.data_dir), "extract"], out=io.StringIO())
