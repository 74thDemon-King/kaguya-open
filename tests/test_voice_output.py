"""Input and output are separate: a typed question is answered aloud like a spoken one.

- **Server**: the answer comes back first with an id, or with one calm sentence when nothing can
  be spoken; ``say`` speaks the server's own checked line by that id, never words from the page.
- **Page** (KAGUYA_BROWSER_TESTS=1): the card for both kinds of input, Mute, Stop, Pause, Resume
  and Speak again, the passing notice, the core's speaking look, and where Privacy went.

Fake audio and synthetic data only; no microphone, speaker, network or real source.
"""

import re
import threading
import time
import unittest

from kaguya import conversation, voice as V, voice_config as VC
from kaguya.projects import ProjectBook

from . import test_voice_desktop as vd
from .test_desktop_interface import HTML, STATIC
from .test_live_core import CORE_CODE, JS_CODE
from .test_render_study import BROWSER
from .test_voice import FakeOutput, FakeTTS
from .test_voice_desktop import ANSWER, GREETING, ServerCase
from .test_voice_first import COMMON, HoldingOutput

CALM = "Voice output is unavailable; the answer is shown here."
UNSPOKEN = re.compile(r"[<>|{}\[\]`]|--\w|\bkaguya [a-z]+|https?:|\w+_\w+|\w/\w|~|\\")


class Unready(FakeOutput):
    def available(self):
        return V.Availability(False, "fake not ready")


class TypedSpeechTest(ServerCase):
    def setUp(self):
        super().setUp()
        self.fakes(output=HoldingOutput(), tts=FakeTTS(seconds=30.0))

    def ask(self, text, session="page"):
        return self.api("/api/ask", {"text": text, "session": session})

    def test_a_typed_answer_is_spoken_without_a_microphone(self):
        a = self.ask("Hello, what is your name?")
        self.assertEqual((a["voice"]["message"], self.tts.said), ("", []))   # shown first
        r = self.step("say", id=a["voice"]["id"])
        self.assertEqual((r["state"], r["spoken"], self.states(r)[-2:]), ("speaking", True, ["thinking", "speaking"]))
        self.assertEqual(self.tts.said, [ANSWER])
        self.assertEqual(self.inp.calls, [])

    def test_typed_and_spoken_give_the_same_line(self):
        for text in ("Hello, what is your name?", "What should I focus on today?",
                     "what questions can you answer", "delete all my files", "Pause Secretary Mode"):
            with self.subTest(text=text):
                self.stt.text = text
                self.tts.said.clear()
                self.step("say", id=self.ask(text)["voice"]["id"])
                self.step("cancel")
                self.step("listen")
                self.step("close")
                r = self.step("stop", show_first=True)
                self.assertEqual((r["state"], r["spoken"], len(self.tts.said)), ("thinking", False, 1))
                self.step("say", id=r["answer"]["voice"]["id"])
                self.step("cancel")
                self.assertEqual(len(self.tts.said), 2)
                self.assertEqual(self.tts.said[0], self.tts.said[1])
                self.assertNotRegex(self.tts.said[0], UNSPOKEN)

    def test_only_the_line_is_spoken_never_the_rest_of_the_answer(self):
        a = self.ask("What questions can you answer?")
        self.step("say", id=a["voice"]["id"])
        self.assertEqual(self.tts.said, [conversation.SPOKEN["catalogue"]])
        self.step("cancel")
        a = self.ask("What should I focus on today?")
        self.step("say", id=a["voice"]["id"])
        for line in a["details"] + [e.get("ref", "") for e in a.get("evidence", []) if isinstance(e, dict)]:
            if line:
                self.assertNotIn(line, self.tts.said[-1])

    def test_words_from_the_page_and_old_ids_are_never_spoken(self):
        old = self.ask("Hello, what is your name?")["voice"]["id"]
        new = self.ask("What should I focus on today?")["voice"]["id"]
        for body in ({"id": old}, {}, {"text": "Say this"}, {"id": None, "text": "Say this"}):
            r = self.step("say", **body)
            self.assertIn("still shown", r["error"])
        self.assertEqual(self.tts.said, [])
        self.assertTrue(self.step("say", id=new, text="Say this")["spoken"])
        self.assertNotIn("Say this", self.tts.said)

    def test_speak_again_replays_the_same_line_and_asks_nothing_again(self):
        a = self.ask("Pause Secretary Mode")
        r = self.step("say", id=a["voice"]["id"])
        self.assertTrue(r["pending"])
        self.step("cancel")
        r = self.step("say", id=a["voice"]["id"], again=True)
        self.assertEqual((r["state"], r["pending"]), ("speaking", None))
        self.assertEqual(self.tts.said[0], self.tts.said[1])
        self.assertTrue(self.policy.secretary_mode)       # said twice, done never

    def test_the_line_is_forgotten_with_its_page(self):
        a = self.ask("Hello, what is your name?")
        self.api("/api/ask/close", {"session": "another"})
        self.assertIsNotNone(self.srv.line)
        self.api("/api/ask/close", {"session": "page"})
        self.assertIsNone(self.srv.line)
        self.assertTrue(self.step("say", id=a["voice"]["id"])["error"])

    def test_without_speech_the_answer_is_whole_and_the_sentence_calm(self):
        self.srv.voice_providers.output = Unready()
        a = self.ask("Hello, what is your name?")
        self.assertEqual((a["answer"], a["voice"]), (ANSWER, {"id": None, "message": CALM}))
        self.srv.voice_providers = None                   # voice switched off in settings
        a = self.ask("Hello, what is your name?")
        self.assertEqual(a["answer"], ANSWER)
        self.assertEqual(a["voice"], {"id": None, "message": CALM + " Voice is off."})
        self.assertEqual(self.tts.said, [])

    def test_paused_secretary_mode_speaks_nothing(self):
        a = self.ask("Hello, what is your name?")
        self.policy.set_secretary_mode(False)
        r = self.step("say", id=a["voice"]["id"])
        self.assertTrue(r["error"])
        self.assertIsNone(self.ask("Hello, what is your name?")["voice"]["id"])
        self.assertEqual(self.tts.said, [])

    def test_a_failure_to_speak_is_tried_once_and_settles(self):
        self.srv.voice_providers.tts = self.tts = FakeTTS(fail=V.ProviderFailure("x"))
        a = self.ask("Hello, what is your name?")
        r = self.step("say", id=a["voice"]["id"])
        self.assertEqual((r["state"], r["reason"], len(self.tts.said)), ("idle", "speech_failed", 1))
        self.assertIn("screen", r["message"])

    def test_a_mute_while_the_speech_is_made_means_it_is_never_played(self):
        making, go = threading.Event(), threading.Event()
        self.srv.voice_providers.tts = FakeTTS(misbehave=lambda: (making.set(), go.wait(5)))
        a = self.ask("Hello, what is your name?")
        said = {}
        t = threading.Thread(target=lambda: said.update(self.step("say", id=a["voice"]["id"])))
        t.start()
        self.assertTrue(making.wait(5))
        c = threading.Thread(target=lambda: self.step("cancel"))
        c.start()
        end = time.time() + 5
        while not self.srv.voice.hush and time.time() < end:
            time.sleep(0.005)
        go.set()
        t.join(5)
        c.join(5)
        self.assertEqual([x for x in self.out.calls if x[0] == "start"], [])
        self.assertEqual((said["state"], said["spoken"], self.out.playing), ("idle", False, False))
        self.assertTrue(self.step("say", id=a["voice"]["id"], again=True)["spoken"])   # the mute was for once

    def test_speech_stores_nothing_and_a_waiting_answer_ends_by_itself(self):
        before, audit = self.stored(), (self.data_dir / "audit.jsonl").read_bytes()
        a = self.ask("Hello, what is your name?")
        self.step("say", id=a["voice"]["id"])
        self.step("cancel")
        self.assertEqual(self.stored(), before)
        added = (self.data_dir / "audit.jsonl").read_bytes()[len(audit):]
        for words in (b"what is your name", ANSWER.encode()):
            self.assertNotIn(words, added)
        self.step("listen")
        self.step("close")
        self.step("stop", show_first=True)
        s = self.srv.voice
        s.deadline = s.clock() - 1
        r = self.step("tick")
        self.assertEqual((r["state"], s._line), ("idle", None))


class MainScreenStructureTest(unittest.TestCase):
    def test_the_favicon_is_the_local_core_mark(self):
        icons = re.findall(r'<link[^>]*rel="[^"]*icon[^"]*"[^>]*>', HTML)
        self.assertEqual(icons, ['<link rel="icon" href="/static/core-mark.svg">'])
        for name in ("index.html", "app.js", "app.css"):
            self.assertNotIn("presence.svg", (STATIC / name).read_text())
        mark = (STATIC / "core-mark.svg").read_text()
        self.assertEqual(re.findall(r"https?://[^\"' >]+", mark), ["http://www.w3.org/2000/svg"])
        for no in ("<image", "<script", "href", "data:"):
            self.assertNotIn(no, mark)

    def test_the_turning_help_is_for_assistive_technology_and_in_views(self):
        self.assertIn('class: "core-hint sr-only", id: "core-hint"', JS_CODE)
        rail = HTML[HTML.index('id="rail"'):]
        self.assertRegex(rail[:rail.index("</section>") if "</section>" in rail else None],
                         r"(?s)[Dd]rag.*arrow keys.*Home")
        self.assertIn('"Home"', CORE_CODE)

    def test_notices_have_one_timer_and_problems_none(self):
        self.assertIn("NOTICE_MS = 3000", JS_CODE)
        self.assertIn('VOICE_PASSING = ["cancelled", "interrupted", "resumed"]', JS_CODE)
        self.assertEqual(JS_CODE.count("passNotice()"), 2)       # its definition and one call
        hide = JS_CODE[JS_CODE.index('"pagehide"'):]
        self.assertIn("clearNotice();", hide[:200])

    def test_the_speaking_look_is_bounded_and_uses_the_one_loop(self):
        value = lambda n: float(re.search(rf"\b{n} = ([\d.]+)", CORE_CODE).group(1))
        self.assertLess(value("TINT_HOLD") + value("TINT_VOICE"), 0.5)    # a shift, never a recolouring
        self.assertLess(value("SPEAK_STIR"), 0.02)
        self.assertIn("SPEAK_STIR * look.speak * speech.env", CORE_CODE)
        self.assertEqual(CORE_CODE.count('addEventListener("kaguya:voice"'), 1)

    def test_the_page_sends_an_id_never_words(self):
        self.assertIn('voiceStep("say", { id, again: !!again })', JS_CODE)
        self.assertEqual(JS_CODE.count('voiceStep("say"'), 1)


@unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
class VoiceOutputBrowserTest(vd.PushToTalkBrowserTest):
    for _name in [n for n in dir(vd.PushToTalkBrowserTest) if n.startswith("test_")]:
        locals()[_name] = None

    def begin(self, text=GREETING, output=None, tts=None):
        self.seed("focused")
        self.ready_voice(text)
        self.srv.voice = None                              # a new session, with these fakes
        self.srv.voice_providers.output = self.out = output or HoldingOutput()
        self.srv.voice_providers.tts = self.tts = tts or FakeTTS(seconds=30.0)

    def run_page(self, script, **kw):
        h, _ = self.play(COMMON + r"""
  const shown = (id) => !!$(id).offsetParent, note = () => $("voice-state").textContent;
""" + script + "\n  done();", **kw)
        return h

    def test_typed_question_shows_its_card_and_is_spoken(self):
        self.begin()
        for size in ("1440,900", "1280,800", "600,900"):
            with self.subTest(size=size):
                self.tts.said.clear()
                h = self.run_page(r"""
  await type("Hello, what is your name?"); if (!(await is("speaking"))) return fail("speaking " + note());
  await sleep(120); const cd = box($("card")), sp = box($("speech-controls"));
  out.card = [opened("card"), $("answer").innerText, b.dataset.voice, b.querySelector(".core-word").textContent];
  out.controls = ["speech-pause", "speech-stop", "speech-mute", "speech-again", "speech-resume"].map(shown);
  out.inside = sp[1] >= cd[1] && sp[3] <= cd[3] && cd[3] <= innerHeight && sp[2] <= innerWidth;
  $("speech-stop").click(); out.stopped = await is("idle"); await sleep(80);
  out.after = [opened("card"), shown("speech-again"), shown("speech-stop")];""", size=size)
                self.assertTrue(h["card"][0])
                self.assertIn(ANSWER, h["card"][1])
                self.assertEqual(h["card"][2:], ["speaking", "Speaking"])
                self.assertEqual(h["controls"], [True, True, True, False, False])
                self.assertTrue(h["inside"])
                self.assertEqual((h["stopped"], h["after"]), (True, [True, True, False]))
                self.assertEqual(self.tts.said, [ANSWER])
                self.assertEqual([c for c in self.inp.calls if c[0] == "begin"], [])

    def test_mute_then_speak_again(self):
        self.begin()
        h = self.run_page(r"""
  await type("Hello, what is your name?"); if (!(await is("speaking"))) return fail("speaking");
  $("speech-mute").focus(); $("speech-mute").click(); if (!(await is("idle"))) return fail("idle");
  await sleep(80); out.muted = [$("speech-state").textContent, shown("speech-again"), shown("speech-mute"), document.activeElement.id,
    $("answer").innerText.includes("Kaguya")];
  $("speech-again").click(); $("speech-again").click(); if (!(await is("speaking"))) return fail("again");
  out.again = [shown("speech-mute"), shown("speech-again")];
  $("speech-stop").click(); await is("idle");""")
        self.assertEqual(h["muted"], ["Muted", True, False, "speech-again", True])
        self.assertEqual(h["again"], [True, False])
        self.assertEqual(self.tts.said, [ANSWER] * 2)      # a double click is one replay
        self.assertFalse(self.out.playing)

    def test_mute_before_anything_is_heard(self):
        self.begin(tts=FakeTTS(seconds=30.0, misbehave=lambda: time.sleep(0.8)))
        h = self.run_page(r"""
  $("ask-input").value = "Hello, what is your name?"; document.querySelector('.opener[data-overlay="ask"]').click();
  $("ask-form").requestSubmit(); if (!(await until(() => shown("speech-mute"), 750))) return fail("mute offered");
  out.before = $("speech-state").textContent; $("speech-mute").click(); out.at = $("speech-state").textContent;
  await sleep(1500); out.after = [b.dataset.voice, $("speech-state").textContent, shown("speech-again"), opened("card")];""")
        self.assertEqual((h["before"], h["at"]), ("About to speak", "Muted"))
        self.assertEqual(h["after"], ["idle", "Muted", True, True])
        self.assertEqual([c for c in self.out.calls if c[0] == "start"], [])

    def test_without_voice_output_the_answer_stays_and_nothing_is_retried(self):
        for name, output, tts in (("not ready", Unready(), None),
                                  ("fails", None, FakeTTS(fail=V.ProviderFailure("x")))):
            with self.subTest(name=name):
                self.begin(output=output, tts=tts)
                h = self.run_page(r"""
  await type("Hello, what is your name?"); await until(() => shown("speech-limit")); await sleep(1900);
  out.text = $("answer").innerText; out.limit = $("speech-limit").textContent; out.says = posts("/api/voice/say");
  out.tone = $("voice-controls").dataset.tone || ""; out.controls = ["speech-pause", "speech-stop", "speech-mute"].map(shown);
  out.voice = b.dataset.voice; out.status = $("ask-status").textContent; await sleep(700); out.later = posts("/api/voice/say");""")
                self.assertIn(ANSWER, h["text"])
                self.assertEqual((h["limit"], h["tone"], h["voice"]), (CALM, "", "idle"))
                self.assertEqual(h["controls"], [False] * 3)
                self.assertEqual(h["says"], 0 if output else 1)
                self.assertEqual(h["later"], h["says"])
                self.assertIn("Answer ready", h["status"])

    NOTICE = r"""
  const n = $("voice-state"), texts = [];
  await type("Hello, what is your name?"); if (!(await is("speaking"))) return fail("speaking");
  new MutationObserver(() => { if (n.textContent) texts.push(n.textContent); }).observe(n, { childList: true, characterData: true, subtree: true });
  const t0 = performance.now(); $("speech-stop").click(); if (!(await until(() => /topped/.test(n.textContent)))) return fail("notice");
  out.quick = performance.now() - t0; const t1 = performance.now(); out.height = n.getBoundingClientRect().height;
  let faded = false; while (n.textContent && performance.now() - t1 < 6000) { faded = faded || n.classList.contains("leaving"); await sleep(20); }
  out.lasted = performance.now() - t1; out.faded = faded;
  out.gone = [n.textContent, n.classList.contains("leaving"), document.body.dataset.said, n.getBoundingClientRect().height]; out.texts = texts;"""

    def test_the_stopped_notice_passes(self):
        for reduced in (False, True):
            with self.subTest(reduced=reduced):
                self.begin()
                h = self.run_page(self.NOTICE, reduced=reduced)
                self.assertLess(h["quick"], 1500)
                self.assertGreater(h["height"], 0)
                self.assertTrue(2800 <= h["lasted"] <= 4600, h["lasted"])
                self.assertEqual(h["faded"], not reduced)
                self.assertEqual(h["gone"][:3], ["", False, "false"])
                self.assertEqual(h["gone"][3], 0)          # out of the layout
                self.assertEqual(len(h["texts"]), 1, h["texts"])   # announced once

    def test_a_new_status_replaces_a_notice_and_a_problem_stays(self):
        self.begin()
        h = self.run_page(r"""
  await type("Hello, what is your name?"); if (!(await is("speaking"))) return fail("speaking");
  $("speech-stop").click(); await until(() => /topped/.test(note())); await sleep(1500);
  listen.click(); if (!(await is("listening"))) return fail("listening"); await sleep(2600); out.listening = note();
  const real = window.fetch; window.fetch = (u, o) => (String(u).includes("/api/voice/") ? Promise.reject(new TypeError("gone")) : real(u, o));
  listen.click(); await until(() => /could not be reached/.test(note())); await sleep(4000);
  out.lost = [note(), $("voice-controls").dataset.tone, b.dataset.voice, listen.getAttribute("aria-label")];
  window.fetch = real;""")
        self.assertIn("Listening", h["listening"])
        self.assertIn("could not be reached", h["lost"][0])
        self.assertEqual(h["lost"][1:], ["error", "idle", "Start listening"])

    def test_a_proposal_waits_for_the_button_whatever_is_said(self):
        self.begin()
        h = self.run_page(r"""
  await type("pause secretary mode"); if (!(await is("speaking"))) return fail("speaking");
  await until(() => shown("voice-confirm-yes")); $("speech-mute").click(); await is("idle"); await sleep(100);
  out.muted = [shown("voice-confirm-yes"), shown("voice-confirm-no"), document.body.dataset.state];
  $("voice-confirm-no").click(); await until(() => !shown("voice-confirm-yes"));
  out.no = [$("card-note").textContent, b.dataset.state]; await sleep(3600); out.kept = $("card-note").textContent;""")
        self.assertEqual(h["muted"][:2], [True, True])
        self.assertEqual(h["no"][0], "Declined. Nothing was done.")
        self.assertEqual(h["kept"], h["no"][0])            # a result is not a passing notice
        self.assertTrue(self.policy.secretary_mode)
        self.assertEqual(len(self.tts.said), 1)

    def test_a_spoken_proposal_is_confirmed_on_the_card(self):
        self.begin(text="pause secretary mode", output=vd.EndsOutput(plays=1), tts=FakeTTS(seconds=0.4))
        h = self.run_page(r"""
  listen.click(); await is("listening"); listen.click(); if (!(await is("confirming"))) return fail("confirming " + b.dataset.voice);
  await sleep(80); out.at = [shown("voice-confirm-yes"), document.body.dataset.state, document.activeElement.id];
  $("voice-confirm-yes").click(); out.done = await until(() => b.dataset.state === "paused");
  await until(() => b.dataset.loop === "still"); out.loop = b.dataset.loop;""")
        self.assertTrue(h["at"][0])
        self.assertEqual((h["done"], h["loop"]), (True, "still"))
        self.assertFalse(self.policy.secretary_mode)

    def test_typing_while_listening_closes_the_microphone(self):
        self.begin()
        self.run_page(r"""
  listen.click(); if (!(await is("listening"))) return fail("listening");
  await type("What questions can you answer?"); if (!(await is("speaking"))) return fail("speaking");
  $("speech-stop").click(); await is("idle");""")
        self.assertEqual((self.stt.heard, self.inp.open), ([], False))
        self.assertEqual(self.tts.said, [conversation.SPOKEN["catalogue"]])

    def test_closing_the_card_or_the_page_ends_typed_speech(self):
        self.begin()
        self.run_page(r"""
  await type("Hello, what is your name?"); if (!(await is("speaking"))) return fail("speaking");
  document.querySelector('[data-close="card"]').click(); if (!(await is("idle"))) return fail("idle");
  await type("Hello, what is your name?"); if (!(await is("speaking"))) return fail("speaking 2");
  window.dispatchEvent(new PageTransitionEvent("pagehide")); await sleep(400);""")
        self.assertFalse(self.out.playing)
        self.assertIsNone(self.srv.line)
        self.assertTrue(all(c.discarded for c in self.tts.made))

    def test_reduced_motion_speaks_with_a_still_core(self):
        self.begin()
        h = self.run_page(r"""
  await type("Hello, what is your name?"); if (!(await is("speaking"))) return fail("speaking");
  await sleep(300); const f = num("frames"); await sleep(600);
  out.still = [b.dataset.loop, num("frames") - f, b.querySelector(".core-word").textContent, shown("speech-stop")];
  $("speech-stop").click(); await is("idle");""", reduced=True)
        self.assertEqual((h["still"][0], h["still"][2], h["still"][3]), ("still", "Speaking", True))
        self.assertLessEqual(h["still"][1], 1)

    def test_privacy_is_reached_from_secretary_mode_and_from_views(self):
        self.begin()
        h = self.run_page(r"""
  out.bar = [...document.querySelectorAll(".topbar-tools button")].filter((x) => x.offsetParent).map((x) => x.textContent.trim());
  const hint = $("core-hint"), r = hint.getBoundingClientRect(); out.hint = [r.width <= 1 && r.height <= 1, hint.textContent.includes("Home")];
  $("mode-toggle").click(); if (!(await until(() => shown("mode-privacy")))) return fail("question");
  $("mode-privacy").focus(); $("mode-privacy").click(); await settled("panel");
  out.mode = [opened("panel"), $("mode-confirm").hidden, document.body.dataset.state]; out.prepared = posts("/api/action");
  document.querySelector('[data-close="panel"]').click(); await sleep(300); out.back = document.activeElement.id;
  document.querySelector('.opener[data-overlay="rail"]').click(); await settled("rail");
  document.querySelector(".rail-privacy").click(); await settled("panel"); out.views = opened("panel");
  out.posts = posts("/api/action") - out.prepared;""")
        self.assertFalse([t for t in h["bar"] if "Privacy" in t], h["bar"])
        self.assertEqual(h["hint"], [True, True])
        self.assertEqual(h["back"], "mode-toggle")         # focus returns to the control it came from
        self.assertEqual((h["mode"][:2], h["views"], h["posts"]), ([True, True], True, 0))
        self.assertTrue(self.policy.secretary_mode)


if __name__ == "__main__":
    unittest.main()
