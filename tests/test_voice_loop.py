"""The whole voice loop, end to end, with synthetic devices only.

microphone (fake) -> close -> transcript (fake) -> the real Ask -> the real spoken_text ->
speech (fake) -> speaker (fake), through the real desktop server and, with
KAGUYA_BROWSER_TESTS=1, the real page and core. No device, runtime or model is touched.
These tests are about what earlier ones did not check: that each state lasts as long as the
work it names, and that nothing stays open when a page, a model or a device goes away.
"""

import http.client
import json
import threading
import time
import unittest
from unittest import mock

from kaguya import ask, conversation, model_policy as mpol, voice as V, voice_config as VC
from kaguya.audit import EventType
from kaguya_desktop import server as desktop

from . import test_live_core as live, test_voice_desktop as vd
from .test_model import Fake, reply
from .test_natural_conversation import NaturalCase
from .sample_projects import TODAY
from .test_render_study import BROWSER
from .test_voice import FakeInput, FakeOutput, FakeSTT, FakeTTS, VoiceCase

GREETING, ANSWER = vd.GREETING, vd.ANSWER


def wait_for(check, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


# --- the session: closing the microphone, then answering ----------------------------------------

class TwoStepTest(VoiceCase):
    def test_thinking_starts_when_the_microphone_closes_before_anything_is_transcribed(self):
        s = self.session()
        s.start_listening()
        self.assertEqual(s.close_microphone(), V.THINKING)
        self.assertFalse(self.inp.is_open())
        self.assertEqual((self.stt.heard, self.tts.said), ([], []))
        [clip] = self.inp.clips
        self.assertFalse(clip.discarded)                 # waiting in memory, for one step only
        self.assertEqual(self.pairs()[-1], (V.LISTENING, V.THINKING))
        self.assertTrue(s.stop_listening()["spoken"])
        self.assertTrue(clip.discarded)
        self.assertEqual(len(self.stt.heard), 1)

    def test_the_two_steps_and_the_one_step_give_the_same_events_and_words(self):
        seen = []
        for split in (False, True):
            del self.events[:]
            s = self.session()
            s.start_listening()
            if split:
                s.close_microphone()
            s.stop_listening()
            s.speech_finished()
            seen.append(([(e["state"], e["phase"], e.get("reason")) for e in self.events],
                         list(self.tts.said)))
            s.end()
        self.assertEqual(seen[0], seen[1])

    def test_a_held_utterance_is_dropped_by_cancel_pause_end_and_time(self):
        def late(s):
            self.clock.advance(V.HOLD_SECONDS + 0.1)
            s.expire()
        for name, end, state in (("cancel", lambda s: s.cancel(), V.IDLE),
                                 ("pause", lambda s: s.pause(), V.PAUSED),
                                 ("end", lambda s: s.end(), None), ("time", late, V.IDLE)):
            with self.subTest(name):
                s = self.session()
                s.start_listening()
                s.close_microphone()
                end(s)
                if state:
                    self.assertEqual(s.state, state)
                self.assertTrue(all(c.discarded for c in self.inp.clips))
                self.assertIsNone(s._clip)
                self.assertEqual((self.stt.heard, self.tts.said), ([], []))
                with self.assertRaises(V.VoiceRefused):
                    s.stop_listening()                   # the dropped audio can't be answered
                s.end()

    def test_closing_needs_an_open_microphone(self):
        s = self.session()
        with self.assertRaises(V.VoiceRefused):
            s.close_microphone()
        s.start_listening()
        s.close_microphone()
        with self.assertRaises(V.VoiceRefused):
            s.close_microphone()
        with self.assertRaises(V.VoiceRefused):
            s.start_listening()

    def test_each_device_failure_leaves_the_session_ready_for_the_next_request(self):
        boom = V.ProviderFailure("broken")
        for name, kw, reason in (
                ("microphone", {"input": FakeInput(misbehave=mock.Mock(side_effect=boom))}, "input_failed"),
                ("recogniser", {"stt": FakeSTT(fail=boom)}, "transcription_failed"),
                ("silence", {"stt": FakeSTT(text="")}, "empty_transcript"),
                ("voice", {"tts": FakeTTS(fail=boom)}, "speech_failed"),
                ("speaker", {"output": FakeOutput(fail=boom)}, "speech_failed")):
            with self.subTest(name):
                del self.events[:]
                s = self.session(**kw)
                s.start_listening()
                if s.state == V.LISTENING:
                    s.close_microphone()
                    s.stop_listening()
                self.assertIn(reason, self.reasons())
                self.assertIn(V.ERROR, [e["state"] for e in self.events])
                self.assertEqual(s.state, V.IDLE)
                self.assertClean(s)
                self.inp.misbehave = self.stt.fail = self.tts.fail = self.out.fail = None
                self.stt.text = GREETING
                self.assertTrue(self.say(s)["spoken"])   # the same session, with nothing rebuilt
                self.assertEqual(self.tts.said[-1], ANSWER)
                s.end()


# --- names a recogniser splits ------------------------------------------------------------------

class SpellNamesTest(NaturalCase):
    def test_a_split_or_lowercase_name_is_written_as_the_owner_writes_it(self):
        for heard in ("what is holding north star back", "what is holding northstar back",
                      "what is holding North Star back"):
            self.assertEqual(V.spell_names(self.policy, heard), "what is holding Northstar back")
        self.assertEqual(V.spell_names(self.policy, "is cedar archive healthy"),
                         "is Cedar Archive healthy")

    def test_nothing_similar_partial_or_embedded_is_ever_changed(self):
        for text in ("what is holding meeting up back", "is the meeting on track",
                     "north starec review", "prenorth star", "meetings ops", "are you we research",
                     "what should i focus on today", ""):
            self.assertEqual(V.spell_names(self.policy, text), text)


# --- grounded answers, refusals and the model, spoken -------------------------------------------

class SpokenAskTest(NaturalCase):
    """The owner's phrases as a recogniser writes them, over approved synthetic evidence."""

    def setUp(self):
        super().setUp()
        self.provider, self.seconds, self.modes = None, 5.0, []
        self.events_seen = []
        self.stt, self.tts = FakeSTT(), FakeTTS()
        self.inp, self.out = FakeInput(), FakeOutput()

        real = ask.respond

        def respond(policy, text, context_id=None):
            r = real(policy, text, context_id, TODAY) if self.provider is None else \
                conversation.finish(policy, mpol.assist(policy, text, context_id, TODAY,
                                                        ask.respond_deterministic, self.provider, self.seconds))
            self.modes.append(r["assistance"])
            return r
        p = mock.patch.object(ask, "respond", respond)  # voice reaches it through continuity
        p.start()
        self.addCleanup(p.stop)
        self.s = V.VoiceSession(self.policy, V.Providers(self.inp, self.stt, self.tts, self.out),
                                sink=self.events_seen.append)
        self.addCleanup(self.s.end)

    def data(self):
        return {p.name: p.read_bytes() for p in self.data_dir.iterdir()
                if p.is_file() and p.name != ".lock"}

    def speak(self, heard):
        self.stt.text = heard
        self.s.start_listening()
        self.s.close_microphone()
        r = self.s.stop_listening()
        result = self.s.result
        if self.s.state == V.SPEAKING:
            self.s.speech_finished()
        return r, result

    def test_the_owners_phrases_end_to_end(self):
        before = self.data()
        for heard, kind, says in (
                ("hello what is your name", "conversational", "I'm Kaguya"),
                ("what can you do", "conversational", ""),
                ("what should i focus on today", "grounded", ""),
                ("what is holding north star back", "grounded", "Northstar"),
                ("browse the internet for news", "refusal", "")):
            with self.subTest(heard):
                r, result = self.speak(heard)
                self.assertTrue(r["spoken"], r)
                self.assertEqual(result["response"], kind, result["answer"])
                self.assertEqual(self.tts.said[-1], V.spoken_text(result))
                self.assertIn(says, self.tts.said[-1])
                self.assertEqual(self.s.state, V.IDLE)
                if says == "Northstar":             # (nothing is due here, so focus cites nothing)
                    self.assertTrue(result["evidence"])
        self.assertEqual(self.data(), before)

    def test_only_the_final_answer_is_spoken(self):
        _, result = self.speak("what is holding north star back")
        [said] = self.tts.said
        for hidden in list(result["context"]) + list(result["details"]):
            if len(hidden) > 20:
                self.assertNotIn(hidden, said)
        for e in result["evidence"]:
            self.assertNotIn(e["id"][:8], said)
        for leak in ("[", "·", ".md", "/"):              # no reference, however it is written
            self.assertNotIn(leak, said)

    def test_a_model_that_is_too_slow_leaves_the_rules_answer_spoken_and_the_next_one_works(self):
        q = "what is blocking north star"
        plain = ask.respond(self.policy, "what is blocking Northstar")
        self.provider = Fake(lambda env: reply(answer="Wrong and late."), delay=0.2)
        self.seconds = 0.05
        start = time.monotonic()
        r, _ = self.speak(q)
        self.assertLess(time.monotonic() - start, 1.5)
        self.assertTrue(r["spoken"], r)
        self.assertEqual(self.modes[-1]["mode"], "deterministic")
        self.assertIn(V.spoken_text(plain), self.tts.said[-1])      # with its fixed introduction
        self.provider, self.seconds = Fake(error=RuntimeError("weights at /x/secret")), 5.0
        self.assertTrue(self.speak(q)[0]["spoken"])
        self.assertIn(V.spoken_text(plain), self.tts.said[-1])
        self.assertNotIn("secret", json.dumps([self.tts.said, self.events_seen]))
        self.provider = None
        self.assertTrue(self.speak("hello")[0]["spoken"])
        self.assertEqual(self.s.state, V.IDLE)

    def test_an_action_heard_is_only_proposed(self):
        before = self.data()
        _, result = self.speak("pause secretary mode")
        self.assertEqual(result["response"], "proposal")
        self.assertIn("Nothing has been done yet", self.tts.said[-1])
        self.assertEqual(self.s.state, V.CONFIRMING)
        self.assertTrue(self.policy.secretary_mode)
        with self.assertRaises(V.VoiceRefused):
            self.s.start_listening()                     # a spoken "yes" has no way in
        self.s.decline()
        self.assertEqual(self.s.state, V.IDLE)
        self.assertTrue(self.policy.secretary_mode)
        self.assertEqual(self.data(), before)


# --- the desktop server: nothing outlives its page ----------------------------------------------

class AbandonedPageTest(vd.ServerCase):
    def test_close_replies_with_thinking_before_the_answer_is_worked_out(self):
        self.fakes()
        self.step("listen")
        r = self.step("close")
        self.assertEqual((r["state"], self.states(r)), ("thinking", ["thinking"]))
        self.assertNotIn("answer", r)
        self.assertEqual(self.stt.heard, [])
        r = self.step("stop")
        self.assertEqual((r["state"], self.states(r)), ("speaking", ["speaking"]))
        self.assertEqual(r["answer"]["answer"], ANSWER)

    def abandoned(self):
        """The page is gone: from here no request is made; only the server's own loop runs."""
        with self.srv.lock:
            self.srv.voice.deadline = self.srv.voice.clock() - 5

    def test_a_microphone_left_open_is_closed_with_no_request(self):
        self.fakes()
        self.step("listen")
        threads = threading.active_count()
        self.abandoned()
        self.assertTrue(wait_for(lambda: not self.inp.is_open() and self.srv.voice.state == "idle"))
        self.assertEqual(self.stt.heard, [])
        self.assertLessEqual(threading.active_count(), threads)
        r = self.step("listen")                          # and voice still works
        self.assertEqual(r["state"], "listening")
        self.assertIn("listening_timeout", [e.get("reason") for e in r["events"]])

    def test_a_closed_but_unanswered_utterance_is_dropped_with_no_request(self):
        self.fakes()
        self.step("listen")
        self.step("close")
        self.abandoned()
        self.assertTrue(wait_for(lambda: self.srv.voice.state == "idle"))
        self.assertTrue(all(c.discarded for c in self.inp.clips))
        self.assertEqual((self.stt.heard, self.tts.said), ([], []))

    def test_an_answer_that_ended_unwatched_is_finished_not_timed_out(self):
        self.fakes(output=vd.EndsOutput(plays=0))
        self.step("listen")
        self.step("stop")
        with self.srv.lock:
            self.srv.voice.deadline = self.srv.voice.clock() + 0.5
        self.assertTrue(wait_for(lambda: self.srv.voice.state == "idle"))
        reasons = [e.get("reason") for e in self.srv.voice_outbox]
        self.assertIn("finished", reasons)
        self.assertNotIn("speech_timeout", reasons)

    def test_the_loop_waits_for_a_request_and_leaves_a_live_session_alone(self):
        self.fakes()
        self.step("listen")
        time.sleep(0.3)
        self.assertTrue(self.inp.is_open())              # in time: not touched
        with self.srv.lock:
            self.srv.voice.deadline = self.srv.voice.clock() - 5
            start = time.monotonic()
            self.srv.service_actions()                   # a request holds the lock: no wait
            self.assertLess(time.monotonic() - start, 0.1)
            self.assertEqual(self.srv.voice.state, "listening")

    def test_stopping_the_desktop_closes_the_microphone(self):
        self.fakes()
        other = desktop.KaguyaServer(self.data_dir, 0, token="other")
        other.voice_providers = self.srv.voice_providers
        other.voice_session().start_listening()
        self.assertTrue(self.inp.is_open())
        other.server_close()
        self.assertFalse(self.inp.is_open())

    def test_many_requests_leave_no_threads_audio_text_or_data_behind(self):
        self.fakes()
        before, listed = self.stored(), {p.name for p in self.data_dir.iterdir()}
        session = None
        self.step("tick")
        threads = threading.active_count()
        for _ in range(12):
            self.step("listen")
            self.step("close")
            r = self.step("stop")
            while r["state"] == "speaking":
                r = self.step("tick")
            self.assertEqual(r["state"], "idle")
            session = session or self.srv.voice
            self.assertIs(self.srv.voice, session)       # one session, reused
        self.assertTrue(wait_for(lambda: threading.active_count() <= threads))
        self.assertTrue(all(c.discarded for c in self.inp.clips + self.tts.made))
        self.assertEqual((session.heard, session.result, session._clip, session._speech),
                         (None, None, None, None))
        self.assertEqual(self.srv.voice_outbox, [])
        self.assertEqual(self.stored(), before)          # audit.jsonl apart, no file changed
        self.assertLessEqual({p.name for p in self.data_dir.iterdir()} - listed, {"audit.jsonl", ".lock"})
        records = [e for e in self.store.audit.read_all() if e.event_type == EventType.VOICE_UTTERANCE]
        self.assertEqual(len(records), 12)
        self.assertEqual({k for e in records for k in e.details}, {"correlation", "reason", "states"})
        audit = (self.data_dir / "audit.jsonl").read_text()
        for leak in ("your name", "local-first"):
            self.assertNotIn(leak, audit)


# --- the real page and core ---------------------------------------------------------------------

class SlowSTT(FakeSTT):
    """Takes real time, as a recogniser and a local model do."""

    def __init__(self, seconds=0.8, **kw):
        super().__init__(**kw)
        self.wait = seconds

    def transcribe(self, clip, max_seconds):
        time.sleep(self.wait)
        return super().transcribe(clip, max_seconds)


# Each look the core really showed, with how long it lasted.
WATCH = r"""
  if (!(await ready())) return fail("ready");
  const looks = [];
  const note = () => { const v = b.dataset.voice, t = performance.now(), last = looks[looks.length - 1];
    if (!last || last[0] !== v) looks.push([v, t, t]); else last[2] = t; };
  const watch = setInterval(note, 10);
  const spent = () => looks.map((l) => [l[0], Math.round(l[2] - l[1])]);
  document.querySelector('.opener[data-overlay="ask"]').click(); await sleep(80);
  const $ = (id) => document.getElementById(id);
  const listen = $("voice-listen"), words = () => $("voice-state").textContent;
  const is = (v) => until(() => { note(); return b.dataset.voice === v; }, 750);
"""


@unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
class VoiceCoreBrowserTest(vd.PushToTalkBrowserTest):
    # only this class's tests, on the parent's helpers
    test_listening_thinking_speaking_on_the_core_and_the_answer_on_screen = None
    test_without_voice_start_listening_is_disabled_and_the_core_stays_idle = None

    def start(self, seconds=0.8, **kw):
        self.seed("focused")
        self.ready_voice(**kw)
        self.stt.wait = seconds
        slow = SlowSTT(seconds=seconds, text=self.stt.text)
        self.srv.voice_providers.stt = self.stt = slow

    def test_thinking_is_on_the_core_for_as_long_as_kaguya_works(self):
        self.start(0.8)
        h, _ = self.play(WATCH + r"""
  listen.click(); if (!(await is("listening"))) return fail("listening");
  await sleep(300); listen.click();
  if (!(await is("thinking"))) return fail("thinking");
  out.words = words(); out.disabled = listen.disabled;
  if (!(await is("speaking"))) return fail("speaking");
  out.speaking = b.dataset.speaking;
  if (!(await is("idle"))) return fail("idle");
  clearInterval(watch); out.looks = spent(); out.rejected = b.dataset.rejected; done();""")
        order = [name for name, _ in h["looks"]]
        self.assertEqual(order, ["idle", "listening", "thinking", "speaking", "idle"])
        self.assertGreaterEqual(dict(h["looks"][1:4])["thinking"], 600, h["looks"])
        self.assertEqual((h["words"], h["disabled"], h["speaking"]), ("Thinking.", True, "true"))
        self.assertIn(h["rejected"], ("0", None))

    def test_an_error_is_seen_and_the_next_request_works(self):
        self.start(0.05)
        self.stt.fail = V.ProviderFailure("broken")
        original = self.stt.transcribe

        def once(clip, seconds):
            try:
                return original(clip, seconds)
            finally:
                self.stt.fail = None
        self.stt.transcribe = once
        h, _ = self.play(WATCH + r"""
  listen.click(); await is("listening"); listen.click();
  if (!(await is("error"))) return fail("error");
  await until(() => !listen.disabled);
  out.message = words(); out.ready = !listen.disabled;
  if (!(await is("idle"))) return fail("idle after the error");
  out.looks = spent();
  listen.click(); await is("listening"); listen.click();
  if (!(await is("speaking"))) return fail("speaking");
  await is("idle"); clearInterval(watch); done();""")
        self.assertGreaterEqual(dict(h["looks"])["error"], 1000, h["looks"])
        self.assertEqual(h["message"], VC.RECOVERY["transcription_failed"])
        self.assertTrue(h["ready"])
        self.assertEqual(self.tts.said, [ANSWER])

    def test_a_proposal_shows_confirming_until_it_is_answered_on_screen(self):
        self.start(0.05, text="pause secretary mode")
        h, _ = self.play(WATCH + r"""
  listen.click(); await is("listening"); listen.click();
  if (!(await is("confirming"))) return fail("confirming");
  await sleep(700); out.held = b.dataset.voice; out.box = !$("voice-confirm").hidden;
  $("voice-confirm-no").click();
  if (!(await is("idle"))) return fail("idle");
  clearInterval(watch); out.box2 = !$("voice-confirm").hidden; done();""")
        self.assertEqual((h["held"], h["box"], h["box2"]), ("confirming", True, False))
        self.assertTrue(self.policy.secretary_mode)

    def test_repeated_requests_keep_one_loop_and_one_listener(self):
        self.start(0.05)
        before = r"""
  window.__hooks = 0; window.__raf = 0;
  const add = document.addEventListener.bind(document);
  document.addEventListener = (t, ...r) => { if (t === "kaguya:voice") window.__hooks++; return add(t, ...r); };
  const raf = window.requestAnimationFrame.bind(window); let pending = 0; window.__most = 0;
  window.requestAnimationFrame = (f) => { pending++; window.__most = Math.max(window.__most, pending);
    return raf((t) => { pending--; f(t); }); };
"""
        h, _ = self.play(WATCH + r"""
  out.nodes = document.querySelectorAll("*").length; out.hooks = window.__hooks; window.__most = 0;
  for (let i = 0; i < 5; i++) {
    listen.click(); if (!(await is("listening"))) return fail("listening " + i);
    listen.click(); if (!(await is("speaking"))) return fail("speaking " + i);
    if (!(await is("idle"))) return fail("idle " + i);
  }
  clearInterval(watch); await sleep(500);
  const posts = performance.getEntriesByType("resource").filter((e) => e.name.includes("/api/voice/")).length;
  await sleep(1000);
  out.quiet = performance.getEntriesByType("resource").filter((e) => e.name.includes("/api/voice/")).length - posts;
  out.hooks2 = window.__hooks; out.most = window.__most; out.canvases = document.querySelectorAll("figure.core canvas").length;
  out.accepted = Number(b.dataset.accepted); done();""", before=before)
        self.assertEqual((h["hooks"], h["hooks2"], h["canvases"]), (1, 1, 1))
        self.assertEqual(h["quiet"], 0)                  # at rest the page asks nothing
        self.assertLessEqual(h["most"], 2, h)            # never a second animation loop
        self.assertEqual(len(self.tts.said), 5)

    def test_reduced_motion_changes_state_without_self_motion(self):
        self.start(0.6)
        h, _ = self.play(WATCH + r"""
  listen.click(); if (!(await is("listening"))) return fail("listening");
  await sleep(200); const f = num("frames"), t = b.dataset.time; await sleep(500);
  out.moved = num("frames") - f; out.time = b.dataset.time === t; out.loop = b.dataset.loop;
  listen.click(); if (!(await is("thinking"))) return fail("thinking");
  if (!(await is("speaking"))) return fail("speaking"); await is("idle");
  clearInterval(watch); out.looks = spent().map((l) => l[0]); done();""", reduced=True)
        self.assertEqual(h["looks"], ["idle", "listening", "thinking", "speaking", "idle"])
        self.assertEqual((h["time"], h["loop"]), (True, "still"))
        self.assertLessEqual(h["moved"], 1)

    def test_pausing_while_listening_stills_the_core_and_closes_the_microphone(self):
        self.start(0.05)

        def pause_elsewhere():                           # in the terminal, while the page listens
            if wait_for(self.inp.is_open, 60):
                time.sleep(0.8)
                self.policy.set_secretary_mode(False)
                # the server closes the microphone by itself; the page asks nothing meanwhile
                closed.append(wait_for(lambda: not self.inp.is_open(), 1.5))
        closed = []
        threading.Thread(target=pause_elsewhere, daemon=True).start()
        h, _ = self.play(WATCH + r"""
  listen.click(); if (!(await is("listening"))) return fail("listening");
  await sleep(3000);
  out.ticks = performance.getEntriesByType("resource").filter((e) => e.name.includes("/api/voice/tick")).length;
  window.dispatchEvent(new Event("focus"));            // back from the terminal: read again, once
  if (!(await until(() => b.dataset.state === "paused", 300))) return fail("paused " + b.dataset.state);
  await sleep(600); const f = num("frames"); await sleep(500); out.moved = num("frames") - f;
  out.loop = b.dataset.loop; out.disabled = listen.disabled; clearInterval(watch); done();""")
        self.assertEqual((closed, h["ticks"]), ([True], 0))
        self.assertEqual((h["loop"], h["disabled"]), ("still", True))
        self.assertLessEqual(h["moved"], 1)
        self.assertFalse(self.inp.is_open())
        self.assertEqual(self.stt.heard, [])

    def test_leaving_the_page_closes_the_microphone(self):
        self.start(0.05)
        h, _ = self.play(WATCH + r"""
  listen.click(); if (!(await is("listening"))) return fail("listening");
  window.dispatchEvent(new PageTransitionEvent("pagehide")); await sleep(300); clearInterval(watch); done();""")
        self.assertIn("POST /api/voice/cancel", self.requests)
        self.assertFalse(self.inp.is_open())
        self.assertEqual(self.stt.heard, [])

    def test_a_lost_server_ends_the_look_and_says_so(self):
        self.start(0.05)
        h, _ = self.play(WATCH + r"""
  listen.click(); if (!(await is("listening"))) return fail("listening");
  const real = window.fetch; window.fetch = () => Promise.reject(new TypeError("gone"));
  if (!(await is("idle"))) return fail("idle");
  out.message = words(); window.fetch = real;
  await sleep(200); listen.click(); await sleep(500); clearInterval(watch); done();""")
        self.assertIn("could not be reached", h["message"])


if __name__ == "__main__":
    unittest.main()
