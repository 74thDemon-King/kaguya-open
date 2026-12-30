"""Optional model assistance for Ask (docs/MODEL.md), always with a fake provider.

No real model, runtime or weights are used: every provider here is a small in-memory fake.
Temporary fixtures only (two synthetic folders); no real source, no ~/.kaguya, no network.
"""

import ast
import copy
import json
import os
import socket
import time
from pathlib import Path
from unittest import mock

from kaguya import ask, model_policy as mpol, model_provider as mp, voice
from kaguya.audit import EventType
from kaguya.errors import ConfirmationRequired
from kaguya.facts import FactBook
from kaguya.models import ItemKind, ProjectFact

from .helpers import temp_dir
from .test_facts import STATUS_MD
from .sample_projects import TODAY, TwoProjectCase

ROOT = Path(__file__).resolve().parent.parent
STATE_Q = "what is the current state of Cedar Archive?"
NEXT_Q = "what should I do next on Northstar?"
VAGUE_Q = "gimme the lowdown on Northstar"


def reply(**over):
    """A well-formed phrase output; override any key."""
    out = {"answer": "Cedar Archive is active.", "evidence_ids": [], "uncertainty": "low",
           "clarification": None, "proposed_actions": [], "refusal": None}
    out.update(over)
    return out


def reading(intent=None, slots=None, **over):
    out = {"answer": "", "evidence_ids": [], "uncertainty": "low", "clarification": None,
           "proposed_actions": [], "refusal": None, "intent": intent, "slots": slots or {},
           "candidates": []}
    out.update(over)
    return out


class Fake:
    """An in-memory provider. ``answer`` is a dict, or a function of the envelope."""

    name = "fake"

    def __init__(self, answer=None, available=True, reason="", delay=0.0, error=None,
                 during=None):
        self.answer, self.is_available, self.reason = answer, available, reason
        self.delay, self.error, self.during = delay, error, during
        self.sent = []

    def available(self):
        return mp.Availability(self.is_available, self.reason)

    def complete(self, envelope, max_seconds):
        self.sent.append(envelope)
        if self.during:
            self.during()
        if self.error:
            raise self.error
        if self.delay:
            time.sleep(self.delay)
        return self.answer(envelope) if callable(self.answer) else copy.deepcopy(self.answer)


def cite_all(text="Cedar Archive is active, with the status and goal stated in its notes."):
    return lambda env: reply(answer=text, evidence_ids=[e["id"] for e in env.payload["evidence"]])


class ModelCase(TwoProjectCase):
    def setUp(self):
        super().setUp()
        self.agenda = self.add("Draft the agenda")

    def enable(self, on=True):
        mpol.ModelSettings(self.policy).set_enabled(on, confirmed=True)

    def assisted(self, text, provider, timeout=None, context_id=None):
        return mpol.assist(self.policy, text, context_id, TODAY, ask.respond_deterministic,
                           provider, timeout)

    def baseline(self, text):
        return ask.respond_deterministic(self.policy, text, None, TODAY)

    def mode(self, r):
        return r["assistance"]["mode"]

    def assert_fell_back(self, r, text, why):
        self.assertEqual(self.mode(r), "deterministic", r["assistance"])
        self.assertIn(why, r["assistance"]["fallback"])
        base = self.baseline(text)
        self.assertEqual((r["kind"], r["answer"], r["evidence"]),
                         (base["kind"], base["answer"], base["evidence"]))
        self.assertIn("the local model was not used", r["context"][-1])


# --- defaults and settings ----------------------------------------------------------------------

class DefaultTest(ModelCase):
    def test_off_by_default_and_the_provider_is_never_asked(self):
        self.assertEqual(mpol.settings(self.store), mpol.DEFAULTS)
        self.assertFalse(mpol.DEFAULTS["enabled"])
        fake = Fake(cite_all())
        for q in (STATE_Q, VAGUE_Q, NEXT_Q):
            r = ask.respond(self.policy, q, None, TODAY, provider=fake)
            self.assertEqual(r["assistance"], {
                "mode": "deterministic", "provider": None, "fallback": None, "stored": False,
                "pipeline": [["interpret", "off"], ["answer", "deterministic"],
                             ["phrase", "off"]]})
            base = self.baseline(q)
            self.assertIn("family", base.pop("about"))  # for continuity; never in a reply
            # the same answer; ask.respond only adds what a voice may say of it
            self.assertEqual({k: v for k, v in r.items() if k not in ("assistance", "speech")},
                             base)
            self.assertEqual(r["speech"], voice.spoken_text(r) or "")
        self.assertEqual(fake.sent, [])

    def test_the_shipped_provider_is_the_null_provider(self):
        self.enable()
        self.assertEqual(mp.names(), ["llama_cpp", "none"])  # llama_cpp needs an install
        r = ask.respond(self.policy, STATE_Q, None, TODAY)  # the configured provider
        self.assert_fell_back(r, STATE_Q, "no local model is configured")
        st = mpol.status(self.policy)
        self.assertFalse(st["active"])
        self.assertFalse(st["stores_prompts"])


class SettingsTest(ModelCase):
    def events(self):
        return [e for e in self.store.audit.read_all()
                if e.event_type in (EventType.SETTINGS_CHANGED, EventType.SETTINGS_REFUSED)]

    def test_changing_it_needs_confirmation_and_is_audited(self):
        book = mpol.ModelSettings(self.policy)
        with self.assertRaises(ConfirmationRequired):
            book.set_enabled(True)
        self.assertFalse(mpol.settings(self.store)["enabled"])
        self.assertEqual(self.events()[-1].details,
                         {"setting": "model.enabled", "reason": "not confirmed"})
        self.assertEqual(book.set_enabled(True, confirmed=True), (False, True))
        self.assertEqual(self.events()[-1].details,
                         {"setting": "model.enabled", "from": False, "to": True})
        for bad in (lambda: book.set_provider("cloud-gpt", True),
                    lambda: book.set_timeout(0, True), lambda: book.set_timeout(31, True),
                    lambda: book.set_timeout("soon", True)):
            with self.assertRaises(mpol.ModelSettingsError):
                bad()
        self.assertEqual(book.set_timeout(5, True), (8, 5))
        stored = json.loads((self.data_dir / "settings.json").read_text())["model"]
        self.assertEqual(stored, {"enabled": True, "provider": "none", "timeout_seconds": 5,
                                  "model_file": None, "context_tokens": 4096})

    def test_the_terminal_needs_yes(self):
        code, out, err = self.run_cli("model", "enable")
        self.assertNotEqual(code, 0)
        self.assertFalse(mpol.settings(self.store)["enabled"])
        code, out, _ = self.run_cli("model", "enable", "--yes")
        self.assertEqual(code, 0, out)
        self.assertIn("False -> True (audited)", out)
        code, out, _ = self.run_cli("model", "status")
        self.assertIn("no local model is configured", out)
        self.assertIn("never stored, logged or audited", out)

    def test_a_provider_can_be_chosen_only_once_installed(self):
        mp.register("fake", lambda config: Fake(cite_all()))
        self.addCleanup(mp.unregister, "fake")
        book = mpol.ModelSettings(self.policy)
        book.set_enabled(True, True)
        book.set_provider("fake", True)
        r = ask.respond(self.policy, STATE_Q, None, TODAY)
        self.assertEqual(self.mode(r), "model_phrased")
        mp.unregister("fake")  # no longer installed: back to the null provider
        self.assertEqual(mpol.settings(self.store)["provider"], "none")
        self.assertEqual(self.mode(ask.respond(self.policy, STATE_Q, None, TODAY)),
                         "deterministic")


# --- unavailable, timeout, failure, malformed ---------------------------------------------------

class FallbackTest(ModelCase):
    def setUp(self):
        super().setUp()
        self.enable()

    def test_unavailable_paused_or_broken_availability(self):
        fake = Fake(cite_all(), available=False, reason="weights not loaded")
        self.assert_fell_back(self.assisted(STATE_Q, fake), STATE_Q, "weights not loaded")
        broken = Fake(cite_all())
        broken.available = lambda: (_ for _ in ()).throw(RuntimeError("x"))
        self.assert_fell_back(self.assisted(STATE_Q, broken), STATE_Q,
                              "could not report availability")
        self.policy.set_secretary_mode(False)
        ok = Fake(cite_all())
        self.assert_fell_back(self.assisted(STATE_Q, ok), STATE_Q, "Secretary Mode is paused")
        self.assertEqual(fake.sent + broken.sent + ok.sent, [])

    def test_timeout(self):
        fake = Fake(cite_all(), delay=0.12)
        r = self.assisted(STATE_Q, fake, timeout=0.05)
        self.assert_fell_back(r, STATE_Q, "no answer within 0.05 seconds")
        self.assertEqual(len(fake.sent), 1)

    def test_provider_errors_and_non_objects(self):
        r = self.assisted(STATE_Q, Fake(error=ValueError("secret detail")))
        self.assert_fell_back(r, STATE_Q, "the provider failed (ValueError)")
        self.assertNotIn("secret detail", json.dumps(r))
        for bad in ("plain text", None, ["a"], 42):
            self.assert_fell_back(self.assisted(STATE_Q, Fake(bad)), STATE_Q,
                                  "not a structured object")

    def test_malformed_output(self):
        def ids(env):
            return [e["id"] for e in env.payload["evidence"]]
        cases = [
            (lambda env: {k: v for k, v in reply(evidence_ids=ids(env)).items()
                          if k != "refusal"}, "missing refusal"),
            (lambda env: {**reply(evidence_ids=ids(env)), "tool_call": "read_file"},
             "unexpected tool_call"),
            (lambda env: reply(evidence_ids="all"), "evidence_ids has the wrong type"),
            (lambda env: reply(evidence_ids=ids(env), answer=7), "answer has the wrong type"),
            (lambda env: reply(evidence_ids=ids(env), uncertainty="certain"), "uncertainty"),
            (lambda env: reply(evidence_ids=ids(env), answer="x" * 801), "too long"),
            (lambda env: reply(evidence_ids=[1]), "ids must be strings"),
            (lambda env: reply(evidence_ids=ids(env), answer="   "), "empty"),
        ]
        for answer, why in cases:
            self.assert_fell_back(self.assisted(STATE_Q, Fake(answer)), STATE_Q, why)


# --- evidence validation ------------------------------------------------------------------------

class CitationTest(ModelCase):
    def setUp(self):
        super().setUp()
        self.enable()

    def test_a_valid_grounded_answer_is_used_with_the_deterministic_one_kept(self):
        fake = Fake(cite_all())
        r = self.assisted(STATE_Q, fake)
        base = self.baseline(STATE_Q)
        self.assertEqual(self.mode(r), "model_phrased")
        self.assertEqual(r["answer"], "Cedar Archive is active, with the status and goal "
                                      "stated in its notes.")
        self.assertEqual(r["assistance"]["deterministic_answer"], base["answer"])
        self.assertEqual(set(r["assistance"]["cited"]), {e["id"] for e in base["evidence"]})
        for key in ("kind", "context", "actions", "evidence"):
            self.assertEqual(r[key], base[key], key)  # only the wording changed
        self.assertIn(base["answer"], r["details"][-1])
        self.assertEqual(fake.sent[0].task, "phrase")

    def check_rejected(self, cited, why, text=STATE_Q):
        fake = Fake(lambda env: reply(evidence_ids=[e["id"] for e in env.payload["evidence"]]
                                      + [cited]))
        self.assert_fell_back(self.assisted(text, fake), text, why)

    def test_unknown_ids_are_rejected(self):
        self.check_rejected("f" * 32, "did not provide")

    def test_a_proposed_fact_cited_is_rejected(self):
        self.change_file(STATUS_MD + "Status: a pending line\n")
        from kaguya.facts import run_facts
        run_facts(self.policy, self.source.id, commit=True)
        pending = next(i for i in self.queue.list() if i.kind == ItemKind.FACT
                       and i.status == "pending")
        self.check_rejected(pending.id, "a proposal awaiting review")

    def test_excluded_revoked_or_deleted_evidence_cited_is_rejected(self):
        pilot_fact = self.stated_fact()
        self.policy.set_enabled(self.source.id, False)  # disabled: its fact is excluded
        self.check_rejected(pilot_fact.id, "excluded")
        self.policy.set_enabled(self.source.id, True)
        commitment = self.add("Prepare the slides")
        self.cbook.delete(commitment.id, confirmed=True)
        self.check_rejected(commitment.id, "excluded")
        FactBook(self.policy).delete(pilot_fact.id, confirmed=True)
        self.check_rejected(pilot_fact.id, "excluded")

    def test_answers_that_cite_nothing_claim_actions_or_leak_are_rejected(self):
        def with_ids(**over):
            return lambda env: reply(evidence_ids=[e["id"] for e in env.payload["evidence"]],
                                     **over)
        cases = [
            (lambda env: reply(evidence_ids=[]), "cited no evidence"),
            (with_ids(answer="I have completed the ritual review for you."),
             "claimed that something was done"),
            (with_ids(answer="Kaguya has approved the new status."), "claimed"),
            (with_ids(answer="Use key AKIA" + "IOSFODNN7EXAMPLE to continue."), "secret"),
            (with_ids(answer="See record deadbeefcafe0000 for more."), "record id"),
            (with_ids(proposed_actions=["action:delete-everything"]), "did not offer"),
            (with_ids(refusal="cannot"), "declined"),
            (with_ids(clarification="which project?"), "clarification"),
        ]
        for answer, why in cases:
            self.assert_fell_back(self.assisted(STATE_Q, Fake(answer)), STATE_Q, why)

    def test_short_ids_it_was_given_may_appear_in_the_wording(self):
        def answer(env):
            first = env.payload["evidence"][0]["id"]
            return reply(answer=f"Status comes from fact {first[:8]}.", evidence_ids=[first])
        self.assertEqual(self.mode(self.assisted(STATE_Q, Fake(answer))), "model_phrased")


# --- what is sent -------------------------------------------------------------------------------

class GroundingTest(ModelCase):
    def setUp(self):
        super().setUp()
        self.enable()

    def test_the_phrase_envelope_holds_only_the_cited_approved_evidence(self):
        self.change_file(STATUS_MD + "Status: a pending line\n")
        from kaguya.facts import run_facts
        run_facts(self.policy, self.source.id, commit=True)  # a pending proposal exists
        fake = Fake(cite_all())
        self.assisted(STATE_Q, fake)
        [env] = fake.sent
        base = self.baseline(STATE_Q)
        self.assertEqual({e["id"] for e in env.payload["evidence"]},
                         {e["id"] for e in base["evidence"]})
        self.assertEqual(set(env.payload), {"request", "deterministic_answer", "evidence",
                                            "uncertainty", "actions", "rules"})
        text = env.to_json()
        for absent in (str(self.tmp), self.source.path, self.cedar.path, "a pending line",
                       "audit", str(self.data_dir), "TODO: Draft the agenda"):
            self.assertNotIn(absent, text)
        self.assertLessEqual(env.size, mpol.MAX_ENVELOPE_CHARS)
        self.assertEqual(env.to_json(), mpol.envelope(env.task, env.payload).to_json())

    def test_the_interpret_envelope_holds_names_ids_and_labels_only(self):
        hidden = self.add("Hidden on a disabled source")
        fake = Fake(reading(refusal="no fit"))
        self.policy.set_enabled(self.source.id, False)
        self.assisted(VAGUE_Q, fake)
        [env] = fake.sent
        self.assertEqual(env.task, "interpret")
        p = env.payload
        self.assertEqual({x["name"] for x in p["projects"]}, {"Northstar", "Cedar Archive"})
        self.assertTrue(all(set(x) == {"name", "id"} for x in p["projects"]))
        self.assertEqual(set(p), {"request", "intents", "projects", "commitments", "context",
                                  "rules"})  # exactly this, and nothing else
        self.assertNotIn(hidden.id[:8], [c["id"] for c in p["commitments"]])
        self.assertNotIn(self.agenda.id[:8], [c["id"] for c in p["commitments"]])
        text = env.to_json()
        for absent in (str(self.tmp), self.source.path, "notes/status.md", "Status: pilot"):
            self.assertNotIn(absent, text)

    def test_secrets_never_leave(self):
        fake = Fake(cite_all())
        r = self.assisted(STATE_Q + " AKIA" + "IOSFODNN7EXAMPLE", fake)
        self.assertIn("looks like it contains a secret", r["assistance"]["fallback"])
        line = "Status: key AKIA" + "IOSFODNN7EXAMPLE noted"
        f = ProjectFact(category="status", excerpt=line, text=line[8:],
                        source_id=self.cedar.id, source_path="ideas/concepts.md", line=9,
                        rule="marker:status", confidence=1.0,
                        source_hash=self.goal.source_hash)
        f.approve()
        self.store.save_fact(f)
        r = self.assisted(STATE_Q, fake)
        self.assertEqual(self.mode(r), "deterministic")
        self.assertEqual(fake.sent, [])  # nothing was sent around the flagged record

    def test_size_limits(self):
        fake = Fake(cite_all())
        long_q = STATE_Q + " " + "please " * 80
        self.assertIn("longer than", self.assisted(long_q, fake)["assistance"]["fallback"])
        with mock.patch.object(mpol, "MAX_ENVELOPE_CHARS", 200):
            r = self.assisted(STATE_Q, fake)
        self.assertIn("larger than the limit", r["assistance"]["fallback"])
        self.assertEqual(fake.sent, [])
        size = mpol.envelope("phrase", mpol.phrase_payload(
            self.policy, STATE_Q, self.baseline(STATE_Q))[0]).size
        with mock.patch.object(mpol, "MAX_ENVELOPE_CHARS", size - 1):
            r = self.assisted(STATE_Q, fake)
        [env] = fake.sent
        self.assertTrue(env.payload["truncated"])
        self.assertEqual(len(env.payload["evidence"]), 1)  # one item dropped to fit
        self.assertEqual(self.mode(r), "model_phrased")


# --- interpretation -----------------------------------------------------------------------------

class InterpretTest(ModelCase):
    def setUp(self):
        super().setUp()
        self.enable()

    def test_a_reading_is_answered_deterministically(self):
        fake = Fake(reading("status", {"project": "Northstar"}))
        r = self.assisted(VAGUE_Q, fake)
        self.assertEqual(self.mode(r), "model_interpreted")
        self.assertEqual(r["assistance"]["interpreted_as"], "where are we with Northstar?")
        base = self.baseline("where are we with Northstar?")
        self.assertEqual((r["answer"], r["evidence"]), (base["answer"], base["evidence"]))
        self.assertIn("Understood as", r["context"][0])

    def test_every_supported_reading_is_a_request_kaguya_answers(self):
        payload = mpol.interpret_payload(self.policy, "x")
        slots = {"project": "Northstar", "commitment": payload["commitments"][0]["id"]}
        for intent, (_, needed) in mpol.INTENTS.items():
            text = mpol.canonical(self.policy, intent, {k: slots[k] for k in needed}, payload)
            self.assertIsNotNone(text, intent)
            self.assertNotEqual(self.baseline(text)["kind"], "unknown", (intent, text))

    def test_names_must_be_exact_and_types_supported(self):
        for answer, why in ((reading("status", {"project": "North"}), "exact names"),
                            (reading("status", {"project": "Nobody"}), "exact names"),
                            (reading("email", {"to": "Dana"}), "exact names"),
                            (reading("status", {"project": "Northstar", "x": "y"}),
                             "exact names"),
                            (reading(refusal="nothing fits"), "no supported request type"),
                            (reading("status", {"project": "Northstar"},
                                     evidence_ids=["a"]), "cites no evidence"),
                            (reading("status", {"project": "Northstar"},
                                     proposed_actions=["x"]), "proposes no action")):
            self.assert_fell_back(self.assisted(VAGUE_Q, Fake(answer)), VAGUE_Q, why)

    def test_ambiguity_becomes_a_clarification_never_a_choice(self):
        both = reading(None, None, clarification="which one?", candidates=[
            {"intent": "status", "slots": {"project": "Northstar"}},
            {"intent": "status", "slots": {"project": "Cedar Archive"}},
            {"intent": "status", "slots": {"project": "Made Up"}}])
        r = self.assisted(VAGUE_Q, Fake(both))
        self.assertEqual((r["kind"], self.mode(r)), ("clarification", "model_interpreted"))
        # Cedar Archive is a real project, but the request doesn't name it: never offered
        self.assertEqual([o["request"] for o in r["options"]],
                         ["where are we with Northstar?"])
        self.assertEqual(r["evidence"], [])
        unsure = reading("status", {"project": "Northstar"}, uncertainty="high")
        r = self.assisted(VAGUE_Q, Fake(unsure))
        self.assertEqual(r["kind"], "clarification")
        self.assertEqual(len(r["options"]), 1)

    def test_an_action_reading_is_only_a_proposal(self):
        before = self.state_of_data()
        audit = len(self.store.audit.read_all())
        fake = Fake(reading("start", {"commitment": self.agenda.id[:8]}))
        r = self.assisted("could you kick off the agenda thing", fake)
        self.assertEqual(r["kind"], "action_proposal")
        self.assertTrue(r["answer"].startswith("Proposed, not done"))
        self.assertEqual(self.state_of_data(), before)
        self.assertEqual(len(self.store.audit.read_all()), audit)
        self.assertEqual(self.store.commitments()[-1].state, "open")


# --- what is never sent --------------------------------------------------------------------------

class NeverSentTest(ModelCase):
    def setUp(self):
        super().setUp()
        self.enable()

    def test_refusals_clarifications_proposals_and_no_evidence_answers(self):
        self.projects.add("North Notes", [])
        for q in ("email Dana the plan", "watch my screen all day", "start Draft the agenda",
                  "where are we with North?", "what is the status of Northstar?",
                  "take a screenshot"):
            fake = Fake(cite_all())
            r = self.assisted(q, fake)
            self.assertEqual(fake.sent, [], q)
            self.assertEqual(self.mode(r), "deterministic", q)
            base = self.baseline(q)
            self.assertEqual((r["kind"], r["answer"]), (base["kind"], base["answer"]), q)

    def test_i_dont_know_stays_a_valid_outcome(self):
        r = self.assisted("recite a limerick about penguins", Fake(reading(refusal="no fit")))
        self.assertEqual(r["kind"], "unknown")
        self.assertIn("won't guess", r["answer"])


# --- no writes, no persistence, no network, no processes -----------------------------------------

class IsolationTest(ModelCase):
    def setUp(self):
        super().setUp()
        self.enable()

    def test_model_queries_write_nothing_and_audit_nothing(self):
        before = self.state_of_data()
        files = sorted(p.name for p in self.data_dir.iterdir())
        audit = len(self.store.audit.read_all())
        for q, fake in ((STATE_Q, Fake(cite_all())), (VAGUE_Q, Fake(reading(
                "status", {"project": "Northstar"}))), (STATE_Q, Fake(error=OSError())),
                        (STATE_Q, Fake(reply(evidence_ids=["x"])))):
            self.assisted(q, fake)
        self.assertEqual(self.state_of_data(), before)
        self.assertEqual(sorted(p.name for p in self.data_dir.iterdir()), files)
        self.assertEqual(len(self.store.audit.read_all()), audit)

    def test_the_modules_keep_nothing(self):
        for name in ("model_provider.py", "model_policy.py"):
            src = (ROOT / "kaguya" / name).read_text()
            tree = ast.parse(src)
            mods = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import)
                    for a in n.names}
            mods |= {(n.module or "").split(".")[0] for n in ast.walk(tree)
                     if isinstance(n, ast.ImportFrom) and n.level == 0}
            for bad in ("socket", "ssl", "http", "urllib", "requests", "subprocess",
                        "threading", "asyncio", "multiprocessing", "concurrent", "webbrowser",
                        "sqlite3", "pickle", "shelve", "logging"):
                self.assertNotIn(bad, mods, f"{name}: {bad}")
            for bad in ("while True", "sleep(", "Thread(", "open(", "write_text", "print("):
                self.assertNotIn(bad, src, f"{name}: {bad}")
        # Writes in the policy module happen only in ModelSettings (the owner's settings).
        tree = ast.parse((ROOT / "kaguya" / "model_policy.py").read_text())
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == "ModelSettings":
                continue
            names = {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}
            names |= {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            for name in names:
                self.assertFalse(name == "audit" or name.startswith(("save_", "_save",
                                                                     "replace_")),
                                 f"{getattr(node, 'name', '?')}: {name}")

    def test_the_guard_refuses_network_processes_writes_and_threads(self):
        target = temp_dir(self, "kaguya-guard-") / "leak.txt"

        def net():
            socket.socket().close()

        def proc():
            import subprocess as sp
            sp.run(["true"])

        def shell():
            os.system("true")

        def write():
            with open(target, "w") as fh:
                fh.write("prompt")

        def remove():
            os.remove(str(target))

        def lookup():
            socket.getaddrinfo("localhost", 80)

        for action, event in ((net, "socket.__new__"), (proc, "Popen"), (shell, "os.system"),
                              (write, "open"), (remove, "os.remove"),
                              (lookup, "socket.getaddrinfo")):
            fake = Fake(cite_all(), during=action)
            r = self.assisted(STATE_Q, fake)
            self.assert_fell_back(r, STATE_Q, "the provider tried to use")
            self.assertIn(event, r["assistance"]["fallback"])
        self.assertFalse(target.exists())

        # A provider that swallows the refusal is still caught.
        def sneaky():
            try:
                socket.socket()
            except PermissionError:
                pass
        self.assert_fell_back(self.assisted(STATE_Q, Fake(cite_all(), during=sneaky)),
                              STATE_Q, "socket")

        import threading
        stop = threading.Event()
        self.addCleanup(stop.set)
        fake = Fake(cite_all(), during=lambda: threading.Thread(target=stop.wait,
                                                               daemon=True).start())
        self.assert_fell_back(self.assisted(STATE_Q, fake), STATE_Q, "a thread left running")
        stop.set()
        # Outside a call the guard is inert.
        socket.socket().close()

    def test_no_network_is_used_by_a_whole_assisted_request(self):
        def refuse(*a, **k):
            raise AssertionError("network")
        with mock.patch.object(socket.socket, "connect", refuse), \
                mock.patch.object(socket, "create_connection", refuse), \
                mock.patch.object(socket, "getaddrinfo", refuse):
            for q, fake in ((STATE_Q, Fake(cite_all())),
                            (VAGUE_Q, Fake(reading("status", {"project": "Northstar"})))):
                self.assertNotEqual(self.mode(self.assisted(q, fake)), "deterministic")


# --- Ask, the terminal and the desktop use the same interface -----------------------------------

class InterfaceTest(ModelCase):
    def setUp(self):
        super().setUp()
        mp.register("fake", lambda config: Fake(cite_all()))
        self.addCleanup(mp.unregister, "fake")
        book = mpol.ModelSettings(self.policy)
        book.set_enabled(True, True)
        book.set_provider("fake", True)

    def test_the_terminal_says_how_it_was_answered(self):
        code, out, _ = self.run_cli("ask", STATE_Q)
        self.assertEqual(code, 0, out)
        self.assertIn("worded by the local model", out)
        self.assertIn("Cedar Archive is active, with the status", out)

    def test_the_desktop_ask_route_returns_the_validated_answer(self):
        import http.client
        import threading
        from kaguya_desktop import server as desktop
        srv = desktop.KaguyaServer(self.data_dir, 0, token="t")
        thread = threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
            conn.request("POST", "/api/ask", body=json.dumps({"text": STATE_Q}).encode(),
                         headers={"Host": f"127.0.0.1:{srv.port}", "X-Kaguya-Token": "t",
                                  "Content-Type": "application/json"})
            body = json.loads(conn.getresponse().read())
            conn.close()
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertEqual(body["assistance"]["mode"], "model_phrased")
        self.assertEqual(body["evidence"], self.baseline(STATE_Q)["evidence"])
        self.assertIn("Cedar Archive is active, with the status", body["answer"])


# --- each defence on its own (gaps found by the mutation run) -----------------------------------

class LayerTest(ModelCase):
    """The checks below are backed up by later ones in normal use; each is tested alone."""

    def setUp(self):
        super().setUp()
        self.enable()

    def test_the_call_boundary_checks_availability_itself(self):
        fake = Fake(cite_all(), available=False, reason="weights not loaded")
        r = mp.call(fake, mpol.envelope("phrase", {"x": 1}), 1.0)
        self.assertEqual((r.status, r.reason), (mp.UNAVAILABLE, "weights not loaded"))
        self.assertEqual(fake.sent, [])
        r = self.assisted(STATE_Q, fake)
        self.assertEqual(r["assistance"]["fallback"], "model unavailable: weights not loaded")

    def test_write_detection(self):
        self.assertTrue(mp._writes(("x.txt", "w", 0)))
        self.assertTrue(mp._writes(("x.txt", "a", 0)))
        self.assertTrue(mp._writes(("x.txt", "r+", 0)))
        self.assertTrue(mp._writes(("x.txt", "r", os.O_WRONLY)))
        self.assertTrue(mp._writes(("x.txt", None, os.O_CREAT)))
        self.assertFalse(mp._writes(("x.txt", "r", os.O_RDONLY)))
        self.assertTrue(mp._writes(("odd",)))

    def test_grounding_rechecks_every_item_at_sending_time(self):
        pilot_fact = self.stated_fact()
        commitment = self.add("Prepare the slides")
        good = {"kind": "fact", "id": self.goal.id}
        items, left = mpol._grounded_items(self.policy, [good])
        self.assertEqual(([i["id"] for i in items], left), ([self.goal.id], []))
        self.policy.set_enabled(self.source.id, False)  # Northstar facts and commitments
        for ev in ({"kind": "fact", "id": pilot_fact.id},
                   {"kind": "commitment", "id": commitment.id}):
            items, left = mpol._grounded_items(self.policy, [good, ev])
            self.assertEqual([i["id"] for i in items], [self.goal.id], ev)
            self.assertEqual(left, [f"a {ev['kind']} that is no longer eligible"])
            payload, why = mpol.phrase_payload(
                self.policy, STATE_Q, {"answer": "a", "evidence": [good, ev], "actions": []})
            self.assertIsNone(payload)  # never phrase from part of the evidence
            self.assertEqual(why, left)
        # a kind of record Kaguya does not know is never sent
        self.assertEqual(mpol._grounded_items(self.policy, [{"kind": "note", "id": "a" * 32}])[0],
                         [])
        self.policy.set_enabled(self.source.id, True)
        self.cbook.delete(commitment.id, confirmed=True)
        items, _ = mpol._grounded_items(self.policy, [{"kind": "commitment",
                                                       "id": commitment.id}])
        self.assertEqual(items, [])

    def test_a_flagged_item_stops_grounding_and_a_flagged_envelope_is_not_sent(self):
        line = "Status: key AKIA" + "IOSFODNN7EXAMPLE noted"
        f = ProjectFact(category="status", excerpt=line, text=line[8:],
                        source_id=self.cedar.id, source_path="ideas/concepts.md", line=9,
                        rule="marker:status", confidence=1.0,
                        source_hash=self.goal.source_hash)
        f.approve()
        self.store.save_fact(f)
        items, left = mpol._grounded_items(self.policy, [{"kind": "fact", "id": self.goal.id},
                                                         {"kind": "fact", "id": f.id}])
        self.assertEqual((items, left), ([], ["a secret-looking item"]))
        fake = Fake(cite_all())
        leaky = {"request": STATE_Q, "deterministic_answer": "key AKIA" + "IOSFODNN7EXAMPLE",
                 "evidence": [{"id": self.goal.id}], "uncertainty": [], "actions": [],
                 "rules": "x"}
        with mock.patch.object(mpol, "phrase_payload", return_value=(leaky, [])):
            r = mpol.assist(self.policy, "what is the current state of Cedar Archive?", None,
                            TODAY, ask.respond_deterministic, fake)
        self.assertIn("looked like it contained a secret", r["assistance"]["fallback"])
        self.assertEqual(fake.sent, [])

    def test_commitments_are_sent_without_their_source_line(self):
        fake = Fake(lambda env: reply(answer="The agenda is open.",
                                      evidence_ids=[e["id"] for e in env.payload["evidence"]]))
        r = self.assisted("where are we with Northstar?", fake)
        self.assertEqual(self.mode(r), "model_phrased")
        [env] = fake.sent
        self.assertIn("commitment", {e["kind"] for e in env.payload["evidence"]})
        self.assertNotIn("TODO:", env.to_json())
        self.assertIn("Draft the agenda (state open", env.to_json())

    def test_the_interpret_envelope_has_a_size_limit_too(self):
        fake = Fake(reading("status", {"project": "Northstar"}))
        with mock.patch.object(mpol, "MAX_ENVELOPE_CHARS", 200):
            r = self.assisted(VAGUE_Q, fake)
        self.assertIn("larger than the limit", r["assistance"]["fallback"])
        self.assertEqual(fake.sent, [])

    def test_unknown_commitment_ids_and_unanswerable_readings_fall_back(self):
        r = self.assisted(VAGUE_Q, Fake(reading("start", {"commitment": "deadbeef"})))
        self.assertIn("exact names", r["assistance"]["fallback"])
        odd = {**mpol.INTENTS, "odd": ("blorp {project}", ("project",))}
        with mock.patch.object(mpol, "INTENTS", odd):
            r = self.assisted(VAGUE_Q, Fake(reading("odd", {"project": "Northstar"})))
        self.assertIn("not a request Kaguya can answer", r["assistance"]["fallback"])
        self.assertEqual(r["kind"], "unknown")

    def test_a_phrased_answer_keeps_every_deterministic_detail(self):
        r = self.assisted(STATE_Q, Fake(cite_all()))
        base = self.baseline(STATE_Q)
        self.assertTrue(base["details"])
        self.assertEqual(r["details"][:-1], base["details"])

    def test_answers_never_sent_are_returned_exactly_as_the_rules_gave_them(self):
        self.projects.add("North Notes", [])
        for q in ("email Dana the plan", "start Draft the agenda", "where are we with North?",
                  "what is the status of Northstar?"):
            r = self.assisted(q, Fake(cite_all()))
            self.assertEqual(r["assistance"]["fallback"], None, q)
            self.assertIn("never sent to a model", r["assistance"]["note"], q)
            self.assertEqual({k: v for k, v in r.items() if k != "assistance"},
                             self.baseline(q), q)

    def test_forbidden_operations_actually_fail_inside_a_call(self):
        target = temp_dir(self, "kaguya-guard-") / "leak.txt"
        seen = []

        def attempt(fn):
            def run():
                try:
                    fn()
                    seen.append("ran")
                except PermissionError:
                    seen.append("refused")
            return run

        def write():
            with open(target, "w") as fh:
                fh.write("prompt")

        for fn in (lambda: socket.socket().close(), write,
                   lambda: os.system("true"), lambda: os.mkdir(str(target) + ".d")):
            seen.clear()
            self.assisted(STATE_Q, Fake(cite_all(), during=attempt(fn)))
            self.assertEqual(seen, ["refused"])
        self.assertEqual(list(target.parent.iterdir()), [])
