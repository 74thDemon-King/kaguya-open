"""Basic conversational greetings get a short, fixed reply, not the catalogue of questions.

"hello", "good morning", "are you there?", "thank you" and their close variants are answered
by kaguya.ask with one of a few fixed sentences (kind "conversation"): no evidence, no model,
no source read, nothing written or audited, nothing claimed as observed. The second sentence
is chosen from the stored presence state, so a paused Kaguya says it is not reading anything.
It is presence, not a conversation partner: nothing is generated and nothing is remembered.
"""

import builtins
import json
import os
import pathlib
import unittest
from contextlib import contextmanager
from unittest import mock

from kaguya import ask, model_policy as mpol, voice

from . import test_desktop_interface as desktop_ui, test_live_core as live, test_model as tm
from .test_render_study import BROWSER
from .sample_projects import TODAY

GREETINGS = {
    "hello": "Hello. I'm here.",
    "hi": "Hello. I'm here.",
    "hey": "Hello. I'm here.",
    "good morning": "Good morning. I'm ready when you are.",
    "good afternoon": "Good afternoon. I'm ready when you are.",
    "good evening": "Good evening. I'm ready when you are.",
    "are you there?": "I'm here. What would you like to look at?",
    "thank you": "You're welcome.",
    "thanks": "You're welcome.",
}
VARIANTS = {
    "Hello!": "hello", "HELLO.": "hello", "  hi  ": "hi", "Hi!!": "hi", "Hey kaguya": "hey",
    "Kaguya, hello": "hello", "hello there": "hello", "Good Morning.": "good morning",
    "good  evening!": "good evening", "GOOD AFTERNOON": "good afternoon",
    "Are you there": "are you there?", "you there?": "are you there?",
    "Thank you!": "thank you", "thank you so much.": "thank you", "Thanks!": "thanks",
    "thanks a lot": "thanks", "Thank you, Kaguya.": "thank you",
}
NOT_GREETINGS = ("hi, what should I focus on today?", "hello world", "good morning, what is overdue?",
                 "thanks for nothing, what did you read", "hey what changed", "morning")
IDENTITY = {
    "Hello, what is your name?": "Hello. I'm Kaguya, your local-first secretary.",
    "Hi, who are you?": "Hello. I'm Kaguya. I help you understand and work with your approved local project information.",
    "Hey, are you Kaguya?": "Hello. Yes, I'm Kaguya, your local-first secretary.",
    "Good morning, who am I speaking with?":
        "Good morning. I'm Kaguya. I help you understand and work with your approved local project information.",
    "What should I call you?": "You can call me Kaguya.",
    "What's your name?": "I'm Kaguya, your local-first secretary.",
    "who are you": "I'm Kaguya. I help you understand and work with your approved local project information.",
}
IDENTITY_VARIANTS = {
    "hello what is your name": "Hello, what is your name?",
    "HELLO, WHAT IS YOUR NAME": "Hello, what is your name?",
    "  Hello ,   what is   your name ?? ": "Hello, what is your name?",
    "Hello Kaguya, what is your name?": "Hello, what is your name?",
    "hey kaguya what's your name": "Hello, what is your name?",
    "Hello, what\u2019s your name?": "Hello, what is your name?",
    "Kaguya, who are you?": "who are you",
    "Who are you, Kaguya?": "who are you",
    "hi who are you": "Hi, who are you?",
    "what should i call you kaguya": "What should I call you?",
    "Good Morning! Who am I talking to?": "Good morning, who am I speaking with?",
}
# a greeting before a supported request leaves the request as it is
GREETING_THEN_REQUEST = {
    "Hi, what should I focus on today?": "what should I focus on today?",
    "Hey, where are we with Northstar?": "where are we with Northstar?",
    "Thanks, what changed recently?": "what changed recently?",
    "Thanks, what changed recently in Northstar?": "what changed recently in Northstar?",
    "Hello Kaguya, what is overdue?": "what is overdue?",
}
SECOND = {"calm": "Nothing needs your attention right now.",
          "paused": "Secretary Mode is paused, so I'm not reading anything until you resume it."}


ALL = list(GREETINGS) + list(VARIANTS) + list(IDENTITY) + list(IDENTITY_VARIANTS)


class ConversationCase(tm.ModelCase):
    """A temporary data directory with an approved fixture source and one open commitment."""

    def reply(self, text, provider=None):
        return ask.respond(self.policy, text, None, TODAY, provider)

    def stored(self):
        return {p.name: p.read_bytes() for p in self.data_dir.iterdir() if p.is_file() and p.name != ".lock"}

    @contextmanager
    def watched(self):
        """Every file opened or folder listed while the block runs."""
        seen = []
        real_open, real_scandir, real_listdir, real_walk = builtins.open, os.scandir, os.listdir, os.walk
        real_read_text, real_read_bytes = pathlib.Path.read_text, pathlib.Path.read_bytes

        def note(path):
            seen.append(os.path.abspath(os.fspath(path)) if isinstance(path, (str, bytes, os.PathLike)) else str(path))
        with mock.patch.object(builtins, "open", lambda f, *a, **k: (note(f), real_open(f, *a, **k))[1]), \
                mock.patch.object(os, "scandir", lambda p=".": (note(p), real_scandir(p))[1]), \
                mock.patch.object(os, "listdir", lambda p=".": (note(p), real_listdir(p))[1]), \
                mock.patch.object(os, "walk", lambda p, *a, **k: (note(p), real_walk(p, *a, **k))[1]), \
                mock.patch.object(pathlib.Path, "read_text", lambda s, *a, **k: (note(s), real_read_text(s, *a, **k))[1]), \
                mock.patch.object(pathlib.Path, "read_bytes", lambda s: (note(s), real_read_bytes(s))[1]):
            yield seen


class GreetingWordsTest(ConversationCase):

    def test_each_greeting_has_its_fixed_reply(self):
        for text, expected in GREETINGS.items():
            with self.subTest(text=text):
                r = self.reply(text)
                self.assertEqual(r["kind"], "conversation")
                if expected == "You're welcome.":
                    self.assertEqual(r["answer"], expected)
                else:   # the greeting, then one sentence about the stored state
                    self.assertTrue(r["answer"].startswith(expected + " "), r["answer"])

    def test_case_and_punctuation_variants(self):
        for text, same_as in VARIANTS.items():
            with self.subTest(text=text):
                self.assertEqual(self.reply(text)["answer"], self.reply(same_as)["answer"])

    def test_questions_that_start_with_a_greeting_still_get_their_answer(self):
        for text in NOT_GREETINGS:
            with self.subTest(text=text):
                self.assertNotEqual(self.reply(text)["kind"], "conversation")

    def test_the_reply_is_short_calm_and_never_the_catalogue(self):
        for text in ALL:
            with self.subTest(text=text):
                r = self.reply(text)
                self.assertNotIn("I can answer", r["answer"] + " ".join(r.get("context") or []))
                self.assertNotIn("I can't answer that", r["answer"])
                self.assertLessEqual(len(r["answer"]), 120)
                for claim in ("I noticed", "I saw", "I see", "I observed", "I heard", "I feel", "conscious", "watching"):
                    self.assertNotIn(claim, r["answer"])

    def test_the_words_are_a_fixed_family(self):
        # every reply, in every state, is one of a few fixed sentences: nothing generated
        firsts = {"Hello. I'm here.", "Good morning. I'm ready when you are.",
                  "Good afternoon. I'm ready when you are.", "Good evening. I'm ready when you are.",
                  "I'm here. What would you like to look at?"}
        seconds = {"calm": SECOND["calm"], "paused": SECOND["paused"],
                   "focused": "Today shows what needs you."}
        for state, second in seconds.items():
            with self.subTest(state=state), \
                    mock.patch("kaguya.views.presence", return_value={"state": state}):
                for text in GREETINGS:
                    answer = self.reply(text)["answer"]
                    if answer != "You're welcome.":
                        self.assertIn(answer, {f"{a} {second}" for a in firsts})
        self.assertEqual(self.reply("hello")["answer"], self.reply("hello")["answer"])   # deterministic

    def test_paused_says_it_is_not_reading(self):
        self.policy.set_secretary_mode(False)
        r = self.reply("good morning")
        self.assertEqual(r["answer"], "Good morning. I'm ready when you are. " + SECOND["paused"])
        self.assertEqual(self.reply("thanks")["answer"], "You're welcome.")


class IdentityTest(ConversationCase):
    """Short questions about who Kaguya is: fixed words, not a commitment or project lookup."""

    def test_each_identity_question_has_its_fixed_answer(self):
        for text, expected in IDENTITY.items():
            with self.subTest(text=text):
                r = self.reply(text)
                self.assertEqual((r["kind"], r["answer"]), ("conversation", expected))

    def test_case_punctuation_spaces_and_kaguya_variants(self):
        for text, same_as in IDENTITY_VARIANTS.items():
            with self.subTest(text=text):
                self.assertEqual(self.reply(text)["answer"], IDENTITY[same_as])

    def test_are_you_there_kaguya_is_presence(self):
        for text in ("Are you there, Kaguya?", "are you there kaguya", "Hi, are you there?"):
            with self.subTest(text=text):
                r = self.reply(text)
                self.assertEqual(r["kind"], "conversation")
                self.assertTrue(r["answer"].startswith("I'm here. What would you like to look at?"), r["answer"])

    def test_never_a_commitment_or_project_lookup(self):
        for text in list(IDENTITY) + list(IDENTITY_VARIANTS):
            with self.subTest(text=text):
                r = self.reply(text)
                for wrong in ("commitment", "matching", "project", "I can't", "won't guess"):
                    if wrong == "project" and "project information" in r["answer"]:
                        continue
                    self.assertNotIn(wrong, r["answer"])
                self.assertNotIn("I can answer", " ".join(r.get("context") or []))
                for claim in ("I noticed", "I saw", "I remember", "I observed", "I did", "I've"):
                    self.assertNotIn(claim, r["answer"])

    def test_a_greeting_before_a_request_routes_to_that_request(self):
        for text, bare in GREETING_THEN_REQUEST.items():
            with self.subTest(text=text):
                r, b = self.reply(text), self.reply(bare)
                self.assertNotEqual(r["kind"], "conversation")
                self.assertEqual((r["kind"], r["answer"]), (b["kind"], b["answer"]))
        self.assertEqual(self.reply("Hey, where are we with Northstar?")["kind"], "answer")
        self.assertIn("Northstar", self.reply("Hey, where are we with Northstar?")["answer"])
        self.assertEqual(self.reply("Thanks, what changed recently?")["kind"], "clarification")

    def test_other_questions_about_kaguya_are_not_swallowed(self):
        for text in ("what is your name, Northstar", "hello world"):
            with self.subTest(text=text):
                self.assertNotEqual(self.reply(text)["kind"], "conversation")
        for text in ("who are you working for", "kaguya"):     # Milestone 24: ordinary talk
            r = self.reply(text)
            self.assertEqual((r["kind"], r["topic"]), ("conversation", "chat"), text)


class GreetingIsolationTest(ConversationCase):

    def test_no_evidence_is_needed_or_shown(self):
        for text in ALL:
            with self.subTest(text=text):
                r = self.reply(text)
                self.assertEqual(r.get("evidence") or [], [])
                self.assertNotIn("[", r["answer"])

    def test_the_model_words_it_only_when_enabled_and_is_told_nothing_of_the_owner(self):
        # Milestone 24: the model may word a greeting. With assistance off it is never asked;
        # on, it gets the message and fixed statements about Kaguya, and nothing else.
        class Untouchable(tm.Fake):
            def available(self):
                raise AssertionError("the model provider was asked with assistance off")

        for text in ALL:
            r = mpol.assist(self.policy, text, None, TODAY, ask.respond_deterministic, Untouchable())
            self.assertEqual((r["kind"], r["assistance"]["mode"]), ("conversation", "deterministic"))
        self.enable()
        for text in ALL:
            with self.subTest(text=text):
                fake = tm.Fake({"answer": "Happy to help."})
                r = mpol.assist(self.policy, text, None, TODAY, ask.respond_deterministic, fake)
                self.assertEqual((r["kind"], r["assistance"]["mode"]), ("conversation", "model_conversation"))
                self.assertFalse(r["assistance"]["stored"])
                self.assertEqual(r["evidence"], [])
                [env] = fake.sent
                self.assertEqual((env.task, set(env.payload)),
                                 ("converse", {"message", "facts", "example", "rules"}))

    def test_no_source_is_read(self):
        root = os.path.abspath(self.source.path)
        for paused in (False, True):
            self.policy.set_secretary_mode(not paused)
            with self.watched() as seen:
                for text in ALL:
                    self.reply(text)
            self.assertTrue(seen)        # the watch works: the stored state was read
            inside = [p for p in seen if p == root or p.startswith(root + os.sep)]
            self.assertEqual(inside, [], (paused, inside))

    def test_nothing_is_written_or_audited(self):
        self.enable()
        for paused in (False, True):
            self.policy.set_secretary_mode(not paused)
            before, events = self.stored(), len(self.store.audit.read_all())
            for text in ALL:
                self.reply(text, tm.Fake(answer=tm.reply()))
            self.assertEqual(self.stored(), before, paused)
            self.assertEqual(len(self.store.audit.read_all()), events, paused)

    def test_it_is_voice_safe(self):
        for text in ALL:
            with self.subTest(text=text):
                r = self.reply(text)
                spoken = voice.spoken_text(r)
                self.assertEqual(spoken, r["answer"])            # said as shown: nothing to strip
                self.assertEqual(voice.readable(r["answer"]), r["answer"])
                self.assertNotIn("/", spoken)

    def test_the_desktop_reply_is_the_same(self):
        from kaguya_desktop import server as desktop
        srv = desktop.KaguyaServer(self.data_dir, 0, token="t")
        try:
            import threading
            import urllib.request
            threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True).start()
            req = urllib.request.Request(f"http://127.0.0.1:{srv.port}/api/ask", method="POST",
                                         data=json.dumps({"text": "Good evening!"}).encode(),
                                         headers={"X-Kaguya-Token": "t", "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                body = json.loads(resp.read())
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertEqual(body["kind"], "conversation")
        self.assertTrue(body["answer"].startswith("Good evening. I'm ready when you are."))


@unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
class GreetingBrowserTest(desktop_ui.BrowserCase):
    """A greeting typed into the Ask overlay of the real page, on a temporary data directory."""

    play = live.LiveCoreBrowserTest.play
    seed = live.LiveCoreBrowserTest.seed

    def test_a_greeting_in_the_ask_overlay(self):
        self.seed("paused")
        before = self.data_bytes()
        h, _ = self.play(r"""
  if (!(await ready())) return fail("ready");
  document.querySelector('.opener[data-overlay="ask"]').click(); await sleep(80);
  const input = document.getElementById("ask-input"), answer = document.getElementById("answer");
  out.replies = [];
  for (const text of ["hello", "Good morning!", "thank you", "Hello, what is your name?"]) {
    input.value = text;
    document.getElementById("ask-form").requestSubmit();
    await sleep(20);
    await until(() => !input.disabled && answer.innerText.includes(text), 400);
    out.replies.push(answer.innerText);
  }
  done();""")
        hello, morning, thanks, name = h["replies"]
        self.assertIn("Hello. I'm Kaguya, your local-first secretary.", name)
        self.assertNotIn("commitment", name)
        self.assertIn("Hello. I'm here.", hello)
        self.assertIn("Secretary Mode is paused, so I'm not reading anything until you resume it.", hello)
        self.assertIn("Good morning. I'm ready when you are.", morning)
        self.assertIn("You're welcome.", thanks)
        for reply in h["replies"]:
            self.assertNotIn("I can answer", reply)
        self.assertEqual(self.data_bytes(), before)        # asking wrote nothing
        self.assertEqual([r for r in self.requests if r.startswith("POST")
                          and r != "POST /api/ask/close"], ["POST /api/ask"] * 4)  # close: the page left


if __name__ == "__main__":
    unittest.main()
