"""Voice first: the main screen's microphone, the answer card, the speech controls and the
readable list of questions.

- **Catalogue**: seven groups of plain examples, no placeholder or id, every example really
  understood, and only the short fixed summary ever spoken.
- **Speech controls**: Pause holds the output exactly where it is, only if the output declares
  that it can; Resume goes on from there; Stop ends it. No new voice state, no record touched.
- **Main screen** (KAGUYA_BROWSER_TESTS=1): one bounded push-to-talk request at a time, the
  card for each kind of answer, and the core's look in each state.

Everything uses fake audio and synthetic data; no microphone, speaker, network or real source.
"""

import re
import threading
import time
import unittest
from unittest import mock

from kaguya import ask, conversation, voice as V, voice_avaudio as AA, voice_config as VC
from kaguya.projects import ProjectBook

from . import test_voice_desktop as vd
from .test_desktop_interface import HTML, STATIC
from .test_live_core import CORE_CODE, JS_CODE
from .test_render_study import BROWSER
from .test_voice import FakeInput, FakeOutput, FakeSTT, FakeTTS, VoiceCase
from .test_voice_audio import FakeAudio
from .test_voice_desktop import ANSWER, GREETING, ServerCase
from .test_voice_playback import PlaybackTest as _Playback

GROUPS = ["Focus and priorities", "Projects and progress", "Commitments and blockers",
          "Decisions and evidence", "Sources and permissions", "Secretary actions"]
SUMMARY = ("I can answer questions about your focus, projects, commitments, decisions, blockers, "
           "priorities, sources and current work state. The full list is shown on screen.")
RAW = re.compile(r"[<>|{}\[\]`]|\b(?:id|ID)\b|--\w|\bkaguya [a-z]+|[a-z]+_[a-z]+|/|\\")


class HoldingOutput(FakeOutput):
    """Can hold and go on; ``steps`` records what it was asked to do."""

    capabilities = frozenset({"stop", "pause"})

    def __init__(self, hold=True, go=True):
        super().__init__()
        self.hold, self.go = hold, go

    def _do(self, name, result):
        self.calls.append((name,))
        if isinstance(result, Exception):
            raise result
        return result

    def pause(self):
        return self._do("pause", self.hold)

    def resume(self):
        return self._do("resume", self.go)


class CatalogueTest(VoiceCase):
    def test_six_groups_of_readable_examples(self):
        self.assertEqual([g for g, _, _ in conversation.CATALOGUE], GROUPS)
        for shown in ("What should I focus on today?", "What needs my attention?",
                      "Where are we with a project?", "What changed recently?",
                      "What is blocking this?", "What should I do next?",
                      "What decisions have we made?", "Where did this come from?",
                      "Which sources are approved?", "What do you have access to?",
                      "Acknowledge this reminder", "Pause Secretary Mode"):
            self.assertTrue(any(shown in x for x in conversation.catalogue_lines()), shown)

    def test_no_placeholder_id_path_command_or_internal_name(self):
        r = ask.respond(self.policy, "What questions can you answer?")
        for line in conversation.catalogue_lines() + conversation.catalogue_lines(detailed=True):
            self.assertNotRegex(line, RAW)
        for line in r["context"]:
            self.assertNotRegex(line, RAW)
        self.assertIn(conversation.CATALOGUE_CONFIRM, r["context"] + r["details"])
        self.assertIn("confirm", conversation.CATALOGUE_CONFIRM)

    def test_every_example_is_understood(self):
        before = self.stored_names()
        for group, shown, more in conversation.CATALOGUE:
            for example in shown + more:
                with self.subTest(example=example):
                    r = ask.respond(self.policy, example)
                    self.assertNotIn("I can't answer that", r["answer"])
                    self.assertNotEqual((r["kind"], r["response"]), ("unsupported", "refusal"), r["answer"])
        self.assertEqual(self.stored_names(), before)      # asking changes nothing

    def stored_names(self):
        return {p.name: p.read_bytes() for p in self.data_dir.iterdir()
                if p.is_file() and p.name not in (".lock", "audit.jsonl")}

    def test_only_the_fixed_summary_is_spoken(self):
        self.assertEqual(conversation.SPOKEN["catalogue"], SUMMARY)
        s = self.session()
        self.say(s, "what questions can you answer")
        self.assertEqual(self.tts.said, [SUMMARY])
        for group, shown, more in conversation.CATALOGUE:
            for example in (group,) + tuple(shown) + tuple(more):
                self.assertNotIn(example.rstrip("?"), self.tts.said[0])


class HoldSpeechTest(VoiceCase):
    def speaking(self, **kw):
        out = kw.pop("output", None) or HoldingOutput()
        s = self.session(output=out, tts=FakeTTS(clock=self.clock, seconds=10.0), **kw)
        self.say(s, "Hello, what is your name?")
        self.assertEqual(s.state, V.SPEAKING)
        self.events.clear()
        return s

    def test_pause_holds_the_place_and_resume_goes_on_from_it(self):
        s = self.speaking()
        self.clock.advance(4.0)
        s.pause_speech()
        self.assertEqual((s.state, s.speech_paused, s.speech_position()), (V.SPEAKING, True, 4.0))
        self.clock.advance(60.0)                           # held: time does not count
        self.assertEqual(s.speech_position(), 4.0)
        self.assertEqual(s.speech_progress(0.9), None)     # and no progress is claimed
        s.resume_speech()
        self.assertEqual((s.speech_paused, s.speech_position(), s.ends_in()), (False, 4.0, 6.0))
        self.clock.advance(6.0)
        s.speech_finished()
        self.assertEqual(s.state, V.IDLE)
        self.assertEqual([c[0] for c in self.out.calls][:3], ["start", "pause", "resume"])
        held = [(e["phase"], e.get("reason"), e.get("speaking"), e.get("progress"))
                for e in self.events if e["state"] == V.SPEAKING and e.get("reason") in ("paused", "resumed")]
        self.assertEqual(held, [("progress", "paused", False, 0.4), ("progress", "resumed", True, 0.4)])
        self.assertEqual(len(self.tts.said), 1)            # nothing was said again
        self.assertClean(s)

    def test_pausing_twice_is_once_and_resuming_nothing_is_refused(self):
        s = self.speaking()
        with self.assertRaises(V.VoiceRefused):
            s.resume_speech()
        s.pause_speech()
        s.pause_speech()
        self.assertEqual([c[0] for c in self.out.calls], ["start", "pause"])

    def test_an_output_that_cannot_hold_says_so_and_keeps_speaking(self):
        s = self.speaking(output=FakeOutput())
        self.assertFalse(s.can_pause_speech())
        with self.assertRaises(V.VoiceRefused) as refused:
            s.pause_speech()
        self.assertIn("can't pause", str(refused.exception))
        self.assertTrue(self.out.is_playing())
        self.assertEqual((s.state, s.speech_paused, self.events), (V.SPEAKING, False, []))

    def test_stop_ends_held_speech_at_once(self):
        s = self.speaking()
        s.pause_speech()
        s.interrupt()
        self.assertEqual(s.state, V.IDLE)
        self.assertClean(s)
        with self.assertRaises(V.VoiceRefused):
            s.resume_speech()

    def test_a_pause_left_alone_is_dropped(self):
        s = self.speaking()
        s.pause_speech()
        self.assertEqual(s.ends_in(), V.MAX_HOLD_SECONDS)
        self.clock.advance(V.MAX_HOLD_SECONDS + 1)
        s.expire()
        self.assertEqual((s.state, s.detail), (V.IDLE, "pause_expired"))
        self.assertClean(s)

    def test_a_pause_or_resume_that_fails_ends_speech_and_never_pretends(self):
        for name, out, detail in (("pause", HoldingOutput(hold=V.ProviderFailure("x")), "pause_failed"),
                                  ("resume", HoldingOutput(go=V.ProviderFailure("x")), "resume_failed"),
                                  ("resume", HoldingOutput(go=False), "resume_failed")):
            with self.subTest(detail=detail, name=name):
                s = self.speaking(output=out)
                s.pause_speech()
                if name == "resume":
                    s.resume_speech()
                self.assertEqual((s.state, s.detail), (V.IDLE, detail))
                self.assertIn("screen", VC.RECOVERY[detail])
                self.assertClean(s)

    def test_secretary_mode_paused_ends_held_speech(self):
        s = self.speaking()
        s.pause_speech()
        self.policy.set_secretary_mode(False)
        s.pause()
        self.assertEqual((s.state, s.speech_paused, self.out.is_playing()), (V.PAUSED, False, False))
        self.assertClean(s)

    def test_speech_controls_touch_no_record_and_no_audit(self):
        s = self.speaking()
        before = {p.name: p.read_bytes() for p in self.data_dir.iterdir() if p.is_file()}
        s.pause_speech()
        s.resume_speech()
        s.pause_speech()
        after = {p.name: p.read_bytes() for p in self.data_dir.iterdir() if p.is_file()}
        self.assertEqual(after, before)


class HoldSpeakerTest(_Playback):
    """The real speaker adapter's pause and resume, on the fake AVFoundation runtime."""

    for _name in [n for n in dir(_Playback) if n.startswith("test_")]:
        locals()[_name] = None

    class LongTTS(FakeTTS):
        def synthesize(self, text, max_seconds, profile):   # as many frames as it says it lasts
            speech = super().synthesize(text, max_seconds, profile)
            made = V.Speech(b"\x02\x00" * int(speech.rate * 3), 3.0)
            self.made.append(made)
            return made

    def speak(self):
        s = self.real(stt=FakeSTT(clock=self.clock, text=GREETING), tts=self.LongTTS(clock=self.clock))
        s.start_listening()
        self.audio.feed(0.5)
        return s, s.stop_listening()

    def test_the_player_is_held_in_place_and_finishes_later(self):
        s, _ = self.speak()
        out, length = s.providers.output, s._speech.seconds
        self.clock.advance(length / 2)
        s.pause_speech()
        self.assertFalse(self.audio.players[-1].playing)
        self.clock.advance(length + AA.STALL_SECONDS + 5)   # longer than a stall: not one
        self.assertTrue(out.is_playing())
        s.resume_speech()
        self.assertTrue(out.is_playing())                   # half is still to come
        self.assertEqual(len(self.audio.scheduled), 1)      # the same buffer, not a new one
        self.clock.advance(length / 2 + 0.1)
        self.assertFalse(out.is_playing())
        self.assertEqual(out.failure, "")

    def test_nothing_left_to_hold(self):
        s, _ = self.speak()
        self.clock.advance(s._speech.seconds + 0.1)
        self.assertFalse(s.providers.output.pause())
        self.assertFalse(s.providers.output.resume())


class SpeechStepsTest(ServerCase):
    def spoken(self, output=None):
        self.fakes(output=output or HoldingOutput(), tts=FakeTTS(seconds=30.0))
        self.step("listen")
        return self.step("stop")

    def test_the_reply_says_what_the_controls_may_do_and_when_to_look_again(self):
        r = self.step("tick")
        self.assertEqual((r["speech"], r["ends_in"]), (None, None))        # at rest: nothing to wait for
        self.fakes(output=HoldingOutput(), tts=FakeTTS(seconds=30.0))
        r = self.step("listen")
        self.assertTrue(0 < r["ends_in"] <= V.MAX_LISTEN_SECONDS)
        r = self.step("stop")
        self.assertEqual(r["speech"], {"paused": False, "can_pause": True})
        self.assertTrue(25 < r["ends_in"] <= 30)
        r = self.step("pause")
        self.assertEqual((r["state"], r["speech"]["paused"], r["reason"]), ("speaking", True, "paused"))
        r = self.step("tick")                                              # held speech has not ended
        self.assertEqual((r["state"], r["speech"]["paused"]), ("speaking", True))
        r = self.step("resume")
        self.assertEqual((r["speech"]["paused"], r["reason"]), (False, "resumed"))
        r = self.step("cancel")
        self.assertEqual((r["state"], self.out.playing), ("idle", False))

    def test_an_output_without_pause_explains_and_goes_on(self):
        r = self.spoken(output=FakeOutput())
        self.assertFalse(r["speech"]["can_pause"])
        r = self.step("pause")
        self.assertEqual((r["state"], r["error"]), ("speaking", V.NO_PAUSE))
        self.assertTrue(self.out.playing)

    def test_a_second_listen_never_opens_a_second_session(self):
        self.fakes()
        self.step("listen")
        r = self.step("listen")
        self.assertTrue(r["error"])
        self.assertEqual([c[0] for c in self.inp.calls], ["begin"])

    def test_a_stop_after_the_limit_says_the_limit_was_reached(self):
        self.fakes()
        self.step("listen")
        self.srv.voice.deadline = self.srv.voice.clock() - 1     # the limit passed first
        r = self.step("close")
        if r["message"] is None or r["state"] != "idle":         # the server's own loop won
            self.fail(r)
        self.assertIn(VC.RECOVERY["listening_timeout"], r["message"])
        self.assertEqual((self.stt.heard, self.inp.open), ([], False))

    def test_secretary_mode_off_and_on_again_leaves_voice_usable(self):
        self.spoken()
        self.step("pause")
        self.policy.set_secretary_mode(False)
        r = self.step("tick")
        self.assertEqual((r["state"], self.out.playing), ("paused", False))
        r = self.step("listen")
        self.assertTrue(r["error"])
        self.assertEqual(len([c for c in self.inp.calls if c[0] == "begin"]), 1)   # never opened
        self.policy.set_secretary_mode(True)
        r = self.step("listen")
        self.assertEqual(r["state"], "listening")

    def test_a_pause_from_the_terminal_closes_the_microphone_with_no_page_asking(self):
        self.fakes()
        self.step("listen")
        self.policy.set_secretary_mode(False)
        end = time.time() + 3
        while self.inp.open and time.time() < end:
            time.sleep(0.02)
        self.assertFalse(self.inp.open)
        self.assertEqual(self.stt.heard, [])


class PageStructureTest(unittest.TestCase):
    def test_the_microphone_is_on_the_main_screen_and_named(self):
        controls = HTML[HTML.index('id="voice-controls"'):]
        button = re.search(r'<button class="mic".*?</button>', controls, re.S).group(0)
        for part in ('aria-label="Start listening"', 'aria-describedby="voice-help"', 'type="button"',
                     'aria-pressed="false"', "disabled"):
            self.assertIn(part, button)
        for overlay in ("rail", "sheet", "panel", "ask", "card"):
            start = HTML.index(f'id="{overlay}"')
            self.assertNotIn('id="voice-listen"', HTML[start:HTML.index("</section>", start)])
        self.assertIn('id="voice-state" role="status" aria-live="polite"', HTML)

    def test_one_timer_and_no_repeating_question(self):
        self.assertNotIn("setInterval", JS_CODE)
        self.assertEqual(JS_CODE.count("voiceUi.timer = setTimeout("), 1)
        self.assertNotIn("setTimeout", CORE_CODE[CORE_CODE.index("function present("):])
        self.assertEqual(CORE_CODE.count('addEventListener("kaguya:voice"'), 1)

    def test_the_page_stores_nothing_and_has_no_shortcut_of_its_own(self):
        # the one thing kept for the tab is the server's token, as before
        self.assertEqual(re.findall(r"sessionStorage\.setItem\(([^,]+),", JS_CODE), ['"kaguya-token"'])
        for name in ("localStorage", "indexedDB", "document.cookie", "accessKey"):
            self.assertNotIn(name, JS_CODE)

    def test_reduced_motion_stops_the_microphone_ring(self):
        css = (STATIC / "app.css").read_text()
        reduced = css[css.index("@media (prefers-reduced-motion: reduce)"):]
        self.assertIn("animation", reduced[:600])


COMMON = r"""
  if (!(await ready())) return fail("ready");
  const $ = (id) => document.getElementById(id), listen = $("voice-listen");
  const is = (v) => until(() => b.dataset.voice === v, 750);
  const posts = (x) => performance.getEntriesByType("resource").filter((e) => e.name.includes(x)).length;
  const box = (e) => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom].map(Math.round); };
  const apart = (p, q) => p[2] <= q[0] || q[2] <= p[0] || p[3] <= q[1] || q[3] <= p[1];
  const cardIn = async () => { await until(() => opened("card")); await settled("card"); await sleep(60); };
  const type = async (t) => { if (!opened("ask")) document.querySelector('.opener[data-overlay="ask"]').click();
    $("ask-input").value = t; $("ask-form").requestSubmit(); await sleep(40);
    await until(() => !$("ask-input").disabled); await cardIn(); };
"""


@unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
class MainScreenBrowserTest(vd.PushToTalkBrowserTest):
    for _name in [n for n in dir(vd.PushToTalkBrowserTest) if n.startswith("test_")]:
        locals()[_name] = None

    def begin(self, text=GREETING, output=None, seconds=30.0):
        self.seed("focused")
        self.ready_voice(text)
        self.srv.voice_providers.output = self.out = output or HoldingOutput()
        self.srv.voice_providers.tts = self.tts = FakeTTS(seconds=seconds)

    def run_page(self, script, **kw):
        h, _ = self.play(COMMON + script + "\n  done();", **kw)
        return h

    def test_one_click_from_the_main_screen_and_double_clicks_open_one_session(self):
        self.begin()
        h = self.run_page(r"""
  out.overlays = ["rail", "sheet", "panel", "ask", "card"].filter(opened);
  out.name = listen.getAttribute("aria-label"); out.help = $("voice-help").textContent;
  out.tab = listen.tabIndex; listen.focus(); out.focused = document.activeElement === listen;
  listen.click(); listen.click(); listen.click(); if (!(await is("listening"))) return fail("listening");
  out.listening = [listen.getAttribute("aria-label"), listen.getAttribute("aria-pressed"), $("voice-state").textContent,
    getComputedStyle(listen, "::after").animationName];
  $("voice-cancel").click(); if (!(await is("idle"))) return fail("idle");
  out.after = [listen.getAttribute("aria-label"), listen.getAttribute("aria-pressed"), opened("card")];""")
        self.assertEqual(h["overlays"], [])
        self.assertEqual((h["name"], h["tab"], h["focused"]), ("Start listening", 0, True))
        self.assertRegex(h["help"], r"\w")
        self.assertEqual(h["listening"][:2], ["Stop listening", "true"])
        self.assertIn("Listening", h["listening"][2])
        self.assertEqual(h["listening"][3], "receive")
        self.assertEqual(h["after"], ["Start listening", "false", False])
        self.assertEqual([c[0] for c in self.inp.calls if c[0] == "begin"], ["begin"])
        self.assertEqual((self.stt.heard, self.inp.open), ([], False))     # cancelled: nothing heard

    def test_the_time_limit_answers_what_was_said_without_a_click(self):
        self.begin()
        with mock.patch.object(V, "MAX_LISTEN_SECONDS", 5.0):
            h = self.run_page(r"""
  listen.click(); if (!(await is("listening"))) return fail("listening");
  if (!(await is("speaking"))) return fail("speaking " + $("voice-state").textContent);
  out.ticks = posts("/api/voice/tick"); await cardIn(); out.text = $("answer").innerText;""")
        self.assertIn(ANSWER, h["text"])
        self.assertEqual((h["ticks"], len(self.stt.heard), self.inp.open), (0, 1, False))

    def test_pause_resume_stop_from_the_card(self):
        self.begin()
        h = self.run_page(r"""
  listen.click(); await is("listening"); listen.click(); if (!(await is("speaking"))) return fail("speaking");
  await cardIn(); const n0 = posts("/api/voice/"); await sleep(900); out.asked = posts("/api/voice/") - n0;
  $("speech-pause").focus(); $("speech-pause").click(); if (!(await until(() => !$("speech-resume").hidden))) return fail("resume shown");
  if (!(await until(() => b.dataset.loop === "still"))) return fail("still");
  const f = num("frames"), t = b.dataset.time; await sleep(700);
  out.held = { state: $("speech-state").textContent, said: $("voice-state").textContent, pause: $("speech-pause").hidden,
    stop: !$("speech-stop").hidden, voice: b.dataset.voice, moved: num("frames") - f, time: b.dataset.time === t,
    focus: document.activeElement.id, caption: b.querySelector(".core-word").textContent };
  $("speech-resume").click(); if (!(await until(() => $("speech-resume").hidden && b.dataset.loop === "running"))) return fail("running");
  out.resumed = [$("speech-state").textContent, $("voice-state").textContent];
  $("speech-stop").click(); if (!(await is("idle"))) return fail("idle");
  await until(() => !$("speech-again").hidden);
  out.stopped = [$("speech-stop").hidden && $("speech-pause").hidden && $("speech-mute").hidden, opened("card"),
    $("answer").innerText.includes("Kaguya")];""")
        self.assertEqual(h["asked"], 0)                    # speaking: nothing is polled
        held = h["held"]
        self.assertEqual((held["state"], held["said"], held["pause"], held["stop"], held["voice"], held["time"]),
                         ("Speech paused", "Speech paused.", True, True, "speaking", True))
        self.assertLessEqual(held["moved"], 1)
        self.assertEqual((held["focus"], held["caption"]), ("speech-resume", "Speech paused"))
        self.assertEqual(h["resumed"], ["Speaking", "Speech resumed."])
        self.assertEqual(h["stopped"], [True, True, True])   # the answer stays to be read
        self.assertEqual([c[0] for c in self.out.calls][:3], ["start", "pause", "resume"])
        self.assertFalse(self.out.playing)

    def test_no_pause_button_where_the_output_cannot_hold_and_closing_stops_speech(self):
        self.begin(output=FakeOutput())
        h = self.run_page(r"""
  listen.click(); await is("listening"); listen.click(); if (!(await is("speaking"))) return fail("speaking");
  await cardIn(); out.shown = [$("speech-pause").hidden, $("speech-stop").hidden, $("speech-limit").hidden, $("speech-limit").textContent];
  document.querySelector('[data-close="card"]').click(); if (!(await is("idle"))) return fail("idle");
  out.open = opened("card");""")
        self.assertEqual(h["shown"][:3], [True, False, False])
        self.assertIn("can't pause", h["shown"][3])
        self.assertFalse(h["open"])
        self.assertFalse(self.out.playing)

    def test_the_card_for_each_kind_of_answer(self):
        self.begin()
        for name in ("Garden", "Archive"):
            ProjectBook(self.policy).add(name, [self.source.id])
        kinds = {"Conversational": "Hello, what is your name?", "Grounded": "What should I focus on today?",
                 "Clarification": "Where are we with a project?", "Refusal": "delete all my files",
                 "Proposal": "pause secretary mode"}
        h = self.run_page("  out.kinds = {};\n" + "".join(
            f"""  await type({text!r}); await until(() => !["thinking"].includes(b.dataset.voice)); await sleep(80);
  out.kinds[{kind!r}] = {{ kind: $("answer-kind").textContent, text: $("answer").innerText, all: $("answer").textContent,
    buttons: [...$("answer").querySelectorAll("button")].map((x) => x.textContent), apart: apart(box($("card")), box($("voice-controls"))),
    confirm: ["voice-confirm-yes", "voice-confirm-no"].map((x) => !!$(x).offsetParent) }};
""" for kind, text in kinds.items()))
        for kind, text in kinds.items():
            with self.subTest(kind=kind):
                got = h["kinds"][kind]
                self.assertEqual(got["kind"], kind)
                self.assertIn(text, got["text"])           # the question and its answer
                self.assertTrue(got["apart"])              # never over the microphone
                self.assertNotRegex(got["all"], r"kaguya [a-z]+ |--yes")
        self.assertIn("Details", h["kinds"]["Grounded"]["buttons"])
        self.assertIn("Evidence (1)", h["kinds"]["Grounded"]["buttons"])
        for kind in kinds:                                 # Yes and No in view, for a proposal only
            self.assertEqual(h["kinds"][kind]["confirm"], [kind == "Proposal"] * 2, kind)
        self.assertTrue(self.policy.secretary_mode)        # a proposal does nothing

    def test_a_typed_proposal_is_done_only_after_confirming_it_here(self):
        self.begin()
        h = self.run_page(r"""
  await type("pause secretary mode");
  if (!(await until(() => $("voice-confirm-yes").offsetParent))) return fail("confirm");
  out.before = b.dataset.state; out.focus = document.activeElement.id; $("voice-confirm-yes").click();
  if (!(await until(() => b.dataset.state === "paused"))) return fail("paused");""")
        self.assertNotEqual(h["before"], "paused")
        self.assertNotEqual(h["focus"], "voice-confirm-yes")   # Enter, after typing, confirms nothing
        self.assertFalse(self.policy.secretary_mode)

    def test_details_and_evidence_open_and_a_long_answer_scrolls_inside(self):
        self.begin()
        for size in ("1280,800", "600,900"):
            with self.subTest(size=size):
                h = self.run_page(r"""
  await type("What questions can you answer?");
  const more = [...$("answer").querySelectorAll("button")].find((x) => x.textContent === "Show detailed examples");
  out.before = [more.getAttribute("aria-expanded"), $("answer").innerText.includes("Is this project on track?")];
  out.groups = [...$("answer").querySelectorAll(".examples")].filter((x) => x.offsetParent).map((x) => x.getAttribute("aria-label"));
  out.primary = $("answer").innerText;
  more.focus(); more.click(); await sleep(80);
  out.after = [more.getAttribute("aria-expanded"), $("answer").innerText.includes("Is this project on track?")];
  const s = $("card-body"), cd = box($("card"));
  out.scroll = [s.scrollHeight > s.clientHeight, s.tabIndex]; s.scrollTop = 9999; await sleep(50); out.top = s.scrollTop;
  out.nested = [...s.querySelectorAll("*")].filter((x) => /auto|scroll/.test(getComputedStyle(x).overflowY) && x.scrollHeight > x.clientHeight + 1).length;
  const close = box(document.querySelector('[data-close="card"]'));
  out.inside = [cd[0] >= 0, cd[1] >= 50, cd[2] <= innerWidth, cd[3] <= innerHeight, close[1] >= cd[1], close[3] <= cd[3]];
  out.share = (cd[3] - cd[1]) / innerHeight; out.apart = apart(cd, box($("voice-controls")));
  out.wide = document.documentElement.scrollWidth <= innerWidth;""", size=size)
                self.assertEqual((h["before"], h["after"]), (["false", False], ["true", True]))
                self.assertEqual(h["groups"], GROUPS)
                self.assertNotRegex(h["primary"], r"[<>|]")
                self.assertEqual(h["scroll"], [True, 0])
                self.assertGreater(h["top"], 0)
                self.assertEqual(h["nested"], 0)           # no scroll trap inside the card
                self.assertTrue(all(h["inside"]), h["inside"])
                self.assertTrue(h["apart"] and h["wide"])
                self.assertLess(h["share"], 0.7)           # the core still shows

    def test_a_refusal_of_readiness_is_named_and_opens_nothing(self):
        self.seed("paused")
        h = self.run_page(r"""
  out.off = [listen.disabled, $("voice-help").textContent, $("voice-note").textContent, getComputedStyle(listen).borderStyle];
  listen.click(); await sleep(300); out.posts = posts("/api/voice/"); out.loop = b.dataset.loop;""")
        self.assertTrue(h["off"][0])
        self.assertRegex(h["off"][1], r"\w+ \w+")          # why, for assistive technology
        self.assertTrue(h["off"][2])                       # and on screen, not colour alone
        self.assertEqual((h["off"][3], h["posts"], h["loop"]), ("dashed", 0, "still"))

    def test_reduced_motion_keeps_every_control_and_no_ring(self):
        self.begin()
        h = self.run_page(r"""
  listen.click(); if (!(await is("listening"))) return fail("listening"); await sleep(100);
  out.ring = document.getAnimations().filter((a) => a.playState === "running").length;
  listen.click(); if (!(await is("speaking"))) return fail("speaking"); await cardIn();
  $("speech-pause").click(); await until(() => !$("speech-resume").hidden); out.loop = b.dataset.loop;
  $("speech-resume").click(); await until(() => $("speech-resume").hidden);
  $("speech-stop").click(); out.idle = await is("idle");""", reduced=True)
        self.assertEqual((h["ring"], h["loop"], h["idle"]), (0, "still", True))

    def test_closing_the_page_while_paused_stops_speech_and_keeps_nothing(self):
        self.begin()
        before = {p.name: p.read_bytes() for p in self.data_dir.iterdir()
                  if p.is_file() and p.name not in (".lock", "audit.jsonl")}
        self.run_page(r"""
  listen.click(); await is("listening"); listen.click(); if (!(await is("speaking"))) return fail("speaking");
  await cardIn(); $("speech-pause").click(); await until(() => !$("speech-resume").hidden);
  window.dispatchEvent(new PageTransitionEvent("pagehide")); await sleep(400);""")
        self.assertFalse(self.out.playing)
        self.assertTrue(all(c.discarded for c in self.inp.clips + self.tts.made))
        after = {p.name: p.read_bytes() for p in self.data_dir.iterdir()
                 if p.is_file() and p.name not in (".lock", "audit.jsonl")}
        self.assertEqual({k for k in after if after[k] != before.get(k)}, set())
        self.assertNotIn(b"what is your name", (self.data_dir / "audit.jsonl").read_bytes())


if __name__ == "__main__":
    unittest.main()
