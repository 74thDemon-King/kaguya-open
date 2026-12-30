"""Milestone 8: planning and decision support, and the decisions it settled first.

Temporary fixtures only (tests/helpers.FixtureCase); no real source is read.
"""

import ast
import builtins
import io
import json
from contextlib import redirect_stderr
from datetime import timedelta
from pathlib import Path
from unittest import mock

from kaguya import cli
from kaguya.audit import EventType
from kaguya.briefing import briefing_from_store
from kaguya.commitments import CommitmentBook
from kaguya.extraction import run_extraction
from kaguya.indexer import run_index
from kaguya.models import CommitmentState as S
from kaguya.models import ItemKind
from kaguya.next_actions import EFFORTS, estimate_effort
from kaguya.planning import derive_plan, if_deferred, plan_lines
from kaguya.standing import DISABLED, Standing
from kaguya.state import derive_state

from .test_facts import STATUS_MD
from .test_intelligence import TODAY, IntelCase

KAGUYA = Path(__file__).resolve().parent.parent / "kaguya"
SOON = (TODAY + timedelta(days=2)).isoformat()
LATER = (TODAY + timedelta(days=20)).isoformat()


class PlanCase(IntelCase):
    def setUp(self):
        super().setUp()
        self.cbook = CommitmentBook(self.policy)

    def plan(self, on=TODAY):
        return derive_plan(self.ctx(on))

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stderr(err):
            code = cli.main(["--data-dir", str(self.data_dir), *argv], out=out)
        return code, out.getvalue(), err.getvalue()

    def candidate(self):
        return next(i for i in self.queue.list() if i.kind == ItemKind.CANDIDATE)

    def assert_cited(self, r):
        text = " ".join([r["answer"]] + r["context"] + r["details"])
        for e in r["evidence"]:
            where = f"{e['path']}:{e['line']}" if e["line"] else e["path"]
            self.assertIn(where, text)
            self.assertTrue(e["approval"].startswith("approved"), e)


# --- decision 1: durable suppression of rejected commitment candidates -------------------------

class CommitmentSuppressionTest(PlanCase):
    def reject(self):
        run_extraction(self.policy, self.source.id, commit=True)
        item = self.candidate()
        self.queue.reject(item.id)
        return item

    def test_rejection_writes_an_audited_record_without_the_excerpt(self):
        item = self.reject()
        (rec,) = self.store.suppressions()
        self.assertEqual((rec["kind"], rec["review_item_id"], rec["path"], rec["rule"]),
                         ("candidate", item.id, "notes/status.md", item.data["rule"]))
        self.assertEqual(rec["source_hash"], item.data["source_hash"])
        self.assertTrue(rec["root_key"] and rec["version_key"])
        raw = (self.data_dir / "suppressions.json").read_text()
        self.assertNotIn("dean", raw)
        (event,) = self.events(EventType.CANDIDATE_SUPPRESSED)
        self.assertEqual(event.details["review_item_id"], item.id)
        self.assertNotIn("dean", json.dumps(event.details))
        self.assertEqual(self.events(EventType.FACT_SUPPRESSED), [])
        self.store.audit.verify()

    def test_purge_does_not_forget_the_rejection(self):
        item = self.reject()
        self.queue.purge(confirmed=True)
        self.assertNotIn(item.id, [i.id for i in self.store.queue_items()])
        report = run_extraction(self.policy, self.source.id, commit=True)
        self.assertEqual(report.new, [])
        self.assertIn((item.path, item.data["line"], "you rejected it for this version of the file"),
                      report.duplicates)

    def test_a_changed_source_version_may_propose_it_again(self):
        self.reject()
        self.queue.purge(confirmed=True)
        self.change_file(STATUS_MD + "Note: an unrelated new line\n")
        report = run_extraction(self.policy, self.source.id, commit=False)
        self.assertEqual(len(report.new), 1)
        self.assertIn("dean", report.new[0].data["title"])

    def test_a_changed_version_may_propose_it_again_before_any_purge(self):
        self.reject()  # the rejected queue item is still there
        self.change_file(STATUS_MD + "Note: an unrelated new line\n")
        report = run_extraction(self.policy, self.source.id, commit=False)
        self.assertEqual(len(report.new), 1)
        self.assertIn("dean", report.new[0].data["title"])

    def test_a_rejection_covers_only_its_own_candidate(self):
        self.change_file("- [ ] TODO call the dean\n- [ ] TODO email the chair\n")
        run_extraction(self.policy, self.source.id, commit=True)
        items = {i.data["title"]: i for i in self.queue.list() if i.kind == ItemKind.CANDIDATE}
        self.assertEqual(len(items), 2)
        dean = next(i for t, i in items.items() if "dean" in t)
        chair = next(i for t, i in items.items() if "chair" in t)
        self.queue.reject(dean.id)
        self.queue.purge(confirmed=True)
        self.store.save_queue_items([i for i in self.store.queue_items() if i.id != chair.id])
        report = run_extraction(self.policy, self.source.id, commit=False)
        self.assertEqual([i.data["title"] for i in report.new], [chair.data["title"]])

    def test_fact_and_candidate_suppressions_are_kept_apart(self):
        from kaguya.suppression import suppressed_keys
        self.reject()
        self.assertTrue(suppressed_keys(self.store, "candidate"))
        self.assertFalse(suppressed_keys(self.store, "fact"))


# --- decision 2: deleted commitments stay deleted across revocation and re-approval -----------

class DeletedCommitmentTest(PlanCase):
    def test_deletion_survives_revocation_and_reapproval(self):
        run_extraction(self.policy, self.source.id, commit=True)
        c = self.queue.approve(self.candidate().id)
        self.cbook.delete(c.id, confirmed=True)
        tomb = next(x for x in self.store.commitments() if x.id == c.id)
        self.assertEqual(tomb.state, S.DELETED)
        self.assertTrue(tomb.root_key)
        self.assertNotIn("dean", json.dumps(tomb.to_dict()).lower().replace(tomb.root_key, ""))
        self.policy.revoke_source(self.source.id)
        new = self.approve_fixture()
        self.assertNotEqual(new.id, self.source.id)
        run_index(self.policy, new.id, commit=True)
        for i in self.queue.list():
            if i.kind == ItemKind.FILE and i.path == "notes/status.md":
                self.queue.approve(i.id)
        report = run_extraction(self.policy, new.id, commit=False)
        self.assertEqual(report.new, [])
        self.assertTrue(any(d[0] == "notes/status.md" for d in report.duplicates))

    def test_deletion_holds_when_the_file_changed_before_reapproval(self):
        run_extraction(self.policy, self.source.id, commit=True)
        c = self.queue.approve(self.candidate().id)
        self.cbook.delete(c.id, confirmed=True)
        self.policy.revoke_source(self.source.id)
        self.write("notes/status.md", STATUS_MD + "Note: an unrelated new line\n")
        new = self.approve_fixture()
        run_index(self.policy, new.id, commit=True)
        for i in self.queue.list():
            if i.kind == ItemKind.FILE and i.path == "notes/status.md":
                self.queue.approve(i.id)
        report = run_extraction(self.policy, new.id, commit=False)
        self.assertFalse([i for i in report.new if "dean" in i.data["title"]])
        self.assertIn(("notes/status.md", 7, "deleted by the owner"), report.duplicates)

    def test_the_key_does_not_depend_on_the_source_id(self):
        from kaguya.suppression import candidate_root_key
        a = candidate_root_key("/x/root", "notes/a.md", "marker:todo", "Call the dean")
        self.assertEqual(a, candidate_root_key("/x/root", "notes/a.md", "marker:todo",
                                               "call  the dean"))
        self.assertNotEqual(a, candidate_root_key("/x/root", "notes/a.md", "checkbox",
                                                  "call the dean"))


# --- decision 3: disabled sources are excluded until enabled again ---------------------------

class DisabledSourceTest(PlanCase):
    def setUp(self):
        super().setUp()
        self.facts = self.approve_all()
        self.c = self.add("Get budget", due=SOON)
        self.ids = {f.id for f in self.facts} | {self.c.id}

    def test_excluded_everywhere_while_disabled_and_retained(self):
        before = {n: (self.data_dir / n).read_bytes() for n in ("facts.json", "commitments.json")}
        self.policy.set_enabled(self.source.id, False)
        after = {n: (self.data_dir / n).read_bytes() for n in ("facts.json", "commitments.json")}
        self.assertEqual(before, after)  # retained for audit
        self.assertEqual(Standing(self.store).check(self.c), (False, DISABLED))
        ctx = self.ctx()
        self.assertEqual((ctx.facts, ctx.commitments), ([], []))
        self.assertEqual(ctx.disabled_source_ids, [self.source.id])
        self.assertEqual({e["id"] for e in ctx.excluded}, self.ids)
        self.assertTrue(all("disabled" in e["reason"] for e in ctx.excluded))
        st = derive_state(ctx)
        self.assertEqual(st.overall.value, "unknown")
        self.assertIn("revoked or disabled", " ".join(st.missing.reasons))
        self.assertTrue(all(not set(p.evidence_ids) & self.ids for p in self.derived()))
        plan = self.plan()
        self.assertEqual(plan.actions, [])
        self.assertIn("revoked or disabled", plan.no_action)
        b = briefing_from_store(self.store, TODAY, 7, 3)
        shown = ({line.id for lines in b.sections.values() for line in lines}
                 | {line.id for line in b.focus} | {line.id for line in b.facts}
                 | {line.id for line in b.planning})
        self.assertFalse(shown & self.ids)
        self.assertEqual(b.planning, [])
        r = self.ask("What should I do next on Northstar?")
        self.assertEqual(r["evidence"], [])
        self.assertTrue(r["answer"].startswith("I have no approved open commitment"))
        r = self.ask("What is the status of Northstar?")
        self.assertNotIn("pilot running", json.dumps(r))

    def test_enabling_again_restores_it(self):
        self.policy.set_enabled(self.source.id, False)
        self.policy.set_enabled(self.source.id, True)
        ctx = self.ctx()
        self.assertEqual(ctx.excluded, [])
        self.assertEqual([e.id for e in ctx.commitments], [self.c.id])
        self.assertEqual(self.plan().first.evidence[0].id, self.c.id)


# --- planning from approved context ------------------------------------------------------------

class PlanTest(PlanCase):
    def test_plan_is_built_from_approved_context_only(self):
        self.approve_all()
        run_extraction(self.policy, self.source.id, commit=True)  # a pending candidate
        c = self.add("Get budget", due=SOON)
        plan = self.plan()
        self.assertEqual([e.id for e in plan.open], [c.id])  # the pending one is not used
        self.assertEqual(plan.goal.evidence[0].obj.category, "milestone")
        self.assertEqual(plan.first.evidence[0].id, c.id)
        self.assertIn("notes/status.md:", plan.first.evidence[0].ref)
        self.assertTrue(plan.first.requires_confirmation)
        self.assertEqual(plan.first.state, "proposed")
        d = plan.to_dict()
        json.dumps(d)
        self.assertFalse(d["stored"])
        self.assertFalse(d["actions"][0]["stored"])
        self.assertEqual(d["project"]["label"], "Northstar")

    def test_dependency_ordering_and_the_unblocker_inherits_priority(self):
        a = self.add("Submit report", due=SOON)
        b = self.add("Collect data")  # no due date: alone it would rank lower
        other = self.add("Tidy notes", due=LATER)
        self.cbook.set_dependencies(a.id, [b.id])
        plan = self.plan()
        self.assertEqual(plan.first.evidence[0].id, b.id)
        self.assertEqual(plan.first.kind, "unblock")
        self.assertTrue(any(r.startswith("unblocks Submit report (priority ") for r in plan.first.reasons))
        self.assertEqual(plan.first.unblocks[0]["id"], a.id)
        subjects = [x.subject["id"] for x in plan.actions]
        self.assertNotIn(a.id, subjects)  # blocked work is never suggested itself
        self.assertLess(subjects.index(b.id), subjects.index(other.id))
        self.assertEqual(plan.dependencies[0]["depends_on"], b.id)

    def test_chains_that_cannot_move_are_held_with_the_reason(self):
        a = self.add("Submit report")
        b = self.add("Collect data")
        self.cbook.set_dependencies(a.id, [b.id])
        self.cbook.defer(b.id, "waiting for spring", LATER)
        plan = self.plan()
        self.assertEqual(plan.actions, [])
        held = {h["id"]: h["why"] for h in plan.held}
        self.assertEqual(held[a.id], "blocked: Collect data is deferred")
        self.assertTrue(held[b.id].startswith(f"deferred until {LATER}"))
        self.assertIn("every open commitment is deferred or blocked", plan.no_action)

    def test_a_dependency_cycle_is_held_not_suggested(self):
        a = self.add("Step one")
        b = self.add("Step two")
        self.cbook.set_dependencies(a.id, [b.id])
        from kaguya.commitments import LifecycleError
        with self.assertRaises(LifecycleError):  # refused at entry ...
            self.cbook.set_dependencies(b.id, [a.id])
        stored = next(x for x in self.store.commitments() if x.id == b.id)
        stored.depends_on = [a.id]  # ... but a stored cycle is still held, not suggested
        self.store.replace_commitment(stored)
        plan = self.plan()
        self.assertEqual(plan.actions, [])
        self.assertIn("cycle", plan.no_action)

    def test_waiting_work_becomes_one_follow_up_after_ready_work(self):
        self.add("Book room", waiting_on="Dana")
        self.add("Order snacks", waiting_on="dana")
        ready = self.add("Draft agenda", due=LATER)
        plan = self.plan()
        self.assertEqual([a.kind for a in plan.actions], ["do", "follow_up"])
        self.assertEqual(plan.first.evidence[0].id, ready.id)
        follow = plan.actions[1]
        self.assertEqual(len(follow.evidence), 2)
        self.assertTrue(follow.text.startswith("Follow up with Dana about"))
        self.assertIn("--clear", follow.command)

    def test_completed_deleted_deferred_and_revoked_work_is_excluded(self):
        done = self.add("Done thing")
        gone = self.add("Gone thing")
        later = self.add("Later thing")
        live = self.add("Live thing")
        self.cbook.complete(done.id, "done")
        self.cbook.delete(gone.id, confirmed=True)
        self.cbook.defer(later.id, "not now", LATER)
        plan = self.plan()
        self.assertEqual([a.subject["id"] for a in plan.actions], [live.id])
        self.assertEqual([h["id"] for h in plan.held], [later.id])
        self.policy.revoke_source(self.source.id)
        plan = self.plan()
        self.assertEqual((plan.actions, plan.open), ([], []))
        self.assertIn("revoked or disabled", plan.no_action)
        self.assertEqual(plan.excluded, 3)  # completed, deferred and live; kept stored

    def test_duplicates_merge_into_one_action_citing_both(self):
        a = self.add("Room for March", next_action="Email the office")
        b = self.add("Room for April", next_action="email the office.")
        plan = self.plan()
        self.assertEqual(len(plan.actions), 1)
        self.assertEqual({e.id for e in plan.first.evidence}, {a.id, b.id})
        self.assertTrue(any(r.startswith("also covers") for r in plan.first.reasons))

    def test_reasons_and_provenance_on_every_action(self):
        self.approve_all()
        self.add("Get budget", due=SOON)
        self.add("Book room", waiting_on="Dana")
        for a in self.plan().actions:
            self.assertTrue(a.reasons)
            self.assertTrue(a.refs)
            self.assertTrue(all("notes/status.md:" in r and "approved" in r for r in a.refs))
            self.assertTrue(a.command.startswith("kaguya commitment "))
            self.assertIn(a.effort, EFFORTS)

    def test_effort_categories_are_rule_estimates(self):
        self.assertEqual(estimate_effort("Email Dana about rooms")[0], "quick")
        self.assertEqual(estimate_effort("follow up with the chair")[0], "quick")
        self.assertEqual(estimate_effort("Write the pilot report")[0], "substantial")
        self.assertEqual(estimate_effort("Review the notes")[0], "moderate")
        self.assertIn("not a measurement", estimate_effort("Review the notes")[1])
        self.add("Get budget", next_action="Write the budget case")
        self.assertEqual(self.plan().first.effort, "substantial")

    def test_missing_information_and_confidence_cap(self):
        self.add("Get budget")  # no status, milestone or goal approved
        plan = self.plan()
        self.assertIn("no approved status fact", " ".join(plan.state.missing.reasons))
        self.assertNotEqual(plan.state.confidence.value, "high")
        self.assertLessEqual(plan.first.confidence, 0.7)
        self.assertTrue(any(r.startswith("confidence capped") for r in plan.first.reasons))
        r = self.ask("What should I do next on Northstar?")
        self.assertTrue(any(c.startswith("Uncertain: confidence in Northstar's state is "
                                         f"{plan.state.confidence.value}") for c in r["context"]),
                        r["context"])

    def test_conflicting_and_stale_evidence_lowers_confidence(self):
        self.change_file("Status: on track\nStatus: behind schedule\n")
        self.approve_all()
        self.add("Get budget")
        plan = self.plan()
        self.assertTrue(plan.state.conflicts.value)
        self.assertEqual(plan.state.confidence.value, "low")
        self.assertEqual(plan.first.confidence, 0.5)
        r = self.ask("What should I do next on Northstar?")
        self.assertTrue(any(c.startswith("Uncertain:") for c in r["context"]), r)

    def test_no_open_work_means_no_safe_action(self):
        self.approve_all()
        plan = self.plan()
        self.assertEqual(plan.actions, [])
        self.assertEqual(plan.no_action, "there are no approved open commitments")

    def test_ids_are_stable_for_the_same_situation(self):
        self.add("Get budget")
        self.assertEqual([a.id for a in self.plan().actions], [a.id for a in self.plan().actions])


# --- what happens if I defer this? -------------------------------------------------------------

class DeferTest(PlanCase):
    def test_consequences_are_direct_and_nothing_changes(self):
        a = self.add("Submit report", due=SOON)
        b = self.add("Collect data")
        self.add("Tidy notes", due=LATER)
        self.cbook.set_dependencies(a.id, [b.id])
        before = self.snapshot()
        ctx = self.ctx()
        states = [(e.id, e.obj.state) for e in ctx.commitments]
        out = if_deferred(ctx, b.id)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual([(e.id, e.obj.state) for e in ctx.commitments], states)  # caller's copy
        self.assertEqual(derive_plan(ctx).first.evidence[0].id, b.id)
        self.assertEqual(next(x for x in self.store.commitments() if x.id == b.id).state, S.OPEN)
        text = " ".join(out["consequences"])
        self.assertIn("no due date", text)
        self.assertIn("these stay blocked, because they depend on it: Submit report", text)
        self.assertIn("after deferring, the suggestion would be: next step for Tidy notes", text)
        self.assertEqual(out["command"], f"kaguya commitment defer {b.id[:8]} --reason TEXT "
                                         "--until YYYY-MM-DD")

    def test_already_inactive_work(self):
        c = self.add("Done thing")
        self.cbook.complete(c.id, "done")
        out = if_deferred(self.ctx(), c.id)
        self.assertIn("already completed", out["consequences"][0])
        self.assertEqual(if_deferred(self.ctx(), "nope"), {"found": False})


# --- grounded Ask ------------------------------------------------------------------------------

class DecisionAskTest(PlanCase):
    QUESTIONS = ("What should I do next on Northstar?", "What are my options for Northstar?",
                 "What is blocking the next step on Northstar?",
                 "What information is missing for Northstar?",
                 "Which task should I do first on Northstar, and why?",
                 "What happens if I defer Collect data?")

    def setUp(self):
        super().setUp()
        self.approve_all()
        self.a = self.add("Submit report", due=SOON)
        self.b = self.add("Collect data")
        self.cbook.set_dependencies(self.a.id, [self.b.id])
        self.add("Book room", waiting_on="Dana")

    def test_each_question_is_grounded_and_changes_nothing(self):
        before = self.snapshot()
        for q in self.QUESTIONS:
            with self.subTest(q=q):
                r = self.ask(q)
                self.assertEqual(r["kind"], "answer", r)
                self.assertTrue(r["evidence"], r)
                self.assert_cited(r)
        self.assertEqual(self.snapshot(), before)

    def test_answers(self):
        r = self.ask("What should I do next on Northstar?")
        self.assertTrue(r["answer"].startswith("Next on Northstar: next step for Collect data "
                                               "[notes/status.md:"), r["answer"])
        self.assertIn("unblocks Submit report", r["answer"])
        r = self.ask("What is blocking the next step on Northstar?")
        self.assertTrue(r["answer"].startswith("Submit report on Northstar cannot start until "
                                               "Collect data is done"), r["answer"])
        self.assertTrue(any(c.startswith("Approved blocker fact: Waiting for ethics approval")
                            for c in r["context"]))
        r = self.ask("What are my options for Northstar?")
        self.assertTrue(r["answer"].startswith("2 option(s) for Northstar"), r["answer"])
        r = self.ask("Which task should I do first on Northstar, and why?")
        self.assertTrue(r["answer"].startswith("Do this first on Northstar: next step for "
                                               "Collect data"), r["answer"])
        self.assertIn("Why:", r["answer"])
        r = self.ask("What happens if I defer Collect data?")
        self.assertTrue(r["answer"].startswith("If you defer Collect data"))
        self.assertIn("I don't predict how the work will go", " ".join(r["context"]))
        r = self.ask("What information is missing for Northstar?")
        self.assertIn("I won't fill these in", r["answer"])
        self.assertTrue(any(c.startswith("No due date on") for c in r["context"]))

    def test_without_a_project_it_uses_the_context_or_asks(self):
        r = self.ask("What is blocking the next step?")
        self.assertEqual(r["kind"], "clarification")
        self.assertEqual(r["options"][0]["request"],
                         "what is blocking the next step on Northstar?")
        r = self.ask("What is blocking the next step?", context_id=self.a.id)
        self.assertEqual(r["kind"], "answer")
        r = self.ask("What happens if I defer this?", context_id=self.b.id)
        self.assertTrue(r["answer"].startswith("If you defer Collect data"))

    def test_unknown_or_unsafe_cases_are_not_guessed(self):
        r = self.ask("What happens if I defer the moon landing?")
        self.assertTrue(r["answer"].startswith("I can't find an approved commitment"))
        self.assertEqual(r["evidence"], [])
        r = self.ask("What are my options for Nowhere?")
        self.assertTrue(r["answer"].startswith("I don't know a project called"))
        for c in self.cbook.list():
            if c.state in S.ACTIVE:
                self.cbook.defer(c.id, "later", LATER)
        r = self.ask("What should I do next on Northstar?")
        self.assertTrue(r["answer"].startswith("There is no safe next action for Northstar"))
        self.assertTrue(any(c.startswith("Held:") for c in r["context"]))


# --- proposals ---------------------------------------------------------------------------------

class PlanProposalTest(PlanCase):
    def test_proposals_name_a_command_and_change_nothing(self):
        self.approve_all()
        a = self.add("Submit report", due=(TODAY - timedelta(days=2)).isoformat())
        b = self.add("Collect data")
        self.cbook.set_dependencies(a.id, [b.id])
        before = self.snapshot()
        plan = self.plan()
        types = {p.type for p in plan.proposals}
        self.assertIn("choose_next_action", types)
        self.assertIn("defer_or_reprioritize", types)
        parser = cli.build_parser()
        for p in plan.proposals:
            self.assertTrue(p.requires_confirmation)
            self.assertEqual(p.state, "proposed")
            self.assertTrue(p.command or p.next_action)
        defer = next(p for p in plan.proposals if p.type == "defer_or_reprioritize")
        self.assertIn(f"kaguya commitment defer {a.id[:8]}", defer.command)
        parser.parse_args(["commitment", "defer", a.id[:8], "--reason", "x",
                           "--until", LATER])  # names a command that exists
        self.assertEqual(self.snapshot(), before)


# --- briefing and CLI --------------------------------------------------------------------------

class PlanOutputTest(PlanCase):
    def setUp(self):
        super().setUp()
        self.add("Submit report", due=SOON)
        self.projects.add("Quiet", [])

    def test_briefing_has_one_line_per_project_with_open_work(self):
        (line,) = briefing_from_store(self.store, TODAY, 7, 3).planning
        self.assertEqual((line.kind, line.title), ("plan", "Northstar"))
        self.assertEqual(line.next_action, "next step for Submit report")
        self.assertIn("notes/status.md:", line.source)
        self.assertTrue(any(n.startswith("missing:") for n in line.notes))
        d = briefing_from_store(self.store, TODAY, 7, 3).to_dict()
        self.assertEqual(d["planning"]["count"], 1)
        self.assertEqual(plan_lines(self.policy, TODAY)[0].id, self.plan().first.id)

    def test_brief_cli_shows_a_short_plan_section(self):
        code, out, _ = self.run_cli("brief", "--date", TODAY.isoformat())
        self.assertEqual(code, 0)
        section = out[out.index("Plan: one suggested next action"):]
        self.assertIn("Northstar: next step for Submit report  [notes/status.md:", section)
        self.assertIn("why: ", section)
        self.assertNotIn("     next: next step for Submit report", out)  # shown under Plan

    def test_plan_cli_text_and_json(self):
        code, out, _ = self.run_cli("plan", "Northstar", "--date", TODAY.isoformat())
        self.assertEqual(code, 0)
        for part in ("Plan for Northstar", "goal:", "status:", "open work: 1", "dependencies:",
                     "blockers:", "stale:", "conflicts:", "missing:",
                     "Next actions, in order", "why: ready", "notes/status.md:",
                     "via: kaguya commitment start", "(requires your confirmation)",
                     "Proposals"):
            self.assertIn(part, out)
        code, out, _ = self.run_cli("plan", "Northstar", "--json")
        data = json.loads(out)
        self.assertFalse(data["stored"])
        self.assertEqual(data["actions"][0]["text"], "next step for Submit report")
        self.assertIsNone(data["no_safe_action"])
        code, out, _ = self.run_cli("plan", "Quiet")
        self.assertIn("no safe next action: no sources are mapped", out)

    def test_plan_cli_writes_nothing_and_needs_no_secretary_mode(self):
        self.policy.set_secretary_mode(False)
        before = self.snapshot()
        opened = []
        real_open = builtins.open

        def spy(path, *a, **k):
            opened.append(str(path))
            return real_open(path, *a, **k)

        with mock.patch("builtins.open", spy):
            code, _, _ = self.run_cli("plan", "Northstar")
            self.ask("What are my options for Northstar?")
            briefing_from_store(self.store, TODAY, 7, 3)
        self.assertEqual(code, 0)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual([p for p in opened if p.startswith(str(self.fixture_root))], [])


class PlanBoundaryTest(PlanCase):
    def test_new_modules_import_no_network_or_model_code(self):
        banned = {"urllib", "http", "socket", "requests", "subprocess", "ssl", "asyncio"}
        for name in ("planning.py", "next_actions.py"):
            tree = ast.parse((KAGUYA / name).read_text())
            for node in ast.walk(tree):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    mods = [a.name for a in node.names] if isinstance(node, ast.Import) \
                        else [node.module or ""]
                    for m in mods:
                        self.assertNotIn(m.split(".")[0], banned, name)
