"""Explainable priority: pure functions over constructed commitments."""

import unittest
from datetime import date

from kaguya.models import Commitment
from kaguya.priority import rank, urgency_of

TODAY = date(2027, 1, 10)


def make(cid, **kw):
    kw.setdefault("title", f"task {cid}")
    kw.setdefault("next_action", "do it")
    kw.setdefault("source_id", "s")
    kw.setdefault("created_at", "2027-01-01T00:00:00+00:00")
    c = Commitment(id=cid, **kw)
    c.approve()
    return c


def by_id(ranked):
    return {r.commitment.id: r for r in ranked}


class UrgencyTest(unittest.TestCase):
    def test_labels(self):
        cases = {
            None: "no due date",
            "2027-01-07": "overdue",
            "2027-01-10": "due within 2 days",
            "2027-01-12": "due within 2 days",
            "2027-01-15": "due this week",
            "2027-02-01": "due within 30 days",
            "2027-06-01": "due later",
        }
        for due, label in cases.items():
            with self.subTest(due=due):
                self.assertEqual(urgency_of(make("a", due=due), TODAY)[0], label)
        self.assertIn("overdue by 3 days", urgency_of(make("a", due="2027-01-07"), TODAY)[1])
        self.assertIn("due today", urgency_of(make("a", due="2027-01-10"), TODAY)[1])


class BandsAndReasonsTest(unittest.TestCase):
    def test_overdue_is_critical_even_with_low_importance(self):
        r = by_id(rank([make("a", due="2027-01-01", importance="low",
                             importance_reason="minor")], TODAY))["a"]
        self.assertEqual((r.band, r.urgency, r.importance), ("critical", "overdue", "low"))

    def test_urgency_and_importance_are_separate(self):
        urgent = make("u", due="2027-01-11")
        important = make("i", importance="high", importance_reason="thesis", owner="self")
        ranked = by_id(rank([urgent, important], TODAY))
        self.assertEqual((ranked["u"].urgency, ranked["u"].importance),
                         ("due within 2 days", "unrated"))
        self.assertEqual((ranked["i"].urgency, ranked["i"].importance), ("no due date", "high"))
        self.assertEqual(ranked["i"].band, "high")  # importance alone can make it high
        self.assertEqual(ranked["u"].band, "critical")

    def test_importance_is_never_guessed(self):
        r = by_id(rank([make("a")], TODAY))["a"]
        self.assertEqual(r.importance, "unrated")
        self.assertIn("Kaguya does not guess importance", r.explanation())

    def test_owner_factor(self):
        ranked = by_id(rank([make("me", owner="self"), make("sam", owner="Sam"),
                             make("none")], TODAY))
        self.assertIn("owner: you (explicit)", ranked["me"].explanation())
        self.assertIn("owner: Sam", ranked["sam"].explanation())
        self.assertIn("owner: unassigned", ranked["none"].explanation())
        self.assertGreater(ranked["me"].score, ranked["none"].score)
        self.assertGreater(ranked["none"].score, ranked["sam"].score)

    def test_in_progress_adds_and_says_so(self):
        r = by_id(rank([make("a", state="in_progress")], TODAY))["a"]
        self.assertIn("already in progress", r.explanation())

    def test_waiting_and_dependencies(self):
        dep_open = make("d1")
        dep_done = make("d2", state="completed")
        ranked = by_id(rank([
            make("w", waiting_on="Sam's feedback", due="2027-01-11"),
            make("b", depends_on=["d1"]),
            make("c", depends_on=["d2"]),
            make("x", depends_on=["gone"]),
            dep_open, dep_done,
        ], TODAY))
        self.assertEqual(ranked["w"].band, "waiting")
        self.assertIn("waiting on: Sam's feedback", ranked["w"].explanation())
        self.assertEqual(ranked["b"].band, "waiting")
        self.assertIn("blocked by open commitment(s): d1", ranked["b"].explanation())
        self.assertNotEqual(ranked["c"].band, "waiting")
        self.assertIn("is completed (not blocking)", ranked["c"].explanation())
        self.assertIn("no longer exists (not blocking)", ranked["x"].explanation())
        self.assertNotIn("d2", ranked)  # completed: not ranked

    def test_deferred_goes_last_with_reason(self):
        ranked = by_id(rank([
            make("d", state="deferred", deferred_reason="after exams", defer_until="2027-01-05",
                 due="2027-01-01", priority_override="critical", override_reason="x"),
            make("o"),
        ], TODAY))
        r = ranked["d"]
        self.assertEqual(r.band, "deferred")
        self.assertEqual(r.rank, 2)
        self.assertIn("deferred: after exams", r.explanation())
        self.assertIn("that date has passed, so consider resuming", r.explanation())
        self.assertIn("inactive while deferred", r.explanation())

    def test_every_ranked_commitment_has_reasons(self):
        ranked = rank([make("a", due="2027-01-11"), make("b"), make("c", waiting_on="x")], TODAY)
        for r in ranked:
            self.assertTrue(r.reasons[0].startswith(f"rank {r.rank} of 3"))
            self.assertTrue(any(x.startswith("urgency:") for x in r.reasons))
            self.assertTrue(any("priority" in x for x in r.reasons))


class OverrideTest(unittest.TestCase):
    def test_override_replaces_band_and_explains(self):
        quiet = make("q", priority_override="critical", override_reason="tutor asked")
        loud = make("l", due="2027-01-11")
        ranked = rank([loud, quiet], TODAY)
        r = by_id(ranked)["q"]
        self.assertEqual((r.band, r.computed_band), ("critical", "low"))
        self.assertIn("owner override: critical (tutor asked); computed priority would be low",
                      r.explanation())
        self.assertEqual([x.commitment.id for x in ranked], ["l", "q"])  # score breaks the tie

    def test_override_can_lower(self):
        r = by_id(rank([make("a", due="2027-01-09", priority_override="low",
                             override_reason="already handled by Sam")], TODAY))["a"]
        self.assertEqual((r.band, r.computed_band), ("low", "critical"))

    def test_override_applies_to_waiting(self):
        r = by_id(rank([make("a", waiting_on="x", priority_override="high",
                             override_reason="chase it")], TODAY))["a"]
        self.assertEqual(r.band, "high")
        self.assertIn("computed priority would be waiting", r.explanation())


class DeterminismTest(unittest.TestCase):
    def test_order_is_deterministic_and_stable(self):
        items = [make("b"), make("a"), make("c", due="2027-03-01"),
                 make("d", created_at="2026-12-01T00:00:00+00:00")]
        first = [r.commitment.id for r in rank(items, TODAY)]
        second = [r.commitment.id for r in rank(list(reversed(items)), TODAY)]
        self.assertEqual(first, second)
        self.assertEqual(first, ["c", "d", "a", "b"])

    def test_ranking_never_mutates_commitments(self):
        items = [make("a", due="2027-01-01"), make("b", state="deferred"), make("c")]
        before = [c.to_dict() for c in items]
        rank(items, TODAY)
        self.assertEqual([c.to_dict() for c in items], before)
        self.assertEqual(len(items), 3)

    def test_completed_and_deleted_are_not_ranked(self):
        ranked = rank([make("a", state="completed"), make("b", state="deleted"), make("c")], TODAY)
        self.assertEqual([r.commitment.id for r in ranked], ["c"])
