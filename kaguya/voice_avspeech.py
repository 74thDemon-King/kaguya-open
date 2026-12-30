"""Text-to-speech on this Mac with Apple's AVSpeechSynthesizer, in this process (Milestone 16).

Selected as text-to-speech provider ``avspeech`` (docs/VOICE.md). Nothing is bundled,
downloaded or installed: it needs PyObjC's AVFoundation bindings
(``pyobjc-framework-AVFoundation``), which the owner installs. Until then this provider
reports itself unavailable, and voice stays unavailable.

**Why AVSpeechSynthesizer.** The voices are part of macOS and run on the device, offline,
with no model download and no network; higher-quality voices are the owner's to add in
System Settings. It runs in this process through the system framework (no separate
program). Its parameters map directly onto Kaguya's bounded profile (speaking rate and
volume; Kaguya adds the onset delay and the pauses between sentences as silence itself),
it can render into memory rather than to the speakers or a file, it can stop at once, and
from macOS 14 it reports word and sentence positions in the audio, which become timing
marks for the future core or avatar. PyObjC is MIT-licensed; the voices are covered by
the macOS licence for use on the owner's Mac.

**What it does.** ``available()`` checks only that this is macOS and that the bindings are
installed, without importing them, and that the configured voice name or language is well
formed. ``prepare()`` imports the bindings and creates the synthesizer and the voice once,
under the voice guard. ``synthesize(text, max_seconds, profile)`` receives Kaguya's final
answer and a profile, and nothing else. It splits the text at sentence ends only (every word
is kept, in order), renders each sentence into memory with ``writeUtterance``, waits for the
audio in short steps up to the deadline (a bounded wait inside this one call, not a
background loop), converts it to 16-bit PCM, and returns ``Speech`` with word and sentence
marks as times only. Nothing is written to disk and nothing is played: playback is the audio
output's job. ``stop()`` stops the synthesizer at once.

**Not applied by this provider:** pitch range and emphasis (AVSpeechSynthesizer sets a fixed
pitch per utterance, not a range or per-word stress, so Kaguya keeps the voice's natural
pitch rather than imitate either), humming (it speaks words; a hum would have to be faked
from text, which Kaguya does not do) and visemes (its phoneme marks are not mapped to lip
shapes: lip positions are never guessed).

The normal tests use a fake runtime of the bindings' shape (``tests/test_voice_providers.py``).
``KAGUYA_VOICE_REAL_TESTS=1`` runs an opt-in test against the real framework, which
renders into memory and never plays to the speakers. The guard covers Python-level
operations; the framework's own native work (its synthesis threads, reading voice assets)
is below the audit hook.
"""

from __future__ import annotations

import importlib
import importlib.util
import re
import sys
import time
from array import array
from typing import Any, Dict, List, Optional

from . import voice as v
from . import voice_mainloop
from . import voice_profile as vp

NAME = "avspeech"
RUNTIME_MODULES = ("objc", "AVFoundation", "Foundation")
DEFAULT_LANGUAGE = "en-US"
MAX_SENTENCES = 20
STEP_SECONDS = 0.02
# A sentence has been rendered once buffers have arrived and none has come for this long.
# macOS ends an in-memory render with an empty buffer only on some versions (macOS 27 sends
# none, and ``isSpeaking`` stays false while rendering), so a quiet gap is the reliable end.
# Rendering runs much faster than real time, so a gap this long means the sentence is done.
QUIET_SECONDS = 0.4
# With no buffer at all for this long, the speech framework is not answering: a specific
# failure, rather than waiting out the whole deadline.
FIRST_BUFFER_SECONDS = 4.0
NO_MAIN_LOOP = ("speech can only be rendered on the main thread or where the main run loop "
                "is lent (the desktop launcher lends it)")
MAX_STEPS = 5000           # with the deadline, bounds the wait inside one call
FLOAT32, INT16 = 1, 3      # AVAudioCommonFormat values
IMMEDIATE = 0              # AVSpeechBoundaryImmediate
_LANGUAGE = re.compile(r"^[a-z]{2,3}(?:-[A-Z]{2})?$")
_VOICE_ID = re.compile(r"^com\.apple\.[A-Za-z0-9._-]{1,120}$")
_SENTENCE_END = re.compile(r"(?<=[.?!])\s+")


def runtime_present() -> bool:
    """macOS and PyObjC's AVFoundation bindings, found without importing them."""
    if sys.platform != "darwin":
        return False
    try:
        return all(importlib.util.find_spec(m) is not None for m in RUNTIME_MODULES)
    except (ImportError, ValueError):
        return False


def import_runtime() -> Dict[str, Any]:
    """Import the bindings (inside ``prepare``, under the guard) and return what is used."""
    av = importlib.import_module("AVFoundation")
    fd = importlib.import_module("Foundation")
    return {
        "Synthesizer": av.AVSpeechSynthesizer, "Utterance": av.AVSpeechUtterance,
        "Voice": av.AVSpeechSynthesisVoice,
        "default_rate": float(getattr(av, "AVSpeechUtteranceDefaultSpeechRate", 0.5)),
        "min_rate": float(getattr(av, "AVSpeechUtteranceMinimumSpeechRate", 0.0)),
        "max_rate": float(getattr(av, "AVSpeechUtteranceMaximumSpeechRate", 1.0)),
        "word_mark": int(getattr(av, "AVSpeechSynthesisMarkerMarkWord", 1)),
        "sentence_mark": int(getattr(av, "AVSpeechSynthesisMarkerMarkSentence", 2)),
        "RunLoop": fd.NSRunLoop, "Date": fd.NSDate,
        "mode": getattr(fd, "NSDefaultRunLoopMode", "kCFRunLoopDefaultMode"),
    }


def sentences(text: str) -> List[str]:
    """Split at sentence ends only. Joining the parts with single spaces gives the text back."""
    parts = [p for p in _SENTENCE_END.split(text.strip()) if p]
    if len(parts) > MAX_SENTENCES:
        parts = parts[:MAX_SENTENCES - 1] + [" ".join(parts[MAX_SENTENCES - 1:])]
    return parts


def _pcm(buffer, frames: int) -> Optional[array]:
    """One rendered buffer as 16-bit samples (first channel), or None if its format is not
    one Kaguya knows."""
    fmt = buffer.format()
    common = int(fmt.commonFormat())
    if common == FLOAT32:
        data = buffer.floatChannelData()[0]
        values = data.as_tuple(frames) if hasattr(data, "as_tuple") else tuple(data[:frames])
        return array("h", (int(max(-1.0, min(1.0, float(x))) * 32767) for x in values))
    if common == INT16:
        data = buffer.int16ChannelData()[0]
        values = data.as_tuple(frames) if hasattr(data, "as_tuple") else tuple(data[:frames])
        return array("h", (int(x) for x in values))
    return None


class AVSpeechTextToSpeech(v.TextToSpeech):
    name = NAME
    capabilities = frozenset({"rate", "volume", "onset", "pause", "word_timing"})

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        config = config or {}
        self.voice_id = config.get("voice")
        self.language = config.get("language") or DEFAULT_LANGUAGE
        self._api: Optional[Dict[str, Any]] = None
        self._synth = None
        self._voice = None

    def _config_problem(self) -> Optional[str]:
        if self.voice_id is not None and (not isinstance(self.voice_id, str)
                                          or not _VOICE_ID.match(self.voice_id)):
            return "a voice is named by its system identifier, such as com.apple.voice.compact.en-US.Samantha"
        if not isinstance(self.language, str) or not _LANGUAGE.match(self.language):
            return "a language is a code such as en-US"
        return None

    def available(self) -> v.Availability:
        if not runtime_present():
            return v.Availability(False, "the macOS speech bindings (pyobjc-framework-"
                                  "AVFoundation) are not installed; see docs/VOICE.md")
        problem = self._config_problem()
        return v.Availability(False, problem) if problem else v.Availability(True)

    def prepare(self) -> None:
        problem = self._config_problem()
        if problem:
            raise v.ProviderFailure(problem)
        try:
            self._api = import_runtime()
            self._synth = self._api["Synthesizer"].alloc().init()
        except Exception as exc:
            raise v.ProviderFailure(f"the macOS speech framework could not be loaded "
                                    f"({type(exc).__name__})")
        voices = self._api["Voice"]
        voice = (voices.voiceWithIdentifier_(self.voice_id) if self.voice_id
                 else voices.voiceWithLanguage_(self.language))
        if voice is None:
            raise v.ProviderFailure("that voice is not installed on this Mac")
        self._voice = voice

    def guard_files(self) -> Dict[str, list]:
        return {"read": []}

    def discard(self) -> None:
        self.stop()
        self._synth = self._voice = None

    def stop(self) -> None:
        if self._synth is not None:
            try:
                self._synth.stopSpeakingAtBoundary_(IMMEDIATE)
            except Exception:
                pass

    def _utterance(self, text: str, profile: vp.Profile):
        api = self._api
        u = api["Utterance"].speechUtteranceWithString_(text)
        u.setVoice_(self._voice)
        rate = api["default_rate"] * float(profile.rate)
        u.setRate_(max(api["min_rate"], min(api["max_rate"], rate)))
        u.setVolume_(max(0.0, min(1.0, float(profile.volume))))
        u.setPitchMultiplier_(1.0)
        u.setPreUtteranceDelay_(0.0)   # Kaguya adds onset and pauses as silence
        u.setPostUtteranceDelay_(0.0)
        return u

    def _render(self, text: str, profile: vp.Profile, deadline: float, limit_frames: int):
        """One sentence into memory: (samples, sample rate, marks as (frame, kind))."""
        api = self._api
        got = {"done": False, "rate": None, "bytes_per_frame": None, "frames": 0,
               "too_long": False, "last": None}
        samples = array("h")
        raw_marks: List[tuple] = []

        def on_buffer(buffer):              # runs on the main thread's run loop
            got["last"] = time.monotonic()
            frames = int(buffer.frameLength())
            if frames == 0:
                got["done"] = True
                return
            fmt = buffer.format()
            got["rate"] = float(fmt.sampleRate())
            got["bytes_per_frame"] = 4 if int(fmt.commonFormat()) == FLOAT32 else 2
            if got["frames"] + frames > limit_frames:
                got["too_long"] = got["done"] = True
                return
            part = _pcm(buffer, frames)
            if part is None:
                got["done"] = True
                got["too_long"] = True
                return
            samples.extend(part)
            got["frames"] += frames

        def on_markers(markers):
            for m in list(markers or [])[:v.MAX_MARKS]:
                kind = int(m.mark())
                if kind in (api["word_mark"], api["sentence_mark"]):
                    raw_marks.append((int(m.byteSampleOffset()),
                                      "word" if kind == api["word_mark"] else "sentence"))

        # macOS delivers the render's buffers on the main thread's run loop only. Off the
        # main thread, the main loop must be lent for this render (voice_mainloop), or
        # nothing would ever arrive.
        lender = None
        if not voice_mainloop.on_main_thread():
            lender = voice_mainloop.host()
            if lender is None:
                raise v.ProviderFailure(NO_MAIN_LOOP)
        u = self._utterance(text, profile)
        write_marked = getattr(self._synth, "writeUtterance_toBufferCallback_toMarkerCallback_", None)
        if callable(write_marked):
            write_marked(u, on_buffer, on_markers)
        else:
            self._synth.writeUtterance_toBufferCallback_(u, on_buffer)
        loop, date = api["RunLoop"], api["Date"]
        started = time.monotonic()

        def step():                       # one bounded turn of the current (main) run loop
            loop.currentRunLoop().runMode_beforeDate_(
                api["mode"], date.dateWithTimeIntervalSinceNow_(STEP_SECONDS))

        def finished() -> bool:
            now = time.monotonic()
            if got["done"]:
                return True
            if got["last"] is not None and now - got["last"] >= QUIET_SECONDS:
                return True               # rendered: no buffer for a while (see QUIET_SECONDS)
            if now > deadline:
                self.stop()
                raise v.ProviderTimedOut("speech synthesis took too long")
            if got["last"] is None and now - started > FIRST_BUFFER_SECONDS:
                self.stop()
                raise v.ProviderFailure("the macOS speech framework sent no audio")
            return False

        if lender is None:                # on the main thread: turn its run loop here
            for _ in range(MAX_STEPS):
                if finished():
                    break
                step()
            else:
                self.stop()
                raise v.ProviderTimedOut("speech synthesis took too long")
        else:                             # a worker thread: the main thread turns it for us
            try:
                loan = lender.lend(step, deadline)
            except voice_mainloop.Busy:
                self.stop()
                raise v.ProviderFailure("another speech render is in progress")
            with loan:
                if not loan.wait(finished, STEP_SECONDS, MAX_STEPS):
                    self.stop()
                    raise v.ProviderTimedOut("speech synthesis took too long")
        self.stop()                       # nothing more for this sentence may arrive later
        if got["too_long"]:
            raise v.ProviderFailure("the speech was longer than Kaguya allows")
        rate = got["rate"] or 22050.0
        per = got["bytes_per_frame"] or 2
        marks = [(offset // per, kind) for offset, kind in raw_marks]
        return samples, rate, marks

    def synthesize(self, text: str, max_seconds: float, profile: vp.Profile) -> v.Speech:
        if self._api is None or self._synth is None:
            raise v.ProviderFailure("the macOS speech framework is not loaded")
        if not isinstance(text, str) or not text.strip() or profile.problems():
            raise v.ProviderFailure("nothing valid to say")
        deadline = time.monotonic() + max(0.0, float(max_seconds))
        rendered = []
        rate = None
        for part in sentences(text):
            limit = int((rate or 48000) * v.MAX_SPEAK_SECONDS)
            samples, r, marks = self._render(part, profile, deadline, limit)
            rate = rate or r
            if r != rate:
                raise v.ProviderFailure("the voice changed its sample rate")
            rendered.append((samples, marks))
        rate = rate or 22050.0
        out = bytearray(int(rate * profile.onset) * 2)       # onset delay, as silence
        pause = bytes(int(rate * profile.pause) * 2)
        marks_out: List[tuple] = []
        for i, (samples, marks) in enumerate(rendered):
            if i:
                out.extend(pause)
            base = len(out) // 2
            marks_out += [((base + frame) / rate, kind) for frame, kind in marks]
            out.extend(samples.tobytes())
            samples[:] = array("h")
        speech = v.Speech(out, (len(out) // 2) / rate, int(rate), marks_out)
        out[:] = bytes(len(out))
        return speech
