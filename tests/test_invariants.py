"""Foundation safety invariants (Milestone 1, updated for Milestone 1b)."""

import ast
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from kaguya.audit import AuditLog, EventType, Outcome
from kaguya.errors import (
    ApprovalRequired,
    AuditIntegrityError,
    PathExcluded,
    SecretaryModeOff,
    SourceNotApproved,
    UnsafeOverride,
    UnsafeSource,
)
from kaguya.indexer import run_index, scan_source
from kaguya.models import Commitment, ContextRecord
from kaguya.safety import is_excluded

from .helpers import EXCLUDED, INDEXED, WITHHELD, FixtureCase, paths_with


class DefaultConfigurationTest(FixtureCase):
    def test_default_configuration_has_zero_approved_sources(self):
        self.assertEqual(self.store.load_config()["sources"], [])
        self.assertEqual(self.policy.sources(), [])

    def test_default_secretary_mode_is_off(self):
        self.assertFalse(self.policy.secretary_mode)

    def test_loading_defaults_writes_nothing(self):
        self.store.load_config()
        self.queue.list()
        self.assertEqual(self.data_files(), [])


class ExplicitApprovalTest(FixtureCase):
    def setUp(self):
        super().setUp()
        self.policy.set_secretary_mode(True)

    def test_unapproved_path_is_refused(self):
        with self.assertRaises(SourceNotApproved):
            self.policy.check_read(str(self.fixture_root / "README.md"))

    def test_unknown_source_cannot_be_indexed(self):
        with mock.patch("kaguya.indexer.os.walk") as walk:
            with self.assertRaises(SourceNotApproved):
                run_index(self.policy, "not-a-source-id")
            walk.assert_not_called()

    def test_sibling_path_with_shared_prefix_is_not_approved(self):
        self.approve_fixture()
        with self.assertRaises(SourceNotApproved):
            self.policy.check_read(str(self.fixture_root) + "_other/file.md")

    def test_disabled_source_is_not_indexed(self):
        source = self.approve_fixture()
        self.policy.set_enabled(source.id, False)
        with mock.patch("kaguya.indexer.os.walk") as walk:
            with self.assertRaises(SourceNotApproved):
                run_index(self.policy, source.id)
            walk.assert_not_called()

    def test_revoked_source_is_not_indexed(self):
        source = self.approve_fixture()
        self.policy.revoke_source(source.id)
        with self.assertRaises(SourceNotApproved):
            run_index(self.policy, source.id)

    def test_approving_a_source_reads_nothing(self):
        with mock.patch("kaguya.indexer.os.walk") as walk, \
                mock.patch("os.listdir") as listdir, mock.patch("os.scandir") as scandir:
            self.approve_fixture()
            walk.assert_not_called()
            listdir.assert_not_called()
            scandir.assert_not_called()

    def test_broad_or_locked_folders_cannot_be_approved(self):
        for path in ("/", "/Users", str(Path.home()), "~/Library/Application Support",
                     str(self.fixture_root / "keys" / ".ssh"), str(self.tmp / "missing")):
            with self.subTest(path=path):
                with self.assertRaises(UnsafeSource):
                    self.policy.approve_source(path)
        self.assertEqual(self.policy.sources(), [])

    def test_approved_enabled_source_is_scanned(self):
        source = self.approve_fixture()
        scan = scan_source(self.policy, source.id)
        self.assertEqual(sorted(scan.files), paths_with(INDEXED))
        self.assertEqual(sorted(scan.withheld), paths_with(WITHHELD))


class ExclusionTest(FixtureCase):
    def setUp(self):
        super().setUp()
        self.policy.set_secretary_mode(True)
        self.source = self.approve_fixture()

    def test_excluded_files_are_not_indexed(self):
        scan = scan_source(self.policy, self.source.id)
        for rel in paths_with(EXCLUDED):
            self.assertNotIn(rel, scan.files)
            self.assertNotIn(rel, scan.withheld)

    def test_excluded_files_are_rejected_by_read_gate(self):
        for rel in paths_with(EXCLUDED):
            with self.subTest(rel=rel):
                with self.assertRaises(PathExcluded):
                    self.policy.check_read(str(self.fixture_root / rel))

    def test_locked_exclusions(self):
        for rel in [".env", ".env.production", "app/.env", "prod.env", "key.pem", "tls.key",
                    "id_rsa", "id_rsa.pub", "credentials.json", "client_secret.json",
                    "secrets/x.md", "passwords.txt", "token", ".ssh/config", ".aws/creds",
                    ".git/HEAD", ".obsidian/plugins/x/data.json"]:
            with self.subTest(rel=rel):
                self.assertTrue(is_excluded(rel))
                self.assertTrue(is_excluded(rel, allow=[".*", "secrets", ".git"]))

    def test_default_exclusions(self):
        for rel in ["node_modules/a.js", "dist/x.js", "build/x", "target/x",
                    "__pycache__/m.pyc", ".DS_Store", ".github/ci.yml", "Thumbs.db"]:
            with self.subTest(rel=rel):
                self.assertTrue(is_excluded(rel))

    def test_refined_name_rules_do_not_exclude_prose_or_code(self):
        for rel in ["README.md", "src/tokenizer.py", "tokenizer/model.py",
                    "notes/secret-santa.md", "docs/password-policy.md", "environment.md"]:
            with self.subTest(rel=rel):
                self.assertFalse(is_excluded(rel))

    def test_allow_lifts_default_tier_only(self):
        self.assertFalse(is_excluded(".github/workflows/ci.yml", allow=[".github"]))
        self.assertTrue(is_excluded(".git/config", allow=[".github"]))
        self.policy.set_allow(self.source.id, [".github"])
        scan = scan_source(self.policy, self.source.id)
        self.assertIn(".github/workflows/ci.yml", scan.files)
        self.assertNotIn(".git/config", scan.files)

    def test_unsafe_allow_patterns_are_refused_and_audited(self):
        for pattern in (".env", "*", "**", ".ssh", "secrets", "keys/*.pem"):
            with self.subTest(pattern=pattern):
                with self.assertRaises(UnsafeOverride):
                    self.policy.set_allow(self.source.id, [pattern])
        self.assertEqual(self.policy.get(self.source.id).allow, [])
        self.assertEqual(self.store.audit.read_all()[-1].event_type, EventType.SOURCE_REFUSED)

    def test_source_specific_patterns(self):
        self.assertTrue(is_excluded("drafts/a.md", ["drafts"]))
        self.assertTrue(is_excluded("notes/private/a.md", ["notes/private/*"]))
        self.assertFalse(is_excluded("notes/public/a.md", ["notes/private/*"]))

    def test_symlink_out_of_source_is_skipped(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "elsewhere.md").write_text("outside\n")
        os.symlink(outside, self.fixture_root / "link_dir")
        os.symlink(outside / "elsewhere.md", self.fixture_root / "link_file.md")
        scan = scan_source(self.policy, self.source.id)
        self.assertFalse(any(p.startswith("link_") for p in scan.files))


class SecretaryModeTest(FixtureCase):
    def setUp(self):
        super().setUp()
        self.policy.set_secretary_mode(True)
        self.source = self.approve_fixture()
        self.policy.set_secretary_mode(False)

    def test_secretary_mode_off_prevents_source_reads(self):
        with mock.patch("kaguya.indexer.os.walk") as walk, \
                mock.patch("kaguya.indexer.os.stat") as stat, \
                mock.patch("kaguya.indexer.os.path.islink") as islink, \
                mock.patch("kaguya.indexer.open", create=True) as opener:
            for commit in (False, True):
                with self.assertRaises(SecretaryModeOff):
                    run_index(self.policy, self.source.id, commit=commit)
            with self.assertRaises(SecretaryModeOff):
                self.policy.check_read(str(self.fixture_root / "README.md"))
            for fn in (walk, stat, islink, opener):
                fn.assert_not_called()
        self.assertEqual(self.store.queue_items(), [])

    def test_refusal_is_audited(self):
        with self.assertRaises(SecretaryModeOff):
            run_index(self.policy, self.source.id)
        last = self.store.audit.read_all()[-1]
        self.assertEqual(last.event_type, EventType.READ_REFUSED)
        self.assertEqual(last.outcome, Outcome.REFUSED)

    def test_turning_mode_on_allows_reads(self):
        self.policy.set_secretary_mode(True)
        self.assertTrue(run_index(self.policy, self.source.id).scan.files)


class AuditLogTest(FixtureCase):
    def test_configuration_changes_are_audited(self):
        source = self.approve_fixture()
        self.policy.set_enabled(source.id, False)
        self.policy.set_exclusions(source.id, ["drafts"])
        self.policy.set_allow(source.id, [".github"])
        self.policy.set_secretary_mode(True)
        self.policy.revoke_source(source.id)
        events = self.store.audit.read_all()
        self.assertEqual(
            [e.event_type for e in events],
            [EventType.SOURCE_APPROVED, EventType.SOURCE_DISABLED,
             EventType.SOURCE_EXCLUSIONS_CHANGED, EventType.SOURCE_ALLOW_CHANGED,
             EventType.SECRETARY_MODE_ON, EventType.SOURCE_REVOKED],
        )
        for event in events:
            self.assertTrue(event.timestamp and event.event_type and event.source)
            self.assertEqual(event.outcome, Outcome.SUCCESS)
        self.assertEqual(events[0].source, source.path)

    def test_index_runs_and_previews_are_audited(self):
        self.policy.set_secretary_mode(True)
        source = self.approve_fixture()
        run_index(self.policy, source.id)
        run_index(self.policy, source.id, commit=True)
        types = [e.event_type for e in self.store.audit.read_all()]
        self.assertIn(EventType.INDEX_PREVIEW, types)
        self.assertIn(EventType.QUEUE_ADDED, types)
        self.assertEqual(types[-1], EventType.INDEX_RUN)

    def test_withheld_audit_details_contain_no_secret_text(self):
        self.policy.set_secretary_mode(True)
        run_index(self.policy, self.approve_fixture().id, commit=True)
        raw = self.store.audit.path.read_text()
        self.assertIn("notes/leaked.md", raw)
        self.assertNotIn("IOSFODNN7EXAMPLE", raw)

    def test_appending_preserves_existing_bytes(self):
        log = self.store.audit
        log.append("system.initialized", "system", Outcome.SUCCESS)
        log.append("x", "system", Outcome.SUCCESS)
        before = log.path.read_bytes()
        log.append("y", "system", Outcome.FAILURE)
        self.assertTrue(log.path.read_bytes().startswith(before))
        self.assertEqual(log.verify()[0], 3)

    def test_log_exposes_no_mutation_api(self):
        public = {n for n in dir(AuditLog) if not n.startswith("_")}
        self.assertEqual(public, {"append", "read_all", "tail", "verify"})

    def _write_three(self):
        log = self.store.audit
        for name in ("a", "b", "c"):
            log.append(name, "system", Outcome.SUCCESS)
        return log, log.path.read_text().splitlines()

    def test_edited_event_is_detected(self):
        log, lines = self._write_three()
        event = json.loads(lines[1])
        event["outcome"] = Outcome.REFUSED
        lines[1] = json.dumps(event, sort_keys=True)
        log.path.write_text("\n".join(lines) + "\n")
        with self.assertRaises(AuditIntegrityError):
            log.verify()

    def test_deleted_event_is_detected(self):
        log, lines = self._write_three()
        log.path.write_text("\n".join([lines[0], lines[2]]) + "\n")
        with self.assertRaises(AuditIntegrityError):
            log.verify()

    def test_reordered_events_are_detected(self):
        log, lines = self._write_three()
        log.path.write_text("\n".join([lines[1], lines[0], lines[2]]) + "\n")
        with self.assertRaises(AuditIntegrityError):
            log.verify()

    def test_corrupt_line_fails_closed(self):
        log, lines = self._write_three()
        log.path.write_text(lines[0] + "\n{not json\n")
        with self.assertRaises(AuditIntegrityError):
            log.append("d", "system", Outcome.SUCCESS)

    def test_tail_truncation_is_a_known_limitation(self):
        """Documents the limitation: dropping the newest event still verifies."""
        log, lines = self._write_three()
        _, head_before = log.verify()
        log.path.write_text("\n".join(lines[:2]) + "\n")
        count, head_after = log.verify()
        self.assertEqual(count, 2)
        self.assertNotEqual(head_before, head_after)  # detectable only via a saved head


class ApprovalGatedPersistenceTest(FixtureCase):
    def _record(self):
        return ContextRecord(source_id="s1", path="README.md")

    def _commitment(self, **kwargs):
        kwargs.setdefault("title", "Send draft")
        kwargs.setdefault("next_action", "Open draft and finish section 2")
        kwargs.setdefault("source_id", "s1")
        return Commitment(**kwargs)

    def test_pending_context_record_is_not_persisted(self):
        with self.assertRaises(ApprovalRequired):
            self.store.save_context_record(self._record())
        self.assertNotIn("context_records.json", self.data_files())

    def test_rejected_context_record_is_not_persisted(self):
        record = self._record()
        record.reject()
        with self.assertRaises(ApprovalRequired):
            self.store.save_context_record(record)
        self.assertEqual(self.store.context_records(), [])

    def test_status_without_approval_time_is_not_enough(self):
        record = self._record()
        record.status = "approved"
        with self.assertRaises(ApprovalRequired):
            self.store.save_context_record(record)

    def test_context_record_without_provenance_is_refused(self):
        record = ContextRecord(source_id="", path="")
        record.approve()
        with self.assertRaises(ApprovalRequired):
            self.store.save_context_record(record)

    def test_approved_context_record_is_persisted(self):
        record = self._record()
        record.approve()
        self.store.save_context_record(record)
        self.assertEqual([r.id for r in self.store.context_records()], [record.id])

    def test_pending_commitment_is_not_persisted(self):
        with self.assertRaises(ApprovalRequired):
            self.store.save_commitment(self._commitment())
        self.assertNotIn("commitments.json", self.data_files())

    def test_commitment_needs_source_and_next_action(self):
        for kwargs in ({"source_id": None}, {"next_action": "  "}):
            with self.subTest(**kwargs):
                commitment = self._commitment(**kwargs)
                commitment.approve()
                with self.assertRaises(ApprovalRequired):
                    self.store.save_commitment(commitment)
        self.assertEqual(self.store.commitments(), [])

    def test_approved_commitment_is_persisted(self):
        commitment = self._commitment()
        commitment.approve()
        self.store.save_commitment(commitment)
        self.assertEqual([c.id for c in self.store.commitments()], [commitment.id])

    def test_indexing_persists_no_memory(self):
        self.policy.set_secretary_mode(True)
        source = self.approve_fixture()
        run_index(self.policy, source.id, commit=True)
        files = self.data_files()
        self.assertNotIn("context_records.json", files)
        self.assertNotIn("commitments.json", files)


class NoNetworkTest(unittest.TestCase):
    FORBIDDEN = {
        "socket", "ssl", "http", "urllib", "ftplib", "smtplib", "poplib",
        "imaplib", "telnetlib", "xmlrpc", "asyncio", "requests", "httpx",
        "subprocess", "webbrowser", "multiprocessing",
    }

    # Milestone 10: launcher.py alone may start a process, and only /usr/bin/open with a
    # validated argument list (tests/test_automation.LauncherTest checks how).
    PROCESS_EXEMPT = {"launcher.py": {"subprocess"}}

    def test_package_imports_no_network_modules(self):
        package = Path(__file__).resolve().parent.parent / "kaguya"
        for path in package.glob("*.py"):
            allowed = self.PROCESS_EXEMPT.get(path.name, set())
            tree = ast.parse(path.read_text(), filename=str(path))
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    names = [node.module or ""]
                for name in names:
                    with self.subTest(file=path.name, module=name):
                        self.assertNotIn(name.split(".")[0], self.FORBIDDEN - allowed)


if __name__ == "__main__":
    unittest.main()
