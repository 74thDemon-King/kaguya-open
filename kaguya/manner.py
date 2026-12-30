"""How an answer is introduced and left open, within one interaction (docs/INTELLIGENCE.md,
*Manner*).

An ``opening`` ("Here's what I found.") and an ``invitation`` ("Would you like the next step?")
stand beside an answer, never inside it: ``answer`` and its evidence are exactly what the rules
produced. Both are chosen by rule from the fixed sentences below, never written by a model, and
name nothing of the owner's, so neither can add a fact. Each is true whenever its rule holds.

They are sparing on purpose. The same opening is never used twice running, an invitation never
follows an answer that had one, and refusals, questions back and ordinary talk have neither. A
wording by the local model gets no opening, since it has its own beginning.

An invitation that asks something is an *offer*: a plain "yes" straight after it is that
follow-up. An offer is only ever to say more. It is never made with a proposal, so "yes" can
never confirm an action.
"""

from __future__ import annotations

from typing import Any, Dict, NamedTuple

FOUND = "Here's what I found."
SHORT = "The short version is this."
TWO = "There are two parts to that."
POINTS = "The evidence points to this."
STEP = "The next useful step is this."
MORE = "Here's a little more."
RESTS = "Here's what that rests on."
AFTER = "After that comes this."
LACKING = "I don't have enough evidence to answer that yet."
CONFIRM = "That request needs your confirmation first."
OPENINGS = frozenset((FOUND, SHORT, TWO, POINTS, STEP, MORE, RESTS, AFTER, LACKING, CONFIRM))

# An offer's name is the follow-up that a "yes" means (``continuity``).
OFFERS = {
    "next": "Would you like the next step?",
    "evidence": "Would you like the evidence?",
    "why": "I can explain why, if you want.",
}
ANOTHER = "You can ask me about another project."
INVITATIONS = frozenset((*OFFERS.values(), ANOTHER))

_SUMMARY = ("state", "status", "changes", "missed", "since_review")
_STEPS = ("next", "first", "focus_today", "focus_now")
_NAMES_A_STEP = ("Next on ", "Do this first on ", "Focus on ")
_LISTS = ("blockers", "decisions", "milestones")
_WEIGHED = ("risks", "uncertain", "conflicts", "blocking_next")
_FOLLOWED = {"more": MORE, "why": RESTS, "mean": RESTS, "then": AFTER}


class Said(NamedTuple):
    """The last opening and invitation: two of the sentences above, or empty."""
    opening: str = ""
    invitation: str = ""


def opening(result: Dict[str, Any], family: str, how: str, last: Said) -> str:
    """The sentence before an answer, or "". ``how`` is the follow-up it answers, if any."""
    kind, evidence = result.get("response"), result.get("evidence") or []
    if (result.get("assistance") or {}).get("mode") == "model_phrased":
        return ""
    if kind == "proposal":
        said = CONFIRM if (result.get("proposal") or {}).get("ok") else ""
    elif kind != "grounded" or family.startswith("access:"):
        said = ""
    elif not evidence:
        # "no approved blockers" is an answer; "no approved status" is the lack of one
        said = (LACKING if family != "blockers"
                and str(result.get("answer")).startswith("I have no approved ") else "")
    elif how == "evidence" or (how == "why" and str(result.get("answer")).startswith(_NAMES_A_STEP)):
        said = ""  # these say what they are themselves
    elif how in _FOLLOWED:
        said = _FOLLOWED[how]
    elif family in _SUMMARY:
        said = SHORT if result.get("context") else FOUND
    elif family in _STEPS:
        said = STEP if str(result.get("answer")).startswith(_NAMES_A_STEP) else FOUND
    elif family in _LISTS:
        said = TWO if len(evidence) == 2 else FOUND
    elif family in _WEIGHED:
        said = POINTS
    else:
        said = ""
    # what was asked, or lacking, is said every time; a turn of phrase is not
    return said if said != last.opening or said in (CONFIRM, LACKING) else ""


def offer(result: Dict[str, Any], family: str, how: str, last: Said) -> str:
    """The name of the offer that suits an answer ("another" for the one that asks nothing),
    or "". Whether it can be kept is for the caller to check."""
    if last.invitation or result.get("response") != "grounded":
        return ""
    if how == "more" and not result.get("evidence"):
        return "next"  # nothing left to tell
    if not result.get("evidence"):
        return ""
    if how in ("why", "evidence", "mean"):
        return "another"
    if how in ("more", "then"):
        return ""
    if family in ("state", "status"):
        return "next"
    if family in _STEPS:
        return "why"
    return "evidence" if family in _LISTS + _WEIGHED else ""
