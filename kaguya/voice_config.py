"""The owner's voice settings (Milestone 21, docs/VOICE.md).

Voice is off by default. Every change is the owner's, confirmed and audited like every other
setting (the setting, its old and new value: never audio, a transcript or speech). The
settings name only:

- ``enabled``: whether voice may be used at all;
- ``stt``: the speech-to-text provider, ``none`` or ``vosk``;
- ``vosk_model``: the plain name of one Vosk model folder inside the data directory's
  ``models`` folder (validated by ``voice_vosk``: no path, no link, nothing discovered);
- ``tts``: the text-to-speech provider, ``none`` or ``avspeech``;
- ``tts_voice``: an optional macOS voice identifier.

With voice on, the microphone and speaker are ``voice_avaudio``'s. ``providers`` builds the
session's providers from these settings and nothing else; ``status`` says, without opening
anything, what is ready and what is not, and in Kaguya's words how to recover.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from . import voice as v
from . import voice_avaudio, voice_avspeech, voice_vosk
from .audit import EventType, Outcome
from .errors import ConfirmationRequired, KaguyaError
from .store import locked

DEFAULTS = {"enabled": False, "stt": "none", "vosk_model": None, "tts": "none", "tts_voice": None}
STT = ("none", voice_vosk.NAME)
TTS = ("none", voice_avspeech.NAME)
ROLES = ("input", "stt", "tts", "output")
ROLE_NAMES = {"input": "Microphone", "stt": "Speech to text", "tts": "Text to speech",
              "output": "Speaker"}
DISABLED, PAUSED, UNAVAILABLE, READY = "disabled", "paused", "unavailable", "ready"

# What the interface says after a voice call ended without speaking, in fixed words: keyed by
# the event reason (voice.REASONS) or, for a real adapter's refusal, its detail (voice.DETAILS).
NO_OUTPUT = "Voice output is unavailable; the answer is shown here."   # the answer itself is fine
RECOVERY = {
    "microphone_denied": "Microphone access is off for the app running Kaguya. Turn it on in "
                         "System Settings, Privacy & Security, Microphone, then press Start "
                         "Listening again.",
    "microphone_requested": "macOS is asking for microphone access. Answer its prompt, then "
                            "press Start Listening again. Nothing was recorded.",
    "no_microphone": "No microphone input is available. Connect or choose one in System "
                     "Settings, Sound, then try again.",
    "provider_unavailable": "Voice is not ready. Check kaguya voice status.",
    "not_ready": "Voice is not ready, so nothing was recorded.",
    "load_failed": "Voice could not start, so nothing was recorded.",
    "secretary_mode_off": "Secretary Mode is paused, so the microphone stays off.",
    "empty_transcript": "I didn't hear anything. Nothing was sent.",
    "low_confidence": "I didn't catch that clearly. Nothing was sent; please try again.",
    "transcript_too_long": "That was too long for one request. Nothing was sent.",
    "audio_too_long": "That was longer than 15 seconds. Nothing was sent.",
    "listening_timeout": "Listening stopped at its time limit. Nothing was sent.",
    "transcription_timeout": "Recognising speech took too long. Nothing was sent.",
    "transcription_failed": "Speech could not be recognised. Nothing was sent.",
    "ask_failed": "Kaguya could not answer. Nothing was done.",
    "empty_answer": "There was no answer to speak. It is shown on screen if there is one.",
    "unsafe_answer": "That answer is shown on screen but not spoken.",
    "speech_timeout": "Speaking took too long and was stopped.",
    "speech_failed": "The answer could not be spoken. It is shown on screen.",
    "output_failed": "The speaker could not play the answer. It is shown on screen.",
    "output_not_started": "The speaker did not start playing, so the answer is shown on "
                          "screen only. Check the output device in System Settings, Sound.",
    "output_stalled": "The speaker stopped before the end of the answer. It is shown on screen.",
    "render_failed": "The answer could not be turned into speech. It is shown on screen.",
    "input_failed": "The microphone could not be opened. Nothing was recorded.",
    "input_already_open": "The microphone was already in use. Nothing was recorded.",
    "provider_violation": "A voice provider broke Kaguya's boundary and was stopped. Nothing "
                          "was done.",
    "cancelled": "Cancelled. Nothing was sent or done.",
    "interrupted": "Stopped speaking.",
    "declined": "Declined. Nothing was done.",
    "action_done": "Approved and done.",
    "action_refused": "Refused. Nothing was done.",
    "finished": "",
    "output_not_ready": NO_OUTPUT,
    "output_load_failed": NO_OUTPUT,
    "pause_failed": "Speech could not be paused, so it was stopped. The answer is shown on screen.",
    "resume_failed": "Speech could not continue from where it was paused, so it was stopped. The "
                     "answer is shown on screen.",
    "pause_expired": "Speech stayed paused for two minutes, so it has ended. The answer is shown "
                     "on screen.",
}


class VoiceSettingsError(KaguyaError):
    """A voice setting could not be changed."""


def settings(store) -> Dict[str, Any]:
    stored = store.settings().get("voice") or {}
    if not isinstance(stored, dict):          # a malformed section reads as the defaults
        stored = {}
    enabled = stored.get("enabled")
    stt = stored.get("stt")
    tts = stored.get("tts")
    model = stored.get("vosk_model")
    voice_id = stored.get("tts_voice")
    return {"enabled": enabled if isinstance(enabled, bool) else DEFAULTS["enabled"],
            "stt": stt if stt in STT else DEFAULTS["stt"],
            "vosk_model": model if voice_vosk.folder_problem(model) is None else None,
            "tts": tts if tts in TTS else DEFAULTS["tts"],
            "tts_voice": voice_id if isinstance(voice_id, str)
            and voice_avspeech._VOICE_ID.match(voice_id) else None}


def provider_config(store, s: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The owner's explicit configuration: nothing is discovered."""
    s = s or settings(store)
    if not s["enabled"]:
        return {}
    return {"input": voice_avaudio.NAME, "output": voice_avaudio.NAME,
            "stt": s["stt"], "stt_config": {"models_dir": store.data_dir / voice_vosk.MODELS_FOLDER,
                                            "model": s["vosk_model"]},
            "tts": s["tts"], "tts_config": {"voice": s["tts_voice"]} if s["tts_voice"] else {}}


def providers(store, s: Optional[Dict[str, Any]] = None) -> v.Providers:
    """The session's providers. Voice off: the null providers, which open nothing."""
    return v.create_providers(provider_config(store, s))


def recovery(reason: Optional[str], detail: str = "") -> str:
    """The fixed recovery sentence for a voice call that ended without speaking: the adapter's
    detail first (it is more precise), then the event reason, else nothing."""
    return RECOVERY.get(detail or "", "") or RECOVERY.get(reason or "", "")


def status(policy, chosen: Optional[v.Providers] = None, microphone: bool = False) -> Dict[str, Any]:
    """Read-only: the settings, each provider's availability and, when asked, macOS's
    microphone permission (read only; nothing is opened or asked). The one readiness check:
    the CLI (``kaguya voice status``) and the desktop (``views.status``) both use it, so they
    always agree. A refused or restricted permission makes the microphone unavailable."""
    s = settings(policy.store)
    p = chosen or providers(policy.store, s)
    roles = {}
    for role, provider in zip(ROLES, p.all()):
        a = v._availability(provider)
        roles[role] = {"provider": getattr(provider, "name", "none"), "available": a.available,
                       "reason": "" if a.available else (a.reason or "not available")}
    permission = voice_avaudio.permission() if microphone else None
    if (permission in ("denied", "restricted") and roles["input"]["available"]
            and roles["input"]["provider"] == voice_avaudio.NAME):
        roles["input"] = {"provider": voice_avaudio.NAME, "available": False,
                          "reason": "microphone access is off for the app running Kaguya "
                                    "(System Settings, Privacy & Security, Microphone)"}
    paused = not policy.secretary_mode
    ready = all(r["available"] for r in roles.values())
    state = DISABLED if not s["enabled"] else PAUSED if paused else READY if ready else UNAVAILABLE
    label = {DISABLED: "Off", PAUSED: "Paused", UNAVAILABLE: "Not ready", READY: "Push to talk"}[state]
    if state == DISABLED:
        sentence = "Voice is off. Type to Kaguya instead (kaguya voice enable turns it on)."
    elif state == PAUSED:
        sentence = "Secretary Mode is paused, so the microphone stays off."
    elif state == UNAVAILABLE:
        missing = [f"{ROLE_NAMES[r]}: {roles[r]['reason']}" for r in ROLES if not roles[r]["available"]]
        sentence = "Voice is on but not ready. " + " ".join(missing)
    else:
        sentence = ("Press Start Listening and speak one request. The microphone opens only "
                    "then, for at most 15 seconds, and nothing is kept.")
        if permission == "not_determined":
            sentence += " macOS will ask for microphone access the first time."
    out = {"enabled": s["enabled"], "settings": dict(s), "secretary_mode": not paused,
           "state": state, "ready": state == READY, "label": label, "sentence": sentence,
           "roles": roles, "max_seconds": v.MAX_LISTEN_SECONDS}
    if microphone:
        out["microphone_permission"] = permission
    return out


class VoiceSettings:
    """The owner's confirmed changes to voice. Every change and refusal is audited with the
    setting and its old and new value."""

    def __init__(self, policy):
        self.policy = policy
        self.store = policy.store

    def _gate(self, setting: str, confirmed: bool, why: Optional[str] = None) -> None:
        if why or not confirmed:
            self.store.audit.append(EventType.SETTINGS_REFUSED, "system", Outcome.REFUSED,
                                    {"setting": setting, "reason": why or "not confirmed"})
            if why:
                raise VoiceSettingsError(why)
            raise ConfirmationRequired(f"changing {setting} needs your confirmation "
                                       "(answer yes, or pass --yes)")

    def set_enabled(self, enabled: bool, confirmed: bool = False):
        return self._set("enabled", bool(enabled), confirmed)

    def set_stt(self, name: str, confirmed: bool = False):
        name = (name or "").strip()
        if name not in STT:
            self._gate("voice.stt", confirmed, f"known speech-to-text providers: {', '.join(STT)}")
        return self._set("stt", name, confirmed)

    def set_tts(self, name: str, confirmed: bool = False):
        name = (name or "").strip()
        if name not in TTS:
            self._gate("voice.tts", confirmed, f"known text-to-speech providers: {', '.join(TTS)}")
        return self._set("tts", name, confirmed)

    def set_vosk_model(self, name: Optional[str], confirmed: bool = False):
        """A plain ``vosk-model-...`` folder name in the models folder, or None to clear. Only
        the name is validated here; status says whether the folder is there and valid."""
        name = (name or "").strip() or None
        if name is not None:
            problem = voice_vosk.folder_problem(name)
            if problem:
                self._gate("voice.vosk_model", confirmed, problem)
        return self._set("vosk_model", name, confirmed)

    def set_tts_voice(self, voice_id: Optional[str], confirmed: bool = False):
        voice_id = (voice_id or "").strip() or None
        if voice_id is not None and not voice_avspeech._VOICE_ID.match(voice_id):
            self._gate("voice.tts_voice", confirmed, "a voice is named by its system identifier, "
                       "such as com.apple.voice.compact.en-US.Samantha")
        return self._set("tts_voice", voice_id, confirmed)

    def _set(self, key: str, value: Any, confirmed: bool):
        from .delivery import require_data_dir
        require_data_dir(self.store)
        return self._locked_set(key, value, confirmed)

    @locked
    def _locked_set(self, key: str, value: Any, confirmed: bool):
        setting = f"voice.{key}"
        self._gate(setting, confirmed)
        current = settings(self.store)
        old = current[key]
        current[key] = value
        self.store.save_settings(voice=current)
        voice_vosk.unload()  # a changed setting never keeps an old model in memory
        self.store.audit.append(EventType.SETTINGS_CHANGED, "system", Outcome.SUCCESS,
                                {"setting": setting, "from": old, "to": value})
        return old, value
