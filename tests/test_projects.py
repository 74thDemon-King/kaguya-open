"""Projects: created and changed only by explicit owner commands, always audited."""

import io
from contextlib import redirect_stderr

from kaguya import cli
from kaguya.audit import EventType
from kaguya.errors import KaguyaError, RecordNotFound
from kaguya.projects import ProjectBook, ProjectError

from .helpers import FixtureCase


class ProjectCase(FixtureCase):
    def setUp(self):
        super().setUp()
        self.policy.set_secretary_mode(True)
        self.source = self.approve_fixture()
        self.book = ProjectBook(self.policy)

    def events(self, kind):
        return [e for e in self.store.audit.read_all() if e.event_type == kind]


class ProjectBookTest(ProjectCase):
    def test_add_get_and_audit(self):
        p = self.book.add("  Northstar ", [self.source.id[:8]], "Pilot design")
        self.assertEqual((p.name, p.stage, p.source_ids),
                         ("Northstar", "Pilot design", [self.source.id]))
        for ref in (p.id, p.id[:6], "northstar"):
            self.assertEqual(self.book.get(ref).id, p.id)
        created = self.events(EventType.PROJECT_CREATED)
        self.assertEqual(created[-1].details["name"], "Northstar")

    def test_refusals(self):
        self.book.add("Northstar", [self.source.id])
        with self.assertRaises(ProjectError):
            self.book.add("northstar", [self.source.id])
        with self.assertRaises(ProjectError):
            self.book.add("   ", [])
        with self.assertRaises(KaguyaError):
            self.book.add("Other", [str(self.tmp / "not-approved")])
        with self.assertRaises(RecordNotFound):
            self.book.get("nope")
        self.assertEqual(len(self.book.list()), 1)

    def test_stage_and_sources_change_with_history(self):
        p = self.book.add("Northstar", [])
        self.book.set_stage("Northstar", "drafting")
        self.book.set_stage("Northstar", None)
        with self.assertRaises(ProjectError):
            self.book.set_stage("Northstar", "  ")  # nothing to change
        self.book.set_sources(p.id, [self.source.id])
        changes = [(e.details["field"], e.details["from"], e.details["to"])
                   for e in self.events(EventType.PROJECT_CHANGED)]
        self.assertEqual(changes, [("stage", None, "drafting"), ("stage", "drafting", None),
                                   ("source_ids", [], [self.source.id])])


class ProjectCliTest(ProjectCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stderr(err):
            code = cli.main(["--data-dir", str(self.data_dir), *argv], out=out)
        return code, out.getvalue(), err.getvalue()

    def test_project_commands(self):
        code, out, _ = self.run_cli("project")
        self.assertEqual(code, 0)
        self.assertIn("No projects yet", out)
        code, out, _ = self.run_cli("project", "add", "Northstar", "--source",
                                    self.source.id[:8], "--stage", "Pilot design")
        self.assertEqual(code, 0)
        self.assertIn("Created project", out)
        code, out, _ = self.run_cli("project", "stage", "Northstar", "none")
        self.assertIn("stage not set", out)
        code, out, _ = self.run_cli("project", "list")
        self.assertIn("Northstar  stage: not set", out)
        code, _, err = self.run_cli("project", "add", "Northstar")
        self.assertEqual(code, 2)
        self.assertIn("already exists", err)
        self.assertNotIn("Traceback", err)
