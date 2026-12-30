"""Milestone 16: the local speech adapters (docs/VOICE.md), against fake runtimes.

``voice_vosk`` (speech-to-text) and ``voice_avspeech`` (text-to-speech) are tested with
in-memory fakes of the Vosk package's and PyObjC's AVFoundation bindings' shapes. Neither
runtime is installed here, nothing is downloaded, and no microphone or speaker is touched:
the fake synthesizer renders into memory and nothing is ever played. Opt-in tests against
the real runtimes run only with ``KAGUYA_VOICE_REAL_TESTS=1``, and they too only render into
memory and transcribe generated silence."""

import ast
import json
import os
import socket
import unittest
from pathlib import Path
from unittest import mock

from kaguya import voice as V
from kaguya import voice_avspeech as AVS
from kaguya import voice_profile as vp
from kaguya import voice_vosk as VK

from .test_voice import Clock, FakeInput, FakeOutput, VoiceCase

ROOT = Path(__file__).resolve().parents[1]
MODEL = "vosk-model-small-en-us-0.15"


# --- a fake of the vosk package's shape ------------------------------------------------------

class FakeVosk:
    def __init__(self, text="what should i focus on today", confs=(0.9, 0.95, 0.92),
                 misbehave=None, result=None):
        self.text, self.confs, self.misbehave, self.result = text, confs, misbehave, result
        self.loaded, self.fed, self.recognizers = [], [], []
        fake = self

        class Model:
            def __init__(self, model_path=None, model_name=None, lang=None):
                if model_path is None:
                    raise AssertionError("a model must never be fetched by name")
                fake.loaded.append(model_path)

        class KaldiRecognizer:
            def __init__(self, model, rate):
                self.rate, self.words = rate, False
                fake.recognizers.append(self)

            def SetWords(self, on):
                self.words = on

            def AcceptWaveform(self, data):
                if fake.misbehave:
                    fake.misbehave()
                fake.fed.append(len(data))
                return False

            def FinalResult(self):
                if fake.result is not None:
                    return fake.result
                words = [{"word": w, "conf": c, "start": i * 0.3, "end": i * 0.3 + 0.2}
                         for i, (w, c) in enumerate(zip(fake.text.split(), fake.confs))]
                return json.dumps({"text": fake.text, "result": words})

        self.api = {"Model": Model, "KaldiRecognizer": KaldiRecognizer}


# --- a fake of PyObjC's AVFoundation shape ---------------------------------------------------

class FakeAV:
    """Renders deterministic 'audio' (one frame per character) on run-loop steps."""

    def __init__(self, rate=22050.0, markers=True, hang=False, common=AVS.FLOAT32,
                 voice_ok=True, misbehave=None, empty_end=True):
        # empty_end=False is macOS 27: no empty buffer ends an in-memory render
        self.empty_end = empty_end
        self.rate, self.markers, self.hang, self.common = rate, markers, hang, common
        self.voice_ok, self.misbehave = voice_ok, misbehave
        self.utterances, self.stops, self.pending = [], [], []
        fake = self

        class Varlist:
            def __init__(self, values):
                self.values = values

            def as_tuple(self, n):
                return tuple(self.values[:n])

        class Format:
            def sampleRate(self):
                return fake.rate

            def commonFormat(self):
                return fake.common

        class Buffer:
            def __init__(self, frames):
                self.frames = frames

            def frameLength(self):
                return self.frames

            def format(self):
                return Format()

            def floatChannelData(self):
                return [Varlist([0.25] * self.frames)]

            def int16ChannelData(self):
                return [Varlist([1000] * self.frames)]

        class Marker:
            def __init__(self, kind, offset):
                self.kind, self.offset = kind, offset

            def mark(self):
                return self.kind

            def byteSampleOffset(self):
                return self.offset

        class Utterance:
            def __init__(self, text):
                self.text = text
                self.settings = {}

            @classmethod
            def speechUtteranceWithString_(cls, text):
                u = cls(text)
                fake.utterances.append(u)
                return u

            def __getattr__(self, name):
                if name.startswith("set") and name.endswith("_"):
                    return lambda value: self.settings.__setitem__(name[3:-1], value)
                raise AttributeError(name)

        class Synth:
            @classmethod
            def alloc(cls):
                return cls()

            def init(self):
                return self

            def writeUtterance_toBufferCallback_toMarkerCallback_(self, u, on_buffer, on_marks):
                if not fake.markers:
                    raise AttributeError("no markers before macOS 14")
                fake.pending.append((u, on_buffer, on_marks))

            def writeUtterance_toBufferCallback_(self, u, on_buffer):
                fake.pending.append((u, on_buffer, None))

            def stopSpeakingAtBoundary_(self, boundary):
                fake.stops.append(boundary)

        if not markers:  # before macOS 14 the marker callback does not exist
            del Synth.writeUtterance_toBufferCallback_toMarkerCallback_

        class Voice:
            @classmethod
            def voiceWithLanguage_(cls, lang):
                return ("voice", lang) if fake.voice_ok else None

            @classmethod
            def voiceWithIdentifier_(cls, ident):
                return ("voice", ident) if fake.voice_ok else None

        class Loop:
            def runMode_beforeDate_(self, mode, date):
                if fake.misbehave:
                    fake.misbehave()
                if fake.hang or not fake.pending:
                    return True
                u, on_buffer, on_marks = fake.pending.pop(0)
                per = 4 if fake.common == AVS.FLOAT32 else 2
                if on_marks:
                    offsets = [i for i, ch in enumerate(" " + u.text) if ch == " "]
                    on_marks([Marker(1, i * per) for i in offsets] + [Marker(0, 0), Marker(2, 0)])
                on_buffer(Buffer(len(u.text)))
                if fake.empty_end:
                    on_buffer(Buffer(0))
                return True

        class RunLoop:
            @classmethod
            def currentRunLoop(cls):
                return Loop()

        class Date:
            @classmethod
            def dateWithTimeIntervalSinceNow_(cls, s):
                return s

        self.api = {"Synthesizer": Synth, "Utterance": Utterance, "Voice": Voice,
                    "default_rate": 0.5, "min_rate": 0.0, "max_rate": 1.0, "word_mark": 1,
                    "sentence_mark": 2, "RunLoop": RunLoop, "Date": Date, "mode": "default"}


class AdapterCase(VoiceCase):
    def setUp(self):
        super().setUp()
        self.models = self.data_dir.parent / "models"   # beside the data, never inside it
        self.model_dir = self.models / MODEL
        (self.model_dir / "am").mkdir(parents=True)
        (self.model_dir / "conf").mkdir()
        (self.model_dir / "am" / "final.mdl").write_bytes(b"fake")
        (self.model_dir / "conf" / "model.conf").write_text("--fake\n")
        self.addCleanup(VK.unload)
        self.vosk = FakeVosk()
        self.av = FakeAV()

    def runtimes(self, vosk=True, av=True):
        patches = [mock.patch.object(VK, "runtime_present", return_value=vosk),
                   mock.patch.object(VK, "import_runtime", side_effect=lambda: self.vosk.api),
                   mock.patch.object(AVS, "runtime_present", return_value=av),
                   mock.patch.object(AVS, "import_runtime", side_effect=lambda: self.av.api)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def assertClean(self, s):
        self.assertIn(s.state, (V.IDLE, V.PAUSED, V.CONFIRMING))
        self.assertFalse(self.inp.is_open())
        self.assertFalse(self.out.is_playing())
        self.assertIsNone(s.deadline)
        self.assertIsNone(s._speech)
        for clip in self.inp.clips:
            self.assertTrue(clip.discarded)

    def make_stt(self, **kw):
        return VK.VoskSpeechToText({"models_dir": str(self.models), "model": MODEL, **kw})

    def make_tts(self, **kw):
        return AVS.AVSpeechTextToSpeech(kw)

    def real_session(self, **kw):
        self.runtimes()
        self.stt_adapter, self.tts_adapter = self.make_stt(), self.make_tts()
        self.inp, self.out = kw.pop("input", None) or FakeInput(), FakeOutput()
        p = V.Providers(self.inp, self.stt_adapter, self.tts_adapter, self.out)
        s = V.VoiceSession(self.policy, p, clock=self.clock, sink=self.events.append, **kw)
        self.addCleanup(s.end)
        return s

    def speak(self, s):
        s.start_listening()
        self.clock.advance(1.0)
        return s.stop_listening()


# --- selection and availability -----------------------------------------------------------------

class SelectionTest(AdapterCase):
    def test_adapters_are_selected_by_name_and_unknown_names_give_null(self):
        p = V.create_providers({"stt": "vosk", "tts": "avspeech",
                                "stt_config": {"models_dir": str(self.models), "model": MODEL}})
        self.assertIsInstance(p.stt, VK.VoskSpeechToText)
        self.assertIsInstance(p.tts, AVS.AVSpeechTextToSpeech)
        self.assertIsInstance(p.input, V.NullInput)           # no audio input adapter yet
        self.assertIsInstance(p.output, V.NullOutput)
        q = V.create_providers({"stt": "whisper-cloud", "tts": "say"})
        self.assertIsInstance(q.stt, V.NullSpeechToText)
        self.assertIsInstance(q.tts, V.NullTextToSpeech)
        self.assertIsInstance(V.create_providers().stt, V.NullSpeechToText)

    def test_without_the_runtimes_both_report_why_and_nothing_is_imported(self):
        with mock.patch.object(VK, "runtime_present", return_value=False), \
                mock.patch.object(AVS, "runtime_present", return_value=False), \
                mock.patch("importlib.import_module", side_effect=AssertionError("imported")):
            p = V.Providers(stt=self.make_stt(), tts=self.make_tts())
            reasons = p.reasons()
        self.assertIn("vosk package", reasons["stt"])
        self.assertIn("pyobjc-framework-AVFoundation", reasons["tts"])
        self.assertEqual(reasons["input"], V.NOT_CONFIGURED)
        self.assertFalse(p.available())
        self.assertEqual(V.status(p)["label"], "Not available yet")

    def test_this_machine_has_neither_runtime(self):
        # Truthful: on this machine nothing is installed, so voice stays unavailable.
        p = V.create_providers({"stt": "vosk", "tts": "avspeech"})
        self.assertFalse(p.available())

    def test_the_vosk_model_folder_is_checked_without_reading_it(self):
        self.runtimes()
        self.assertTrue(self.make_stt().available().available)
        bad = {"": "no Vosk model", "../x": "plain folder", "vosk-model-a/b": "plain folder",
               "model-small": "plain folder", "vosk-model-missing": "is not there"}
        for name, why in bad.items():
            with self.subTest(name):
                self.assertIn(why, self.make_stt(model=name).available().reason)
        (self.models / "vosk-model-alias").symlink_to(self.model_dir)
        self.assertIn("is a link", self.make_stt(model="vosk-model-alias").available().reason)
        (self.model_dir / "conf" / "model.conf").unlink()
        (self.model_dir / "conf" / "model.conf").symlink_to(self.model_dir / "am" / "final.mdl")
        self.assertIn("not a Vosk model", self.make_stt().available().reason)

    def test_avspeech_configuration_is_checked(self):
        self.runtimes()
        self.assertTrue(self.make_tts().available().available)
        self.assertTrue(self.make_tts(voice="com.apple.voice.compact.en-US.Samantha").available().available)
        for kw in ({"voice": "/System/Library/x"}, {"voice": "Samantha; rm"}, {"language": "english"}):
            with self.subTest(kw):
                self.assertFalse(self.make_tts(**kw).available().available)

    def test_a_missing_voice_fails_loading_and_nothing_opens(self):
        self.av = FakeAV(voice_ok=False)
        s = self.real_session()
        self.assertEqual(s.start_listening(), V.IDLE)
        self.assertEqual(self.inp.calls, [])
        self.assertIn("provider_unavailable", [e.get("reason") for e in self.events])


# --- speech to text ---------------------------------------------------------------------------

class VoskTest(AdapterCase):
    def test_one_utterance_is_transcribed_with_confidence_and_the_audio_cleared(self):
        s = self.real_session()
        self.assertEqual(self.vosk.loaded, [])                  # nothing loaded before a start
        r = self.speak(s)
        self.assertEqual(r["state"], V.SPEAKING)
        self.assertEqual(self.vosk.loaded, [os.path.realpath(self.model_dir)])
        (rec,) = self.vosk.recognizers
        self.assertTrue(rec.words)
        self.assertEqual(rec.rate, 16000.0)
        self.assertEqual(sum(self.vosk.fed), self.inp.size)     # all of it, in pieces
        self.assertTrue(all(n <= VK.CHUNK_BYTES for n in self.vosk.fed))
        self.assertTrue(self.inp.clips[0].discarded)
        self.assertEqual(s.result["kind"], "answer")            # Ask answered the transcript

    def test_the_model_loads_once(self):
        s = self.real_session()
        self.speak(s); s.speech_finished()
        self.speak(s); s.speech_finished()
        self.assertEqual(len(self.vosk.loaded), 1)
        self.assertEqual(len(self.vosk.recognizers), 2)          # a new recognizer each time

    def test_confidence_is_the_mean_word_confidence_and_zero_without_words(self):
        stt = self.make_stt()
        self.runtimes()
        stt.prepare()
        clip = V.Clip(b"\x00" * 3200, 0.1)
        t = stt.transcribe(clip, 5)
        self.assertAlmostEqual(t.confidence, (0.9 + 0.95 + 0.92) / 3)
        self.vosk.text, self.vosk.confs = "", ()
        self.assertEqual(stt.transcribe(clip, 5), V.Transcript("", 0.0))

    def test_feeding_stops_at_the_deadline_not_after_all_the_audio(self):
        self.runtimes()
        stt = self.make_stt()
        stt.prepare()
        ticks = iter(range(10 ** 6))
        clip = V.Clip(b"\x00" * (VK.CHUNK_BYTES * 10), 2.5)
        with mock.patch.object(VK.time, "monotonic", side_effect=lambda: float(next(ticks))):
            with self.assertRaises(V.ProviderTimedOut):
                stt.transcribe(clip, 2.5)
        self.assertLess(len(self.vosk.fed), 10)

    def test_low_confidence_from_vosk_stops_before_ask(self):
        self.vosk = FakeVosk(confs=(0.2, 0.3, 0.4, 0.3, 0.2, 0.1))
        s = self.real_session()
        with mock.patch("kaguya.voice.ask.respond") as respond:
            r = self.speak(s)
        self.assertEqual(r["reason"], "low_confidence")
        respond.assert_not_called()

    def test_unusable_results_are_failures(self):
        for raw in ("not json", json.dumps({"text": 5}), "x" * (VK.MAX_RESULT_CHARS + 1)):
            with self.subTest(raw[:10]):
                self.vosk = FakeVosk(result=raw)
                s = self.real_session()
                self.assertEqual(self.speak(s)["reason"], "transcription_failed")
                VK.unload()

    def test_an_overlong_transcript_from_vosk_is_refused(self):
        self.vosk = FakeVosk(text="word " * 80, confs=(0.9,) * 80)
        s = self.real_session()
        self.assertEqual(self.speak(s)["reason"], "transcript_too_long")

    def test_vosk_may_not_use_the_network(self):
        self.vosk = FakeVosk(misbehave=lambda: socket.socket().close())
        s = self.real_session()
        self.assertEqual(self.speak(s)["reason"], "provider_violation")


# --- text to speech ---------------------------------------------------------------------------

class AVSpeechTest(AdapterCase):
    def ready(self, **kw):
        self.runtimes()
        tts = self.make_tts(**kw)
        tts.prepare()
        return tts

    def test_every_word_is_kept_and_only_split_at_sentence_ends(self):
        text = "Focus on Draft memo. Next: next step for Draft memo? Yes!"
        self.assertEqual(" ".join(AVS.sentences(text)), text)
        long = " ".join(f"Part {i}." for i in range(40))
        self.assertEqual(" ".join(AVS.sentences(long)), long)
        self.assertLessEqual(len(AVS.sentences(long)), AVS.MAX_SENTENCES)

    def test_the_profile_sets_rate_and_volume_and_kaguya_adds_onset_and_pauses(self):
        tts = self.ready()
        calm = vp.PROFILES["calm"]
        speech = tts.synthesize("One. Two words.", 5, calm)
        texts = [u.text for u in self.av.utterances]
        self.assertEqual(texts, ["One.", "Two words."])
        for u in self.av.utterances:
            self.assertAlmostEqual(u.settings["Rate"], 0.5 * calm.rate)
            self.assertAlmostEqual(u.settings["Volume"], calm.volume)
            self.assertEqual(u.settings["PitchMultiplier"], 1.0)   # pitch range not applied
        rate = 22050
        expected = int(rate * calm.onset) + len("One.") + int(rate * calm.pause) + len("Two words.")
        self.assertEqual(speech.size, expected * 2)
        self.assertAlmostEqual(speech.seconds, expected / rate)
        self.assertEqual(speech.rate, rate)

    def test_word_and_sentence_marks_become_times_only(self):
        tts = self.ready()
        speech = tts.synthesize("Hello there friend.", 5, vp.PROFILES["focused"])
        kinds = {k for _, k in speech.marks}
        self.assertEqual(kinds, {"word", "sentence"})               # phoneme marks dropped
        onset = vp.PROFILES["focused"].onset
        words = sorted(t for t, k in speech.marks if k == "word")
        self.assertEqual(len(words), 3)
        self.assertAlmostEqual(words[0], int(22050 * onset) / 22050)
        for t, _ in speech.marks:
            self.assertIsInstance(t, float)
            self.assertLessEqual(t, speech.seconds)

    def test_without_markers_there_is_audio_and_no_timing(self):
        self.av = FakeAV(markers=False)
        speech = self.ready().synthesize("Hello.", 5, vp.PROFILES["calm"])
        self.assertGreater(speech.size, 0)
        self.assertEqual(speech.marks, ())

    def test_int16_audio_is_accepted(self):
        self.av = FakeAV(common=AVS.INT16)
        self.assertGreater(self.ready().synthesize("Hello.", 5, vp.PROFILES["calm"]).size, 0)

    def test_synthesis_stops_at_its_deadline(self):
        self.av = FakeAV(hang=True)
        tts = self.ready()
        with self.assertRaises(V.ProviderTimedOut):
            tts.synthesize("Hello.", 0.05, vp.PROFILES["calm"])
        self.assertEqual(self.av.stops, [AVS.IMMEDIATE])

    def test_waiting_stops_at_the_deadline_not_after_every_step(self):
        self.av = FakeAV(hang=True)
        tts = self.ready()
        steps = []
        loop = self.av.api["RunLoop"].currentRunLoop()
        real = type(loop).runMode_beforeDate_

        def counted(self_, mode, date):
            steps.append(1)
            return real(self_, mode, date)
        ticks = iter(range(10 ** 6))
        with mock.patch.object(type(loop), "runMode_beforeDate_", counted), \
                mock.patch.object(AVS.time, "monotonic", side_effect=lambda: float(next(ticks))):
            with self.assertRaises(V.ProviderTimedOut):
                tts.synthesize("Hello.", 5, vp.PROFILES["calm"])
        self.assertLess(len(steps), 10)

    def test_it_refuses_empty_text_and_out_of_bounds_profiles(self):
        tts = self.ready()
        with self.assertRaises(V.ProviderFailure):
            tts.synthesize("  ", 5, vp.PROFILES["calm"])
        bad = vp.Profile("loud", rate=3.0, pitch_range=0, volume=1.0, pause=0, emphasis=0,
                         onset=0, visual=0, gesture=0)
        with self.assertRaises(V.ProviderFailure):
            tts.synthesize("Hello.", 5, bad)

    def test_it_receives_only_the_final_answer_and_a_profile(self):
        s = self.real_session()
        with mock.patch.object(AVS.AVSpeechTextToSpeech, "synthesize", autospec=True,
                               side_effect=AVS.AVSpeechTextToSpeech.synthesize) as synth:
            self.speak(s)
        (call,) = synth.call_args_list
        _, text, seconds, profile = call.args
        self.assertEqual(text, V.spoken_text(s.result))
        self.assertEqual(seconds, V.SYNTHESIZE_SECONDS)
        self.assertIsInstance(profile, vp.Profile)
        self.assertEqual([u.text for u in self.av.utterances], AVS.sentences(text))

    def test_it_may_not_use_the_network_or_start_a_process(self):
        for act in (lambda: socket.socket().close(), lambda: os.system(":")):
            with self.subTest():
                self.av = FakeAV(misbehave=act)
                s = self.real_session()
                self.assertEqual(self.speak(s)["reason"], "provider_violation")
                self.assertClean(s)

    def test_nothing_is_played_by_the_tts_adapter(self):
        s = self.real_session()
        self.speak(s)
        self.assertEqual([c[0] for c in self.out.calls], ["start"])   # only the output plays


# --- the boundary -----------------------------------------------------------------------------

class AdapterBoundaryTest(AdapterCase):
    def test_a_full_utterance_writes_nothing_and_leaves_no_audio_or_transcript_file(self):
        before = self.snapshot()
        roots = [self.data_dir, self.fixture_root, Path.cwd()]
        files = {r: sorted(p for p in r.rglob("*") if p.is_file()) for r in roots}
        s = self.real_session()
        self.speak(s); s.speech_finished()
        self.vosk.text = "start draft memo"
        self.speak(s); s.speech_finished(); s.decline()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual({r: sorted(p for p in r.rglob("*") if p.is_file()) for r in roots}, files)
        text = json.dumps(self.events).lower()
        for leak in ("focus on", "draft memo", "start draft", MODEL, str(self.models).lower()):
            self.assertNotIn(leak, text)

    def test_the_adapters_have_no_loop_thread_network_process_or_download(self):
        for name in ("voice_vosk.py", "voice_avspeech.py", "voice_profile.py"):
            src = (ROOT / "kaguya" / name).read_text()
            tree = ast.parse(src)
            mods = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import)
                    for a in n.names}
            mods |= {(n.module or "").split(".")[0] for n in ast.walk(tree)
                     if isinstance(n, ast.ImportFrom) and n.level == 0}
            with self.subTest(name):
                self.assertFalse(mods & {"threading", "socket", "subprocess", "asyncio", "urllib",
                                         "http", "multiprocessing", "sched", "signal", "ctypes"})
                self.assertFalse([n for n in ast.walk(tree) if isinstance(n, ast.While)])
                used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
                used |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
                self.assertFalse(used & {"open", "write_bytes", "write_text", "urlretrieve",
                                         "speakUtterance_", "system", "Popen", "Thread", "sleep",
                                         "set_secretary_mode", "run_by_id", "perform"})
        self.assertNotIn("model_name", (ROOT / "kaguya" / "voice_vosk.py").read_text().split(
            '"""', 2)[2])                                        # never fetched by name

    def test_tiers_and_registry_are_unchanged(self):
        from kaguya import automation
        before = {k: (t.tier, t.confirmation) for k, t in automation.REGISTRY.items()}
        tiers = automation.tiers(self.store)
        s = self.real_session()
        self.vosk.text = "start draft memo"
        self.speak(s); s.speech_finished(); s.confirm("yes")
        self.assertEqual({k: (t.tier, t.confirmation) for k, t in automation.REGISTRY.items()},
                         before)
        self.assertEqual(automation.tiers(self.store), tiers)


# --- opt-in: the real runtimes, never the microphone or speakers ------------------------------

@unittest.skipUnless(os.environ.get("KAGUYA_VOICE_REAL_TESTS") == "1",
                     "set KAGUYA_VOICE_REAL_TESTS=1 to run against installed speech runtimes")
class RealProviderSmokeTest(unittest.TestCase):
    def test_avspeech_renders_into_memory_only(self):
        tts = AVS.AVSpeechTextToSpeech({})
        if not tts.available().available:
            self.skipTest(tts.available().reason)
        clock = Clock()
        done = V._guarded(tts.prepare, 30, clock, "provider_unavailable", "provider_unavailable")
        self.assertTrue(done.ok, done.reason)
        made = V._guarded(lambda: tts.synthesize("Kaguya voice check.", 10, vp.PROFILES["calm"]),
                          10, clock, "speech_timeout", "speech_failed")
        self.assertTrue(made.ok, made.reason)
        self.assertGreater(made.value.seconds, 0.2)
        made.value.discard()

    def test_vosk_transcribes_generated_silence(self):
        models, model = os.environ.get("KAGUYA_VOSK_MODELS_DIR"), os.environ.get("KAGUYA_VOSK_MODEL")
        stt = VK.VoskSpeechToText({"models_dir": models, "model": model})
        if not stt.available().available:
            self.skipTest(stt.available().reason)
        clock = Clock()
        self.assertTrue(V._guarded(stt.prepare, 60, clock, "x", "x").ok)
        heard = V._guarded(lambda: stt.transcribe(V.Clip(bytes(32000), 1.0), 10), 10, clock,
                           "x", "x")
        self.assertTrue(heard.ok, heard.reason)
        self.assertEqual(heard.value.text, "")
        VK.unload()
