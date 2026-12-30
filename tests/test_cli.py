"""CLI behaviour and permission boundaries. Always uses a temporary data dir."""

import io
import os
from contextlib import redirect_stderr
from unittest import mock

from kaguya import cli

from .helpers import INDEXED, FixtureCase, paths_with


class CliTest(FixtureCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stderr(err):
            code = cli.main(["--data-dir", str(self.data_dir), *argv], out=out)
        return code, out.getvalue(), err.getvalue()

    def approve(self):
        return self.run_cli("source", "approve", str(self.fixture_root), "--exclude", "private")

    def test_fresh_status_shows_nothing_approved(self):
        code, out, _ = self.run_cli("status")
        self.assertEqual(code, 0)
        self.assertIn("secretary mode: off", out)
        self.assertIn("sources: 0", out)
        code, out, _ = self.run_cli("sources")
        self.assertIn("No approved sources.", out)

    def test_index_requires_an_approved_source(self):
        self.run_cli("mode", "on")
        code, _, err = self.run_cli("index", str(self.fixture_root))
        self.assertEqual(code, 2)
        self.assertIn("not an approved source", err)
        self.assertIn("kaguya source approve", err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(self.store.queue_items(), [])
        self.assertEqual(self.store.audit.read_all()[-1].event_type, "read.refused")

    def test_index_refused_with_secretary_mode_off(self):
        self.approve()
        with mock.patch("kaguya.indexer.os.walk") as walk:
            code, _, err = self.run_cli("index", str(self.fixture_root), "--commit")
            walk.assert_not_called()
        self.assertEqual(code, 2)
        self.assertIn("Secretary mode is off", err)

    def test_disabled_source_refused(self):
        self.approve()
        self.run_cli("mode", "on")
        self.run_cli("source", "disable", str(self.fixture_root))
        code, _, err = self.run_cli("index", str(self.fixture_root))
        self.assertEqual(code, 2)
        self.assertIn("disabled", err)

    def test_unsafe_approvals_refused(self):
        for argv in (["source", "approve", os.path.expanduser("~")],
                     ["source", "approve", "/"],
                     ["source", "approve", str(self.fixture_root), "--allow", ".env"]):
            with self.subTest(argv=argv):
                code, _, err = self.run_cli(*argv)
                self.assertEqual(code, 2)
                self.assertNotIn("Traceback", err)
        self.assertEqual(self.policy.sources(), [])

    def test_index_defaults_to_preview(self):
        self.approve()
        self.run_cli("mode", "on")
        code, out, _ = self.run_cli("index", str(self.fixture_root))
        self.assertEqual(code, 0)
        self.assertIn("Preview (dry run)", out)
        self.assertIn("Nothing was queued", out)
        self.assertIn("notes/leaked.md", out)  # listed as withheld
        self.assertNotIn("IOSFODNN7EXAMPLE", out)
        self.assertEqual(self.store.queue_items(), [])
        self.assertIsNone(self.store.snapshot(self.policy.sources()[0].id))

    def test_full_review_flow(self):
        self.approve()
        self.run_cli("mode", "on")
        code, out, _ = self.run_cli("index", str(self.fixture_root), "--commit")
        self.assertEqual(code, 0)
        self.assertIn(f"Queued {len(paths_with(INDEXED))} item(s)", out)

        items = {i.path: i.id for i in self.store.queue_items()}
        code, out, _ = self.run_cli("queue", "list")
        self.assertIn("README.md", out)

        code, out, _ = self.run_cli("queue", "approve", items["README.md"][:8])
        self.assertEqual(code, 0)
        self.run_cli("queue", "reject", items["src/app.py"][:8])
        self.run_cli("queue", "defer", items["notes/plan.md"][:8])
        records = self.store.context_records()
        self.assertEqual([r.path for r in records], ["README.md"])
        self.assertEqual(records[0].source_root, str(self.fixture_root))

        code, _, err = self.run_cli("queue", "approve", items["src/app.py"][:8])
        self.assertEqual(code, 2)
        self.assertIn("already rejected", err)

        code, out, _ = self.run_cli("audit", "-n", "50")
        for event in ("source.approved", "secretary_mode.on", "index.run",
                      "queue.approved", "queue.rejected", "queue.deferred"):
            self.assertIn(event, out)
        code, out, _ = self.run_cli("audit", "--verify")
        self.assertIn("Audit chain intact", out)
        for name in os.listdir(self.data_dir):
            mode = (self.data_dir / name).stat().st_mode & 0o777
            self.assertEqual(mode, 0o600, name)

    def test_mode_toggle(self):
        self.assertIn("on", self.run_cli("mode", "on")[1])
        self.assertIn("off", self.run_cli("mode", "off")[1])
        self.assertIn("off", self.run_cli("mode")[1])

    def test_unexpected_error_hides_traceback(self):
        self.approve()
        self.run_cli("mode", "on")
        with mock.patch("kaguya.cli.run_index", side_effect=ValueError("boom")), \
                mock.patch.dict(os.environ, {"KAGUYA_DEBUG": ""}):
            code, _, err = self.run_cli("index", str(self.fixture_root))
        self.assertEqual(code, 1)
        self.assertIn("unexpected error (ValueError)", err)
        self.assertNotIn("Traceback", err)
        self.assertNotIn("boom", err)

    def test_cli_never_indexes_without_an_explicit_path(self):
        code = None
        with redirect_stderr(io.StringIO()):
            try:
                cli.main(["--data-dir", str(self.data_dir), "index"], out=io.StringIO())
            except SystemExit as exc:
                code = exc.code
        self.assertEqual(code, 2)  # argparse: path is required
