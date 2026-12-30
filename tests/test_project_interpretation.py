"""Project names come first (docs/BOUNDARIES.md, "Project names and commitment titles").

The first live test with a real model asked "What is holding Northstar back?". The rules'
catch-all "what is <commitment>" pattern took "holding northstar back" as a commitment
title, and the model copied that reading. These tests pin the corrected precedence:
- everyday project wordings reach the existing project request types, with exact names;
- an unknown project is said to be unknown;
- a sentence that names a project is never searched as a commitment title.

Fake providers only, and temporary fixtures (Northstar and Cedar Archive).
"""

import os
import unittest
from unittest import mock

from kaguya import ask, model_policy as mpol
from kaguya.projects import ProjectBook

from .test_language_boundary import LanguageCase, NEUTRAL, language_fake
from .test_model import Fake, reading, reply
from .sample_projects import TODAY

BLOCKERS = "what is blocking Northstar?"
BLOCKER_WORDINGS = [
    "What is holding Northstar back?",
    "What\u2019s holding Northstar back?",
    "what's holding Northstar back?",
    "What is stopping Northstar?",
    "What is in the way of Northstar?",
    "What is blocking Northstar?",
    "Why is Northstar stuck?",
    "What is preventing Northstar from moving forward?",
    "What's keeping the Northstar project back?",
    "What's standing in the way of Northstar?",
    "Why is Northstar stalled?",
    "What are the obstacles for Northstar?",
    "Kaguya, what is slowing down Northstar?",
]
# natural wording -> the canonical request it must be answered as
EQUIVALENT = {
    "What is the current picture of Northstar?": "what is the current state of Northstar?",
    "What's the overall situation with Northstar?": "what is the current state of Northstar?",
    "Give me an update on Northstar": "where are we with Northstar?",
    "How are we doing with Northstar?": "where are we with Northstar?",
    "How are things going on Northstar?": "where are we with Northstar?",
    "How is Northstar doing?": "where are we with Northstar?",
    "Northstar: how's it looking?": "where are we with Northstar?",
    "Catch me up on Northstar.": "where are we with Northstar?",
    "What's the latest on Northstar?": "where are we with Northstar?",
    "Give me a quick overview of Northstar": "where are we with Northstar?",
    "What should happen next on Northstar?": "what should I do next on Northstar?",
    "What do we do next with Northstar?": "what should I do next on Northstar?",
    "What's been happening with Northstar?": "what changed recently in Northstar?",
    "Anything new on Northstar?": "what changed recently in Northstar?",
    "What don't we know about Northstar?": "what is uncertain about Northstar?",
    "What are we unsure about on Northstar?": "what is uncertain about Northstar?",
    "Are there any disagreements in Northstar?": "are there conflicts in Northstar?",
    "Does anything conflict in Northstar?": "are there conflicts in Northstar?",
    "What can we do about Northstar?": "what are my options for Northstar?",
    "What choices do I have for Northstar?": "what are my options for Northstar?",
    "What do we still need to know about Northstar?":
        "what information is missing for Northstar?",
    "What's missing from Northstar?": "what information is missing for Northstar?",
    "What is holding Cedar Archive back?": "what is blocking Cedar Archive?",
}
ANSWER_KEYS = ("kind", "answer", "context", "details", "actions", "evidence")


def same(a, b):
    return {k: a[k] for k in ANSWER_KEYS} == {k: b[k] for k in ANSWER_KEYS}


def misreading(env):
    """A model that makes the first live test's mistake: every request is a commitment."""
    if env.task == "interpret":
        return reading("explain", {"commitment": env.payload["request"].lower()})
    return reply(answer=NEUTRAL, evidence_ids=[e["id"] for e in env.payload["evidence"]])


class NaturalWordingTest(LanguageCase):
    def test_every_blocker_wording_is_the_blocker_request(self):
        canonical = self.baseline(BLOCKERS)
        self.assertEqual(canonical["kind"], "answer")
        for text in BLOCKER_WORDINGS:
            with self.subTest(text=text):
                r = self.baseline(text)
                self.assertTrue(same(r, canonical), r)
                self.assertNotIn("commitment matching", r["answer"])

    def test_current_picture_update_and_the_other_request_types(self):
        for text, canonical in EQUIVALENT.items():
            with self.subTest(text=text):
                self.assertTrue(same(self.baseline(text), self.baseline(canonical)), text)

    def test_the_rules_resolve_them_so_a_misreading_model_never_interprets(self):
        fake = Fake(misreading)
        for text in BLOCKER_WORDINGS[:3] + list(EQUIVALENT)[:3]:
            with self.subTest(text=text):
                r = self.talk(text, fake)
                self.assertEqual(self.stages(r)["interpret"], "not needed")
                self.assertEqual(self.stages(r)["answer"], "deterministic")
        self.assertEqual({e.task for e in fake.sent}, {"phrase"})

    def test_that_project_means_the_conversations_project(self):
        text = "What is holding that project back?"
        r = self.baseline(text)  # no conversation: the rules ask which project
        self.assertEqual((r["kind"], r["question"]), ("clarification", "Which project?"))
        r = ask.respond_deterministic(self.policy, text, self.agenda.id, TODAY)
        self.assertTrue(same(r, self.baseline(BLOCKERS)))

    def test_with_assistance_off_every_wording_is_answered_by_the_rules_alone(self):
        self.enable(False)
        fake = Fake(misreading)
        for text in BLOCKER_WORDINGS + list(EQUIVALENT):
            r = self.talk(text, fake)
            self.assertEqual(r["assistance"]["mode"], "deterministic")
            self.assertEqual({k: v for k, v in r.items() if k != "assistance"},
                             self.baseline(text))
        self.assertEqual(fake.sent, [])


class ExactNameTest(LanguageCase):
    def test_names_are_matched_exactly_and_case_insensitively(self):
        self.assertTrue(same(self.baseline("what is holding northstar back?"),
                             self.baseline(BLOCKERS)))
        r = self.baseline("What is holding North back?")  # part of a name: the rules ask
        self.assertEqual(r["kind"], "clarification")
        self.assertIn("exact name", r["answer"])
        self.assertEqual([o["label"] for o in r["options"]], ["Northstar"])

    def test_every_natural_request_type_needs_the_exact_name(self):
        for text in ("How is North doing?", "What is the current picture of North?",
                     "What should happen next on North?", "What can we do about North?"):
            with self.subTest(text=text):
                r = self.baseline(text)
                self.assertEqual(r["kind"], "clarification")
                self.assertIn("exact name", r["answer"])
                self.assertEqual(r["evidence"], [])

    def test_overlapping_names_are_told_apart_and_never_chosen_between(self):
        archive = self.projects.add("Northstar Archive", [])
        r = self.baseline("What is holding Northstar Archive back?")
        self.assertEqual(r["answer"], "I have no approved blockers for Northstar Archive, and "
                                      "no approved commitment is waiting on anything.")
        self.assertTrue(same(self.baseline("What is holding Northstar back?"),
                             self.baseline(BLOCKERS)))
        self.assertEqual([p.name for p in ask.named_projects(
            self.policy, "is Northstar Archive late?")], ["Northstar Archive"])
        self.assertEqual([p.name for p in ask.named_projects(
            self.policy, "Northstar and Northstar Archive")], ["Northstar", archive.name])
        r = self.baseline("what is the budget for Northstar and Northstar Archive?")
        self.assertEqual(r["kind"], "clarification")
        self.assertIn("more than one project", r["answer"])
        self.assertEqual(r["evidence"], [])

    def test_names_are_words_not_parts_of_words(self):
        self.assertEqual(ask.named_projects(self.policy, "the Northstary thing"), [])
        self.assertEqual(ask.named_projects(self.policy, "prenorthstar"), [])


class UnknownProjectTest(LanguageCase):
    def test_an_unknown_project_is_said_to_be_unknown_not_searched_as_a_title(self):
        r = self.baseline("What is holding Lantern back?")
        self.assertIsInstance(r, ask.Unresolved)
        self.assertEqual(r["answer"], "I don't know a project called \"Lantern\".")
        self.assertIn("I read this as a question about what is blocking a project", r["context"][0])
        self.assertIn("didn't look for a commitment", r["context"][0])
        self.assertIn("Known projects: Cedar Archive, Northstar", r["context"])
        self.assertEqual(r["evidence"], [])

    def test_with_no_projects_the_first_live_question_is_an_unknown_project(self):
        self.add("Holding Northstar back")  # even a commitment with that very title
        with mock.patch.object(ProjectBook, "list", return_value=[]):
            r = self.baseline("What is holding Northstar back?")
            self.assertEqual(r["answer"], "I don't know a project called \"Northstar\".")
            self.assertIn("There are no projects yet.", r["context"])
            # the first live test, replayed with a model making the same mistake
            fake = Fake(misreading)
            r = self.talk("What is holding Northstar back?", fake)
        self.assertEqual(r["assistance"]["mode"], "deterministic")
        self.assertEqual(r["answer"], "I don't know a project called \"Northstar\".")
        self.assertIn("named no supported request with exact names",
                      r["assistance"]["fallback"])
        self.assertFalse(any("commitment matching" in c for c in r["context"]))
        self.assertEqual([e.task for e in fake.sent], ["interpret"])

    def test_the_model_may_read_an_unknown_project_but_the_rules_answer_it(self):
        fake = language_fake({"Is Lantern humming along?": ("unknown_project",
                                                       {"project": "lantern"})})
        r = self.talk("Is Lantern humming along?", fake)
        self.assertEqual(r["assistance"]["mode"], "model_interpreted")
        self.assertEqual(r["assistance"]["request"], {
            "intent": "unknown_project", "slots": {"project": "Lantern"}, "text": None,
            "source": "model"})  # the owner's spelling, from the request itself
        self.assertEqual(r["answer"], "I don't know a project called \"Lantern\".")
        self.assertEqual(self.stages(r)["request"], "unknown project")
        self.assertEqual(r["evidence"], [])
        # a project request type with an unknown name is the same reading
        fake = language_fake({"Is Lantern humming along?": ("status", {"project": "Lantern"})})
        r = self.talk("Is Lantern humming along?", fake)
        self.assertEqual(r["answer"], "I don't know a project called \"Lantern\".")
        self.assertIn("I read this as a question about where we are with a project",
                      r["context"][0])

    def test_an_unknown_project_reading_must_be_true_and_written_in_the_request(self):
        cases = {
            ("Is Northstar humming along?", "Northstar"): "it is a project",
            ("Is Lantern humming along?", "Zephyr"): "the request does not name",
            ("Is Lantern humming along?", ""): "named no project",
        }
        for (text, name), why in cases.items():
            with self.subTest(text=text, name=name):
                fake = language_fake({text: ("unknown_project", {"project": name})})
                r = self.talk(text, fake)
                self.assertEqual(r["assistance"]["mode"], "deterministic")
                self.assertIn(why, r["assistance"]["fallback"])
                self.assertEqual(r["answer"], self.baseline(text)["answer"])

    def test_a_bad_name_for_a_known_project_is_not_an_unknown_project(self):
        text = "Is Northstar humming along?"
        fake = language_fake({text: ("status", {"project": "Northstar humming along"})})
        r = self.talk(text, fake)
        self.assertEqual(r["assistance"]["mode"], "deterministic")
        self.assertIn("exact names", r["assistance"]["fallback"])
        self.assertNotIn("don't know a project", r["answer"])

    def test_an_empty_reading_is_the_model_abstaining(self):
        r = self.talk("Is Lantern humming along?", Fake(reading()))  # what Qwen3 returned live
        self.assertEqual(r["assistance"]["fallback"], "the model found no supported request type")

    def test_the_interpret_envelope_offers_the_names_and_the_unknown_reading(self):
        fake = language_fake({})
        self.talk("Is Lantern humming along?", fake)
        p = fake.sent[0].payload
        self.assertEqual({x["name"] for x in p["projects"]}, {"Northstar", "Cedar Archive"})
        self.assertTrue(all(len(x["id"]) == 8 for x in p["projects"] + p["commitments"]))
        self.assertIn("unknown_project", p["intents"])
        self.assertTrue(any("Project names come first" in rule for rule in p["rules"]))


class CommitmentTitleTest(LanguageCase):
    def test_a_sentence_naming_a_project_is_not_searched_as_a_title(self):
        budget = self.add("Review Northstar budget")
        r = self.baseline("What is the Northstar budget?")
        self.assertEqual((r["kind"], r["answer"]),
                         ("unknown", "I can't answer that about Northstar yet, and I won't "
                                     "guess."))
        self.assertIn("not as a commitment title", r["context"][0])
        self.assertIn("I can answer: where are we with Northstar?", r["context"][1])
        # a commitment whose title contains the words is offered, never chosen
        self.assertIn({"label": f"Review Northstar budget ({budget.id[:8]})",
                       "request": f"explain {budget.id[:8]}"}, r["options"])
        self.assertEqual(r["evidence"], [])

    def test_a_commitments_exact_title_or_id_is_still_explained(self):
        budget = self.add("Review Northstar budget")
        for text in ("explain Review Northstar budget", f"explain {budget.id[:8]}",
                     "what is review northstar budget?"):
            with self.subTest(text=text):
                r = self.baseline(text)
                self.assertEqual(r["kind"], "answer")
                self.assertTrue(r["answer"].startswith("Review Northstar budget is"), r)

    def test_a_projects_exact_name_is_that_project(self):
        self.add("Prepare the Northstar demo")
        for text in ("what is Northstar?", "tell me about the Northstar project"):
            with self.subTest(text=text):
                self.assertTrue(same(self.baseline(text),
                                     self.baseline("where are we with Northstar?")))

    def test_commitment_questions_keep_working(self):
        r = self.baseline("explain Draft the agenda")
        self.assertTrue(r["answer"].startswith("Draft the agenda is"))
        r = self.baseline("what is draft the agenda?")
        self.assertTrue(r["answer"].startswith("Draft the agenda is"))
        r = self.baseline("explain the quarterly report")  # no project named: as before
        self.assertEqual(r["answer"], "I can't find a commitment matching \"quarterly "
                                      "report\".")
        self.assertIsInstance(r, ask.Unresolved)
        r = self.baseline("what happens if I defer Draft the agenda?")
        self.assertEqual(r["kind"], "answer")

    def test_a_commitment_reading_must_fit_the_project_the_request_names(self):
        def read_as_agenda(env):
            if env.task == "interpret":
                return reading("explain", {"commitment": self.agenda.id[:8]})
            return reply(answer=NEUTRAL, evidence_ids=[e["id"] for e in env.payload["evidence"]])
        # the agenda belongs to Northstar: a reading for it fits a Northstar request
        r = self.talk("tell me about that Northstar agenda thing", Fake(read_as_agenda))
        self.assertEqual(r["assistance"]["request"]["intent"], "explain", r["assistance"])
        # but not a request about Cedar Archive
        r = self.talk("tell me about that Cedar Archive agenda thing", Fake(read_as_agenda))
        self.assertEqual(r["assistance"]["mode"], "deterministic")
        self.assertIn("names the project Cedar Archive; a commitment reading does not fit",
                      r["assistance"]["fallback"])

    def test_a_reading_may_not_name_a_project_the_request_does_not_name(self):
        fake = language_fake({"Is it humming along?": ("status", {"project": "Northstar"})})
        r = self.talk("Is it humming along?", fake)
        self.assertEqual(r["assistance"]["mode"], "deterministic")
        self.assertIn("which the request does not name", r["assistance"]["fallback"])
        r = self.talk("Is it humming along?", fake, context_id=self.agenda.id)  # the conversation's
        self.assertEqual(r["assistance"]["request"]["text"], "where are we with Northstar?")


class ActionTest(LanguageCase):
    def test_action_requests_stay_proposals(self):
        before = self.state_of_data()
        audit = len(self.store.audit.read_all())
        fake = Fake(lambda env: reading("start", {"commitment": self.agenda.id[:8]}))
        r = self.talk("could you kick off the Northstar agenda", fake)
        self.assertEqual(r["kind"], "action_proposal")
        self.assertTrue(r["answer"].startswith("Proposed, not done"))
        r = self.talk("start Draft the agenda", fake)  # the rules' own proposal
        self.assertEqual(r["kind"], "action_proposal")
        self.assertEqual(self.state_of_data(), before)
        self.assertEqual(len(self.store.audit.read_all()), audit)
        self.assertEqual(self.store.commitments()[-1].state, "open")

    def test_unsupported_requests_naming_a_project_stay_refused(self):
        for text in ("who owns Northstar?", "will Northstar succeed?",
                     "email the Northstar plan to Dana"):
            with self.subTest(text=text):
                r = self.baseline(text)
                self.assertIn(r["kind"], ("unknown", "answer"))
                self.assertTrue(r["answer"].startswith("I can't"), r["answer"])
                self.assertEqual(r["evidence"], [])


SMOKE_DIR = os.environ.get("KAGUYA_MODEL_SMOKE_DIR")
SMOKE_FILE = os.environ.get("KAGUYA_MODEL_SMOKE_FILE")


@unittest.skipUnless(SMOKE_DIR and SMOKE_FILE, "opt-in: set KAGUYA_MODEL_SMOKE_DIR and "
                                               "KAGUYA_MODEL_SMOKE_FILE")
class RealModelInterpretationSmokeTest(LanguageCase):
    """Runs only when the owner asks, with the real local model, on the synthetic fixture."""

    def provider(self):
        from pathlib import Path
        from kaguya import model_llama as ml
        self.addCleanup(ml.unload)
        p = ml.LlamaCppProvider({"models_dir": Path(SMOKE_DIR), "model_file": SMOKE_FILE,
                                 "context_tokens": 4096})
        self.assertTrue(p.available().available, p.available().reason)
        return p

    def test_the_first_live_question_and_an_unknown_project(self):
        provider = self.provider()
        r = self.talk("What is holding Northstar back?", provider, timeout=60)
        self.assertEqual(self.stages(r)["interpret"], "not needed")  # the rules resolve it
        self.assertEqual(r["evidence"], self.baseline(BLOCKERS)["evidence"])
        with mock.patch.object(ProjectBook, "list", return_value=[]):
            r = self.talk("What is holding Lantern back?", provider, timeout=60)
        self.assertEqual(r["answer"], "I don't know a project called \"Lantern\".")
        self.assertNotIn("commitment matching", " ".join(r["context"]))
        r = self.talk("Is Lantern on track?", provider, timeout=60)
        self.assertIn(r["kind"], ("unknown", "answer", "clarification"))
        self.assertNotIn("commitment matching", r["answer"])
        self.assertEqual(r["evidence"], [])
        self.assertFalse(r["assistance"]["stored"])
