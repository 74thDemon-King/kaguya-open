"""Milestone 21: push to talk in the desktop interface.

The server's /api/voice steps drive the one voice session (kaguya.voice) with fake
microphone, speech-to-text, text-to-speech and speaker providers: no device is touched.
The browser test drives the real page in headless Chrome (KAGUYA_BROWSER_TESTS=1) and checks
that the core receives only the session's own events.
"""

import http.client
import json
import threading
import unittest
from unittest import mock

from kaguya import ask, conversation, voice as V, voice_avaudio as AA, voice_config as VC
from kaguya.audit import EventType
from kaguya_desktop import server as desktop

from . import test_desktop_interface as desktop_ui, test_live_core as live
from .test_render_study import BROWSER
from .test_voice import FakeInput, FakeOutput, FakeSTT, FakeTTS, VoiceCase
from .test_voice_audio import FakeAudio

GREETING = "Hello, what is your name?"
ANSWER = "Hello. I'm Kaguya, your local-first secretary."


class EndsOutput(FakeOutput):
    """Plays for a few checks, then reports that playback has ended."""

    def __init__(self, plays=2):
        super().__init__()
        self.plays = plays
        self.left = 0

    def start(self, speech, max_seconds):
        super().start(speech, max_seconds)
        self.left = self.plays

    def is_playing(self):
        if self.playing and self.left <= 0:
            self.playing = False
        self.left -= 1
        return self.playing


class ServerCase(VoiceCase):
    def setUp(self):
        super().setUp()
        self.srv = desktop.KaguyaServer(self.data_dir, 0, token="voice-token")
        threading.Thread(target=self.srv.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def fakes(self, text=GREETING, confidence=0.95, **kw):
        self.inp = kw.get("input") or FakeInput()
        self.stt = kw.get("stt") or FakeSTT(text=text, confidence=confidence)
        self.tts = kw.get("tts") or FakeTTS()
        self.out = kw.get("output") or EndsOutput()
        self.srv.voice_providers = V.Providers(self.inp, self.stt, self.tts, self.out)

    def api(self, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=30)
        headers = {"Host": f"127.0.0.1:{self.srv.port}", "X-Kaguya-Token": "voice-token"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        conn.request("POST" if body is not None else "GET", path, body=data, headers=headers)
        out = json.loads(conn.getresponse().read() or b"{}")
        conn.close()
        return out

    def step(self, name, **body):
        return self.api(f"/api/voice/{name}", body)

    def states(self, r):
        return [e["state"] for e in r["events"] if e["phase"] == "start"]

    def stored(self):
        return {p.name: p.read_bytes() for p in self.data_dir.iterdir()
                if p.is_file() and p.name not in (".lock", "audit.jsonl")}


class PushToTalkTest(ServerCase):
    def test_hello_what_is_your_name_is_listened_thought_and_spoken(self):
        self.fakes()
        r = self.step("listen")
        self.assertEqual(r["state"], "listening")
        self.assertEqual(self.states(r), ["idle", "listening"])     # the new session, then listening
        self.assertTrue(self.inp.open)
        r = self.step("stop")
        self.assertEqual(r["state"], "speaking")
        self.assertEqual(self.states(r), ["thinking", "speaking"])   # in order, from the session
        self.assertEqual(r["heard"], GREETING)
        self.assertEqual(r["answer"]["answer"], ANSWER)
        self.assertTrue(r["spoken"])
        self.assertEqual(self.tts.said, [ANSWER])                    # only the final answer
        self.assertFalse(self.inp.open)
        self.assertTrue(all(c.discarded for c in self.inp.clips))
        r = self.step("tick")
        self.assertEqual(r["state"], "speaking")
        self.assertEqual([e["phase"] for e in r["events"]], ["progress"])
        r = self.step("tick")
        r = r if r["state"] == "idle" else self.step("tick")
        self.assertEqual(r["state"], "idle")
        self.assertIn("finished", [e.get("reason") for e in r["events"]])
        self.assertTrue(all(s.discarded for s in self.tts.made))
        self.assertIsNone(self.srv.voice.heard)
        self.assertIsNone(self.srv.voice.result)

    def test_ask_gets_exactly_one_transcript_through_the_one_entry_point(self):
        self.fakes()
        with mock.patch("kaguya.voice.ask.respond", wraps=ask.respond) as respond:
            self.step("listen")
            self.step("stop")
        (call,) = respond.call_args_list
        self.assertEqual(call.args[1], GREETING)

    def test_the_speech_never_carries_references_ids_or_paths(self):
        self.fakes(text="what should I focus on today?")
        self.step("listen")
        r = self.step("stop")
        (said,) = self.tts.said
        self.assertEqual(said, V.spoken_text(r["answer"]))
        for leak in ("[", "/", ".md", "approved ", self.memo.id):
            self.assertNotIn(leak, said)

    def test_voice_off_opens_nothing(self):
        r = self.step("listen")
        self.assertEqual(r["state"], "idle")
        self.assertIn("Voice is off", r["message"])
        self.assertEqual([x.name for x in self.srv.voice.providers.all()], ["none"] * 4)

    def test_the_list_of_questions_is_shown_and_only_its_summary_is_spoken(self):
        summary = conversation.SPOKEN["catalogue"]
        before = self.stored()
        self.fakes(text="what questions can you answer")
        typed = self.api("/api/ask", {"text": "What questions can you answer?"})
        for _ in range(3):
            self.step("listen")
            r = self.step("stop")
            self.assertTrue(r["spoken"])
            same = lambda a: {k: v for k, v in a.items() if k != "voice"}   # its id is per answer
            self.assertEqual(same(r["answer"]), same(typed))   # the same reply, list and speech line
            self.assertNotEqual(r["answer"]["voice"]["id"], typed["voice"]["id"])
            self.assertEqual(self.states(r), ["thinking", "speaking"])
            self.assertIsNone(r["pending"])
            self.step("cancel")
        self.assertEqual((typed["speech"], typed["context"], typed["details"]),
                         (summary, conversation.catalogue_lines(), ask.CAN_ANSWER))
        self.assertEqual(self.tts.said, [summary] * 3)    # all the speech provider ever received
        self.assertEqual(self.stored(), before)
        audit = (self.data_dir / "audit.jsonl").read_text()
        self.assertNotIn("what questions", audit.lower())
        self.assertNotIn("The full list", audit)
        self.srv.policy.set_secretary_mode(False)         # paused: still nothing heard or said
        self.assertEqual(self.step("listen")["state"], "paused")
        self.assertEqual(len(self.tts.said), 3)
        self.assertEqual(self.api("/api/ask", {"text": "What questions can you answer?"})["details"],
                         ask.CAN_ANSWER)

    def test_paused_refuses_and_says_why(self):
        self.fakes()
        self.policy.set_secretary_mode(False)
        r = self.step("listen")
        self.assertEqual(r["state"], "paused")
        self.assertIn("paused", r["message"])
        self.assertEqual(self.inp.calls, [])

    def test_pausing_secretary_mode_closes_an_open_microphone(self):
        self.fakes()
        self.step("listen")
        self.assertTrue(self.inp.open)
        prepared = self.api("/api/action", {"kind": "system", "id": "", "action": "secretary_off", "inputs": {}})
        ask_ = prepared["needs_confirmation"]
        done = self.api("/api/action", {"kind": "system", "id": "", "action": "secretary_off", "inputs": {},
                                        "action_id": ask_["action_id"], "confirm": "yes"})
        self.assertTrue(done["done"])
        self.assertFalse(self.inp.open)                       # closed by the pause itself
        self.assertEqual(self.srv.voice.state, "paused")
        r = self.step("tick")
        self.assertEqual(r["state"], "paused")
        self.assertIn("paused", [e["state"] for e in r["events"]])
        self.assertEqual(self.stt.heard, [])

    def test_cancel_while_listening_and_while_speaking(self):
        self.fakes()
        self.step("listen")
        r = self.step("cancel")
        self.assertEqual((r["state"], r["reason"]), ("idle", "cancelled"))
        self.assertEqual(self.stt.heard, [])
        self.assertFalse(self.inp.open)
        self.step("listen")
        self.step("stop")
        r = self.step("cancel")
        self.assertEqual((r["state"], r["reason"]), ("idle", "interrupted"))
        self.assertFalse(self.out.playing)

    def test_a_doubtful_transcript_is_not_asked(self):
        self.fakes(confidence=0.2)
        with mock.patch("kaguya.voice.ask.respond") as respond:
            self.step("listen")
            r = self.step("stop")
        respond.assert_not_called()
        self.assertEqual(r["reason"], "low_confidence")
        self.assertEqual(r["message"], VC.RECOVERY["low_confidence"])
        self.assertNotIn("answer", r)
        self.assertEqual(self.tts.said, [])

    def test_a_proposal_is_confirmed_only_on_screen(self):
        self.fakes(text="start draft memo")
        self.step("listen")
        r = self.step("stop")
        self.assertEqual(r["answer"]["kind"], "action_proposal")
        while r["state"] == "speaking":
            r = self.step("tick")
        self.assertEqual(r["state"], "confirming")
        self.assertEqual(r["pending"], {"type": "yes"})
        self.assertEqual(self.commitment(self.memo.id).state, "open")
        refused = self.step("listen")                          # speech cannot confirm
        self.assertTrue(refused["error"])
        self.assertEqual(self.commitment(self.memo.id).state, "open")
        r = self.step("confirm", answer="yes")
        self.assertTrue(r["outcome"]["done"], r)
        self.assertEqual(r["state"], "idle")
        self.assertEqual(self.commitment(self.memo.id).state, "in_progress")
        self.assertIn(EventType.ACTION_COMPLETED, [e.event_type for e in self.store.audit.read_all()])

    def test_declining_does_nothing(self):
        self.fakes(text="start draft memo")
        self.step("listen")
        r = self.step("stop")
        while r["state"] == "speaking":
            r = self.step("tick")
        r = self.step("decline")
        self.assertEqual((r["state"], r["reason"]), ("idle", "declined"))
        self.assertEqual(self.commitment(self.memo.id).state, "open")

    def test_microphone_permission_refused_through_the_real_adapter(self):
        audio = FakeAudio(status=AA.DENIED)
        AA._API.clear()
        self.addCleanup(AA._API.clear)
        with mock.patch.object(AA, "runtime_present", return_value=True), \
                mock.patch.object(AA, "import_runtime", return_value=audio.api):
            self.fakes(input=AA.MicrophoneInput())
            r = self.step("listen")
        self.assertEqual((r["state"], r["reason"], r["detail"]),
                         ("idle", "input_failed", "microphone_denied"))
        self.assertEqual(r["message"], VC.RECOVERY["microphone_denied"])
        self.assertEqual(audio.taps, [])

    def test_nothing_heard_or_said_is_stored(self):
        self.fakes()
        before = self.stored()
        for _ in range(3):
            self.step("listen")
            r = self.step("stop")
            while r["state"] == "speaking":
                r = self.step("tick")
        self.assertEqual(self.stored(), before)
        audit = (self.data_dir / "audit.jsonl").read_text()
        for leak in ("your name", "Kaguya, your", "local-first"):
            self.assertNotIn(leak, audit)
        records = [e for e in self.store.audit.read_all() if e.event_type == EventType.VOICE_UTTERANCE]
        self.assertEqual(len(records), 3)
        self.assertEqual(set(records[0].details), {"correlation", "reason", "states"})

    def test_steps_are_explicit_and_unknown_steps_are_refused(self):
        self.fakes()
        self.assertIn("unknown", self.step("record-forever")["error"])
        r = self.step("stop")                                   # nothing open: refused
        self.assertTrue(r["error"])
        self.assertEqual(self.stt.heard, [])
        self.assertEqual(self.inp.calls, [])

    def test_status_reports_voice_from_settings(self):
        s = self.api("/api/view/status")
        self.assertEqual((s["voice"]["label"], s["voice"]["available"]), ("Off", False))
        self.assertEqual(s["microphone"]["label"], "Unavailable")
        VC.VoiceSettings(self.policy).set_enabled(True, True)
        s = self.api("/api/view/status")
        self.assertEqual(s["voice"]["state"], "unavailable")


@unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
class PushToTalkBrowserTest(desktop_ui.BrowserCase):
    """The real page: the controls, the core's voice states, the spoken answer on screen."""

    play = live.LiveCoreBrowserTest.play
    seed = live.LiveCoreBrowserTest.seed

    def ready_voice(self, text=GREETING):
        self.stt = FakeSTT(text=text)
        self.tts = FakeTTS()
        self.inp = FakeInput()
        self.out = EndsOutput(plays=3)
        self.srv.voice_providers = V.Providers(self.inp, self.stt, self.tts, self.out)
        VC.VoiceSettings(self.policy).set_enabled(True, True)
        real = VC.status
        chosen = self.srv.voice_providers
        patcher = mock.patch.object(VC, "status", lambda policy, c=None, microphone=False:
                                    real(policy, chosen, microphone))
        patcher.start()
        self.addCleanup(patcher.stop)

    SCRIPT = r"""
  if (!(await ready())) return fail("ready");
  const seen = [];
  document.addEventListener("kaguya:voice", (e) => seen.push(e.detail.state + ":" + e.detail.phase));
  const looks = [];
  const watch = setInterval(() => { const v = b.dataset.voice; if (looks[looks.length - 1] !== v) looks.push(v); }, 10);
  await sleep(600);                    // at rest the page asks the server nothing about voice
  out.before = { voice: b.dataset.voice, posts: performance.getEntriesByType("resource").filter((e) => e.name.includes("/api/voice/")).length };
  document.querySelector('.opener[data-overlay="ask"]').click(); await sleep(80);
  const listen = document.getElementById("voice-listen");
  out.opened = { controls: !document.getElementById("voice-controls").hidden, label: listen.textContent,
    voice: document.getElementById("st-voice").textContent };
  listen.click();
  await until(() => listen.textContent === "Stop Listening");
  out.listening = { pressed: listen.getAttribute("aria-pressed"), cancel: !document.getElementById("voice-cancel").hidden,
    voice: b.dataset.voice, status: document.getElementById("voice-state").textContent };
  listen.click();
  await until(() => document.getElementById("answer").innerText.includes("Kaguya"));
  out.answer = document.getElementById("answer").innerText;
  await until(() => seen.includes("idle:start") && listen.textContent === "Start Listening" && b.dataset.voice === "idle", 600);
  clearInterval(watch);
  out.seen = seen; out.looks = looks; out.after = b.dataset.voice;
  done();"""

    def test_listening_thinking_speaking_on_the_core_and_the_answer_on_screen(self):
        self.seed("focused")
        self.ready_voice()
        h, _ = self.play(self.SCRIPT)
        self.assertEqual(h["before"]["voice"], "idle")        # nothing made up before Listen
        self.assertEqual(h["opened"], {"controls": True, "label": "Start Listening", "voice": "Push to talk"})
        self.assertEqual(h["listening"]["pressed"], "true")
        self.assertTrue(h["listening"]["cancel"])
        self.assertEqual(h["listening"]["voice"], "listening")
        self.assertIn("Listening", h["listening"]["status"])
        self.assertEqual(h["before"]["posts"], 0)
        self.assertIn(GREETING, h["answer"])
        self.assertIn(ANSWER, h["answer"])
        order = [x for x in h["seen"] if x.endswith(":start")]
        self.assertEqual(order, ["idle:start", "listening:start", "thinking:start", "speaking:start",
                                 "idle:start"])               # the session's own sequence, in order
        self.assertIn("listening", h["looks"])
        self.assertIn("speaking", h["looks"])
        self.assertEqual(h["after"], "idle")
        self.assertEqual(self.tts.said, [ANSWER])
        # as the page closes it drops its follow-up outline; nothing else but voice steps
        posts = [r for r in self.requests if r.startswith("POST") and r != "POST /api/ask/close"]
        # the microphone closes in its own step, so thinking shows while the answer is prepared
        steps = [p for p in posts if not p.endswith("/tick")]
        self.assertEqual(steps[:3], ["POST /api/voice/listen", "POST /api/voice/close", "POST /api/voice/stop"])
        self.assertTrue(all(p.startswith("POST /api/voice/") for p in posts), posts)

    def test_the_list_of_questions_on_screen_and_its_summary_aloud(self):
        self.seed("focused")
        self.ready_voice("what questions can you answer")   # one voice session for both pages
        for reduced in (False, True):
            with self.subTest(reduced=reduced):
                self.tts.said.clear()
                before = self.data_bytes()
                h, _ = self.play(self.SCRIPT, reduced=reduced)
                for group, shown, more in conversation.CATALOGUE:
                    self.assertIn(group.upper(), h["answer"].upper())
                    for question in shown:
                        self.assertIn(question, h["answer"])
                self.assertIn("Show detailed examples", h["answer"])
                self.assertNotIn("Is this project on track?", h["answer"])   # only on request
                self.assertNotIn("The full list is shown", h["answer"])
                self.assertEqual(self.tts.said, [conversation.SPOKEN["catalogue"]])
                self.assertEqual([x for x in h["seen"] if x.endswith(":start")][-4:],
                                 ["listening:start", "thinking:start", "speaking:start", "idle:start"])
                self.assertEqual(h["after"], "idle")
                after = self.data_bytes()
                self.assertEqual({k for k in after if after[k] != before.get(k)} - {"audit.jsonl"}, set())

    def test_without_voice_start_listening_is_disabled_and_the_core_stays_idle(self):
        # Start Listening is always shown, and disabled with the reason when voice is off
        self.seed("focused")
        h, _ = self.play(r"""
  if (!(await ready())) return fail("ready");
  document.querySelector('.opener[data-overlay="ask"]').click(); await sleep(120);
  out.hidden = document.getElementById("voice-controls").hidden;
  out.disabled = document.getElementById("voice-listen").disabled;
  out.sentence = document.getElementById("st-voice-sentence").textContent;
  out.label = document.getElementById("st-voice").textContent;
  out.voice = b.dataset.voice;
  done();""")
        self.assertEqual((h["hidden"], h["disabled"]), (False, True))
        self.assertIn("Voice is off", h["sentence"])
        self.assertEqual(h["label"], "Off")
        self.assertEqual(h["voice"], "idle")
        self.assertEqual([r for r in self.requests if r.startswith("POST")], [])


if __name__ == "__main__":
    unittest.main()
