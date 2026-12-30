"""Milestone 10: bounded automation (registry, tiers, preview, confirmation, dispatcher).

Temporary fixtures only. No application is ever launched: ``launcher``'s
process call is replaced by a fake that fails the test if it is reached.
"""

import ast
import json
import shutil
from pathlib import Path
from unittest import mock

from kaguya import actions, automation as au, launcher
from kaguya.audit import EventType
from kaguya.errors import ConfirmationRequired
from kaguya.delivery import DataDirectoryMissing
from kaguya.models import CommitmentState as S, ItemKind
from kaguya.planning import plan_for_project
from kaguya.store import Store

from tests.test_secretary import SecCase

ROOT = Path(__file__).resolve().parent.parent
REAL_OPEN = launcher.open_application  # kept before any test replaces it
ACTION_EVENTS = (EventType.ACTION_ATTEMPTED, EventType.ACTION_CONFIRMED,
                 EventType.ACTION_COMPLETED, EventType.ACTION_CANCELLED,
                 EventType.ACTION_REFUSED, EventType.ACTION_FAILED)


class ActionCase(SecCase):
    def setUp(self):
        super().setUp()
        # Never start a process in a test: the fake records calls; the real one must not run.
        self.opened = []
        patches = [
            mock.patch("kaguya.launcher.open_application",
                       side_effect=lambda name, bundle_id=None: self.opened.append(
                           (name, bundle_id))),
            mock.patch("kaguya.launcher.subprocess.run",
                       side_effect=AssertionError("a test tried to start a process")),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def inst(self, type_, target_id):
        i = au.instance_for(self.policy, type_, target_id, self.now)
        self.assertIsNotNone(i, f"no {type_} for {target_id}")
        return i

    def run_action(self, action_id, confirm=actions.YES, **inputs):
        return au.run(self.policy, action_id, inputs, confirm, self.now)

    def action_events(self):
        return [e for e in self.store.audit.read_all() if e.event_type in ACTION_EVENTS]

    def commitment(self, cid):
        return next(c for c in self.store.commitments() if c.id == cid)

    def initiative_for(self, cid):
        ev = self.ev(today_only=False)
        return next(i for i in ev.surfaced if i.subject.get("id") == cid)


# --- 1. the registry ----------------------------------------------------------------------------

class RegistryTest(ActionCase):
    EXPECTED = {"view.open", "project.open", "commitment.open", "initiative.acknowledge",
                "initiative.snooze", "initiative.dismiss", "commitment.start",
                "commitment.defer", "commitment.complete", "review.propose_closure", "open_application",
                "capture_screen_once",
                # the item protocol (desktop, kaguya item), through the same dispatcher
                "commitment.pause", "commitment.resume", "commitment.reopen", "commitment.edit",
                "commitment.wait", "commitment.depend", "commitment.importance",
                "commitment.override", "commitment.delete", "review.approve", "review.reject",
                "review.defer", "secretary.on", "secretary.off",
                # the command center (Milestone 12): sources and the refresh, one stage each
                "source.approve", "source.enable", "source.disable", "source.revoke",
                "refresh.index", "refresh.files", "refresh.candidates", "refresh.facts",
                "refresh.closures"}

    def test_exactly_the_allowed_action_types(self):
        self.assertEqual(set(au.REGISTRY), self.EXPECTED)

    def test_every_type_declares_every_field(self):
        for t, spec in au.REGISTRY.items():
            self.assertEqual(spec.type, t)
            self.assertTrue(spec.name and spec.preview and spec.reversal, t)
            self.assertIn(spec.risk, au.RISKS)
            self.assertIn(spec.tier, (0, 1, 2, 3))
            self.assertIn(spec.confirmation, (au.NONE, actions.YES, actions.TYPED_ID,
                                              au.TYPED_NAME))
            self.assertEqual(spec.confirmation == au.NONE, spec.tier == 0, t)
            self.assertIsInstance(spec.reversible, bool)
            self.assertTrue(callable(spec.executor))
            self.assertTrue(spec.audit_event, t)
            self.assertIn("{label}", spec.preview)
            d = spec.to_dict()
            for key in ("type", "name", "risk", "tier", "inputs", "preview", "confirmation",
                        "reversible", "audit_event"):
                self.assertIn(key, d)

    def test_no_action_takes_a_command_or_path(self):
        for spec in au.REGISTRY.values():
            for f in spec.inputs:  # plain record fields only: never a command or URL
                if spec.type == "source.approve":
                    # the one folder input: handed only to SourcePolicy.approve_source, which
                    # reads nothing in it; never to a process (see the launcher test below)
                    self.assertIn(f.name, ("path", "exclusions"))
                    continue
                self.assertIn(f.name, ("reason", "until", "title", "owner", "due",
                                       "next_action", "on", "level", "band", "preview"),
                              spec.type)
        src = (ROOT / "kaguya" / "automation.py").read_text()
        for word in ("subprocess", "os.system", "eval(", "exec(", "shell=True", "Popen"):
            self.assertNotIn(word, src)

    def test_cli_lists_the_registry_with_tiers(self):
        code, out, _ = self.run_cli("action", "list")
        self.assertEqual(code, 0)
        for t in self.EXPECTED:
            self.assertIn(t, out)
        self.assertIn("open_application         tier 3 (off)", out)
        self.assertIn("tier 4", out)


# --- 2. permission tiers ------------------------------------------------------------------------

class TierTest(ActionCase):
    def test_defaults(self):
        self.assertEqual(au.tiers(self.store), {0: True, 1: True, 2: True, 3: False, 4: False})

    def test_disabled_tier_refuses_and_changes_nothing(self):
        c = self.add("Draft memo")
        i = self.inst("commitment.start", c.id)
        au.Permissions(self.policy).set_tier(2, False, confirmed=True)
        r = self.run_action(i.id)
        self.assertEqual(r.state, au.REFUSED)
        self.assertIn("tier 2", r.message)
        self.assertEqual(self.commitment(c.id).state, S.OPEN)

    def test_changing_a_tier_needs_confirmation_and_is_audited(self):
        perms = au.Permissions(self.policy)
        with self.assertRaises(ConfirmationRequired):
            perms.set_tier(3, True, confirmed=False)
        self.assertFalse(au.tiers(self.store)[3])
        perms.set_tier(3, True, confirmed=True)
        self.assertTrue(au.tiers(self.store)[3])
        changed = [e for e in self.events(EventType.SETTINGS_CHANGED)
                   if e.details.get("setting") == "permission.tier_3"]
        self.assertEqual(len(changed), 1)
        self.assertTrue(self.events(EventType.SETTINGS_REFUSED))

    def test_tiers_0_and_4_cannot_be_changed(self):
        perms = au.Permissions(self.policy)
        for tier in (0, 4):
            with self.assertRaises(au.AutomationError):
                perms.set_tier(tier, tier == 4, confirmed=True)
        self.assertFalse(au.tiers(self.store)[4])

    def test_tier_4_is_always_refused(self):
        c = self.add("Draft memo")
        i = self.inst("commitment.start", c.id)
        real = au.REGISTRY["commitment.start"]
        fake = au.ActionType(**{**real.__dict__, "tier": 4})
        with mock.patch.dict(au.REGISTRY, {"commitment.start": fake}):
            r = self.run_action(i.id)
        self.assertEqual(r.state, au.REFUSED)
        self.assertIn("tier 4", r.message)
        self.assertIn("not available in this version", r.message)  # refused by its own rule
        self.assertEqual(self.commitment(c.id).state, S.OPEN)

    def test_tier_0_needs_no_confirmation_and_writes_no_record(self):
        before = self.store.commitments()
        r = self.run_action(self.inst("view.open", "review").id, confirm=None)
        self.assertEqual(r.state, au.COMPLETED)
        self.assertEqual(r.result["terminal"], "kaguya queue list")
        self.assertEqual(self.store.commitments(), before)


# --- 3. preview and confirmation ----------------------------------------------------------------

class PreviewTest(ActionCase):
    def test_preview_states_everything_and_writes_nothing(self):
        c = self.add("Draft memo", due=self.day(2))
        i = self.inst("commitment.start", c.id)
        before = self.snapshot()
        p = au.preview(self.policy, i.id, now=self.now)
        self.assertEqual(self.snapshot(), before)
        self.assertTrue(p["ok"])
        self.assertTrue(p["writes_nothing"])
        self.assertIn("in progress", p["intent"])
        self.assertEqual(p["target"]["id"], c.id)
        self.assertIn("due", " ".join(p["why"]))
        self.assertTrue(p["evidence"] and "notes/status.md" in p["evidence"][0])
        self.assertTrue(p["reversible"])
        self.assertIn(c.id[:8], p["reversal"])
        self.assertIn("yes", p["confirmation"])
        self.assertEqual(p["command"], f"kaguya action run {i.id}")

    def test_cli_preview_writes_nothing(self):
        c = self.add("Draft memo")
        i = self.inst("commitment.complete", c.id)
        before = self.snapshot()
        code, out, _ = self.run_cli("action", "preview", i.id)
        self.assertEqual(code, 2)  # it cannot run as it stands: the reason is missing
        self.assertIn("writes nothing", out)
        self.assertIn("--reason TEXT", out)
        code, out, _ = self.run_cli("action", "preview", i.id, "--reason", "sent")
        self.assertEqual(code, 0)
        self.assertEqual(self.snapshot(), before)

    def test_missing_confirmation_is_refused_with_a_preview(self):
        c = self.add("Draft memo")
        i = self.inst("commitment.start", c.id)
        r = self.run_action(i.id, confirm=None)
        self.assertEqual(r.state, au.REFUSED)
        self.assertIn("confirmation", r.message)
        self.assertTrue(r.preview["ok"])
        self.assertEqual(self.commitment(c.id).state, S.OPEN)
        refused = self.events(EventType.ACTION_REFUSED)
        self.assertEqual(refused[-1].details["reason"], "confirmation missing")
        self.assertEqual(self.events(EventType.ACTION_CONFIRMED), [])
        # a later confirmed run still works
        self.assertEqual(self.run_action(i.id).state, au.COMPLETED)

    def test_cli_without_yes_and_without_a_terminal_refuses(self):
        c = self.add("Draft memo")
        i = self.inst("commitment.start", c.id)
        code, out, _ = self.run_cli("action", "run", i.id)
        self.assertEqual(code, 2)
        self.assertIn("needs your confirmation", out)
        self.assertEqual(self.commitment(c.id).state, S.OPEN)
        code, out, _ = self.run_cli("action", "run", i.id, "--yes")
        self.assertEqual(code, 0)
        self.assertEqual(self.commitment(c.id).state, S.IN_PROGRESS)

    def test_no_from_the_prompt_cancels_without_blocking(self):
        c = self.add("Draft memo")
        i = self.inst("commitment.start", c.id)
        r = self.run_action(i.id, confirm="no")
        self.assertEqual(r.state, au.CANCELLED)
        self.assertEqual(self.commitment(c.id).state, S.OPEN)
        (event,) = self.events(EventType.ACTION_CANCELLED)
        self.assertEqual(event.details["by"], "answer")
        self.assertEqual(self.run_action(i.id).state, au.COMPLETED)

    def test_cancel_withdraws_until_the_target_changes(self):
        c = self.add("Draft memo")
        i = self.inst("commitment.start", c.id)
        code, out, _ = self.run_cli("action", "cancel", i.id)
        self.assertEqual(code, 0)
        r = self.run_action(i.id)
        self.assertEqual(r.state, au.REFUSED)
        self.assertIn("cancelled", r.message)
        self.assertIn("cancelled", " ".join(au.preview(self.policy, i.id, now=self.now)
                                             ["problems"]))
        self.assertEqual(self.commitment(c.id).state, S.OPEN)
        self.cbook.edit(c.id, due=self.day(5))  # the target changed: a new action id
        fresh = self.inst("commitment.start", c.id)
        self.assertNotEqual(fresh.id, i.id)
        self.assertEqual(self.run_action(fresh.id).state, au.COMPLETED)

    def test_cancel_after_completion_is_refused(self):
        c = self.add("Draft memo")
        i = self.inst("commitment.start", c.id)
        self.run_action(i.id)
        r = au.cancel(self.policy, i.id, self.now)
        self.assertEqual(r.state, au.REFUSED)


# --- 4. the dispatcher --------------------------------------------------------------------------

class DispatcherTest(ActionCase):
    def test_unknown_or_free_form_ids_are_refused(self):
        for bad in ("rm -rf /", "open -a Terminal", "../../etc", "zzzz", "", "deadbeef-000000",
                    "kaguya commitment start x", "1234;ls"):
            r = self.run_action(bad)
            self.assertEqual(r.state, au.REFUSED, bad)
            self.assertIn("Nothing changed", r.message)
        self.assertEqual(self.opened, [])

    def test_short_id_is_refused_so_staleness_can_be_checked(self):
        c = self.add("Draft memo")
        i = self.inst("commitment.start", c.id)
        r = self.run_action(i.id.split("-")[0])
        self.assertEqual(r.state, au.REFUSED)
        self.assertIn("full action id", r.message)

    def test_stale_evidence_is_refused(self):
        c = self.add("Draft memo")
        i = self.inst("commitment.start", c.id)
        self.cbook.edit(c.id, due=self.day(4))
        r = self.run_action(i.id)
        self.assertEqual(r.state, au.REFUSED)
        self.assertIn("stale", r.message)
        self.assertEqual(self.commitment(c.id).state, S.OPEN)
        self.assertFalse(au.preview(self.policy, i.id, now=self.now)["ok"])

    def test_changed_between_preview_and_execution_is_refused(self):
        c = self.add("Draft memo")
        i = self.inst("commitment.start", c.id)
        real = au.find
        calls = []

        def find(policy, action_id, now=None, inputs=None):
            calls.append(action_id)
            if len(calls) == 2:  # just before execution, someone defers it
                self.cbook.defer(c.id, "elsewhere")
            return real(policy, action_id, now, inputs)

        with mock.patch.object(au, "find", side_effect=find):
            r = self.run_action(i.id)
        self.assertEqual(r.state, au.REFUSED)
        self.assertEqual(self.commitment(c.id).state, S.DEFERRED)

    def test_changed_object_state_is_refused(self):
        c = self.add("Draft memo")
        i = self.inst("commitment.complete", c.id)
        self.cbook.defer(c.id, "later")
        # deferred: start and complete no longer apply
        self.assertIsNone(au.instance_for(self.policy, "commitment.start", c.id, self.now))
        r = self.run_action(i.id, reason="done")
        self.assertEqual(r.state, au.REFUSED)
        self.assertEqual(self.commitment(c.id).state, S.DEFERRED)

    def test_idempotent_repeat(self):
        c = self.add("Draft memo")
        i = self.inst("commitment.start", c.id)
        self.assertEqual(self.run_action(i.id).state, au.COMPLETED)
        history = len(self.commitment(c.id).history)
        again = self.run_action(i.id)
        self.assertEqual(again.state, "already_done")
        self.assertTrue(again.done)
        self.assertEqual(len(self.commitment(c.id).history), history)
        # the new instance (state in_progress) also reports done, without a change
        now = self.inst("commitment.start", c.id)
        self.assertEqual(self.run_action(now.id).state, "already_done")
        self.assertEqual(len(self.commitment(c.id).history), history)

    def test_target_already_in_the_result_state_is_done_without_a_change(self):
        for type_, change in (("commitment.start", lambda c: self.cbook.start(c.id)),
                              ("commitment.complete", lambda c: self.cbook.complete(c.id, "x")),
                              ("commitment.defer", lambda c: self.cbook.defer(c.id, "x"))):
            c = self.add(f"Memo for {type_}")
            change(c)  # done directly, not through an action: the ledger knows nothing
            history = len(self.commitment(c.id).history)
            i = self.inst(type_, c.id)
            r = self.run_action(i.id, reason="again")
            self.assertEqual(r.state, "already_done", type_)
            self.assertTrue(au.preview(self.policy, i.id, now=self.now)["already_done"])
            self.assertEqual(len(self.commitment(c.id).history), history)

    def test_audit_records_each_state_without_titles_or_reasons(self):
        c = self.add("Secret salary review")
        self.run_action(self.inst("commitment.start", c.id).id, confirm=None)
        i = self.inst("commitment.complete", c.id)
        self.run_action(i.id, confirm="no", reason="handed over")
        self.run_action(i.id, reason="handed to Dana privately")
        kinds = [e.event_type for e in self.action_events()]
        for k in (EventType.ACTION_ATTEMPTED, EventType.ACTION_REFUSED,
                  EventType.ACTION_CANCELLED, EventType.ACTION_CONFIRMED,
                  EventType.ACTION_COMPLETED):
            self.assertIn(k, kinds)
        raw = json.dumps([e.details for e in self.action_events()])
        for leak in ("Secret", "salary", "Dana", "privately", "TODO"):
            self.assertNotIn(leak, raw)
        ledger = (self.data_dir / "actions.json").read_text()
        for leak in ("Secret", "salary", "Dana", "privately"):
            self.assertNotIn(leak, ledger)
        for e in self.action_events():
            self.assertEqual(e.details["target_id"], c.id)
            self.assertIn(e.details["tier"], (2,))
        self.store.audit.verify()

    def test_failure_is_recorded_with_recovery_and_no_partial_write(self):
        c = self.add("Draft memo")
        i = self.inst("commitment.complete", c.id)
        before = self.commitment(c.id)

        def boom(*a, **k):
            raise RuntimeError("disk vanished at /Users/someone/secret.md")

        with mock.patch("kaguya.commitments.CommitmentBook.complete", side_effect=boom):
            r = self.run_action(i.id, reason="done")
        self.assertEqual(r.state, au.FAILED)
        self.assertTrue(r.recovery and "nothing was partly written" in r.recovery)
        self.assertNotIn("secret", r.message)
        self.assertEqual(self.commitment(c.id), before)
        (event,) = self.events(EventType.ACTION_FAILED)
        self.assertEqual(event.details["error"], "RuntimeError")
        self.assertNotIn("secret", json.dumps(event.details))
        # it can be retried once the problem is fixed
        self.assertEqual(self.run_action(i.id, reason="done").state, au.COMPLETED)

    def test_missing_data_directory_is_refused_and_not_created(self):
        shutil.rmtree(self.data_dir)
        with self.assertRaises(DataDirectoryMissing):
            au.run(au_policy(self.data_dir), "deadbeef-000000", {}, actions.YES)
        self.assertFalse(self.data_dir.exists())


def au_policy(data_dir):
    from kaguya.permissions import SourcePolicy
    return SourcePolicy(Store(data_dir))


# --- lifecycle actions --------------------------------------------------------------------------

class CommitmentActionTest(ActionCase):
    def test_start_defer_complete(self):
        c = self.add("Draft memo")
        self.assertEqual(self.run_action(self.inst("commitment.start", c.id).id).state,
                         au.COMPLETED)
        self.assertEqual(self.commitment(c.id).state, S.IN_PROGRESS)
        i = self.inst("commitment.defer", c.id)
        r = self.run_action(i.id)
        self.assertEqual(r.state, au.REFUSED)
        self.assertIn("defer requires a reason", r.message)
        r = self.run_action(i.id, reason="waiting for data", until="2027-01-05")
        self.assertEqual(r.state, au.COMPLETED)
        got = self.commitment(c.id)
        self.assertEqual((got.state, got.defer_until), (S.DEFERRED, "2027-01-05"))
        self.cbook.resume(c.id)
        i = self.inst("commitment.complete", c.id)
        self.assertEqual(self.run_action(i.id).state, au.REFUSED)
        self.assertEqual(self.run_action(i.id, reason="sent").state, au.COMPLETED)
        self.assertEqual(self.commitment(c.id).state, S.COMPLETED)
        self.assertTrue(self.events(EventType.COMMITMENT_CHANGED))

    def test_bad_inputs_are_refused(self):
        c = self.add("Draft memo")
        i = self.inst("commitment.defer", c.id)
        self.assertIn("YYYY-MM-DD", self.run_action(i.id, reason="x", until="soon").message)
        self.assertIn("no input named", self.run_action(i.id, reason="x",
                                                        command="rm").message)
        self.assertEqual(self.commitment(c.id).state, S.OPEN)

    def test_review_proposal_is_created_not_applied(self):
        c = self.add("Draft memo")
        i = self.inst("review.propose_closure", c.id)
        r = self.run_action(i.id)
        self.assertEqual(r.state, au.COMPLETED)
        self.assertEqual(self.commitment(c.id).state, S.OPEN)
        (item,) = [q for q in self.store.queue_items() if q.kind == ItemKind.CLOSURE]
        self.assertEqual(item.data["commitment_id"], c.id)
        self.assertEqual(self.run_action(i.id).state, "already_done")
        again = self.inst("review.propose_closure", c.id)
        self.assertEqual(self.run_action(again.id).state, "already_done")
        self.assertEqual(len([q for q in self.store.queue_items()
                              if q.kind == ItemKind.CLOSURE]), 1)
        self.queue.approve(item.id)
        self.assertEqual(self.commitment(c.id).state, S.COMPLETED)

    def test_open_detail_is_navigation_only(self):
        c = self.add("Draft memo")
        before = self.snapshot()
        r = self.run_action(self.inst("commitment.open", c.id).id, confirm=None)
        self.assertEqual(r.state, au.COMPLETED)
        self.assertEqual(r.result["navigate"], f"commitment:{c.id}")
        p = self.inst("project.open", self.project.id)
        self.assertEqual(self.run_action(p.id, confirm=None).result["navigate"],
                         f"project:{self.project.id}")
        after = self.snapshot()
        for name in before:
            if name not in ("audit.jsonl", "actions.json"):
                self.assertEqual(before[name], after[name], name)


class InitiativeActionTest(ActionCase):
    def test_acknowledge_snooze_dismiss_change_only_the_reminder(self):
        a = self.add("Late thing", due=self.day(-1))
        b = self.add("Soon thing", due=self.day(1))
        d = self.add("Other thing", due=self.day(-2))
        commitments = self.store.commitments()
        ia, ib, idd = (self.initiative_for(x.id) for x in (a, b, d))

        i = self.inst("initiative.acknowledge", ia.id)
        self.assertEqual(self.run_action(i.id).state, au.COMPLETED)
        self.assertEqual(self.records()[ia.id]["state"], "acknowledged")
        self.assertEqual(self.run_action(i.id).state, "already_done")
        fresh = self.inst("initiative.acknowledge", ia.id)
        self.assertEqual(self.run_action(fresh.id).state, "already_done")

        i = self.inst("initiative.snooze", ib.id)
        self.assertIn("reason", self.run_action(i.id).message)
        self.assertEqual(self.run_action(i.id, reason="busy today").state, au.COMPLETED)
        self.assertEqual(self.records()[ib.id]["state"], "snoozed")

        i = self.inst("initiative.dismiss", idd.id)
        self.assertEqual(self.run_action(i.id).state, au.REFUSED)
        self.assertEqual(self.run_action(i.id, reason="not mine").state, au.COMPLETED)
        self.assertEqual(self.records()[idd.id]["state"], "dismissed")

        self.assertEqual(self.store.commitments(), commitments)
        self.assertTrue(self.events(EventType.INITIATIVE_CHANGED))


# --- 7. the application allowlist ---------------------------------------------------------------

class AllowlistTest(ActionCase):
    def allow(self, name, bundle=None):
        return au.Permissions(self.policy).allow_app(name, bundle, confirmed=True)

    def test_empty_by_default_and_no_app_instances(self):
        self.assertEqual(au.applications(self.store), [])
        self.assertFalse([i for i in au.instances(self.policy, self.now)
                          if i.type == "open_application"])

    def test_allow_needs_confirmation_and_validates(self):
        perms = au.Permissions(self.policy)
        with self.assertRaises(ConfirmationRequired):
            perms.allow_app("Calendar", None, confirmed=False)
        for bad in ("/Applications/Calendar.app", "../Calendar", "-a Terminal", "Cal; rm -rf ~",
                    "Calendar && open x", "$(whoami)", "~/x", "a|b", ""):
            with self.assertRaises((au.AutomationError, ConfirmationRequired), msg=bad):
                perms.allow_app(bad, None, confirmed=True)
        with self.assertRaises(au.AutomationError):
            perms.allow_app("Calendar", "com.apple;rm", confirmed=True)
        self.assertEqual(au.applications(self.store), [])

    def test_open_requires_tier_3_secretary_mode_and_confirmation(self):
        self.allow("Calendar", "com.apple.iCal")
        i = self.inst("open_application", "Calendar")
        r = self.run_action(i.id)
        self.assertEqual(r.state, au.REFUSED)
        self.assertIn("tier 3", r.message)
        au.Permissions(self.policy).set_tier(3, True, confirmed=True)
        self.assertEqual(self.run_action(i.id, confirm=None).state, au.REFUSED)
        self.policy.set_secretary_mode(False)
        r = self.run_action(i.id)
        self.assertIn("Secretary Mode is paused", r.message)
        self.assertEqual(self.opened, [])
        self.policy.set_secretary_mode(True)
        r = self.run_action(i.id)
        self.assertEqual(r.state, au.COMPLETED)
        self.assertEqual(self.opened, [("Calendar", "com.apple.iCal")])

    def test_audit_has_only_the_identifier_and_result(self):
        self.allow("Notes")
        au.Permissions(self.policy).set_tier(3, True, confirmed=True)
        self.run_action(self.inst("open_application", "Notes").id)
        done = self.events(EventType.ACTION_COMPLETED)[-1]
        self.assertEqual(done.details["application"], "Notes")
        self.assertIsNone(done.details["target_id"])
        self.assertEqual(set(done.details),
                         {"id", "type", "tier", "target_kind", "target_id", "application"})

    def test_a_hand_edited_allowlist_entry_is_never_used(self):
        path = self.data_dir / "settings.json"
        self.allow("Notes")
        doc = json.loads(path.read_text())
        doc["applications"] += [{"name": "/bin/sh"}, {"name": "-a Terminal"},
                                {"name": "Fine", "bundle_id": "x; rm -rf ~"}, "Terminal"]
        path.write_text(json.dumps(doc))
        self.assertEqual([a["name"] for a in au.applications(self.store)], ["Notes"])
        apps = [i.target_id for i in au.instances(self.policy, self.now) if i.type == "open_application"]
        self.assertEqual(apps, ["Notes"])
        self.assertEqual(self.opened, [])

    def test_unknown_or_removed_application_is_refused(self):
        self.allow("Notes")
        au.Permissions(self.policy).set_tier(3, True, confirmed=True)
        i = self.inst("open_application", "Notes")
        au.Permissions(self.policy).remove_app("Notes", confirmed=True)
        r = self.run_action(i.id)
        self.assertEqual(r.state, au.REFUSED)
        self.assertEqual(self.opened, [])

    def test_launch_failure_gives_recovery(self):
        self.allow("Notes")
        au.Permissions(self.policy).set_tier(3, True, confirmed=True)
        with mock.patch("kaguya.launcher.open_application", side_effect=OSError("no")):
            r = self.run_action(self.inst("open_application", "Notes").id)
        self.assertEqual(r.state, au.FAILED)
        self.assertIn("allowlist", r.recovery)

    def test_cli_app_commands(self):
        code, out, _ = self.run_cli("action", "app", "allow", "Calendar")
        self.assertEqual(code, 2)
        self.assertEqual(au.applications(self.store), [])
        code, out, _ = self.run_cli("action", "app", "allow", "Calendar", "--yes")
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("action", "app", "allow", "/bin/sh", "--yes")
        self.assertNotEqual(code, 0)
        code, out, _ = self.run_cli("action", "app", "list")
        self.assertIn("Calendar", out)
        self.assertNotIn("/bin/sh", out)


class LauncherTest(ActionCase):
    def test_argv_is_fixed_and_validated(self):
        self.assertEqual(launcher.argv("Calendar"), ["/usr/bin/open", "-a", "Calendar"])
        self.assertEqual(launcher.argv("Calendar", "com.apple.iCal"),
                         ["/usr/bin/open", "-b", "com.apple.iCal"])
        for bad in ("/Applications/X.app", "-n", "..", "a;b", "a`b`", "x\ny", "a" * 80):
            with self.assertRaises(launcher.LaunchRefused, msg=bad):
                launcher.argv(bad)
        with self.assertRaises(launcher.LaunchRefused):
            launcher.argv("Calendar", "-b evil")

    def test_only_the_launcher_starts_a_process_and_never_through_a_shell(self):
        for path in (ROOT / "kaguya").glob("*.py"):
            tree = ast.parse(path.read_text())
            names = {a.name.split(".")[0] for n in ast.walk(tree)
                     if isinstance(n, (ast.Import, ast.ImportFrom))
                     for a in (n.names if isinstance(n, ast.Import) else [])}
            names |= {(n.module or "").split(".")[0] for n in ast.walk(tree)
                      if isinstance(n, ast.ImportFrom)}
            if path.name != "launcher.py":
                self.assertNotIn("subprocess", names, path.name)
        src = (ROOT / "kaguya" / "launcher.py").read_text()
        tree = ast.parse(src)
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                 and getattr(n.func, "attr", "") == "run"]
        self.assertEqual(len(calls), 2)  # open an application; capture the screen once
        for call in calls:
            kw = {k.arg: k.value for k in call.keywords}
            self.assertIs(kw["shell"].value, False)
            self.assertIn("timeout", kw)
            self.assertIsInstance(call.args[0], (ast.Call, ast.Name))  # a built argv list
        self.assertNotIn("Popen", src)
        self.assertNotIn("os.system", src)

    def test_the_real_call_uses_open_without_a_shell(self):
        with mock.patch("kaguya.launcher.subprocess.run") as run:  # a fake process runner
            REAL_OPEN("Calendar")
            REAL_OPEN("Calendar", "com.apple.iCal")
        (a1, k1), (a2, _) = run.call_args_list
        self.assertEqual(a1[0], ["/usr/bin/open", "-a", "Calendar"])
        self.assertEqual(a2[0], ["/usr/bin/open", "-b", "com.apple.iCal"])
        self.assertIs(k1["shell"], False)
        self.assertTrue(k1["timeout"])
        with self.assertRaises(launcher.LaunchRefused):
            REAL_OPEN("/bin/sh")
        self.assertEqual(run.call_count, 2)


# --- 5. Ask proposes, never executes ------------------------------------------------------------

class AskTest(ActionCase):
    def test_ask_returns_a_proposal_and_changes_nothing(self):
        c = self.add("Draft memo", due=self.day(1))
        before = self.snapshot()
        r = self.ask_at("start draft memo")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(r["kind"], "action_proposal")
        self.assertIn("not done", r["answer"])
        p = r["proposal"]
        self.assertEqual(p["type"], "commitment.start")
        self.assertIn("kaguya action run", p["command"])
        self.assertEqual(self.commitment(c.id).state, S.OPEN)
        self.assertEqual(self.store.action_records(), [])

    def test_ask_for_external_actions_is_unsupported(self):
        self.add("Draft memo")
        before = self.snapshot()
        for text in ("email Dana the memo", "send a message to the dean", "browse the web",
                     "forward this to Sam"):
            r = self.ask_at(text)
            self.assertIn("tier 4", r["answer"], text)
            self.assertNotIn("proposal", r)
        self.assertEqual(self.snapshot(), before)

    def test_ask_refuses_paths_and_unknown_apps(self):
        before = self.snapshot()
        for text in ("open /Applications/Terminal.app", "open ~/secret", "open -a Terminal",
                     "open ../Terminal", "open C:\\Windows"):
            r = self.ask_at(text)
            self.assertNotIn("proposal", r, text)
            self.assertIn("never a path or a command", r["answer"], text)
        r = self.ask_at("open Terminal")
        self.assertNotIn("proposal", r)
        self.assertIn("allowlist", r["answer"])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.opened, [])

    def test_ask_proposes_a_view(self):
        r = self.ask_at("open review")
        self.assertEqual(r["proposal"]["type"], "view.open")


# --- planning classification --------------------------------------------------------------------

class PlanningTest(ActionCase):
    def test_actions_are_classified(self):
        self.add("Draft memo", due=self.day(2))
        self.add("Chase reply", waiting_on="Dana")
        plan = plan_for_project(self.policy, self.projects.get(self.project.id), self.today,
                                execution=True)
        by = {e["category"] for e in plan.execution}
        self.assertTrue(by <= {au.INFORMATIONAL, au.OWNER, au.EXECUTABLE, au.UNSUPPORTED})
        self.assertIn(au.EXECUTABLE, by)
        self.assertEqual(len(plan.execution), len(plan.actions))
        for a, e in zip(plan.actions, plan.execution):
            if a.kind == "follow_up":
                self.assertEqual(e["category"], au.UNSUPPORTED)
            if e["category"] == au.EXECUTABLE:
                self.assertTrue(au.preview(self.policy, e["action_id"], now=self.now)["id"])
        self.assertIn("execution", plan.to_dict()["actions"][0])

    def test_tier_off_needs_owner_confirmation(self):
        self.add("Draft memo", due=self.day(2))
        au.Permissions(self.policy).set_tier(2, False, confirmed=True)
        plan = plan_for_project(self.policy, self.projects.get(self.project.id), self.today,
                                execution=True)
        self.assertNotIn(au.EXECUTABLE, {e["category"] for e in plan.execution})

    def test_plan_cli_shows_execution_and_writes_nothing(self):
        self.add("Draft memo", due=self.day(2))
        before = self.snapshot()
        code, out, _ = self.run_cli("plan", "Northstar")
        self.assertEqual(code, 0)
        self.assertIn("execution: executable: kaguya action run", out)
        self.assertEqual(self.snapshot(), before)


# --- boundaries ---------------------------------------------------------------------------------

class BoundaryTest(ActionCase):
    def test_revoked_and_disabled_work_offers_no_actions(self):
        c = self.add("Draft memo")
        i = self.inst("commitment.start", c.id)
        self.policy.revoke_source(self.source.id)
        self.assertIsNone(au.instance_for(self.policy, "commitment.start", c.id, self.now))
        r = self.run_action(i.id)
        self.assertEqual(r.state, au.REFUSED)
        self.assertEqual(self.commitment(c.id).state, S.OPEN)

    def test_paused_reads_no_source(self):
        c = self.add("Draft memo")
        self.policy.set_secretary_mode(False)
        import builtins
        real_open, opened = builtins.open, []

        def spy(path, *a, **k):
            opened.append(str(path))
            return real_open(path, *a, **k)

        with mock.patch("builtins.open", side_effect=spy):
            au.instances(self.policy, self.now)
            au.preview(self.policy, self.inst("commitment.start", c.id).id, now=self.now)
        root = str(self.fixture_root)
        self.assertFalse([p for p in opened if p.startswith(root)])

    def test_no_background_loop_or_network(self):
        src = (ROOT / "kaguya" / "automation.py").read_text()
        tree = ast.parse(src)
        mods = {(n.module or "").split(".")[0] for n in ast.walk(tree)
                if isinstance(n, ast.ImportFrom)}
        mods |= {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import)
                 for a in n.names}
        for bad in ("socket", "http", "urllib", "threading", "asyncio", "sched", "subprocess",
                    "multiprocessing", "webbrowser", "requests"):
            self.assertNotIn(bad, mods)
        self.assertNotIn("while True", src)
