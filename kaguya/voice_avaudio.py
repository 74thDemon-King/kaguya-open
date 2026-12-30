"""The microphone and speaker on this Mac, with Apple's AVAudioEngine, in this process
(Milestone 21, docs/VOICE.md).

Selected as audio input and output ``avaudio``, by ``voice_config`` when the owner turns
voice on. Nothing is bundled, downloaded or installed: it needs the same PyObjC AVFoundation
bindings as ``voice_avspeech`` (``pyobjc-framework-AVFoundation``), which the owner installs.
Until then both report themselves unavailable.

**Why AVAudioEngine.** It is part of macOS, runs on the device, needs no separate program,
server or port, and both reads the microphone and plays a buffer from memory: no audio file
is ever made. AVAudioRecorder would need a file; the command-line recorders would need a
process launch, which the voice guard refuses.

**The microphone** (``MicrophoneInput``) is opened only by ``begin``, which the voice session
calls only after the owner pressed Start Listening (never on a wake word, never in the
background, never on a timer). Before opening, it reads macOS's microphone permission for
the app running Kaguya: refused or restricted ends at once (``input_failed``, detail
``microphone_denied``);
not yet decided asks macOS to show its prompt (the owner answers it) and ends with detail
``microphone_requested``, so nothing is captured until the owner presses Listen again. Then
one tap on the input node collects the first channel, converted to 16 kHz 16-bit PCM, into
one in-memory buffer. It stops collecting by itself at the session's limit (15 seconds, and
``voice.MAX_AUDIO_BYTES``). ``finish`` stops the engine, removes the tap and hands the only
copy to the session as a ``Clip``; its own buffer is overwritten with zeros. ``abort`` does
the same and drops the audio. One utterance per ``begin``: a second ``begin`` while open is
refused.

**The speaker** (``SpeakerOutput``) plays one ``Speech`` buffer, the session's rendering of
Kaguya's final answer, through a player node, from memory. ``start`` returns as soon as
playback has begun; ``is_playing`` turns false when the buffer has played (by the clock,
with no completion callback) or at ``max_seconds``; ``stop`` ends it at once. ``pause`` holds
the player node, which keeps its buffer and its place in it, and ``resume`` plays on from there.
Nothing else is ever played.

**Below the guard.** Each call runs under the voice guard like every provider call. The
audio engine's own work is native: CoreAudio's I/O threads, and the tap, which runs on one of
them while the microphone is open. The tap only converts samples into the buffer; it opens
nothing and calls nothing else. It is the only Python code that runs outside a session call.

The normal tests use a fake runtime of the bindings' shape (``tests/test_voice_audio.py``).
``KAGUYA_VOICE_REAL_MIC=1`` and ``KAGUYA_VOICE_REAL_SPEAKER=1`` run opt-in tests against the
real devices, each only when the owner sets it.
"""

from __future__ import annotations

import importlib
import threading
import time
from array import array
from typing import Any, Dict, Optional

from . import voice as v
from .voice_avspeech import runtime_present  # the same bindings: macOS and PyObjC AVFoundation

NAME = "avaudio"
TAP_FRAMES = 4096
FLOAT32 = 1                     # AVAudioCommonFormat
PLAY_GRACE = 0.25               # seconds after the buffer's length before playback counts as done
# Playback is judged by the player's own render clock (the frames it has really played), not
# by a guess: ``isPlaying`` stays true after the buffer ends, so it says nothing about that.
START_SECONDS = 1.5             # the output device's start-up (about 0.5 s measured) and latency
START_STEP = 0.01
STALL_SECONDS = 1.5             # past the speech's length without finishing: the output stalled
_PAUSE = threading.Event()      # never set: only bounded pauses while playback starts
# AVAuthorizationStatus
NOT_DETERMINED, RESTRICTED, DENIED, AUTHORIZED = 0, 1, 2, 3
PERMISSION_WORDS = {NOT_DETERMINED: "not_determined", RESTRICTED: "restricted",
                    DENIED: "denied", AUTHORIZED: "authorized"}
MISSING = ("the macOS audio bindings (pyobjc-framework-AVFoundation) are not installed; "
           "see docs/VOICE.md")


def import_runtime() -> Dict[str, Any]:
    """Import the bindings (inside a guarded call) and return what is used."""
    av = importlib.import_module("AVFoundation")
    return {"Engine": av.AVAudioEngine, "Player": av.AVAudioPlayerNode,
            "Format": av.AVAudioFormat, "Buffer": av.AVAudioPCMBuffer,
            "Device": av.AVCaptureDevice, "audio": av.AVMediaTypeAudio}


_API: Dict[str, Any] = {}


def _api() -> Dict[str, Any]:
    if not _API:
        _API.update(import_runtime())
    return _API


def permission() -> str:
    """macOS's microphone permission for the app running Kaguya: ``authorized``,
    ``denied``, ``restricted``, ``not_determined``, or ``unknown`` without the bindings.
    Reads the setting only: nothing is opened, captured or asked."""
    if not runtime_present():
        return "unknown"
    try:
        api = _api()
        return PERMISSION_WORDS.get(int(api["Device"].authorizationStatusForMediaType_(api["audio"])),
                                    "unknown")
    except Exception:
        return "unknown"


def _started(result) -> bool:
    """``startAndReturnError_`` gives ``(ok, error)`` through PyObjC, or ``ok``."""
    return bool(result[0] if isinstance(result, tuple) else result)


def _samples(buffer, frames: int):
    data = buffer.floatChannelData()[0]
    return data.as_tuple(frames) if hasattr(data, "as_tuple") else tuple(data[:frames])


class MicrophoneInput(v.AudioInput):
    """One utterance from the default microphone, into memory only."""

    name = NAME
    capabilities = frozenset({"push_to_talk"})

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self._lock = threading.Lock()     # the tap (an audio thread) and the session's calls
        self._engine = None
        self._node = None
        self._buffer = bytearray()
        self._limit = 0                   # bytes
        self._capturing = False
        self._ratio = 1.0                 # input frames per 16 kHz sample
        self._pos = 0.0

    def available(self) -> v.Availability:
        if not runtime_present():
            return v.Availability(False, MISSING)
        return v.Availability(True)

    def prepare(self) -> None:
        try:
            _api()
        except Exception as exc:
            raise v.ProviderFailure(f"the macOS audio framework could not be loaded "
                                    f"({type(exc).__name__})")

    def guard_files(self) -> Dict[str, list]:
        return {"read": []}

    def _check_permission(self, api) -> None:
        device, audio = api["Device"], api["audio"]
        status = int(device.authorizationStatusForMediaType_(audio))
        if status == AUTHORIZED:
            return
        if status == NOT_DETERMINED:
            # macOS shows its own prompt; the owner answers it. Nothing is captured now.
            device.requestAccessForMediaType_completionHandler_(audio, lambda granted: None)
            raise v.ProviderRefused("input_failed", "microphone_requested")
        raise v.ProviderRefused("input_failed", "microphone_denied")

    def begin(self, max_seconds: float) -> None:
        if self._engine is not None:
            raise v.ProviderFailure("the microphone is already open")
        api = _api()
        self._check_permission(api)
        engine = api["Engine"].alloc().init()
        node = engine.inputNode()
        fmt = node.outputFormatForBus_(0)
        rate = float(fmt.sampleRate()) if fmt is not None else 0.0
        if rate <= 0 or int(fmt.channelCount()) < 1:
            raise v.ProviderRefused("input_failed", "no_microphone")
        seconds = max(0.0, min(float(max_seconds), v.MAX_LISTEN_SECONDS))
        with self._lock:
            self._buffer = bytearray()
            self._limit = min(int(seconds * v.SAMPLE_RATE) * 2, v.MAX_AUDIO_BYTES - 4096)
            self._ratio = rate / v.SAMPLE_RATE
            self._pos = 0.0
            self._capturing = True
        node.installTapOnBus_bufferSize_format_block_(0, TAP_FRAMES, fmt, self._tap)
        engine.prepare()
        if not _started(engine.startAndReturnError_(None)):
            node.removeTapOnBus_(0)
            self._clear()
            raise v.ProviderRefused("input_failed", "no_microphone")
        self._engine, self._node = engine, node

    def _tap(self, buffer, when) -> None:
        """Runs on an audio thread while open: converts and appends, and stops at the limit."""
        with self._lock:
            if not self._capturing:
                return
            frames = int(buffer.frameLength())
            values = _samples(buffer, frames)
            out = array("h")
            pos, ratio = self._pos, self._ratio
            room = (self._limit - len(self._buffer)) // 2
            while pos < frames and len(out) < room:
                x = float(values[int(pos)])
                out.append(int(max(-1.0, min(1.0, x)) * 32767))
                pos += ratio
            self._pos = pos - frames if pos >= frames else pos
            self._buffer.extend(out.tobytes())
            out = None
            if len(self._buffer) >= self._limit:
                self._capturing = False   # it stops by itself at the limit

    def _close_engine(self) -> None:
        engine, node = self._engine, self._node
        self._engine = self._node = None
        with self._lock:
            self._capturing = False
        if node is not None:
            try:
                node.removeTapOnBus_(0)
            except Exception:
                pass
        if engine is not None:
            try:
                engine.stop()
            except Exception:
                pass

    def _clear(self) -> None:
        with self._lock:
            self._buffer[:] = bytes(len(self._buffer))   # overwrite, then release
            del self._buffer[:]
            self._capturing = False

    def finish(self) -> v.Clip:
        if self._engine is None:
            raise v.ProviderFailure("the microphone is not open")
        self._close_engine()
        with self._lock:
            clip = v.Clip(self._buffer, len(self._buffer) / (2.0 * v.SAMPLE_RATE), v.SAMPLE_RATE)
        self._clear()                     # the session holds the only copy now
        return clip

    def abort(self) -> None:
        self._close_engine()
        self._clear()

    def is_open(self) -> bool:
        return self._engine is not None


class SpeakerOutput(v.AudioOutput):
    """Plays one in-memory speech buffer on the default output, and nothing else."""

    name = NAME
    capabilities = frozenset({"stop", "pause"})

    def __init__(self, config: Optional[Dict[str, Any]] = None, clock=time.monotonic):
        self.clock = clock
        self._engine = None
        self._player = None
        self._until = 0.0
        self._frames = 0
        self._held: Optional[float] = None   # when playback was held; None while it plays
        self.failure = ""               # a voice.DETAILS word when playback did not complete

    def available(self) -> v.Availability:
        if not runtime_present():
            return v.Availability(False, MISSING)
        return v.Availability(True)

    def prepare(self) -> None:
        try:
            _api()
        except Exception as exc:
            raise v.ProviderFailure(f"the macOS audio framework could not be loaded "
                                    f"({type(exc).__name__})")

    def guard_files(self) -> Dict[str, list]:
        return {"read": []}

    def start(self, speech: v.Speech, max_seconds: float) -> None:
        """Play ``speech`` on the default output, returning once it is really playing:
        the player's render clock has passed its first frame."""
        if self._engine is not None:
            self.stop()
        self.failure = ""
        if not isinstance(speech, v.Speech) or speech.size == 0 or speech.rate <= 0:
            raise v.ProviderRefused("speech_failed", "output_failed")
        seconds = min(speech.seconds, float(max_seconds))
        if speech.seconds > max_seconds:
            raise v.ProviderRefused("speech_failed", "output_failed")
        api = _api()
        samples = array("h")
        samples.frombytes(speech.data[: len(speech.data) // 2 * 2])
        frames = len(samples)
        fmt = api["Format"].alloc().initWithCommonFormat_sampleRate_channels_interleaved_(
            FLOAT32, float(speech.rate), 1, False)
        pcm = api["Buffer"].alloc().initWithPCMFormat_frameCapacity_(fmt, frames)
        if fmt is None or pcm is None:
            raise v.ProviderRefused("speech_failed", "output_failed")
        channel = pcm.floatChannelData()[0]
        for i in range(frames):
            channel[i] = samples[i] / 32768.0
        samples = None
        pcm.setFrameLength_(frames)
        engine = api["Engine"].alloc().init()
        player = api["Player"].alloc().init()
        engine.attachNode_(player)
        engine.connect_to_format_(player, engine.mainMixerNode(), fmt)
        engine.prepare()
        if not _started(engine.startAndReturnError_(None)):
            raise v.ProviderRefused("speech_failed", "output_failed")
        player.scheduleBuffer_completionHandler_(pcm, None)
        player.play()
        self._engine, self._player, self._frames = engine, player, frames
        for _ in range(int(START_SECONDS / START_STEP)):
            played = self._played()
            if played is not None and played > 0:
                break
            _PAUSE.wait(START_STEP)
        else:                           # nothing rendered: no output device, or it is busy
            self.stop()
            raise v.ProviderRefused("speech_failed", "output_not_started")
        self._until = self.clock() + seconds + STALL_SECONDS

    def _played(self) -> Optional[int]:
        """Frames the output has really played, from the player's render clock; None
        before it renders (or when it cannot say)."""
        try:
            node = self._player.lastRenderTime()
            if node is None or not node.isSampleTimeValid():
                return None
            when = self._player.playerTimeForNodeTime_(node)
            return None if when is None else int(when.sampleTime())
        except Exception:
            return None

    def is_playing(self) -> bool:
        """True while the speech is still being played. Ends when every frame has played;
        a stall past the speech's length ends it with ``failure`` = ``output_stalled``."""
        if self._engine is None:
            return False
        if self._held is not None:      # held: nothing plays, nothing has ended
            return True
        played = self._played()
        if played is not None and played >= self._frames:
            self.stop()                 # completed: every frame really played
            return False
        if self.clock() >= self._until:
            self.stop()
            self.failure = "output_stalled"
            return False
        return True

    def pause(self) -> bool:
        """Hold playback where it is. AVAudioPlayerNode keeps the scheduled buffer and its
        place in it, and its render clock stands still, so ``resume`` goes on from there.
        False when there is nothing left to hold."""
        if self._held is not None:
            return True
        if not self.is_playing():
            return False
        self._player.pause()
        self._held = self.clock()
        return True

    def resume(self) -> bool:
        if self._engine is None or self._held is None:
            return False
        self._player.play()
        self._until += self.clock() - self._held   # held time is not a stall
        self._held = None
        return True

    def stop(self) -> None:
        engine, player = self._engine, self._player
        self._engine = self._player = None
        self._held = None
        self._until = 0.0
        for close in ((lambda: player.stop()) if player is not None else None,
                      (lambda: engine.stop()) if engine is not None else None):
            if close is not None:
                try:
                    close()
                except Exception:
                    pass
