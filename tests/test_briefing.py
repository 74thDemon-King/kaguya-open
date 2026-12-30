"""Deterministic briefing: sections, reasons, order, JSON, and no writes or reads."""

import builtins
import io
import json
import os
import random
from contextlib import redirect_stderr
from datetime import date
from pathlib import Path
from unittest import mock
import unittest

from kaguya import cli
from kaguya.audit import EventType
from kaguya.briefing import (
    DEFAULT_HORIZON_DAYS, EMPTY, HORIZON_ENV, SECTIONS, BriefingError, build_briefing,
    resolve_horizon,
)
from kaguya.models import Commitment, CommitmentState as S, ItemKind, QueueItem, QueueStatus

from .test_commitments import CommitmentCase

TODAY = date(2027, 1, 10)


def make(cid, **kw):
    kw.setdefault("title", f"task {cid}")
    kw.setdefault("next_action", f"do {cid}")
    kw.setdefault("source_id", "s")
    kw.setdefault("source_path", "notes/plan.md")
    kw.setdefault("line", 1)
    kw.setdefault("created_at", "2027-01-01T00:00:00+00:00")
    c = Commitment(id=cid, **kw)
    c.approve()
    return c


def item(iid, kind, status=QueueStatus.PENDING, **data):
    return QueueItem(id=iid, source_id="s", source_root="/fixture", path="notes/plan.md",
                     change=kind, reason="r", scanned_at="2027-01-01T00:00:00+00:00",
                     run_id="run", kind=kind, status=status, data=data,
                     created_at="2027-01-02T00:00:00+00:00")


def candidate(iid, line=2, status=QueueStatus.PENDING, **extra):
    data = dict(title=f"candidate {iid}", line=line, rule="marker:todo", due=None, owner=None,
                next_action=f"act {iid}", source_text="TODO: x",
                label="rule-detected candidate; not an approved commitment")
    data.update(extra)
    return item(iid, ItemKind.CANDIDATE, status, **data)


def closure(iid, commitment_id="c-open", status=QueueStatus.PENDING):
    return item(iid, ItemKind.CLOSURE, status, commitment_id=commitment_id,
                commitment_title="title", closure_kind="checked",
                explanation="the source checkbox is now ticked", evidence_line=2,
                label="proposed closure; the commitment stays open until you approve")


def brief(commitments=(), items=(), **kw):
    kw.setdefault("today", TODAY)
    return build_briefing(list(commitments), list(items), **kw)


def ids(lines):
    return [line.id for line in lines]


class OverdueTest(unittest.TestCase):
    def test_overdue_lists_active_past_due_with_reason(self):
        b = brief([make("a", due="2027-01-05", owner="self"),
                   make("b", due="2027-01-09", state="in_progress"),
                   make("done", due="2027-01-01", state="completed"),
                   make("gone", due="2027-01-01", state="deleted"),
                   make("today", due="2027-01-10")])
        lines = b.sections["overdue"]
        self.assertEqual(ids(lines), ["a", "b"])
        self.assertEqual(lines[0].reason, "due 2027-01-05, 5 days ago, and still open")
        self.assertEqual(lines[1].reason, "due 2027-01-09, 1 day ago, and still in progress")
        a = lines[0]
        self.assertEqual((a.title, a.due, a.owner, a.next_action, a.source),
                         ("task a", "2027-01-05", "you", "do a", "notes/plan.md:1"))

    def test_overdue_and_blocked_stays_overdue_with_note(self):
        b = brief([make("a", due="2027-01-01", waiting_on="Sam's reply", depends_on=["b"]),
                   make("b", title="get data")])
        [line] = b.sections["overdue"]
        self.assertEqual(line.notes, ["waiting on: Sam's reply", 'blocked by b "get data" (open)'])
        self.assertEqual(b.sections["waiting"], [])

    def test_deferred_overdue_is_not_overdue(self):
        b = brief([make("a", due="2027-01-01", state="deferred", deferred_reason="exams")])
        self.assertEqual(b.sections["overdue"], [])


class DueSoonTest(unittest.TestCase):
    def setUp(self):
        self.items = [make("d0", due="2027-01-10"), make("d7", due="2027-01-17"),
                      make("d8", due="2027-01-18"), make("none")]

    def test_default_horizon_is_seven_days_inclusive(self):
        b = brief(self.items)
        self.assertEqual(b.horizon_days, DEFAULT_HORIZON_DAYS)
        self.assertEqual(ids(b.sections["due_soon"]), ["d0", "d7"])
        self.assertEqual(b.sections["due_soon"][0].reason,
                         "due today (2027-01-10), within your 7-day horizon")
        self.assertEqual(b.sections["due_soon"][1].reason,
                         "due in 7 days (2027-01-17), within your 7-day horizon")

    def test_horizon_is_configurable(self):
        self.assertEqual(ids(brief(self.items, horizon_days=0).sections["due_soon"]), ["d0"])
        self.assertEqual(ids(brief(self.items, horizon_days=30).sections["due_soon"]),
                         ["d0", "d7", "d8"])
        self.assertIn("within your 30-day horizon",
                      brief(self.items, horizon_days=30).sections["due_soon"][2].reason)

    def test_horizon_resolution_and_validation(self):
        with mock.patch.dict(os.environ, {HORIZON_ENV: ""}):
            self.assertEqual(resolve_horizon(None), 7)
            self.assertEqual(resolve_horizon(14), 14)
        with mock.patch.dict(os.environ, {HORIZON_ENV: "21"}):
            self.assertEqual(resolve_horizon(None), 21)
            self.assertEqual(resolve_horizon(3), 3)  # the flag wins
        for bad_env in ("soon", "-1", "91"):
            with mock.patch.dict(os.environ, {HORIZON_ENV: bad_env}):
                with self.assertRaises(BriefingError):
                    resolve_horizon(None)
        for bad in (-1, 91):
            with self.assertRaises(BriefingError):
                resolve_horizon(bad)
        with self.assertRaises(BriefingError):
            brief(self.items, focus_limit=0)


class WaitingTest(unittest.TestCase):
    def test_waiting_and_blocked_show_what_blocks(self):
        b = brief([
            make("w", waiting_on="Sam's feedback", due="2027-01-12"),
            make("x", depends_on=["dep"]),
            make("dep", title="collect data", state="in_progress"),
            make("free", depends_on=["fin", "missing"], due="2027-01-11"),
            make("fin", state="completed"),
        ])
        waiting = {line.id: line for line in b.sections["waiting"]}
        self.assertEqual(set(waiting), {"w", "x"})
        self.assertEqual(waiting["w"].reason, "waiting on: Sam's feedback; due 2027-01-12 (in 2 days)")
        self.assertEqual(waiting["x"].reason, 'blocked by dep "collect data" (in_progress)')
        # completed and missing dependencies do not block
        self.assertIn("free", ids(b.sections["due_soon"]))

    def test_deferred_dependency_still_blocks(self):
        b = brief([make("x", depends_on=["d"]), make("d", state="deferred")])
        self.assertEqual(ids(b.sections["waiting"]), ["x"])


class DeferredTest(unittest.TestCase):
    def test_review_dates_reached_and_others_counted(self):
        b = brief([
            make("past", state="deferred", deferred_reason="after exams", defer_until="2027-01-03"),
            make("today", state="deferred", deferred_reason="wait for grades",
                 defer_until="2027-01-10"),
            make("later", state="deferred", deferred_reason="x", defer_until="2027-02-01"),
            make("later2", state="deferred", deferred_reason="x", defer_until="2027-01-20"),
            make("undated", state="deferred", deferred_reason="someday"),
        ])
        lines = b.sections["deferred"]
        self.assertEqual(ids(lines), ["past", "today"])
        self.assertEqual(lines[0].reason, "review date 2027-01-03 arrived 7 days ago; deferred "
                                          "because: after exams; resume, complete or defer it again")
        self.assertIn("arrived today", lines[1].reason)
        self.assertEqual(b.other_deferred,
                         {"not_yet_due": 2, "next_review": "2027-01-20", "no_review_date": 1})


class ReviewTest(unittest.TestCase):
    def test_pending_review_items_closures_first_then_candidates_by_position(self):
        b = brief([make("c-open")], [
            candidate("k2", line=9),
            candidate("k1", line=3, next_action="", due="2027-02-14"),
            closure("cl"),
            candidate("rej", status=QueueStatus.REJECTED),
            closure("done", status=QueueStatus.APPROVED),
            candidate("def", line=5, status=QueueStatus.DEFERRED),
            item("file", ItemKind.FILE),
        ])
        lines = b.sections["review"]
        self.assertEqual(ids(lines), ["cl", "k1", "def", "k2"])
        cl, k1 = lines[0], lines[1]
        self.assertEqual(cl.reason, "suggests closing commitment c-open: "
                                    "the source checkbox is now ticked")
        self.assertEqual(cl.source, "notes/plan.md:2")
        self.assertIn("stays open until you approve", cl.label)
        self.assertEqual(k1.source, "notes/plan.md:3")
        self.assertEqual(k1.reason, "proposed commitment found by a rule; rule marker:todo, "
                                    "due 2027-02-14, owner unassigned, "
                                    "needs a next action to approve")
        self.assertEqual(k1.label, "rule-detected suggestion, not an approved commitment")
        self.assertEqual(b.files_awaiting_review, 1)


class FocusTest(unittest.TestCase):
    def test_focus_picks_actionable_items_in_priority_order_with_reasons(self):
        b = brief([
            make("overdue", due="2027-01-08", owner="self"),
            make("important", importance="high", importance_reason="thesis", owner="self"),
            make("normal", due="2027-02-20"),  # 41 days: normal band
            make("waiting", due="2027-01-09", waiting_on="Sam"),
            make("deferred", state="deferred", due="2027-01-01"),
            make("low", owner="Ana"),
        ])
        self.assertEqual(ids(b.focus), ["overdue", "important", "normal"])
        self.assertEqual(b.focus[0].reason,
                         "#1 in priority order among what you can act on now; overdue by 2 days; "
                         "importance not rated; you own it; computed priority critical")
        self.assertIn("importance high (set by you: thesis)", b.focus[1].reason)
        self.assertIn("no owner recorded", b.focus[2].reason)

    def test_focus_limit_and_low_priority_never_suggested(self):
        many = [make(f"t{n}", due="2027-01-11") for n in range(6)]
        self.assertEqual(len(brief(many, focus_limit=2).focus), 2)
        self.assertEqual(brief([make("low", owner="Ana")]).focus, [])

    def test_focus_mentions_override_and_others_ownership(self):
        b = brief([make("a", owner="Sam", priority_override="high", override_reason="tutor")])
        self.assertIn("owned by Sam, so your part may be to follow up", b.focus[0].reason)
        self.assertIn("you set its priority to high (tutor)", b.focus[0].reason)

    def test_briefing_does_not_change_commitments(self):
        items = [make("a", due="2027-01-01"), make("b", state="deferred", defer_until="2027-01-01"),
                 make("c", waiting_on="x")]
        before = [c.to_dict() for c in items]
        brief(items, [candidate("k")])
        self.assertEqual([c.to_dict() for c in items], before)


class EmptyAndOrderTest(unittest.TestCase):
    def test_every_section_says_when_empty(self):
        b = brief([], [])
        data = b.to_dict()
        for name in SECTIONS:
            self.assertEqual(b.sections[name], [])
            self.assertEqual(data["sections"][name]["empty"], b.empty_message(name))
        self.assertEqual(data["focus"]["empty"], EMPTY["focus"])
        self.assertIn("7 days", data["sections"]["due_soon"]["empty"])

    def test_order_is_deterministic(self):
        items = [make(f"c{n}", due=f"2027-01-{n:02d}", created_at=f"2026-12-{n:02d}T00:00:00")
                 for n in range(1, 20)]
        items += [make("w1", waiting_on="x"), make("w2", depends_on=["c19"]),
                  make("d", state="deferred", defer_until="2027-01-01")]
        queue = [candidate(f"k{n}", line=n) for n in range(5)] + [closure("cl", "c19")]
        expected = brief(items, queue).to_dict()
        for seed in range(5):
            random.Random(seed).shuffle(items)
            random.Random(seed).shuffle(queue)
            self.assertEqual(brief(items, queue).to_dict(), expected)
        self.assertEqual([i["id"] for i in expected["sections"]["overdue"]["items"]],
                         [f"c{n}" for n in range(1, 10)])

    def test_every_line_has_an_id_and_a_reason(self):
        b = brief([make("a", due="2027-01-01"), make("b", waiting_on="x"),
                    make("c", due="2027-01-12"), make("d", state="deferred", defer_until="2027-01-02")],
                   [candidate("k"), closure("cl", "a")])
        lines = [line for name in SECTIONS for line in b.sections[name]] + b.focus
        self.assertEqual(len(lines), 8)  # 6 section lines + 2 focus (a, c)
        for line in lines:
            self.assertTrue(line.id and line.reason.strip())
            self.assertTrue(line.source)


class BriefCliTest(CommitmentCase):
    """notes/plan.md fixture: 'Draft introduction' due 2027-01-10, 'email tutor'
    owned by Sam, 'send the slides to Priya' owned by you, one pending deadline."""

    def run_cli(self, *argv, data_dir=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stderr(err):
            code = cli.main(["--data-dir", str(data_dir or self.data_dir), *argv], out=out)
        return code, out.getvalue(), err.getvalue()

    def data_state(self, root=None):
        root = Path(root or self.data_dir)
        if not root.exists():
            return None
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in sorted(root.iterdir())}

    def test_text_briefing_with_secretary_mode_off(self):
        self.policy.set_secretary_mode(False)
        code, out, _ = self.run_cli("brief", "--date", "2027-01-12")
        self.assertEqual(code, 0)
        self.assertIn("secretary mode off", out)
        self.assertIn(f"{self.draft.id[:8]}  Draft introduction due 2027-01-10  [notes/plan.md:2]", out)
        self.assertIn("due 2027-01-10, 2 days ago, and still open; owner unassigned", out)
        self.assertIn("Deadline: 14/02/2027", out)  # pending candidate
        self.assertIn("rule-detected suggestion, not an approved commitment", out)
        self.assertIn("Nothing is waiting or blocked.", out)
        self.assertIn("No deferral has reached its review date.", out)
        self.assertIn("Suggested focus", out)
        self.assertIn("kaguya item <id>", out)
        self.assertLess(len(out.splitlines()), 60)

    def test_json_output(self):
        self.book.set_waiting(self.slides.id, "Priya's availability")
        code, out, _ = self.run_cli("brief", "--json", "--date", "2027-01-12", "--horizon", "3")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual((data["as_of"], data["horizon_days"], data["read_only"]),
                         ("2027-01-12", 3, True))
        overdue = data["sections"]["overdue"]["items"]
        self.assertEqual([i["id"] for i in overdue], [self.draft.id])
        self.assertEqual(overdue[0]["short_id"], self.draft.id[:8])
        self.assertEqual(data["sections"]["waiting"]["items"][0]["reason"],
                         "waiting on: Priya's availability")
        self.assertEqual(data["sections"]["review"]["count"], 1)
        self.assertIsNone(data["sections"]["overdue"]["empty"])
        self.assertEqual(data["sections"]["deferred"]["empty"],
                         "No deferral has reached its review date.")
        self.assertEqual([i["id"] for i in data["focus"]["items"]], [self.draft.id])

    def test_section_limit_and_all(self):
        for n in range(7):
            c = Commitment(title=f"old {n}", next_action="x", source_id=self.source.id,
                           due="2027-01-01")
            c.approve()
            self.store.save_commitment(c)
        _, out, _ = self.run_cli("brief", "--date", "2027-01-12")
        self.assertIn("... and 3 more (kaguya brief --all)", out)
        _, out, _ = self.run_cli("brief", "--date", "2027-01-12", "--all")
        self.assertNotIn("more (kaguya brief --all)", out)
        self.assertIn("old 6", out)

    def test_briefing_writes_nothing(self):
        self.book.defer(self.email.id, "exams", until="2027-01-11")
        before = self.data_state()
        for argv in (("brief",), ("brief", "--json"), ("brief", "--all", "--date", "2027-03-01")):
            self.assertEqual(self.run_cli(*argv)[0], 0)
        self.assertEqual(self.data_state(), before)

    def test_briefing_on_a_fresh_data_dir_creates_nothing(self):
        fresh = self.tmp / "never-created"
        code, out, _ = self.run_cli("brief", data_dir=fresh)
        self.assertEqual(code, 0)
        self.assertIn("Nothing is overdue.", out)
        self.assertIn("Nothing is awaiting review.", out)
        self.assertFalse(fresh.exists())

    def test_briefing_reads_no_source(self):
        opened = []
        real_open = builtins.open

        def spy(path, *a, **k):
            opened.append(str(path))
            return real_open(path, *a, **k)

        with mock.patch("builtins.open", spy), mock.patch("os.walk") as walk:
            self.run_cli("brief")
            walk.assert_not_called()
        self.assertFalse([p for p in opened if p.startswith(str(self.fixture_root))])

    def test_bad_options_are_refused_cleanly(self):
        self.assertEqual(self.run_cli("brief", "--date", "tomorrow")[0], 2)
        self.assertEqual(self.run_cli("brief", "--horizon", "500")[0], 2)
        self.assertEqual(self.run_cli("brief", "--focus", "0")[0], 2)


class ItemCommandTest(BriefCliTest):
    def interact(self, ref, answers):
        with mock.patch("sys.stdin.isatty", return_value=True), \
                mock.patch("builtins.input", side_effect=list(answers)):
            return self.run_cli("item", ref)

    def events(self, event_type):
        return [e for e in self.store.audit.read_all() if e.event_type == event_type]

    def test_non_interactive_shows_item_and_actions_and_changes_nothing(self):
        before = self.data_state()
        with mock.patch("sys.stdin.isatty", return_value=False):
            code, out, _ = self.run_cli("item", self.draft.id[:8])
        self.assertEqual(code, 0)
        self.assertIn("provenance (not editable)", out)
        self.assertIn(f"kaguya commitment complete {self.draft.id[:8]}", out)
        self.assertIn("nothing was changed", out)
        self.assertNotIn("reopen", out)  # not allowed for an open commitment
        self.assertEqual(self.data_state(), before)

    def test_complete_requires_confirmation_and_is_audited(self):
        code, out, _ = self.interact(self.draft.id[:8], ["complete", "sent it", "n"])
        self.assertEqual(code, 0)
        self.assertIn("Cancelled; nothing changed.", out)
        self.assertEqual(self.book.get(self.draft.id).state, S.OPEN)
        code, out, _ = self.interact(self.draft.id[:8], ["complete", "sent it", "y"])
        self.assertEqual(code, 0)
        c = self.book.get(self.draft.id)
        self.assertEqual((c.state, c.completion_note), (S.COMPLETED, "sent it"))
        self.assertEqual(self.events(EventType.COMMITMENT_CHANGED)[-1].details["action"], "complete")

    def test_defer_still_requires_a_reason(self):
        code, _, err = self.interact(self.draft.id[:8], ["defer", "", "", "y"])
        self.assertEqual(code, 2)
        self.assertIn("defer requires a reason", err)
        self.assertEqual(self.book.get(self.draft.id).state, S.OPEN)
        # Refused by the dispatcher before the core is reached, and audited there.
        refused = self.events(EventType.ACTION_REFUSED)[-1].details
        self.assertEqual((refused["type"], refused["target_id"]), ("commitment.defer",
                                                                   self.draft.id))
        self.assertIn("defer requires a reason", refused["reason"])
        code, _, _ = self.interact(self.draft.id[:8], ["defer", "exams", "2027-02-01", "y"])
        self.assertEqual(code, 0)
        self.assertEqual(self.book.get(self.draft.id).defer_until, "2027-02-01")

    def test_edit_through_item(self):
        code, _, _ = self.interact(self.email.id[:8],
                                   ["edit", "", "me", "2027-01-20", "", "took it over", "y"])
        self.assertEqual(code, 0)
        c = self.book.get(self.email.id)
        self.assertEqual((c.owner, c.due, c.title), ("self", "2027-01-20", "email tutor"))
        self.assertEqual(c.history[-1]["reason"], "took it over")

    def test_delete_needs_the_typed_id(self):
        code, _, _ = self.interact(self.draft.id[:8], ["delete", "", "yes"])
        self.assertEqual(code, 2)
        self.assertEqual(self.book.get(self.draft.id).state, S.OPEN)
        self.assertEqual(self.events(EventType.COMMITMENT_REFUSED)[-1].details["reason"],
                         "deletion not confirmed")
        code, _, _ = self.interact(self.draft.id[:8], ["delete", "dup", self.draft.id[:8]])
        self.assertEqual(code, 0)
        self.assertEqual(self.book.get(self.draft.id, include_deleted=True).state, S.DELETED)
        code, out, _ = self.run_cli("item", self.draft.id[:8])
        self.assertIn("No actions are allowed", out)

    def test_approve_candidate_needs_next_action_and_confirmation(self):
        deadline = next(i for i in self.candidates() if i.data["rule"].startswith("deadline"))
        code, _, err = self.interact(deadline.id[:8], ["approve", "", "y"])
        self.assertEqual(code, 2)
        self.assertIn("no next action", err)
        code, out, _ = self.interact(deadline.id[:8], ["1", "Submit essay", "y"])
        self.assertEqual(code, 0)
        self.assertEqual(self.book.get(deadline.id).next_action, "Submit essay")
        self.assertIn("saved as commitment", out)

    def test_reject_candidate_and_unknown_choice(self):
        deadline = next(i for i in self.candidates() if i.data["rule"].startswith("deadline"))
        code, _, err = self.interact(deadline.id[:8], ["explode"])
        self.assertEqual(code, 2)
        self.assertIn("not one of the allowed actions", err)
        code, _, _ = self.interact(deadline.id[:8], ["reject", "y"])
        self.assertEqual(code, 0)
        self.assertEqual(self.queue.get(deadline.id).status, QueueStatus.REJECTED)

    def test_item_with_secretary_mode_off_and_unknown_id(self):
        self.policy.set_secretary_mode(False)
        code, _, _ = self.interact(self.slides.id[:8], ["start", "", "y"])
        self.assertEqual(code, 0)
        self.assertEqual(self.book.get(self.slides.id).state, S.IN_PROGRESS)
        code, _, err = self.run_cli("item", "zzzzzzzz")
        self.assertEqual(code, 2)
        self.assertIn("No single commitment or review item", err)

    def test_commitment_id_resolves_to_commitment_not_its_approved_queue_item(self):
        with mock.patch("sys.stdin.isatty", return_value=False):
            _, out, _ = self.run_cli("item", self.draft.id[:8])
        self.assertTrue(out.startswith(f"Commitment {self.draft.id}"))
