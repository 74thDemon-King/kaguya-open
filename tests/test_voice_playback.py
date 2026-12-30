"""Speech playback on macOS: rendering off the main thread, and playback judged by the player.

The defect this covers: in the desktop, every answer ended with "Speaking took too long and
was stopped." macOS delivers AVSpeechSynthesizer's in-memory render to the main thread's run
loop only; the desktop answers on worker threads and its main thread never ran a run loop,
so no buffer ever arrived. The wait loop then spun (a worker's run loop with no sources
returns at once), used up its step budget in milliseconds and reported a timeout. The
speaker was never started. Separately, playback ended by a clock guess because
``isPlaying`` stays true after the buffer ends.

Now the desktop launcher's main thread lends its run loop to one render at a time
(``voice_mainloop``), and the speaker judges start and completion by the player's own render
clock. These tests use fake runtimes shaped like the real callbacks, temporary data
directories and no real microphone or speaker. The opt-in real smoke test speaks one short
sentence only when ``KAGUYA_VOICE_REAL_SPEECH=1``.
"""

import json
import os
import socket
import subprocess
import threading
import time
import unittest
from unittest import mock

from kaguya import voice as V, voice_avaudio as AA, voice_avspeech as AVS
from kaguya import voice_config as VC, voice_mainloop as ML, voice_profile as vp

from . import test_desktop_interface as desktop_ui, test_live_core as live
from .test_render_study import BROWSER
from .test_voice import FakeInput, FakeSTT, FakeTTS
from .test_voice_audio import AudioCase, FakeAudio
from .test_voice_desktop import ServerCase
from .test_voice_providers import FakeAV

ANSWER = "Hello. I'm Kaguya, your local-first secretary."


def speaking_events(events):
    return [(e["phase"], e.get("speaking"), e.get("reason")) for e in events
            if e["state"] == V.SPEAKING and e["phase"] in ("start", "end")]


class PlaybackTest(AudioCase):
    """The real speaker adapter on a fake AVFoundation runtime with a real-shaped render clock."""

    def speak(self, **audio):
        self.audio = FakeAudio(**audio)
        AA._API.clear()
        s = self.real(stt=FakeSTT(clock=self.clock, text="Hello, what is your name?"))
        s.start_listening()
        self.audio.feed(0.5)
        r = s.stop_listening()
        return s, r

    def test_speaking_starts_only_once_the_output_really_plays(self):
        s, r = self.speak()
        self.assertEqual((s.state, r["spoken"]), (V.SPEAKING, True))
        self.assertEqual(speaking_events(self.events)[0], ("start", True, "answered"))
        self.assertTrue(self.audio.players[-1].playing)

    def test_it_completes_when_every_frame_has_played(self):
        s, _ = self.speak()
        frames = self.audio.scheduled[-1][0].length
        rate = self.audio.players[-1].rate
        self.clock.advance((frames - 10) / rate)
        self.assertTrue(self.speaker.is_playing())          # not yet: frames still to play
        self.clock.advance(20 / rate)
        self.assertFalse(self.speaker.is_playing())         # every frame played
        self.assertEqual(self.speaker.failure, "")
        self.assertEqual(s.speech_finished(), V.IDLE)
        self.assertEqual(speaking_events(self.events)[-1], ("end", False, "finished"))
        self.assertEqual(self.audio.running(), [])

    def test_is_playing_alone_is_never_trusted(self):
        # isPlaying stays true after the end on macOS; the render clock decides
        s, _ = self.speak()
        self.clock.advance(self.tts.seconds + 0.5)
        self.assertTrue(self.audio.players[-1].isPlaying() or self.audio.players[-1].stopped)
        self.assertFalse(self.speaker.is_playing())

    def test_no_output_device_never_enters_speaking_and_says_why(self):
        with mock.patch.object(AA, "START_SECONDS", 0.05):
            s, r = self.speak(renders=False)
        self.assertEqual((s.state, r["spoken"], r["reason"]), (V.IDLE, False, "speech_failed"))
        self.assertEqual(s.detail, "output_not_started")
        self.assertNotIn(V.SPEAKING, [e["state"] for e in self.events if e["phase"] == "start"])
        self.assertEqual(self.audio.running(), [])
        self.assertIn("System Settings, Sound", VC.recovery("speech_failed", s.detail))

    def test_a_stalled_output_ends_with_its_own_reason(self):
        s, _ = self.speak(stall_at=100)
        self.clock.advance(self.tts.seconds + AA.STALL_SECONDS + 0.1)
        self.assertFalse(self.speaker.is_playing())
        self.assertEqual(self.speaker.failure, "output_stalled")
        self.assertEqual(s.speech_failed(self.speaker.failure), V.IDLE)
        self.assertEqual(s.detail, "output_stalled")
        self.assertEqual(speaking_events(self.events)[-1][:2], ("end", False))
        self.assertEqual(self.audio.running(), [])

    def test_a_provider_error_never_enters_speaking(self):
        s, r = self.speak(play_error=True)
        self.assertEqual((s.state, r["spoken"], r["reason"]), (V.IDLE, False, "speech_failed"))
        self.assertNotIn(V.SPEAKING, [e["state"] for e in self.events if e["phase"] == "start"])

    def test_cancel_interrupt_and_pause_stop_at_once(self):
        for how in ("cancel", "interrupt", "pause"):
            with self.subTest(how):
                self.events.clear()
                s, _ = self.speak()
                getattr(s, how)()
                self.assertIn(s.state, (V.IDLE, V.PAUSED))
                self.assertTrue(self.audio.players[-1].stopped)
                self.assertFalse(self.speaker.is_playing())
                self.assertEqual(speaking_events(self.events)[-1][:2], ("end", False))
                if how == "pause":
                    s.resume() if self.policy.secretary_mode else None

    def test_a_session_after_a_failure_or_timeout_speaks_normally(self):
        s, _ = self.speak(stall_at=10)
        self.clock.advance(self.tts.seconds + AA.STALL_SECONDS + 0.1)
        self.speaker.is_playing()
        s.speech_failed(self.speaker.failure)
        self.audio.stall_at = None
        s.start_listening()
        self.audio.feed(0.5)
        s.stop_listening()
        self.assertEqual(self.speaker.failure, "")
        self.clock.advance(self.tts.seconds + 1)
        self.assertFalse(self.speaker.is_playing())
        self.assertEqual(s.speech_finished(), V.IDLE)

    def test_repeated_sessions_leave_nothing_running_or_stored(self):
        before = {p.name: p.read_bytes() for p in self.data_dir.iterdir()
                  if p.is_file() and p.name not in (".lock", "audit.jsonl")}
        threads = threading.active_count()
        s, _ = self.speak()
        for _ in range(15):
            self.clock.advance(self.tts.seconds + 1)
            self.speaker.is_playing()
            s.speech_finished()
            s.start_listening()
            self.audio.feed(0.3)
            s.stop_listening()
        s.cancel()
        self.assertEqual(self.audio.running(), [])
        self.assertEqual(threading.active_count(), threads)
        after = {p.name: p.read_bytes() for p in self.data_dir.iterdir()
                 if p.is_file() and p.name not in (".lock", "audit.jsonl")}
        self.assertEqual(after, before)                     # no audio, transcript or speech kept

    def test_only_the_final_answer_is_spoken(self):
        self.speak()
        self.assertEqual(self.tts.said, [ANSWER])


class MainLoopTest(unittest.TestCase):
    def test_a_render_off_the_main_thread_borrows_the_main_loop_and_returns_it(self):
        av = FakeAV()
        delivered = []
        loop_cls = av.api["RunLoop"].currentRunLoop().__class__
        real = loop_cls.runMode_beforeDate_

        def on_main_only(self_, mode, date):
            delivered.append(threading.current_thread() is threading.main_thread())
            return real(self_, mode, date)
        with mock.patch.object(AVS, "runtime_present", return_value=True), \
                mock.patch.object(AVS, "import_runtime", side_effect=lambda: av.api), \
                mock.patch.object(loop_cls, "runMode_beforeDate_", on_main_only):
            tts = AVS.AVSpeechTextToSpeech()
            tts.prepare()
            host = ML.MainLoop().install()
            self.addCleanup(host.uninstall)
            out = {}

            def render():
                try:
                    out["speech"] = tts.synthesize("Hello. I'm Kaguya.", 5.0, vp.PROFILES["calm"])
                finally:
                    host.stop()
            worker = threading.Thread(target=render)
            worker.start()
            host.serve()                       # this test runs on the main thread
            worker.join(5)
        self.assertGreater(out["speech"].size, 0)
        self.assertTrue(delivered and all(delivered))      # the loop turned on the main thread only
        self.assertEqual(host.served, 2)                   # one loan per sentence

    def test_without_a_lent_loop_a_worker_render_fails_at_once_and_says_why(self):
        av = FakeAV()
        with mock.patch.object(AVS, "runtime_present", return_value=True), \
                mock.patch.object(AVS, "import_runtime", side_effect=lambda: av.api):
            tts = AVS.AVSpeechTextToSpeech()
            tts.prepare()
            out = {}

            def render():
                started = time.monotonic()
                try:
                    tts.synthesize("Hello.", 5.0, vp.PROFILES["calm"])
                except V.ProviderFailure as exc:
                    out["error"], out["took"] = (type(exc).__name__, str(exc)), time.monotonic() - started
            worker = threading.Thread(target=render)
            worker.start()
            worker.join(5)
        self.assertEqual(out["error"], ("ProviderFailure", AVS.NO_MAIN_LOOP))   # not a "timeout"
        self.assertLess(out["took"], 0.5)
        self.assertEqual(av.utterances, [])                # nothing was even started

    def test_a_render_that_never_gets_a_buffer_stops_at_its_deadline(self):
        av = FakeAV(hang=True)
        with mock.patch.object(AVS, "runtime_present", return_value=True), \
                mock.patch.object(AVS, "import_runtime", side_effect=lambda: av.api):
            tts = AVS.AVSpeechTextToSpeech()
            tts.prepare()
            host = ML.MainLoop().install()
            self.addCleanup(host.uninstall)
            out = {}

            def render():
                try:
                    tts.synthesize("Hello.", 0.2, vp.PROFILES["calm"])
                except V.ProviderTimedOut:
                    out["timed_out"] = True
                finally:
                    host.stop()
            worker = threading.Thread(target=render)
            worker.start()
            host.serve()
            worker.join(5)
        self.assertTrue(out.get("timed_out"))
        self.assertEqual(av.stops, [AVS.IMMEDIATE])

    def test_one_loan_at_a_time_only_from_the_main_thread_and_no_thread_started(self):
        host = ML.MainLoop()
        threads = threading.active_count()
        loan = host.lend(lambda: None, time.monotonic() + 1)
        with self.assertRaises(ML.Busy):
            host.lend(lambda: None, time.monotonic() + 1)
        host._released.set()                 # (no main thread is serving in this test)
        loan.__exit__(None, None, None)
        again = host.lend(lambda: None, time.monotonic() + 1)    # free again once returned
        host._released.set()
        again.__exit__(None, None, None)
        self.assertEqual(host.served, 2)
        self.assertEqual(threading.active_count(), threads)
        errors = []
        t = threading.Thread(target=lambda: errors.append(self._serve_off_main(host)))
        t.start()
        t.join(5)
        self.assertEqual(errors, ["refused"])

    def _serve_off_main(self, host):
        try:
            host.serve()
        except RuntimeError:
            return "refused"
        return "served"

    def test_the_module_imports_no_runtime_network_or_process(self):
        import ast
        from pathlib import Path
        src = (Path(ML.__file__)).read_text()
        tree = ast.parse(src)
        mods = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        mods |= {(n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.level == 0}
        self.assertEqual(mods, {"__future__", "threading", "time", "typing"})
        calls = {getattr(n.func, "attr", getattr(n.func, "id", "")) for n in ast.walk(tree) if isinstance(n, ast.Call)}
        self.assertFalse(calls & {"Thread", "Timer", "sleep", "Popen", "socket", "open"})
        self.assertNotIn("Thread(", src)


class LauncherTest(unittest.TestCase):
    def test_the_launcher_lends_the_main_loop_and_serves_from_a_thread(self):
        src = (desktop_ui.STATIC.parent / "__main__.py").read_text()
        self.assertIn("loop = voice_mainloop.MainLoop().install()", src)
        self.assertIn('threading.Thread(target=_serve, args=(server, loop), name="kaguya-http", daemon=True)', src)
        self.assertIn("        loop.serve()\n", src)
        self.assertIn("server.shutdown()", src)


class ServerPlaybackTest(ServerCase):
    """The server's tick: a stopped-before-the-end output is reported as such."""

    def test_a_stall_is_reported_with_its_reason_and_the_session_recovers(self):
        class Stalls(V.AudioOutput):
            name = "stalls"
            failure = ""

            def __init__(self):
                self.playing, self.checks, self.stall = False, 0, True

            def available(self):
                return V.Availability(True)

            def start(self, speech, max_seconds):
                self.playing, self.failure, self.checks = True, "", 0

            def stop(self):
                self.playing = False

            def is_playing(self):
                self.checks += 1
                if self.checks >= 2:
                    self.playing = False
                    self.failure = "output_stalled" if self.stall else ""
                return self.playing
        out = Stalls()
        self.fakes(output=out)
        self.step("listen")
        r = self.step("stop")
        self.assertEqual(r["state"], "speaking")
        r = self.step("tick")
        r = self.step("tick")
        self.assertEqual((r["state"], r["reason"], r["detail"]), ("idle", "speech_failed", "output_stalled"))
        self.assertEqual(r["message"], VC.RECOVERY["output_stalled"])
        starts = [(e["state"], e["phase"], e.get("speaking")) for e in r["events"]]
        self.assertIn(("speaking", "end", False), starts)
        # the next request, on the same session and output, speaks to the end normally
        out.stall = False
        self.step("listen")
        r = self.step("stop")
        for _ in range(5):
            if r["state"] != "speaking":
                break
            r = self.step("tick")
        self.assertEqual((r["state"], r["reason"]), ("idle", "finished"))
        audit = (self.data_dir / "audit.jsonl")
        text = audit.read_text() if audit.exists() else ""
        self.assertNotIn('"action.', text)                  # nothing was executed from speech

    def test_a_render_failure_names_text_to_speech(self):
        self.fakes(tts=FakeTTS(fail=V.ProviderFailure(AVS.NO_MAIN_LOOP)))
        self.step("listen")
        r = self.step("stop")
        self.assertEqual((r["state"], r["reason"], r["detail"]), ("idle", "speech_failed", "render_failed"))
        self.assertIn("Text to speech: speech can only be rendered on the main thread", r["message"])
        self.assertNotIn("too long", r["message"])

    def test_no_network_process_or_source_read_while_speaking(self):
        self.fakes()
        with mock.patch.object(socket, "socket", side_effect=AssertionError("socket")), \
                mock.patch.object(subprocess, "Popen", side_effect=AssertionError("process")):
            # the test client itself uses a socket, so the session is driven directly here
            s = self.srv.voice_session()
            s.start_listening()
            s.stop_listening()
            self.out.playing = False
            s.speech_finished()
        self.assertEqual(s.state, V.IDLE)
        self.assertEqual(self.tts.said, [ANSWER])


@unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
class PlaybackBrowserTest(desktop_ui.BrowserCase):
    """The core's Speaking look starts with playback and ends when it ends, or fails."""

    play = live.LiveCoreBrowserTest.play
    seed = live.LiveCoreBrowserTest.seed
    SCRIPT = r"""
  if (!(await ready())) return fail("ready");
  const looks = [];
  const watch = setInterval(() => { const v = b.dataset.voice; if (looks[looks.length - 1] !== v) looks.push(v); }, 10);
  document.querySelector('.opener[data-overlay="ask"]').click(); await sleep(150);
  const listen = document.getElementById("voice-listen");
  listen.click();
  await until(() => listen.textContent === "Stop Listening");
  listen.click();
  await until(() => document.getElementById("answer").innerText.includes("Kaguya"));
  await until(() => b.dataset.voice === "idle" && listen.textContent === "Start Listening", 4000);
  await sleep(300);
  clearInterval(watch);
  out.looks = looks; out.after = b.dataset.voice;
  out.status = document.getElementById("voice-state").textContent;
  out.answer = document.getElementById("answer").innerText;
  done();"""

    def ready(self, output):
        from .test_voice_desktop import EndsOutput  # noqa: F401  (same shape as the real one)
        self.srv.voice_providers = V.Providers(FakeInput(), FakeSTT(text="Hello, what is your name?"),
                                               FakeTTS(), output)
        VC.VoiceSettings(self.policy).set_enabled(True, True)
        real, chosen = VC.status, self.srv.voice_providers
        p = mock.patch.object(VC, "status", lambda policy, c=None, microphone=False: real(policy, chosen, microphone))
        p.start()
        self.addCleanup(p.stop)

    def test_speaking_ends_naturally_and_the_core_returns_to_idle(self):
        from .test_voice_desktop import EndsOutput
        self.seed("focused")
        self.ready(EndsOutput(plays=3))
        h, _ = self.play(self.SCRIPT)
        self.assertIn("speaking", h["looks"])
        self.assertEqual(h["looks"][-1], "idle")
        self.assertEqual(h["after"], "idle")
        self.assertNotIn("too long", h["status"])
        self.assertIn(ANSWER, h["answer"])                  # the answer stays on screen

    def test_a_stall_ends_speaking_with_its_reason_and_keeps_the_answer(self):
        class Stalls(V.AudioOutput):
            name, failure = "stalls", ""

            def __init__(self):
                self.playing, self.checks = False, 0

            def available(self):
                return V.Availability(True)

            def start(self, speech, max_seconds):
                self.playing, self.failure, self.checks = True, "", 0

            def stop(self):
                self.playing = False

            def is_playing(self):
                self.checks += 1
                if self.checks >= 3:
                    self.playing, self.failure = False, "output_stalled"
                return self.playing
        self.seed("focused")
        self.ready(Stalls())
        h, _ = self.play(self.SCRIPT)
        self.assertIn("speaking", h["looks"])
        self.assertEqual(h["after"], "idle")
        self.assertEqual(h["status"], VC.RECOVERY["output_stalled"])
        self.assertIn(ANSWER, h["answer"])


@unittest.skipUnless(os.environ.get("KAGUYA_VOICE_REAL_SPEECH") == "1",
                     "set KAGUYA_VOICE_REAL_SPEECH=1 to speak one short sentence on the real speaker")
class RealSpeechSmokeTest(unittest.TestCase):
    """Owner-invoked only: renders one short fixed sentence with the real AVSpeechSynthesizer,
    off the main thread with the main loop lent, as the desktop does, then plays it on the
    default output and reports whether playback started and completed. No microphone."""

    def test_one_short_sentence_starts_and_completes(self):
        if not AVS.runtime_present():
            self.skipTest("pyobjc-framework-AVFoundation is not installed")
        tts, speaker, report = AVS.AVSpeechTextToSpeech(), AA.SpeakerOutput(), {}
        tts.prepare()
        speaker.prepare()
        host = ML.MainLoop().install()
        self.addCleanup(host.uninstall)

        def run():
            try:
                speech = tts.synthesize("Kaguya voice check.", 10.0, vp.PROFILES["calm"])
                report["seconds"] = round(speech.seconds, 2)
                started = time.monotonic()
                speaker.start(speech, V.MAX_SPEAK_SECONDS)
                report["started_after"] = round(time.monotonic() - started, 2)
                waited = threading.Event()
                for _ in range(int((speech.seconds + 5) / 0.05)):
                    if not speaker.is_playing():
                        break
                    waited.wait(0.05)
                report["completed"] = speaker.failure == ""
                report["failure"] = speaker.failure
                report["played_for"] = round(time.monotonic() - started, 2)
                speech.discard()
            finally:
                speaker.stop()
                host.stop()
        worker = threading.Thread(target=run)
        worker.start()
        host.serve()
        worker.join(30)
        print("\nreal speech:", json.dumps(report))
        self.assertTrue(report.get("completed"), report)


if __name__ == "__main__":
    unittest.main()
