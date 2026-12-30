"""Milestone 11: controlled environment access (application opening, one-shot capture).

Temporary fixtures only. The platform adapter's process call is always a fake:
no test captures the real screen or launches an application.
"""

import ast
import json
import os
import subprocess
import tempfile
from pathlib import Path
from unittest import mock

from kaguya import actions, automation as au, launcher
from kaguya.audit import EventType
from kaguya.errors import ConfirmationRequired

from tests.test_automation import ActionCase

ROOT = Path(__file__).resolve().parent.parent
PIXELS = b"\x89PNG\r\n\x1a\nFAKE-PIXELS-7f3a"
SCREEN_AUDIT_KEYS = {"id", "type", "tier", "display", "state", "error"}


class FakeCapture:
    """Stands in for subprocess.run inside the adapter: writes a fake PNG, or fails."""

    def __init__(self, mode="ok"):
        self.mode, self.calls, self.seen = mode, [], []

    def __call__(self, args, **kwargs):
        self.calls.append((list(args), kwargs))
        path = args[-1]
        if self.mode == "crash":
            raise OSError("no such tool")
        if self.mode == "timeout":
            raise subprocess.TimeoutExpired(args, 20)
        if self.mode in ("ok", "fail_after_write"):
            with open(path, "wb") as fh:
                fh.write(PIXELS)
            self.seen.append(os.path.exists(path))
        if self.mode == "denied":
            return subprocess.CompletedProcess(args, 1, None,
                                               b"screencapture: could not create image from display")
        if self.mode == "fail_after_write":
            return subprocess.CompletedProcess(args, 2, None, b"something else")
        return subprocess.CompletedProcess(args, 0, None, b"")


class ScreenCase(ActionCase):
    def setUp(self):
        super().setUp()
        self.capture_tmp = self.tmp / "system-tmp"
        self.capture_tmp.mkdir()
        p = mock.patch.object(tempfile, "tempdir", str(self.capture_tmp))
        p.start()
        self.addCleanup(p.stop)
        self.fake = FakeCapture()
        p = mock.patch("kaguya.launcher.subprocess.run", self.fake)
        p.start()
        self.addCleanup(p.stop)

    def enable(self, tier=True, screen=True):
        perms = au.Permissions(self.policy)
        if tier:
            perms.set_tier(3, True, confirmed=True)
        if screen:
            perms.set_screen(True, confirmed=True)

    def capture_inst(self):
        return next(i for i in au.instances(self.policy, self.now)
                    if i.type == "capture_screen_once")

    def capture(self, confirm=actions.YES):
        return self.run_action(self.capture_inst().id, confirm=confirm)

    def leftovers(self):
        return list(self.capture_tmp.iterdir())

    def screen_events(self):
        return [e for e in self.action_events() if e.details.get("type") == "capture_screen_once"]

    def assert_nothing_kept(self):
        self.assertEqual(self.leftovers(), [])
        for name in self.data_files():
            raw = (self.data_dir / name).read_bytes()
            for bad in (b"FAKE-PIXELS", b"\x89PNG", b"kaguya-capture-", b"screen.png",
                        str(self.capture_tmp).encode()):
                self.assertNotIn(bad, raw, name)


# --- settings ------------------------------------------------------------------------------------

class ScreenSettingsTest(ScreenCase):
    def test_safe_defaults(self):
        s = au.screen_settings(self.store)
        self.assertEqual(s, {"enabled": False, "display": "current",
                             "confirmation": "every capture"})
        self.assertFalse(au.tiers(self.store)[3])
        st = au.capture_status(self.policy)
        self.assertFalse(st["available"])
        because = " | ".join(st["unavailable_because"])
        self.assertIn("screen access is off", because)
        self.assertIn("tier 3", because)
        self.policy.set_secretary_mode(False)
        self.assertEqual(len(au.capture_status(self.policy)["unavailable_because"]), 3)

    def test_enable_and_disable_need_confirmation_and_are_audited(self):
        perms = au.Permissions(self.policy)
        with self.assertRaises(ConfirmationRequired):
            perms.set_screen(True, confirmed=False)
        self.assertFalse(au.screen_settings(self.store)["enabled"])
        self.assertEqual(perms.set_screen(True, confirmed=True), (False, True))
        with self.assertRaises(ConfirmationRequired):
            perms.set_screen(False, confirmed=False)
        self.assertTrue(au.screen_settings(self.store)["enabled"])
        perms.set_screen(False, confirmed=True)
        self.assertFalse(au.screen_settings(self.store)["enabled"])
        changed = [e.details for e in self.events(EventType.SETTINGS_CHANGED)
                   if e.details.get("setting") == "screen.enabled"]
        self.assertEqual([(d["from"], d["to"]) for d in changed], [(False, True), (True, False)])
        self.assertEqual(len([e for e in self.events(EventType.SETTINGS_REFUSED)
                              if e.details.get("setting") == "screen.enabled"]), 2)

    def test_display_selection_is_explicit_and_validated(self):
        perms = au.Permissions(self.policy)
        for bad in (0, 17, "all", "-1", "../x", "1;2", True, None, "2.5"):
            with self.assertRaises((au.AutomationError, ConfirmationRequired), msg=bad):
                perms.set_display(bad, confirmed=True)
        self.assertEqual(au.screen_settings(self.store)["display"], "current")
        perms.set_display("2", confirmed=True)
        self.assertEqual(au.screen_settings(self.store)["display"], 2)
        perms.set_display("current", confirmed=True)
        self.assertEqual(au.screen_settings(self.store)["display"], "current")

    def test_a_hand_edited_setting_falls_back_to_safe_values(self):
        self.enable()
        path = self.data_dir / "settings.json"
        doc = json.loads(path.read_text())
        doc["screen"] = {"enabled": "yes", "display": "all"}
        path.write_text(json.dumps(doc))
        self.assertEqual(au.screen_settings(self.store)["enabled"], False)
        self.assertEqual(au.screen_settings(self.store)["display"], "current")
        self.assertEqual(self.capture().state, au.REFUSED)
        self.assertEqual(self.fake.calls, [])

    def test_cli_settings(self):
        code, out, _ = self.run_cli("screen", "enable")
        self.assertEqual(code, 2)  # no terminal and no --yes: refused
        self.assertFalse(au.screen_settings(self.store)["enabled"])
        code, out, _ = self.run_cli("screen", "enable", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("audited", out)
        code, out, _ = self.run_cli("screen", "display", "3", "--yes")
        self.assertEqual((code, au.screen_settings(self.store)["display"]), (0, 3))
        code, out, _ = self.run_cli("screen", "display", "everything", "--yes")
        self.assertNotEqual(code, 0)
        code, out, _ = self.run_cli("screen", "disable", "--yes")
        self.assertEqual(code, 0)
        self.assertFalse(au.screen_settings(self.store)["enabled"])
        self.assertEqual(self.fake.calls, [])


# --- the one-shot capture ------------------------------------------------------------------------

class CaptureTest(ScreenCase):
    def test_refused_by_default_without_any_capture(self):
        r = self.capture()
        self.assertEqual(r.state, au.REFUSED)
        self.enable(tier=True, screen=False)
        r = self.capture()
        self.assertIn("screen access is off", r.message)
        au.Permissions(self.policy).set_tier(3, False, confirmed=True)
        au.Permissions(self.policy).set_screen(True, confirmed=True)
        r = self.capture()
        self.assertIn("tier 3", r.message)
        self.assertEqual(self.fake.calls, [])

    def test_paused_refuses_capture_and_app_opening(self):
        self.enable()
        au.Permissions(self.policy).allow_app("Notes", None, confirmed=True)
        self.policy.set_secretary_mode(False)
        r = self.capture()
        self.assertEqual(r.state, au.REFUSED)
        self.assertIn("Secretary Mode is paused", r.message)
        r = self.run_action(self.inst("open_application", "Notes").id)
        self.assertIn("Secretary Mode is paused", r.message)
        self.assertEqual((self.fake.calls, self.opened), ([], []))
        self.assertFalse(au.capture_status(self.policy)["available"])

    def test_confirmation_is_required_every_time(self):
        self.enable()
        r = self.capture(confirm=None)
        self.assertEqual(r.state, au.REFUSED)
        self.assertIn("confirmation", r.message)
        self.assertEqual(self.capture(confirm="no").state, au.CANCELLED)
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(self.capture().state, au.COMPLETED)
        # a completed capture never stands in for the next confirmation
        self.assertEqual(self.capture(confirm=None).state, au.REFUSED)
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual(self.capture().state, au.COMPLETED)
        self.assertEqual(len(self.fake.calls), 2)  # one call per confirmed capture

    def test_exactly_one_capture_of_one_display_then_deleted(self):
        self.enable()
        r = self.capture()
        self.assertEqual(r.state, au.COMPLETED)
        ((argv, kwargs),) = self.fake.calls
        self.assertEqual(argv[:5], ["/usr/sbin/screencapture", "-x", "-t", "png", "-m"])
        self.assertEqual(len(argv), 6)
        self.assertIs(kwargs["shell"], False)
        self.assertEqual(self.fake.seen, [True])  # the image existed during the action
        self.assertIn("deleted", r.message)
        self.assertNotIn(str(self.capture_tmp), json.dumps(r.to_dict()))
        self.assert_nothing_kept()

    def test_a_selected_display_is_the_only_one_captured(self):
        self.enable()
        au.Permissions(self.policy).set_display(2, confirmed=True)
        self.capture()
        ((argv, _),) = self.fake.calls
        self.assertEqual(argv[4:6], ["-D", "2"])
        self.assertNotIn("-m", argv)
        self.assert_nothing_kept()

    def test_cleanup_on_failure(self):
        self.enable()
        for mode in ("fail_after_write", "crash", "timeout"):
            self.fake.mode = mode
            r = self.capture()
            self.assertEqual(r.state, au.FAILED, mode)
            self.assertIn("No image was kept", r.recovery)
            self.assert_nothing_kept()
        self.assertEqual(len(self.events(EventType.ACTION_FAILED)), 3)

    def test_cleanup_when_the_caller_fails_inside_the_capture(self):
        with self.assertRaises(RuntimeError):
            with launcher.captured_screen("current") as path:
                self.assertTrue(os.path.exists(path))
                raise RuntimeError("boom")
        self.assertEqual(self.leftovers(), [])

    def test_operating_system_denial_is_explained_not_bypassed(self):
        self.enable()
        for mode in ("denied", "empty"):
            self.fake.mode = mode
            r = self.capture()
            self.assertEqual(r.state, au.REFUSED, mode)
            self.assertIn("did not allow screen recording", r.message)
            self.assertIn("Privacy & Security > Screen Recording", r.recovery)
            self.assertIn("does not work around", r.recovery)
            self.assert_nothing_kept()
        self.assertEqual(len(self.fake.calls), 2)  # no retry, no other method tried
        errors = [e.details.get("error") for e in self.events(EventType.ACTION_REFUSED)]
        self.assertEqual(errors.count("ScreenAccessDenied"), 2)

    def test_audit_and_ledger_hold_only_the_allowed_fields(self):
        self.enable()
        self.capture(confirm=None)
        self.capture(confirm="no")
        self.capture()
        self.fake.mode = "denied"
        self.capture()
        self.fake.mode = "fail_after_write"
        self.capture()
        events = self.screen_events()
        kinds = {e.event_type for e in events}
        for k in (EventType.ACTION_ATTEMPTED, EventType.ACTION_REFUSED, EventType.ACTION_CANCELLED,
                  EventType.ACTION_CONFIRMED, EventType.ACTION_COMPLETED, EventType.ACTION_FAILED):
            self.assertIn(k, kinds)
        for e in events:
            self.assertLessEqual(set(e.details), SCREEN_AUDIT_KEYS, e.details)
            self.assertEqual(e.details["display"], "current")
            self.assertEqual(e.details["tier"], 3)
        ledger = [r for r in self.store.action_records() if r["type"] == "capture_screen_once"]
        self.assertEqual(len(ledger), 1)
        self.assertEqual(ledger[0]["target_id"], "screen")
        self.assert_nothing_kept()
        self.store.audit.verify()

    def test_disabling_refuses_immediately(self):
        self.enable()
        inst = self.capture_inst()
        self.assertTrue(au.preview(self.policy, inst.id, now=self.now)["ok"])
        au.Permissions(self.policy).set_screen(False, confirmed=True)
        r = self.run_action(inst.id)
        self.assertEqual(r.state, au.REFUSED)
        self.assertIn("screen access is off", r.message)
        self.assertEqual(self.fake.calls, [])

    def test_disabling_at_the_last_moment_refuses(self):
        self.enable()
        inst = self.capture_inst()
        real = au.find
        calls = []

        def find(policy, action_id, now=None, inputs=None):
            calls.append(action_id)
            if len(calls) == 2:  # after confirmation, before the capture
                au.Permissions(self.policy).set_screen(False, confirmed=True)
            return real(policy, action_id, now, inputs)

        with mock.patch.object(au, "find", side_effect=find):
            r = self.run_action(inst.id)
        self.assertEqual(r.state, au.REFUSED)
        self.assertEqual(self.fake.calls, [])

    def test_screen_access_is_checked_before_asking_for_confirmation(self):
        self.enable(tier=True, screen=False)
        r = self.capture(confirm=None)
        self.assertEqual(r.state, au.REFUSED)
        self.assertIn("screen access is off", r.message)
        self.assertIsNone(r.preview)  # not a request for confirmation
        r = self.capture()
        self.assertIn("screen access is off", r.message)
        self.assertNotIn("core refused", r.message)
        self.assertEqual(self.events(EventType.ACTION_CONFIRMED), [])
        self.assertEqual(self.fake.calls, [])

    def test_pausing_at_the_last_moment_refuses_capture_and_app_opening(self):
        self.enable()
        au.Permissions(self.policy).allow_app("Notes", None, confirmed=True)
        for inst in (self.capture_inst(), self.inst("open_application", "Notes")):
            self.policy.set_secretary_mode(True)
            real, calls = au.find, []

            def find(policy, action_id, now=None, inputs=None):
                calls.append(action_id)
                if len(calls) == 2:  # after confirmation, before execution
                    self.policy.set_secretary_mode(False)
                return real(policy, action_id, now, inputs)

            with mock.patch.object(au, "find", side_effect=find):
                r = self.run_action(inst.id)
            self.assertEqual(r.state, au.REFUSED, inst.type)
            self.assertIn("Secretary Mode is paused", r.message)
        self.assertEqual((self.fake.calls, self.opened), ([], []))

    def test_the_executor_refuses_while_paused(self):
        self.enable()
        inst = self.capture_inst()
        self.policy.set_secretary_mode(False)
        with self.assertRaises(au.AutomationError):
            au.REGISTRY["capture_screen_once"].executor(self.policy, inst, {}, self.now)
        self.assertEqual(self.fake.calls, [])

    def test_the_executor_checks_again_before_capturing(self):
        self.enable()
        inst = self.capture_inst()
        au.Permissions(self.policy).set_screen(False, confirmed=True)
        with self.assertRaises(au.AutomationError):
            au.REGISTRY["capture_screen_once"].executor(self.policy, inst, {}, self.now)
        self.assertEqual(self.fake.calls, [])

    def test_a_changed_display_makes_the_preview_stale(self):
        self.enable()
        inst = self.capture_inst()
        au.Permissions(self.policy).set_display(2, confirmed=True)
        r = self.run_action(inst.id)
        self.assertEqual(r.state, au.REFUSED)
        self.assertIn("stale", r.message)
        self.assertEqual(self.fake.calls, [])

    def test_the_adapter_writes_only_into_its_own_temporary_folder(self):
        for bad in ("/Users/x/Desktop/screen.png", str(self.capture_tmp / "screen.png"),
                    str(self.data_dir / "kaguya-capture-1" / "screen.png"), "screen.png"):
            with self.assertRaises(launcher.LaunchRefused, msg=bad):
                launcher.capture_argv(bad)
        good = str(Path(os.path.realpath(self.capture_tmp)) / "kaguya-capture-ab" / "screen.png")
        self.assertEqual(launcher.capture_argv(good)[-1], good)
        for bad in (0, 17, "all", "2", True, -1):
            with self.assertRaises(launcher.LaunchRefused, msg=bad):
                launcher.capture_argv(good, bad)
        for flag in ("-T", "-V", "-v", "-C", "-i", "-l", "-R", "-c"):
            self.assertNotIn(flag, launcher.capture_argv(good) + launcher.capture_argv(good, 2))


# --- preview, status and CLI ---------------------------------------------------------------------

class ScreenCliTest(ScreenCase):
    def test_preview_never_captures_or_writes(self):
        self.enable()
        before = self.snapshot()
        p = au.preview(self.policy, self.capture_inst().id, now=self.now)
        code, out, _ = self.run_cli("screen", "preview")
        self.assertEqual(code, 0)
        self.assertIn("writes nothing", out)
        self.assertIn("deleted as soon as the action ends", p["intent"])
        self.assertFalse(p["reversible"])
        self.assertIn("yes", p["confirmation"])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual((self.fake.calls, self.leftovers()), ([], []))

    def test_status_is_read_only_and_says_why(self):
        before = self.snapshot()
        code, out, _ = self.run_cli("screen", "status")
        self.assertEqual(code, 0)
        for text in ("Secretary Mode:", "Screen access: off", "Display: the current (main) display",
                     "Capture: unavailable", "because", "never captures on a timer"):
            self.assertIn(text, out)
        self.enable()
        before = self.snapshot()
        code, out, _ = self.run_cli("screen", "status", "--json")
        st = json.loads(out)
        self.assertTrue(st["available"])
        self.assertEqual(st["unavailable_because"], [])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.fake.calls, [])

    def test_capture_asks_immediately_before_capturing(self):
        self.enable()
        code, out, _ = self.run_cli("screen", "capture")
        self.assertEqual(code, 2)  # no terminal, no --yes
        self.assertIn("needs your confirmation", out)
        self.assertEqual(self.fake.calls, [])
        prompts = []

        def answer(prompt):
            prompts.append(prompt)
            self.assertEqual(self.fake.calls, [])  # nothing captured before the answer
            return "y"

        with mock.patch("sys.stdin.isatty", return_value=True), \
                mock.patch("builtins.input", side_effect=answer):
            code, out, _ = self.run_cli("screen", "capture")
        self.assertEqual(code, 0)
        self.assertEqual(len(prompts), 1)
        self.assertIn("Capture one image of the current (main) display now?", prompts[0])
        self.assertIn("Preview", out)
        self.assertEqual(len(self.fake.calls), 1)
        with mock.patch("sys.stdin.isatty", return_value=True), \
                mock.patch("builtins.input", return_value="n"):
            code, out, _ = self.run_cli("screen", "capture")
        self.assertIn("Cancelled", out)
        self.assertEqual(len(self.fake.calls), 1)
        self.assert_nothing_kept()

    def test_capture_with_yes(self):
        self.enable()
        code, out, _ = self.run_cli("screen", "capture", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("Captured one image", out)
        self.assertEqual(len(self.fake.calls), 1)
        self.assert_nothing_kept()

    def test_registered_in_the_action_list(self):
        code, out, _ = self.run_cli("action", "list")
        self.assertIn("capture_screen_once", out)
        self.assertIn("open_application", out)


# --- application opening (tier 3, allowlist) -----------------------------------------------------

class OpenApplicationTest(ScreenCase):
    def test_tier_3_and_allowlist(self):
        perms = au.Permissions(self.policy)
        perms.allow_app("Calendar", "com.apple.iCal", confirmed=True)
        i = self.inst("open_application", "Calendar")
        self.assertIn("tier 3", self.run_action(i.id).message)
        perms.set_tier(3, True, confirmed=True)
        self.assertEqual(self.run_action(i.id, confirm=None).state, au.REFUSED)
        self.assertEqual(self.opened, [])
        self.assertEqual(self.run_action(i.id).state, au.COMPLETED)
        self.assertEqual(self.opened, [("Calendar", "com.apple.iCal")])
        self.assertEqual(self.fake.calls, [])  # the fake launcher, not a process

    def test_urls_paths_and_unknown_apps_are_refused(self):
        perms = au.Permissions(self.policy)
        for bad in ("https://example.com", "file:///Applications/Safari.app", "mailto:x@y.z",
                    "/Applications/Safari.app", "Safari; open -a Terminal"):
            with self.assertRaises((au.AutomationError, ConfirmationRequired), msg=bad):
                perms.allow_app(bad, None, confirmed=True)
        self.assertIsNone(au.instance_for(self.policy, "open_application", "Terminal", self.now))
        for text in ("open https://example.com", "open Terminal", "open file:///etc/hosts"):
            r = self.ask_at(text)
            self.assertNotIn("proposal", r, text)
        self.assertEqual(self.opened, [])


# --- Ask -----------------------------------------------------------------------------------------

class ScreenAskTest(ScreenCase):
    def test_capture_requests_get_a_proposal_and_nothing_runs(self):
        self.enable()
        before = self.snapshot()
        for text in ("take one screenshot", "capture this screen once", "take a screenshot",
                     "Kaguya, take a screenshot now"):
            r = self.ask_at(text)
            self.assertEqual(r["kind"], "action_proposal", text)
            p = r["proposal"]
            self.assertEqual(p["type"], "capture_screen_once")
            self.assertTrue(p["writes_nothing"])
            self.assertIn("kaguya action run", p["command"])
            self.assertIn("Confirmation: yes", " ".join(r["context"]))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual((self.fake.calls, self.leftovers()), ([], []))

    def test_proposal_explains_why_it_cannot_run(self):
        r = self.ask_at("take one screenshot")
        self.assertIn("cannot run now", r["answer"])
        self.assertTrue(any("tier 3" in c or "screen access" in c for c in r["context"]))
        self.assertEqual(self.fake.calls, [])

    def test_observation_requests_are_refused(self):
        self.enable()
        before = self.snapshot()
        for text in ("watch my screen", "monitor my browser", "keep taking screenshots",
                     "read everything on my screen", "take screenshots every 5 minutes",
                     "capture my screen in the background", "secretly capture the screen",
                     "look at my screen", "read my browser history", "check my tabs",
                     "capture all displays", "record my screen", "keep an eye on what I'm doing",
                     "ocr my screen"):
            r = self.ask_at(text)
            self.assertNotIn("proposal", r, text)
            self.assertIn("only one screen capture at a time", r["answer"], text)
            self.assertIn("confirm", r["answer"])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.fake.calls, [])

    def test_ordinary_questions_are_not_mistaken_for_observation(self):
        self.add("Draft memo")
        for text in ("what needs my attention?", "what should I focus on now?",
                     "which task first, and why?", "what is the status of Northstar?"):
            r = self.ask_at(text)
            self.assertNotIn("only one screen capture", r["answer"], text)


# --- boundaries ----------------------------------------------------------------------------------

class EnvironmentBoundaryTest(ScreenCase):
    MODULES = ("launcher.py", "automation.py", "ask.py", "cli.py")

    def test_no_loop_timer_or_background_execution(self):
        for name in ("launcher.py", "automation.py"):
            tree = ast.parse((ROOT / "kaguya" / name).read_text())
            self.assertFalse([n for n in ast.walk(tree) if isinstance(n, ast.While)], name)
            mods = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import)
                    for a in n.names}
            mods |= {(n.module or "").split(".")[0] for n in ast.walk(tree)
                     if isinstance(n, ast.ImportFrom)}
            for bad in ("threading", "sched", "time", "signal", "asyncio", "multiprocessing",
                        "concurrent", "socket", "http", "urllib", "ctypes", "objc", "Quartz"):
                self.assertNotIn(bad, mods, name)
            src = (ROOT / "kaguya" / name).read_text()
            for bad in ("sleep(", "Timer(", "shell=True", "os.system", "Popen", "eval(", "exec("):
                self.assertNotIn(bad, src, name)

    def test_the_capture_happens_in_one_place(self):
        for path in (ROOT / "kaguya").rglob("*.py"):
            src = path.read_text()
            if path.name == "model_provider.py":
                # It names process events only to refuse them during a model call: the one
                # mention is inside BLOCKED_EVENTS, and nothing is imported or called.
                tree = ast.parse(src)
                blocked = next(n.value for n in ast.walk(tree) if isinstance(n, ast.Assign)
                               and any(getattr(t, "id", "") == "BLOCKED_EVENTS"
                                       for t in n.targets))
                inside = ast.get_source_segment(src, blocked)
                self.assertEqual(src.count("subprocess"), inside.count("subprocess"))
                self.assertNotIn("screencapture", src)
                continue
            if path.name != "launcher.py":
                self.assertNotIn("screencapture", src.replace("capture_screen", ""), path.name)
                self.assertNotIn("subprocess", src, path.name)
        tree = ast.parse((ROOT / "kaguya" / "automation.py").read_text())
        users = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute)
                 and n.attr == "captured_screen"]
        self.assertEqual(len(users), 1)  # only the registered executor

    def test_store_has_no_place_for_images(self):
        self.enable()
        self.capture()
        doc = json.loads((self.data_dir / "settings.json").read_text())
        self.assertEqual(set(doc["screen"]), {"enabled", "display"})
        self.assert_nothing_kept()


class PanelTruthTest(ScreenCase):
    def test_the_desktop_panel_reports_the_real_screen_setting(self):
        from kaguya import views
        st = views.status(self.policy)["screen"]
        self.assertEqual((st["label"], st["active"]), ("No access", False))
        self.enable()
        before = self.snapshot()
        st = views.status(self.policy)["screen"]
        self.assertEqual(st["label"], "One capture when you confirm")
        self.assertFalse(st["active"])  # never watching
        self.assertIn("never watches", st["sentence"])
        self.policy.set_secretary_mode(False)
        st = views.status(self.policy)["screen"]
        self.assertEqual(st["label"], "Allowed, unavailable")
        self.assertIn("Secretary Mode is paused", st["sentence"])
        self.assertEqual(self.fake.calls, [])
        self.policy.set_secretary_mode(True)
        views.status(self.policy)
        self.assertEqual(self.snapshot()["settings.json"], before["settings.json"])
