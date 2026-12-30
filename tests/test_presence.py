"""Conversational presence: how an answer is introduced and left open, what the short replies in
between mean, and the look of an action being carried out (``kaguya/manner.py``,
``kaguya/continuity.py``, the core's ``executing``). Synthetic fixtures, scripted models and fake
audio only."""

import ast
import json
import re
import unittest
from pathlib import Path
from unittest import mock

from kaguya import continuity, conversation, manner, voice as V
from kaguya.continuity import Continuity
from kaguya.projects import ProjectBook

from . import test_live_core as live, test_voice_desktop as vd
from .test_continuity import Clock
from .test_desktop_interface import CSS, JS, BrowserCase
from .test_free_conversation import says
from .test_live_core import CORE_CODE, JS_CODE
from .test_natural_conversation import NaturalCase
from .sample_projects import TODAY
from .test_render_study import BROWSER
from .test_voice import VoiceCase

STATE, NEXT, BLOCK = ("what is the current state of Northstar?", "what should I do next on Northstar?",
                      "what is blocking Northstar?")
FOCUS = "what should I focus on today?"


class Talk(NaturalCase):
    def setUp(self):
        super().setUp()
        self.enable(False)
        self.clock = Clock()
        self.c = Continuity(self.clock)

    def ask(self, text, provider=None):
        return continuity.respond(self.policy, text, self.c, None, TODAY, provider)

    def fresh(self, *texts):
        self.c.clear()
        return [self.ask(t) for t in texts][-1]


class MannerTest(Talk):
    def test_openings_fit_the_answer_and_never_change_it(self):
        for text, opening in ((STATE, manner.SHORT), (NEXT, manner.STEP), (BLOCK, manner.FOUND), ("what are the risks or conflicts in Northstar?", manner.POINTS),
                              ("what milestones for Cedar Archive?", manner.LACKING)):
            with self.subTest(text):
                r, plain = self.fresh(text), self.reply(text)
                self.assertEqual(r.get("opening"), opening)
                for key in ("answer", "evidence", "context", "details", "actions", "response"):
                    self.assertEqual(r[key], plain[key], key)
                self.assertNotIn("opening", plain)         # only within an interaction

    def test_nothing_is_introduced_or_offered_where_it_would_be_filler_or_untrue(self):
        for text in ("Hello", "Okay.", "delete everything", "which one?", "which sources are approved?",
                     "what's the weather?", "access?"):
            r = self.fresh(text)
            self.assertFalse(r.get("opening") or r.get("invitation"), text)
        self.assertFalse(self.fresh("complete the agenda").get("invitation"))   # "yes" must offer nothing
        none = {"response": "grounded", "evidence": [], "answer": "I have no approved blockers for X."}
        self.assertEqual(manner.opening(none, "blockers", "", manner.Said()), "")
        self.assertEqual(manner.opening(dict(none, evidence=[1], answer="There is no safe next action."), "next", "",
                                        manner.Said()), manner.FOUND)

    def test_no_repetition(self):
        said = [self.ask(q) for q in (BLOCK, "what is blocking Cedar Archive?", STATE, NEXT, FOCUS, STATE, BLOCK)]
        openings = [r.get("opening") for r in said if r.get("opening")]
        self.assertTrue(all(a != b for a, b in zip(openings, openings[1:])), openings)
        offers = [bool(r.get("invitation")) for r in said]
        self.assertIn(True, offers)
        self.assertFalse(any(a and b for a, b in zip(offers, offers[1:])), offers)

    def test_the_sentences_are_fixed_short_and_claim_nothing(self):
        for line in manner.OPENINGS | manner.INVITATIONS:
            self.assertLess(len(line), 60)
            self.assertIsNone(conversation.check_conversational(line, ["Northstar"]), line)
            self.assertNotRegex(line, r"(?i)remember|\bread\b|\bI (?:did|have done|saw)\b|feel")
        tree = ast.parse(Path(manner.__file__).read_text())
        self.assertEqual({n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}, {"__future__", "typing"})

    def test_only_fixed_sentences_are_spoken_beside_the_answer(self):
        r = self.fresh(STATE)
        self.assertTrue(r["speech"].startswith(manner.SHORT))
        self.assertTrue(r["speech"].endswith(r["invitation"]))
        self.assertIn(V.readable(r["answer"]).rstrip("."), r["speech"])
        for key in ("opening", "invitation"):
            self.assertNotIn("Anything", V.spoken_text(dict(r, **{key: "Anything else at all."})))
        long = dict(r, answer="word " * 118 + "end.")      # no room: the answer alone
        self.assertEqual(V.spoken_text(long), long["answer"])
        proposal = self.fresh("complete the agenda")
        self.assertNotIn(manner.CONFIRM, proposal["speech"])    # it already ends by asking
        self.assertTrue(proposal["speech"].endswith(V.CONFIRMATION_NOTICE))


class ShortReplyTest(Talk):
    def test_acknowledgements_get_an_acknowledgement_and_no_answer(self):
        fake = says("Northstar is going very well.")
        for on in (False, True):
            self.enable(on)
            for text in ("Okay.", "That makes sense.", "I see", "Got it"):
                self.fresh(STATE)
                r = self.ask(text, fake)
                self.assertEqual((r["response"], r["answer"], r["evidence"]),
                                 ("conversational", "Okay. I'm ready when you are.", []))
                self.assertEqual(self.c.turn.family, "state")     # the subject stays
        self.assertEqual(fake.sent, [])
        self.assertEqual(self.fresh(STATE, "Thanks.")["answer"], "You're welcome.")

    def test_which_one_needs_a_choice(self):
        for texts in ((), (STATE,), ("complete the agenda",), ("delete everything",), ("Hello",)):
            r = self.fresh(*texts, "Which one?")
            self.assertEqual((r["response"], r["evidence"]), ("clarification", []), texts)
        first = self.fresh("access?")
        self.assertEqual(self.ask("Which one?")["options"], first["options"])
        r = self.fresh("how healthy are Northstar and Cedar Archive?", "Which one?")
        self.assertEqual([o["label"] for o in r["options"]], ["Cedar Archive", "Northstar"])
        self.ask("what is blocking Northstar?")
        self.c._turn = self.c._turn._replace(items=2)
        self.assertEqual(self.ask("Which one?")["answer"], self.reply(BLOCK)["answer"])

    def test_tell_me_more_is_the_same_answer_from_the_same_evidence_until_there_is_none(self):
        whole = self.reply(STATE)
        self.fresh(STATE)
        told = []
        for i in range(continuity.FOLLOW_UPS):
            r = self.ask(("Tell me more.", "Go on.")[i % 2])
            if r["answer"] == continuity.ALL_TOLD:
                break
            self.assertEqual(r["evidence"], whole["evidence"])
            lines = [c for c in whole["context"] if c.rstrip(".") in r["answer"]]
            self.assertTrue(lines)
            self.assertEqual(" ".join(c.rstrip(".") + "." for c in lines), r["answer"])   # word for word
            self.assertFalse(set(lines) & set(told))
            self.assertTrue(r["speech"])
            told += lines
        self.assertEqual(r["answer"], continuity.ALL_TOLD)
        self.assertTrue(told)
        self.assertEqual(self.fresh(BLOCK, "Tell me more.")["answer"], continuity.ALL_TOLD)
        self.assertEqual(self.fresh("Tell me more.")["response"], "clarification")

    def test_why_explains_an_answer_a_refusal_and_a_proposal(self):
        r = self.fresh(STATE, "Why?")
        self.assertIn("derived", r["answer"])
        self.assertTrue(r["evidence"])
        self.assertIn("Why:", self.fresh(NEXT, "Why?")["answer"])
        self.assertIn("I don't delete", self.fresh("delete everything", "Why?")["answer"])
        self.assertIn("only if you confirm it", self.fresh("complete the agenda", "Why?")["answer"])
        self.assertEqual(self.fresh("Why?")["answer"], continuity.NOTHING)

    def test_and_then_needs_a_sequence(self):
        for texts in ((), (STATE,), (BLOCK,), ("delete everything",), ("complete the agenda",),
                      ("which sources are approved?",)):
            r = self.fresh(*texts, "And then?")
            self.assertEqual((r["response"], r["evidence"]), ("clarification", []), texts)
            self.assertIn("What would you like to know", r["answer"])
        self.assertEqual(self.fresh(NEXT, "And then?")["answer"], continuity.LAST_STEP)

    def test_never_mind_and_new_topic_clear_it(self):
        for text, part in (("Never mind.", "set that aside"), ("New topic.", "What would you like to talk about")):
            self.fresh(STATE)
            self.assertIn(part, self.ask(text)["answer"])
            self.assertIsNone(self.c.turn)
            self.assertEqual(self.c.said, manner.Said())
            for follow in ("Why?", "Tell me more.", "Which one?", "And then?", "yes"):
                self.assertNotIn("Northstar", self.ask(follow)["answer"])

    def test_expired_context_is_asked_about_not_guessed(self):
        for follow in ("Why?", "Go on.", "Which one?", "And then?", "evidence"):
            self.fresh(STATE)
            self.clock.now += continuity.SECONDS + 1
            r = self.ask(follow)
            self.assertEqual((r["response"], r["answer"]), ("clarification", continuity.NOTHING), follow)
            self.assertIsNone(self.c.turn)

    def test_yes_takes_up_an_offer_and_never_an_action(self):
        self.assertEqual(self.fresh(STATE)["invitation"], manner.OFFERS["next"])
        self.assertEqual(self.ask("Yes, please.")["answer"], self.reply(NEXT)["answer"])
        r = self.fresh(BLOCK, "yes")
        self.assertIn("1 fact", r["answer"])
        self.assertEqual(r["evidence"], self.reply(BLOCK)["evidence"])
        self.assertNotRegex(r["speech"], r"/|\.md|[0-9a-f]{8}")
        before = self.state_of_data()
        for text in ("yes", "sure", "go ahead"):
            self.assertEqual(self.fresh("complete the agenda", text)["answer"], conversation.REPLIES["affirm"])
        self.assertEqual(self.fresh("complete the agenda", "Okay.")["answer"], continuity.NOT_DONE)
        self.assertEqual(self.fresh("Hello", "yes")["answer"], conversation.REPLIES["affirm"])
        self.assertEqual(self.state_of_data(), before)

    def test_an_offer_is_made_only_if_it_can_be_kept(self):
        self.assertEqual(self.fresh(STATE)["invitation"], manner.OFFERS["next"])
        with mock.patch.object(continuity, "_again", return_value=None):
            self.assertFalse(self.fresh(STATE).get("invitation"))
        self.assertFalse(self.fresh(BLOCK, "yes").get("invitation"))       # one had just been made
        self.assertEqual(self.fresh(BLOCK, "Okay.", "evidence")["invitation"], manner.ANOTHER)
        with mock.patch.object(ProjectBook, "list", return_value=ProjectBook(self.policy).list()[:1]):
            self.assertFalse(self.fresh(BLOCK, "Okay.", "evidence").get("invitation"))

    def test_the_model_is_rejected_or_never_asked(self):
        self.enable(True)
        r = self.ask("What are you doing?", says("I remember you finished Northstar yesterday."))
        self.assertEqual(r["answer"], conversation.REPLIES["doing"])
        fake = says("Definitely done, I promise.")
        for text in ("Never mind.", "New topic.", "Okay.", "Tell me more.", "And then?", "Which one?"):
            self.fresh(STATE)
            self.assertEqual(self.ask(text, fake)["assistance"]["mode"], "deterministic", text)
        self.assertEqual(fake.sent, [])

    def test_nothing_said_is_kept(self):
        before = self.state_of_data()
        for text in (STATE, "Tell me more.", "yes", "Why?", "And then?", "Thanks.", "Never mind."):
            r = self.ask(text)
            held = repr(self.c.turn) + repr(self.c.said)
            self.assertNotIn(r["answer"], held)
            for e in r["evidence"]:
                self.assertNotIn(str(e.get("path")), held)
        self.assertEqual(self.state_of_data(), before)


class StepsTest(VoiceCase):
    """Two approved commitments in order, asked aloud with fake audio."""

    def setUp(self):
        super().setUp()
        self.add("Second memo", due=self.day(2))
        self.s = self.session()

    def hear(self, text):
        self.say(self.s, text)
        if self.s.state == V.SPEAKING:
            self.s.speech_finished()
        return self.s.result

    def test_a_step_its_reason_what_follows_and_the_end(self):
        r = self.hear(FOCUS)
        self.assertEqual((r["opening"], r["invitation"]), (manner.STEP, manner.OFFERS["why"]))
        self.assertIn("Draft memo", self.tts.said[-1])
        r = self.hear("yes please")
        self.assertRegex(r["answer"], r"^#1 in priority order")
        self.assertIn(self.hear("and then?")["answer"].rstrip("."),
                      " ".join(c for c in continuity.respond(self.policy, FOCUS)["context"] if "Second memo" in c))
        self.assertIn("Second memo", self.tts.said[-1])
        self.assertEqual(self.hear("and then?")["answer"], continuity.LAST_STEP)
        self.assertEqual(len(self.tts.said), 4)                 # one line for each, nothing more
        self.assertFalse([w for w in self.tts.said if "[" in w or "/" in w])

    def test_a_proposal_is_introduced_on_screen_and_waits(self):
        r = self.hear("start draft memo")
        self.assertEqual(r["opening"], manner.CONFIRM)
        self.assertFalse(r["invitation"])
        self.assertNotIn(manner.CONFIRM, self.tts.said[-1])
        self.assertEqual(self.s.state, V.CONFIRMING)
        self.s.decline()
        self.assertEqual(self.hear("yes")["answer"], conversation.REPLIES["affirm"])
        self.assertEqual(self.s.state, V.IDLE)


class PageTest(unittest.TestCase):
    def test_executing_is_shown_only_around_a_confirmed_request(self):
        self.assertEqual(CORE_CODE.count("ui.executing = !!on;"), 1)
        self.assertNotIn('"executing"', CORE_CODE[CORE_CODE.index("const VOICE_STATES"):CORE_CODE.index("const VOICE_KEYS")])
        self.assertEqual(JS_CODE.count("showExecuting(true)"), 1)
        self.assertRegex(JS_CODE, r"setTimeout\(\(\) => showExecuting\(true\), EXECUTING_AFTER_MS\)")
        self.assertGreaterEqual(int(re.search(r"EXECUTING_AFTER_MS = (\d+)", JS).group(1)), 300)
        uses = [JS_CODE[m.start():m.start() + 130] for m in re.finditer(r"carryingOut\((?!request)", JS_CODE)]
        self.assertEqual(len(uses), 4)
        for use in uses:
            self.assertRegex(use, r"opts\.send|confirm")
        self.assertNotIn("%", re.search(r'executing: "([^"]+)"', JS).group(1))    # no measure is claimed

    def test_it_is_the_one_loop_and_paused_wins(self):
        self.assertEqual(CORE_CODE.count("requestAnimationFrame("), 2)
        seen = CORE_CODE[CORE_CODE.index("function visual()"):][:400]
        self.assertLess(seen.index('return "paused"'), seen.index('return "executing"'))
        for name in ("sweepAcc = (", "stepAcc = (", "goldAcc = ("):
            self.assertEqual(CORE_CODE.count(name), 1, name)      # moved only by the loop
            self.assertGreater(CORE_CODE.index(name), CORE_CODE.index("function tick("))
        self.assertRegex(CSS, r"\.answer \.opening")


class ServerTest(vd.ServerCase):
    def test_typed_and_spoken_get_the_same_manner_and_only_the_final_line_is_said(self):
        self.fakes()
        ids = ("p" * 32, "q" * 32)
        typed = self.api("/api/ask", {"text": FOCUS, "session": ids[0]})
        self.stt.text = FOCUS
        self.step("listen", session=ids[1])
        spoken = self.step("stop", session=ids[1])["answer"]
        for key in ("answer", "opening", "invitation", "speech"):
            self.assertEqual(typed.get(key), spoken.get(key), key)
        self.assertEqual(self.tts.said[-1], spoken["speech"])


@unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
class PresenceBrowserTest(BrowserCase):
    play = live.LiveCoreBrowserTest.play
    seed = live.LiveCoreBrowserTest.seed

    LOOK = r"""
  if (!(await ready())) return fail("ready");
  const look = () => ({ state: b.dataset.state, loop: b.dataset.loop, step: num("step"), tint: b.dataset.tint.split(" ").map(Number),
    sweep: b.dataset.sweep.split(" ").map(Number), word: document.getElementById("activity-word").textContent,
    finite: b.dataset.finite, name: c.getAttribute("aria-label"), frames: num("frames") });
  let release; const slow = () => new Promise((ok) => { release = ok; });
"""

    def test_executing_lasts_exactly_as_long_as_the_request(self):
        self.seed("focused")
        before = self.data_bytes()
        h, _ = self.play(self.LOOK + r"""
  await carryingOut(Promise.resolve({ done: true })); await sleep(600); out.quick = look();   // done at once: never shown
  const work = carryingOut(slow()); await sleep(100); out.early = look();
  await until(() => b.dataset.state === "executing"); const t = num("time"); out.seen = [];
  await until(() => { out.seen.push(look()); return num("time") - t > 5; }, 1500);
  release({ done: true }); await work; out.after = look();
  const t2 = num("time"); await until(() => num("time") - t2 > 3, 900); out.end = look(); done();""", size="1280,800")
        self.assertEqual((h["quick"]["state"], h["early"]["state"]), ("focused", "focused"))
        self.assertEqual({x["state"] for x in h["seen"]}, {"executing"})
        self.assertEqual(h["seen"][-1]["word"], "Executing")
        self.assertIn("Carrying out what you confirmed.", h["seen"][-1]["name"])
        steps = [x["step"] for x in h["seen"]]
        self.assertTrue(all(0 <= s <= 6.284 for s in steps))
        self.assertGreater(steps[-1], steps[0] + 0.8)
        self.assertTrue(any(a == b for a, b in zip(steps[5:], steps[6:])))         # it rests between turns
        blue = [x["tint"][2] - x["tint"][0] for x in h["seen"]]
        self.assertGreater(max(blue), 0.25)
        self.assertLess(min(blue), 0)                                             # gives way to gold
        self.assertLess(max(abs(a - b) for a, b in zip(blue, blue[1:])), 0.25)     # slowly
        self.assertEqual({x["finite"] for x in h["seen"]}, {"true"})
        self.assertEqual((h["after"]["state"], h["end"]["word"]), ("focused", "Idle"))
        self.assertLess(h["end"]["sweep"][0], 0.02)
        self.assertEqual(self.data_bytes(), before)

    def test_executing_is_still_with_reduced_motion_and_never_shown_over_paused(self):
        for state, reduced, want in (("focused", True, "executing"), ("paused", False, "paused")):
            self.make_state(state)
            h, _ = self.play(self.LOOK + r"""
  const work = carryingOut(slow()); await sleep(900); out.a = look(); await sleep(500); out.b = look();
  release({ done: true }); await work; await sleep(200); out.end = look(); done();""", size="600,900", reduced=reduced)
            self.assertEqual(h["a"], h["b"])
            self.assertEqual((h["a"]["state"], h["a"]["loop"]), (want, "still"))
            self.assertEqual(h["end"]["state"], state)

    def test_the_card_shows_the_opening_the_answer_and_the_invitation(self):
        self.seed("focused")
        for size in ("1440,900", "600,900"):
            h, _ = self.play(self.LOOK + r"""
  document.querySelector('.opener[data-overlay="ask"]').click(); await sleep(80);
  const input = document.getElementById("ask-input"), answer = document.getElementById("answer");
  input.value = "what should I focus on today?"; document.getElementById("ask-form").requestSubmit();
  await until(() => !input.disabled && answer.querySelector(".lead"), 600);
  const text = (s) => (answer.querySelector(s) || {}).textContent;
  out.said = [text(".opening"), text(".lead"), text(".invitation")];
  out.order = [...answer.querySelectorAll(".opening, .lead, .invitation")].map((n) => n.className);
  out.wide = document.documentElement.scrollWidth - innerWidth; done();""", size=size)
            self.assertEqual(h["order"], ["opening", "lead", "invitation"])
            self.assertEqual((h["said"][0], h["said"][2]), (manner.STEP, manner.OFFERS["why"]))
            self.assertTrue(h["said"][1].startswith("Focus on "))
            self.assertLessEqual(h["wide"], 0)


if __name__ == "__main__":
    unittest.main()
