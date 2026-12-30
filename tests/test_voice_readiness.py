"""Voice readiness: one check for the CLI and the desktop, and a session that can really start.

The defect this covers: `kaguya voice status` said every provider was available, while
Start Listening in the desktop said "Voice is not ready". Status judged availability only
(packages found, model folder present), but the session's first step, loading each runtime
under the voice guard, failed for every real runtime:

- AVFoundation (microphone, speaker, speech) loads its framework through ``ctypes.dlopen``,
  which the voice session's prepare did not allow, although the model layer's prepare does
  (``model_provider.PREPARE_ALLOWS``);
- importing the vosk package pulls in its model-download helpers, which try to open a socket
  and read package metadata at import.

The session then reported a bare ``provider_unavailable``, hiding why. These tests use a
temporary data directory, fake runtimes and fake providers: no real microphone, speaker,
source folder or the owner's data. The real-launcher test reads status only.
"""

import io
import json
import os
import re
import socket
import subprocess
import sys
import textwrap
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from kaguya import views, voice as V, voice_avaudio as AA, voice_avspeech as AVS
from kaguya import voice_config as VC, voice_profile as vp, voice_vosk as VK
from kaguya.model_provider import Guard, PREPARE_ALLOWS

from . import test_desktop_interface as desktop_ui, test_live_core as live
from .test_render_study import BROWSER
from .test_voice import VoiceCase
from .test_voice_desktop import ServerCase
from .test_voice_providers import FakeAV, FakeVosk

MODEL = "vosk-model-small-en-us-0.15"
REAL_IMPORT = VK.import_runtime        # the real loader, before any test patches it
REAL_PRESENT = VK.runtime_present


class ReadyMixin:
    """Fake runtimes that say whether they are installed, on a temporary data directory, and
    helpers to configure voice. Nothing real is imported, opened or played."""

    def ready_runtimes(self):
        self.vosk_installed = self.av_installed = True
        self.permission = "authorized"
        self.loaded = []           # every runtime load: none may happen while checking status
        self.vosk, self.av = FakeVosk(), FakeAV()
        for target, name, value in (
                (VK, "runtime_present", lambda: self.vosk_installed),
                (AVS, "runtime_present", lambda: self.av_installed),
                (AA, "runtime_present", lambda: self.av_installed),
                (AA, "permission", lambda: self.permission if self.av_installed else "unknown"),
                (VK, "import_runtime", self.load("vosk", lambda: self.vosk.api)),
                (AVS, "import_runtime", self.load("avspeech", lambda: self.av.api)),
                (AA, "import_runtime", self.load("avaudio", self.no_audio))):
            p = mock.patch.object(target, name, side_effect=value)
            p.start()
            self.addCleanup(p.stop)
        AA._API.clear()
        self.addCleanup(AA._API.clear)

    def load(self, name, fn):
        def loaded():
            self.loaded.append(name)
            return fn()
        return loaded

    def no_audio(self):
        raise AssertionError("the audio framework was loaded")

    def place_model(self, name=MODEL):
        folder = self.data_dir / "models" / name
        for rel in VK.REQUIRED:
            (folder / rel).parent.mkdir(parents=True, exist_ok=True)
            (folder / rel).write_bytes(b"fake model")
        return folder

    def configure(self, enabled=True, model=True):
        vs = VC.VoiceSettings(self.policy)
        if model:
            self.place_model()
        vs.set_stt("vosk", True)
        vs.set_tts("avspeech", True)
        if model:
            vs.set_vosk_model(MODEL, True)
        vs.set_enabled(enabled, True)

    def cli_status(self):
        from kaguya import cli
        out = io.StringIO()
        with mock.patch("sys.stderr", io.StringIO()), mock.patch("sys.stdin", io.StringIO("")):
            code = cli.main(["--data-dir", str(self.data_dir), "voice", "status", "--json"], out)
        self.assertEqual(code, 0)
        return json.loads(out.getvalue())

    def desktop_status(self):
        return views.status(self.policy)["voice"]

    def assertSame(self):  # noqa: N802
        """The CLI and the desktop give the same readiness, field by field."""
        cli, desk = self.cli_status(), self.desktop_status()
        self.assertEqual(desk["available"], cli["ready"])
        for key in ("state", "label", "sentence", "roles", "enabled", "max_seconds"):
            self.assertEqual(desk[key], cli[key], key)
        if cli["enabled"]:
            self.assertEqual(desk["microphone_permission"], cli["microphone_permission"])
        return cli, desk


class ReadyCase(ReadyMixin, VoiceCase):
    def setUp(self):
        super().setUp()
        self.ready_runtimes()


class ParityTest(ReadyCase):
    def test_ready_in_the_cli_is_ready_in_the_desktop(self):
        self.configure()
        cli, desk = self.assertSame()
        self.assertTrue(cli["ready"])
        self.assertEqual((desk["state"], desk["label"]), ("ready", "Push to talk"))
        self.assertTrue(all(r["available"] for r in desk["roles"].values()))

    def test_both_read_the_same_data_directory_and_settings_file(self):
        self.configure()
        self.assertEqual(VC.settings(self.policy.store)["vosk_model"], MODEL)
        config = VC.provider_config(self.policy.store)
        self.assertEqual(config["stt_config"]["models_dir"], self.data_dir / "models")
        self.assertEqual(config["stt_config"]["model"], MODEL)
        # the desktop server builds its session from the same settings and configuration
        from kaguya_desktop import server as desktop
        srv = desktop.KaguyaServer(self.data_dir, 0, token="t")
        self.addCleanup(srv.server_close)
        self.assertEqual(srv.policy.store.data_dir, self.data_dir)
        s = srv.voice_session()
        self.assertEqual([type(p).__name__ for p in s.providers.all()],
                         ["MicrophoneInput", "VoskSpeechToText", "AVSpeechTextToSpeech",
                          "SpeakerOutput"])
        self.assertEqual(s.providers.stt.models_dir, self.data_dir / "models")
        self.assertEqual(s.providers.stt.model, MODEL)
        srv.voice.end()

    def test_a_missing_model_is_named_in_both(self):
        self.configure(model=False)
        cli, desk = self.assertSame()
        self.assertFalse(desk["available"])
        self.assertEqual(desk["label"], "Not ready")
        self.assertFalse(desk["roles"]["stt"]["available"])
        self.assertIn("Speech to text", desk["sentence"])
        self.assertIn("model", desk["sentence"].lower())
        self.assertNotIn(str(self.data_dir), json.dumps(desk))     # no path on the screen

    def test_a_missing_vosk_runtime_is_named(self):
        self.configure()
        self.vosk_installed = False
        _, desk = self.assertSame()
        self.assertFalse(desk["available"])
        self.assertIn("the vosk package", desk["sentence"])
        self.assertTrue(desk["roles"]["input"]["available"])

    def test_missing_avfoundation_is_named_for_each_role_it_takes(self):
        self.configure()
        self.av_installed = False
        _, desk = self.assertSame()
        self.assertFalse(desk["available"])
        for role in ("input", "tts", "output"):
            self.assertFalse(desk["roles"][role]["available"], role)
            self.assertIn("AVFoundation", desk["roles"][role]["reason"])
        self.assertEqual(desk["microphone_permission"], "unknown")

    def test_microphone_permission_refused_is_not_ready_and_says_where(self):
        self.configure()
        for permission in ("denied", "restricted"):
            with self.subTest(permission=permission):
                self.permission = permission
                _, desk = self.assertSame()
                self.assertFalse(desk["available"])
                self.assertFalse(desk["roles"]["input"]["available"])
                self.assertIn("Privacy & Security, Microphone", desk["sentence"])

    def test_permission_not_yet_asked_is_ready_and_says_macos_will_ask(self):
        self.configure()
        self.permission = "not_determined"
        _, desk = self.assertSame()
        self.assertTrue(desk["available"])
        self.assertIn("macOS will ask for microphone access", desk["sentence"])

    def test_voice_disabled(self):
        self.configure(enabled=False)
        _, desk = self.assertSame()
        self.assertEqual((desk["available"], desk["state"], desk["label"]), (False, "disabled", "Off"))
        self.assertIn("kaguya voice enable", desk["sentence"])

    def test_secretary_mode_paused(self):
        self.configure()
        self.policy.set_secretary_mode(False)
        _, desk = self.assertSame()
        self.assertEqual((desk["available"], desk["state"], desk["label"]), (False, "paused", "Paused"))
        self.assertIn("Secretary Mode is paused", desk["sentence"])

    def test_malformed_settings_read_as_off_never_as_an_error(self):
        path = self.data_dir / "settings.json"
        doc = json.loads(path.read_text()) if path.exists() else {"schema_version": 1}
        for bad in ("on", ["vosk"], 7, {"enabled": "yes", "stt": "cloud", "tts": 3,
                                         "vosk_model": "../../etc", "tts_voice": "/tmp/x"}):
            with self.subTest(bad=bad):
                path.write_text(json.dumps({**doc, "voice": bad}))
                _, desk = self.assertSame()
                self.assertEqual(desk["state"], "disabled")
                self.assertEqual(VC.settings(self.policy.store), VC.DEFAULTS)


class StatusTouchesNothingTest(ReadyCase):
    """Checking status reads settings and file metadata only."""

    def test_no_runtime_microphone_speaker_network_process_source_or_write(self):
        self.configure()
        source = self.data_dir.parent / "a-source"
        source.mkdir()
        (source / "notes.md").write_text("private")
        before = {p: p.read_bytes() for p in self.data_dir.rglob("*") if p.is_file()}
        opened, events, watching = [], [], [True]

        def hook(event, args):       # audit hooks cannot be removed: it records only while watching
            if not watching[0]:
                return
            if event == "open" and args and isinstance(args[0], str):
                opened.append(args[0])
            if event.startswith(("socket.", "subprocess.", "os.system", "os.posix_spawn")):
                events.append(event)
        sys.addaudithook(hook)
        with mock.patch.object(AA.MicrophoneInput, "begin", side_effect=AssertionError("mic")), \
                mock.patch.object(AA.SpeakerOutput, "start", side_effect=AssertionError("speaker")):
            for _ in range(3):
                self.cli_status()
                self.desktop_status()
        watching[0] = False
        self.assertEqual(self.loaded, [])               # no runtime imported or loaded
        self.assertEqual(events, [])                    # no socket, no process
        self.assertFalse([p for p in opened if str(source) in p])   # no source read
        after = {p: p.read_bytes() for p in self.data_dir.rglob("*") if p.is_file()}
        changed = sorted(str(p.relative_to(self.data_dir)) for p in after
                         if before.get(p) != after[p] and p.name != ".lock")
        self.assertEqual(changed, [])                   # status writes nothing


class StartListeningTest(ReadyCase, ServerCase):
    """What Start Listening does after status said ready: the real adapters, on fake runtimes."""

    def setUp(self):
        super().setUp()
        self.audio_api = None

    def test_prepare_may_load_a_native_library_and_nothing_else(self):
        def loads_a_library():
            sys.audit("ctypes.dlopen", "AVFoundation")     # what PyObjC does
            return self.av.api
        with mock.patch.object(AVS, "import_runtime", side_effect=loads_a_library):
            s = self.session(tts=AVS.AVSpeechTextToSpeech())
            self.assertTrue(s._prepare(), s.problem)
        # the allowance is the model layer's, for prepare only: any other call still refuses it
        call = V._guarded(lambda: sys.audit("ctypes.dlopen", "x"), None, self.clock, "t", "f")
        self.assertEqual((call.ok, call.reason), (False, "provider_violation"))

    def test_a_refused_load_names_the_provider_and_what_it_tried(self):
        def opens_a_socket():
            socket.socket()
        with mock.patch.object(AVS, "import_runtime", side_effect=opens_a_socket):
            s = self.session(tts=AVS.AVSpeechTextToSpeech())
            s.start_listening()
        self.assertEqual(s.state, V.IDLE)
        self.assertEqual(s.detail, "load_failed")
        self.assertEqual(s.problem, "text to speech could not be loaded: it tried to use socket.__new__.")
        self.assertIn("provider_unavailable", [e.get("reason") for e in self.events])

    def test_the_desktop_shows_the_specific_reason_not_a_generic_one(self):
        self.configure()
        self.vosk_installed = False                 # changed after the page last read status
        r = self.step("listen")
        self.assertEqual((r["state"], r["reason"], r["detail"]), ("idle", "provider_unavailable", "not_ready"))
        self.assertIn("Speech to text: the Vosk speech-to-text runtime (the vosk package) is not installed",
                      r["message"])
        self.assertNotEqual(r["message"], VC.RECOVERY["provider_unavailable"])

    def test_a_setting_changed_while_running_needs_no_restart(self):
        self.configure(enabled=False)
        self.assertEqual(self.api("/api/view/status")["voice"]["state"], "disabled")
        VC.VoiceSettings(self.policy).set_enabled(True, True)      # as `kaguya voice enable` does
        self.assertEqual(self.api("/api/view/status")["voice"]["state"], "ready")
        first = self.srv.voice_session()
        VC.VoiceSettings(self.policy).set_tts("none", True)
        self.assertEqual(self.api("/api/view/status")["voice"]["state"], "unavailable")
        self.assertIsNot(self.srv.voice_session(), first)           # rebuilt from the new settings
        self.srv.voice.end()


class VoskLoaderTest(ReadyCase):
    """The real vosk loader, against a fake package folder: the package itself (and so its
    download helpers) is never imported; only its cffi declaration and native library."""

    def setUp(self):
        super().setUp()
        self.pkg = self.data_dir.parent / "site" / "vosk"
        self.pkg.mkdir(parents=True)
        (self.pkg / "__init__.py").write_text("raise ImportError('the vosk package was imported')\n")
        (self.pkg / "libvosk.dyld").write_bytes(b"native")
        (self.pkg / "vosk_cffi.py").write_text(textwrap.dedent('''
            import json, sys
            CALLS = sys.modules["kaguya_test_vosk_calls"].calls
            NULL = None
            class Lib:
                def __getattr__(self, name):
                    def call(*args):
                        CALLS.append(name)
                        if name == "vosk_recognizer_final_result":
                            return json.dumps({"text": "hello", "result": [{"conf": 0.9}]}).encode()
                        if name == "vosk_recognizer_accept_waveform":
                            return 0
                        return object() if name.endswith("_new") else None
                    return call
            class FFI:
                NULL = None
                def dlopen(self, path):
                    CALLS.append("dlopen " + path.rsplit("/", 1)[-1])
                    return Lib()
                def string(self, raw):
                    return raw
            ffi = FFI()
        '''))
        p = mock.patch.object(VK, "_package_dir", return_value=self.pkg)
        p.start()
        self.addCleanup(p.stop)
        for name, real in (("import_runtime", REAL_IMPORT), ("runtime_present", REAL_PRESENT)):
            p = mock.patch.object(VK, name, real)      # the real loader, on the fake package
            p.start()
            self.addCleanup(p.stop)
        recorder = type(sys)("kaguya_test_vosk_calls")
        recorder.calls = []
        sys.modules["kaguya_test_vosk_calls"] = recorder       # what the fake library records
        self.addCleanup(sys.modules.pop, "kaguya_test_vosk_calls", None)
        self.calls = recorder.calls

    def test_the_package_and_its_download_helpers_are_never_imported(self):
        self.assertTrue(VK.runtime_present())
        before = set(sys.modules)
        # the real package lives in site-packages, a code folder the guard lets imports read;
        # this fake one is in a temporary folder, so its one file is declared instead
        with Guard(PREPARE_ALLOWS, reads=[str(self.pkg / "vosk_cffi.py")]) as guard:
            api = VK.import_runtime()
        self.assertEqual(guard.violations, [])
        new = set(sys.modules) - before
        self.assertFalse({"vosk", "requests", "urllib3", "tqdm", "srt"} & new, new)
        self.assertNotIn("kaguya_vosk_abi", sys.modules)       # loaded privately, not registered
        self.assertEqual(self.calls[:2], ["dlopen libvosk.dyld", "vosk_set_log_level"])
        model = api["Model"](str(self.data_dir))
        rec = api["KaldiRecognizer"](model, 16000.0)
        rec.SetWords(True)
        rec.AcceptWaveform(b"\x00\x00" * 10)
        self.assertEqual(json.loads(rec.FinalResult())["text"], "hello")
        del rec, model
        self.assertEqual(self.calls[2:], ["vosk_model_new", "vosk_recognizer_new",
                                         "vosk_recognizer_set_words",
                                         "vosk_recognizer_accept_waveform",
                                         "vosk_recognizer_final_result", "vosk_recognizer_free",
                                         "vosk_model_free"])

    def test_a_package_without_its_native_library_is_not_installed(self):
        (self.pkg / "libvosk.dyld").unlink()
        self.assertFalse(VK.runtime_present())
        self.assertIn("not installed", VK.VoskSpeechToText({"models_dir": self.data_dir / "models", "model": MODEL}).available().reason)

    def test_a_linked_native_library_is_refused(self):
        real = self.pkg / "libvosk.dyld"
        real.rename(self.pkg / "elsewhere")
        (self.pkg / "libvosk.dyld").symlink_to(self.pkg / "elsewhere")
        self.assertFalse(VK.runtime_present())


class SpeechEndTest(ReadyCase):
    """macOS 27 ends an in-memory render with no empty buffer: a quiet gap ends it."""

    def test_a_render_without_an_empty_end_buffer_finishes(self):
        import time
        # the real run loop waits up to STEP_SECONDS a step; this fake one waits a little too
        self.av = FakeAV(empty_end=False, misbehave=lambda: time.sleep(0.005))
        tts = AVS.AVSpeechTextToSpeech()
        tts.prepare()
        speech = tts.synthesize("Hello. I'm Kaguya.", 5.0, vp.PROFILES["calm"])
        self.assertGreater(speech.size, 0)
        self.assertEqual(len(self.av.utterances), 2)            # both sentences, in order

    def test_no_buffer_at_all_still_stops_at_the_deadline(self):
        self.av = FakeAV(hang=True)
        tts = AVS.AVSpeechTextToSpeech()
        tts.prepare()
        with self.assertRaises(V.ProviderTimedOut):
            tts.synthesize("Hello.", 0.05, vp.PROFILES["calm"])


@unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
class ReadinessBrowserTest(ReadyMixin, desktop_ui.BrowserCase):
    """The real page and route with real adapters on fake runtimes."""

    def setUp(self):
        super().setUp()
        self.ready_runtimes()

    play = live.LiveCoreBrowserTest.play
    seed = live.LiveCoreBrowserTest.seed
    SCRIPT = r"""
  if (!(await ready())) return fail("ready");
  document.querySelector('.opener[data-overlay="ask"]').click(); await sleep(300);
  const listen = document.getElementById("voice-listen");
  out.ui = { controls: !document.getElementById("voice-controls").hidden, disabled: listen.disabled,
    label: document.getElementById("st-voice").textContent,
    sentence: document.getElementById("st-voice-sentence").textContent,
    describedby: listen.getAttribute("aria-describedby"), help: document.getElementById("voice-help").textContent,
    posts: performance.getEntriesByType("resource").filter((e) => e.name.includes("/api/voice/")).length };
  done();"""

    def test_start_listening_is_enabled_when_ready(self):
        self.seed("focused")
        self.configure()
        h, _ = self.play(self.SCRIPT)
        self.assertEqual((h["ui"]["controls"], h["ui"]["disabled"], h["ui"]["label"]),
                         (True, False, "Push to talk"))
        self.assertIn("Press Start Listening", h["ui"]["sentence"])
        self.assertEqual(h["ui"]["posts"], 0)
        self.assertEqual(self.loaded, [])                  # status loaded no runtime

    def test_start_listening_is_disabled_with_the_specific_reason(self):
        self.seed("focused")
        cases = (("model", lambda: self.configure(model=False), "Speech to text"),
                 ("off", lambda: self.configure(enabled=False), "Voice is off"),
                 ("permission", lambda: (self.configure(), setattr(self, "permission", "denied")),
                  "Privacy & Security, Microphone"))
        for name, arrange, words in cases:
            with self.subTest(name):
                VC.VoiceSettings(self.policy).set_enabled(False, True)
                self.permission = "authorized"
                arrange()
                h, _ = self.play(self.SCRIPT)
                self.assertEqual((h["ui"]["controls"], h["ui"]["disabled"]), (True, True))
                self.assertIn(words, h["ui"]["sentence"])
                self.assertNotEqual(h["ui"]["sentence"], VC.RECOVERY["provider_unavailable"])
                self.assertEqual(h["ui"]["describedby"], "voice-help")
                self.assertEqual(h["ui"]["help"], h["ui"]["sentence"])
                self.assertEqual(h["ui"]["posts"], 0)


@unittest.skipUnless(BROWSER, "set KAGUYA_BROWSER_TESTS=1 with Chrome installed")
class RealLauncherReadinessTest(desktop_ui.ViewCase):
    """`python3 -m kaguya_desktop --data-dir <temporary>` with voice configured, rendered in
    headless Chrome. It uses the runtimes really installed on this machine, so it is skipped
    without them; it reads status only: nothing is captured, played or loaded."""

    def test_the_served_page_reports_ready(self):
        if not (VK.runtime_present() and AVS.runtime_present()):
            self.skipTest("the vosk and pyobjc-framework-AVFoundation runtimes are not installed")
        self.policy.set_secretary_mode(True)
        root = Path(__file__).resolve().parent.parent
        env = {k: v for k, v in os.environ.items() if not k.startswith("KAGUYA_")}
        run = lambda *a: subprocess.run([sys.executable, "-m", "kaguya", "--data-dir",
                                         str(self.data_dir), *a], cwd=str(root), env=env,
                                        capture_output=True, text=True, timeout=60,
                                        stdin=subprocess.DEVNULL)
        folder = self.data_dir / "models" / MODEL
        for rel in VK.REQUIRED:
            (folder / rel).parent.mkdir(parents=True, exist_ok=True)
            (folder / rel).write_bytes(b"fake model: never loaded by a status check")
        for args in (("voice", "stt", "vosk", "--yes"),
                     ("voice", "vosk-model", MODEL, "--yes"), ("voice", "tts", "avspeech", "--yes"),
                     ("voice", "enable", "--yes")):
            done = run(*args)
            self.assertEqual(done.returncode, 0, (args, done.stdout, done.stderr))
        cli = json.loads(run("voice", "status", "--json").stdout)
        if cli["microphone_permission"] in ("denied", "restricted"):
            self.skipTest("microphone access is off for this app, so voice is correctly not ready")
        self.assertTrue(cli["ready"], cli)
        proc = subprocess.Popen([sys.executable, "-m", "kaguya_desktop", "--data-dir", str(self.data_dir)],
                                cwd=str(root), env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        try:
            proc.stdout.readline()
            url = proc.stdout.readline().strip()
            base, token = url.split("/?")[0], url.split("t=")[1]
            req = urllib.request.Request(base + "/api/view/status",
                                         headers={"X-Kaguya-Token": token})
            with urllib.request.urlopen(req, timeout=20) as resp:
                served = json.loads(resp.read())["voice"]
            profile = self.data_dir.parent / "chrome-profile"
            dom = subprocess.run(
                [desktop_ui.CHROME, "--headless=new", "--disable-gpu", "--no-first-run",
                 "--disable-background-networking", "--disable-component-update", "--disable-sync",
                 "--no-default-browser-check", f"--user-data-dir={profile}",
                 "--window-size=1280,900", "--virtual-time-budget=8000", "--dump-dom", url],
                capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL).stdout
        finally:
            proc.terminate()
            proc.wait(10)
            proc.stdout.close()
        self.assertEqual((served["available"], served["state"], served["label"]),
                         (True, "ready", "Push to talk"))
        self.assertEqual(served["roles"], cli["roles"])
        self.assertIn('id="st-voice">Push to talk<', dom)
        listen = re.search(r'<button[^>]*id="voice-listen"[^>]*>', dom).group(0)
        self.assertNotIn("disabled", listen, listen)


if __name__ == "__main__":
    unittest.main()
