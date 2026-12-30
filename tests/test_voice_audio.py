"""Milestone 21: the microphone and speaker adapters, voice settings and the CLI.

The adapters (kaguya/voice_avaudio.py) are tested against a fake runtime of PyObjC's
AVFoundation shape: no microphone, speaker, audio device, framework or network is touched.
The fake's tap runs when the test feeds it, standing in for CoreAudio's audio thread. The
opt-in tests at the end use the real devices only when the owner sets
KAGUYA_VOICE_REAL_MIC=1 (records one utterance) or KAGUYA_VOICE_REAL_SPEAKER=1 (plays a short
tone); they are skipped otherwise, and skipped when the runtime or permission is missing.
"""

import ast
import io
import json
import os
import socket
import subprocess
import threading
import unittest
from array import array
from pathlib import Path
from unittest import mock

from kaguya import voice as V, voice_avaudio as AA, voice_config as VC
from kaguya.audit import EventType
from kaguya.errors import ConfirmationRequired

from .test_voice import Clock, FakeSTT, FakeTTS, VoiceCase

ROOT = Path(__file__).resolve().parents[1]


class FakeAudio:
    """AVAudioEngine, AVAudioPlayerNode, AVAudioFormat, AVAudioPCMBuffer and AVCaptureDevice,
    in memory. ``feed`` plays the audio thread: it calls the installed tap with buffers."""

    def __init__(self, status=AA.AUTHORIZED, rate=48000.0, channels=1, start_ok=True,
                 out_ok=True, renders=True, stall_at=None, lead=1, play_error=False):
        # The player's render clock, as AVAudioPlayerNode reports it on macOS 27: the frames
        # played so far (``lead`` at the first render; the real one starts at -512 while the
        # device spins up), advancing with ``clock``. ``isPlaying`` stays true after the end,
        # as it really does. renders=False: no output device (it never renders); stall_at:
        # the output stops advancing at that frame.
        self.renders, self.stall_at, self.lead, self.play_error = renders, stall_at, lead, play_error
        self.clock = None
        self.status, self.rate, self.channels = status, rate, channels
        self.start_ok, self.out_ok = start_ok, out_ok
        self.requests, self.taps, self.removed = [], [], []
        self.engines, self.players, self.scheduled = [], [], []
        fake = self

        class Format:
            def __init__(self, rate, channels=1):
                self._rate, self._channels = rate, channels

            def sampleRate(self):
                return self._rate

            def channelCount(self):
                return self._channels

            @classmethod
            def alloc(cls):
                return cls(0.0)

            def initWithCommonFormat_sampleRate_channels_interleaved_(self, common, rate, ch, inter):
                self._rate, self._channels = rate, ch
                return self

        class Varlist(list):
            def as_tuple(self, n):
                return tuple(self[:n])

        class InBuffer:
            def __init__(self, values):
                self.values = Varlist(values)

            def frameLength(self):
                return len(self.values)

            def floatChannelData(self):
                return [self.values]

        class PCM:
            @classmethod
            def alloc(cls):
                return cls()

            def initWithPCMFormat_frameCapacity_(self, fmt, frames):
                self.format, self.data, self.length = fmt, Varlist([0.0] * frames), 0
                return self

            def floatChannelData(self):
                return [self.data]

            def setFrameLength_(self, n):
                self.length = n

        class Node:
            def outputFormatForBus_(self, bus):
                return Format(fake.rate, fake.channels)

            def installTapOnBus_bufferSize_format_block_(self, bus, size, fmt, block):
                fake.taps.append(block)

            def removeTapOnBus_(self, bus):
                fake.removed.append(bus)

        class NodeTime:
            def isSampleTimeValid(self):
                return True

        class PlayerTime:
            def __init__(self, frames, rate):
                self.frames, self.rate = frames, rate

            def sampleTime(self):
                return self.frames

            def sampleRate(self):
                return self.rate

        class Player:
            @classmethod
            def alloc(cls):
                return cls()

            def init(self):
                self.playing, self.stopped, self.began, self.rate = False, False, None, 22050.0
                self.held = 0.0               # seconds played before a pause
                fake.players.append(self)
                return self

            def scheduleBuffer_completionHandler_(self, buffer, handler):
                fake.scheduled.append((buffer, handler))
                self.rate = buffer.format.sampleRate() if getattr(buffer, "format", None) else self.rate

            def play(self):
                if fake.play_error:
                    raise RuntimeError("the output refused to play")
                self.playing = True
                self.began = (fake.clock() if fake.clock else 0.0) - self.held

            def pause(self):
                # the player's sample time does not advance while it is paused
                self.held = (fake.clock() if fake.clock else 0.0) - self.began
                self.playing = False

            def isPlaying(self):
                return self.playing           # true even after the buffer ended, as on macOS

            def lastRenderTime(self):
                if not (self.playing and fake.renders):
                    return None
                return NodeTime()

            def playerTimeForNodeTime_(self, node):
                frames = int(((fake.clock() if fake.clock else 0.0) - self.began) * self.rate) + fake.lead
                if fake.stall_at is not None:
                    frames = min(frames, fake.stall_at)
                return PlayerTime(frames, self.rate)

            def stop(self):
                self.playing, self.stopped = False, True

        class Engine:
            @classmethod
            def alloc(cls):
                return cls()

            def init(self):
                self.running, self.attached, self.connected = False, [], []
                self.node = Node()
                fake.engines.append(self)
                return self

            def inputNode(self):
                return self.node

            def mainMixerNode(self):
                return "mixer"

            def attachNode_(self, n):
                self.attached.append(n)

            def connect_to_format_(self, a, b, fmt):
                self.connected.append((a, b, fmt))

            def prepare(self):
                pass

            def startAndReturnError_(self, err):
                ok = fake.out_ok if self.attached else fake.start_ok
                self.running = ok
                return (ok, None if ok else "error")

            def stop(self):
                self.running = False

        class Device:
            @classmethod
            def authorizationStatusForMediaType_(cls, media):
                return fake.status

            @classmethod
            def requestAccessForMediaType_completionHandler_(cls, media, handler):
                fake.requests.append(media)

        self.InBuffer = InBuffer
        self.api = {"Engine": Engine, "Player": Player, "Format": Format, "Buffer": PCM,
                    "Device": Device, "audio": "soun"}

    def feed(self, seconds, value=0.5, frames=AA.TAP_FRAMES):
        """Seconds of audio at the input rate, through the last installed tap."""
        total = int(seconds * self.rate)
        tap = self.taps[-1]
        while total > 0:
            n = min(frames, total)
            tap(self.InBuffer([value] * n), None)
            total -= n

    def running(self):
        return [e for e in self.engines if e.running]


class AudioCase(VoiceCase):
    def setUp(self):
        super().setUp()
        self.audio = FakeAudio()
        AA._API.clear()
        for p in (mock.patch.object(AA, "runtime_present", return_value=True),
                  mock.patch.object(AA, "import_runtime", side_effect=lambda: self.audio.api)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(AA._API.clear)

    def real(self, **kw):
        """A session with the real adapters (on the fake runtime) and fake speech."""
        self.audio.clock = self.clock          # the fake output plays on the test's clock
        self.mic = AA.MicrophoneInput()
        self.speaker = AA.SpeakerOutput(clock=self.clock)
        return self.session(input=self.mic, output=self.speaker, **kw)


# --- the microphone ------------------------------------------------------------------------

class MicrophoneTest(AudioCase):
    def test_nothing_is_opened_until_start_listening(self):
        s = self.real()
        self.assertEqual(self.audio.engines, [])
        self.assertEqual(self.audio.taps, [])
        self.assertFalse(self.mic.is_open())
        s.start_listening()
        self.assertEqual(s.state, V.LISTENING)
        self.assertEqual(len(self.audio.taps), 1)
        self.assertTrue(self.mic.is_open())
        self.assertEqual(len(self.audio.running()), 1)

    def test_one_utterance_into_memory_at_16_khz(self):
        s = self.real()
        s.start_listening()
        self.audio.feed(1.0)
        self.clock.advance(1.0)
        r = s.stop_listening()
        self.assertTrue(r["spoken"], r)
        (size,) = self.stt.heard
        self.assertAlmostEqual(size, 2 * V.SAMPLE_RATE, delta=4)     # 1 s of 16-bit 16 kHz
        self.assertFalse(self.mic.is_open())
        self.assertEqual(self.audio.running(), [self.audio.engines[-1]])   # only the speaker
        self.assertEqual(self.audio.removed, [0])                    # the tap is gone
        self.assertEqual(len(self.mic._buffer), 0)                   # nothing left behind

    def test_the_samples_are_converted_not_invented(self):
        self.audio.rate = 16000.0
        mic = AA.MicrophoneInput()
        mic.begin(5)
        self.audio.feed(0.1, value=0.5)
        clip = mic.finish()
        samples = array("h")
        samples.frombytes(clip.data)
        self.assertEqual(len(samples), 1600)
        self.assertEqual(set(samples), {int(0.5 * 32767)})
        self.assertEqual(clip.rate, V.SAMPLE_RATE)
        clip.discard()

    def test_it_stops_by_itself_at_the_time_limit(self):
        mic = AA.MicrophoneInput()
        mic.begin(V.MAX_LISTEN_SECONDS)
        self.audio.feed(V.MAX_LISTEN_SECONDS + 5)
        self.assertFalse(mic._capturing)
        clip = mic.finish()
        self.assertEqual(clip.size, int(V.MAX_LISTEN_SECONDS * V.SAMPLE_RATE) * 2)
        self.assertLessEqual(clip.size, V.MAX_AUDIO_BYTES)
        self.assertLessEqual(clip.seconds, V.MAX_LISTEN_SECONDS)
        clip.discard()

    def test_a_shorter_limit_bounds_the_size(self):
        mic = AA.MicrophoneInput()
        mic.begin(2.0)
        self.audio.feed(6.0)
        clip = mic.finish()
        self.assertEqual(clip.size, 2 * V.SAMPLE_RATE * 2)
        clip.discard()

    def test_one_utterance_per_begin(self):
        mic = AA.MicrophoneInput()
        mic.begin(5)
        with self.assertRaises(V.ProviderFailure):
            mic.begin(5)
        clip = mic.finish()
        clip.discard()
        self.audio.feed(1.0)                          # a late buffer after finish: dropped
        self.assertEqual(len(mic._buffer), 0)
        with self.assertRaises(V.ProviderFailure):
            mic.finish()

    def test_cancel_stops_capture_and_drops_the_audio(self):
        s = self.real()
        s.start_listening()
        self.audio.feed(1.0)
        self.assertGreater(len(self.mic._buffer), 0)
        self.assertEqual(s.cancel(), V.IDLE)
        self.assertFalse(self.mic.is_open())
        self.assertEqual(len(self.mic._buffer), 0)
        self.assertEqual(self.stt.heard, [])          # nothing transcribed
        self.assertEqual(self.tts.said, [])
        self.assertEqual(self.audio.running(), [])

    def test_the_session_discards_the_clip_before_ask(self):
        clips, seen = [], []

        class Keeps(FakeSTT):
            def transcribe(self, clip, max_seconds):
                clips.append(clip)
                return super().transcribe(clip, max_seconds)
        real = V.ask.respond

        def respond(policy, text, *a, **k):
            seen.append((text, clips[0].discarded))     # what Ask gets, and the audio by then
            return real(policy, text, *a, **k)
        s = self.real(stt=Keeps(clock=self.clock, text="Hello, what is your name?"))
        with mock.patch("kaguya.voice.ask.respond", side_effect=respond):
            s.start_listening()
            self.audio.feed(0.5)
            s.stop_listening()
        self.assertEqual(seen, [("Hello, what is your name?", True)])   # one transcript; audio gone

    def test_permission_refused_or_restricted_captures_nothing(self):
        for status in (AA.DENIED, AA.RESTRICTED):
            with self.subTest(status=status):
                self.audio = FakeAudio(status=status)
                AA._API.clear()
                self.events.clear()
                s = self.real()
                s.start_listening()
                self.assertEqual(s.state, V.IDLE)
                self.assertIn("input_failed", self.reasons())        # the fixed event reason
                self.assertEqual(s.detail, "microphone_denied")           # the cause, for the screen
                self.assertEqual(self.audio.taps, [])
                self.assertEqual(self.audio.running(), [])
                self.assertIn("System Settings", VC.RECOVERY["microphone_denied"])

    def test_permission_not_yet_asked_lets_macos_ask_and_captures_nothing(self):
        self.audio = FakeAudio(status=AA.NOT_DETERMINED)
        AA._API.clear()
        s = self.real()
        s.start_listening()
        self.assertEqual(self.audio.requests, ["soun"])
        self.assertEqual(self.audio.taps, [])
        self.assertEqual(s.state, V.IDLE)
        self.assertIn("input_failed", self.reasons())
        self.assertEqual(s.detail, "microphone_requested")
        self.assertIn("Nothing was recorded", VC.RECOVERY["microphone_requested"])

    def test_no_input_device(self):
        self.audio = FakeAudio(rate=0.0)
        AA._API.clear()
        s = self.real()
        s.start_listening()
        self.assertIn("input_failed", self.reasons())
        self.assertEqual(s.detail, "no_microphone")
        self.assertEqual(s.state, V.IDLE)

    def test_the_engine_failing_to_start_leaves_nothing_open(self):
        self.audio = FakeAudio(start_ok=False)
        AA._API.clear()
        s = self.real()
        s.start_listening()
        self.assertEqual(s.state, V.IDLE)
        self.assertEqual(self.audio.removed, [0])
        self.assertFalse(self.mic.is_open())

    def test_paused_refuses_capture(self):
        s = self.real()
        self.policy.set_secretary_mode(False)
        with self.assertRaises(V.VoiceRefused):
            s.start_listening()
        self.assertEqual(self.audio.engines, [])

    def test_paused_while_listening_closes_the_microphone(self):
        s = self.real()
        s.start_listening()
        self.audio.feed(0.5)
        s.pause()
        self.assertEqual(s.state, V.PAUSED)
        self.assertFalse(self.mic.is_open())
        self.assertEqual(len(self.mic._buffer), 0)
        self.assertEqual(self.audio.running(), [])

    def test_permission_reads_the_setting_only(self):
        self.assertEqual(AA.permission(), "authorized")
        self.audio.status = AA.DENIED
        self.assertEqual(AA.permission(), "denied")
        self.assertEqual(self.audio.requests, [])
        self.assertEqual(self.audio.engines, [])
        with mock.patch.object(AA, "runtime_present", return_value=False):
            self.assertEqual(AA.permission(), "unknown")


# --- the speaker ----------------------------------------------------------------------------

class SpeakerTest(AudioCase):
    def test_only_the_final_answer_is_rendered_and_played(self):
        s = self.real(stt=FakeSTT(clock=self.clock, text="Hello, what is your name?"))
        s.start_listening()
        self.audio.feed(0.5)
        r = s.stop_listening()
        self.assertEqual(self.tts.said, ["Hello. I'm Kaguya, your local-first secretary."])
        self.assertEqual(len(self.audio.scheduled), 1)
        (pcm, handler), = self.audio.scheduled
        self.assertIsNone(handler)                                    # no completion callback
        self.assertEqual(pcm.length, len(self.tts.made[0].data) // 2)
        self.assertEqual(r["kind"], "conversation")
        self.assertEqual(s.state, V.SPEAKING)
        self.assertTrue(self.speaker.is_playing())

    def test_playback_ends_by_the_clock_and_clears(self):
        s = self.real()
        s.start_listening()
        self.audio.feed(0.5)
        s.stop_listening()
        self.clock.advance(self.tts.seconds + AA.PLAY_GRACE + 0.01)
        self.assertFalse(self.speaker.is_playing())
        self.assertEqual(s.speech_finished(), V.IDLE)
        self.assertIsNone(s._speech)
        self.assertTrue(self.tts.made[0].discarded)
        self.assertTrue(self.audio.players[-1].stopped)
        self.assertEqual(self.audio.running(), [])

    def test_interrupt_stops_at_once(self):
        s = self.real()
        s.start_listening()
        self.audio.feed(0.5)
        s.stop_listening()
        self.assertEqual(s.interrupt(), V.IDLE)
        self.assertFalse(self.speaker.is_playing())
        self.assertTrue(self.audio.players[-1].stopped)

    def test_pause_stops_playback(self):
        s = self.real()
        s.start_listening()
        self.audio.feed(0.5)
        s.stop_listening()
        s.pause()                                         # what the server does when paused
        self.assertEqual(s.state, V.PAUSED)
        self.assertTrue(self.audio.players[-1].stopped)
        self.assertFalse(self.speaker.is_playing())

    def test_a_speaker_that_fails_to_start_is_an_error_not_speaking(self):
        self.audio = FakeAudio(out_ok=False)
        AA._API.clear()
        s = self.real()
        s.start_listening()
        self.audio.feed(0.5)
        r = s.stop_listening()
        self.assertFalse(r["spoken"])
        self.assertEqual((r["reason"], s.detail), ("speech_failed", "output_failed"))
        self.assertEqual(s.state, V.IDLE)
        self.assertNotIn(V.SPEAKING, [e["state"] for e in self.events if e["phase"] == "start"])

    def test_a_speech_longer_than_allowed_is_refused(self):
        speaker = AA.SpeakerOutput(clock=self.clock)
        with self.assertRaises(V.ProviderRefused):
            speaker.start(V.Speech(b"\x00" * 100, 90.0), V.MAX_SPEAK_SECONDS)
        self.assertEqual(self.audio.engines, [])

    def test_a_proposal_is_spoken_as_a_proposal_and_waits_for_the_screen(self):
        s = self.real(stt=FakeSTT(clock=self.clock, text="start draft memo"))
        s.start_listening()
        self.audio.feed(0.5)
        r = s.stop_listening()
        self.assertEqual(r["kind"], "action_proposal")
        (said,) = self.tts.said
        self.assertTrue(said.startswith("Proposed, not done"), said)
        self.assertTrue(said.endswith(V.CONFIRMATION_NOTICE))
        self.clock.advance(self.tts.seconds + 1)
        self.assertEqual(s.speech_finished(), V.CONFIRMING)
        self.assertEqual(self.commitment(self.memo.id).state, "open")   # nothing done


# --- lifecycle, isolation and leaks --------------------------------------------------------

class LifecycleTest(AudioCase):
    def cycle(self, s, text="Hello, what is your name?"):
        self.stt.text = text
        s.start_listening()
        self.audio.feed(0.3)
        self.clock.advance(0.5)
        s.stop_listening()
        self.clock.advance(self.tts.seconds + 1)
        self.speaker.is_playing()
        s.speech_finished()

    def test_repeated_sessions_leak_nothing(self):
        threads = threading.active_count()
        s = self.real()
        for _ in range(25):
            self.cycle(s)
            self.assertEqual(s.state, V.IDLE)
            self.assertFalse(self.mic.is_open())
            self.assertFalse(self.speaker.is_playing())
            self.assertEqual(len(self.mic._buffer), 0)
        self.assertEqual(self.audio.running(), [])
        self.assertEqual(len(self.audio.removed), 25)
        self.assertEqual(threading.active_count(), threads)
        self.assertLessEqual(len(s.events), V.MAX_EVENTS)
        self.assertTrue(all(c.discarded for c in self.tts.made))

    def test_no_file_socket_process_or_thread_is_used(self):
        before = set(os.listdir(self.tmp))
        boom = mock.Mock(side_effect=AssertionError("not allowed"))
        with mock.patch.object(socket, "socket", boom), mock.patch.object(subprocess, "Popen", boom), \
                mock.patch.object(threading.Thread, "start", boom), \
                mock.patch.object(threading, "Timer", boom):
            s = self.real()
            self.cycle(s)
            s.end()
        boom.assert_not_called()
        self.assertEqual(set(os.listdir(self.tmp)), before)      # no audio file anywhere

    def test_the_audio_modules_have_no_loop_thread_timer_process_or_network(self):
        for name in ("voice_avaudio.py", "voice_config.py"):
            text = (ROOT / "kaguya" / name).read_text()
            tree = ast.parse(text)
            calls = {n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
                     for n in ast.walk(tree) if isinstance(n, ast.Call)}
            for banned in ("Thread", "Timer", "Popen", "run", "system", "socket", "urlopen",
                           "create_connection", "open", "write", "sleep", "call_later"):
                self.assertNotIn(banned, calls, (name, banned))
            for word in ("import subprocess", "import socket", "import asyncio", "urllib",
                         "http.client", "while True"):
                self.assertNotIn(word, text, (name, word))
            whiles = [n for n in ast.walk(tree) if isinstance(n, ast.While)]
            self.assertLessEqual(len(whiles), 1, name)    # the tap's bounded conversion only

    def test_nothing_is_stored_but_the_safe_audit_record(self):
        before = {p.name: p.read_bytes() for p in self.data_dir.iterdir()
                  if p.is_file() and p.name not in (".lock", "audit.jsonl")}
        s = self.real(audit=self.store.audit)
        self.cycle(s, "what should I focus on today?")
        after = {p.name: p.read_bytes() for p in self.data_dir.iterdir()
                 if p.is_file() and p.name not in (".lock", "audit.jsonl")}
        self.assertEqual(after, before)
        records = [e for e in self.store.audit.read_all() if e.event_type == EventType.VOICE_UTTERANCE]
        self.assertTrue(records)
        dumped = json.dumps([e.details for e in records])
        for leak in ("focus", "today", "Draft", "\\u0002"):
            self.assertNotIn(leak, dumped)


# --- settings, status and the CLI ------------------------------------------------------------

class VoiceSettingsTest(AudioCase):
    def test_off_by_default_with_nothing_selected(self):
        s = VC.settings(self.store)
        self.assertEqual(s, VC.DEFAULTS)
        p = VC.providers(self.store)
        self.assertEqual([x.name for x in p.all()], ["none"] * 4)
        st = VC.status(self.policy)
        self.assertEqual((st["state"], st["label"], st["ready"]), (VC.DISABLED, "Off", False))

    def test_changes_need_confirmation_and_are_audited(self):
        book = VC.VoiceSettings(self.policy)
        with self.assertRaises(ConfirmationRequired):
            book.set_enabled(True)
        self.assertFalse(VC.settings(self.store)["enabled"])
        self.assertEqual(book.set_enabled(True, confirmed=True), (False, True))
        book.set_stt("vosk", True)
        book.set_vosk_model("vosk-model-small-en-us-0.15", True)
        book.set_tts("avspeech", True)
        changed = [e.details for e in self.store.audit.read_all() if e.event_type == EventType.SETTINGS_CHANGED]
        self.assertEqual([d["setting"] for d in changed][-4:],
                         ["voice.enabled", "voice.stt", "voice.vosk_model", "voice.tts"])
        refused = [e.details for e in self.store.audit.read_all() if e.event_type == EventType.SETTINGS_REFUSED]
        self.assertEqual(refused[-1], {"setting": "voice.enabled", "reason": "not confirmed"})
        stored = json.loads((self.data_dir / "settings.json").read_text())["voice"]
        self.assertEqual(set(stored), set(VC.DEFAULTS))           # names only: no audio or text

    def test_unknown_providers_and_unsafe_model_names_are_refused(self):
        book = VC.VoiceSettings(self.policy)
        for bad in ("../vosk-model-x", "/tmp/vosk-model-x", "vosk-model-x/../../etc", "model", "~"):
            with self.subTest(bad=bad), self.assertRaises(VC.VoiceSettingsError):
                book.set_vosk_model(bad, True)
        with self.assertRaises(VC.VoiceSettingsError):
            book.set_stt("whisper-cloud", True)
        with self.assertRaises(VC.VoiceSettingsError):
            book.set_tts("say", True)
        with self.assertRaises(VC.VoiceSettingsError):
            book.set_tts_voice("Samantha; rm -rf", True)
        self.assertEqual(VC.settings(self.store), VC.DEFAULTS)

    def test_on_selects_the_audio_adapters_and_the_configured_folder(self):
        book = VC.VoiceSettings(self.policy)
        book.set_enabled(True, True)
        book.set_stt("vosk", True)
        book.set_vosk_model("vosk-model-small-en-us-0.15", True)
        book.set_tts("avspeech", True)
        p = VC.providers(self.store)
        self.assertEqual([x.name for x in p.all()], ["avaudio", "vosk", "avspeech", "avaudio"])
        self.assertEqual(p.stt.models_dir, self.data_dir / "models")
        self.assertEqual(p.stt.model, "vosk-model-small-en-us-0.15")
        self.assertEqual(self.audio.engines, [])                  # choosing opens nothing

    def test_status_states(self):
        book = VC.VoiceSettings(self.policy)
        book.set_enabled(True, True)
        st = VC.status(self.policy)
        self.assertEqual(st["state"], VC.UNAVAILABLE)
        self.assertIn("Speech to text", st["sentence"])
        ready = V.Providers(self.providers().input, self.stt, self.tts, self.out)
        self.assertEqual(VC.status(self.policy, ready)["state"], VC.READY)
        self.assertEqual(VC.status(self.policy, ready)["label"], "Push to talk")
        self.policy.set_secretary_mode(False)
        self.assertEqual(VC.status(self.policy, ready)["state"], VC.PAUSED)
        self.assertNotIn("microphone_permission", VC.status(self.policy))
        self.assertEqual(VC.status(self.policy, microphone=True)["microphone_permission"], "authorized")

    def test_every_recovery_reason_is_a_fixed_reason(self):
        self.assertLessEqual(set(VC.RECOVERY), V.REASONS | V.DETAILS)
        self.assertFalse(V.DETAILS & V.REASONS)   # the event contract the core mirrors is unchanged
        self.assertEqual(VC.recovery("input_failed", "microphone_denied"), VC.RECOVERY["microphone_denied"])
        self.assertEqual(VC.recovery("input_failed"), VC.RECOVERY["input_failed"])
        self.assertEqual(VC.recovery(None), "")
        for reason in ("microphone_denied", "microphone_requested", "no_microphone", "output_failed",
                       "low_confidence", "empty_transcript", "provider_unavailable", "secretary_mode_off"):
            self.assertTrue(VC.RECOVERY[reason])


class VoiceCliTest(AudioCase):
    def run_cli(self, *args):
        from kaguya import cli
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stderr", err), mock.patch("sys.stdin", io.StringIO("")):
            code = cli.main(["--data-dir", str(self.data_dir), *args], out)
        return code, out.getvalue(), err.getvalue()

    def test_status_says_what_is_missing_and_never_opens_anything(self):
        code, out, _ = self.run_cli("voice", "status")
        self.assertEqual(code, 0)
        for line in ("Voice: Off", "Microphone permission: allowed", "Push to talk only",
                     "Speech to text: none"):
            self.assertIn(line, out)
        self.assertEqual(self.audio.engines, [])
        code, out, _ = self.run_cli("voice", "status", "--json")
        self.assertEqual(json.loads(out)["state"], "disabled")

    def test_changes_need_yes(self):
        code, out, err = self.run_cli("voice", "enable")
        self.assertNotEqual(code, 0)
        self.assertFalse(VC.settings(self.store)["enabled"])
        code, out, _ = self.run_cli("voice", "enable", "--yes")
        self.assertEqual(code, 0)
        self.assertIn("(audited)", out)
        self.assertTrue(VC.settings(self.store)["enabled"])
        for args in (("stt", "vosk"), ("vosk-model", "vosk-model-small-en-us-0.15"), ("tts", "avspeech"),
                     ("disable",)):
            code, out, _ = self.run_cli("voice", *args, "--yes")
            self.assertEqual(code, 0, (args, out))
        self.assertFalse(VC.settings(self.store)["enabled"])
        code, _, err = self.run_cli("voice", "vosk-model", "../models", "--yes")
        self.assertEqual(code, 2)
        self.assertIn("plain folder name", err)


# --- opt-in: the real devices -------------------------------------------------------------------

@unittest.skipUnless(os.environ.get("KAGUYA_VOICE_REAL_MIC") == "1",
                     "set KAGUYA_VOICE_REAL_MIC=1 to record one short utterance from the real microphone")
class RealMicrophoneTest(unittest.TestCase):
    """Records about two seconds from the real microphone into memory, then discards it.
    Nothing is written, sent or played. Skipped without the runtime or the permission."""

    def test_one_bounded_utterance_from_the_real_microphone(self):
        import time as _time
        if not AA.runtime_present():
            self.skipTest("pyobjc-framework-AVFoundation is not installed")
        if AA.permission() != "authorized":
            self.skipTest(f"microphone permission is {AA.permission()}: grant it in System Settings first")
        mic = AA.MicrophoneInput()
        mic.prepare()
        mic.begin(3.0)
        try:
            _time.sleep(2.0)
        finally:
            clip = mic.finish()
        self.assertFalse(mic.is_open())
        self.assertGreater(clip.size, 0)
        self.assertLessEqual(clip.seconds, 3.0)
        clip.discard()
        self.assertTrue(clip.discarded)


@unittest.skipUnless(os.environ.get("KAGUYA_VOICE_REAL_SPEAKER") == "1",
                     "set KAGUYA_VOICE_REAL_SPEAKER=1 to play a short quiet tone on the real speaker")
class RealSpeakerTest(unittest.TestCase):
    def test_a_short_tone_plays_and_stops(self):
        import math
        import time as _time
        if not AA.runtime_present():
            self.skipTest("pyobjc-framework-AVFoundation is not installed")
        rate = 22050
        tone = array("h", (int(2000 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(rate // 2)))
        out = AA.SpeakerOutput()
        out.prepare()
        out.start(V.Speech(tone.tobytes(), 0.5, rate), 2.0)
        self.assertTrue(out.is_playing())
        _time.sleep(0.9)
        self.assertFalse(out.is_playing())
        out.stop()


if __name__ == "__main__":
    unittest.main()
