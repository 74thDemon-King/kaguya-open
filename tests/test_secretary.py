"""Milestone 9: initiative and secretary behaviour.

Temporary fixtures only (tests/helpers.FixtureCase); no real source is read.
"""

import ast
import builtins
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from kaguya import ask, delivery, initiative as ini
from kaguya.audit import EventType
from kaguya.errors import ConfirmationRequired
from kaguya.extraction import run_extraction
from kaguya.initiative import Initiative
from kaguya.models import CommitmentState as S
from kaguya.store import Store

from .test_planning import PlanCase

KAGUYA = Path(__file__).resolve().parent.parent / "kaguya"
NOON = timezone(timedelta(hours=0))


class SecCase(PlanCase):
    def setUp(self):
        super().setUp()
        # The real clock: approvals in the fixtures use it too.
        self.now = ini.local_now()
        self.today = self.now.date()

    def day(self, n):
        return (self.today + timedelta(days=n)).isoformat()

    def ev(self, now=None, **kw):
        return ini.evaluate(self.policy, now or self.now, **kw)

    def kinds(self, ev):
        return {i.type for i in ev.surfaced}

    def find(self, ev, type_, where="surfaced"):
        rows = getattr(ev, where)
        rows = [r[0] if isinstance(r, tuple) else r for r in rows]
        return [i for i in rows if i.type == type_]

    def set(self, name, value):
        return delivery.Settings(self.policy).change(name, value, confirmed=True)

    def deliver_on(self):
        self.set("delivery", "on")
        self.set("quiet_hours", "off")

    def deliver(self, now=None):
        ev = self.ev(now)
        return ev, ini.deliver(self.policy, ev)

    def records(self):
        return {r["id"]: r for r in self.store.initiative_records()}

    def ask_at(self, text, now=None):
        with mock.patch("kaguya.initiative.local_now", return_value=now or self.now):
            return ask.respond(self.policy, text, on=(now or self.now).date())


# --- triggers ----------------------------------------------------------------------------------

class TriggerTest(SecCase):
    def test_overdue_and_approaching_commitments(self):
        late = self.add("Late thing", due=self.day(-1))
        soon = self.add("Soon thing", due=self.day(1))
        later = self.add("Later thing", due=self.day(3))
        self.add("Far thing", due=self.day(10))
        ev = self.ev()
        by = {i.subject["id"]: i for i in ev.surfaced if i.subject["kind"] == "commitment"}
        self.assertEqual((by[late.id].type, by[late.id].urgency), ("overdue", "urgent"))
        self.assertEqual(by[soon.id].type, "approaching")
        self.assertIn(by[soon.id].urgency, ("high", "urgent"))
        self.assertEqual(by[later.id].type, "approaching")
        self.assertNotIn("priority_change", by[later.id].merged)  # explained by the due date
        self.assertEqual(len(by), 3)  # the far one is not a reminder
        self.assertIn("1 day ago", by[late.id].reason)

    def test_deferred_review_date_reached(self):
        c = self.add("Paused thing")
        self.cbook.defer(c.id, "after the holidays", self.today.isoformat())
        (i,) = self.find(self.ev(), "deferred_review")
        self.assertIn("after the holidays", i.reason)
        self.assertEqual(i.command, f"kaguya commitment resume {c.id[:8]}")
        self.cbook.resume(c.id)
        self.cbook.defer(c.id, "much later", self.day(30))
        self.assertEqual(self.find(self.ev(), "deferred_review"), [])

    def test_follow_ups_merge_per_person_and_absorb_due_reminders(self):
        a = self.add("Book room", waiting_on="Dana", due=self.day(2))
        b = self.add("Order snacks", waiting_on="dana ")
        later = self.now + timedelta(days=8)  # b has now waited more than a week
        (f,) = self.find(self.ev(later), "follow_up")
        self.assertEqual({e.id for e in f.evidence}, {a.id, b.id})
        self.assertTrue(f.message.startswith("Follow up with Dana"))
        self.assertIn("Kaguya sends nothing itself", f.next_action)
        (g,) = self.find(self.ev(), "follow_up")  # today only a is due soon
        self.assertEqual([e.id for e in g.evidence], [a.id])
        self.assertIn("approaching", g.merged)  # one reminder, not two
        self.assertFalse([i for i in self.ev().surfaced if i.subject["id"] == a.id])

    def test_meaningful_priority_change(self):
        c = self.add("Grant form", due=self.day(5))  # beyond the due-soon window
        (i,) = [i for i in self.ev().surfaced if i.subject["id"] == c.id]
        self.assertEqual(i.type, "priority_change")
        self.assertIn("rose to", i.message)
        self.assertTrue(i.reason.startswith("priority normal on "))
        # nothing changed in the window: no priority change
        since = ini.local_now() - timedelta(minutes=1)  # the window is the last minute
        self.assertFalse([i for i in self.ev(since=since).surfaced
                          if "priority_change" in [i.type] + i.merged])

    def test_project_triggers(self):
        self.approve_all()  # a blocker fact
        self.add("Get budget")
        ev = self.ev()
        self.assertIn("blocked_project", self.kinds(ev))
        self.change_file("Status: on track\nStatus: behind schedule\n")
        self.approve_all()
        (s,) = [i for i in self.ev().surfaced if i.subject["kind"] == "project"
                and ("stale_status" in [i.type] + i.merged)]
        self.assertTrue(s)

    def test_no_clear_next_action(self):
        c = self.add("Get budget")
        self.cbook.defer(c.id, "later", self.day(20))
        (i,) = self.find(self.ev(), "no_next_action")
        self.assertIn("deferred or blocked", i.reason)
        self.assertEqual(i.subject["label"], "Northstar")

    def test_inactive_project(self):
        self.add("Get budget")
        self.assertEqual(self.find(self.ev(), "inactive_project"), [])
        later = self.now + timedelta(days=20)
        (i,) = self.find(self.ev(later), "inactive_project")
        self.assertIn("no approved activity since", i.reason)
        self.assertEqual(i.urgency, "low")

    def test_changed_sources_and_newly_approved_items(self):
        self.approve_all()
        ev = self.ev()
        (i,) = [x for x in ev.surfaced if x.subject["kind"] == "source"]
        self.assertEqual(i.type, "source_changed")
        self.assertIn("newly_approved", i.merged)  # one reminder per source
        self.assertTrue(any(e.kind == "change" for e in i.evidence))
        self.assertTrue(any(e.kind == "fact" for e in i.evidence))
        after = ini.local_now() + timedelta(minutes=1)
        self.assertFalse([x for x in self.ev(since=after).surfaced
                          if x.subject["kind"] == "source"])


# --- provenance, exclusions, urgency -----------------------------------------------------------

class ProvenanceTest(SecCase):
    KEYS = {"id", "type", "subject", "message", "reason", "evidence", "urgency", "confidence",
            "next_action", "requires_confirmation", "timestamp", "state"}

    def test_every_initiative_explains_itself_and_cites_evidence(self):
        self.approve_all()
        self.add("Late thing", due=self.day(-2))
        self.add("Book room", waiting_on="Dana", due=self.day(1))
        ev = self.ev()
        self.assertTrue(ev.surfaced)
        for i in ev.surfaced:
            d = i.to_dict()
            self.assertTrue(self.KEYS <= set(d), d)
            self.assertTrue(d["reason"] and d["evidence"] and d["id"] and d["evidence_key"])
            self.assertTrue(all("approved" in r for r in d["evidence"]), d["evidence"])
            self.assertIn(d["urgency"], ini.URGENCY)
            self.assertTrue(d["requires_confirmation"])
            self.assertEqual(d["state"], "proposed")
            self.assertTrue(d["command"].startswith("kaguya "))
        json.dumps(ev.to_dict())

    def test_ids_are_stable_and_keys_follow_the_evidence(self):
        c = self.add("Late thing", due=self.day(-2))
        a = self.find(self.ev(), "overdue")[0]
        b = self.find(self.ev(), "overdue")[0]
        self.assertEqual((a.id, a.evidence_key), (b.id, b.evidence_key))
        self.cbook.edit(c.id, due=self.day(-1), reason="moved")
        d = self.find(self.ev(), "overdue")[0]
        self.assertEqual(d.id, a.id)
        self.assertNotEqual(d.evidence_key, a.evidence_key)


class ExclusionTest(SecCase):
    def everything(self, ev):
        rows = ev.surfaced + ev.open_shown + [i for i, _ in ev.held + ev.suppressed]
        return {e.id for i in rows for e in i.evidence}

    def test_revoked_disabled_pending_rejected_and_deleted_evidence_is_never_used(self):
        self.approve_all()
        late = self.add("Late thing", due=self.day(-1))
        done = self.add("Done thing", due=self.day(-1))
        gone = self.add("Gone thing", due=self.day(-1))
        self.cbook.complete(done.id, "done")
        self.cbook.delete(gone.id, confirmed=True)
        run_extraction(self.policy, self.source.id, commit=True)  # a pending candidate
        pending = self.candidate()
        used = self.everything(self.ev())
        self.assertIn(late.id, used)
        self.assertFalse({gone.id, pending.id} & used)
        self.assertFalse([i for i in self.ev().surfaced if i.subject["id"] in (done.id, gone.id)])
        self.assertNotIn("dean", json.dumps(self.ev().to_dict()).lower())
        self.queue.reject(pending.id)
        self.assertNotIn("dean", json.dumps(self.ev().to_dict()).lower())
        self.policy.set_enabled(self.source.id, False)
        self.assertEqual(self.everything(self.ev()), set())
        self.policy.set_enabled(self.source.id, True)
        self.assertIn(late.id, self.everything(self.ev()))
        self.policy.revoke_source(self.source.id)
        self.assertEqual(self.everything(self.ev()), set())


class RulesTest(SecCase):
    def fake(self, type_, urgency, confidence, at, sid):
        e = mock.Mock(kind="commitment", id=sid, ref=f"[x.md:1 · approved · c {sid}]",
                      version="v", at=at, obj=mock.Mock(state="open", due=None,
                                                         updated_at=at, approved_at=at))
        return Initiative(type_, {"kind": "commitment", "id": sid, "label": sid}, sid,
                          ["because"], [e], urgency, confidence, "do it", "kaguya item x", at)

    def run_with(self, items):
        with mock.patch("kaguya.initiative._derive", return_value=(items, {})):
            return self.ev()

    def test_urgent_work_outranks_older_low_priority_reminders(self):
        old_low = self.fake("source_changed", "low", 0.9, "2026-01-01T00:00:00+00:00", "a")
        new_urgent = self.fake("overdue", "urgent", 0.95, "2026-01-02T00:00:00+00:00", "b")
        normal = self.fake("approaching", "normal", 0.9, "2026-01-03T00:00:00+00:00", "c")
        ev = self.run_with([old_low, normal, new_urgent])
        self.assertEqual([i.subject["id"] for i in ev.surfaced], ["b", "c", "a"])

    def test_low_confidence_low_importance_is_held_back(self):
        weak = self.fake("inactive_project", "low", 0.5, None, "a")
        weak_but_urgent = self.fake("overdue", "urgent", 0.5, None, "b")
        ev = self.run_with([weak, weak_but_urgent])
        self.assertEqual([i.subject["id"] for i in ev.surfaced], ["b"])
        ((held, why),) = ev.held
        self.assertEqual(held.subject["id"], "a")
        self.assertIn("low confidence", why)

    def test_reminders_about_one_subject_merge(self):
        a = self.fake("approaching", "normal", 0.9, None, "x")
        b = self.fake("priority_change", "high", 0.8, None, "x")
        ev = self.run_with([a, b])
        (i,) = ev.surfaced
        self.assertEqual((i.type, i.urgency, i.merged), ("priority_change", "high",
                                                          ["approaching"]))
        self.assertTrue(any(r.startswith("also: ") for r in i.reasons))


# --- repeats, lifecycle and audit ----------------------------------------------------------------

class RepeatTest(SecCase):
    def setUp(self):
        super().setUp()
        self.c = self.add("Late thing", due=self.day(-1))
        self.deliver_on()

    def test_no_repeat_while_evidence_is_unchanged(self):
        ev, result = self.deliver()
        self.assertGreaterEqual(result["shown"], 1)
        (i,) = self.find(ev, "overdue")
        self.assertEqual(self.records()[i.id]["state"], "shown")
        again = self.ev()
        self.assertEqual(self.find(again, "overdue"), [])
        self.assertEqual(self.find(again, "overdue", "open_shown")[0].id, i.id)
        self.cbook.edit(self.c.id, next_action="call the office", reason="clearer")
        changed = self.find(self.ev(), "overdue")
        self.assertEqual(len(changed), 1)
        self.assertIn("evidence changed", changed[0].note)

    def test_reminder_after_the_interval(self):
        self.deliver()
        self.assertEqual(self.find(self.ev(self.now + timedelta(hours=2)), "overdue"), [])
        (r,) = self.find(self.ev(self.now + timedelta(hours=25)), "overdue")
        self.assertTrue(r.note.startswith("reminder"))

    def test_resolved_when_the_evidence_no_longer_applies(self):
        ev, _ = self.deliver()
        (i,) = self.find(ev, "overdue")
        self.cbook.complete(self.c.id, "done")
        ev = self.ev()
        self.assertIn(i.id, [r["id"] for r in ev.resolved])
        ini.deliver(self.policy, ev)
        self.assertEqual(self.records()[i.id]["state"], "resolved")
        self.assertEqual(self.ev().resolved, [])


class LifecycleTest(SecCase):
    def setUp(self):
        super().setUp()
        self.c = self.add("Late thing", due=self.day(-1))
        self.life = ini.Lifecycle(self.policy, self.now)
        self.target = self.find(self.ev(), "overdue")[0]

    def untouched(self):
        return {n: (self.data_dir / n).read_bytes()
                for n in ("commitments.json", "facts.json", "projects.json", "config.json")
                if (self.data_dir / n).exists()}

    def test_acknowledge_hides_it_until_the_evidence_changes(self):
        before = self.untouched()
        self.life.acknowledge(self.target.id[:8])
        self.assertEqual(self.untouched(), before)  # the commitment itself is untouched
        ev = self.ev()
        self.assertEqual(self.find(ev, "overdue"), [])
        (s, why) = next(t for t in ev.suppressed if t[0].id == self.target.id)
        self.assertIn("acknowledged", why)
        self.cbook.edit(self.c.id, due=self.day(-3), reason="earlier")
        self.assertEqual(len(self.find(self.ev(), "overdue")), 1)

    def test_snooze_with_reason_uses_the_default_duration(self):
        before = self.untouched()
        _, rec = self.life.snooze(self.target.id, reason="at the dentist")
        self.assertEqual(self.untouched(), before)
        until = datetime.fromisoformat(rec["snoozed_until"])
        self.assertAlmostEqual((until - self.now).total_seconds(), 24 * 3600, delta=60)
        self.assertEqual(self.find(self.ev(self.now + timedelta(hours=23)), "overdue"), [])
        self.assertEqual(len(self.find(self.ev(self.now + timedelta(hours=25)), "overdue")), 1)

    def test_snooze_until_a_time_and_refusals(self):
        _, rec = self.life.snooze(self.target.id, until=(self.now + timedelta(hours=3))
                                  .strftime("%Y-%m-%dT%H:%M"))
        self.assertEqual(rec["state"], "snoozed")
        with self.assertRaises(ini.InitiativeError):
            self.life.snooze(self.target.id)  # neither reason nor time
        with self.assertRaises(ini.InitiativeError):
            self.life.snooze(self.target.id, until="2000-01-01")
        with self.assertRaises(ini.InitiativeError):
            self.life.dismiss(self.target.id, "  ")
        self.assertEqual(len(self.events(EventType.INITIATIVE_REFUSED)), 3)

    def test_dismiss_with_reason(self):
        before = self.untouched()
        _, rec = self.life.dismiss(self.target.id, "handled by phone")
        self.assertEqual(self.untouched(), before)
        self.assertEqual((rec["state"], rec["reason"]), ("dismissed", "handled by phone"))
        self.assertEqual(self.find(self.ev(), "overdue"), [])
        self.assertEqual(self.c.state, S.OPEN)

    def test_transitions_are_audited_without_titles_or_source_text(self):
        self.life.acknowledge(self.target.id)
        self.life.snooze(self.target.id, reason="busy")
        events = self.events(EventType.INITIATIVE_CHANGED)
        self.assertEqual([(e.details["from_state"], e.details["to_state"]) for e in events],
                         [("proposed", "acknowledged"), ("acknowledged", "snoozed")])
        for e in events:
            self.assertEqual(set(e.details), {"id", "type", "subject_kind", "subject_id",
                                              "from_state", "to_state", "reason", "until"})
            self.assertNotIn("Late thing", json.dumps(e.details))
            self.assertNotIn("TODO", json.dumps(e.details))
        raw = (self.data_dir / "initiatives.json").read_text()
        self.assertNotIn("Late thing", raw)
        self.assertNotIn("TODO", raw)
        self.store.audit.verify()

    def test_unknown_initiative_is_refused_and_audited(self):
        from kaguya.errors import RecordNotFound
        with self.assertRaises(RecordNotFound):
            self.life.acknowledge("ffffffff")
        (e,) = self.events(EventType.INITIATIVE_REFUSED)
        self.assertEqual(e.details["to_state"], "acknowledged")


# --- settings, quiet hours, minimum urgency -----------------------------------------------------

class SettingsTest(SecCase):
    def test_safe_defaults(self):
        s = delivery.load(self.store)
        self.assertEqual(s, delivery.DEFAULTS)
        self.assertFalse(s["delivery"])
        ev = self.ev()
        self.assertFalse(ev.can_deliver)
        self.assertIn("delivery is off", ev.delivery_note)

    def test_changes_need_confirmation_and_are_audited(self):
        settings = delivery.Settings(self.policy)
        with self.assertRaises(ConfirmationRequired):
            settings.change("delivery", "on")
        self.assertFalse((self.data_dir / "settings.json").exists())
        with self.assertRaises(delivery.SettingsError):
            settings.change("quiet_hours", "25:00-07:00", confirmed=True)
        with self.assertRaises(delivery.SettingsError):
            settings.change("volume", "11", confirmed=True)
        self.assertEqual(len(self.events(EventType.SETTINGS_REFUSED)), 3)
        self.assertEqual(settings.change("minimum_urgency", "high", confirmed=True),
                         ("low", "high"))
        (e,) = self.events(EventType.SETTINGS_CHANGED)
        self.assertEqual(e.details, {"setting": "minimum_urgency", "from": "low", "to": "high"})

    def test_cli_set_requires_yes_without_a_terminal(self):
        code, _, err = self.run_cli("secretary", "set", "delivery", "on")
        self.assertEqual(code, 2)
        self.assertFalse(delivery.load(self.store)["delivery"])
        code, out, _ = self.run_cli("secretary", "set", "delivery", "on", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("off -> on", out)
        code, out, _ = self.run_cli("secretary", "settings")
        self.assertIn("delivery: on  (changed by you)", out)

    def test_never_creates_the_data_directory(self):
        missing = Path(self.tmp.name) / "no-such-dir" if hasattr(self, "tmp") else \
            self.data_dir.parent / "no-such-dir"
        store = Store(missing)
        from kaguya.permissions import SourcePolicy
        with self.assertRaises(delivery.DataDirectoryMissing):
            delivery.Settings(SourcePolicy(store)).change("delivery", "on", confirmed=True)
        self.assertFalse(missing.exists())

    def test_quiet_hours(self):
        def at(h, m=0):
            return self.now.replace(hour=h, minute=m)

        s = {"quiet_hours": "22:00-07:00"}
        self.assertTrue(delivery.in_quiet_hours(s, at(23))[0])
        self.assertTrue(delivery.in_quiet_hours(s, at(6, 59))[0])
        self.assertFalse(delivery.in_quiet_hours(s, at(7))[0])
        self.assertFalse(delivery.in_quiet_hours({"quiet_hours": "off"}, at(23))[0])
        self.assertTrue(delivery.in_quiet_hours({"quiet_hours": "13:00-14:00"}, at(13, 30))[0])
        late = self.add("Late thing", due=self.day(-1))
        soon = self.add("Soon thing", due=self.day(3))
        self.set("delivery", "on")  # quiet hours stay at the default 22:00-07:00
        ev = self.ev(at(23))
        self.assertEqual([i.subject["id"] for i in ev.deliver if i.subject["kind"] ==
                          "commitment"], [late.id])  # only urgent work during quiet hours
        self.assertTrue(any(i.subject["id"] == soon.id and "quiet hours" in why
                            for i, why in ev.held))
        ev = self.ev(at(9))
        self.assertTrue({late.id, soon.id} <= {i.subject["id"] for i in ev.deliver})

    def test_minimum_urgency(self):
        self.add("Soon thing", due=self.day(3))
        self.set("minimum_urgency", "high")
        ev = self.ev()
        self.assertEqual(self.find(ev, "approaching"), [])
        self.assertTrue(any("below your minimum urgency" in why for _, why in ev.held))


# --- paused, preview safety, briefing order, focus recovery ----------------------------------------

class PausedAndPreviewTest(SecCase):
    def setUp(self):
        super().setUp()
        self.approve_all()
        self.add("Late thing", due=self.day(-1))
        self.deliver_on()

    def watched(self, fn):
        opened, real_open = [], builtins.open

        def spy(path, *a, **k):
            opened.append(str(path))
            return real_open(path, *a, **k)

        with mock.patch("builtins.open", spy), \
                mock.patch("os.walk", side_effect=AssertionError("source listed")), \
                mock.patch("kaguya.initiative.local_now", return_value=self.now):
            fn()
        return [p for p in opened if p.startswith(str(self.fixture_root))]

    def test_paused_observes_nothing_and_delivers_nothing(self):
        self.policy.set_secretary_mode(False)
        before = self.snapshot()

        def run():
            ev = self.ev()
            self.assertFalse(ev.can_deliver)
            self.assertIn("Secretary Mode is paused", ev.delivery_note)
            self.assertEqual(ini.deliver(self.policy, ev), {"shown": 0, "resolved": 0})
            self.run_cli("secretary", "brief")
            self.run_cli("secretary", "preview", "--json")
            for q in ("I'm back", "what did I miss?", "what needs my attention?",
                      "what should I focus on now?"):
                r = ask.respond(self.policy, q, on=self.today)
                self.assertIn(ini.NOTHING_OBSERVED, r["context"])
        self.assertEqual(self.watched(run), [])
        self.assertEqual(self.snapshot(), before)

    def test_preview_never_delivers_or_writes(self):
        before = self.snapshot()
        opened = self.watched(lambda: (self.run_cli("secretary", "preview"),
                                       self.run_cli("secretary", "preview", "--json")))
        self.assertEqual(opened, [])
        self.assertEqual(self.snapshot(), before)
        code, out, _ = self.run_cli("secretary", "preview", "--json")
        data = json.loads(out)
        self.assertTrue(data["would_record_shown"])
        self.assertEqual(self.store.initiative_records(), [])

    def test_brief_for_another_date_and_with_delivery_off_write_nothing(self):
        before = self.snapshot()
        self.run_cli("secretary", "brief", "--date", self.day(1))
        self.assertEqual(self.snapshot(), before)
        self.set("delivery", "off")
        before = self.snapshot()
        self.run_cli("secretary", "brief")
        self.assertEqual(self.snapshot(), before)

    def test_brief_records_delivery_and_audits_it(self):
        code, out, _ = self.run_cli("secretary", "brief")
        self.assertEqual(code, 0)
        self.assertIn("Recorded ", out)
        (e,) = self.events(EventType.SECRETARY_DELIVERED)
        self.assertTrue(e.details["shown"])
        self.assertNotIn("Late thing", json.dumps(e.details))
        code, out, _ = self.run_cli("secretary", "brief")
        self.assertIn("shown earlier and unchanged", out)


class BriefOrderTest(SecCase):
    def test_sections_in_order_short_and_focus_on_the_ready_step(self):
        self.approve_all()
        late = self.add("Submit report", due=self.day(-1))
        data = self.add("Collect data", due=self.day(2))
        self.add("Book room", waiting_on="Dana", due=self.day(2))
        self.add("Tidy notes", due=self.day(3))
        self.cbook.set_dependencies(late.id, [data.id])
        run_extraction(self.policy, self.source.id, commit=True)  # a review item
        code, out, _ = self.run_cli("secretary", "brief", "--date", self.today.isoformat())
        order = ["Recommended focus", "Urgent", "Approaching", "Meaningful changes",
                 "Blockers and conflicts", "Follow-ups and reviews due",
                 "Awaiting your review", "One next step"]
        positions = [out.index(t) for t in order]
        self.assertEqual(positions, sorted(positions), out)
        focus = out[out.index("Recommended focus"):out.index("Urgent")]
        self.assertIn("Collect data", focus)  # not the blocked overdue work
        self.assertIn("unblocks Submit report", focus)
        self.assertIn("One next step: next step for Collect data", out)
        self.assertLess(len(out.splitlines()), 40)  # short
        code, out, _ = self.run_cli("secretary", "brief", "--json")
        b = json.loads(out)
        self.assertEqual(b["order"], ["focus", "urgent", "approaching", "changes", "blockers",
                                      "follow_ups", "review", "next_step"])
        self.assertEqual(set(b["sections"]), set(b["order"][1:6]))
        self.assertTrue(all(len(v) <= ini.BRIEF_LIMIT for v in b["sections"].values()))
        self.assertEqual(b["review"]["candidate"], 1)


class FocusRecoveryTest(SecCase):
    QUESTIONS = ("I'm back", "what did I miss?", "what needs my attention?",
                 "what should I focus on now?")

    def setUp(self):
        super().setUp()
        self.approve_all()
        self.add("Late thing", due=self.day(-1))
        self.add("Book room", waiting_on="Dana", due=self.day(1))

    def test_each_answer_is_grounded_read_only_and_says_nothing_was_observed(self):
        before = self.snapshot()
        for q in self.QUESTIONS:
            with self.subTest(q=q):
                r = self.ask_at(q)
                self.assertEqual(r["kind"], "answer")
                self.assertIn(ini.NOTHING_OBSERVED, r["context"])
                self.assertTrue(r["evidence"], r)
                self.assert_cited(r)
        self.assertEqual(self.snapshot(), before)
        self.assertTrue(self.ask_at("I'm back")["answer"].startswith("Welcome back. Since "))
        self.assertTrue(self.ask_at("what should I focus on now?")["answer"]
                        .startswith("Focus on Late thing now"))
        self.assertRegex(self.ask_at("what needs my attention?")["answer"],
                         r"^\d+ thing\(s\) need your attention\. First: Late thing is overdue")

    def test_mode_off_periods_are_named(self):
        self.policy.set_secretary_mode(False)
        self.policy.set_secretary_mode(True)
        later = ini.local_now() + timedelta(minutes=5)
        r = self.ask_at("what did I miss?", later)
        self.assertTrue(any(c.startswith("Secretary Mode was off from") for c in r["context"]),
                        r["context"])
        self.policy.set_secretary_mode(False)
        r = self.ask_at("I'm back", later)
        self.assertTrue(any(c.startswith("Secretary Mode was off") and c.endswith("to now.")
                            for c in r["context"]), r["context"])

    def test_today_focus_question_is_unchanged(self):
        r = self.ask_at("what should I focus on today?")
        self.assertNotIn(ini.NOTHING_OBSERVED, r["context"])  # the Milestone 5 answer


class SecretaryBoundaryTest(SecCase):
    def test_new_modules_import_no_network_or_model_code(self):
        banned = {"urllib", "http", "socket", "requests", "subprocess", "ssl", "asyncio",
                  "threading", "multiprocessing", "sched"}
        for name in ("initiative.py", "delivery.py"):
            tree = ast.parse((KAGUYA / name).read_text())
            for node in ast.walk(tree):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    mods = [a.name for a in node.names] if isinstance(node, ast.Import) \
                        else [node.module or ""]
                    for m in mods:
                        self.assertNotIn(m.split(".")[0], banned, name)
