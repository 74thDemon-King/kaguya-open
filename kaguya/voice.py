"""The voice layer (Milestones 15 and 16, docs/VOICE.md).

Voice is another way to reach the one Ask boundary, never a second one::

    explicit start -> bounded audio -> bounded transcript -> audio discarded
      -> continuity.respond (reads an immediate follow-up, then asks ask.respond:
         deterministic interpretation and grounded answer, optional validated local-model
         phrasing) -> the final answer, made readable
      -> text-to-speech with a presentation profile -> speaking
      -> confirming (an action proposal) -> the owner's explicit answer
      -> actions.run_by_id -> the automation dispatcher

This module holds no question parser and no action path of its own: what a request
means, what is true and what may change are decided by ``ask`` and the dispatcher. A
speech provider never answers anything: speech-to-text returns a transcript and a
confidence, and text-to-speech receives only Kaguya's final answer (``spoken_text``)
and a bounded presentation profile (``voice_profile``) that cannot carry words.

**States** (``STATES``) and **transitions** (``TRANSITIONS``) are explicit. Any other
transition is refused with ``VoiceRefused`` and changes nothing. Between calls the
session rests in ``idle``, ``paused``, ``speaking`` or ``confirming``; ``listening``
lasts until the owner stops or cancels it, or until its time limit; ``thinking`` and
``error`` never outlast the call that entered them. An error always ends in ``idle``
or ``paused``, with the input closed, the output stopped and every buffer cleared.

**Providers** are four replaceable, in-process interfaces: ``AudioInput``,
``SpeechToText``, ``TextToSpeech`` and ``AudioOutput``. ``create_providers`` selects
the two adapters of Milestone 16 by name: ``voice_vosk`` (speech-to-text) and
``voice_avspeech`` (text-to-speech), and from Milestone 21 the microphone and speaker of
``voice_avaudio`` (AVAudioEngine). All stay unavailable until the owner installs their
runtime and turns voice on (``voice_config``); nothing is downloaded or installed here.

Every provider call, including loading (``prepare``), runs under
``model_provider.Guard`` (the same guard as a model call): any socket, DNS lookup,
process launch, fork, exec, file write, rename, removal or thread left running is
refused, the result is discarded and the session ends in ``error``. Loading may read
only the files a provider declares (``guard_files``). A call is timed against its
deadline; a late result is discarded. There is no preemption, no thread, no timer and
no loop here: a deadline that passes between calls is enforced on the next call
(``expire``).

**Privacy.** Audio lives only in memory, in a ``Clip`` or ``Speech`` buffer that is
zeroed as soon as it has been used. A transcript lives only for its one request and
is passed to Ask; nothing here stores it. Visual events (``VoiceEvent``) and audit
records carry only presentation data (state, phase, profile and behavior names,
bounded numbers, timing marks without words, a fixed reason and a correlation id):
never audio, transcripts, prompts, answers, model output, source text or paths. By
default nothing is written at all; an interface that passes ``audit`` gets one
``voice.utterance`` record per utterance with that safe metadata only.

**Humming** is off by default. When the owner turns it on for a session, and the
text-to-speech provider declares a ``hum`` capability, Kaguya may hum once, briefly
(``HUM_SECONDS``), only while idle and only when the profile allows it. Any change of
state stops it first. No shipped provider can hum, so no hum is ever produced in this
version.
"""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import actions, ask, continuity, manner  # ask: reached through continuity.respond
from . import voice_profile as vp
from .audit import EventType, Outcome
from .errors import KaguyaError
# The one provider guard, and its one loading allowance (a native library may be loaded while
# a provider prepares, and only then), exactly as the model layer uses them.
from .model_provider import Guard, PREPARE_ALLOWS
from .projects import ProjectBook
from .secret_scan import RegexSecretsScanner

# --- states and transitions --------------------------------------------------------------

PAUSED, IDLE, LISTENING, THINKING, SPEAKING, CONFIRMING, ERROR = (
    "paused", "idle", "listening", "thinking", "speaking", "confirming", "error")
STATES = (PAUSED, IDLE, LISTENING, THINKING, SPEAKING, CONFIRMING, ERROR)

TRANSITIONS: Dict[str, frozenset] = {
    PAUSED: frozenset({IDLE}),                                    # resume (Secretary Mode on)
    IDLE: frozenset({LISTENING, THINKING, PAUSED}),               # explicit start; an answer to say; pause
    LISTENING: frozenset({THINKING, IDLE, ERROR, PAUSED}),        # microphone closed; cancel; failure
    THINKING: frozenset({SPEAKING, IDLE, ERROR, PAUSED}),         # validated answer; cancel; failure
    SPEAKING: frozenset({IDLE, CONFIRMING, ERROR, PAUSED}),       # done or interrupted; proposal
    CONFIRMING: frozenset({IDLE, PAUSED}),                        # answered, declined, cancelled
    ERROR: frozenset({IDLE, PAUSED}),                             # always straight back
}
RESTING = (PAUSED, IDLE)

# --- limits ------------------------------------------------------------------------------

MAX_LISTEN_SECONDS = 15.0       # one utterance
SAMPLE_RATE = 16000             # captured audio: 16-bit signed little-endian mono PCM
MAX_AUDIO_BYTES = SAMPLE_RATE * 2 * 15 + 4096   # 15 s, and a header
MAX_TRANSCRIPT_CHARS = 300
MIN_CONFIDENCE = 0.6
TRANSCRIBE_SECONDS = 10.0
HOLD_SECONDS = 5.0              # a closed clip waits at most this long to be answered
SYNTHESIZE_SECONDS = 10.0
PREPARE_SECONDS = 30.0
MAX_SPEAK_SECONDS = 60.0
MAX_HOLD_SECONDS = 120.0        # paused speech is dropped after this long
MAX_SPEECH_BYTES = 48000 * 2 * 60 + 4096        # 60 s at up to 48 kHz
MAX_SPOKEN_CHARS = 600
MAX_EVENTS = 200
MAX_MARKS = 400
HUM_SECONDS = 1.5

# Why a state began or ended. Fixed words only: never request, answer or provider text.
REASONS = frozenset({
    "started", "stopped", "transcribed", "answered", "clarification", "proposal",
    "finished", "confirmed", "declined", "cancelled", "interrupted", "paused", "resumed",
    "secretary_mode_off", "provider_unavailable", "input_already_open", "empty_transcript",
    "low_confidence", "transcript_too_long", "audio_too_long", "listening_timeout",
    "transcription_timeout", "transcription_failed", "ask_failed", "empty_answer",
    "unsafe_answer", "speech_timeout", "speech_failed", "provider_violation",
    "input_failed", "action_done", "action_refused", "ended", "progress", "hum_started",
    "hum_stopped",
})
PHASES = ("start", "progress", "end")
EVENT_KEYS = ("event", "state", "phase", "correlation", "duration", "reason", "profile",
              "behavior", "motion", "intensity", "accent", "speaking", "progress", "timing",
              "hum")
MARK_KINDS = ("word", "sentence", "viseme")
VISEMES = ("rest", "open", "closed", "round", "wide", "teeth", "tongue")  # if a provider supplies them
NO_PAUSE = ("This speech output can't pause and continue from the same place, so speech was not "
            "paused. Stop ends it; the answer stays on screen.")
CONFIRMATION_NOTICE = ("Nothing has been done yet. Do you want to go ahead? Confirm or "
                       "decline on screen.")


def spell_names(policy, text: str) -> str:
    """The transcript with known names written as the owner writes them. A recogniser writes
    lowercase words and splits names it doesn't know ("north star" for Northstar). A run of
    whole words is replaced only when, spaces and case aside, it is exactly a project's name:
    never a similar name, never a guess."""
    names = {p.name for p in ProjectBook(policy).list()}
    for name in sorted(names, key=lambda n: (-len(n), n)):
        letters = "".join(name.split())
        if len(letters) >= 3:
            spaced = r"\s*".join(re.escape(c) for c in letters)
            text = re.sub(rf"(?<!\w){spaced}(?!\w)", lambda _m, n=name: n, text, flags=re.I)
    return text


class VoiceRefused(KaguyaError):
    """A transition or call the voice state machine does not allow. Nothing changed."""


# --- audio and transcripts: memory only, bounded, discarded after use ----------------------

class Clip:
    """One utterance of captured audio (16-bit mono PCM), in memory only until transcribed."""

    def __init__(self, data: bytes, seconds: float, rate: int = SAMPLE_RATE):
        self._data = bytearray(data)
        self.seconds = float(seconds)
        self.rate = int(rate)

    @property
    def data(self) -> bytes:
        return bytes(self._data)

    def chunks(self, size: int = 8000):
        """The audio in short pieces, each a transient copy released after use."""
        for i in range(0, len(self._data), max(1, int(size))):
            yield bytes(self._data[i:i + size])

    @property
    def size(self) -> int:
        return len(self._data)

    def discard(self) -> None:
        self._data[:] = bytes(len(self._data))  # overwrite, then release
        del self._data[:]
        self.seconds = 0.0

    @property
    def discarded(self) -> bool:
        return not self._data


class Speech(Clip):
    """Synthesized audio for one answer, in memory only until it has been played. ``marks``
    are optional timing marks from the provider: ``(seconds, kind)`` or ``(seconds,
    "viseme", class)``, never words."""

    def __init__(self, data: bytes, seconds: float, rate: int = 22050, marks=()):
        super().__init__(data, seconds, rate)
        self.marks: Tuple = tuple(marks or ())

    def discard(self) -> None:
        super().discard()
        self.marks = ()


@dataclass(frozen=True)
class Transcript:
    text: str
    confidence: float


@dataclass(frozen=True)
class Availability:
    available: bool
    reason: str = ""


NOT_CONFIGURED = "no local speech provider is configured"


class ProviderFailure(Exception):
    """A provider failure whose wording Kaguya wrote."""


class ProviderTimedOut(ProviderFailure):
    """The provider stopped itself at its deadline."""


# Why a real audio adapter refused, in fixed words, so the interface can say how to recover.
# These are not event reasons: presentation events keep the fixed ``REASONS`` (the core and the
# render study mirror that list), and the session only keeps the last detail for the screen.
DETAILS = frozenset({"microphone_denied", "microphone_requested", "no_microphone",
                     "output_failed", "not_ready", "load_failed", "output_not_started",
                     "output_stalled", "render_failed", "pause_failed", "resume_failed",
                     "pause_expired", "output_not_ready", "output_load_failed"})


class ProviderRefused(ProviderFailure):
    """A provider refusal: ``reason`` is the event reason (one of ``REASONS``), ``detail`` one of
    ``DETAILS`` (such as microphone access being off) for the recovery sentence."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(detail or reason)
        self.reason = reason if reason in REASONS else "input_failed"
        self.detail = detail if detail in DETAILS else ""


# --- the provider interfaces ---------------------------------------------------------------
#
# Optional on every provider: ``prepare()`` loads what it needs, once, under the guard;
# ``guard_files() -> {"read": [paths]}`` names the only files loading may open;
# ``capabilities``: a frozenset of what it really supports.

class AudioInput:
    """Captures one utterance after an explicit start. ``begin`` opens the input for at most
    ``max_seconds`` and must stop capturing by itself at that limit; ``finish`` closes it and
    hands over the only copy of the audio; ``abort`` closes it and drops the audio;
    ``is_open`` says whether anything is being captured. Nothing may be captured before
    ``begin`` or after ``finish``/``abort``, and nothing may be written to disk."""

    name = "input"
    capabilities: frozenset = frozenset()

    def available(self) -> Availability:
        raise NotImplementedError

    def begin(self, max_seconds: float) -> None:
        raise NotImplementedError

    def finish(self) -> Clip:
        raise NotImplementedError

    def abort(self) -> None:
        raise NotImplementedError

    def is_open(self) -> bool:
        raise NotImplementedError


class SpeechToText:
    """Turns one clip into one bounded transcript with a confidence in [0, 1]. Local only.
    It returns a transcript and confidence metadata, never an answer."""

    name = "stt"
    capabilities: frozenset = frozenset()

    def available(self) -> Availability:
        raise NotImplementedError

    def transcribe(self, clip: Clip, max_seconds: float) -> Transcript:
        raise NotImplementedError


class TextToSpeech:
    """Turns Kaguya's final answer into speech audio, in memory, delivered according to a
    ``voice_profile.Profile``. Local only; nothing kept. It may not change, add or drop
    words. Capabilities it may declare: ``rate``, ``pitch``, ``volume``, ``emphasis``,
    ``onset``, ``pause``, ``word_timing``, ``visemes``, ``hum``. A provider that declares
    ``hum`` also has ``hum(seconds, profile) -> Speech``, which takes no text."""

    name = "tts"
    capabilities: frozenset = frozenset()

    def available(self) -> Availability:
        raise NotImplementedError

    def synthesize(self, text: str, max_seconds: float, profile: vp.Profile) -> Speech:
        raise NotImplementedError


class AudioOutput:
    """Plays one speech buffer. ``start`` begins playback and returns; playback must stop by
    itself within ``max_seconds``; ``stop`` ends it at once; ``is_playing`` reports it.

    A provider that can hold playback and go on from exactly the same position declares the
    ``pause`` capability and has ``pause() -> bool`` and ``resume() -> bool`` (False: there is
    nothing left to hold or resume). While held, ``is_playing`` stays true and the time does
    not count towards ``max_seconds``. A provider that cannot do exactly that declares nothing,
    and Kaguya says so rather than imitate it."""

    name = "output"
    capabilities: frozenset = frozenset()

    def available(self) -> Availability:
        raise NotImplementedError

    def start(self, speech: Speech, max_seconds: float) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError

    def is_playing(self) -> bool:
        raise NotImplementedError


class _Null:
    name = "none"

    def available(self) -> Availability:
        return Availability(False, NOT_CONFIGURED)

    def _refuse(self, *args, **kwargs):
        raise ProviderFailure(NOT_CONFIGURED)


class NullInput(_Null, AudioInput):
    """The default: there is no microphone access."""
    begin = finish = _Null._refuse

    def abort(self) -> None:
        return None

    def is_open(self) -> bool:
        return False


class NullSpeechToText(_Null, SpeechToText):
    transcribe = _Null._refuse


class NullTextToSpeech(_Null, TextToSpeech):
    synthesize = _Null._refuse


class NullOutput(_Null, AudioOutput):
    """The default: nothing is ever played."""
    start = _Null._refuse

    def stop(self) -> None:
        return None

    def is_playing(self) -> bool:
        return False


# The provider roles, as the interface names them.
ROLE_WORDS = {"input": "the microphone", "stt": "speech to text", "tts": "text to speech",
              "output": "the speaker"}


@dataclass
class Providers:
    input: AudioInput = field(default_factory=NullInput)
    stt: SpeechToText = field(default_factory=NullSpeechToText)
    tts: TextToSpeech = field(default_factory=NullTextToSpeech)
    output: AudioOutput = field(default_factory=NullOutput)

    def all(self):
        return (self.input, self.stt, self.tts, self.output)

    def available(self) -> bool:
        return all(_safe_available(p) for p in self.all())

    def role_of(self, provider) -> str:
        for role, p in zip(("input", "stt", "tts", "output"), self.all()):
            if p is provider:
                return role
        return ""

    def reasons(self) -> Dict[str, str]:
        """Why each unavailable provider is unavailable, in Kaguya's words."""
        out = {}
        for role, p in zip(("input", "stt", "tts", "output"), self.all()):
            a = _availability(p)
            if not a.available:
                out[role] = a.reason or "not available"
        return out


def _availability(provider) -> Availability:
    try:
        with Guard() as guard:
            a = provider.available()
        if guard.violations or not isinstance(a, Availability):
            return Availability(False, "the provider broke the voice boundary")
        return a
    except Exception:
        return Availability(False, "the provider could not report its availability")


def _safe_available(provider) -> bool:
    return _availability(provider).available


def create_providers(config: Optional[Dict[str, Any]] = None) -> Providers:
    """The providers the owner names explicitly: ``{"input": "avaudio", "output":
    "avaudio", "stt": "vosk", "stt_config": {...}, "tts": "avspeech", "tts_config":
    {...}}``. Unknown or missing names give the null provider. Nothing is imported from a
    runtime, loaded, opened or written here (``voice_config`` builds this from the owner's
    confirmed settings)."""
    from . import voice_avaudio, voice_avspeech, voice_vosk
    c = dict(config or {})
    stt = {voice_vosk.NAME: voice_vosk.VoskSpeechToText}.get(c.get("stt") or "none")
    tts = {voice_avspeech.NAME: voice_avspeech.AVSpeechTextToSpeech}.get(c.get("tts") or "none")
    mic = {voice_avaudio.NAME: voice_avaudio.MicrophoneInput}.get(c.get("input") or "none")
    out = {voice_avaudio.NAME: voice_avaudio.SpeakerOutput}.get(c.get("output") or "none")
    return Providers(input=mic() if mic else NullInput(),
                     stt=stt(dict(c.get("stt_config") or {})) if stt else NullSpeechToText(),
                     tts=tts(dict(c.get("tts_config") or {})) if tts else NullTextToSpeech(),
                     output=out() if out else NullOutput())


def status(providers: Optional[Providers] = None) -> Dict[str, Any]:
    """What an interface may say about voice: available or not, and why. Writes nothing."""
    p = providers or Providers()
    ok = p.available()
    return {"available": ok, "label": "Available" if ok else "Not available yet",
            "reason": "" if ok else NOT_CONFIGURED if all(isinstance(x, _Null) for x in p.all())
            else "a local speech provider is not ready"}


# --- the guarded call -------------------------------------------------------------------

@dataclass
class Call:
    ok: bool
    value: Any = None
    reason: str = ""  # a REASONS word when not ok
    detail: str = ""  # a DETAILS word, when a provider refused with one
    problem: str = ""  # why it failed, in Kaguya's words (see _problem), never raw output


def _problem(exc: BaseException, guard) -> str:
    """Why a provider call failed, for the screen: the guard's own words for what it refused,
    an adapter's own ``ProviderFailure`` sentence, or only the exception's type. Never a
    path or a runtime's text."""
    if guard.violations:
        return "it tried to use " + ", ".join(sorted(set(guard.violations)))
    text = str(exc) if isinstance(exc, ProviderFailure) else ""
    if not text or len(text) > 200 or "/" in text or "\\" in text:
        return f"it could not be loaded ({type(exc).__name__})"
    return text


def _guarded(fn: Callable[[], Any], deadline: Optional[float], clock, timeout_reason: str,
             failure_reason: str, reads=(), allow=()) -> Call:
    """One provider call under the guard, timed against ``deadline`` seconds. ``allow`` is
    only ever ``PREPARE_ALLOWS``, while a provider prepares."""
    started = clock()
    guard = Guard(allow, reads=reads)
    try:
        with guard:
            value = fn()
    except ProviderTimedOut:
        return Call(False, reason="provider_violation" if guard.violations else timeout_reason)
    except ProviderRefused as exc:
        if guard.violations:
            return Call(False, reason="provider_violation")
        return Call(False, reason=exc.reason, detail=exc.detail)
    except Exception as exc:
        return Call(False, reason="provider_violation" if guard.violations else failure_reason,
                    problem=_problem(exc, guard))
    if guard.violations:
        _drop(value)
        return Call(False, reason="provider_violation",
                    problem="it tried to use " + ", ".join(sorted(set(guard.violations))))
    if deadline is not None and clock() - started > deadline:
        _drop(value)
        return Call(False, reason=timeout_reason)
    return Call(True, value)


def _drop(value) -> None:
    if isinstance(value, Clip):
        value.discard()


def _declared_reads(provider) -> List[str]:
    declare = getattr(provider, "guard_files", None)
    try:
        files = declare() if callable(declare) else {}
    except Exception:
        return []
    return [str(p) for p in (files.get("read") or [])] if isinstance(files, dict) else []


def safe_marks(marks: Any, seconds: float, provider) -> List[Dict[str, Any]]:
    """Timing marks for the core or avatar: times and fixed kinds only, in order, inside
    the speech, bounded. Visemes only from a provider that declares them. Anything else
    is dropped: lip positions are never guessed."""
    caps = getattr(provider, "capabilities", frozenset()) or frozenset()
    out: List[Dict[str, Any]] = []
    last = 0.0
    for m in list(marks or ())[:MAX_MARKS]:
        if not isinstance(m, tuple) or len(m) not in (2, 3):
            continue
        t, kind = m[0], m[1]
        if not isinstance(t, (int, float)) or isinstance(t, bool) or not last <= t <= seconds:
            continue
        if kind == "word" and "word_timing" in caps:
            out.append({"t": round(float(t), 3), "kind": "word"})
        elif kind == "sentence" and "word_timing" in caps:
            out.append({"t": round(float(t), 3), "kind": "sentence"})
        elif kind == "viseme" and "visemes" in caps and len(m) == 3 and m[2] in VISEMES:
            out.append({"t": round(float(t), 3), "kind": "viseme", "viseme": m[2]})
        else:
            continue
        last = float(t)
    return out


# --- visual state events ------------------------------------------------------------------

@dataclass(frozen=True)
class VoiceEvent:
    """Presentation data for the future core or avatar, and nothing else."""

    state: str
    phase: str  # "start" | "progress" | "end"
    correlation: str
    duration: Optional[float] = None
    reason: Optional[str] = None
    profile: Optional[str] = None
    presentation: Optional[Dict[str, Any]] = None  # behavior, motion, intensity, accent
    speaking: bool = False
    progress: Optional[float] = None
    timing: Optional[List[Dict[str, Any]]] = None
    hum: Optional[bool] = None

    @property
    def event(self) -> str:
        return f"voice.{self.state}"

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"event": self.event, "state": self.state, "phase": self.phase,
                               "correlation": self.correlation, "speaking": bool(self.speaking)}
        if self.duration is not None:
            out["duration"] = round(max(0.0, float(self.duration)), 3)
        if self.reason:
            out["reason"] = self.reason
        if self.profile:
            out["profile"] = self.profile
        for k, v in (self.presentation or {}).items():
            if k in ("behavior", "motion", "intensity", "accent"):
                out[k] = v
        if self.progress is not None:
            out["progress"] = round(min(1.0, max(0.0, float(self.progress))), 3)
        if self.timing:
            out["timing"] = [dict(x) for x in self.timing[:MAX_MARKS]]
        if self.hum is not None:
            out["hum"] = bool(self.hum)
        return out


# --- what may be spoken ---------------------------------------------------------------------

ANSWER_KINDS = ("answer", "clarification", "unknown", "action_proposal", "conversation")
ASSISTANCE_MODES = ("deterministic", "model_interpreted", "model_phrased", "model_conversation")
_CITATION = re.compile(r"\s*\[[^\]]*\]")
_ID_TITLE = re.compile(r"\b[0-9a-f]{8}\b \(([^()]{1,120})\)")
_BARE_ID = re.compile(r"\s?\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{8}\b")
_PATH = re.compile(r"(?<![\w./])(?:~|/(?:Users|Volumes|private|var|tmp|System|Library|home|"
                   r"etc|opt|Applications))(?:/[^\s,;:()\[\]]+)+")
_URL = re.compile(r"https?://|\bwww\.|\bfile:", re.I)
_TECHNICAL = re.compile(r"`|\$\(|\b[a-z]+(?:_[a-z0-9]+)+\b|[{}<>]")
PATH_WORDS = "the path shown on screen"


def readable(answer: str) -> str:
    """The answer as it should sound: the same words, without the compact references and
    record ids that are for the screen (``[path:line · approved … · commitment …]``,
    ``e21c4a4a (Draft memo)`` becomes ``Draft memo``), and with any folder path said as
    "the path shown on screen"."""
    text = _CITATION.sub("", answer)
    text = _ID_TITLE.sub(r"\1", text)
    text = _BARE_ID.sub("", text)
    text = _PATH.sub(PATH_WORDS, text)
    text = re.sub(r"\s+([.,;:?!])", r"\1", re.sub(r"\s+", " ", text)).strip()
    return text


def spoken_text(result: Any) -> Optional[str]:
    """The words Kaguya may say for one Ask result, or None.

    Only the ``answer`` of a result that Ask produced and marked (``assistance``: a known
    mode, nothing stored), of a known kind, without an error. Never context, details,
    evidence, prompts, rejection codes or model output beyond what Ask returned as the
    validated answer. A result whose answer carries text from its own hidden details,
    a link, shell or code text, or anything the secrets scanner flags is not spoken. An
    action proposal ends with the confirmation question and says nothing has happened. For
    the list of supported questions, Kaguya's fixed summary is said instead (``SPOKEN``):
    the list itself is in the context, for the screen. One of Kaguya's fixed openings and
    invitations (``manner``) may stand before and after it."""
    if not isinstance(result, dict) or result.get("error") or result.get("kind") not in ANSWER_KINDS:
        return None
    a = result.get("assistance")
    if not isinstance(a, dict) or a.get("mode") not in ASSISTANCE_MODES or a.get("stored"):
        return None
    answer = result.get("answer")
    if not isinstance(answer, str):
        return None
    hidden = [d for d in result.get("details") or [] if isinstance(d, str) and len(d) >= 24]
    if any(d in answer for d in hidden):
        return None
    topic = result.get("topic")
    if result["kind"] == "conversation" and topic in ask.conversation.SPOKEN \
            and answer == ask.conversation.REPLIES[topic]:
        answer = ask.conversation.SPOKEN[topic]
    text = readable(answer)
    if not text or _URL.search(text) or _TECHNICAL.search(text):
        return None
    if RegexSecretsScanner().scan("spoken answer", text.encode("utf-8")):
        return None
    if result.get("kind") == "action_proposal":
        text = f"{text} {CONFIRMATION_NOTICE}"
    if len(text) > MAX_SPOKEN_CHARS:
        return None
    # An introduction and an invitation are said only if they are Kaguya's own fixed
    # sentences and there is room. A proposal already ends by asking for confirmation.
    before, after = result.get("opening"), result.get("invitation")
    if before in manner.OPENINGS and before != manner.CONFIRM \
            and len(before) + 1 + len(text) <= MAX_SPOKEN_CHARS:
        text = f"{before} {text}"
    if after in manner.INVITATIONS and len(text) + 2 + len(after) <= MAX_SPOKEN_CHARS:
        text = f"{text if text[-1] in '.?!' else text + '.'} {after}"
    return text


@dataclass(frozen=True)
class Line:
    """The one line that may be said for an answer, already checked by ``spoken_text``, with
    how to say it. ``proposal`` is the id of the action an action proposal is about. It has no
    evidence, details, prompt or question, so it can be kept in memory to be said again."""
    words: str
    profile: vp.Profile
    kind: str
    proposal: str = ""


def line_for(policy, result: Any) -> Tuple[Optional[Line], str]:
    """The line for one Ask result, or None and why (a REASONS word). The same for a typed
    and a spoken question: nothing here knows which it was."""
    words = spoken_text(result)
    if words is None:
        return None, ("empty_answer" if isinstance(result, dict)
                      and not str(result.get("answer") or "").strip() else "unsafe_answer")
    profile = vp.for_answer(policy, result)
    if profile.name == "paused":
        return None, "secretary_mode_off"
    kind = str(result.get("kind"))
    p = result.get("proposal") or {}
    ready = kind == "action_proposal" and p.get("id") and p.get("ok")
    return Line(words, profile, kind, str(p["id"]) if ready else ""), ""


# --- the session ------------------------------------------------------------------------------

class VoiceSession:
    """One owner's voice interaction, driven entirely by explicit calls from an interface.

    ``start_listening`` -> ``stop_listening`` (or ``cancel``) -> the answer is spoken ->
    ``pause_speech``/``resume_speech`` (if the output can) and ``speech_progress`` (both
    optional) -> ``speech_finished`` (or ``interrupt``) -> idle, or
    confirming for an action proposal -> ``confirm(answer)`` or ``decline``.
    ``pause``/``resume`` follow the owner; Secretary Mode off always means paused. ``hum``
    (off unless ``hum_enabled``) is one brief idle hum. ``end`` closes everything. Every
    public call first enforces any deadline that passed since the last one (``expire``)."""

    def __init__(self, policy, providers: Optional[Providers] = None, *,
                 clock: Callable[[], float] = time.monotonic, audit=None,
                 sink: Optional[Callable[[Dict[str, Any]], None]] = None,
                 context_id: Optional[str] = None, hum_enabled: bool = False):
        self.policy = policy
        self.providers = providers or Providers()
        self.clock = clock
        self.audit = audit
        self.sink = sink
        self.context_id = context_id
        # what an immediate follow-up refers to: names in memory, never words heard or said
        self.continuity: Optional[continuity.Continuity] = continuity.Continuity(clock)
        self.hum_enabled = bool(hum_enabled)
        self.events: List[Dict[str, Any]] = []
        self.state = IDLE
        self.correlation = ""
        self.entered = clock()
        self.deadline: Optional[float] = None
        self.pending: Optional[Dict[str, Any]] = None  # the confirmation the dispatcher asked
        self.result: Optional[Dict[str, Any]] = None   # the last Ask result, for the screen
        self.outcome: Optional[Dict[str, Any]] = None  # the last dispatcher result
        self.heard: Optional[str] = None  # the last transcript, for the screen only; never kept
        self.detail = ""  # the last adapter refusal (a DETAILS word), for the recovery sentence
        self.last_reason = ""  # why the last utterance failed (a REASONS word)
        self.problem = ""  # with it, why exactly, in Kaguya's words (never a path or raw text)
        self.visited: List[str] = []
        self.profile: vp.Profile = vp.for_state(policy, IDLE)
        self._clip: Optional[Clip] = None  # the closed utterance, until it is transcribed
        self._line: Optional[Line] = None  # the answer worked out, waiting for ``say``
        self._unlogged = False  # speaking a typed or repeated answer: no utterance to record
        # Set by the interface, from any thread, to stop speech that is still being prepared:
        # nothing is then played. Every other call into the session waits its turn.
        self.hush = False
        self._speech: Optional[Speech] = None
        self._speak_profile: Optional[vp.Profile] = None
        self._timing: List[Dict[str, Any]] = []
        self._held_at: Optional[float] = None  # when speech was paused; None while it plays
        self._held_total = 0.0  # seconds this speech has spent paused
        self._humming = False
        self._prepared: set = set()
        self._new_correlation()
        self._emit(IDLE, "start", reason="started")
        if not self._secretary_on():
            self._go(PAUSED, "secretary_mode_off")

    # -- the state machine ------------------------------------------------------------------

    def _new_correlation(self) -> None:
        self.correlation = uuid.uuid4().hex[:12]
        self.visited = []

    def _emit(self, state: str, phase: str, duration: Optional[float] = None,
              reason: Optional[str] = None, **extra) -> None:
        if reason is not None and reason not in REASONS:
            reason = None
        profile = extra.pop("profile", None) or self.profile
        event = VoiceEvent(state, phase, self.correlation, duration, reason, profile.name,
                           vp.behavior(state, profile), **extra).to_dict()
        self.events.append(event)
        del self.events[:-MAX_EVENTS]
        if self.sink is not None:
            self.sink(dict(event))

    def _profile_for(self, state: str) -> vp.Profile:
        if state == SPEAKING and self._speak_profile is not None:
            return self._speak_profile
        return vp.for_state(self.policy, state)

    def _go(self, new: str, reason: str) -> None:
        if new not in TRANSITIONS[self.state]:
            raise VoiceRefused(f"voice cannot go from {self.state} to {new}")
        if self._humming:
            self._stop_hum()
        now = self.clock()
        self._emit(self.state, "end", now - self.entered, reason)
        self.state, self.entered = new, now
        self.visited.append(new)
        self.profile = self._profile_for(new)
        if new == SPEAKING:
            self._emit(new, "start", reason=reason, speaking=True,
                       duration=self._speech.seconds if self._speech else None,
                       timing=self._timing or None)
        else:
            self._emit(new, "start", reason=reason)

    def can(self, new: str) -> bool:
        return new in TRANSITIONS[self.state]

    def _secretary_on(self) -> bool:
        return bool(self.policy.secretary_mode)

    def _guard_paused(self) -> None:
        """Secretary Mode off: stop everything and rest in paused."""
        if not self._secretary_on() and self.state != PAUSED:
            self._close()
            self._finish(Outcome.REFUSED, "secretary_mode_off", PAUSED)

    def _stop_output(self) -> None:
        out = self.providers.output
        try:
            with Guard():
                if out.is_playing():
                    out.stop()
        except Exception:
            pass

    def _close(self) -> None:
        """Leave nothing open: input closed, output stopped, buffers zeroed, no proposal."""
        if self._humming:
            self._stop_hum()
        inp = self.providers.input
        try:
            with Guard():
                if inp.is_open():
                    inp.abort()
        except Exception:
            pass
        self._stop_output()
        if self._clip is not None:
            self._clip.discard()
            self._clip = None
        self._line = None
        if self._speech is not None:
            self._speech.discard()
            self._speech = None
        self._timing = []
        self._held_at = None
        self.pending = None
        self.deadline = None
        self.heard = None

    def _finish(self, outcome: str, reason: str, rest: str = IDLE) -> None:
        """End the utterance: through error when it failed, then idle or paused."""
        failed = outcome == Outcome.FAILURE
        if failed and self.state != ERROR and self.can(ERROR):
            self._go(ERROR, reason)
        if not self._secretary_on():
            rest = PAUSED
        if self.state != rest:
            if not self.can(rest):
                rest = IDLE if self.can(IDLE) else PAUSED
            self._go(rest, reason)
        self._speak_profile = None
        if not self._unlogged:
            self._audit(outcome, reason)
        self._unlogged = False
        self._new_correlation()

    def _audit(self, outcome: str, reason: str) -> None:
        if self.audit is None or not self.visited:
            return
        self.audit.append(EventType.VOICE_UTTERANCE, "voice", outcome,
                          {"correlation": self.correlation, "reason": reason,
                           "states": list(self.visited)})

    def expire(self) -> None:
        """Enforce a deadline that passed since the last call. The session has no timer: the
        interface calls this (the desktop server also does, from its own loop, so an
        abandoned page never leaves a microphone open)."""
        if self.deadline is None or self.clock() <= self.deadline:
            return
        if self._humming:
            self._stop_hum()
        elif self.state == LISTENING:
            self._close()
            self._finish(Outcome.FAILURE, "listening_timeout")
        elif self.state == THINKING and self._line is not None:  # answered; nobody had it said
            self._close()
            self._finish(Outcome.SUCCESS, "cancelled")
        elif self.state == THINKING:  # closed, but nobody asked for the answer
            self._close()
            self._finish(Outcome.FAILURE, "transcription_timeout")
        elif self.state == SPEAKING and self._held_at is not None:  # paused and left
            self.detail = "pause_expired"
            self._close()
            self._finish(Outcome.SUCCESS, "interrupted")
        elif self.state == SPEAKING:
            self._close()
            self._finish(Outcome.FAILURE, "speech_timeout")

    def _enter(self) -> None:
        self.expire()
        self._guard_paused()

    def _prepare(self, only=None) -> bool:
        """Load each provider that needs loading, once, under the guard (reading only the
        files it declares). Nothing is listened to until this has succeeded."""
        for provider in only or self.providers.all():
            prepare = getattr(provider, "prepare", None)
            if not callable(prepare) or id(provider) in self._prepared:
                continue
            done = _guarded(prepare, PREPARE_SECONDS, self.clock, "provider_unavailable",
                            "provider_unavailable", reads=_declared_reads(provider),
                            allow=PREPARE_ALLOWS)
            if not done.ok:
                discard = getattr(provider, "discard", None)
                if callable(discard):
                    _guarded(discard, None, self.clock, "provider_violation", "provider_violation")
                role = ROLE_WORDS.get(self.providers.role_of(provider), "a voice provider")
                self.detail = "load_failed"
                self.problem = f"{role} could not be loaded: {done.problem or 'no reason given'}."
                return False
            self._prepared.add(id(provider))
        return True

    # -- explicit owner actions ------------------------------------------------------------------

    def pause(self) -> None:
        self.expire()
        if self.state == PAUSED:
            return
        self._close()
        self._finish(Outcome.SUCCESS, "paused", PAUSED)

    def resume(self) -> None:
        if self.state != PAUSED:
            raise VoiceRefused("voice is not paused")
        if not self._secretary_on():
            raise VoiceRefused("Secretary Mode is paused; voice stays paused")
        self._go(IDLE, "resumed")
        self._new_correlation()

    def start_listening(self) -> str:
        """Open the input for one utterance, only because the owner asked. While Kaguya is
        speaking, this interrupts it first; a hum always stops first."""
        self._enter()
        if self.state == PAUSED:
            raise VoiceRefused("voice is paused: nothing is captured")
        if self.state == SPEAKING:
            self.interrupt()
        if self._humming:
            self._stop_hum()
        if self.state != IDLE:
            raise VoiceRefused(f"voice cannot start listening while {self.state}")
        self.detail, self.problem = "", ""
        missing = self.providers.reasons()
        if missing:
            self.detail = "not_ready"
            self.problem = " ".join(f"{ROLE_WORDS[r].capitalize()}: {why}."
                                    for r, why in missing.items())
            self._fail_before_capture("provider_unavailable")
            return self.state
        if not self._prepare():
            self._fail_before_capture("provider_unavailable")
            return self.state
        inp = self.providers.input
        opened = _guarded(lambda: inp.is_open(), None, self.clock, "provider_violation",
                          "provider_violation")
        if not opened.ok or opened.value:
            self._fail_before_capture("input_already_open")
            return self.state
        self._go(LISTENING, "started")
        self.deadline = self.entered + MAX_LISTEN_SECONDS
        began = _guarded(lambda: inp.begin(MAX_LISTEN_SECONDS), None, self.clock,
                         "input_failed", "input_failed")
        if not began.ok:
            self.detail = began.detail
            self._close()
            self._finish(Outcome.FAILURE, began.reason)
        return self.state

    def _fail_before_capture(self, reason: str) -> None:
        # idle -> error is not a transition: nothing started, so the refusal is an event only
        self._emit(IDLE, "end", 0.0, reason)
        self._emit(IDLE, "start", reason=reason)
        self._new_correlation()

    def cancel(self) -> str:
        """Stop whatever is happening; nothing is sent, spoken or changed."""
        self.expire()
        if self._humming:
            self._stop_hum()
        if self.state in RESTING:
            return self.state
        self._close()
        self._finish(Outcome.SUCCESS, "cancelled")
        return self.state

    def close_microphone(self) -> str:
        """End the capture: the microphone closes, and the state is thinking from here on.
        The audio waits in memory (at most HOLD_SECONDS) for ``stop_listening``. An interface
        calls the two in turn, so it can show thinking while the answer is prepared."""
        self._enter()
        if self.state != LISTENING:
            raise VoiceRefused(f"voice is not listening (it is {self.state})")
        inp = self.providers.input
        got = _guarded(inp.finish, None, self.clock, "input_failed", "input_failed")
        self.deadline = None
        closed = _guarded(lambda: inp.is_open(), None, self.clock, "provider_violation",
                          "provider_violation")
        clip = got.value if got.ok else None
        if not closed.ok or closed.value:
            _drop(clip)
            self._fail("provider_violation")
            return self.state
        if not got.ok or not isinstance(clip, Clip):
            _drop(clip)
            self._fail(got.reason or "input_failed")
            return self.state
        if clip.size > MAX_AUDIO_BYTES or clip.seconds > MAX_LISTEN_SECONDS:
            clip.discard()
            self._fail("audio_too_long")
            return self.state
        self._clip = clip
        self._go(THINKING, "stopped")
        self.deadline = self.entered + HOLD_SECONDS
        return self.state

    def stop_listening(self, speak: bool = True) -> Dict[str, Any]:
        """End the utterance (closing the microphone if it is still open): transcribe,
        discard the audio, ask, and speak the answer. With ``speak`` False the answer is
        returned first and the session stays thinking (at most HOLD_SECONDS) until ``say``,
        so an interface can show it, and let it be muted, before anything is heard."""
        self._enter()
        if self.state == LISTENING:
            self.close_microphone()
            if self.state != THINKING:
                return {"state": self.state, "reason": self.last_reason, "spoken": False}
        if self.state != THINKING or self._clip is None:
            raise VoiceRefused(f"voice is not listening (it is {self.state})")
        clip, self._clip = self._clip, None
        self.deadline = None
        heard = _guarded(lambda: self.providers.stt.transcribe(clip, TRANSCRIBE_SECONDS),
                         TRANSCRIBE_SECONDS, self.clock, "transcription_timeout",
                         "transcription_failed")
        clip.discard()  # audio is gone before anything is asked
        if not heard.ok:
            return self._fail(heard.reason)
        transcript = heard.value
        if not isinstance(transcript, Transcript) or not isinstance(transcript.text, str):
            return self._fail("transcription_failed")
        text = re.sub(r"\s+", " ", transcript.text).strip()
        if not text:
            return self._fail("empty_transcript")
        if len(text) > MAX_TRANSCRIPT_CHARS:
            return self._fail("transcript_too_long")
        try:
            confidence = float(transcript.confidence)
        except (TypeError, ValueError):
            confidence = 0.0
        if not 0.0 <= confidence <= 1.0 or confidence < MIN_CONFIDENCE:
            return self._fail("low_confidence")
        text = spell_names(self.policy, text)[:MAX_TRANSCRIPT_CHARS]
        self.heard = text
        return self._answer(text, speak)

    def _fail(self, reason: str) -> Dict[str, Any]:
        self._close()
        self._finish(Outcome.FAILURE, reason)
        self.last_reason = reason
        return {"state": self.state, "reason": reason, "spoken": False}

    def _answer(self, text: str, speak: bool = True) -> Dict[str, Any]:
        """The one Ask request. Everything it decides stands; voice only presents it."""
        try:
            result = continuity.respond(self.policy, text, self.continuity, self.context_id)
        except Exception:
            return self._fail("ask_failed")
        self.result = result
        self._guard_paused()
        if self.state == PAUSED:
            return {"state": self.state, "reason": "secretary_mode_off", "spoken": False}
        line, why = line_for(self.policy, result)
        if line is None:
            return self._fail(why)
        if speak:
            return self._speak(line)
        self._line = line
        self.deadline = self.clock() + HOLD_SECONDS
        return {"state": self.state, "reason": "answered", "spoken": False, "kind": line.kind}

    def output_reasons(self) -> Dict[str, str]:
        """Why speaking is not possible now, by role. Hearing is not needed to speak."""
        return {r: why for r, why in self.providers.reasons().items() if r in ("tts", "output")}

    def say(self, line: Optional[Line] = None, confirm: bool = True) -> Dict[str, Any]:
        """Speak one checked line: the answer ``stop_listening(speak=False)`` left waiting,
        or, at rest, the line of a typed question or of an answer to say again. It is the same
        path either way: thinking while the speech is made, then speaking. Speech that is
        still playing is stopped first. ``confirm`` False says a proposal without asking for
        the confirmation again. The microphone is never opened for this."""
        self._enter()
        if self.state == PAUSED:
            raise VoiceRefused("Secretary Mode is paused, so nothing is spoken.")
        if self.state == THINKING and self._line is not None:
            line, self._line, self.deadline = self._line, None, None
            return self._speak(line)
        if self.state == SPEAKING:
            self.interrupt()
        if self.state != IDLE or not isinstance(line, Line):
            raise VoiceRefused("There is nothing to say now.")
        self.detail, self.problem = "", ""
        missing = self.output_reasons()
        if missing or not self._prepare((self.providers.tts, self.providers.output)):
            if missing:
                self.detail = "output_not_ready"
                self.problem = " ".join(f"{ROLE_WORDS[r].capitalize()}: {why}."
                                        for r, why in missing.items())
            else:
                self.detail = "output_load_failed"
            self._fail_before_capture("provider_unavailable")
            return {"state": self.state, "reason": "provider_unavailable", "spoken": False}
        self._go(THINKING, "answered")
        self._unlogged = True
        return self._speak(line, confirm)

    def _speak(self, line: Line, confirm: bool = True) -> Dict[str, Any]:
        """Make the speech for one line and play it."""
        words, profile, kind = line.words, line.profile, line.kind
        pending = self._prepare_action(line.proposal) if line.proposal and confirm else None
        tts = self.providers.tts
        made = _guarded(lambda: tts.synthesize(words, SYNTHESIZE_SECONDS, profile),
                        SYNTHESIZE_SECONDS, self.clock, "speech_timeout", "speech_failed")
        if not made.ok or not isinstance(made.value, Speech):
            _drop(made.value if made.ok else None)
            if made.problem:
                self.detail = "render_failed"
                self.problem = f"Text to speech: {made.problem}."
            return self._fail(made.reason or "speech_failed")
        speech = made.value
        if speech.seconds > MAX_SPEAK_SECONDS or speech.size > MAX_SPEECH_BYTES:
            speech.discard()
            return self._fail("speech_timeout")
        reason = {"clarification": "clarification", "action_proposal": "proposal"}.get(
            kind, "answered")
        if self.hush:  # muted or stopped while it was being made: nothing is played
            speech.discard()
            self._close()
            self._finish(Outcome.SUCCESS, "interrupted")
            return {"state": self.state, "reason": "interrupted", "spoken": False}
        self._speech = speech
        self._speak_profile = profile
        self._timing = safe_marks(speech.marks, speech.seconds, tts)
        speech.marks = ()
        self.pending = pending
        output = self.providers.output
        played = _guarded(lambda: output.start(speech, MAX_SPEAK_SECONDS), None, self.clock,
                          "speech_failed", "speech_failed")
        if not played.ok:  # nothing started: no speaking state, no animation
            self.detail = played.detail
            return self._fail(played.reason)
        self._held_at, self._held_total = None, 0.0
        self._go(SPEAKING, reason)  # speaking (and its animation) starts with the audio
        self.deadline = self.entered + min(MAX_SPEAK_SECONDS, speech.seconds + 2.0)
        return {"state": self.state, "reason": reason, "spoken": True, "kind": kind,
                "profile": profile.name}

    def _prepare_action(self, action_id: str) -> Optional[Dict[str, Any]]:
        """The dispatcher's own preview of a proposal: writes nothing, runs nothing."""
        try:
            prepared = actions.run_by_id(self.policy, action_id)
        except KaguyaError:
            return None
        ask_ = prepared.get("needs_confirmation")
        if not ask_ or not ask_.get("can_confirm"):
            return None
        return {"action_id": ask_["action_id"], "type": ask_["type"], "inputs": ask_["inputs"]}

    def speech_progress(self, seconds: float) -> Optional[float]:
        """The output reports how far playback has got. Emits one bounded progress event
        for the core or avatar; no timer does this."""
        self.expire()
        if (self.state != SPEAKING or self._speech is None or self._speech.seconds <= 0
                or self._held_at is not None):
            return None
        try:
            done = float(seconds) / self._speech.seconds
        except (TypeError, ValueError):
            return None
        done = min(1.0, max(0.0, done))
        self._emit(SPEAKING, "progress", reason="progress", speaking=True, progress=done)
        return done

    # -- holding speech: still the speaking state, with the audio held ---------------------------

    @property
    def speech_paused(self) -> bool:
        return self.state == SPEAKING and self._held_at is not None

    def can_pause_speech(self) -> bool:
        """Whether the output declares that it can hold and continue exactly."""
        out = self.providers.output
        return ("pause" in (getattr(out, "capabilities", frozenset()) or frozenset())
                and callable(getattr(out, "pause", None))
                and callable(getattr(out, "resume", None)))

    def speech_position(self) -> float:
        """Seconds of this speech played so far; it stands still while paused."""
        if self.state != SPEAKING or self._speech is None:
            return 0.0
        now = self._held_at if self._held_at is not None else self.clock()
        return min(self._speech.seconds, max(0.0, now - self.entered - self._held_total))

    def pause_speech(self) -> str:
        """Hold the answer being spoken. The state stays speaking (nothing else may start
        because of it); the core is told that no voice is sounding. Held at most
        ``MAX_HOLD_SECONDS``. Refused, with speech going on, when the output can't."""
        self._enter()
        if self.state != SPEAKING:
            raise VoiceRefused("Nothing is being spoken.")
        if self._held_at is not None:
            return self.state
        if not self.can_pause_speech():
            raise VoiceRefused(NO_PAUSE)
        held = _guarded(self.providers.output.pause, None, self.clock, "speech_failed",
                        "speech_failed")
        if not held.ok:
            return self.speech_failed("pause_failed")
        if held.value is not True:        # it had just ended: is_playing says so
            return self.state
        self._held_at = self.clock()
        self.deadline = self._held_at + MAX_HOLD_SECONDS
        self._hold_event("paused", False)
        return self.state

    def resume_speech(self) -> str:
        """Go on from where it was held, in the same session only."""
        self._enter()
        if not self.speech_paused:
            raise VoiceRefused("No speech is paused.")
        going = _guarded(self.providers.output.resume, None, self.clock, "speech_failed",
                         "speech_failed")
        if not going.ok or going.value is not True:
            return self.speech_failed("resume_failed")
        now = self.clock()
        self._held_total += now - self._held_at
        self._held_at = None
        self.deadline = now + self._speech.seconds - self.speech_position() + 2.0
        self._hold_event("resumed", True)
        return self.state

    def _hold_event(self, reason: str, speaking: bool) -> None:
        length = self._speech.seconds
        self._emit(SPEAKING, "progress", reason=reason, speaking=speaking,
                   progress=self.speech_position() / length if length > 0 else 0.0)

    def ends_in(self) -> Optional[float]:
        """Seconds until this state should next be looked at: listening's limit, the end of
        the speech, or the end of a pause. None at rest. An interface sets one timer by it
        instead of asking repeatedly."""
        if self.deadline is None or self.state not in (LISTENING, SPEAKING):
            return None
        left = self.deadline - self.clock()
        if self.state == SPEAKING and self._held_at is None and self._speech is not None:
            left = self._speech.seconds - self.speech_position()
        return round(max(0.0, left), 3)

    def speech_failed(self, detail: str = "") -> str:
        """The output reports that playback stopped before the end (``detail``: a DETAILS
        word, such as ``output_stalled``). The answer stays on screen; nothing is retried."""
        self.expire()
        if self.state != SPEAKING:
            return self.state
        self.detail = detail if detail in DETAILS else ""
        self._close()
        self._finish(Outcome.FAILURE, "speech_failed")
        return self.state

    def speech_finished(self) -> str:
        """The output reports that playback ended."""
        self.expire()
        if self._humming:
            self._stop_hum()
            return self.state
        if self.state != SPEAKING:
            return self.state
        self._stop_output()
        if self._speech is not None:
            self._speech.discard()
            self._speech = None
        self._timing = []
        self._held_at = None
        self.deadline = None
        self._guard_paused()
        if self.state == PAUSED:
            return self.state
        if self.pending is not None:
            self._go(CONFIRMING, "proposal")
            return self.state
        self._finish(Outcome.SUCCESS, "finished")
        return self.state

    def interrupt(self) -> str:
        """Stop speaking now. A pending proposal is dropped: nothing is done."""
        self.expire()
        if self.state != SPEAKING:
            return self.state
        self._close()
        self._finish(Outcome.SUCCESS, "interrupted")
        return self.state

    def confirm(self, answer: str) -> Dict[str, Any]:
        """The owner's explicit answer from the interface (a button, or the typed id or name
        the dispatcher asks for). Never a transcript: speech cannot confirm. Runs the exact
        prepared action through the dispatcher, which re-checks everything."""
        self._enter()
        if self.state != CONFIRMING or self.pending is None:
            raise VoiceRefused("there is nothing to confirm")
        pending = self.pending
        try:
            r = actions.run_by_id(self.policy, pending["action_id"], pending["inputs"],
                                  str(answer))
        except KaguyaError:
            r = {"done": False, "error": "the action was refused"}
        self.outcome = r
        self.pending = None
        if r.get("done"):
            self._finish(Outcome.SUCCESS, "action_done")
        else:
            self._finish(Outcome.REFUSED, "action_refused")
        return r

    def decline(self) -> str:
        self.expire()
        if self.state != CONFIRMING:
            raise VoiceRefused("there is nothing to decline")
        self._close()
        self._finish(Outcome.SUCCESS, "declined")
        return self.state

    # -- humming: off by default, one brief idle hum, never from text ---------------------------

    def hum_allowed(self) -> bool:
        tts = self.providers.tts
        return (self.hum_enabled and self.state == IDLE and self._secretary_on()
                and not self._humming and vp.for_state(self.policy, IDLE).hum
                and "hum" in (getattr(tts, "capabilities", frozenset()) or frozenset())
                and callable(getattr(tts, "hum", None))
                and _safe_available(tts) and _safe_available(self.providers.output))

    def hum(self) -> bool:
        """One brief hum while idle, only if every rule allows it. Returns whether it began."""
        self._enter()
        if not self.hum_allowed():
            return False
        tts, out = self.providers.tts, self.providers.output
        profile = vp.for_state(self.policy, IDLE)
        made = _guarded(lambda: tts.hum(HUM_SECONDS, profile), SYNTHESIZE_SECONDS, self.clock,
                        "speech_timeout", "speech_failed")
        sound = made.value if made.ok else None
        if not isinstance(sound, Speech) or sound.seconds > HUM_SECONDS:
            _drop(sound)
            return False
        played = _guarded(lambda: out.start(sound, HUM_SECONDS), None, self.clock,
                          "speech_failed", "speech_failed")
        if not played.ok:
            sound.discard()
            self._stop_output()
            return False
        self._speech, self._humming = sound, True
        self.deadline = self.clock() + HUM_SECONDS
        self._emit(IDLE, "progress", reason="hum_started", hum=True, duration=sound.seconds)
        return True

    def _stop_hum(self) -> None:
        self._humming = False
        self._stop_output()
        if self._speech is not None:
            self._speech.discard()
            self._speech = None
        self.deadline = None
        self._emit(IDLE, "progress", reason="hum_stopped", hum=False)

    def end(self) -> str:
        """Close the session: nothing left open, running or held."""
        self.expire()
        self._close()
        if self.state not in RESTING:
            self._finish(Outcome.SUCCESS, "ended")
        self.result = None
        self.heard = None
        self.detail, self.problem = "", ""
        if self.continuity is not None:
            self.continuity.clear()
        return self.state

    def __enter__(self) -> "VoiceSession":
        return self

    def __exit__(self, *exc) -> bool:
        self.end()
        return False
