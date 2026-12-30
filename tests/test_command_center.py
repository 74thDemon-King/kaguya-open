"""Milestone 12: the command center as the normal operating surface.

Every workflow is driven over the real loopback server, against a temporary data
directory and a temporary fixture folder. Each one checks that the preview writes
nothing, that the confirmation runs through the dispatcher with the prepared id,
that changed targets, inputs, permissions, Secretary Mode and sources are refused,
and that audit records carry no titles or source text.
"""

import http.client
import io
import json
import os
import threading
from contextlib import redirect_stderr
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from kaguya import automation as au, cli
from kaguya.audit import EventType
from kaguya.commitments import CommitmentBook
from kaguya.models import Commitment, CommitmentState as S, ItemKind, QueueStatus
from kaguya.projects import ProjectBook
from kaguya_desktop import server as desktop

from .helpers import FixtureCase
from .test_extraction_run import PLAN

NAME = "fixture_project"
STATUS = "Status: pilot running in two teams\n"
TEXTS = ("Draft introduction", "email tutor", "pilot running", "send the slides")
PREVIEW_EVENTS = {EventType.INDEX_PREVIEW, EventType.EXTRACT_PREVIEW, EventType.FACT_PREVIEW,
                  EventType.CLOSURES_PREVIEW}


class CommandCase(FixtureCase):
    """A fixture folder (not yet approved), an initialised data directory, Secretary Mode
    on, and the real desktop server on a loopback port."""

    def setUp(self):
        super().setUp()
        self.write("notes/plan.md", PLAN + STATUS)
        self.path = str(self.fixture_root)
        with redirect_stderr(io.StringIO()):
            cli.main(["--data-dir", str(self.data_dir), "init"], out=io.StringIO())
        self.policy.set_secretary_mode(True)
        self.srv = desktop.KaguyaServer(self.data_dir, 0, token="cc-token")
        threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    # --- HTTP ------------------------------------------------------------------------

    def raw(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=30)
        headers = {"Host": f"127.0.0.1:{self.srv.port}", "X-Kaguya-Token": "cc-token"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        out = resp.status, json.loads(resp.read() or b"{}")
        conn.close()
        return out

    def api(self, path, body=None):
        return self.raw("POST" if body is not None else "GET", path, body)[1]

    def prepare(self, kind, ref, action, inputs=None):
        return self.api("/api/action", {"kind": kind, "id": ref, "action": action,
                                        "inputs": inputs or {}})

    def confirm(self, kind, ref, action, ask, answer="yes", inputs=None):
        return self.api("/api/action", {"kind": kind, "id": ref, "action": action,
                                        "inputs": ask["inputs"] if inputs is None else inputs,
                                        "action_id": ask["action_id"], "confirm": answer})

    def stage(self, sid, stage):
        return self.api("/api/refresh", {"source": sid, "stage": stage})

    def save_stage(self, sid, stage):
        out = self.stage(sid, stage)
        ask = out["needs_confirmation"]
        self.assertIsNotNone(ask, (stage, out))
        result = self.confirm("refresh", sid, stage, ask)
        self.assertTrue(result["done"], (stage, result))
        return out, result

    # --- state -------------------------------------------------------------------------

    def approved(self):
        ask = self.prepare("folder", self.path, "approve")["needs_confirmation"]
        self.assertTrue(self.confirm("folder", self.path, "approve", ask, NAME)["done"])
        return self.policy.sources()[0]

    def data_bytes(self, skip=(".lock", "audit.jsonl")):
        return {p.name: p.read_bytes() for p in sorted(self.data_dir.iterdir())
                if p.is_file() and p.name not in skip}

    def events(self, *types):
        return [e for e in self.store.audit.read_all() if not types or e.event_type in types]

    def audit_text(self):
        return (self.data_dir / "audit.jsonl").read_text()

    def action_audit(self):
        return [e for e in self.events() if e.event_type.startswith("action.")]

    def no_folder_access(self):
        """Fail if anything lists, opens or stats a path inside the fixture folder."""
        root = str(self.fixture_root)
        inside = lambda p: str(p).startswith(root)  # noqa: E731
        real = {"walk": os.walk, "scandir": os.scandir, "listdir": os.listdir,
                "isdir": os.path.isdir, "open": open}

        def guard(name):
            def f(p, *a, **k):
                if inside(p):
                    raise AssertionError(f"{name} touched {p}")
                return real[name](p, *a, **k)
            return f
        return [mock.patch("os.walk", guard("walk")), mock.patch("os.scandir", guard("scandir")),
                mock.patch("os.listdir", guard("listdir")),
                mock.patch("os.path.isdir", guard("isdir")),
                mock.patch("builtins.open", guard("open"))]


def started(patches):
    for p in patches:
        p.start()
    return patches


def stopped(patches):
    for p in patches:
        p.stop()


# --- 1. approving and revoking sources ---------------------------------------------------

class ApproveFolderTest(CommandCase):
    def test_preparing_an_approval_reads_and_writes_nothing(self):
        before = {**self.data_bytes(skip=(".lock",))}
        guards = started(self.no_folder_access())
        try:
            body = self.prepare("folder", self.path, "approve", {"exclusions": "drafts"})
        finally:
            stopped(guards)
        ask = body["needs_confirmation"]
        self.assertEqual(ask["type"], au.TYPED_NAME)
        self.assertIn(NAME, ask["prompt"])
        self.assertTrue(ask["can_confirm"])
        self.assertTrue(ask["nothing_changed"])
        self.assertEqual(ask["scope"]["folder"], self.path)
        self.assertIn("nothing", ask["scope"]["approval_reads"])
        self.assertEqual((ask["preview"]["tier"], ask["preview"]["risk"]), (2, "medium"))
        self.assertEqual(len(ask["action_id"].split("-")), 3)  # bound to the inputs
        self.assertEqual(self.data_bytes(skip=(".lock",)), before)
        self.assertEqual(self.policy.sources(), [])

    def test_a_wrong_name_is_refused_and_audited_without_the_path(self):
        ask = self.prepare("folder", self.path, "approve")["needs_confirmation"]
        out = self.confirm("folder", self.path, "approve", ask, "fixture")
        self.assertFalse(out["done"])
        self.assertIn("type the folder's name", out["error"])
        self.assertEqual(self.policy.sources(), [])
        refused = self.events(EventType.ACTION_REFUSED)[-1]
        self.assertEqual(refused.details["type"], "source.approve")
        self.assertNotIn(self.path, json.dumps(refused.details))

    def test_the_typed_name_approves_exactly_that_folder(self):
        ask = self.prepare("folder", self.path, "approve", {"exclusions": "drafts"})[
            "needs_confirmation"]
        out = self.confirm("folder", self.path, "approve", ask, NAME)
        self.assertTrue(out["done"], out)
        (source,) = self.policy.sources()
        self.assertEqual((source.path, source.exclusions), (self.path, ["drafts"]))
        self.assertEqual(self.events(EventType.SOURCE_APPROVED)[-1].details["source_id"],
                         source.id)
        rec = self.store.action_records()[-1]
        self.assertEqual((rec["type"], rec["state"]), ("source.approve", "completed"))
        self.assertTrue(rec["target_id"].startswith("folder-"))
        for e in self.action_audit():  # action events name a hash of the folder, never it
            self.assertNotIn(self.path, json.dumps(e.details))
        self.assertFalse(self.events(EventType.INDEX_RUN, EventType.INDEX_PREVIEW))

    def test_changed_inputs_after_the_prompt_are_refused(self):
        ask = self.prepare("folder", self.path, "approve", {"exclusions": "drafts"})[
            "needs_confirmation"]
        out = self.confirm("folder", self.path, "approve", ask, NAME, inputs={"exclusions": ""})
        self.assertFalse(out["done"])
        self.assertIn("inputs differ", out["error"])
        self.assertEqual(self.policy.sources(), [])

    def test_a_different_folder_cannot_use_the_prepared_id(self):
        other = self.tmp / "other"
        other.mkdir()
        ask = self.prepare("folder", self.path, "approve")["needs_confirmation"]
        out = self.confirm("folder", str(other), "approve", ask, "other")
        self.assertFalse(out["done"])
        self.assertEqual(self.policy.sources(), [])

    def test_unsafe_overlapping_and_relative_folders_cannot_be_confirmed(self):
        self.approved()
        for path, why in ((self.path + "/notes", "inside approved source"),
                          (str(self.tmp), "contains approved source"),
                          ("/", "system or top-level"), ("notes", "full folder path")):
            with self.subTest(path=path):
                ask = self.prepare("folder", path, "approve")["needs_confirmation"]
                self.assertFalse(ask["can_confirm"])
                self.assertTrue(any(why in p for p in ask["problems"]), ask["problems"])
                out = self.confirm("folder", path, "approve", ask,
                                   os.path.basename(path.rstrip("/")) or "/")
                self.assertFalse(out["done"])
        self.assertEqual(len(self.policy.sources()), 1)

    def test_a_duplicate_approval_is_not_offered(self):
        self.approved()
        out = self.prepare("folder", self.path, "approve")
        self.assertIn("not allowed", out["error"])
        self.assertEqual(len(self.policy.sources()), 1)

    def test_a_missing_folder_is_refused_by_the_core(self):
        path = str(self.tmp / "gone")
        ask = self.prepare("folder", path, "approve")["needs_confirmation"]
        out = self.confirm("folder", path, "approve", ask, "gone")
        self.assertFalse(out["done"])
        self.assertIn("not an existing folder", out["error"])
        self.assertTrue(self.events(EventType.SOURCE_REFUSED))


class SourceLifecycleTest(CommandCase):
    def setUp(self):
        super().setUp()
        self.source = self.approved()

    def test_revoke_needs_the_typed_name(self):
        self.save_stage(self.source.id, "index")
        ask = self.prepare("source", self.source.id, "revoke")["needs_confirmation"]
        self.assertEqual(ask["type"], au.TYPED_NAME)
        self.assertFalse(ask["preview"]["reversible"])
        out = self.confirm("source", self.source.id, "revoke", ask, "yes")
        self.assertFalse(out["done"])
        self.assertEqual(len(self.policy.sources()), 1)
        out = self.confirm("source", self.source.id, "revoke", ask, NAME)
        self.assertTrue(out["done"], out)
        self.assertEqual(self.policy.sources(), [])
        self.assertIsNone(self.store.snapshot(self.source.id))
        self.assertFalse([i for i in self.store.queue_items() if i.status in QueueStatus.OPEN])

    def test_disable_and_enable_and_who_tiers_can_stop(self):
        au.Permissions(self.policy).set_tier(2, False, confirmed=True)
        # narrowing access is never refused by a tier...
        ask = self.prepare("source", self.source.id, "disable")["needs_confirmation"]
        self.assertTrue(self.confirm("source", self.source.id, "disable", ask)["done"])
        self.assertFalse(self.policy.sources()[0].enabled)
        # ...widening it is
        out = self.prepare("source", self.source.id, "enable")
        self.assertIn("tier 2", out["error"])
        au.Permissions(self.policy).set_tier(2, True, confirmed=True)
        ask = self.prepare("source", self.source.id, "enable")["needs_confirmation"]
        self.assertTrue(self.confirm("source", self.source.id, "enable", ask)["done"])
        self.assertTrue(self.policy.sources()[0].enabled)

    def test_the_sources_view_offers_actions_and_says_why_refresh_is_unavailable(self):
        v = self.api("/api/view/sources")
        (card,) = v["items"]
        self.assertEqual([a["action"] for a in card["actions"]],
                         ["disable", "revoke"])
        self.assertTrue(card["refresh"]["available"])
        self.assertEqual([s["stage"] for s in card["refresh"]["stages"]],
                         ["index", "files", "candidates", "facts", "closures"])
        self.policy.set_secretary_mode(False)
        card = self.api("/api/view/sources")["items"][0]
        self.assertFalse(card["refresh"]["available"])
        self.assertIn("Secretary Mode is paused", card["refresh"]["unavailable_because"])
        self.policy.set_secretary_mode(True)
        self.policy.set_enabled(self.source.id, False)
        card = self.api("/api/view/sources")["items"][0]
        self.assertIn("disabled", card["refresh"]["unavailable_because"])


# --- 2. the supervised refresh, one stage at a time ------------------------------------------

class RefreshStagesTest(CommandCase):
    def setUp(self):
        super().setUp()
        self.source = self.approved()
        self.sid = self.source.id

    def test_a_full_refresh_from_the_command_center(self):
        out, _ = self.save_stage(self.sid, "index")
        self.assertEqual(out["preview"]["changes"]["added"], out["preview"]["to_save"])
        self.assertIsNotNone(self.store.snapshot(self.sid))
        self.save_stage(self.sid, "files")
        out, res = self.save_stage(self.sid, "candidates")
        self.assertGreaterEqual(out["preview"]["total"], 3)
        cands = [i for i in self.store.queue_items() if i.kind == ItemKind.CANDIDATE]
        self.assertEqual(len(cands), out["preview"]["to_save"])
        self.assertEqual(self.store.commitments(), [])  # candidates are not commitments
        out, _ = self.save_stage(self.sid, "facts")
        facts = [i for i in self.store.queue_items() if i.kind == ItemKind.FACT]
        self.assertTrue(any("pilot running" in i.data.get("text", "") for i in facts))
        self.assertEqual(self.store.facts(), [])  # stored only once approved
        out = self.stage(self.sid, "closures")
        self.assertIsNone(out["needs_confirmation"])
        self.assertTrue(out["preview"]["nothing_to_save"])

    def test_every_stage_preview_saves_nothing(self):
        for stage in ("index", "files", "candidates", "facts", "closures"):
            before, events = self.data_bytes(), len(self.events())
            out = self.stage(self.sid, stage)
            self.assertEqual(self.data_bytes(), before, stage)
            new = {e.event_type for e in self.events()[events:]}
            self.assertLessEqual(new, PREVIEW_EVENTS, stage)  # the core's read audit only
            if out["needs_confirmation"]:
                self.confirm("refresh", self.sid, stage, out["needs_confirmation"])

    def test_a_source_that_changed_after_the_preview_is_refused(self):
        ask = self.stage(self.sid, "index")["needs_confirmation"]
        self.write("notes/new.md", "TODO: something new\n")
        out = self.confirm("refresh", self.sid, "index", ask)
        self.assertFalse(out["done"])
        self.assertIn("preview it again", out["error"])
        self.assertIsNone(self.store.snapshot(self.sid))

    def test_a_forged_preview_digest_is_refused(self):
        ask = self.stage(self.sid, "index")["needs_confirmation"]
        forged = {"preview": "0" * 16}
        out = self.confirm("refresh", self.sid, "index", ask, inputs=forged)
        self.assertIn("inputs differ", out["error"])
        rebound = dict(ask, action_id=au.bind(ask["action_id"], forged), inputs=forged)
        out = self.confirm("refresh", self.sid, "index", rebound)
        self.assertFalse(out["done"])
        self.assertIn("preview it again", out["error"])  # the executor checks the source
        self.assertIsNone(self.store.snapshot(self.sid))

    def test_pausing_secretary_mode_between_preview_and_confirm_refuses(self):
        ask = self.stage(self.sid, "index")["needs_confirmation"]
        self.policy.set_secretary_mode(False)
        out = self.confirm("refresh", self.sid, "index", ask)
        self.assertFalse(out["done"])
        self.assertIn("Secretary Mode is paused", out["error"])
        self.assertIsNone(self.store.snapshot(self.sid))

    def test_a_paused_secretary_mode_reads_nothing(self):
        self.policy.set_secretary_mode(False)
        guards = started(self.no_folder_access())
        try:
            out = self.stage(self.sid, "index")
        finally:
            stopped(guards)
        self.assertIn("Secretary Mode is paused", out["error"])
        self.assertEqual(self.events(EventType.READ_REFUSED)[-1].details["reason"],
                         "secretary mode off (refresh)")

    def test_a_tier_turned_off_between_preview_and_confirm_refuses(self):
        ask = self.stage(self.sid, "index")["needs_confirmation"]
        au.Permissions(self.policy).set_tier(2, False, confirmed=True)
        out = self.confirm("refresh", self.sid, "index", ask)
        self.assertIn("tier 2", out["error"])
        self.assertIsNone(self.store.snapshot(self.sid))

    def test_a_disabled_or_revoked_source_is_refused(self):
        ask = self.stage(self.sid, "index")["needs_confirmation"]
        self.policy.set_enabled(self.sid, False)
        self.assertFalse(self.confirm("refresh", self.sid, "index", ask)["done"])
        self.assertIn("disabled", self.stage(self.sid, "index")["error"])
        self.policy.set_enabled(self.sid, True)
        ask = self.stage(self.sid, "index")["needs_confirmation"]
        self.policy.revoke_source(self.sid)
        self.assertFalse(self.confirm("refresh", self.sid, "index", ask)["done"])
        self.assertIsNone(self.store.snapshot(self.sid))

    def test_a_saved_stage_cannot_be_saved_again_from_the_same_preview(self):
        ask = self.stage(self.sid, "index")["needs_confirmation"]
        self.assertTrue(self.confirm("refresh", self.sid, "index", ask)["done"])
        queued = len(self.store.queue_items())
        again = self.confirm("refresh", self.sid, "index", ask)
        self.assertFalse(again["done"])
        self.assertEqual(len(self.store.queue_items()), queued)

    def test_audit_and_ledger_hold_no_titles_or_source_text(self):
        for stage in ("index", "files", "candidates", "facts"):
            self.save_stage(self.sid, stage)
        records = json.dumps(self.store.action_records())
        actions_audit = json.dumps([e.details for e in self.action_audit()])
        for text in TEXTS:
            self.assertNotIn(text, records)
            self.assertNotIn(text, actions_audit)
            self.assertNotIn(text, self.audit_text())  # nor any core event
        types = {r["type"] for r in self.store.action_records()}
        self.assertLessEqual({"refresh.index", "refresh.files", "refresh.candidates",
                              "refresh.facts"}, types)

    def test_unknown_stages_and_malformed_requests_are_refused(self):
        self.assertIn("unknown refresh stage", self.stage(self.sid, "everything")["error"])
        self.assertIn("No single approved source", self.stage("nope", "index")["error"])
        status, body = self.raw("POST", "/api/action", {"kind": "source", "id": self.sid,
                                                        "action": "disable", "inputs": [1]})
        self.assertEqual(status, 400)
        status, body = self.raw("POST", "/api/action", {"kind": "source", "id": self.sid,
                                                        "action": "disable",
                                                        "inputs": {"x": {"y": 1}}})
        self.assertEqual(status, 400)
        self.assertIn("Unknown item kind", self.prepare("nonsense", "x", "go")["error"])
        self.assertTrue(self.policy.sources()[0].enabled)


# --- 3. review, facts, initiatives, project state --------------------------------------------

class ReviewAndStateTest(CommandCase):
    def setUp(self):
        super().setUp()
        self.source = self.approved()
        for stage in ("index", "files", "candidates", "facts"):
            self.save_stage(self.source.id, stage)

    def test_review_groups_and_deciding_a_fact_and_a_candidate(self):
        v = self.api("/api/view/review")
        kinds = {g["kind"]: g["total"] for g in v["groups"]}
        self.assertTrue(kinds[ItemKind.CANDIDATE] and kinds[ItemKind.FACT])
        fact = next(c for c in v["items"] if c["item_kind"] == ItemKind.FACT)
        detail = self.api(f"/api/detail/queue/{fact['id']}")
        self.assertIn("excerpt", detail["evidence"])
        ask = self.prepare("queue", fact["id"], "approve")["needs_confirmation"]
        self.assertTrue(self.confirm("queue", fact["id"], "approve", ask)["done"])
        self.assertEqual(len(self.store.facts()), 1)
        cand = next(c for c in v["items"] if c["item_kind"] == ItemKind.CANDIDATE)
        ask = self.prepare("queue", cand["id"], "approve", {"next_action": "do it"})[
            "needs_confirmation"]
        self.assertTrue(self.confirm("queue", cand["id"], "approve", ask)["done"])
        self.assertEqual(len(self.store.commitments()), 1)

    def test_project_state_comes_with_grounded_evidence(self):
        fact = next(i for i in self.store.queue_items() if i.kind == ItemKind.FACT
                    and "pilot" in i.data.get("text", ""))
        ask = self.prepare("queue", fact.id, "approve")["needs_confirmation"]
        self.confirm("queue", fact.id, "approve", ask)
        project = ProjectBook(self.policy).add("Pilot", [self.source.id])
        d = self.api(f"/api/detail/project/{project.id}")
        self.assertIn("pilot running", str(d["state"]["status"]["value"]))
        self.assertTrue(d["state"]["status"]["evidence"])
        self.assertIn("notes/plan.md", d["state"]["status"]["evidence"][0])
        self.assertIn("never stored", d["state_note"])

    def test_conflicting_status_facts_are_shown_not_resolved(self):
        self.write("notes/other.md", "Status: pilot paused\n")
        self.save_stage(self.source.id, "index")
        self.save_stage(self.source.id, "files")
        self.save_stage(self.source.id, "facts")
        for item in [i for i in self.store.queue_items() if i.kind == ItemKind.FACT
                     and i.status in QueueStatus.OPEN and i.data.get("category") == "status"]:
            ask = self.prepare("queue", item.id, "approve")["needs_confirmation"]
            self.assertTrue(self.confirm("queue", item.id, "approve", ask)["done"])
        project = ProjectBook(self.policy).add("Pilot", [self.source.id])
        d = self.api(f"/api/detail/project/{project.id}")
        self.assertEqual(len(d["status_history"]), 2)
        self.assertTrue(d["state"]["conflicts"]["value"] or d["state"]["conflicts"]["reasons"])


class InitiativesTest(CommandCase):
    def setUp(self):
        super().setUp()
        self.source = self.approved()
        c = Commitment(title="Send the agenda", next_action="email it", source_id=self.source.id,
                       source_path="notes/plan.md", line=2, source_text="TODO: x",
                       rule="marker:todo", due=(date.today() - timedelta(days=3)).isoformat())
        c.approve()
        self.store.save_commitment(c)
        self.c = c

    def now_items(self):
        v = self.api("/api/view/initiatives")
        return next(s for s in v["sections"] if s["key"] == "now")["items"]

    def test_the_view_writes_nothing_and_explains_each_initiative(self):
        before = self.data_bytes(skip=(".lock",))
        items = self.now_items()
        self.assertEqual(self.data_bytes(skip=(".lock",)), before)
        overdue = next(i for i in items if i["type"] == "overdue")
        self.assertTrue(overdue["why"] and overdue["evidence"])
        self.assertEqual(overdue["band"], overdue["urgency"])
        self.assertEqual([a["action"] for a in overdue["actions"]],
                         ["acknowledge", "snooze", "dismiss"])

    def test_acknowledge_snooze_and_dismiss_change_only_the_reminder(self):
        record = self.c.to_dict()
        overdue = next(i for i in self.now_items() if i["type"] == "overdue")
        out = self.prepare("initiative", overdue["id"], "dismiss")
        ask = out["needs_confirmation"]
        self.assertFalse(ask["can_confirm"])  # dismissing needs a reason: shown before
        self.assertFalse(self.confirm("initiative", overdue["id"], "dismiss", ask)["done"])
        ask = self.prepare("initiative", overdue["id"], "acknowledge")["needs_confirmation"]
        self.assertTrue(self.confirm("initiative", overdue["id"], "acknowledge", ask)["done"])
        v = self.api("/api/view/initiatives")
        aside = next(s for s in v["sections"] if s["key"] == "set_aside")["items"]
        self.assertIn(overdue["id"], [i["id"] for i in aside])
        ask = self.prepare("initiative", overdue["id"], "snooze", {"reason": "after lunch"})[
            "needs_confirmation"]
        self.assertTrue(self.confirm("initiative", overdue["id"], "snooze", ask)["done"])
        self.assertEqual(CommitmentBook(self.policy).get(self.c.id).to_dict(), record)
        self.assertNotIn("Send the agenda", json.dumps([e.details for e in self.action_audit()]))


# --- 4. bounded actions: preview, why, run -------------------------------------------------

class ActionsViewTest(CommandCase):
    def test_every_type_says_why_it_is_allowed_or_refused(self):
        v = self.api("/api/view/actions")
        self.assertEqual([t["tier"] for t in v["tiers"]], [0, 1, 2, 3, 4])
        by_type = {a["type"]: a for a in v["catalogue"]}
        self.assertEqual(set(by_type), set(au.REGISTRY))
        self.assertFalse(by_type["open_application"]["allowed"])
        self.assertIn("tier 3", by_type["open_application"]["why"])
        self.assertTrue(by_type["source.revoke"]["allowed"])
        self.policy.set_secretary_mode(False)
        by_type = {a["type"]: a for a in self.api("/api/view/actions")["catalogue"]}
        self.assertIn("Secretary Mode is paused", by_type["refresh.index"]["why"])
        self.assertTrue(by_type["secretary.on"]["allowed"])

    def test_an_allowlisted_application_previews_and_runs_only_when_permitted(self):
        perms = au.Permissions(self.policy)
        perms.allow_app("Notes", "com.apple.Notes", confirmed=True)
        (app,) = self.api("/api/view/actions")["runnable"][:1]
        self.assertFalse(app["allowed"])
        before = self.data_bytes(skip=(".lock",))
        out = self.api("/api/action", {"kind": "action", "id": app["id"]})
        self.assertEqual(self.data_bytes(skip=(".lock",)), before)
        ask = out["needs_confirmation"]
        self.assertFalse(ask["can_confirm"])
        self.assertTrue(any("tier 3" in p for p in ask["problems"]))
        with mock.patch("kaguya.launcher.open_application") as opened, \
                mock.patch("subprocess.run", side_effect=AssertionError("no process")):
            refused = self.api("/api/action", {"kind": "action", "id": app["id"],
                                               "action_id": ask["action_id"], "confirm": "yes"})
            self.assertFalse(refused["done"])
            opened.assert_not_called()
            perms.set_tier(3, True, confirmed=True)
            ask = self.api("/api/action", {"kind": "action", "id": app["id"]})[
                "needs_confirmation"]
            self.assertTrue(ask["can_confirm"])
            done = self.api("/api/action", {"kind": "action", "id": app["id"],
                                            "action_id": ask["action_id"], "confirm": "yes"})
            self.assertTrue(done["done"], done)
            opened.assert_called_once_with("Notes", "com.apple.Notes")

    def test_a_run_without_the_prepared_id_or_with_no_is_refused(self):
        v = self.api("/api/view/actions")
        screen = next(a for a in v["runnable"] if a["type"] == "capture_screen_once")
        with mock.patch("kaguya.launcher.captured_screen",
                        side_effect=AssertionError("captured")):
            out = self.api("/api/action", {"kind": "action", "id": screen["id"],
                                           "action_id": screen["id"], "confirm": "yes"})
            self.assertIn("no prepared action id", out["error"])
            ask = self.api("/api/action", {"kind": "action", "id": screen["id"]})[
                "needs_confirmation"]
            self.assertFalse(ask["can_confirm"])
            self.assertIn("tier 3", " ".join(ask["problems"]))
            out = self.api("/api/action", {"kind": "action", "id": screen["id"],
                                           "action_id": ask["action_id"], "confirm": "yes"})
            self.assertFalse(out["done"])


# --- 5. empty and missing data; no source read from the window ---------------------------------

class EmptyAndBoundaryTest(FixtureCase):
    def setUp(self):
        super().setUp()
        self.srv = desktop.KaguyaServer(self.data_dir, 0, token="cc-token")
        threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    api = CommandCase.api
    raw = CommandCase.raw

    def test_views_with_no_data_directory_create_nothing(self):
        for name in ("today", "sources", "review", "initiatives", "actions", "activity",
                     "status"):
            with self.subTest(view=name):
                status, body = self.raw("GET", f"/api/view/{name}")
                self.assertEqual(status, 200, body)
        self.assertEqual(self.api("/api/view/sources")["items"], [])
        self.assertTrue(self.api("/api/view/initiatives")["empty"])
        out = self.api("/api/action", {"kind": "folder", "id": str(self.fixture_root),
                                       "action": "approve", "inputs": {}})
        ask = out["needs_confirmation"]
        out = self.api("/api/action", {"kind": "folder", "id": str(self.fixture_root),
                                       "action": "approve", "inputs": ask["inputs"],
                                       "action_id": ask["action_id"],
                                       "confirm": "fixture_project"})
        self.assertFalse(out["done"])
        self.assertIn("does not exist", out["error"])
        self.assertFalse(self.data_dir.exists())


class NoSourceReadFromTheWindowTest(CommandCase):
    def test_views_details_and_prompts_never_touch_the_folder(self):
        source = self.approved()
        self.save_stage(source.id, "index")
        guards = started(self.no_folder_access())
        try:
            for name in ("today", "projects", "commitments", "review", "initiatives",
                         "sources", "actions", "activity", "status"):
                self.assertNotIn("error", self.api(f"/api/view/{name}"), name)
            self.api(f"/api/detail/source/{source.id}")
            self.prepare("source", source.id, "disable")
            self.prepare("folder", self.path + "-other", "approve")
        finally:
            stopped(guards)

    def test_the_page_has_no_way_to_read_files(self):
        js = (Path(desktop.STATIC) / "app.js").read_text()
        html = (Path(desktop.STATIC) / "index.html").read_text()
        for word in ("FileReader", "showDirectoryPicker", "showOpenFilePicker",
                     "webkitdirectory", 'type="file"', 'type: "file"', "file://",
                     "XMLHttpRequest", "WebSocket", "EventSource", "importScripts"):
            self.assertNotIn(word, js + html)
        self.assertEqual(sorted(set(__import__("re").findall(r'api\("(/api/[a-z]+)', js))),
                         ["/api/action", "/api/ask", "/api/refresh", "/api/view",
                          "/api/voice"])       # the session's fixed steps: it reads no file


class CompletionNoteParityTest(CommandCase):
    """Decision 2: one rule, a completion note is required, from every path."""

    def setUp(self):
        super().setUp()
        self.source = self.approved()
        c = Commitment(title="Draft", next_action="write", source_id=self.source.id)
        c.approve()
        self.store.save_commitment(c)
        self.c = c

    def test_terminal_item_desktop_and_dispatcher_all_require_the_note(self):
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit):
            cli.main(["--data-dir", str(self.data_dir), "commitment", "complete",
                      self.c.id[:8]], out=io.StringIO())
        self.assertIn("--note", err.getvalue())
        ask = self.prepare("commitment", self.c.id, "complete")["needs_confirmation"]
        self.assertFalse(ask["can_confirm"])
        self.assertIn("complete requires a reason", " ".join(ask["problems"]))
        self.assertFalse(self.confirm("commitment", self.c.id, "complete", ask)["done"])
        inst = au.instance_for(self.policy, "commitment.complete", self.c.id)
        self.assertEqual(au.run(self.policy, inst.id, {}, "yes").state, "refused")
        with self.assertRaisesRegex(Exception, "complete requires a reason"):
            CommitmentBook(self.policy).complete(self.c.id, "")
        self.assertEqual(CommitmentBook(self.policy).get(self.c.id).state, S.OPEN)
        code = cli.main(["--data-dir", str(self.data_dir), "commitment", "complete",
                         self.c.id[:8], "--note", "sent"], out=io.StringIO())
        self.assertEqual(code, 0)
        self.assertEqual(CommitmentBook(self.policy).get(self.c.id).completion_note, "sent")


# --- 7. inner layers: each check holds on its own, not only behind an outer one ------------------

class InnerLayersTest(CommandCase):
    """The mutation run showed these checks were covered only by an outer check refusing
    first. Each test here reaches the inner check directly."""

    def setUp(self):
        super().setUp()
        self.source = self.approved()
        self.sid = self.source.id

    def test_revoking_is_never_stopped_by_a_tier(self):
        au.Permissions(self.policy).set_tier(2, False, confirmed=True)
        ask = self.prepare("source", self.sid, "revoke")["needs_confirmation"]
        self.assertTrue(self.confirm("source", self.sid, "revoke", ask, NAME)["done"])
        self.assertEqual(self.policy.sources(), [])

    def test_a_revoke_prepared_before_a_scan_is_stale_after_it(self):
        ask = self.prepare("source", self.sid, "revoke")["needs_confirmation"]
        self.save_stage(self.sid, "index")  # the source's last scan changes
        out = self.confirm("source", self.sid, "revoke", ask, NAME)
        self.assertFalse(out["done"], out)
        self.assertEqual(len(self.policy.sources()), 1)

    def test_the_approval_executor_itself_refuses_an_overlapping_folder(self):
        from kaguya.refresh import RefreshError
        inner = str(self.fixture_root / "src")
        inst = au.folder_instance(self.policy, inner)
        with self.assertRaisesRegex(RefreshError, "inside approved source"):
            au.REGISTRY["source.approve"].executor(self.policy, inst, {"path": inner})
        self.assertEqual(len(self.policy.sources()), 1)

    def test_a_disabled_source_offers_no_refresh_action(self):
        self.policy.set_enabled(self.sid, False)
        offered = [i.type for i in au.instances(self.policy, include_excluded=True)
                   if i.target_id == self.sid]
        self.assertFalse([t for t in offered if t.startswith("refresh.")], offered)

    def test_the_stage_functions_refuse_on_their_own(self):
        from kaguya import refresh
        pv = refresh.preview_stage(self.policy, self.policy.get(self.sid), "index")
        self.policy.set_enabled(self.sid, False)
        with self.assertRaisesRegex(refresh.RefreshError, "disabled"):
            refresh.preview_stage(self.policy, self.policy.get(self.sid), "index")
        with self.assertRaisesRegex(refresh.RefreshError, "disabled"):
            refresh.commit_stage(self.policy, self.policy.get(self.sid), "index", pv["digest"])
        self.policy.set_enabled(self.sid, True)
        self.policy.set_secretary_mode(False)
        with self.assertRaises(refresh.SecretaryModeOff):
            refresh.commit_stage(self.policy, self.policy.get(self.sid), "index", pv["digest"])
        self.assertIsNone(self.store.snapshot(self.sid))
        self.policy.set_secretary_mode(True)
        self.save_stage(self.sid, "index")
        empty = refresh.preview_stage(self.policy, self.policy.get(self.sid), "index")
        self.assertTrue(empty["nothing_to_save"])
        before = self.data_bytes()
        with self.assertRaisesRegex(refresh.RefreshError, "nothing to save"):
            refresh.commit_stage(self.policy, self.policy.get(self.sid), "index", empty["digest"])
        self.assertEqual(self.data_bytes(), before)

    def test_a_path_sent_with_a_folder_approval_is_ignored(self):
        self.policy.revoke_source(self.sid)
        other = str(self.fixture_root / "src")
        ask = self.prepare("folder", self.path, "approve", {"path": other})["needs_confirmation"]
        out = self.confirm("folder", self.path, "approve", ask, NAME)
        self.assertTrue(out["done"], out)
        (src,) = self.policy.sources()
        self.assertEqual(src.path, str(self.fixture_root))

    def test_run_by_id_refuses_an_unprepared_id(self):
        from kaguya import actions
        inst = au.instance_for(self.policy, "source.disable", self.sid)
        out = actions.run_by_id(self.policy, inst.id, {}, "yes")
        self.assertIn("no prepared id", out["error"])
        self.assertTrue(self.policy.get(self.sid).enabled)


class ToggleCycleTest(CommandCase):
    """Found while checking the mutation survivors: a target that returns to an earlier
    state has its earlier version again, and the ledger's earlier completion used to answer
    "Already done" without changing anything, so a source could not be disabled twice,
    Secretary Mode could not be paused twice from the window, a revoked folder could not be
    approved again, and an initiative could not be snoozed again after its review time."""

    def setUp(self):
        super().setUp()
        self.source = self.approved()
        self.sid = self.source.id

    def run_action(self, kind, ref, action, answer="yes", inputs=None):
        ask = self.prepare(kind, ref, action, inputs)["needs_confirmation"]
        out = self.confirm(kind, ref, action, ask, answer)
        self.assertTrue(out["done"], out)
        self.assertNotIn("Already done", out["message"])
        return out

    def test_disable_enable_disable_really_disables(self):
        for action, enabled in (("disable", False), ("enable", True), ("disable", False),
                                ("enable", True)):
            self.run_action("source", self.sid, action)
            self.assertIs(self.policy.get(self.sid).enabled, enabled)

    def test_pausing_secretary_mode_twice_really_pauses(self):
        for action, mode in (("secretary_off", False), ("secretary_on", True),
                             ("secretary_off", False)):
            self.run_action("system", "secretary_mode", action)
            self.assertIs(self.policy.secretary_mode, mode)

    def test_a_revoked_folder_can_be_approved_again(self):
        self.run_action("source", self.sid, "revoke", NAME)
        self.assertEqual(self.policy.sources(), [])
        self.run_action("folder", self.path, "approve", NAME)
        self.assertEqual([s.path for s in self.policy.sources()], [str(self.fixture_root)])

    def test_a_repeat_of_the_same_request_is_still_already_done(self):
        ask = self.prepare("source", self.sid, "disable")["needs_confirmation"]
        self.assertTrue(self.confirm("source", self.sid, "disable", ask)["done"])
        self.assertFalse(self.confirm("source", self.sid, "disable", ask)["done"])
        again = au.run(self.policy, ask["action_id"], ask["inputs"], "yes")
        self.assertEqual(again.state, "already_done", again.message)
        self.assertFalse(self.policy.get(self.sid).enabled)

    def test_an_initiative_can_be_snoozed_again_after_its_review_time(self):
        from kaguya.initiative import local_now
        c = Commitment(title="Send the agenda", next_action="email it", source_id=self.sid,
                       source_path="notes/plan.md", line=2, source_text="TODO: x",
                       rule="marker:todo", due=(date.today() - timedelta(days=3)).isoformat())
        c.approve()
        self.store.save_commitment(c)
        now = local_now()
        first = next(i for i in au.instances(self.policy, now) if i.type == "initiative.snooze")
        until = (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
        self.assertEqual(au.run(self.policy, first.id, {"until": until}, "yes", now).state,
                         au.COMPLETED)
        later = now + timedelta(hours=3)
        (again,) = [i for i in au.instances(self.policy, later)
                    if i.type == "initiative.snooze" and i.target_id == first.target_id]
        self.assertNotEqual(again.id, first.id)
        r = au.run(self.policy, again.id, {"reason": "after lunch"}, "yes", later)
        self.assertEqual(r.state, au.COMPLETED, r.message)
        rec = next(r for r in self.store.initiative_records() if r["id"] == first.target_id)
        self.assertEqual([h["to"] for h in rec["history"]].count("snoozed"), 2)
