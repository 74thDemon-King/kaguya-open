"""Milestone 7b: the refresh fact stage, status history, revoked sources, durable rejections."""

import ast
import builtins
import json
from pathlib import Path
from unittest import mock

from kaguya import views
from kaguya.audit import EventType
from kaguya.briefing import briefing_from_store
from kaguya.errors import SecretaryModeOff
from kaguya.extraction import run_extraction
from kaguya.facts import evidence, ref, run_facts
from kaguya.indexer import run_index
from kaguya.models import FactState, ItemKind, QueueStatus
from kaguya.standing import REAPPROVED, REVOKED, Standing
from kaguya.state import derive_state

from .test_facts import STATUS_MD
from .test_intelligence import TODAY, IntelCase
from .test_refresh import NAME, RefreshCase

KAGUYA = Path(__file__).resolve().parent.parent / "kaguya"
FACT_LINES = "# Pilot\nStatus: pilot running\n- **Decision:** use the small room\n"


# --- 1. refresh: the supervised fact stage ----------------------------------------------------

class RefreshFactStageTest(RefreshCase):
    def setUp(self):
        super().setUp()
        self.write("notes/status.md", FACT_LINES)
        self.ready()

    def facts_items(self, status=None):
        return self.items(ItemKind.FACT, status)

    def test_stage_order_and_a_separate_confirmation(self):
        # scope, index commit, file approval, candidate queueing, fact queueing
        answers, prompts = ["y", "y", "y", "y", NAME], []

        def ask(prompt=""):
            prompts.append(prompt)
            return answers.pop()

        with mock.patch("builtins.input", ask), mock.patch("sys.stdin.isatty", return_value=True):
            import io
            from kaguya import cli
            buf = io.StringIO()
            code = cli.main(["--data-dir", str(self.data_dir), "refresh", self.path], out=buf)
        out = buf.getvalue()
        self.assertEqual(code, 0)
        self.assertEqual(len(prompts), 5)
        self.assertTrue(prompts[3].startswith("Queue these 4 candidate(s)"))
        self.assertTrue(prompts[4].startswith("Queue these 2 fact proposal(s) for review? They "
                                              "become pending review items; a fact is stored "
                                              "only when you approve it."))
        order = [out.index(h) for h in ("Index preview", "File approval", "Extraction preview",
                                        "Fact preview", "Closure preview")]
        self.assertEqual(order, sorted(order))
        self.assertIn("notes/status.md:2  status  rule marker:status  confidence 0.85", out)
        self.assertIn("line: Status: pilot running", out)
        self.assertIn("queued 2 fact proposal(s)", out)
        self.assertIn("fact proposals: 2 new rule-detected fact(s) from", out)
        self.assertEqual(len(self.facts_items(QueueStatus.PENDING)), 2)
        self.assertEqual(self.store.facts(), [])  # queued for review, never stored here
        events = self.events()
        self.assertLess(events.index(EventType.EXTRACT_RUN), events.index(EventType.FACT_RUN))
        for item in self.facts_items():  # provenance travels with every proposal
            self.assertEqual(item.source_id, self.policy.find(self.path).id)
            self.assertTrue(item.data["source_hash"] and item.data["root_version_key"])

    def test_stopping_at_the_fact_prompt_keeps_earlier_saves_only(self):
        code, out, _ = self.refresh(NAME, "y", "y", "y", "")
        self.assertEqual(code, 0)
        self.assertIn("Stopped at: fact queueing", out)
        self.assertIn("queued", out.split("Stopped at: fact queueing")[1])  # candidates saved
        self.assertEqual(self.facts_items(), [])
        self.assertNotIn(EventType.FACT_RUN, self.events())
        self.assertNotIn("Closure preview", out)

    def test_skipping_the_fact_prompt_continues_to_closures(self):
        code, out, _ = self.refresh(NAME, "y", "y", "y", "s")
        self.assertEqual(code, 0)
        self.assertIn("fact proposals: 2 new rule-detected fact(s) from 5 file(s); not queued",
                      out)
        self.assertIn("Closure preview", out)
        self.assertIn("Refresh finished.", out)
        self.assertEqual(self.facts_items(), [])

    def test_preview_stores_nothing_and_reads_only_approved_markdown(self):
        self.refresh(NAME, "y", "y", "s", "s")  # approve files, queue nothing
        before = self.files_state()
        audit_before = len(self.events())
        opened, real_open = [], builtins.open

        def spy(path, *a, **k):
            opened.append(str(path))
            return real_open(path, *a, **k)

        with mock.patch("kaguya.extraction.open", spy, create=True):
            code, out, _ = self.refresh(NAME, "s", "s")  # preview, skip both queueings
        self.assertEqual(code, 0)
        self.assertEqual(self.files_state(), before)  # only audit entries were added
        new = self.events()[audit_before:]
        self.assertIn(EventType.FACT_PREVIEW, new)
        self.assertNotIn(EventType.FACT_RUN, new)
        read = {p for p in opened if p.startswith(str(self.fixture_root))}
        self.assertEqual(read, {str(self.fixture_root / p) for p in
                                ("README.md", "notes/plan.md", "notes/secret-santa.md",
                                 "notes/status.md", "private/diary.md")})  # never leaked.md
        preview = [e for e in self.store.audit.read_all() if e.event_type == EventType.FACT_PREVIEW]
        self.assertNotIn("pilot running", json.dumps(preview[-1].details))  # never excerpts

    def test_no_candidates_means_no_prompt(self):
        self.write("notes/status.md", "Just prose, nothing labelled.\n")
        # exactly four answers: one more prompt would exhaust the scripted input
        code, out, _ = self.refresh(NAME, "y", "y", "y")
        self.assertEqual(code, 0)
        self.assertIn("No new fact proposals; nothing to queue.", out)
        self.assertNotIn("fact proposal(s) for review?", out)
        self.assertIn("Refresh finished.", out)
        self.assertEqual(self.facts_items(), [])

    def test_a_second_refresh_does_not_propose_the_same_facts(self):
        self.refresh(NAME, "y", "y", "y", "y")
        code, out, _ = self.refresh(NAME)  # nothing new anywhere: no prompt at all
        self.assertEqual(code, 0)
        self.assertIn("new: 0; duplicates: 2", out)
        self.assertIn("[already in the review queue (pending)]", out)
        self.assertEqual(len(self.facts_items()), 2)

    def test_rejected_and_purged_facts_do_not_return_in_refresh(self):
        self.refresh(NAME, "y", "y", "y", "y")
        for i in self.facts_items():
            self.queue.reject(i.id)
        self.queue.purge(confirmed=True)
        self.assertEqual(self.facts_items(), [])
        _, out, _ = self.refresh(NAME)
        self.assertIn("new: 0; duplicates: 2", out)
        self.assertIn("[you rejected it for this version of the file]", out)

    def test_secretary_mode_off_reads_and_writes_nothing(self):
        self.refresh(NAME, "y", "y", "y", "y")
        self.policy.set_secretary_mode(False)
        before = self.files_state(skip=(".lock", "audit.jsonl"))
        with self.walk_spy(), mock.patch("kaguya.extraction.open",
                                         side_effect=AssertionError("source read")):
            code, _, err = self.refresh(NAME)
            with self.assertRaises(SecretaryModeOff):
                run_facts(self.policy, self.policy.find(self.path).id, commit=True)
        self.assertEqual(code, 2)
        self.assertIn("kaguya mode on", err)
        self.assertEqual(self.files_state(skip=(".lock", "audit.jsonl")), before)
        self.assertEqual(self.events()[-2:], [EventType.READ_REFUSED, EventType.READ_REFUSED])


# --- 2. status history -----------------------------------------------------------------------

class StatusHistoryTest(IntelCase):
    def three_statuses(self):
        first = self.approve_all()[0]  # "pilot running in two teams"
        self.write_and_approve("notes/b.md", "Status: pilot paused\n")
        self.write_and_approve("notes/c.md", "Status: pilot finished\n")
        run_facts(self.policy, self.source.id, commit=True)
        made = {}
        for i in self.queue.list():
            if i.kind == ItemKind.FACT:
                made[i.data["text"]] = self.queue.approve(i.id)
        self.set_approved(first, "2001-01-01T00:00:00+00:00")
        self.set_approved(made["pilot paused"], "2002-01-01T00:00:00+00:00")
        return first, made["pilot paused"], made["pilot finished"]

    def test_newest_is_current_and_every_older_status_is_kept_as_history(self):
        first, second, third = self.three_statuses()
        stored = len(self.store.facts())
        st = self.state()
        self.assertEqual(st.status.value, "pilot finished")
        self.assertIn("supersedes 2 older approved status fact(s)", st.status.reasons[1])
        history = st.status_history()
        self.assertEqual([h["text"] for h in history],
                         ["pilot finished", "pilot paused", "pilot running in two teams"])
        self.assertEqual([h["role"] for h in history], ["current", "superseded", "superseded"])
        self.assertEqual({h["superseded_by"] for h in history[1:]}, {third.id})
        self.assertTrue(all("· approved " in h["ref"] for h in history))
        facts = {f.id: f for f in self.store.facts()}  # nothing retired, nothing deleted
        self.assertEqual(len(facts), stored)
        self.assertEqual({facts[x.id].state for x in (first, second, third)}, {FactState.ACTIVE})
        self.assertEqual(st.to_dict()["status_history"], history)

    def test_cli_state_shows_the_history_and_what_supersedes_it(self):
        _, _, third = self.three_statuses()
        code, out, _ = self.run_cli("state", "Northstar")
        self.assertEqual(code, 0)
        self.assertIn("Status history (every approved status is kept; the newest is current)",
                      out)
        self.assertIn("current              pilot finished", out)
        self.assertEqual(out.count(f"superseded by {third.id[:8]}"), 2)

    def test_disagreeing_orders_are_a_reported_conflict_not_a_silent_choice(self):
        self.change_file("Status: first view\n")                           # observed first
        self.write_and_approve("notes/other.md", "Status: draft\n")
        self.write_and_approve("notes/other.md", "Status: second view\n")  # observed later
        facts = self.approve_all()
        a = next(f for f in facts if f.text == "first view")
        b = next(f for f in facts if f.text == "second view")
        self.set_approved(b, "2000-01-01T00:00:00+00:00")  # approved before a
        st = self.state()
        self.assertEqual(st.status.value, "conflicting")
        self.assertEqual([c.kind for c in st.conflict_list], ["approval order"])
        self.assertEqual([h["text"] for h in st.status_history()], ["first view", "second view"])
        code, out, _ = self.run_cli("state", "Northstar")
        self.assertIn("conflicts: 1  (the newest approved status comes from an older file "
                      "version", out)
        self.assertEqual({f.state for f in self.store.facts() if f.id in (a.id, b.id)},
                         {FactState.ACTIVE})

    def run_cli(self, *argv):
        import io
        from kaguya import cli
        out = io.StringIO()
        code = cli.main(["--data-dir", str(self.data_dir), *argv, "--date", TODAY.isoformat()],
                        out=out)
        return code, out.getvalue(), ""


# --- 3. revoked sources and re-approval --------------------------------------------------------

class RevokedSourceTest(IntelCase):
    def setUp(self):
        super().setUp()
        self.facts = self.approve_all()
        run_extraction(self.policy, self.source.id, commit=True)
        cand = next(i for i in self.queue.list() if i.kind == ItemKind.CANDIDATE)
        self.extracted = self.queue.approve(cand.id, next_action="call the dean's office")
        self.manual = self.add("Revised agenda", due=TODAY.isoformat())

    def revoke(self):
        before = {n: (self.data_dir / n).read_bytes() for n in ("facts.json", "commitments.json")}
        self.policy.revoke_source(self.source.id)
        after = {n: (self.data_dir / n).read_bytes() for n in ("facts.json", "commitments.json")}
        self.assertEqual(before, after)  # retained unchanged for audit and recovery

    def reapprove(self, approve_files=True):
        new = self.approve_fixture()
        self.assertNotEqual(new.id, self.source.id)  # a new source, same folder
        run_index(self.policy, new.id, commit=True)
        if approve_files:
            for i in self.queue.list():
                if i.kind == ItemKind.FILE and i.path == "notes/status.md":
                    self.queue.approve(i.id)
        return new

    def test_excluded_everywhere_active_and_marked_in_history(self):
        self.revoke()
        ids = {f.id for f in self.facts} | {self.extracted.id, self.manual.id}
        ctx = self.ctx()
        self.assertEqual((ctx.facts, ctx.commitments), ([], []))
        self.assertEqual({e["id"] for e in ctx.excluded}, ids)
        st = derive_state(ctx)
        self.assertEqual(st.overall.value, "unknown")
        self.assertEqual(st.status_history(), [])
        self.assertTrue(all(not set(p.evidence_ids) & ids for p in self.derived()))
        b = briefing_from_store(self.store, TODAY, 7, 3)
        shown = {line.id for lines in b.sections.values() for line in lines} | \
            {line.id for line in b.focus} | {line.id for line in b.facts}
        self.assertFalse(shown & ids)
        self.assertFalse({c["id"] for c in views.commitments(self.policy, TODAY)["items"]} & ids)
        self.assertFalse(ids & set(json.dumps(views.today(self.policy, TODAY)).split('"')))
        r = self.ask("where are we with Northstar?")
        self.assertNotIn("pilot running", r["answer"] + " ".join(r["details"]))
        # historical display keeps the reference, marked
        e = evidence(self.policy, "fact", self.facts[0])
        self.assertIn(REVOKED, ref(e))
        detail = views.detail(self.policy, "commitment", self.extracted.id, TODAY)
        self.assertEqual(detail["provenance"]["standing"], REVOKED)
        r = self.ask(f"where did {self.facts[0].id[:8]} come from?")
        self.assertIn(REVOKED, " ".join(r["context"] + r["details"]) + r["answer"])

    def test_reapproval_at_the_same_version_makes_records_eligible_again(self):
        self.revoke()
        new = self.reapprove()
        standing = Standing(self.store)
        self.assertEqual(standing.check(self.facts[0]), (True, REAPPROVED))
        self.assertEqual(standing.check(self.extracted), (True, REAPPROVED))
        self.assertEqual(standing.check(self.manual), (False, REVOKED))  # no file version
        ctx = self.ctx()  # the project still maps the earlier id
        self.assertEqual(sorted(e.id for e in ctx.facts), sorted(f.id for f in self.facts))
        self.assertIn(REAPPROVED, ctx.facts[0].ref)
        self.assertEqual(self.state().status.value, "pilot running in two teams")
        # nothing is proposed twice under the new source id
        facts = run_facts(self.policy, new.id, commit=False)
        self.assertEqual(len(facts.new), 0)
        self.assertTrue(all(why == "already an approved fact" for _, _, why in facts.duplicates))
        commitments = run_extraction(self.policy, new.id, commit=False)
        self.assertEqual(commitments.new, [])
        self.assertIn("already an approved commitment (open)",
                      [why for _, _, why in commitments.duplicates])

    def test_reapproval_without_the_same_approved_version_stays_excluded(self):
        self.revoke()
        self.reapprove(approve_files=False)  # indexed, but the file not approved again
        self.assertEqual(self.ctx().facts, [])
        self.write("notes/status.md", STATUS_MD.replace("small room", "large room"))
        new = self.policy.find(str(self.fixture_root))
        run_index(self.policy, new.id, commit=True)
        for i in self.queue.list():
            if i.kind == ItemKind.FILE and i.path == "notes/status.md":
                self.queue.approve(i.id)
        standing = Standing(self.store)
        self.assertEqual(standing.check(self.facts[0]), (False, REVOKED))  # file changed
        self.assertEqual(self.ctx().facts, [])
        stored = {f.id: f for f in self.store.facts()}
        self.assertEqual({stored[f.id].state for f in self.facts}, {FactState.ACTIVE})  # untouched
        # its lines are proposed afresh for review under the new source
        report = run_facts(self.policy, new.id, commit=False)
        self.assertEqual(len(report.new), 6)


# --- 4. durable rejection suppression -----------------------------------------------------------

class SuppressionTest(IntelCase):
    def reject_status(self):
        run_facts(self.policy, self.source.id, commit=True)
        item = next(i for i in self.queue.list() if i.data.get("category") == "status")
        self.queue.reject(item.id)
        return item

    def records(self):
        return self.store.suppressions()

    def test_rejection_writes_an_audited_record_without_the_excerpt(self):
        item = self.reject_status()
        (rec,) = self.records()
        self.assertEqual((rec["review_item_id"], rec["path"], rec["rule"], rec["category"]),
                         (item.id, "notes/status.md", "marker:status", "status"))
        self.assertEqual(rec["source_hash"], item.data["source_hash"])
        raw = (self.data_dir / "suppressions.json").read_text()
        self.assertNotIn("pilot running", raw)
        (event,) = self.events(EventType.FACT_SUPPRESSED)
        self.assertEqual(event.details["review_item_id"], item.id)
        self.assertNotIn("pilot running", json.dumps(event.details))
        self.store.audit.verify()

    def test_purge_removes_the_item_but_not_the_rejection(self):
        item = self.reject_status()
        self.queue.purge(confirmed=True)
        self.assertNotIn(item.id, [i.id for i in self.store.queue_items()])
        self.assertEqual(len(self.records()), 1)
        report = run_facts(self.policy, self.source.id, commit=True)
        self.assertNotIn("status", [i.data["category"] for i in report.new])
        self.assertIn((item.path, item.data["line"], "you rejected it for this version of the file"),
                      report.duplicates)
        purged = self.events(EventType.QUEUE_PURGED)[-1]
        self.assertEqual(purged.details["suppressions_recorded"], 0)  # written at rejection

    def test_a_new_file_version_may_propose_it_again(self):
        self.reject_status()
        self.queue.purge(confirmed=True)
        self.change_file(STATUS_MD + "Note: an unrelated new line\n")
        report = run_facts(self.policy, self.source.id, commit=False)
        self.assertIn("status", [i.data["category"] for i in report.new])

    def test_a_rejection_covers_only_its_own_rule(self):
        self.change_file("Status: on track\n## Status\n- on track\n")  # one version, two rules
        run_facts(self.policy, self.source.id, commit=True)
        items = {i.data["rule"]: i for i in self.queue.list() if i.kind == ItemKind.FACT}
        self.assertEqual(set(items), {"marker:status", "heading:status"})
        self.queue.reject(items["marker:status"].id)
        self.queue.purge(confirmed=True)
        # as if the heading line had never been queued: only the marker rule was rejected
        self.store.save_queue_items([i for i in self.store.queue_items()
                                     if i.id != items["heading:status"].id])
        report = run_facts(self.policy, self.source.id, commit=False)
        self.assertEqual([i.data["rule"] for i in report.new], ["heading:status"])

    def test_older_rejections_are_recorded_by_the_purge_itself(self):
        item = self.reject_status()
        (self.data_dir / "suppressions.json").unlink()  # as before suppression records existed
        self.queue.purge(confirmed=True)
        (rec,) = self.records()
        self.assertEqual(rec["review_item_id"], item.id)
        self.assertEqual(self.events(EventType.QUEUE_PURGED)[-1].details["suppressions_recorded"], 1)
        report = run_facts(self.policy, self.source.id, commit=False)
        self.assertNotIn("status", [i.data["category"] for i in report.new])

    def test_rejection_survives_revocation_and_reapproval(self):
        self.reject_status()
        self.queue.purge(confirmed=True)
        self.policy.revoke_source(self.source.id)
        new = self.approve_fixture()
        run_index(self.policy, new.id, commit=True)
        for i in self.queue.list():
            if i.kind == ItemKind.FILE and i.path == "notes/status.md":
                self.queue.approve(i.id)
        report = run_facts(self.policy, new.id, commit=False)
        cats = [i.data["category"] for i in report.new]
        self.assertNotIn("status", cats)  # still rejected for this exact version
        self.assertIn("decision", cats)  # never decided under any source: proposed

    def test_deleted_fact_is_never_proposed_again_after_reapproval(self):
        fact = self.approve_all()[0]
        self.book.delete(fact.id, confirmed=True)
        self.policy.revoke_source(self.source.id)
        new = self.approve_fixture()
        run_index(self.policy, new.id, commit=True)
        for i in self.queue.list():
            if i.kind == ItemKind.FILE and i.path == "notes/status.md":
                self.queue.approve(i.id)
        report = run_facts(self.policy, new.id, commit=False)
        self.assertNotIn("status", [i.data["category"] for i in report.new])
        self.assertIn("deleted by you", [why for _, _, why in report.duplicates])


# --- boundaries --------------------------------------------------------------------------------

class BoundaryTest(IntelCase):
    def test_new_modules_import_no_network_or_model_code(self):
        banned = {"urllib", "http", "socket", "requests", "subprocess", "ssl", "asyncio"}
        for name in ("standing.py", "suppression.py"):
            tree = ast.parse((KAGUYA / name).read_text())
            for node in ast.walk(tree):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    mods = [a.name for a in node.names] if isinstance(node, ast.Import) \
                        else [node.module or ""]
                    for m in mods:
                        self.assertNotIn(m.split(".")[0], banned, name)

    def test_standing_reads_stored_data_only(self):
        self.approve_all()
        self.policy.set_secretary_mode(False)
        before = self.snapshot()
        with mock.patch("kaguya.extraction.open", side_effect=AssertionError("source read")), \
                mock.patch("os.walk", side_effect=AssertionError("source listed")):
            Standing(self.store).keep(self.store.facts())
            self.ctx()
            briefing_from_store(self.store, TODAY, 7, 3)
        self.assertEqual(self.snapshot(), before)
