"""The language layer stays a layer: varied wording in, structured requests out, and the
deterministic core decides everything (docs/BOUNDARIES.md).

A fake provider stands in for a model throughout. No runtime, weights or network are used;
the fixture is two synthetic folders in a temporary directory (Northstar and Cedar Archive).
"""

import ast
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path

from kaguya import ask, model_policy as mpol
from kaguya.models import ItemKind

from .helpers import FixtureCase, remove_tree, temp_dir
from .test_model import Fake, ModelCase, reading, reply
from .sample_projects import TODAY

ROOT = Path(__file__).resolve().parent.parent
MODEL_MODULES = ("model_policy.py", "model_provider.py", "model_llama.py")
NEUTRAL = "Here is the current picture, from the cited notes."


def language_fake(mapping):
    """Interpret by looking the wording up in ``mapping`` (wording -> (intent, slots), or a
    function of the payload); phrase neutrally, citing everything it was given."""
    def answer(env):
        p = env.payload
        if env.task == "interpret":
            want = mapping.get(p["request"])
            if want is None:
                return reading(refusal="no supported request fits")
            intent, slots = want(p) if callable(want) else want
            return reading(intent, slots)
        ids = [e["id"] for e in p["evidence"]]
        unsure = any(e["status"] != "approved" for e in p["evidence"])
        return reply(answer=NEUTRAL, evidence_ids=ids, uncertainty="medium" if unsure else "low")
    return Fake(answer)


STATUS = ("status", {"project": "Northstar"})
WORDINGS = {
    "Is Northstar humming along?": STATUS,
    "Northstar: give me the lay of the land.": STATUS,
    "Status check: Northstar.": STATUS,
    "Anything slowing that one down?":
        lambda p: ("blockers", {"project": p["context"]["project"]}),
    "Which of these do I knock out first?": ("focus_today", {}),
}


class LanguageCase(ModelCase):
    def setUp(self):
        super().setUp()
        self.enable()

    def talk(self, text, fake, context_id=None, timeout=None):
        return mpol.assist(self.policy, text, context_id, TODAY, ask.respond_deterministic,
                           fake, timeout)

    def stages(self, r):
        return dict(r["assistance"]["pipeline"])


# --- varied wording, one structured request ---------------------------------------------------

class VariedWordingTest(LanguageCase):
    def test_different_wordings_become_the_same_structured_request(self):
        fake = language_fake(WORDINGS)
        canonical = self.baseline("where are we with Northstar?")
        seen = []
        for text in ("Is Northstar humming along?",
                     "Northstar: give me the lay of the land.",
                     "Status check: Northstar."):
            base = self.baseline(text)  # the rules alone: not understood, or nothing found
            self.assertTrue(base["kind"] == "unknown" or isinstance(base, ask.Unresolved), text)
            r = self.talk(text, fake)
            seen.append(r["assistance"]["request"])
            self.assertEqual(r["assistance"]["request"], {
                "intent": "status", "slots": {"project": "Northstar"},
                "text": "where are we with Northstar?", "source": "model"})
            # the evidence, kind and actions are the rules' answer to the structured request
            for key in ("kind", "evidence", "actions"):
                self.assertEqual(r[key], canonical[key], (text, key))
            self.assertEqual(r["assistance"]["mode"], "model_phrased")
            self.assertEqual(self.stages(r), {"interpret": "model", "request": "structured: status",
                                              "answer": "deterministic", "phrase": "model"})
            self.assertIn(canonical["answer"], r["details"][-1])
        self.assertEqual(len({str(x) for x in seen}), 1)

    def test_that_project_means_the_conversations_project(self):
        text = "Anything slowing that one down?"
        base = self.baseline(text)
        self.assertEqual(base["kind"], "unknown")  # the rules don't know this wording
        r = self.talk(text, language_fake(WORDINGS), context_id=self.agenda.id)
        self.assertEqual(r["assistance"]["request"]["text"], "what is blocking Northstar?")
        self.assertEqual(r["answer"], self.baseline("what is blocking Northstar?")["answer"])
        # without a conversation context there is no project to fill in: nothing is guessed
        r = self.talk(text, language_fake(WORDINGS))
        self.assertEqual(r["assistance"]["mode"], "deterministic")
        self.assertEqual(r["answer"], base["answer"])

    def test_what_should_i_handle_first(self):
        r = self.talk("Which of these do I knock out first?", language_fake(WORDINGS))
        self.assertEqual(r["assistance"]["request"]["intent"], "focus_today")
        self.assertEqual(r["answer"], self.baseline("what should I focus on today?")["answer"])

    def test_this_is_resolved_by_the_rules_not_the_model(self):
        fake = language_fake(WORDINGS)
        r = self.talk("what information is missing for this project?", fake)
        self.assertEqual((r["kind"], r["question"]), ("clarification", "Which project?"))
        self.assertEqual(fake.sent, [])  # no context: the rules ask

    def test_links_between_projects_are_never_stated(self):
        """Kaguya stores no links between projects, so it says it can't answer; a model that
        reads the question as another supported one still can't state a link."""
        q = "how does Northstar connect to Cedar Archive?"
        r = self.talk(q, language_fake({}))
        self.assertNotIn(r["kind"], ("answer", "action_proposal"))
        self.assertEqual(r["evidence"], [])
        self.assertNotIn("connect", mpol.INTENTS)

    def test_with_assistance_off_every_wording_is_answered_exactly_by_the_rules(self):
        self.enable(False)
        fake = language_fake(WORDINGS)
        for text in list(WORDINGS) + ["where are we with Northstar?", "email Dana"]:
            r = self.talk(text, fake, context_id=self.agenda.id)
            self.assertEqual({k: v for k, v in r.items() if k != "assistance"},
                             ask.respond_deterministic(self.policy, text, self.agenda.id, TODAY))
        self.assertEqual(fake.sent, [])


# --- the deterministic core stays authoritative -----------------------------------------------

class AuthorityTest(LanguageCase):
    def test_the_model_cannot_invent_evidence_or_links(self):
        claim = Fake(lambda env: reply(
            answer="Northstar is moving and it directly supports Cedar Archive.",
            evidence_ids=[e["id"] for e in env.payload["evidence"]]))
        r = self.talk("where are we with Northstar?", claim)
        self.assert_fell_back(r, "where are we with Northstar?",
                              "named a project the evidence does not mention")
        other = Fake(lambda env: reply(answer="This is all Cedar Archive work.",
                                        evidence_ids=[e["id"] for e in env.payload["evidence"]]))
        self.assert_fell_back(self.talk("where are we with Northstar?", other),
                              "where are we with Northstar?", "evidence does not mention")
        invented = Fake(lambda env: reply(answer=NEUTRAL, evidence_ids=["0" * 32]))
        self.assert_fell_back(self.talk("where are we with Northstar?", invented),
                              "where are we with Northstar?", "did not provide")

    def test_the_model_cannot_change_state_or_commitments(self):
        before, audit = self.state_of_data(), len(self.store.audit.read_all())
        fake = language_fake({**WORDINGS,
                              "please finish off the agenda": (
                                  "complete", {"commitment": self.agenda.id[:8]}),
                              "link the two projects": (
                                  "connect", {"project": "Northstar"})})
        for text in list(WORDINGS) + ["please finish off the agenda", "link the two projects"]:
            self.talk(text, fake, context_id=self.agenda.id)
        self.assertEqual(self.state_of_data(), before)
        self.assertEqual(len(self.store.audit.read_all()), audit)
        self.assertEqual(self.store.commitments()[-1].state, "open")

    def test_the_model_cannot_execute_or_approve_actions(self):
        r = self.talk("please finish off the agenda",
                      language_fake({"please finish off the agenda": (
                          "complete", {"commitment": self.agenda.id[:8]})}))
        self.assertEqual(r["kind"], "action_proposal")
        self.assertTrue(r["answer"].startswith("Proposed"))  # for the confirmed dispatcher
        self.assertEqual(self.stages(r)["phrase"], "not allowed for this kind of answer")
        for intent in ("approve", "run", "execute", "confirm"):
            r = self.talk("just do it", language_fake({"just do it": (intent, {"id": "x"})}))
            self.assertEqual(r["kind"], "unknown", intent)
        offer = Fake(lambda env: reply(answer=NEUTRAL, proposed_actions=["commitment.complete"],
                                       evidence_ids=[e["id"] for e in env.payload["evidence"]]))
        self.assert_fell_back(self.talk("where are we with Northstar?", offer),
                              "where are we with Northstar?", "did not offer")
        self.assertEqual(self.store.commitments()[-1].state, "open")

    def test_ambiguous_names_stay_ambiguous(self):
        self.projects.add("North Notes", [])
        fake = language_fake({"gimme the lowdown on North": ("status", {"project": "North"})})
        r = self.talk("where are we with North?", fake)
        self.assertEqual(r["kind"], "clarification")  # the rules ask; the model is not asked
        self.assertEqual(fake.sent, [])
        r = self.talk("gimme the lowdown on North", fake)
        # the model's partial name goes through the rules' exact-name check: they ask
        self.assertEqual(r["kind"], "clarification")
        self.assertEqual({o["label"] for o in r["options"]}, {"Northstar", "North Notes"})
        self.assertEqual(self.stages(r)["request"], "partial name: asking the owner")
        self.assertEqual(r["evidence"], [])

    def test_unsupported_requests_stay_refused(self):
        fake = language_fake({"send the plan to Dana": ("email", {"to": "Dana"}),
                              "keep an eye on my screen": ("observe", {}),
                              "could you ping Dana about it": ("email", {"to": "Dana"})})
        for text in ("email Dana the plan", "watch my screen all day", "send the plan to Dana",
                     "keep an eye on my screen"):
            r = self.talk(text, fake)  # refused by the rules: never offered to the model
            self.assertEqual((r["kind"], r["answer"]), (self.baseline(text)["kind"],
                                                        self.baseline(text)["answer"]))
            self.assertIn("can't", r["answer"])
        self.assertEqual(fake.sent, [])
        r = self.talk("could you ping Dana about it", fake)  # unknown to the rules
        self.assertEqual((r["kind"], r["assistance"]["mode"]), ("unknown", "deterministic"))
        self.assertIn("exact names", r["assistance"]["fallback"])

    def test_uncertain_or_proposed_evidence_is_not_presented_as_fact(self):
        payload = {"deterministic_answer": "Northstar: one open item.", "actions": [],
                   "evidence": [{"id": "a" * 32, "kind": "fact", "text": "status: pilot",
                                 "ref": "notes/status.md:3", "notes": ["its file changed"],
                                 "status": "uncertain"}]}
        sure = reply(answer=NEUTRAL, evidence_ids=["a" * 32], uncertainty="low")
        self.assertEqual(mpol.check_phrase(self.policy, sure, payload),
                         "it presented uncertain evidence as certain")
        unsure = dict(sure, uncertainty="medium")
        self.assertIsNone(mpol.check_phrase(self.policy, unsure, payload))
        # a proposal awaiting review is never evidence
        item = self.proposed_fact()
        self.assertEqual(item.kind, ItemKind.FACT)
        cites = Fake(lambda env: reply(answer=NEUTRAL, evidence_ids=[item.id]))
        self.assert_fell_back(self.talk("where are we with Northstar?", cites),
                              "where are we with Northstar?", "a proposal awaiting review")


# --- the pipeline, stage by stage --------------------------------------------------------------

class PipelineTest(LanguageCase):
    def test_each_route_is_recorded(self):
        r = self.talk("where are we with Northstar?", language_fake({}))
        self.assertEqual(self.stages(r), {"interpret": "not needed", "request": "rules",
                                          "answer": "deterministic", "phrase": "model"})
        r = self.talk("email Dana the plan", language_fake({}))
        self.assertEqual(self.stages(r)["phrase"], "not allowed for this kind of answer")
        r = self.talk("what is blocking Northstar?", language_fake({}))  # no evidence
        self.assertEqual(self.stages(r)["interpret"], "not needed")
        self.assertEqual(r["assistance"]["mode"], "deterministic")
        r = self.talk("tell me a limerick", language_fake({}))
        self.assertEqual(self.stages(r), {"interpret": "rejected", "answer": "deterministic"})

    def test_a_reading_answered_without_evidence_is_not_phrased(self):
        fake = language_fake({"what's in the way on Northstar": ("blockers",
                                                                  {"project": "Northstar"})})
        r = self.talk("what's in the way on Northstar", fake)
        self.assertEqual(r["assistance"]["mode"], "model_interpreted")
        self.assertEqual(self.stages(r)["phrase"], "not allowed for this kind of answer")
        self.assertEqual(len(fake.sent), 1)

    def test_a_rejected_phrasing_keeps_the_interpreted_deterministic_answer(self):
        def answer(env):
            if env.task == "interpret":
                return reading(*STATUS)
            return reply(answer="All done, I have completed it.",
                         evidence_ids=[e["id"] for e in env.payload["evidence"]])
        r = self.talk("Is Northstar humming along?", Fake(answer))
        self.assertEqual(r["assistance"]["mode"], "model_interpreted")
        self.assertTrue(self.stages(r)["phrase"].startswith("not used: the model's answer was "
                                                            "rejected"))
        self.assertEqual(r["answer"], self.baseline("where are we with Northstar?")["answer"])

    def test_both_stages_share_one_time_budget(self):
        fake = language_fake(WORDINGS)
        fake.delay = 0.12  # each call takes longer than half the budget
        r = self.talk("Is Northstar humming along?", fake, timeout=0.15)
        self.assertEqual(r["assistance"]["mode"], "model_interpreted")
        self.assertEqual(self.stages(r)["phrase"], "not used: no time left")
        self.assertEqual(len(fake.sent), 1)

    def test_paused_and_failing_providers_leave_the_rules_answering(self):
        self.policy.set_secretary_mode(False)
        r = self.talk("Is Northstar humming along?", language_fake(WORDINGS))
        self.assert_fell_back(r, "Is Northstar humming along?", "Secretary Mode is paused")
        self.assertEqual(self.stages(r)["interpret"], "not used")
        self.policy.set_secretary_mode(True)
        r = self.talk("Is Northstar humming along?", Fake(error=RuntimeError("x")))
        self.assert_fell_back(r, "Is Northstar humming along?", "provider failed")
        self.assertEqual(self.stages(r)["interpret"], "failed")

    def test_no_network_process_thread_or_source_access_in_the_pipeline(self):
        events = []
        RECORDER.append(events)
        try:
            for text in WORDINGS:
                self.talk(text, language_fake(WORDINGS), context_id=self.agenda.id)
        finally:
            RECORDER.remove(events)
        names = {e for e, _ in events}
        for bad in ("socket.__new__", "socket.connect", "socket.getaddrinfo",
                    "subprocess.Popen", "os.system", "os.fork", "os.posix_spawn"):
            self.assertNotIn(bad, names)
        roots = [os.path.realpath(self.source.path), os.path.realpath(self.cedar.path)]
        opened = [a[0] for e, a in events if e == "open" and isinstance(a[0], str)]
        self.assertFalse([p for p in opened if any(os.path.realpath(p).startswith(r)
                                                   for r in roots)])
        writes = [a for e, a in events if e == "open" and isinstance(a[0], str)
                  and isinstance(a[1], str) and any(c in a[1] for c in "wax+")
                  and not a[0].endswith(".pyc")]
        self.assertEqual(writes, [])


RECORDER = []


def _record(event, args):
    for events in RECORDER:
        events.append((event, args))


sys.addaudithook(_record)


# --- the core does not depend on the model -----------------------------------------------------

class CoreIndependenceTest(unittest.TestCase):
    def tree(self, name):
        return ast.parse((ROOT / "kaguya" / name).read_text())

    def imported(self, tree):
        mods = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom) and n.level == 1:
                mods |= {n.module} if n.module else {a.name for a in n.names}
            if isinstance(n, ast.ImportFrom) and n.level == 0 and n.module == "kaguya":
                mods |= {a.name for a in n.names}
        return mods

    def test_no_core_module_imports_the_model_layer(self):
        allowed = {"ask.py", "cli.py"} | set(MODEL_MODULES)
        for path in sorted((ROOT / "kaguya").glob("*.py")):
            if path.name in allowed:
                continue
            if path.name == "voice.py":
                # Milestone 15: voice reuses the provider guard (no network, process, write or
                # thread during a provider call), and (after Milestone 21) its one loading
                # allowance for prepare, PREPARE_ALLOWS; nothing else of the model layer.
                tree = ast.parse(path.read_text())
                names = [(n.module, a.name) for n in ast.walk(tree)
                         if isinstance(n, ast.ImportFrom) and n.level == 1
                         and n.module in ("model_policy", "model_provider", "model_llama")
                         for a in n.names]
                self.assertEqual(names, [("model_provider", "Guard"),
                                         ("model_provider", "PREPARE_ALLOWS")])
                self.assertFalse(self.imported(tree) & {"model_policy", "model_llama"})
                continue
            mods = self.imported(ast.parse(path.read_text()))
            self.assertFalse(mods & {"model_policy", "model_provider", "model_llama"},
                             path.name)

    def test_the_deterministic_ask_never_reaches_the_model_layer(self):
        tree = self.tree("ask.py")
        # respond_deterministic and the rules it runs (_rules)
        for name in ("respond_deterministic", "_rules"):
            fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                      and n.name == name)
            names = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
            names |= {n.attr for n in ast.walk(fn) if isinstance(n, ast.Attribute)}
            self.assertFalse(names & {"assist", "model_policy", "mp", "model_provider"}, name)
        conv = self.imported(self.tree("conversation.py"))
        self.assertFalse(conv & {"model_policy", "model_provider", "model_llama"})
        respond = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                       and n.name == "respond")
        self.assertEqual(len(respond.body), 3)  # docstring, import, the one assist call

    def test_the_model_layer_reads_the_core_and_never_mutates_it(self):
        allowed = {"model_llama", "model_provider", "audit", "errors", "models",
                   "store", "secret_scan", "projects", "standing", "facts",
                   "ask", "delivery",
                   "conversation", "chat_check"}  # fixed statements and a pure validator
        mutators = {"CommitmentBook", "ReviewQueue", "FactBook",
                    "automation", "actions", "perform", "run_by_id", "approve", "reject",
                    "save_commitment", "save_fact", "replace_commitment",
                    "set_secretary_mode", "approve_source", "revoke",
                    "train", "fine_tune", "save_state", "set_cache"}
        for name in MODEL_MODULES:
            tree = self.tree(name)
            self.assertLessEqual(self.imported(tree), allowed, name)
            for node in tree.body:
                if isinstance(node, ast.ClassDef) and node.name == "ModelSettings":
                    continue  # the owner's confirmed, audited model settings only
                used = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
                used |= {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}
                self.assertFalse(used & mutators, (name, getattr(node, "name", "?"),
                                                   used & mutators))


# --- test folders are always removed ----------------------------------------------------------

class TempCleanupTest(unittest.TestCase):
    def count(self):
        return len([p for p in os.listdir(tempfile.gettempdir())
                    if p.startswith("kaguya-test-")])

    def run_case(self, case_class):
        result = unittest.TestResult()
        unittest.defaultTestLoader.loadTestsFromTestCase(case_class).run(result)
        return result

    def test_a_failing_setup_still_removes_its_folder(self):
        made = []

        class Broken(FixtureCase):
            def setUp(self):
                super().setUp()
                made.append(self.tmp)
                raise RuntimeError("setup failed after the folder existed")

            def test_x(self):
                pass
        result = self.run_case(Broken)
        self.assertEqual(len(result.errors), 1)
        self.assertTrue(made and not made[0].exists())

    def test_a_fixture_run_leaves_nothing(self):
        before = self.count()

        class Fine(FixtureCase):
            def test_x(self):
                self.approve_fixture()

            def test_fails(self):
                self.fail("on purpose")
        self.run_case(Fine)
        self.assertEqual(self.count(), before)

    def test_unreadable_contents_are_removed(self):
        path = Path(tempfile.mkdtemp(prefix="kaguya-test-"))
        (path / "locked").mkdir()
        (path / "locked" / "f.txt").write_text("x")
        (path / "locked" / "f.txt").chmod(0)
        (path / "locked").chmod(0)
        self.assertTrue(remove_tree(path))
        self.assertFalse(path.exists())

    def test_only_kaguya_test_folders_can_be_removed(self):
        other = Path(tempfile.mkdtemp(prefix="other-"))
        try:
            with self.assertRaises(ValueError):
                remove_tree(other)
            self.assertTrue(other.exists())
        finally:
            other.rmdir()
        inner = temp_dir(self) / "nested"
        inner.mkdir()
        with self.assertRaises(ValueError):
            remove_tree(inner)  # not directly in the temporary folder
        link = Path(tempfile.gettempdir()) / f"kaguya-test-link-{os.getpid()}"
        link.symlink_to(inner)
        try:
            with self.assertRaises(ValueError):
                remove_tree(link)
            self.assertTrue(inner.exists())
        finally:
            link.unlink()
        with self.assertRaises(ValueError):
            temp_dir(self, "anything-")


# --- gaps found by the mutation run ----------------------------------------------------------

class GroundingGapTest(LanguageCase):
    def test_that_project_is_not_filled_in_when_the_item_belongs_to_two(self):
        self.projects.add("Northstar Archive", [self.source.id])  # same source, two projects
        self.assertIsNone(ask.context_project(self.policy, self.agenda.id))
        fake = language_fake(WORDINGS)
        self.talk("Anything slowing that one down?", fake, context_id=self.agenda.id)
        self.assertIsNone(fake.sent[0].payload["context"]["project"])

    def test_naming_a_project_in_the_request_does_not_ground_the_answer(self):
        def answer(env):
            if env.task == "interpret":
                return reading(*STATUS)
            return reply(answer="Northstar supports Cedar Archive.",
                         evidence_ids=[e["id"] for e in env.payload["evidence"]])
        r = self.talk("How is Northstar doing next to Cedar Archive?", Fake(answer))
        self.assertEqual(r["assistance"]["mode"], "model_interpreted")
        self.assertIn("evidence does not mention", self.stages(r)["phrase"])

    def test_names_are_matched_as_words_not_parts_of_words(self):
        self.projects.add("Dev", [])
        fake = Fake(lambda env: reply(answer="Development of the agenda is under way.",
                                      evidence_ids=[e["id"] for e in env.payload["evidence"]]))
        r = self.talk("where are we with Northstar?", fake)
        self.assertEqual(r["assistance"]["mode"], "model_phrased", r["assistance"])
