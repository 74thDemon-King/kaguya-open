"""Reviewed project facts: rules, read gates, review, duplicates, deletion, mapping, answers."""

import ast
import builtins
import io
import json
import re
from datetime import date
from pathlib import Path
from unittest import mock

from kaguya import ask, cli
from kaguya.audit import EventType
from kaguya.briefing import briefing_from_store
from kaguya.errors import (ApprovalRequired, ConfirmationRequired, ReviewError, SecretaryModeOff,
                           SourceNotApproved)
from kaguya.facts import (MAX_EXCERPT, FactBook, FactError, extract_facts, run_facts)
from kaguya.indexer import run_index
from kaguya.models import FactState, ItemKind, ProjectFact, QueueStatus
from kaguya.projects import ProjectBook

from .helpers import FAKE_AWS_KEY, FixtureCase

TODAY = date(2027, 1, 10)
STATUS_MD = (
    "# Northstar\n"                             # 1
    "\n"                                         # 2
    "Status: pilot running in two teams\n"       # 3
    "- **Decision:** use the small room\n"       # 4
    "## Blockers\n"                              # 5
    "- Waiting for ethics approval\n"            # 6
    "- [ ] TODO call the dean\n"                 # 7
    "## Next milestones\n"                       # 8
    "1. Pilot report in March\n"                 # 9
    "Plan: three sessions, then a review\n"      # 10
    "GOAL: shorter meetings\n"                   # 11
)
EXPECTED = [(3, "status"), (4, "decision"), (6, "blocker"), (9, "milestone"), (10, "plan"),
            (11, "goal")]
REF = re.compile(r"\[[^\[\]]+:\d+ · approved \d{4}-\d{2}-\d{2}(?: · [^\[\]]+)? · "
                 r"(?:fact|commitment) [0-9a-f]{8}\]")


def facts_in(text):
    return [(c.line, c.category, c.rule, c.text) for c in extract_facts(text)]


# --- the rules (pure) ----------------------------------------------------------------------

class MarkerRuleTest(FixtureCase):
    def test_each_marker_category(self):
        cases = {
            "Status: pilot running": ("status", "pilot running"),
            "Current status: on hold": ("status", "on hold"),
            "Project status: green": ("status", "green"),
            "Decision: use the small room": ("decision", "use the small room"),
            "Decided: weekly sessions": ("decision", "weekly sessions"),
            "Blocker: no ethics approval": ("blocker", "no ethics approval"),
            "Blocked by: the IT ticket": ("blocker", "the IT ticket"),
            "Milestone: pilot report": ("milestone", "pilot report"),
            "Next milestone: launch": ("milestone", "launch"),
            "Plan: three sessions": ("plan", "three sessions"),
            "Goal: shorter meetings": ("goal", "shorter meetings"),
            "Goals: fewer meetings": ("goal", "fewer meetings"),
        }
        for line, (category, text) in cases.items():
            with self.subTest(line=line):
                self.assertEqual(facts_in(line + "\n"),
                                 [(1, category, f"marker:{category}", text)])

    def test_marker_forms(self):
        for line in ("- Status: x", "* **Status:** x", "1. Status: x", "## Status: x",
                     "__Status__: x", "STATUS: x", "  - Status:   x  "):
            with self.subTest(line=line):
                self.assertEqual(facts_in(line + "\n"), [(1, "status", "marker:status", "x")])

    def test_excerpt_is_the_exact_line(self):
        raw = "  - **Decision:** use the *small* room  "
        (c,) = extract_facts(raw + "\n")
        self.assertEqual(c.excerpt, raw)  # never rewritten or summarised
        self.assertEqual(c.text, "use the *small* room")
        self.assertEqual(c.confidence, 0.85)


class HeadingRuleTest(FixtureCase):
    def test_each_heading_category(self):
        for heading, category in (("Status", "status"), ("Decision log", "decision"),
                                  ("Key decisions", "decision"), ("Open blockers", "blocker"),
                                  ("Next milestones", "milestone"), ("Project plan", "plan"),
                                  ("Goals", "goal"), ("**Blockers:**", "blocker")):
            with self.subTest(heading=heading):
                text = f"### {heading}\n- first\n2. second\n"
                self.assertEqual(facts_in(text),
                                 [(2, category, f"heading:{category}", "first"),
                                  (3, category, f"heading:{category}", "second")])

    def test_single_line_paragraph_under_a_heading(self):
        (c,) = extract_facts("## Status\nPilot running in two teams.\n\nLater prose.\n")
        self.assertEqual((c.line, c.category, c.rule, c.confidence),
                         (2, "status", "heading:status", 0.7))

    def test_section_ends_at_next_heading_or_prose(self):
        text = ("## Blockers\n- ethics\n## Notes\n- not a blocker\n"
                "## Goals\nWe want this.\nAnd that.\n- after prose\n")
        self.assertEqual(facts_in(text), [(2, "blocker", "heading:blocker", "ethics")])


class ConservativeTest(FixtureCase):
    def test_non_matches(self):
        text = "\n".join([
            "status: lowercase labels are config, not facts",
            "The status: of this sentence is prose",
            "We decided to use the small room.",          # prose: no inference
            "Statuses: not a label",
            "Status:",                                    # no text
            "Status - pilot",                             # no colon
            "## Status update",                           # not an exact category heading
            "- under a non-category heading",
            "## Notes",
            "- random item",
            "## Blockers",
            "- [ ] a task, not a fact",
            "- TODO: a task, not a fact",
            "| Status: in a table |",
            "```",
            "Decision: inside a code fence",
            "```",
            "    Goal: indented code",
            "> Plan: a quotation",
            "Plan: " + "x" * MAX_EXCERPT,                 # too long: never truncated
        ]) + "\n"
        self.assertEqual(facts_in(text), [])

    def test_front_matter_is_skipped(self):
        self.assertEqual(facts_in("---\nStatus: draft\n---\nGoal: real\n"),
                         [(4, "goal", "marker:goal", "real")])


# --- runs against a temporary fixture source --------------------------------------------------

class FactCase(FixtureCase):
    def setUp(self):
        super().setUp()
        self.write("notes/status.md", STATUS_MD)
        self.write("README.md", "Status: README is not approved\n")
        self.write("src/app.py", "Status: not markdown\n")
        self.policy.set_secretary_mode(True)
        self.source = self.approve_fixture()
        run_index(self.policy, self.source.id, commit=True)
        self.approve_file("notes/status.md")
        self.approve_file("src/app.py")
        self.book = FactBook(self.policy)
        self.projects = ProjectBook(self.policy)

    def approve_file(self, path):
        item = next(i for i in self.queue.list() if i.path == path and i.kind == ItemKind.FILE)
        return self.queue.approve(item.id)

    def proposals(self, status=QueueStatus.OPEN):
        return sorted((i for i in self.store.queue_items()
                       if i.kind == ItemKind.FACT and i.status in status),
                      key=lambda i: i.data["line"])

    def queue_all(self):
        return run_facts(self.policy, self.source.id, commit=True)

    def approve_all(self):
        self.queue_all()
        return [self.queue.approve(i.id) for i in self.proposals()]

    def change_file(self, text):
        self.write("notes/status.md", text)
        run_index(self.policy, self.source.id, commit=True)
        self.approve_file("notes/status.md")

    def events(self, event_type):
        return [e for e in self.store.audit.read_all() if e.event_type == event_type]


class ReadGateTest(FactCase):
    def opened(self, commit=False):
        opened, real_open = [], builtins.open

        def spy(path, *args, **kwargs):
            opened.append(str(path))
            return real_open(path, *args, **kwargs)

        with mock.patch("kaguya.extraction.open", spy, create=True):
            report = run_facts(self.policy, self.source.id, commit=commit)
        return report, [p for p in opened if p.startswith(str(self.fixture_root))]

    def test_only_approved_markdown_is_read(self):
        report, opened = self.opened()
        self.assertEqual(opened, [str(self.fixture_root / "notes/status.md")])
        self.assertEqual([f.path for f in report.read], ["notes/status.md"])
        self.assertIn("not approved as memory", report.skipped["README.md"])
        self.assertEqual([(c.line, c.category) for c in report.read[0].facts], EXPECTED)

    def test_changed_file_is_not_used_until_its_new_version_is_approved(self):
        same_size = STATUS_MD.replace("small room", "large room")
        self.assertEqual(len(same_size), len(STATUS_MD))
        self.write("notes/status.md", same_size)
        report, opened = self.opened(commit=True)
        self.assertEqual(report.read, [])
        self.assertIn("changed since it was approved", report.skipped["notes/status.md"])
        self.assertEqual(self.proposals(), [])
        self.write("notes/status.md", STATUS_MD + "Goal: more\n")  # different size: not opened
        report, opened = self.opened()
        self.assertEqual(opened, [])
        self.assertIn("changed since it was approved", report.skipped["notes/status.md"])

    def test_secretary_mode_disabled_source_and_secrets(self):
        self.policy.set_secretary_mode(False)
        with self.assertRaises(SecretaryModeOff):
            run_facts(self.policy, self.source.id)
        self.policy.set_secretary_mode(True)
        self.policy.set_enabled(self.source.id, False)
        with self.assertRaises(SourceNotApproved):
            run_facts(self.policy, self.source.id)
        self.policy.set_enabled(self.source.id, True)
        report = run_facts(self.policy, self.source.id,
                           scanner=mock.Mock(scan=mock.Mock(return_value=["aws_access_key"])))
        self.assertEqual(report.read, [])  # a flagged file is never used
        self.assertIn("fails the secrets scan", report.skipped["notes/status.md"])

    def test_preview_writes_nothing_but_its_audit_entry(self):
        before = {n: (self.data_dir / n).read_bytes() for n in self.data_files()
                  if n not in ("audit.jsonl", ".lock")}
        report = run_facts(self.policy, self.source.id)
        self.assertEqual(len(report.new), 6)
        after = {n: (self.data_dir / n).read_bytes() for n in self.data_files()
                 if n not in ("audit.jsonl", ".lock")}
        self.assertEqual(before, after)
        self.assertFalse((self.data_dir / "facts.json").exists())
        self.assertEqual(len(self.events(EventType.FACT_PREVIEW)), 1)


class ReviewTest(FactCase):
    def test_candidates_enter_the_review_queue_not_storage(self):
        report = self.queue_all()
        items = self.proposals()
        self.assertEqual([(i.data["line"], i.data["category"]) for i in items], EXPECTED)
        self.assertEqual(self.store.facts(), [])  # nothing stored without approval
        d = items[0].data
        self.assertEqual(d["excerpt"], "Status: pilot running in two teams")
        self.assertEqual(d["source_hash"], report.read[0].source_hash)
        self.assertIn("not stored until you approve it", d["label"])
        audit = self.events(EventType.FACT_RUN)[0]
        self.assertNotIn("pilot running", json.dumps(audit.details))  # never excerpts

    def test_approval_stores_the_fact_with_full_provenance(self):
        item = self.queue_all().new[0]
        fact = self.queue.approve(item.id)
        self.assertIsInstance(fact, ProjectFact)
        stored = self.store.facts()[0]
        self.assertEqual(stored.to_dict(), fact.to_dict())
        self.assertEqual((stored.id, stored.category, stored.source_path, stored.line),
                         (item.id, "status", "notes/status.md", 3))
        self.assertEqual(stored.excerpt, "Status: pilot running in two teams")
        self.assertEqual(stored.rule, "marker:status")
        self.assertEqual(stored.source_hash, item.data["source_hash"])
        self.assertTrue(stored.approved_at)
        self.assertEqual((stored.state, stored.schema_version), (FactState.ACTIVE, 1))
        self.assertIsNone(stored.project_id)  # no project maps the source
        self.assertEqual(self.queue.get(item.id).fact_id, fact.id)
        with self.assertRaises(ReviewError):
            self.queue.approve(item.id, "a next action")  # already decided

    def test_next_action_is_refused_for_a_fact(self):
        item = self.queue_all().new[0]
        with self.assertRaises(ReviewError):
            self.queue.approve(item.id, "do something")
        self.assertEqual(self.store.facts(), [])

    def test_store_refuses_unapproved_or_unprovenanced_facts(self):
        f = ProjectFact(category="status", excerpt="Status: x", text="x",
                        source_id=self.source.id, source_path="notes/status.md", line=3,
                        rule="marker:status", confidence=0.85, source_hash="ab" * 32)
        with self.assertRaises(ApprovalRequired):
            self.store.save_fact(f)
        f.approve()
        f.excerpt = ""
        with self.assertRaises(ApprovalRequired):
            self.store.save_fact(f)
        self.assertEqual(self.store.facts(), [])

    def test_rejection_is_remembered_for_this_file_version_and_rule(self):
        self.queue_all()
        rejected = self.proposals()[0]
        self.queue.reject(rejected.id)
        report = self.queue_all()
        self.assertEqual(report.new, [])
        self.assertIn(("notes/status.md", 3, "you rejected it for this version of the file"),
                      report.duplicates)
        # a new version of the file may propose it again, for a fresh decision
        self.change_file(STATUS_MD + "\nMore notes.\n")
        report = self.queue_all()
        self.assertEqual([(i.data["line"], i.data["category"]) for i in report.new],
                         [(3, "status")])

    def test_duplicates_are_never_proposed_twice(self):
        self.queue_all()
        self.assertEqual(self.queue_all().new, [])  # pending
        for i in self.proposals():
            self.queue.approve(i.id)
        self.change_file(STATUS_MD + "\nMore notes.\n")
        report = self.queue_all()
        self.assertEqual(report.new, [])  # approved facts, even at a new file version
        self.assertTrue(all(why == "already an approved fact" for _, _, why in report.duplicates))
        self.change_file("Status: same\nStatus: same\n")
        report = self.queue_all()
        self.assertEqual([i.data["line"] for i in report.new], [1])
        self.assertIn(("notes/status.md", 2, "same text as line 1"), report.duplicates)

    def test_approving_a_withdrawn_or_revoked_source_item_is_refused(self):
        self.queue_all()
        item = self.proposals()[0]
        self.policy.revoke_source(self.source.id)
        with self.assertRaises(ReviewError):
            self.queue.approve(item.id)
        self.assertEqual(self.store.facts(), [])


class LifecycleTest(FactCase):
    def test_delete_needs_confirmation_and_leaves_a_tombstone(self):
        fact = self.approve_all()[0]
        with self.assertRaises(ConfirmationRequired):
            self.book.delete(fact.id)
        self.assertEqual(self.events(EventType.FACT_REFUSED)[-1].details["action"], "delete")
        self.assertEqual(self.store.facts()[0].excerpt, fact.excerpt)  # untouched
        details = self.book.delete(fact.id, confirmed=True, reason="wrong")
        tomb = next(f for f in self.store.facts() if f.id == fact.id)
        self.assertEqual(tomb.state, FactState.DELETED)
        self.assertEqual((tomb.excerpt, tomb.text, tomb.source_path, tomb.line, tomb.source_hash),
                         ("", "", "", 0, ""))
        self.assertEqual((tomb.fingerprint, tomb.category, tomb.rule, tomb.approved_at),
                         (fact.fingerprint, fact.category, fact.rule, fact.approved_at))
        self.assertTrue(tomb.deleted_at)
        self.assertEqual(tomb.history, [])
        # the approved queue item held the excerpt too: it is removed
        self.assertNotIn(fact.id, [i.id for i in self.store.queue_items()])
        event = self.events(EventType.FACT_DELETED)[-1]
        self.assertEqual(event.details["record_sha256"], details["record_sha256"])
        self.assertEqual(len(details["record_sha256"]), 64)
        self.assertNotIn("pilot running", json.dumps(event.details))
        self.assertNotIn("pilot running", (self.data_dir / "facts.json").read_text())
        # never proposed again
        report = self.queue_all()
        self.assertIn(("notes/status.md", 3, "deleted by you"), report.duplicates)

    def test_provenance_can_never_be_edited(self):
        fact = self.approve_all()[0]
        for name, value in (("excerpt", "Status: rewritten"), ("line", 99),
                            ("source_path", "other.md"), ("source_hash", "0" * 64)):
            edited = ProjectFact.from_dict(fact.to_dict())
            setattr(edited, name, value)
            with self.subTest(field=name), self.assertRaises(ApprovalRequired):
                self.store.replace_fact(edited)
        self.assertEqual(self.store.facts()[0].to_dict(), fact.to_dict())

    def test_retire_and_restore(self):
        fact = self.approve_all()[0]
        with self.assertRaises(FactError):
            self.book.retire(fact.id, "")
        retired = self.book.retire(fact.id, "the pilot ended")
        self.assertEqual((retired.state, retired.retired_reason),
                         (FactState.RETIRED, "the pilot ended"))
        self.assertEqual(retired.excerpt, fact.excerpt)  # provenance kept
        r = ask.respond(self.policy, f"status of {self.source_name()}", on=TODAY)
        self.assertNotIn("pilot running", r["answer"])
        restored = self.book.restore(fact.id)
        self.assertEqual(restored.state, FactState.ACTIVE)
        self.assertEqual([e.details["action"] for e in self.events(EventType.FACT_CHANGED)],
                         ["retire", "restore"])

    def source_name(self):
        return self.fixture_root.name


class ProjectMappingTest(FactCase):
    def test_project_is_recorded_only_from_the_explicit_mapping(self):
        p = self.projects.add("Northstar", [self.source.id])
        fact = self.approve_all()[0]
        self.assertEqual(fact.project_id, p.id)

    def test_unmapped_and_shared_sources_stay_source_level(self):
        self.projects.add("Unrelated", [])
        fact = self.approve_all()[0]
        self.assertIsNone(fact.project_id)
        self.store.facts()  # and a source mapped to two projects records neither
        self.projects.add("A", [self.source.id])
        self.projects.add("B", [self.source.id])
        self.change_file("Goal: a shared goal\n")
        self.queue_all()
        goal = self.queue.approve(self.proposals()[0].id)
        self.assertIsNone(goal.project_id)

    def test_a_folder_is_never_assumed_to_belong_to_a_project(self):
        self.projects.add(self.fixture_root.name, [])  # same name as the folder, not mapped
        self.approve_all()
        r = ask.respond(self.policy, f"what is the status of {self.fixture_root.name}?", on=TODAY)
        self.assertEqual(r["answer"], f"I have no approved status facts for "
                                      f"{self.fixture_root.name}.")
        self.assertEqual(r["evidence"], [])

    def test_unmapped_source_answers_as_source_level_context(self):
        self.approve_all()
        r = ask.respond(self.policy, f"what is the status of {self.fixture_root.name}?", on=TODAY)
        self.assertIn("source-level context", " ".join(r["context"]))
        self.assertIn("pilot running in two teams", r["answer"])

    def test_mapping_is_current_and_project_rules_are_unchanged(self):
        p = self.projects.add("Northstar", [self.source.id])
        self.approve_all()
        r = ask.respond(self.policy, "what is blocking Northstar?", on=TODAY)
        self.assertIn("Waiting for ethics approval", r["answer"])
        self.projects.set_sources(p.id, [])
        r = ask.respond(self.policy, "what is blocking Northstar?", on=TODAY)
        self.assertNotIn("ethics", r["answer"])


# --- grounded answers ---------------------------------------------------------------------------

class AnswerTest(FactCase):
    def setUp(self):
        super().setUp()
        self.p = self.projects.add("Northstar", [self.source.id], "Pilot")

    def ask(self, text, context_id=None):
        r = ask.respond(self.policy, text, context_id, on=TODAY)
        for e in r["evidence"]:  # every reference names a path, a line and an approval
            self.assertTrue(e["path"] and e["line"] and e["approval"].startswith("approved "), e)
        return r

    def assert_grounded(self, r):
        """Every fact text in an answer or context line carries a compact reference."""
        texts = {f.text for f in self.store.facts()}
        for line in [r["answer"]] + r["context"]:
            for t in texts:
                if t in line:
                    self.assertRegex(line, REF, line)

    def test_each_question_is_answered_with_provenance(self):
        self.approve_all()
        cases = {
            "Where are we with Northstar?": "pilot running in two teams",
            "What is the status of Northstar?": "pilot running in two teams",
            "What decisions have we made about Northstar?": "use the small room",
            "What is blocking Northstar?": "Waiting for ethics approval",
            "What are the next milestones for Northstar?": "Pilot report in March",
            "What is the plan for Northstar?": "three sessions, then a review",
            "What are the goals for Northstar?": "shorter meetings",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                r = self.ask(text)
                self.assertEqual(r["kind"], "answer")
                self.assertIn(expected, " ".join([r["answer"]] + r["context"]))
                self.assertTrue(r["evidence"])
                self.assert_grounded(r)
                self.assertRegex(r["answer"] + " ".join(r["context"]),
                                 r"notes/status\.md:\d+ · approved ")

    def test_raw_excerpts_only_in_details(self):
        self.approve_all()
        r = self.ask("What decisions have we made about Northstar?")
        self.assertNotIn("**Decision:**", r["answer"] + " ".join(r["context"]))
        self.assertIn("- **Decision:** use the small room", " ".join(r["details"]))

    def test_absent_evidence_is_said_plainly(self):
        r = self.ask("What decisions have we made about Northstar?")
        self.assertEqual(r["answer"], "I have no approved decisions for Northstar.")
        self.assertEqual(r["evidence"], [])
        r = self.ask("What is blocking Northstar?")
        self.assertEqual(r["answer"], "I have no approved blockers for Northstar, and no "
                                      "approved commitment is waiting on anything.")
        r = self.ask("Where are we with Northstar?")
        self.assertEqual(r["context"][0], "No approved status fact.")

    def test_pending_proposals_are_counted_never_used(self):
        self.queue_all()
        r = self.ask("What is the status of Northstar?")
        self.assertEqual(r["answer"], "I have no approved status facts for Northstar.")
        self.assertNotIn("pilot running", json.dumps(r))
        self.assertIn("1 proposed status fact(s) await your review. I don't use them until "
                      "you approve them.", r["context"])

    def test_waiting_commitments_count_as_blockers_with_their_source(self):
        from kaguya.models import Commitment
        c = Commitment(title="Book room", next_action="ask facilities",
                       source_id=self.source.id, source_path="notes/status.md", line=7,
                       waiting_on="facilities")
        c.approve()
        self.store.save_commitment(c)
        r = self.ask("What is blocking Northstar?")
        self.assertIn(f"Book room (waiting on facilities) [notes/status.md:7 · approved",
                      " ".join(r["context"]))

    def test_where_did_this_come_from(self):
        fact = self.approve_all()[1]
        r = self.ask("Where did this come from?", context_id=fact.id)
        self.assertTrue(r["answer"].startswith("From notes/status.md line 4: a decision fact "
                                               "you approved on "), r["answer"])
        self.assertRegex(r["answer"], REF)
        self.assertIn("Excerpt: - **Decision:** use the small room", r["details"])
        r = self.ask("where does the small room come from?")
        self.assertTrue(r["answer"].startswith("From notes/status.md line 4"))
        r = self.ask("Where did this come from?")
        self.assertEqual(r["kind"], "clarification")
        self.book.delete(fact.id, confirmed=True)
        r = self.ask(f"where did {fact.id[:8]} come from?")
        self.assertIn("was deleted by you", r["answer"])
        self.assertNotIn("small room", json.dumps(r))

    def test_changed_file_is_flagged_in_the_reference(self):
        self.approve_all()
        self.change_file(STATUS_MD + "\nMore.\n")
        r = self.ask("What is the status of Northstar?")
        self.assertIn("· file changed since ·", r["answer"])

    def test_unknown_and_unsupported_questions_refuse_to_guess(self):
        self.approve_all()
        r = self.ask("What is the status of Lantern?")
        self.assertEqual(r["answer"], "I don't know a project called \"lantern\".")
        self.assertEqual(r["evidence"], [])
        for text in ("who owns Northstar?", "summarise Northstar for me",
                     "how many people use Northstar?"):
            with self.subTest(text=text):
                r = self.ask(text)
                self.assertEqual(r["kind"], "unknown")
                self.assertEqual(r["answer"], "I can't answer that yet, and I won't guess.")
        r = self.ask("what is the budget for Northstar?")  # a project: no title search
        self.assertEqual((r["kind"], r["answer"]),
                         ("unknown", "I can't answer that about Northstar yet, and I won't "
                                     "guess."))
        self.assertEqual(r["evidence"], [])
        r = self.ask("where does the weather come from?")
        self.assertEqual(r["answer"], "I have no approved fact or commitment matching "
                                      "\"the weather\".")

    def test_focus_words_still_mean_focus(self):
        r = self.ask("what's my plan for today?")
        self.assertNotIn("project called", r["answer"])

    def test_asking_writes_nothing(self):
        self.approve_all()
        before = {n: (self.data_dir / n).read_bytes() for n in self.data_files()
                  if n != ".lock"}
        for text in ("Where are we with Northstar?", "What is blocking Northstar?",
                     "Where did this come from?"):
            self.ask(text, context_id=self.store.facts()[0].id)
        briefing_from_store(self.store, TODAY, 7, 3)
        after = {n: (self.data_dir / n).read_bytes() for n in self.data_files() if n != ".lock"}
        self.assertEqual(before, after)


class BriefingTest(FactCase):
    def test_blockers_and_status_with_provenance_and_no_excerpt(self):
        self.approve_all()
        self.change_file(STATUS_MD + "Status: second\n")
        self.queue_all()  # one new proposal stays pending
        b = briefing_from_store(self.store, TODAY, 7, 3)
        self.assertEqual([(line.reason, line.source) for line in b.facts],
                         [("approved blocker fact", "notes/status.md:6"),
                          ("approved status fact", "notes/status.md:3")])
        self.assertTrue(all(line.label.startswith("approved 2") for line in b.facts))
        self.assertEqual(b.facts_awaiting_review, 1)
        d = json.dumps(b.to_dict())
        self.assertNotIn("**", d)
        self.assertNotIn("Status: pilot", d)  # the raw excerpt is not shown
        out = io.StringIO()
        cli.main(["--data-dir", str(self.data_dir), "brief", "--date", "2027-01-10"], out=out)
        text = out.getvalue()
        self.assertIn("Project context: approved blockers and status (2)", text)
        self.assertIn("blocker: Waiting for ethics approval  [notes/status.md:6 · approved ", text)
        self.assertIn("Also 1 proposed fact(s) awaiting review", text)

    def test_no_facts_no_section(self):
        out = io.StringIO()
        cli.main(["--data-dir", str(self.data_dir), "brief", "--date", "2027-01-10"], out=out)
        self.assertNotIn("Project context", out.getvalue())


class CliTest(FactCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stderr", err), mock.patch("sys.stdin", io.StringIO("")):
            code = cli.main(["--data-dir", str(self.data_dir), *argv], out=out)
        return code, out.getvalue(), err.getvalue()

    def test_scan_preview_queue_list_show_delete(self):
        code, out, _ = self.run_cli("fact", "scan", str(self.fixture_root))
        self.assertEqual(code, 0)
        self.assertIn("Nothing was queued or saved", out)
        self.assertEqual(self.proposals(), [])
        self.run_cli("fact", "scan", str(self.fixture_root), "--commit")
        item = self.proposals()[0]
        code, out, _ = self.run_cli("queue", "approve", item.id[:8])
        self.assertIn("stored fact", out)
        code, out, _ = self.run_cli("fact", "list")
        self.assertRegex(out, REF)
        self.assertNotIn("Status: pilot", out)  # the list shows provenance, not excerpts
        code, out, _ = self.run_cli("fact", "show", item.id[:8])
        self.assertIn("excerpt: Status: pilot running in two teams", out)
        code, out, err = self.run_cli("fact", "delete", item.id[:8])
        self.assertEqual(code, 2)  # not confirmed: refused
        self.assertEqual(self.store.facts()[0].state, FactState.ACTIVE)
        code, out, _ = self.run_cli("fact", "delete", item.id[:8], "--yes")
        self.assertIn("content-free tombstone", out)
        code, out, _ = self.run_cli("ask", "what is the status of " + self.fixture_root.name)
        self.assertIn("I have no approved status facts", out)

    def test_queue_reject_says_it_is_remembered(self):
        self.queue_all()
        code, out, _ = self.run_cli("queue", "reject", self.proposals()[0].id[:8])
        self.assertIn("not be proposed again for this version of the file", out)


class InvariantTest(FixtureCase):
    def test_fact_modules_import_no_network_or_model_code(self):
        root = Path(__file__).resolve().parent.parent / "kaguya"
        forbidden = {"socket", "ssl", "http", "urllib", "requests", "subprocess", "asyncio",
                     "multiprocessing", "webbrowser"}
        for name in ("facts.py", "ask.py", "briefing.py", "review.py"):
            tree = ast.parse((root / name).read_text())
            for node in ast.walk(tree):
                mods = ([a.name for a in node.names] if isinstance(node, ast.Import) else
                        [node.module or ""] if isinstance(node, ast.ImportFrom)
                        and node.level == 0 else [])
                for m in mods:
                    self.assertNotIn(m.split(".")[0], forbidden, f"{name}: {m}")

    def test_secret_bearing_fixture_is_never_proposed(self):
        self.write("notes/leaked.md", f"Status: key {FAKE_AWS_KEY}\n")
        self.policy.set_secretary_mode(True)
        source = self.approve_fixture()
        run_index(self.policy, source.id, commit=True)  # withheld at index time
        report = run_facts(self.policy, source.id, commit=True)
        self.assertNotIn(FAKE_AWS_KEY, json.dumps([i.to_dict() for i in self.store.queue_items()]))
        self.assertEqual(report.new, [])


class DesktopTest(FactCase):
    def test_review_card_detail_and_approval_through_the_shared_rules(self):
        from kaguya import actions, views
        self.queue_all()
        cards = [c for c in views.review(self.policy)["items"] if c["item_kind"] == "fact"]
        self.assertEqual(cards[0]["title"], "Status: pilot running in two teams")
        self.assertEqual(cards[0]["source"], "notes/status.md:3")
        self.assertEqual(views.today(self.policy, TODAY)["review"]["facts"], 6)
        item = self.proposals()[0]
        detail = views.detail(self.policy, "queue", item.id, TODAY)
        self.assertEqual(detail["evidence"]["excerpt"], "Status: pilot running in two teams")
        approve = next(a for a in detail["actions"] if a["action"] == "approve")
        self.assertEqual(approve["inputs"], [])  # no next action for a fact
        r = actions.perform(self.policy, "queue", item.id, "approve", {}, None)
        self.assertFalse(r.done)  # needs confirmation first: nothing stored
        self.assertIn("(Status: pilot running in two teams)? This stores the exact line from "
                      "notes/status.md:3", r.needs_confirmation["prompt"])
        self.assertEqual(self.store.facts(), [])
        r = actions.perform(self.policy, "queue", item.id, "approve", {}, "yes")
        self.assertTrue(r.done, r.message)
        self.assertIn("stored fact", r.message)
        self.assertEqual(len(self.store.facts()), 1)
