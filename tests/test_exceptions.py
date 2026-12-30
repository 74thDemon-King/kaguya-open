"""Hash-bound owner exceptions for scanner-flagged files."""

import hashlib

from kaguya.audit import EventType
from kaguya.errors import PathExcluded, SecretaryModeOff, SourceNotApproved, UnsafeOverride
from kaguya.indexer import run_index, scan_source
from kaguya.overrides import ExceptionRegistry

from .helpers import FAKE_AWS_KEY, FixtureCase

LEAKED = "notes/leaked.md"


class OwnerExceptionTest(FixtureCase):
    def setUp(self):
        super().setUp()
        self.policy.set_secretary_mode(True)
        self.source = self.approve_fixture()
        self.registry = ExceptionRegistry(self.policy)
        self.full = str(self.fixture_root / LEAKED)

    def sha(self, rel=LEAKED):
        return hashlib.sha256((self.fixture_root / rel).read_bytes()).hexdigest()

    def grant(self, sha=None, reason="documentation example key, not a real secret"):
        return self.registry.grant(self.full, sha or self.sha(), reason)

    def test_flagged_file_withheld_without_exception(self):
        self.assertIn(LEAKED, scan_source(self.policy, self.source.id).withheld)

    def test_exception_binds_path_and_exact_hash(self):
        record = self.grant(sha=self.sha()[:12])
        self.assertEqual(record.path, LEAKED)
        self.assertEqual(record.sha256, self.sha())  # full hash stored
        self.assertEqual(record.rules, ["aws-access-key-id"])
        scan = scan_source(self.policy, self.source.id)
        self.assertIn(LEAKED, scan.files)
        self.assertEqual(scan.files[LEAKED]["secrets_exception"], record.id)

    def test_exception_is_audited_with_reason(self):
        record = self.grant()
        event = self.store.audit.read_all()[-1]
        self.assertEqual(event.event_type, EventType.EXCEPTION_GRANTED)
        self.assertEqual(event.details["reason"], "documentation example key, not a real secret")
        self.assertEqual(event.details["sha256"], record.sha256)
        self.assertNotIn("IOSFODNN7EXAMPLE", self.store.audit.path.read_text())

    def test_changed_flagged_file_requires_reapproval(self):
        self.grant()
        run_index(self.policy, self.source.id, commit=True)
        self.write(LEAKED, f"new version {FAKE_AWS_KEY}\n")
        scan = scan_source(self.policy, self.source.id)
        self.assertNotIn(LEAKED, scan.files)
        self.assertIn("re-approved", scan.withheld[LEAKED]["reason"])
        # Re-approving the new version lets it back in.
        self.grant()
        self.assertIn(LEAKED, scan_source(self.policy, self.source.id).files)
        self.assertEqual(len(self.registry.list()), 1)  # replaced, not duplicated

    def test_stale_hash_is_refused(self):
        old = self.sha()
        self.write(LEAKED, f"edited {FAKE_AWS_KEY}\n")
        with self.assertRaises(UnsafeOverride):
            self.grant(sha=old)
        self.assertEqual(self.registry.list(), [])
        self.assertEqual(self.store.audit.read_all()[-1].event_type, EventType.EXCEPTION_REFUSED)

    def test_short_hash_and_missing_reason_are_refused(self):
        for kwargs in ({"sha": self.sha()[:8]}, {"reason": "  "}):
            with self.subTest(**kwargs):
                with self.assertRaises(UnsafeOverride):
                    self.grant(**kwargs)
        self.assertEqual(self.registry.list(), [])

    def test_clean_file_needs_no_exception(self):
        with self.assertRaises(UnsafeOverride):
            self.registry.grant(str(self.fixture_root / "README.md"), self.sha("README.md"), "x")

    def test_locked_locations_can_never_be_excepted(self):
        for rel in (".env", "config/.env.local", "keys/server.pem", "aws_credentials.json",
                    ".git/config"):
            with self.subTest(rel=rel):
                self.write(rel, f"{FAKE_AWS_KEY}\n")
                with self.assertRaises(UnsafeOverride):
                    self.registry.grant(str(self.fixture_root / rel), self.sha(rel), "please")
        self.assertEqual(self.registry.list(), [])

    def test_exception_does_not_lift_exclusions(self):
        self.write("private/key.md", f"{FAKE_AWS_KEY}\n")
        with self.assertRaises(PathExcluded):
            self.registry.grant(str(self.fixture_root / "private/key.md"),
                                self.sha("private/key.md"), "please")

    def test_grant_obeys_read_gates(self):
        self.policy.set_secretary_mode(False)
        with self.assertRaises(SecretaryModeOff):
            self.grant()
        self.policy.set_secretary_mode(True)
        with self.assertRaises(SourceNotApproved):
            self.registry.grant(str(self.tmp / "elsewhere.md"), "0" * 64, "x")
        self.policy.set_enabled(self.source.id, False)
        with self.assertRaises(SourceNotApproved):
            self.grant()

    def test_revoking_exception_withholds_again(self):
        record = self.grant()
        self.registry.revoke(record.id[:8], "no longer needed")
        self.assertIn(LEAKED, scan_source(self.policy, self.source.id).withheld)
        self.assertEqual(self.store.audit.read_all()[-1].event_type, EventType.EXCEPTION_REVOKED)

    def test_revoking_source_drops_its_exceptions(self):
        self.grant()
        self.policy.revoke_source(self.source.id)
        self.assertEqual(self.registry.list(), [])


class LockedLocationsTest(FixtureCase):
    LOCKED_DIRS = (".ssh", ".aws", ".gnupg", ".git", ".obsidian", ".docker", ".kube",
                   "Keychains", "secrets", "credentials")

    def test_locked_folders_cannot_be_approved(self):
        from kaguya.errors import UnsafeSource
        for name in self.LOCKED_DIRS:
            for rel in (name, f"{name}/nested"):
                folder = self.tmp / "home" / rel
                folder.mkdir(parents=True, exist_ok=True)
                with self.subTest(folder=rel):
                    with self.assertRaises(UnsafeSource):
                        self.policy.approve_source(str(folder))
        self.assertEqual(self.policy.sources(), [])

    def test_allow_cannot_open_locked_locations(self):
        source = self.approve_fixture()
        for pattern in (".ssh", ".git", ".env", ".obsidian", "*.pem", "secrets"):
            with self.subTest(pattern=pattern):
                with self.assertRaises(UnsafeOverride):
                    self.policy.set_allow(source.id, [pattern])

    def test_cli_refuses_locked_folder(self):
        import io
        from contextlib import redirect_stderr
        from kaguya import cli
        folder = self.tmp / "home" / ".aws"
        folder.mkdir(parents=True)
        err = io.StringIO()
        with redirect_stderr(err):
            code = cli.main(["--data-dir", str(self.data_dir), "source", "approve",
                             str(folder)], out=io.StringIO())
        self.assertEqual(code, 2)
        self.assertIn("locked location", err.getvalue())
