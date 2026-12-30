"""Short-term continuity: what an immediate follow-up refers to (docs/INTELLIGENCE.md, *Follow-up
questions*).

"What sources?", "which ones?", "why?" mean something only after another answer. A
``Continuity`` remembers just enough of the last answer to resolve them, in memory, for one
page or voice session. It holds one ``Turn``:

- ``family``: the kind of request it was, one of Kaguya's own words ("status", "access:projects");
- ``kind``: the kind of answer (``conversation.KINDS``);
- ``projects`` and ``sources``: the names it was about;
- ``options``: the choices of an open clarification;
- ``items``: how many things it listed, so "which one?" is only taken up when there is a choice;
- ``told``: the positions of its supporting lines already given to "tell me more";
- ``offer``: the follow-up it offered, if any, which a plain "yes" then means (``manner``);
- when it was given, and how many follow-ups have used it.

Never the question, the answer, evidence, a path, model text or anything secret, and never on
disk: this module writes nothing and nothing here is logged or audited.

A turn ends ``SECONDS`` after the last exchange, after ``FOLLOW_UPS`` follow-ups in a row, when
any self-contained request is made (its own turn replaces it), when the owner says so ("new
topic", "never mind"), and when the page or voice session closes.

Continuity decides only *which question is meant*. ``respond`` turns a follow-up into a request
Kaguya already answers, or into a fixed answer from its own rules; the records are read afresh
every time. So a grounded answer still comes from approved evidence, an access answer from
permission records, an action is still only proposed, and a refusal is still a refusal. A
follow-up is a short fixed wording matched as a whole, so one can never carry another request
past the rules. "Tell me more" gives more of the *same* answer, from the same evidence, and says so
when there is none left. With nothing to refer to, a follow-up gets a short question back. A model is never told that there was an earlier turn.
"""

from __future__ import annotations

import re
import time
from collections import OrderedDict
from datetime import date
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple, Union

from . import access, ask, conversation, manner
from .conversation import normalize
from .projects import ProjectBook
from .secret_scan import RegexSecretsScanner

SECONDS = 120.0
FOLLOW_UPS = 5
MAX_NAMES = 8
MAX_OPTIONS = 5
MAX_TEXT = 100
MAX_SESSIONS = 8


class Turn(NamedTuple):
    family: str
    kind: str
    projects: Tuple[str, ...] = ()
    sources: Tuple[str, ...] = ()
    options: Tuple[Tuple[str, str], ...] = ()  # (label, request)
    at: float = 0.0
    used: int = 0
    items: int = 0
    told: Tuple[int, ...] = ()
    offer: str = ""


def _safe(text: Any) -> bool:
    """Whether a name or choice may be held: short, no path, nothing like a secret."""
    return (isinstance(text, str) and 0 < len(text) <= MAX_TEXT and "/" not in text
            and "\\" not in text
            and not RegexSecretsScanner().scan("name", text.encode("utf-8", "replace")))


class Continuity:
    """The last answer's outline for one interaction. In memory only."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self._turn: Optional[Turn] = None
        self.said = manner.Said()

    @property
    def turn(self) -> Optional[Turn]:
        t = self._turn
        if t is not None and (t.used >= FOLLOW_UPS or not 0 <= self.clock() - t.at < SECONDS):
            t = None
            self.clear()
        return t

    def clear(self) -> None:
        self._turn = None
        self.said = manner.Said()

    def note(self, result: Dict[str, Any], used: int = 0, offer: str = "") -> None:
        about = getattr(result, "about", None) or {}
        family = str(about.get("family") or "unknown")
        self._turn = Turn(
            family, str(result.get("response") or ""),
            tuple(n for n in about.get("projects") or () if _safe(n))[:MAX_NAMES],
            tuple(n for n in about.get("sources") or () if _safe(n))[:MAX_NAMES],
            tuple((o["label"], o["request"]) for o in result.get("options") or ()
                  if _safe(o.get("label")) and _safe(o.get("request")))[:MAX_OPTIONS],
            self.clock(), used,
            min(len(result.get("evidence") or ()), 99) if family in _CHOICES else 0,
            tuple(about.get("told") or ()), offer)

    def keep(self) -> None:
        """A pleasantry in between ("ok", "thanks"): the turn stays, and one use is spent."""
        if self._turn is not None:
            self._turn = self._turn._replace(at=self.clock(), used=self._turn.used + 1)


class Sessions:
    """One ``Continuity`` per open page, by the random id the page made for itself. Bounded;
    a missing or malformed id gets none, so nothing is ever shared by accident."""
    _ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self._open: "OrderedDict[str, Continuity]" = OrderedDict()

    def get(self, session: Any) -> Optional[Continuity]:
        if not isinstance(session, str) or not self._ID.match(session):
            return None
        c = self._open.pop(session, None) or Continuity(self.clock)
        self._open[session] = c
        while len(self._open) > MAX_SESSIONS:
            self._open.popitem(last=False)
        return c

    def close(self, session: Any) -> None:
        if isinstance(session, str):
            self._open.pop(session, None)

    def purge(self) -> None:
        """Forget every session whose turn has ended."""
        for key in [k for k, c in self._open.items() if c.turn is None]:
            del self._open[key]

    def clear(self) -> None:
        self._open.clear()

    def __len__(self) -> int:
        return len(self._open)


# --- the wording of a follow-up -------------------------------------------------------------------

_PRE = r"(?:(?:ok|okay|so|and|but|hey|hi|kaguya|um|well|alright|oh|right|then|sorry) )*"
_END = r"(?: (?:then|please|kaguya|exactly|now|right now|currently|again|though))*"
_THOSE = r"(?:those|them|these|they|it|that|this|that one|this one|the first one)"
_STATE = (r"(?:enabled|on|active|disabled|off|paused|approved|revoked|eligible|readable|"
          r"available|mapped|unavailable)")
_WORDINGS = [
    ("sources", r"(?:what|which)(?: are)?(?: the| those| these| my| your)? (?:approved )?(?:sources?|folders?)"
                r"(?: (?:(?:are|is) (?:those|they|these|there|that|it)|(?:does|do) (?:it|that|they) use))?"
                r"|(?:what|how) about (?:the |my |your |those )?"
                r"(?:approved )?(?:sources|folders)|(?:the )?(?:sources|folders)"),
    ("projects", r"(?:what|which)(?: are)?(?: the| those| these| my| your)? (?:mapped )?projects?"
                 r"(?: (?:are|is) (?:those|they|these|there|that|it))?|(?:what|how) about (?:the |my |your |those "
                 r"|any )?projects|(?:the |any )?projects"),
    ("state", rf"(?:which|what|how many|are any|is any)(?: ones?)?(?: of {_THOSE})?(?: ones?| sources?| "
              rf"projects?)?(?: (?:are|is))? {_STATE}|(?:are|is) (?:all of |any of )?{_THOSE} (?:all )?{_STATE}"),
    ("read", rf"(?:can|could|do) you (?:read|see|access|use|have access to) (?:any of |all of )?{_THOSE}"),
    ("why", rf"(?:(?:can you )?tell me )?why|why not|why {_THOSE}|why(?:'s| is)? (?:that|this|it|so)|how come|why (?:did|do) you (?:say|think) "
            rf"(?:that|so)|how do you know(?: that| this)?|why (?:can't|cannot|won't|don't) you(?: (?:do|read|"
            rf"see|access|answer) {_THOSE})?"),
    ("one", r"which|(?:the )?which one(?: is (?:it|that))?|which (?:one )?do you mean"),
    ("which", r"which ones|what ones|(?:which|what|who)(?: ones?)? are (?:they|those|these)|(?:name|list) (?:them|"
              r"those)|like what|such as|what are (?:my|the) (?:options|choices)"),
    ("more", rf"(?:(?:can|could) you )?(?:please )?(?:tell me more|say more|explain|elaborate|go on|continue)"
             rf"(?: more| further)?(?: (?:about|on) {_THOSE}| {_THOSE})?(?: more| further)?|more(?: details?| info| information)?"
             r"|(?:and )?what else|anything else|give me more(?: details?)?"),
    ("then", r"and then(?: what)?|then what|(?:and )?after that|and what (?:comes|happens) (?:after that|then)"),
    ("evidence", rf"(?:(?:can you )?show me |what(?:'s| is) |where(?:'s| is) )?(?:the |your )?evidence(?: for {_THOSE})?"),
    ("mean", rf"what do you mean(?: by {_THOSE})?|what does {_THOSE} mean|(?:i )?(?:don't|do not) (?:understand|get "
             rf"it|follow)(?: {_THOSE})?|meaning|huh"),
]
_FOLLOW = [(n, re.compile(rf"^{_PRE}(?:{p}){_END}$")) for n, p in _WORDINGS]
_ABOUT = re.compile(rf"^{_PRE}(?:what|how) about (?P<name>.+?){_END}$")
_PICK = re.compile(rf"^{_PRE}(?:the )?(?P<n>first|second|third|fourth|fifth|last|1|2|3|4|5|1st|2nd|3rd|4th|5th)"
                   rf"(?: one| option| choice)?{_END}$")
_NTH = {"first": 0, "second": 1, "third": 2, "fourth": 3, "fifth": 4, "last": -1,
        "1st": 0, "2nd": 1, "3rd": 2, "4th": 3, "5th": 4}
_YES = re.compile(rf"^{_PRE}(?:yes|yeah|yep|yup|sure|please|please do|i would|of course){_END}$")
_PLEASANTRY = re.compile(r"^(?:(?:ok|okay|got it|cool|great|nice|i see|(?:that |it |this )?makes sense|i understand|perfect|fine|good to know|understood|"
                         r"alright|all right|interesting|thanks|thank you|thanks a lot|thank you very much|"
                         r"kaguya) ?)+$")


def wording(text: str) -> Tuple[Optional[str], str]:
    """(the follow-up the whole request is, its state word), or (None, "")."""
    t = normalize(text)
    if t and len(t) <= 80:
        for name, pattern in _FOLLOW:
            m = pattern.match(t)
            if m:
                found = re.search(rf"\b{_STATE}(?={_END}$)", t) if name == "state" else None
                return name, found.group(0) if found else ""
    return None, ""


# --- what it means after the last answer ----------------------------------------------------------

Step = Union[str, access.Question, Dict[str, Any], None]

# Families whose evidence is a list the owner could be asking to choose from.
_CHOICES = ("blockers", "decisions", "milestones", "options", "risks", "attention", "missed", "back",
            "changes", "since_review")
NOTHING = "I don't have an earlier answer to go by. What would you like to know?"
NO_CHOICE = "There was no choice in that answer. What would you like to know about?"
NO_SEQUENCE = "I don't have a next part for that. What would you like to know?"
LAST_STEP = "I have nothing approved lined up after that."
ALL_TOLD = "That's all the approved evidence behind that answer."
NOT_DONE = ("Okay. Nothing has been done: that still waits for you to confirm it with its own button.")
MORE_LINES = 3
MORE_CHARS = 420   # as heard: room for an opening, within what a voice may say
_REFUSED = "That is one of my fixed limits, so I refused it."
_WHY_REFUSED = {
    "observe": "I never watch, record or read your screen or browser. You can ask for one screen "
               "capture at a time, and you confirm it.",
    "contact": "I have no way to send or say anything outside this computer.",
    "world": "I answer only from information you have approved on this computer, not from general "
             "knowledge, the news or the internet.",
    "open": "I open only Kaguya's own views, your projects and commitments, and applications on your "
            "allowlist, by name.",
    "unknown": "I could not match it to a question I can answer from your approved information, and I "
               "don't guess. You could ask: what questions can you answer?",
}
_WHY_PROPOSED = ("You asked for an action, and I only propose those. It happens only if you confirm it, "
                 "and I never do it on my own. The proposal lists what it would change; to see it "
                 "again, ask for it again.")
_WHY_ANSWERED = ("That answer came from fixed rules over information you have approved. Its details show "
                 "what it was based on. Ask it again to see them.")


def _fixed(answer: str, response: str) -> Dict[str, Any]:
    out = ask._result("answer", answer, details=["Kaguya's own fixed words about the last answer."],
                      fixed=True)
    out["response"] = response
    return out


def _refused(turn: Turn) -> Dict[str, Any]:
    kind = turn.family.partition(":")[2] or "unknown"
    why = ask.REFUSALS.get(kind) or _WHY_REFUSED.get(kind) or _WHY_REFUSED["unknown"]
    return _fixed(why if kind == "unknown" else f"{_REFUSED} {why}", "refusal")


def _request(family: str, project: str) -> Optional[str]:
    """The supported request of a family for one project, or None."""
    text, slots = ask.REQUEST_TYPES.get(family, ("", ()))
    return text.format(project=project) if slots == ("project",) else None


def _again(policy, turn: Turn, project: str, context_id: Optional[str], on: Optional[date],
           family: str = "") -> Optional[Dict[str, Any]]:
    """The turn's answer, worked out afresh by the rules, or None if its family can't be."""
    family = family or turn.family
    text, slots = ask.REQUEST_TYPES.get(family, ("", ()))
    if slots not in ((), ("project",)) or not text or (slots and not project):
        return None
    out = ask.respond_deterministic(policy, text.format(project=project), context_id, on)
    return out if out["response"] == "grounded" else None


def _supports(line: str) -> bool:
    """A line of an answer that states something from the records: it cites one, or gives the
    order they put things in. Not a hint, a command or a remark about the answer."""
    return bool(re.search(r"\[[^\]]+\]", line)) or line.startswith(("Then: ", "#", "Why: "))


def _part(again: Dict[str, Any], turn: Turn, project: str, lines: List[int], family: str = "") -> Dict[str, Any]:
    """Some of an answer's own supporting lines, word for word, with that answer's evidence."""
    text = " ".join(again["context"][i].rstrip(".") + "." for i in lines)
    out = ask._result("answer", text, details=["More of the same answer, from the same approved evidence."],
                      evidence=again["evidence"], actions=again["actions"])
    out["response"] = "grounded"
    out["about"] = {"family": family or turn.family, "projects": [project] if project else [],
                    "told": sorted({*turn.told, *lines})}
    return out


def _more(policy, turn: Turn, project: str, context_id, on) -> Optional[Dict[str, Any]]:
    again = _again(policy, turn, project, context_id, on)
    if again is None:
        return None
    from .voice import readable
    first, lines, room = readable(again["answer"]), [], MORE_CHARS
    for i, line in enumerate(again["context"]):
        said = readable(line)
        if i in turn.told or not _supports(line) or said.partition(": ")[2].rstrip(".") in first and ": " in said:
            continue
        if lines and (len(lines) == MORE_LINES or len(said) > room):
            break
        lines += [i]
        room -= len(said) + 2
    if lines:
        return _part(again, turn, project, lines)
    out = _fixed(ALL_TOLD, "grounded")
    out["about"] = {"family": turn.family, "projects": [project] if project else [], "told": turn.told}
    return out


def _then(policy, turn: Turn, project: str, context_id, on) -> Dict[str, Any]:
    """What comes after a step, only from an answer that has an order."""
    if turn.family in ("next", "first", "focus_today", "focus_now"):
        family = "next" if turn.family == "first" else turn.family
        told = turn if family == turn.family else turn._replace(told=())
        again = _again(policy, turn, project, context_id, on, family)
        after = [i for i, line in enumerate((again or {}).get("context", ()))
                 if line.startswith("Then: ") and i not in told.told]
        if after:
            return _part(again, told, project, after[:1], family)
        return _fixed(LAST_STEP, "grounded")
    return ask._clarify(NO_SEQUENCE, [])


def _evidence(policy, turn: Turn, project: str, context_id, on) -> Optional[Dict[str, Any]]:
    """How much evidence the answer rests on; the items themselves are for the screen."""
    again = _again(policy, turn, project, context_id, on)
    if again is None:
        return None
    n = len(again["evidence"])
    if not n:
        return _fixed("There is no approved evidence behind that answer.", "grounded")
    counts = [(sum(e.get("kind") == k for e in again["evidence"]), k) for k in ("fact", "commitment")]
    named = [f"{c} {k}{'' if c == 1 else 's'}" for c, k in counts if c]
    rest = n - sum(c for c, _ in counts)
    named += [f"{rest} other record{'' if rest == 1 else 's'}"] if rest else []
    listed = named[0] if len(named) == 1 else ", ".join(named[:-1]) + " and " + named[-1]
    out = _fixed(f"That answer rests on {listed}, all approved by you. "
                 "They are listed on screen under Evidence.", "grounded")
    out["evidence"] = again["evidence"]
    out["about"] = {"family": turn.family, "projects": [project] if project else [], "told": turn.told}
    return out


def _why_step(policy, turn: Turn, project: str, context_id, on) -> Optional[Dict[str, Any]]:
    """Why a suggested step comes first."""
    if turn.family not in ("focus_today", "focus_now"):
        return None
    again = _again(policy, turn, project, context_id, on)
    why = [i for i, line in enumerate((again or {}).get("context", ())) if line.startswith(("#", "Why: "))]
    return _part(again, turn, project, why[:1]) if why else None


def _choose(turn: Turn) -> Dict[str, Any]:
    if not turn.options:
        return ask._clarify("I need a name to go on: a project, a commitment or a source.", [])
    labels = [label.rstrip('?') for label, _ in turn.options]
    listed = labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " or " + labels[-1]
    return ask._clarify(f"These are the choices: {listed}?",
                        [{"label": a, "request": b} for a, b in turn.options])


def _picked(turn: Turn, text: str) -> Optional[str]:
    t = normalize(text)
    for label, request in turn.options:
        if t and t in (normalize(label), normalize(request)):
            return request
    m = _PICK.match(t)
    if m:
        n = m.group("n")
        i = _NTH[n] if n in _NTH else int(n) - 1
        if i < len(turn.options):
            return turn.options[i][1]
    return None


def _access(turn: Turn, how: str, state: str, sources: List[str]) -> access.Question:
    family = turn.family.partition(":")[2]
    one = sources[0] if len(sources) == 1 else ""
    if how == "sources":
        return access.Question("inventory")
    if how == "projects":
        return access.Question("projects")
    if how == "state":
        if one:
            return access.Question("named", access.key(one))
        return access.Question({"enabled": "enabled", "on": "enabled", "active": "enabled",
                                "eligible": "enabled", "readable": "enabled", "available": "enabled",
                                "disabled": "stopped", "off": "stopped", "paused": "stopped",
                                "unavailable": "stopped", "revoked": "revoked",
                                "mapped": "projects"}.get(state, "sources"))
    if how == "read":
        return access.Question("named", access.key(one)) if one else access.Question("sources")
    if how == "why":
        return access.Question("why")
    if how == "mean":
        return access.Question("meaning")
    if how == "which" and family == "projects" and turn.projects:
        return access.Question("projects")
    return access.Question("inventory")


def read(turn: Optional[Turn], text: str) -> Tuple[Optional[str], str]:
    """``wording``, with a plain "yes" read as the follow-up the last answer offered."""
    how, state = wording(text)
    if how is None and turn is not None and turn.offer and _YES.match(normalize(text)):
        return turn.offer, ""
    return how, state


def resolve(policy, turn: Optional[Turn], text: str, context_id: Optional[str] = None,
            on: Optional[date] = None) -> Step:
    """What a follow-up means: a supported request (text), an access question, a fixed
    result, or None when the request stands on its own."""
    if turn is not None and turn.kind == "clarification":
        picked = _picked(turn, text)
        if picked:
            return picked
    how, state = read(turn, text)
    known = {p.name.lower(): p.name for p in ProjectBook(policy).list()}
    folders = {access.key(n): n for n in access.source_names(policy)}
    if how in ("sources", "projects", "state", "read"):
        own = access.parse(policy, text)
        if own is not None and own.family != "unclear":
            return None  # "which sources are approved?" is a whole question already
    if how is None:
        if turn is not None and turn.kind == "proposal" and conversation.topic(text) == "ack":
            out = ask._result("conversation", NOT_DONE, fixed=True)
            out["response"] = "conversational"
            return out
        return _what_about(turn, text, known, folders)
    if turn is None or turn.kind == "conversational":
        if turn is not None and how == "sources":
            return access.Question("inventory")
        if turn is not None and how == "projects":
            return access.Question("projects")
        if how in ("state", "sources", "projects"):
            return access.Question("unclear")
        # nothing to refer to: a question back, never a guess. After ordinary talk, "why?" and
        # "tell me more" are ordinary talk too, and "what do you mean?" always has a reply.
        if how in ("one", "which", "then", "evidence") or (turn is None and how in ("why", "more")):
            return ask._clarify(NOTHING, [])
        return None
    # names are looked up again: something renamed or removed since is no longer referred to
    projects = [known[n.lower()] for n in turn.projects if n.lower() in known]
    sources = [n for n in turn.sources if access.key(n) in folders]
    choice = turn.kind == "clarification" or max(turn.items, len(projects), len(sources)) > 1 or (
        turn.family in ("refusal:folders", "refusal:settings"))  # these answer with what is approved
    if how == "one" and not choice:
        return ask._clarify(NO_CHOICE, [])
    if how == "then" and turn.kind in ("refusal", "proposal", "clarification"):
        return ask._clarify(NO_SEQUENCE, [])
    how = "which" if how == "one" else how
    if turn.family.startswith("access:") and turn.kind != "clarification":
        if how == "then":
            return ask._clarify(NO_SEQUENCE, [])
        return _access(turn, "why" if how == "evidence" else how, state, sources)
    if how in ("sources", "projects", "state", "read"):
        if len(projects) == 1 and how != "projects":
            return access.Question("named", access.key(projects[0]))
        return _access(Turn("access:sources", "grounded"), how, state, [])
    if turn.kind == "clarification":
        return _choose(turn)
    if turn.kind == "refusal":
        if how == "which" and turn.family in ("refusal:folders", "refusal:settings"):
            return access.Question("inventory")
        return _refused(turn)
    if turn.family == "action" and turn.kind == "proposal":
        return _fixed(_WHY_PROPOSED, "grounded")
    if len(projects) > 1:
        out = ask._clarify(f"Which one do you mean: {' or '.join(projects[:3])}?",
                           [{"label": p, "request": _request("state", p)} for p in projects[:MAX_OPTIONS]])
        out["about"] = {"family": turn.family, "projects": projects}
        return out
    project = projects[0] if projects else ""
    if how == "then":
        return _then(policy, turn, project, context_id, on)
    part = (_more if how == "more" else _evidence if how == "evidence" else _why_step if how == "why"
            else lambda *_: None)(policy, turn, project, context_id, on)
    if part is not None:
        return part
    if project:
        family = ("next" if how == "next" else turn.family if how == "which" else
                  "first" if how == "why" and turn.family == "next" else
                  "basis" if how in ("why", "mean", "evidence") else "state")
        return _request(family, project) or _request("state", project)
    if turn.family == "explain" and context_id:
        return "explain this"
    if how in ("which", "more"):
        again = {"focus_today": "attention", "focus_now": "attention", "attention": "focus_today",
                 "back": "attention", "missed": "attention"}.get(turn.family)
        if again:
            return ask.REQUEST_TYPES[again][0]
    return _fixed(_WHY_ANSWERED, "grounded")


def _what_about(turn: Optional[Turn], text: str, known: Dict[str, str], folders: Dict[str, str]) -> Step:
    """"And what about Atlas?": the last question, asked of another project or source. Only for
    an exact name."""
    m = _ABOUT.match(normalize(text))
    if not m or turn is None or turn.kind not in ("grounded", "clarification"):
        return None
    name = access.key(re.sub(r" (?:project|source|folder)$", "", m.group("name")))
    project = next((p for p in known.values() if access.key(p) == name), None)
    if turn.family.startswith("access:"):
        return access.Question("named", name) if project or name in folders else None
    if project:
        return _request(turn.family, project) or _request("state", project)
    return access.Question("named", name) if name in folders else None


def _invite(policy, result: Dict[str, Any], how: str, last: manner.Said, context_id, on) -> str:
    """The name of the offer to make with an answer, only if it can be kept."""
    about = getattr(result, "about", None) or {}
    family, projects = str(about.get("family") or ""), about.get("projects") or []
    name = manner.offer(result, family, how, last)
    if name == "another":
        return name if projects and len(ProjectBook(policy).list()) > 1 else ""
    if name == "next":
        nxt = _again(policy, Turn("next", "grounded"), projects[0], context_id, on) if len(projects) == 1 else None
        return name if nxt and nxt["evidence"] else ""
    if name and projects[1:]:
        return ""
    return name


# --- the one entry point --------------------------------------------------------------------------

def respond(policy, text: str, continuity: Optional[Continuity] = None,
            context_id: Optional[str] = None, on: Optional[date] = None, provider=None) -> Dict[str, Any]:
    """``ask.respond`` with this interaction's continuity; the desktop page and voice both ask
    through here. Without a ``continuity`` it is exactly ``ask.respond``."""
    if continuity is None:
        return ask.respond(policy, text, context_id, on, provider)
    turn, last = continuity.turn, continuity.said
    aside = conversation.topic(text) in ("aside", "fresh")  # "never mind", "new topic"
    if aside:
        turn = None
    how = read(turn, text)[0] or ""
    step = None if aside else resolve(policy, turn, text, context_id, on)
    more = {k: v for k, v in (("on", on), ("provider", provider)) if v is not None}
    continuity.clear()  # if anything below fails, nothing half-answered is referred to later
    if step is None or isinstance(step, str):
        result = ask.respond(policy, step or text, context_id, **more)
        if step:
            result["context"] = [f"Read as a follow-up: \u201c{step}\u201d"] + list(result["context"])
    else:
        result = access.answer(policy, step) if isinstance(step, access.Question) else step
        result["assistance"] = {"mode": "deterministic", "provider": None, "fallback": None,
                                "stored": False, "pipeline": [["follow-up", "rules"],
                                                              ["answer", "deterministic"]],
                                "note": "a follow-up read by Kaguya's rules; never sent to a model"}
        result = conversation.finish(policy, result)
    if aside or (turn is None and isinstance(step, dict)):
        return result
    how = how if step is not None else ""
    offer = _present(policy, result, how, last, continuity, context_id, on)
    used = turn.used + 1 if turn is not None and step is not None else 0
    if turn is not None and step is None and _PLEASANTRY.match(normalize(text)):
        continuity._turn = turn
        continuity.keep()
    elif step is not None and getattr(result, "about", None) is None and turn is not None:
        continuity._turn = turn._replace(at=continuity.clock(), used=used, offer="")  # words about that answer
    else:
        continuity.note(result, used, offer)
    return result


def _present(policy, result: Dict[str, Any], how: str, last: manner.Said, continuity: Continuity,
             context_id, on) -> str:
    """Put an opening and an invitation beside a finished answer, and give the offer made."""
    from .voice import spoken_text
    family = str((getattr(result, "about", None) or {}).get("family") or "")
    opening = manner.opening(result, family, how, last)
    name = _invite(policy, result, how, last, context_id, on)
    invitation = manner.OFFERS.get(name) or (manner.ANOTHER if name else "")
    if opening or invitation:
        result["opening"], result["invitation"] = opening, invitation
        result["speech"] = spoken_text(result) or ""
    continuity.said = manner.Said(opening or last.opening, invitation)
    return name if name in manner.OFFERS else ""
