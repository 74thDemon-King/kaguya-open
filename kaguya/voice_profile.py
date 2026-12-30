"""Presentation profiles for voice and the future core or avatar (Milestone 16, docs/VOICE.md).

A profile is a small set of bounded numbers that say *how* Kaguya's final answer is
delivered: pace, pitch variation, volume, pauses, emphasis, onset delay, whether an idle
hum is allowed, and how strongly the future core or avatar may move. It never says *what*
is said: the words are Ask's validated answer, fixed before a profile is chosen, and no
profile has a field that could carry text.

Profiles are chosen by fixed rules from Kaguya's existing state (``views.presence``:
calm, focused, review, alert, paused) and from the voice state (confirming, error). They
are presentation, not emotion: Kaguya does not feel calm or alarmed, and nothing here
models a mood.

**Uncertainty.** An answer that Kaguya marks as uncertain (a clarification, an unknown
request, an unresolved name, or reasoning lines labelled ``Uncertain:`` or ``Missing:``,
or no approved evidence) is delivered *tempered*: emphasis and pitch variation are capped
low and the pace is never faster than normal, so the delivery never sounds more certain
than the words.

**Behaviors** (``BEHAVIORS``) are the contract the future core or avatar will follow for
each voice state: idle presence, listening attention, thinking pulse, speaking motion,
confirmation gesture, alert emphasis and paused stillness. They are names and bounded
intensities only. Kaguya runs no animation: the avatar's own renderer would.
"""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
from typing import Any, Dict, Optional

# The bounds every profile must stay within. Numbers only.
BOUNDS: Dict[str, tuple] = {
    "rate": (0.85, 1.10),        # multiplier on the provider's normal speaking rate
    "pitch_range": (0.0, 0.30),  # 0 = flat; how much the pitch may vary
    "volume": (0.0, 0.90),       # never full volume
    "pause": (0.0, 0.60),        # seconds of silence between sentences
    "emphasis": (0.0, 0.40),     # strength of stressed words, where a provider supports it
    "onset": (0.0, 0.50),        # seconds before speech begins
    "visual": (0.0, 1.0),        # intensity of the core or avatar's presentation
    "gesture": (0.0, 0.60),      # intensity of the avatar's gestures
}
TEMPERED_EMPHASIS = 0.05
TEMPERED_PITCH = 0.08


@dataclass(frozen=True)
class Profile:
    name: str
    rate: float
    pitch_range: float
    volume: float
    pause: float
    emphasis: float
    onset: float
    visual: float
    gesture: float
    hum: bool = False          # an idle hum may be allowed (only if the owner enables humming)
    tempered: bool = False     # delivered for an uncertain answer

    def problems(self):
        out = []
        for f in fields(self):
            if f.name in BOUNDS:
                lo, hi = BOUNDS[f.name]
                v = getattr(self, f.name)
                if not isinstance(v, (int, float)) or isinstance(v, bool) or not lo <= v <= hi:
                    out.append(f.name)
        return out

    def to_dict(self) -> Dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}


PROFILES: Dict[str, Profile] = {p.name: p for p in (
    # slower pace, soft volume, relaxed pauses; a very subtle hum only when idle
    Profile("calm", rate=0.92, pitch_range=0.12, volume=0.60, pause=0.45, emphasis=0.10,
            onset=0.30, visual=0.30, gesture=0.20, hum=True),
    # clearer, slightly firmer rhythm; no idle sound
    Profile("focused", rate=1.00, pitch_range=0.15, volume=0.70, pause=0.30, emphasis=0.20,
            onset=0.20, visual=0.50, gesture=0.30),
    # measured pace, gentle emphasis, deliberate pauses
    Profile("review", rate=0.95, pitch_range=0.12, volume=0.65, pause=0.50, emphasis=0.15,
            onset=0.25, visual=0.45, gesture=0.25),
    # clearer and slightly faster; no hum
    Profile("alert", rate=1.05, pitch_range=0.18, volume=0.75, pause=0.25, emphasis=0.25,
            onset=0.10, visual=0.70, gesture=0.35),
    # nothing: no microphone, no speech, no hum, no animation
    Profile("paused", rate=1.00, pitch_range=0.0, volume=0.0, pause=0.0, emphasis=0.0,
            onset=0.0, visual=0.0, gesture=0.0),
    # concise and clear, ending on a plain question
    Profile("confirming", rate=0.95, pitch_range=0.10, volume=0.70, pause=0.40,
            emphasis=0.15, onset=0.15, visual=0.55, gesture=0.40),
    # calm and short, no drama
    Profile("error", rate=0.92, pitch_range=0.05, volume=0.60, pause=0.35, emphasis=0.0,
            onset=0.10, visual=0.25, gesture=0.10),
)}
PRESENCE_PROFILES = ("calm", "focused", "review", "alert", "paused")


def presence_state(policy) -> str:
    """Kaguya's existing state word (read-only, stored data only)."""
    from . import views
    try:
        state = views.presence(policy)["state"]
    except Exception:
        return "calm"
    return state if state in PRESENCE_PROFILES else "calm"


_UNCERTAIN_PREFIXES = ("Uncertain:", "Missing:", "Evidence strength: 0 approved item")


def uncertain(result: Any) -> bool:
    """Whether Kaguya's own answer marks itself as uncertain. Kaguya's labels only."""
    if not isinstance(result, dict):
        return True
    if result.get("kind") in ("unknown", "clarification") or result.get("resolved") is False:
        return True
    lines = [x for x in list(result.get("context") or []) + list(result.get("details") or [])
             if isinstance(x, str)]
    return any(x.startswith(_UNCERTAIN_PREFIXES) for x in lines)


def temper(profile: Profile) -> Profile:
    """Delivery that never sounds more certain than the words."""
    return replace(profile, emphasis=min(profile.emphasis, TEMPERED_EMPHASIS),
                   pitch_range=min(profile.pitch_range, TEMPERED_PITCH),
                   rate=min(profile.rate, 1.0), tempered=True)


def for_answer(policy, result: Any) -> Profile:
    """The profile for speaking one Ask result: confirming for a proposal, otherwise
    Kaguya's presence state; tempered when the answer is uncertain."""
    state = presence_state(policy)
    if state == "paused":
        return PROFILES["paused"]
    kind = result.get("kind") if isinstance(result, dict) else None
    profile = PROFILES["confirming" if kind == "action_proposal" else state]
    return temper(profile) if uncertain(result) else profile


def for_state(policy, voice_state: str) -> Profile:
    """The profile the core or avatar should present in a voice state."""
    if voice_state == "paused":
        return PROFILES["paused"]
    if voice_state in ("confirming", "error"):
        return PROFILES[voice_state]
    return PROFILES[presence_state(policy)]


# --- the behavior contract for the future core or avatar ---------------------------------------

@dataclass(frozen=True)
class Behavior:
    name: str
    motion: str      # still | breathing | attentive | pulse | speaking | gesture | settle
    loops: bool      # repeats for as long as the state lasts (in the avatar's own renderer)


BEHAVIORS: Dict[str, Behavior] = {
    "idle": Behavior("idle_presence", "breathing", True),
    "listening": Behavior("listening_attention", "attentive", True),
    "thinking": Behavior("thinking_pulse", "pulse", True),
    "speaking": Behavior("speaking_motion", "speaking", True),
    "confirming": Behavior("confirmation_gesture", "gesture", False),
    "error": Behavior("error_settle", "settle", False),
    "paused": Behavior("paused_stillness", "still", False),
}
ALERT_EMPHASIS = "alert_emphasis"  # added to a behavior while the profile is alert


def behavior(voice_state: str, profile: Optional[Profile] = None) -> Dict[str, Any]:
    """Presentation for one voice state: a behavior name, its motion, and an intensity
    bounded by the profile (zero when paused)."""
    b = BEHAVIORS[voice_state]
    p = profile or PROFILES["calm"]
    intensity = 0.0 if voice_state == "paused" or p.name == "paused" else p.visual
    out = {"behavior": b.name, "motion": b.motion, "intensity": round(float(intensity), 3)}
    if p.name == "alert" and voice_state != "paused":
        out["accent"] = ALERT_EMPHASIS
    return out
