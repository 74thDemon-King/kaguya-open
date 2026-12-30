"""Desktop read models: states, caps, reasons, progressive disclosure, truthfulness, no writes."""

import builtins
import json
from datetime import date
from pathlib import Path
from unittest import mock

from kaguya import ask, views
from kaguya.commitments import CommitmentBook
from kaguya.indexer import run_index
from kaguya.models import Commitment, ItemKind
from kaguya.permissions import SourcePolicy
from kaguya.projects import ProjectBook
from kaguya.store import Store

from .helpers import FixtureCase
from .test_briefing import candidate, closure

TODAY = date(2027, 1, 10)
LEVEL3_KEYS = {"history", "provenance", "source_text", "source_sha256", "evidence", "fields"}
FALSE_CLAIMS = ("listening", "watching", "monitoring", "recording", "observing your screen")


def keys_in(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k
            yield from keys_in(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from keys_in(v)


def all_views(policy, on=TODAY):
    return {"today": views.today(policy, on), "projects": views.projects(policy, on),
            "commitments": views.commitments(policy, on), "review": views.review(policy),
            "sources": views.sources(policy), "activity": views.activity(policy),
            "status": views.status(policy)}


class ViewCase(FixtureCase):
    """An approved fixture source, Secretary Mode paused, and helpers to add state."""

    def setUp(self):
        super().setUp()
        self.policy.set_secretary_mode(True)
        self.source = self.approve_fixture()
        self.policy.set_secretary_mode(False)
        self.n = 0

    def add(self, title, **kw):
        self.n += 1
        kw.setdefault("next_action", f"next step for {title}")
        c = Commitment(title=title, source_id=self.source.id, source_path="notes/plan.md",
                       line=self.n, source_text=f"TODO: {title}", rule="marker:todo",
                       created_at="2027-01-01T00:00:00+00:00", **kw)
        c.approve()
        self.store.save_commitment(c)
        return c

    def enqueue(self, *items):
        self.store.save_queue_items(list(self.store.queue_items()) + list(items))

    def shown_ids(self, t):
        ids = [t["primary"]["id"]] if t["primary"] else []
        ids += [s["id"] for s in t["suggestions"]]
        for name in ("urgent", "upcoming"):
            ids += [c["id"] for c in t[name]["items"]]
        return ids


class EmptyStateTest(ViewCase):
    def test_nothing_stored_gives_calm_empty_states(self):
        t = views.today(self.policy, TODAY)
        self.assertIsNone(t["primary"])
        self.assertTrue(t["primary_empty"])
        self.assertEqual(t["suggestions"], [])
        for name in ("urgent", "upcoming", "waiting", "deferred_due"):
            self.assertEqual(t[name]["items"], [])
            self.assertTrue(t[name]["empty"], name)
        self.assertEqual(t["review"]["pending"], 0)
        self.assertEqual(t["review"]["empty"], "Nothing is awaiting review.")
        self.assertIn("No projects yet", views.projects(self.policy, TODAY)["empty"])
        self.assertEqual(views.commitments(self.policy, TODAY)["empty"], "No open commitments.")
        self.assertEqual(views.review(self.policy)["empty"], "Nothing is awaiting review.")

    def test_missing_data_directory_is_never_created(self):
        missing = self.tmp / "never-created"
        policy = SourcePolicy(Store(missing))
        payload = all_views(policy)
        self.assertFalse(missing.exists())
        self.assertIsNone(payload["today"]["primary"])
        self.assertEqual(payload["activity"]["empty"], "No activity recorded yet.")
        self.assertIn("No approved sources", payload["sources"]["empty"])
        self.assertFalse(payload["status"]["data_directory"]["exists"])
        ask.respond(policy, "what should I focus on today?", on=TODAY)
        self.assertFalse(missing.exists())


class NormalStateTest(ViewCase):
    def test_one_primary_focus_and_at_most_three_suggested_actions(self):
        for i in range(8):
            self.add(f"task {i}", due=f"2027-01-{15 + i}")
        t = views.today(self.policy, TODAY)
        self.assertIsNotNone(t["primary"])
        self.assertLessEqual(1 + len(t["suggestions"]), views.MAX_SUGGESTIONS)
        self.assertEqual(views.MAX_SUGGESTIONS, 3)

    def test_every_recommendation_has_a_reason(self):
        for i in range(4):
            self.add(f"task {i}", due=f"2027-01-{11 + i}")
        self.enqueue(candidate("q1"))
        t = views.today(self.policy, TODAY)
        cards = [t["primary"]] + t["suggestions"] + t["urgent"]["items"] + t["upcoming"]["items"]
        for card in cards:
            self.assertTrue(card["why"], card["title"])
            self.assertTrue(all(isinstance(r, str) and r for r in card["why"]))
        for card in views.commitments(self.policy, TODAY)["items"]:
            self.assertTrue(card["why"])

    def test_next_line_never_just_repeats_the_title(self):
        c = self.add("Send agenda", next_action="Send agenda", due="2027-01-12")
        t = views.today(self.policy, TODAY)
        self.assertEqual(t["primary"]["id"], c.id)
        self.assertNotEqual(t["primary"]["line"], "Next: Send agenda")
        self.add("Book room", next_action="call facilities", due="2027-01-20")
        lines = {x["title"]: x["line"] for x in [views.today(self.policy, TODAY)["primary"]]
                 + views.today(self.policy, TODAY)["suggestions"]}
        self.assertEqual(lines["Book room"], "Next: call facilities")
        cards = {x["title"]: x for x in views.commitments(self.policy, TODAY)["items"]}
        self.assertIsNone(cards["Send agenda"]["next_action"])
        self.assertEqual(cards["Book room"]["next_action"], "call facilities")


class UrgentStateTest(ViewCase):
    def test_overdue_first_flagged_and_never_shown_twice(self):
        late = self.add("late report", due="2027-01-05")
        tomorrow = self.add("tomorrow", due="2027-01-11")
        later = self.add("next week", due="2027-01-16")
        extra = [self.add(f"overdue {i}", due=f"2027-01-0{i + 6}") for i in range(3)]
        t = views.today(self.policy, TODAY)
        self.assertEqual(t["primary"]["id"], late.id)
        self.assertTrue(t["primary"]["overdue"])
        shown = self.shown_ids(t)
        self.assertEqual(len(shown), len(set(shown)), "an item appears twice on Today")
        self.assertEqual(set(shown), {late.id, tomorrow.id, later.id} | {c.id for c in extra})
        self.assertIn(tomorrow.id, [c["id"] for c in t["urgent"]["items"]]
                      + [s["id"] for s in t["suggestions"]])
        self.assertIn(later.id, [c["id"] for c in t["upcoming"]["items"]])

    def test_sections_show_at_most_five_and_count_the_rest(self):
        for i in range(12):
            self.add(f"overdue {i}", due="2027-01-0%d" % (i % 8 + 1))
        t = views.today(self.policy, TODAY)
        urgent = t["urgent"]
        self.assertEqual(len(urgent["items"]), views.LIMIT)
        self.assertEqual(urgent["total"], 12 - 1 - len(t["suggestions"]))
        self.assertEqual(urgent["more"], urgent["total"] - views.LIMIT)
        for name in ("upcoming", "waiting", "deferred_due"):
            self.assertLessEqual(len(t[name]["items"]), views.LIMIT)

    def test_urgent_empty_message_points_above_when_focus_holds_it(self):
        self.add("only one", due="2027-01-09")
        t = views.today(self.policy, TODAY)
        self.assertEqual(t["urgent"]["items"], [])
        self.assertEqual(t["urgent"]["empty"],
                         "Nothing else is urgent; anything urgent is shown above.")


class BlockedStateTest(ViewCase):
    def test_waiting_and_blocked_are_listed_with_reasons_not_as_focus(self):
        first = self.add("collect forms", due="2027-01-20")
        waiting = self.add("signed contract", waiting_on="legal", due="2027-01-11")
        blocked = self.add("file report", depends_on=[first.id], due="2027-01-12")
        t = views.today(self.policy, TODAY)
        self.assertEqual(t["primary"]["id"], first.id)
        self.assertNotIn(waiting.id, [s["id"] for s in t["suggestions"]])
        waiting_ids = [c["id"] for c in t["waiting"]["items"]]
        self.assertIn(waiting.id, waiting_ids)
        why = " ".join(next(c for c in t["waiting"]["items"] if c["id"] == waiting.id)["why"])
        self.assertIn("legal", why)
        ProjectBook(self.policy).add("Contracts", [self.source.id], "negotiation")
        card = views.projects(self.policy, TODAY)["items"][0]
        self.assertIn("waiting", card["line"])
        self.assertEqual(card["next_commitment"], first.id)
        detail = views.detail(self.policy, "project", "Contracts", TODAY)
        self.assertEqual({b["id"] for b in detail["blockers"]}, {waiting.id, blocked.id})
        self.assertTrue(all(b["why"] for b in detail["blockers"]))


class ReviewStateTest(ViewCase):
    def setUp(self):
        super().setUp()
        self.c = self.add("open task", due="2027-01-20")
        self.enqueue(candidate("cand0001", next_action=""), candidate("cand0002"),
                   closure("clos0001", commitment_id=self.c.id))

    def test_today_counts_review_and_suggests_it(self):
        t = views.today(self.policy, TODAY)
        self.assertEqual(t["review"]["pending"], 3)
        self.assertEqual((t["review"]["candidates"], t["review"]["closures"]), (2, 1))
        review = [s for s in t["suggestions"] if s["kind"] == "review"]
        self.assertEqual(review[0]["title"], "Review 3 suggestions")
        self.assertIn("nothing becomes a commitment", review[0]["why"][0])

    def test_review_view_shows_kind_source_reason_confidence_and_actions(self):
        items = views.review(self.policy)["items"]
        self.assertEqual([i["item_kind"] for i in items],
                         [ItemKind.CLOSURE, ItemKind.CANDIDATE, ItemKind.CANDIDATE])
        closure_card = items[0]
        self.assertEqual(closure_card["confidence"], "rule signal")
        self.assertIn("stays open until you approve", closure_card["label"])
        bare = next(i for i in items if i["id"] == "cand0001")
        self.assertIn("needs a next action", bare["line"])
        self.assertEqual(bare["source"], "notes/plan.md:2")
        for card in items:
            self.assertEqual(card["actions"], ["approve", "reject", "defer"])
            self.assertTrue(card["why"])


class ProgressiveDisclosureTest(ViewCase):
    def setUp(self):
        super().setUp()
        self.c = self.add("disclosed", due="2027-01-11", source_hash="abc")
        CommitmentBook(self.policy).start(self.c.id)
        self.enqueue(candidate("cand0001"))
        ProjectBook(self.policy).add("Proj", [self.source.id], "drafting")

    def test_views_hold_no_level_three_data(self):
        for name, payload in all_views(self.policy).items():
            if name == "activity":
                continue  # activity lists event summaries; raw details are behind detail()
            found = LEVEL3_KEYS & set(keys_in(payload))
            self.assertEqual(found, set(), name)
            self.assertNotIn("TODO: disclosed", json.dumps(payload), name)
        for cat in views.activity(self.policy)["categories"]:
            for item in cat["items"]:
                self.assertEqual(set(item), {"id", "time", "ago", "summary", "event_type"})

    def test_detail_holds_evidence_history_and_actions(self):
        d = views.detail(self.policy, "commitment", self.c.id[:8], TODAY)
        self.assertEqual(d["provenance"]["source_text"], "TODO: disclosed")
        self.assertTrue(d["history"])
        self.assertIn("pause", [a["action"] for a in d["actions"]])
        q = views.detail(self.policy, "queue", "cand0001", TODAY)
        self.assertEqual(q["evidence"]["source_text"], "TODO: x")
        p = views.detail(self.policy, "project", "Proj", TODAY)
        self.assertEqual([c["id"] for c in p["commitments"]], [self.c.id])
        self.assertEqual(p["history"][0]["event"], "project.created")


class StatusTruthfulnessTest(ViewCase):
    def test_paused_is_explicit_and_nothing_claims_to_be_active(self):
        s = views.status(self.policy)
        self.assertFalse(s["secretary_mode"]["on"])
        self.assertEqual(s["secretary_mode"]["label"], "Paused")
        self.assertIn("not reading any source", s["secretary_mode"]["sentence"])
        self.assertFalse(views.today(self.policy, TODAY)["status"]["secretary_mode"]["on"])
        for src in views.sources(self.policy)["items"]:
            self.assertIn("Secretary Mode is paused", src["privacy"])

    def test_microphone_screen_and_cloud_are_never_active(self):
        for mode in (False, True):
            self.policy.set_secretary_mode(mode)
            s = views.status(self.policy)
            for key in ("microphone", "screen", "cloud"):
                self.assertIs(s[key]["active"], False, key)
                self.assertIs(s[key]["available"], False, key)
            self.assertEqual((s["microphone"]["label"], s["screen"]["label"],
                              s["cloud"]["label"]), ("Unavailable", "No access", "None"))
            self.assertIs(s["voice"]["available"], False)
            self.assertEqual(s["voice"]["label"], "Off")            # off until the owner enables it
            self.assertIn("on this Mac", s["privacy"])
            self.assertEqual([a["action"] for a in s["secretary_mode"]["actions"]],
                             ["secretary_off" if mode else "secretary_on"])
            if mode:
                self.assertIn("only when you start a refresh", s["secretary_mode"]["sentence"])
                self.assertIn("only when you start a refresh", s["privacy"])
            else:
                self.assertIn("reads no folder at all", s["privacy"])

    def test_no_view_or_static_text_implies_monitoring(self):
        self.add("a task", due="2027-01-11")
        text = json.dumps(all_views(self.policy)).lower()
        static = Path(views.__file__).resolve().parents[1] / "kaguya_desktop" / "static"
        study, core = static / "render-study", static / "core"
        # the live page names the state only for the real push-to-talk session (Milestone 21):
        # the key of the core caption's line, the session's state and the Start/Stop control
        caption_key = '  listening: "taking in a request you started.",'
        voice_words = ('listening: "listening. press stop listening', "start listening",
                       "stop listening", '"listening"')
        named = ""
        for f in static.rglob("*"):   # every text file, the study included
            if f.suffix in {".html", ".css", ".js", ".svg", ".json", ".md", ".txt"}:
                if study in f.parents or core in f.parents:
                    named += f.read_text().lower()
                elif f == static / "app.js":
                    page = f.read_text().lower()
                    start, end = page.index("/* --- voice: push to talk"), page.index("/* --- ask (")
                    voice_js, rest = page[start:end], page[:start] + page[end:]
                    self.assertEqual(rest.count("listening"), 1)
                    for allowed in voice_words:
                        voice_js = voice_js.replace(allowed, "")
                    text += rest.replace(caption_key, "") + voice_js
                elif f == static / "index.html":
                    text += f.read_text().lower().replace("start listening", "")
                else:
                    text += f.read_text().lower()
        for word in FALSE_CLAIMS:
            self.assertNotIn(word, text)
        # The render study (Milestone 17) and the core it shares with the live page
        # (Milestone 18) name the voice session's `listening` state, as the voice contract
        # does; they may say nothing else here, and the study must say that no microphone
        # is used.
        for word in FALSE_CLAIMS[1:]:
            self.assertNotIn(word, named)
        self.assertIn("no microphone, speaker or voice provider is used",
                      (study / "index.html").read_text().lower())


class ReadOnlyTest(ViewCase):
    def setUp(self):
        super().setUp()
        self.c = self.add("task", due="2027-01-09")
        self.enqueue(candidate("cand0001"))
        ProjectBook(self.policy).add("Proj", [self.source.id])

    def snapshot(self):
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns)
                for p in sorted(self.data_dir.iterdir()) if p.is_file() and p.name != ".lock"}

    def test_views_details_and_ask_write_nothing_and_open_no_source(self):
        before = self.snapshot()
        opened = []
        real_open = builtins.open

        def spy(path, *a, **kw):
            opened.append(str(path))
            return real_open(path, *a, **kw)

        with mock.patch("builtins.open", spy), mock.patch("io.open", spy):
            all_views(self.policy)
            views.detail(self.policy, "commitment", self.c.id, TODAY)
            views.detail(self.policy, "queue", "cand0001", TODAY)
            views.detail(self.policy, "project", "Proj", TODAY)
            views.detail(self.policy, "source", self.source.id, TODAY)
            for q in ("what should I focus on today?", "where are we with Proj?",
                      f"explain {self.c.id[:8]}", "open the project context for Proj"):
                ask.respond(self.policy, q, on=TODAY)
        self.assertEqual(self.snapshot(), before)
        root = str(self.fixture_root)
        self.assertEqual([p for p in opened if p.startswith(root)], [])


class ActivityTest(ViewCase):
    def test_categories_follow_the_audit_log(self):
        self.assertEqual(views.category_of("index.run"), "observed")
        self.assertEqual(views.category_of("extract.run"), "inferred")
        self.assertEqual(views.category_of("queue.added"), "proposed")
        self.assertEqual(views.category_of("queue.approved"), "approved")
        self.assertEqual(views.category_of("commitment.changed"), "acted")
        self.assertEqual(views.category_of("queue.rejected"), "discarded")
        self.assertEqual(views.category_of("commitment.changed", "refused"), "discarded")
        a = views.activity(self.policy)
        self.assertEqual([c["key"] for c in a["categories"]],
                         ["observed", "inferred", "proposed", "approved", "acted", "discarded"])
        approved = next(c for c in a["categories"] if c["key"] == "approved")
        self.assertGreaterEqual(approved["total"], 1)  # the source approval
        acted = next(c for c in a["categories"] if c["key"] == "acted")
        self.assertIn("Secretary Mode paused", [i["summary"] for i in acted["items"]])


class PresenceTest(ViewCase):
    """Kaguya's one-word state comes from stored data, with Paused first."""

    def presence(self):
        return views.presence(self.policy, TODAY)

    def test_calm_when_nothing_needs_you(self):
        self.policy.set_secretary_mode(True)
        p = self.presence()
        self.assertEqual((p["state"], p["label"]), ("calm", "Calm"))
        self.assertEqual(p["sentence"], "Nothing needs you right now.")

    def test_focused_review_and_alert(self):
        self.policy.set_secretary_mode(True)
        self.add("normal work", due="2027-01-20")
        self.assertEqual(self.presence()["state"], "focused")
        self.enqueue(candidate("cand0001"))
        p = self.presence()
        self.assertEqual(p["state"], "review")
        self.assertEqual(p["sentence"], "1 suggestion awaits your decision.")
        self.add("late", due="2027-01-02")
        p = self.presence()
        self.assertEqual(p["state"], "alert")
        self.assertEqual(p["sentence"], "1 commitment is overdue or critical.")
        self.assertEqual(p["counts"], {"review": 1, "commitments": 2, "alert": 1})

    def test_paused_comes_first_and_still_mentions_overdue_work(self):
        self.add("late", due="2027-01-02")
        p = self.presence()
        self.assertEqual((p["state"], p["label"]), ("paused", "Paused"))
        self.assertIn("reads nothing", p["sentence"])
        self.assertIn("1 commitment overdue or critical", p["sentence"])

    def test_status_carries_presence(self):
        self.assertEqual(views.status(self.policy, on=TODAY)["presence"]["state"], "paused")
        self.assertEqual(views.today(self.policy, TODAY)["status"]["presence"]["state"], "paused")


class TodayCompositionTest(ViewCase):
    def ring(self, orbit, key):
        return next(r for r in orbit["rings"] if r["key"] == key)

    def test_orbit_places_work_by_urgency_with_focus_at_the_center(self):
        late = self.add("late", due="2027-01-05")
        soon = self.add("tomorrow", due="2027-01-11")
        week = self.add("next week", due="2027-01-15")
        waiting = self.add("waiting", waiting_on="Ana", due="2027-01-12")
        self.enqueue(candidate("cand0001"))
        o = views.today(self.policy, TODAY)["orbit"]
        self.assertEqual(o["center"]["id"], late.id)
        self.assertEqual(o["center"]["tone"], "urgent")
        now = [i["id"] for i in self.ring(o, "now")["items"]]
        self.assertIn(soon.id, now)
        self.assertIn(week.id, [i["id"] for i in self.ring(o, "soon")["items"]])
        later = self.ring(o, "later")["items"]
        self.assertEqual([i["id"] for i in later], [waiting.id, "review"])
        self.assertEqual(later[1]["title"], "1 suggestion to review")
        placed = [i["id"] for r in o["rings"] for i in r["items"]]
        self.assertNotIn(late.id, placed)
        self.assertEqual(len(placed), len(set(placed)))

    def test_orbit_items_carry_their_reason_and_group(self):
        late = self.add("late", due="2027-01-05")
        soon = self.add("tomorrow", due="2027-01-11")
        self.enqueue(candidate("cand0001"))
        o = views.today(self.policy, TODAY)["orbit"]
        # without a project, related items share their source's folder name
        self.assertEqual(o["center"]["group"], "fixture_project")
        self.assertTrue(o["center"]["line"])
        item = next(i for r in o["rings"] for i in r["items"] if i["id"] == soon.id)
        self.assertEqual((item["group"], item["kind"]), ("fixture_project", "commitment"))
        self.assertTrue(item["line"])
        review = next(i for r in o["rings"] for i in r["items"] if i["id"] == "review")
        self.assertEqual((review["kind"], review["group"]), ("review", None))
        self.assertEqual(review["line"], "rule-detected suggestions await your decision")
        # a project holding the source names the group; the first project by name wins
        ProjectBook(self.policy).add("Zeta", [self.source.id])
        ProjectBook(self.policy).add("Alpha", [self.source.id])
        o = views.today(self.policy, TODAY)["orbit"]
        self.assertEqual(o["center"]["group"], "Alpha")
        self.assertEqual(o["center"]["id"], late.id)

    def test_rings_are_capped_and_count_the_rest(self):
        for i in range(9):
            self.add(f"late {i}", due="2027-01-0%d" % (i % 8 + 1))
        now = self.ring(views.today(self.policy, TODAY)["orbit"], "now")
        self.assertEqual(len(now["items"]), views.RING_LIMIT)
        self.assertGreater(now["total"], views.RING_LIMIT)
        self.assertTrue(all(i["tone"] == "urgent" for i in now["items"]))

    def test_project_and_source_state(self):
        for name in ("A", "B", "C", "D"):
            ProjectBook(self.policy).add(name, [self.source.id])
        t = views.today(self.policy, TODAY)
        self.assertEqual(len(t["projects"]["items"]), 3)
        self.assertEqual((t["projects"]["total"], t["projects"]["more"]), (4, 1))
        src = t["sources"]["items"][0]
        self.assertEqual(src["title"], "fixture_project")
        self.assertFalse(src["indexed"])
        self.assertEqual(src["line"], "Approved, not indexed yet · 0 open commitments")

    def test_no_empty_state_when_there_is_a_focus(self):
        self.add("work", due="2027-01-12")
        self.assertIsNone(views.today(self.policy, TODAY)["empty_state"])


class GuidedEmptyStateTest(ViewCase):
    def empty(self, policy=None):
        return views.today(policy or self.policy, TODAY)["empty_state"]

    def test_no_sources_names_the_first_step(self):
        e = self.empty(SourcePolicy(Store(self.tmp / "fresh")))
        self.assertEqual(e["headline"], "Nothing to work on yet.")
        self.assertEqual(e["sentence"], "No folder is approved, so Kaguya knows nothing about "
                                        "your work yet.")
        self.assertIn("Approve one folder", e["next_step"])
        self.assertEqual(e["actions"], [{"label": "Open Sources", "target": "view:sources"}])
        self.assertFalse((self.tmp / "fresh").exists())

    def test_approved_but_not_indexed(self):
        e = self.empty()
        self.assertEqual(e["sentence"], "fixture_project is approved but not indexed yet.")
        self.assertEqual(e["next_step"], "Run a supervised refresh to index it.")

    def test_indexed_without_commitments_says_so_truthfully(self):
        self.policy.set_secretary_mode(True)
        run_index(self.policy, self.source.id, commit=True)
        self.store.save_queue_items([])  # file decisions are not the point here
        e = self.empty()
        self.assertEqual(e["headline"], "Nothing is urgent today.")
        self.assertEqual(e["sentence"], "Kaguya has indexed one approved source "
                                        "(fixture_project), but no actionable commitments were found.")
        self.assertTrue(e["next_step"].startswith("Review or add a commitment"))
        self.assertEqual(e["command"], "kaguya refresh PATH")

    def test_pending_review_points_to_the_queue(self):
        self.enqueue(candidate("cand0001"), candidate("cand0002"))
        e = self.empty()
        self.assertEqual(e["headline"], "Nothing is urgent today.")
        self.assertIn("2 suggestions from your sources await review", e["sentence"])
        self.assertEqual(e["actions"][0]["target"], "view:review")

    def test_open_work_that_cannot_move_now(self):
        self.add("blocked", waiting_on="legal")
        e = self.empty()
        self.assertEqual(e["headline"], "Nothing you can act on right now.")
        self.assertIn("1 item waiting or blocked", e["sentence"])
        self.assertEqual(e["actions"][0]["target"], "view:commitments")

    def test_every_empty_state_offers_exactly_one_next_step(self):
        cases = [self.empty(SourcePolicy(Store(self.tmp / "fresh2"))), self.empty()]
        self.enqueue(candidate("cand0003"))
        cases.append(self.empty())
        for e in cases:
            self.assertEqual(set(e), {"headline", "sentence", "next_step", "command", "actions"})
            self.assertEqual(len(e["actions"]), 1)
            self.assertTrue(e["next_step"])

    def test_count_words_read_naturally(self):
        self.assertEqual(views._count(2, "approved source"), "two approved sources")
        self.assertEqual(views._count(1, "approved source"), "one approved source")
        self.assertEqual(views._count(12, "approved source"), "12 approved sources")
