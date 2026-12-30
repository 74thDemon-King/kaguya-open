"""One mutation path: the desktop and ``kaguya item`` go through the automation dispatcher.

These tests prove that the item protocol (``actions.perform``) cannot bypass the
dispatcher's safeguards (permission tiers, Secretary Mode, stale-target
re-checks, confirmation, audit, ledger) and cannot drift from the registry.
Temporary fixtures only; the desktop server binds to loopback in a thread.
"""

import ast
from pathlib import Path

from kaguya import actions, automation as au
from kaguya.actions import ActionError, ActionRefused
from kaguya.audit import EventType
from kaguya.commitments import CommitmentBook
from kaguya.errors import KaguyaError
from kaguya.models import Commitment, CommitmentState as S, QueueStatus

from tests.test_actions import ActionCase
from tests.test_desktop_server import ServerCase

ROOT = Path(__file__).resolve().parent.parent
# Core methods that change stored records or settings.
MUTATORS = {"transition", "start", "pause", "resume", "complete", "reopen", "defer", "edit",
            "set_waiting", "set_dependencies", "set_importance", "override_priority", "delete",
            "approve", "reject", "set_secretary_mode", "save_commitment", "save_queue_items",
            "replace_fact", "save_settings", "save_action_record", "approve_source",
            "revoke_source"}  # (ReviewQueue.add is not listed: views use set.add)


def calls_in(path):
    tree = ast.parse(path.read_text())
    return {n.func.attr for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}


class OnePathStructureTest(ActionCase):
    def test_interface_layers_call_no_core_mutator(self):
        for rel in ("kaguya/actions.py", "kaguya/views.py", "kaguya_desktop/server.py"):
            found = calls_in(ROOT / rel) & MUTATORS
            if rel.endswith("server.py"):
                # the one exception: the voice session's own pause (it closes the microphone and
                # stops playback; it changes no record or setting), called only on self.voice
                # (and resume: once Secretary Mode is on again the session rests in idle)
                found -= {"pause", "resume"}
                src = (ROOT / rel).read_text()
                self.assertEqual(re.findall(r"[\w.]+\.pause\(", src), ["self.voice.pause("])
                self.assertEqual(re.findall(r"[\w.]+\.resume\(", src), ["self.voice.resume("])
            self.assertEqual(found, set(), rel)

    def test_actions_dispatch_only_through_run(self):
        src = (ROOT / "kaguya" / "actions.py").read_text()
        self.assertIn("automation.run(", src)
        self.assertNotIn("CommitmentBook(policy)", src.split("def resolve")[1].split(
            "def allowed")[1])  # only resolve() reads records
        for name in ("executor", "_commitment", "_review", "_secretary", "_delete"):
            self.assertNotIn(name + "(", src)

    def test_server_mutates_only_through_actions_perform(self):
        tree = ast.parse((ROOT / "kaguya_desktop" / "server.py").read_text())
        imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
                    and n.module == "kaguya" for a in n.names}
        # voice: the one voice session (it reaches records only through ask.respond and, once the
        # owner confirms on screen, actions); voice_config: reading voice settings; continuity:
        # ask.respond with the page's follow-ups (names in memory, it writes nothing)
        self.assertEqual(imported, {"actions", "continuity", "views", "voice", "voice_config"})
        self.assertNotIn("automation", (ROOT / "kaguya_desktop" / "server.py").read_text()
                         .split('"""', 2)[2])

    def test_every_item_action_is_a_registered_type(self):
        for kind, table in actions.TABLES.items():
            for name, spec in table.items():
                reg = au.REGISTRY[spec.type]
                # A refresh stage targets its source.
                expected = {"refresh": "source"}.get(kind, kind)
                self.assertEqual(reg.target, expected, spec.type)
                self.assertEqual(spec.inputs, reg.inputs)
                self.assertEqual(spec.confirm, reg.confirmation)

    def test_offered_actions_match_the_registry_in_every_state(self):
        for state in S.STORED:
            c = Commitment(title="x", state=state)
            offered = set(actions.allowed("commitment", c))
            expected = {n for n, s in actions.COMMITMENT_SPECS.items()
                        if state != S.DELETED and state in s.registered.states}
            self.assertEqual(offered, expected, state)
        from kaguya.commitments import TRANSITIONS
        for name, table in TRANSITIONS.items():
            self.assertEqual(set(au.REGISTRY[f"commitment.{name}"].states), set(table), name)
        for status in (QueueStatus.PENDING, QueueStatus.DEFERRED, QueueStatus.APPROVED,
                       QueueStatus.REJECTED):
            item = next(iter(self.store.queue_items()))
            item.status = status
            self.assertEqual(set(actions.allowed("queue", item)),
                             {n for n, s in actions.QUEUE_SPECS.items()
                              if status in s.registered.states}, status)

    def test_item_protocol_cannot_reach_tier_3(self):
        types = {s.type for t in actions.TABLES.values() for s in t.values()}
        self.assertFalse({t for t in types if au.REGISTRY[t].tier >= 3})


class ItemDispatchTest(ActionCase):
    def prepare(self, ref, action, inputs=None, kind="commitment"):
        r = self.perform(ref, action, inputs, None, kind)
        return r.needs_confirmation["action_id"]

    def run_item(self, ref, action, action_id, inputs=None, confirm="yes", kind="commitment"):
        return actions.perform(self.policy, kind, ref, action, inputs, confirm, action_id)

    def test_prepare_writes_nothing_and_returns_the_action_id(self):
        before = self.data_bytes()
        r = self.perform(self.draft.id, "start")
        inst = au.instance_for(self.policy, "commitment.start", self.draft.id)
        prepared = r.needs_confirmation["action_id"]
        self.assertEqual(au.split_id(prepared), (inst.id, au.inputs_key({})))  # bound to inputs
        self.assertEqual(self.data_bytes(), before)

    def test_a_confirmed_item_action_is_dispatched_audited_and_ledgered(self):
        aid = self.prepare(self.draft.id, "start")
        self.assertTrue(self.run_item(self.draft.id, "start", aid).done)
        kinds = [e.event_type for e in self.events()][-4:]
        self.assertEqual(kinds, [EventType.ACTION_ATTEMPTED, EventType.ACTION_CONFIRMED,
                                 EventType.COMMITMENT_CHANGED, EventType.ACTION_COMPLETED])
        (rec,) = self.store.action_records()
        self.assertEqual((rec["id"], rec["type"], rec["state"]), (au.split_id(aid)[0], "commitment.start",
                                                                  "completed"))

    def test_a_changed_item_is_refused_as_stale(self):
        aid = self.prepare(self.draft.id, "start")
        self.book.edit(self.draft.id, "moved", due="2027-03-01")
        with self.assertRaises(ActionRefused) as cm:
            self.run_item(self.draft.id, "start", aid)
        self.assertIn("stale", str(cm.exception))
        self.assertEqual(self.reload(self.draft).state, S.OPEN)
        self.assertTrue(self.events(EventType.ACTION_REFUSED))

    def test_a_review_item_whose_status_changed_is_refused_as_stale(self):
        from kaguya.models import QueueStatus
        from kaguya.review import ReviewQueue
        item = next(i for i in self.store.queue_items() if i.status == QueueStatus.PENDING
                    and i.kind != "candidate")
        aid = self.prepare(item.id, "reject", kind="queue")
        ReviewQueue(self.policy).defer(item.id)  # pending -> deferred, still open
        with self.assertRaises(ActionRefused) as cm:
            self.run_item(item.id, "reject", aid, kind="queue")
        self.assertIn("stale", str(cm.exception))
        now = next(i for i in self.store.queue_items() if i.id == item.id)
        self.assertEqual(now.status, QueueStatus.DEFERRED)

    def test_an_action_id_from_another_item_is_refused(self):
        aid = self.prepare(self.email.id, "start")
        with self.assertRaises(ActionRefused):
            self.run_item(self.draft.id, "start", aid)
        aid = self.prepare(self.draft.id, "defer", {"reason": "x"})
        with self.assertRaises(ActionRefused):
            self.run_item(self.draft.id, "start", aid)
        self.assertEqual((self.reload(self.draft).state, self.reload(self.email).state),
                         (S.OPEN, S.OPEN))

    def test_a_repeat_is_already_done_with_one_change(self):
        aid = self.prepare(self.draft.id, "start")
        self.run_item(self.draft.id, "start", aid)
        history = len(self.reload(self.draft).history)
        # the item is now in progress: start is no longer offered at all
        with self.assertRaises(ActionError):
            self.run_item(self.draft.id, "start", aid)
        r = au.run(self.policy, aid, {}, "yes")
        self.assertEqual(r.state, "already_done")
        self.assertEqual(len(self.reload(self.draft).history), history)

    def test_tier_2_off_refuses_item_actions_before_and_after_the_prompt(self):
        aid = self.prepare(self.draft.id, "start")
        au.Permissions(self.policy).set_tier(2, False, confirmed=True)
        with self.assertRaises(ActionRefused) as cm:
            self.perform(self.draft.id, "start")
        self.assertIn("tier 2", str(cm.exception))
        with self.assertRaises(ActionRefused):
            self.run_item(self.draft.id, "start", aid)
        self.assertEqual(self.reload(self.draft).state, S.OPEN)

    def test_tier_turned_off_between_prompt_and_execution_is_refused(self):
        aid = self.prepare(self.draft.id, "start")
        real, calls = au.find, []

        def find(policy, action_id, now=None, inputs=None):
            calls.append(action_id)
            if len(calls) == 2:
                au.Permissions(self.policy).set_tier(2, False, confirmed=True)
            return real(policy, action_id, now, inputs)

        from unittest import mock
        with mock.patch.object(au, "find", side_effect=find):
            with self.assertRaises(ActionRefused):
                self.run_item(self.draft.id, "start", aid)
        self.assertEqual(self.reload(self.draft).state, S.OPEN)

    def test_pausing_is_always_possible(self):
        perms = au.Permissions(self.policy)
        for tier in (1, 2, 3):
            perms.set_tier(tier, False, confirmed=True)
        self.policy.set_secretary_mode(True)
        aid = self.prepare("", "secretary_off", kind="system")
        self.assertTrue(self.run_item("", "secretary_off", aid, kind="system").done)
        self.assertFalse(self.policy.secretary_mode)

    def test_declining_writes_nothing(self):
        aid = self.prepare(self.draft.id, "start")
        before = self.data_bytes()
        for answer in ("no", "", "y "):
            self.assertFalse(self.run_item(self.draft.id, "start", aid, confirm=answer).done)
        self.assertEqual(self.data_bytes(), before)

    def test_the_core_still_decides_reasons_and_typed_ids(self):
        aid = self.prepare(self.draft.id, "delete")
        with self.assertRaises(KaguyaError):
            self.run_item(self.draft.id, "delete", aid, confirm="yes")
        self.assertEqual(self.reload(self.draft).state, S.OPEN)
        refusals = self.events(EventType.COMMITMENT_REFUSED)
        self.assertEqual(refusals[-1].details["reason"], "deletion not confirmed")
        self.assertTrue(self.run_item(self.draft.id, "delete", aid,
                                      confirm=self.draft.id[:8]).done)

    def test_records_of_a_revoked_source_stay_manageable_but_are_not_offered(self):
        self.policy.revoke_source(self.source.id)
        self.assertIsNone(au.instance_for(self.policy, "commitment.delete", self.draft.id))
        aid = self.prepare(self.draft.id, "delete")
        self.assertTrue(self.run_item(self.draft.id, "delete", aid,
                                      confirm=self.draft.id[:8]).done)

    def test_item_and_cli_actions_have_the_same_effect(self):
        aid = self.prepare(self.draft.id, "defer", {"reason": "exams", "until": "2027-02-01"})
        self.run_item(self.draft.id, "defer", aid, {"reason": "exams", "until": "2027-02-01"})
        inst = au.instance_for(self.policy, "commitment.defer", self.email.id)
        au.run(self.policy, inst.id, {"reason": "exams", "until": "2027-02-01"}, "yes")
        a, b = self.reload(self.draft), self.reload(self.email)
        self.assertEqual((a.state, a.defer_until), (b.state, b.defer_until))
        strip = lambda h: {k: v for k, v in h.items() if k != "at"}  # noqa: E731
        self.assertEqual(strip(a.history[-1]), strip(b.history[-1]))


class DesktopDispatchTest(ServerCase):
    def prepare(self, action="start", inputs=None, kind="commitment", ref=None):
        req = {"kind": kind, "id": ref or self.c.id, "action": action, "inputs": inputs or {}}
        status, body = self.api("POST", "/api/action", req)
        return req, body

    def test_a_confirmation_without_the_prepared_id_is_refused(self):
        req, _ = self.prepare()
        status, body = self.api("POST", "/api/action", dict(req, confirm="yes"))
        self.assertFalse(body["done"])
        self.assertIn("no prepared action id", body["error"])
        # an unbound (two-part) id is not a prepared one either
        inst = au.instance_for(self.policy, "commitment.start", self.c.id)
        status, body = self.api("POST", "/api/action", dict(req, confirm="yes",
                                                            action_id=inst.id))
        self.assertIn("no prepared action id", body["error"])
        self.assertEqual(CommitmentBook(self.policy).get(self.c.id).state, S.OPEN)

    def test_stale_desktop_confirmations_are_refused(self):
        req, body = self.prepare()
        aid = body["needs_confirmation"]["action_id"]
        CommitmentBook(self.policy).edit(self.c.id, "moved", due="2027-02-02")
        status, body = self.api("POST", "/api/action", dict(req, confirm="yes", action_id=aid))
        self.assertFalse(body["done"])
        self.assertIn("stale", body["error"])
        self.assertEqual(CommitmentBook(self.policy).get(self.c.id).state, S.OPEN)

    def test_desktop_actions_respect_tiers_and_are_audited(self):
        req, body = self.prepare()
        aid = body["needs_confirmation"]["action_id"]
        au.Permissions(self.policy).set_tier(2, False, confirmed=True)
        status, body = self.api("POST", "/api/action", dict(req, confirm="yes", action_id=aid))
        self.assertIn("tier 2", body["error"])
        au.Permissions(self.policy).set_tier(2, True, confirmed=True)
        status, body = self.api("POST", "/api/action", dict(req, confirm="yes", action_id=aid))
        self.assertTrue(body["done"])
        base = au.split_id(aid)[0]
        events = [e for e in self.store.audit.read_all() if e.details.get("id") == base]
        self.assertIn(EventType.ACTION_COMPLETED, [e.event_type for e in events])
        self.assertEqual(self.store.action_records()[-1]["id"], base)

    def test_a_forged_action_id_cannot_act_on_another_item(self):
        other = self.add("Other thing")
        req, body = self.prepare(ref=other.id)
        aid = body["needs_confirmation"]["action_id"]
        status, body = self.api("POST", "/api/action",
                                {"kind": "commitment", "id": self.c.id, "action": "start",
                                 "inputs": {}, "confirm": "yes", "action_id": aid})
        self.assertFalse(body["done"])
        book = CommitmentBook(self.policy)
        self.assertEqual((book.get(self.c.id).state, book.get(other.id).state),
                         (S.OPEN, S.OPEN))

    def test_views_stay_read_only(self):
        before = self.data_bytes()
        for name in ("today", "commitments", "review", "status"):
            self.api("GET", f"/api/view/{name}")
        self.api("GET", f"/api/detail/commitment/{self.c.id[:8]}")
        self.prepare()
        self.assertEqual(self.data_bytes(), before)


class CliTypedIdTest(ActionCase):
    def run_cli(self, *argv):
        import io
        from contextlib import redirect_stderr
        from kaguya import cli
        out, err = io.StringIO(), io.StringIO()
        with redirect_stderr(err):
            code = cli.main(["--data-dir", str(self.data_dir), *argv], out=out)
        return code, out.getvalue(), err.getvalue()

    def test_action_run_delete_needs_the_typed_id(self):
        from unittest import mock
        inst = au.instance_for(self.policy, "commitment.delete", self.draft.id)
        code, out, _ = self.run_cli("action", "run", inst.id, "--yes")
        self.assertEqual(code, 2)  # --yes is not a typed id
        self.assertEqual(self.reload(self.draft).state, S.OPEN)
        with mock.patch("sys.stdin.isatty", return_value=True), \
                mock.patch("builtins.input", return_value="yes"):
            code, _, _ = self.run_cli("action", "run", inst.id)
        self.assertEqual(self.reload(self.draft).state, S.OPEN)
        with mock.patch("sys.stdin.isatty", return_value=True), \
                mock.patch("builtins.input", return_value=self.draft.id[:8]):
            code, _, _ = self.run_cli("action", "run", inst.id)
        self.assertEqual(code, 0)
        self.assertEqual(self.book.get(self.draft.id, include_deleted=True).state, S.DELETED)

    def test_yes_never_prompts_for_a_typed_id_or_name(self):
        from unittest import mock
        source = self.policy.sources()[0]
        cases = [(au.TYPED_ID, au.instance_for(self.policy, "commitment.delete", self.draft.id)),
                 (au.TYPED_NAME, au.instance_for(self.policy, "source.revoke", source.id))]
        records = {k: v for k, v in self.data_bytes().items()
                   if k not in ("audit.jsonl", "actions.json")}   # the refusal itself is recorded
        for kind, inst in cases:
            self.assertEqual(inst.spec.confirmation, kind)
            for tty in (True, False):          # in a terminal a prompt would wait for ever
                for extra in ((), ("--json",)):
                    with self.subTest(kind=kind, tty=tty, extra=extra), \
                            mock.patch("sys.stdin.isatty", return_value=tty), \
                            mock.patch("builtins.input", side_effect=AssertionError("prompted")) as ask:
                        refused = len(self.events(EventType.ACTION_REFUSED))
                        code, out, err = self.run_cli("action", "run", inst.id, "--yes", *extra)
                        self.assertEqual(code, 2, out + err)
                        ask.assert_not_called()
                        self.assertIn("--yes is not enough", out)
                        self.assertEqual(len(self.events(EventType.ACTION_REFUSED)), refused + 1)
        self.assertEqual({k: v for k, v in self.data_bytes().items() if k in records}, records)

    def test_a_typed_name_action_still_needs_the_exact_name(self):
        from unittest import mock
        source = self.policy.sources()[0]
        inst = au.instance_for(self.policy, "source.revoke", source.id)
        for answer, want in (("yes", 2), ("", 2), (inst.target_label, 0)):
            with mock.patch("sys.stdin.isatty", return_value=True), \
                    mock.patch("builtins.input", return_value=answer) as ask:
                code, out, err = self.run_cli("action", "run", inst.id)
            self.assertEqual((code, ask.call_count), (want, 1), out + err)
            self.assertEqual(source.id in [s.id for s in self.policy.sources()],
                             want == 2)

    def test_item_change_while_the_prompt_is_open_is_refused_as_stale(self):
        from unittest import mock

        def answer(prompt=""):
            if "Type y" in prompt:  # the item changes while the owner reads the prompt
                CommitmentBook(self.policy).edit(self.draft.id, "moved", due="2027-03-01")
                return "y"
            return "start" if "Choose" in prompt else ""

        with mock.patch("sys.stdin.isatty", return_value=True), \
                mock.patch("builtins.input", side_effect=answer):
            code, out, err = self.run_cli("item", self.draft.id)
        self.assertEqual(code, 2)
        self.assertIn("stale", out + err)
        self.assertEqual(self.reload(self.draft).state, S.OPEN)


# --- the real page, in headless Chrome ------------------------------------------------------

import json as _json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import unittest  # noqa: E402

from kaguya_desktop import server as _desktop  # noqa: E402
from tests.test_desktop_interface import CHROME, HTML, BrowserCase  # noqa: E402

ACTION_HARNESS = r"""
(function () {
  const out = { posts: [] };
  const realFetch = window.fetch;
  window.fetch = async (url, init) => {
    const res = await realFetch(url, init);
    if (String(url).includes("/api/action")) {
      const copy = res.clone();
      out.posts.push({ body: JSON.parse(init.body), reply: await copy.json() });
    }
    return res;
  };
  const done = () => { const pre = document.createElement("pre"); pre.id = "harness";
    pre.textContent = JSON.stringify(out); document.body.append(pre); };
  const wait = (find, then, n) => { const v = find(); if (v) then(v);
    else if ((n || 0) < 300) setTimeout(() => wait(find, then, (n || 0) + 1), 20);
    else { out.timeout = true; done(); } };
  const button = (root, text) => [...root.querySelectorAll("button")].find((b) => b.textContent === text);
  wait(() => button(document, "Details"), (details) => {
    details.click();
    wait(() => button(document, "Start"), (start) => {
      start.click();
      wait(() => document.querySelector("form.form"), (form) => {
        form.querySelector("input").value = "from the desktop";
        form.requestSubmit();
        wait(() => button(document, "Confirm"), (confirm) => {
          out.prompt = document.querySelector(".confirm p").textContent;
          out.fieldsLocked = [...form.querySelectorAll("input, select")].every((f) => f.disabled);
          confirm.click();
          wait(() => { const m = form.querySelector(".message"); return m && m.textContent ? m : null; },
            (m) => { out.message = m.textContent; done(); });
        });
      });
    });
  });
})();
"""


class ActionHarnessHandler(_desktop.Handler):
    """Test only: the real page plus a script that confirms one action as the owner would."""

    def _static(self, name):
        if name == "harness.js":
            return self._send(200, ACTION_HARNESS.encode(), "application/javascript; charset=utf-8")
        if name == "index.html":
            page = HTML.replace('<script src="/static/app.js"></script>',
                                '<script src="/static/app.js"></script>'
                                '<script src="/static/harness.js"></script>')
            return self._send(200, page.encode(), "text/html; charset=utf-8")
        return super()._static(name)


@unittest.skipUnless(os.path.exists(CHROME), "Google Chrome is not installed")
class BrowserActionTest(BrowserCase):
    def test_the_page_confirms_through_the_dispatcher_with_the_prepared_id(self):
        c = self.add("Send the agenda")
        self.srv.RequestHandlerClass = ActionHarnessHandler
        dom = self.render("commitments", reduced=True)
        found = re.search(r'<pre id="harness">(.*?)</pre>', dom, re.S)
        self.assertIsNotNone(found, dom[-1500:])
        out = _json.loads(found.group(1).replace("&quot;", '"').replace("&amp;", "&"))
        self.assertNotIn("timeout", out)
        first, second = out["posts"]
        aid = first["reply"]["needs_confirmation"]["action_id"]
        self.assertNotIn("confirm", first["body"])
        self.assertEqual((second["body"]["action_id"], second["body"]["confirm"]), (aid, "yes"))
        self.assertEqual(second["body"]["inputs"], first["body"]["inputs"])
        self.assertTrue(out["fieldsLocked"])
        self.assertIn(c.id[:8], out["prompt"])
        self.assertTrue(second["reply"]["done"], out)
        self.assertEqual(CommitmentBook(self.policy).get(c.id).state, S.IN_PROGRESS)
        self.assertEqual(self.store.action_records()[-1]["id"], au.split_id(aid)[0])
