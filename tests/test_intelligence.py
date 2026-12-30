"""Intelligence foundation: context layer, derived state, proposals, grounded Ask, briefing."""

import ast
import builtins
import io
import json
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from kaguya import ask, cli
from kaguya.briefing import briefing_from_store
from kaguya.context import build_context, context_for_project
from kaguya.facts import run_facts
from kaguya.indexer import run_index
from kaguya.models import Commitment, CommitmentState as S, FactState, ItemKind
from kaguya.proposals import TYPES, derive_proposals
from kaguya.state import STALE_DAYS, derive_state

from .test_facts import FactCase

TODAY = date.today()  # approvals use the real clock, so "recent" is relative to it


class IntelCase(FactCase):
    def setUp(self):
        super().setUp()
        self.project = self.projects.add("Northstar", [self.source.id], "Pilot")
        self.n = 100

    def add(self, title, **kw):
        self.n += 1
        kw.setdefault("next_action", f"next step for {title}")
        c = Commitment(title=title, source_id=self.source.id, source_path="notes/status.md",
                       line=self.n, source_text=f"TODO: {title}", rule="marker:todo", **kw)
        c.approve()
        self.store.save_commitment(c)
        return c

    def ctx(self, on=TODAY):
        return context_for_project(self.policy, self.projects.get(self.project.id), on)

    def state(self, on=TODAY):
        return derive_state(self.ctx(on))

    def derived(self, on=TODAY):
        ctx = self.ctx(on)
        return derive_proposals(ctx, derive_state(ctx))

    def ask(self, text, on=TODAY, context_id=None):
        return ask.respond(self.policy, text, context_id, on=on)

    def snapshot(self):
        return {n: (self.data_dir / n).read_bytes() for n in self.data_files() if n != ".lock"}

    def set_approved(self, fact, stamp):
        f = next(x for x in self.store.facts() if x.id == fact.id)
        f.approved_at = stamp
        self.store.replace_fact(f)  # approval time only: provenance cannot change

    def write_and_approve(self, rel, text):
        self.write(rel, text)
        run_index(self.policy, self.source.id, commit=True)
        self.approve_file(rel)


# --- context layer ----------------------------------------------------------------------------

class ContextTest(IntelCase):
    def test_assembles_only_approved_data_with_provenance(self):
        facts = self.approve_all()
        c = self.add("Revised agenda", due=(TODAY + timedelta(days=3)).isoformat())
        self.write_and_approve("notes/more.md", "Status: second file\n")
        run_facts(self.policy, self.source.id, commit=True)  # one pending fact proposal
        ctx = self.ctx()
        self.assertEqual(sorted(e.id for e in ctx.facts), sorted(f.id for f in facts))
        for e in ctx.facts:  # provenance and source version kept on every element
            f = e.obj
            self.assertEqual((e.path, e.line, e.version, e.source_id),
                             (f.source_path, f.line, f.source_hash, f.source_id))
            self.assertIn(f"{f.source_path}:{f.line} · approved ", e.ref)
        self.assertEqual([e.id for e in ctx.commitments], [c.id])
        self.assertIn(c.id, ctx.ranked)
        pending_facts = [e for e in ctx.pending if e.obj.kind == ItemKind.FACT]
        self.assertEqual(len(pending_facts), 1)
        self.assertTrue(all(e.approval == "pending review" for e in ctx.pending))
        self.assertNotIn(pending_facts[0].id, [e.id for e in ctx.facts])  # not evidence
        self.assertTrue(any(e.path == "notes/more.md" and e.notes == ["added"]
                            for e in ctx.changes))
        self.assertTrue(all(e.version for e in ctx.changes))
        json.dumps(ctx.to_dict())  # serialisable, without the stored objects

    def test_only_the_explicit_mapping_counts(self):
        self.approve_all()
        other = self.projects.add("Other", [])
        ctx = context_for_project(self.policy, other, TODAY)
        self.assertEqual((ctx.facts, ctx.commitments, ctx.changes), ([], [], []))
        self.assertEqual(ctx.excluded, [])  # not mapped is not the same as revoked

    def test_retired_facts_are_history_not_evidence(self):
        fact = self.approve_all()[0]
        self.book.retire(fact.id, "old")
        ctx = self.ctx()
        self.assertNotIn(fact.id, [e.id for e in ctx.facts])
        self.assertIn(fact.id, [e.id for e in ctx.retired])

    def test_revoked_sources_are_excluded_but_retained(self):
        self.approve_all()
        c = self.add("Revised agenda")
        stored = (self.data_dir / "facts.json").read_bytes()
        self.policy.revoke_source(self.source.id)
        ctx = self.ctx()
        self.assertEqual((ctx.facts, ctx.commitments), ([], []))
        self.assertEqual(ctx.revoked_source_ids, [self.source.id])
        self.assertEqual(len(ctx.excluded), 7)
        self.assertIn({"kind": "commitment", "id": c.id, "source_id": self.source.id,
                       "reason": "source no longer approved (revoked)"}, ctx.excluded)
        self.assertEqual((self.data_dir / "facts.json").read_bytes(), stored)  # kept for audit
        st = derive_state(ctx)
        self.assertEqual(st.overall.value, "unknown")
        self.assertIn("every mapped source has been revoked", st.missing.reasons)


# --- state rules --------------------------------------------------------------------------------

class StateRuleTest(IntelCase):
    def test_no_evidence_is_unknown_never_invented(self):
        st = self.state()
        self.assertEqual(st.overall.value, "unknown")
        self.assertEqual(st.overall.reasons, ["not enough evidence: no approved facts or "
                                              "commitments"])
        self.assertEqual((st.status.value, st.focus.value), ("unknown", "unknown"))
        self.assertEqual(st.confidence.value, "low")
        self.assertIn("no approved status fact", st.missing.reasons)

    def test_every_field_has_a_reason_and_cited_evidence(self):
        self.approve_all()
        self.add("Revised agenda")
        st = self.state()
        for name in st.FIELDS:
            f = getattr(st, name)
            with self.subTest(field=name):
                self.assertTrue(f.reasons)
                for e in f.evidence:
                    self.assertTrue(e.ref.startswith("[") and "approved" in e.ref or
                                    "pending review" in e.ref)
        self.assertEqual(st.status.value, "pilot running in two teams")
        self.assertEqual(st.focus.value, "Pilot report in March")  # milestone before goal

    def test_overdue_raises_urgency(self):
        self.add("Late report", due=(TODAY - timedelta(days=2)).isoformat())
        st = self.state()
        self.assertEqual((st.overdue.value, st.urgency.value, st.overall.value),
                         (1, "high", "at risk"))
        self.add("Soon", due=(TODAY + timedelta(days=1)).isoformat())
        self.assertEqual(self.state().urgency.value, "high")  # overdue wins

    def test_blockers_mark_the_project_blocked(self):
        self.add("Late report", due=(TODAY - timedelta(days=2)).isoformat())
        self.approve_all()  # includes an approved blocker fact
        st = self.state()
        self.assertEqual(st.overall.value, "blocked")  # blocked outranks at risk
        self.assertEqual(st.overall.reasons, ["approved blocker: Waiting for ethics approval"])

    def test_open_dependency_blocks_and_completed_dependency_does_not(self):
        dep = self.add("Get budget")
        c = self.add("Book venue", depends_on=[dep.id])
        st = self.state()
        self.assertEqual(st.overall.value, "blocked")
        self.assertEqual([e.id for e in st.blockers.evidence], [c.id])
        self.assertIn("Book venue is blocked by Get budget (open)", st.blockers.reasons)
        self.book_complete(dep.id)
        st = self.state()
        self.assertEqual(st.blockers.value, 0)
        self.assertNotEqual(st.overall.value, "blocked")

    def book_complete(self, cid):
        from kaguya.commitments import CommitmentBook
        CommitmentBook(self.policy).complete(cid, "done")

    def test_waiting_is_reported_not_blocked(self):
        self.add("Book room", waiting_on="facilities")
        st = self.state()
        self.assertEqual(st.waiting.value, 1)
        self.assertEqual(st.blockers.value, 0)

    def test_completed_commitment_counts_as_progress(self):
        c = self.add("Draft agenda")
        self.book_complete(c.id)
        st = self.state()
        self.assertEqual([e.id for e in st.progress.evidence], [c.id])
        st = self.state(on=TODAY + timedelta(days=30))
        self.assertEqual(st.progress.value, 0)  # outside the recent window

    def test_newer_status_supersedes_older_and_keeps_history(self):
        older = self.approve_all()[0]
        self.write_and_approve("notes/later.md", "Status: pilot finished\n")
        run_facts(self.policy, self.source.id, commit=True)
        newer = self.queue.approve(next(i.id for i in self.queue.list()
                                        if i.kind == ItemKind.FACT))
        self.set_approved(older, "2000-01-01T00:00:00+00:00")
        st = self.state()
        self.assertEqual(st.status.value, "pilot finished")
        self.assertEqual([e.id for e in st.superseded], [older.id])
        self.assertIn("supersedes 1 older approved status fact(s)", st.status.reasons[1])
        self.assertEqual(next(f for f in self.store.facts() if f.id == older.id).state,
                         FactState.ACTIVE)  # history preserved, nothing retired
        self.assertEqual(st.conflicts.value, 0)
        self.assertEqual(newer.state, FactState.ACTIVE)

    def test_same_version_statuses_conflict(self):
        self.change_file("Status: on track\nStatus: behind schedule\n")
        self.approve_all()
        st = self.state()
        self.assertEqual(st.conflicts.value, 1)
        self.assertEqual(st.status.value, "conflicting")
        self.assertEqual(st.confidence.value, "low")
        self.assertEqual(len(st.conflict_list[0].evidence), 2)

    def test_approval_order_against_file_order_conflicts(self):
        self.change_file("Status: first view\n")                     # observed first
        self.write_and_approve("notes/other.md", "Status: draft\n")
        self.write_and_approve("notes/other.md", "Status: second view\n")  # observed later
        facts = self.approve_all()
        a = next(f for f in facts if f.text == "first view")
        b = next(f for f in facts if f.text == "second view")
        self.set_approved(b, "2000-01-01T00:00:00+00:00")  # a is approved later than b
        st = self.state()
        self.assertEqual(st.conflicts.value, 1, st.conflicts.reasons)
        self.assertEqual(st.conflict_list[0].kind, "approval order")
        self.assertEqual({e.id for e in st.conflict_list[0].evidence}, {a.id, b.id})
        self.assertEqual(st.status.value, "conflicting")
        self.assertEqual(st.stale.value, 0)  # both come from the latest approved versions

    def test_stale_by_file_change_and_by_age(self):
        self.approve_all()
        st = self.state(on=TODAY + timedelta(days=STALE_DAYS + 5))
        self.assertIn("current status was approved", st.stale.reasons[0])
        self.assertEqual(st.confidence.value, "medium")
        self.change_file(STATUS_CHANGED)
        st = self.state()
        self.assertTrue(any("file changed since" in r for r in st.stale.reasons))

    def test_deriving_state_writes_nothing(self):
        self.approve_all()
        self.add("Late", due=(TODAY - timedelta(days=1)).isoformat())
        before, events = self.snapshot(), len(self.store.audit.read_all())
        self.state()
        self.derived()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.store.audit.read_all()), events)


STATUS_CHANGED = "Status: pilot running in two teams\n\nEdited later.\n"


# --- proposals -----------------------------------------------------------------------------------

class ProposalTest(IntelCase):
    def test_contents_of_every_proposal(self):
        self.approve_all()
        dep = self.add("Get budget")
        self.add("Book venue", depends_on=[dep.id])
        self.add("Book room", waiting_on="facilities")
        ps = self.derived(on=TODAY + timedelta(days=STALE_DAYS + 5))
        types = [p.type for p in ps]
        self.assertEqual(types, sorted(types, key=TYPES.index))
        for p in ps:
            with self.subTest(p=p.type):
                d = p.to_dict()
                self.assertEqual(set(d), {"id", "type", "subject", "explanation", "evidence",
                                          "evidence_ids", "confidence", "next_action", "command",
                                          "requires_confirmation", "state", "stored"})
                self.assertIn(p.type, TYPES)
                self.assertTrue(p.explanation and p.next_action)
                self.assertTrue(0 < p.confidence <= 1)
                self.assertTrue(p.requires_confirmation)
                self.assertEqual((p.state, d["stored"]), ("proposed", False))
                self.assertIn(p.subject["kind"], ("project", "commitment", "fact"))
        unblock = [p for p in ps if p.type == "unblock_dependency"]
        self.assertEqual(sorted(p.subject["label"] for p in unblock),
                         ["Book room", "Book venue", "Waiting for ethics approval"])
        self.assertIn("update_stale_status", types)
        nxt = next(p for p in ps if p.type == "choose_next_action")
        self.assertEqual(nxt.subject["id"], dep.id)  # the venue is blocked; the budget is not
        self.assertEqual(nxt.next_action, "next step for Get budget.")
        self.assertTrue(nxt.refs[0].startswith("[notes/status.md:"))

    def test_conflict_and_missing_proposals(self):
        self.change_file("Status: on track\nStatus: behind schedule\n")
        self.approve_all()
        ps = self.derived()
        conflict = next(p for p in ps if p.type == "review_conflict")
        self.assertEqual(len(conflict.evidence), 2)
        self.assertIn("kaguya fact retire", conflict.command)
        missing = [p.explanation for p in ps if p.type == "clarify_missing"]
        self.assertIn("There is no approved milestone or goal for Northstar.", missing)

    def test_no_sources_means_clarify_the_mapping(self):
        empty = self.projects.add("Empty", [])
        ctx = context_for_project(self.policy, empty, TODAY)
        ps = derive_proposals(ctx, derive_state(ctx))
        self.assertEqual([p.type for p in ps], ["clarify_missing"])
        self.assertIn("project sources", ps[0].command)

    def test_blocked_work_is_never_the_next_action_even_when_overridden(self):
        from kaguya.commitments import CommitmentBook
        dep = self.add("Get budget")
        venue = self.add("Book venue", depends_on=[dep.id])
        CommitmentBook(self.policy).override_priority(venue.id, "critical", "board asked")
        nxt = next(p for p in self.derived() if p.type == "choose_next_action")
        self.assertEqual(nxt.subject["id"], dep.id)

    def test_ids_are_deterministic(self):
        self.approve_all()
        self.add("Get budget")
        self.assertEqual([p.id for p in self.derived()], [p.id for p in self.derived()])

    def test_proposals_never_modify_anything_or_read_sources(self):
        self.approve_all()
        dep = self.add("Get budget")
        self.add("Book venue", depends_on=[dep.id])
        before = self.snapshot()
        opened, real_open = [], builtins.open

        def spy(path, *a, **k):
            opened.append(str(path))
            return real_open(path, *a, **k)

        with mock.patch("builtins.open", spy):
            ps = self.derived()
            self.ask("what should I do next on Northstar?")
        self.assertTrue(ps)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual([p for p in opened if p.startswith(str(self.fixture_root))], [])
        self.assertEqual(len(self.store.facts()), 6)
        self.assertEqual(self.store.commitments()[0].to_dict()["state"], S.OPEN)


# --- grounded Ask -------------------------------------------------------------------------------

class IntelligenceAskTest(IntelCase):
    QUESTIONS = ("What is the current state of Northstar?", "What is blocking Northstar?",
                 "What changed recently in Northstar?", "What should I do next on Northstar?",
                 "What is uncertain about Northstar?", "Are there conflicts in Northstar?")

    def assert_cited(self, r):
        text = " ".join([r["answer"]] + r["context"] + r["details"])
        for e in r["evidence"]:
            where = f"{e['path']}:{e['line']}" if e["line"] else e["path"]
            self.assertIn(where, text)
            self.assertTrue(e["approval"].startswith("approved"), e)

    def test_each_question_is_grounded(self):
        self.approve_all()
        self.add("Get budget")
        done = self.add("Draft agenda")
        from kaguya.commitments import CommitmentBook
        CommitmentBook(self.policy).complete(done.id, "done")
        for q in self.QUESTIONS:
            with self.subTest(q=q):
                r = self.ask(q)
                self.assertEqual(r["kind"], "answer")
                self.assertTrue(r["evidence"], r)
                self.assert_cited(r)
        r = self.ask("What is the current state of Northstar?")
        self.assertTrue(r["answer"].startswith("Northstar is blocked: approved blocker: "
                                               "Waiting for ethics approval [notes/status.md:6"))
        r = self.ask("What should I do next on Northstar?")
        self.assertTrue(r["answer"].startswith("Next on Northstar: next step for Get budget "
                                               "[notes/status.md:"))
        r = self.ask("What changed recently in Northstar?")
        self.assertIn("Completed: Draft agenda", " ".join([r["answer"]] + r["context"]))

    def test_incomplete_evidence_states_the_uncertainty(self):
        self.add("Get budget")
        r = self.ask("What is uncertain about Northstar?")
        self.assertTrue(r["answer"].startswith("Confidence in Northstar's state is medium:"))
        self.assertIn("no approved status fact", r["answer"])
        self.assertIn("Missing: no approved milestone or goal", r["context"])
        r = self.ask("What is the current state of Northstar?")
        self.assertIn("Status: unknown (no approved status fact).", r["context"])

    def test_no_evidence_is_not_guessed(self):
        r = self.ask("What is the current state of Northstar?")
        self.assertEqual(r["answer"], "I don't have enough approved evidence to say what state "
                                      "Northstar is in.")
        self.assertEqual(r["evidence"], [])
        r = self.ask("What should I do next on Northstar?")
        self.assertTrue(r["answer"].startswith("I have no approved open commitment"))
        r = self.ask("Are there conflicts in Northstar?")
        self.assertEqual(r["answer"], "No conflicts found among the approved status facts for "
                                      "Northstar.")
        self.assertIn("Only status facts are compared; other facts are not.", r["context"][0])
        self.projects.add("Empty", [])
        r = self.ask("What changed recently in Empty?")
        self.assertEqual(r["answer"], "I have no approved changes for Empty in the last 14 days.")

    def test_conflicts_are_reported_with_both_sides(self):
        self.change_file("Status: on track\nStatus: behind schedule\n")
        self.approve_all()
        r = self.ask("Are there conflicts in Northstar?")
        self.assertIn("on track [notes/status.md:1", r["answer"])
        self.assertIn("behind schedule [notes/status.md:2", r["answer"])
        self.assertIn("Kaguya does not pick a winner", " ".join(r["context"]))

    def test_blocking_includes_dependencies_from_the_context(self):
        dep = self.add("Get budget")
        self.add("Book venue", depends_on=[dep.id])
        r = self.ask("What is blocking Northstar?")
        self.assertEqual(r["answer"], "I have no approved blocker facts for Northstar, but 1 "
                                      "approved commitment(s) are blocked by open dependencies.")
        self.assertIn("Blocked commitment: Book venue (blocked by Get budget (open)) "
                      "[notes/status.md:", " ".join(r["context"]))

    def test_revoked_sources_do_not_answer(self):
        self.approve_all()
        self.policy.revoke_source(self.source.id)
        for q in ("What is the status of Northstar?", "What is the current state of Northstar?"):
            r = self.ask(q)
            self.assertNotIn("pilot running", json.dumps(r), q)
        r = self.ask("What is uncertain about Northstar?")
        self.assertIn("6 item(s) from revoked or disabled sources are excluded from this answer; they "
                      "remain stored for audit.", r["context"])

    def test_unsupported_and_unknown_refuse_to_guess(self):
        self.approve_all()
        for q in ("will Northstar succeed?", "what will Northstar look like next year?",
                  "predict the outcome of Northstar"):
            with self.subTest(q=q):
                r = self.ask(q)
                self.assertEqual(r["kind"], "unknown")
                self.assertEqual(r["evidence"], [])
        r = self.ask("What is the current state of Lantern?")
        self.assertEqual(r["answer"], "I don't know a project called \"lantern\".")
        r = self.ask("what should I do next on today?")  # a time, not a project
        self.assertNotIn("project called", r["answer"])

    def test_older_status_is_superseded_in_where_are_we(self):
        older = self.approve_all()[0]
        self.write_and_approve("notes/later.md", "Status: pilot finished\n")
        run_facts(self.policy, self.source.id, commit=True)
        self.queue.approve(next(i.id for i in self.queue.list() if i.kind == ItemKind.FACT))
        self.set_approved(older, "2000-01-01T00:00:00+00:00")
        r = self.ask("Where are we with Northstar?")
        self.assertTrue(r["context"][0].startswith("Status: pilot finished [notes/later.md:1"))
        self.assertIn("(supersedes 1 older approved status)", r["context"][0])


# --- briefing ------------------------------------------------------------------------------------

class BriefingStateTest(IntelCase):
    def test_short_project_state_section(self):
        self.approve_all()
        self.add("Get budget")
        b = briefing_from_store(self.store, TODAY, 7, 3)
        (line,) = b.project_state
        self.assertEqual(line.title, "Northstar")
        self.assertEqual(line.state, "blocked")
        self.assertEqual(line.reason, "blocked: approved blocker: Waiting for ethics approval")
        self.assertEqual(line.next_action, "next step for Get budget.")
        self.assertTrue(line.source.startswith("notes/status.md:"))
        self.assertEqual(line.notes, ["1 blocker(s): approved blocker: Waiting for ethics "
                                      "approval"])
        self.assertIn("project_state", b.to_dict())
        out = io.StringIO()
        cli.main(["--data-dir", str(self.data_dir), "brief", "--date", TODAY.isoformat()],
                 out=out)
        text = out.getvalue()
        section = text[text.index("Project state"):].split("\n\n")[0].splitlines()
        self.assertLessEqual(len(section), 1 + 3)  # heading + at most 3 lines per project
        self.assertIn("Northstar: blocked: approved blocker", section[1])
        self.assertNotIn("**", text)

    def test_unknown_project_says_not_enough_evidence(self):
        b = briefing_from_store(self.store, TODAY, 7, 3)
        self.assertEqual(b.project_state[0].reason,
                         "unknown: not enough evidence: no approved facts or commitments")


# --- boundaries -----------------------------------------------------------------------------------

class BoundaryTest(IntelCase):
    def test_works_with_secretary_mode_off_and_reads_no_source(self):
        self.approve_all()
        self.policy.set_secretary_mode(False)
        before = self.snapshot()
        opened, real_open = [], builtins.open

        def spy(path, *a, **k):
            opened.append(str(path))
            return real_open(path, *a, **k)

        with mock.patch("builtins.open", spy), mock.patch("os.walk") as walk:
            self.state()
            for q in IntelligenceAskTest.QUESTIONS:
                self.ask(q)
            briefing_from_store(self.store, TODAY, 7, 3)
            walk.assert_not_called()
        self.assertEqual([p for p in opened if p.startswith(str(self.fixture_root))], [])
        self.assertEqual(self.snapshot(), before)  # no audit event, no write

    def test_cli_state_writes_nothing(self):
        self.approve_all()
        before = self.snapshot()
        out = io.StringIO()
        code = cli.main(["--data-dir", str(self.data_dir), "state", "Northstar", "--json"],
                        out=out)
        self.assertEqual(code, 0)
        data = json.loads(out.getvalue())
        self.assertTrue(data["state"]["derived"])
        self.assertTrue(all(p["stored"] is False for p in data["proposals"]))
        self.assertEqual(self.snapshot(), before)

    def test_new_modules_import_no_network_or_model_code(self):
        root = Path(__file__).resolve().parent.parent / "kaguya"
        forbidden = {"socket", "ssl", "http", "urllib", "requests", "subprocess", "asyncio",
                     "multiprocessing", "webbrowser", "threading"}
        for name in ("context.py", "state.py", "proposals.py"):
            tree = ast.parse((root / name).read_text())
            for node in ast.walk(tree):
                mods = ([a.name for a in node.names] if isinstance(node, ast.Import) else
                        [node.module or ""] if isinstance(node, ast.ImportFrom)
                        and node.level == 0 else [])
                for m in mods:
                    self.assertNotIn(m.split(".")[0], forbidden, f"{name}: {m}")

    def test_new_modules_never_call_write_paths(self):
        root = Path(__file__).resolve().parent.parent / "kaguya"
        for name in ("context.py", "state.py", "proposals.py"):
            code = "\n".join(line for line in (root / name).read_text().splitlines()
                             if not line.strip().startswith(("#", '"', "-")))
            for w in ("save_", "replace_", "store.audit", ".approve(", "_save("):
                self.assertNotIn(w, code, f"{name} calls {w}")
