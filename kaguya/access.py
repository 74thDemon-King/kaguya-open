"""What Kaguya may read, answered from stored records only (docs/INTELLIGENCE.md, *Access
questions*).

"What do you have access to?", "which sources are approved?", "which projects can you see?",
"is the Atlas source enabled?" are questions about permissions, not conversation.
Rules recognise them (``parse``) and rules answer them (``answer``) from three records:

- the approved sources in the configuration (folder name, enabled or disabled);
- the owner's projects and the source ids each is mapped to;
- whether Secretary Mode is on.

Every answer is ``Fixed``: a model never reads, words or extends one. Nothing is opened,
checked on disk, written or audited. An answer names approved sources and stored projects
only: never a path, an exclusion, a file, a file count or an audit entry. A revoked source
leaves no record (``SourcePolicy.revoke_source``), so it can be counted through a project
still mapped to it, never named.

Eligible here is the read gate's own rule (``SourcePolicy.check_read``): Secretary Mode is
on, and the source is approved and enabled. Even then a read happens only in a refresh the
owner starts and confirms.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from .conversation import REPLIES, normalize
from .secret_scan import RegexSecretsScanner
from .projects import ProjectBook

MAX_NAMED = 4   # names in the spoken answer; the rest are counted
MAX_LINES = 12  # lines of standing under it
MAX_NAME = 48
MAX_SAID = 560  # a voice says at most voice.MAX_SPOKEN_CHARS (600)

NO_SOURCES = "I currently have no approved sources, so I cannot read any project folders."
NO_PROJECTS = "I have approved sources, but no projects are mapped to them yet."
NO_OTHERS = "I do not have access to any other folders."
PRIVACY = ("This comes from Kaguya's stored permissions only. No folder was opened or checked to "
           "answer it, so whether a folder still exists is not known here.")
PROTECTED = ("Inside an approved source, private and excluded files are still skipped. Folder "
             "locations are never part of an answer.")
OPTIONS = ("which sources are approved?", "which projects do you have access to?",
           "what can you read right now?")

# --- recognising the question ------------------------------------------------------------------

_YOU = r"(?:you|u|ya|kaguya)"
_ADV = (r"(?:(?:currently|now|right now|already|actually|really|still|even|just|ever|also|"
        r"presently) )*")
_SEE = r"(?:read|see|access|use|look at|look into|view|reach|open|get to|get into)"
# "do you have access to", "can you read", "are you allowed to see"
_ABLE = (rf"(?:(?:do|does|did) {_YOU} {_ADV}(?:have|got|get) {_ADV}(?:any |read |reading )?"
         rf"(?:access|permission|permissions|the right)(?: to)?(?: {_SEE})?"
         rf"|(?:can|could|may|can't|cannot|do|does|don't|doesn't) {_YOU} {_ADV}(?:not )?{_SEE}"
         rf"|(?:are|is|aren't|isn't) {_YOU} {_ADV}(?:not )?(?:allowed|permitted|able|authori[sz]ed|"
         rf"approved|cleared) to {_ADV}{_SEE}"
         rf"|don't {_YOU} have (?:access|permission) to)")
# The same, after a noun: "the folders you can read"
_THAT = (rf"(?:(?:that|which) )?{_YOU} {_ADV}(?:(?:have|got|has) {_ADV}(?:access|permission)(?: to)?"
         rf"(?: {_SEE})?|(?:can|can't|cannot|may) {_ADV}{_SEE}|(?:are|is|'re) {_ADV}(?:not )?"
         rf"(?:allowed|permitted|able) to {_SEE})")
_SOURCE = r"(?:sources?|folders?|director(?:y|ies)|places?|locations?)"
_INFO = (r"(?:(?:kind|kinds|type|types|sort) of )?(?:information|info|data|content|contents|stuff|"
         r"things?|materials?|files?|documents?|docs|notes?|of my (?:files|stuff|data|work|notes|"
         r"documents|information))")
_MY = r"(?:(?:of|my|the|our|your|all|any|other|approved|enabled|mapped|current|exact|specific) )*"
_STANDING = (r"(?:approved|enabled|allowed|available|eligible|readable|accessible|active|on|"
             r"permitted|connected)")
_STOPPED = r"(?:disabled|paused|unavailable|off|turned off|switched off|inactive|not enabled)"
_REVOKED = r"(?:revoked|removed|no longer approved|withdrawn)"
_MODE = r"secretary mode"
_PRE = (r"(?:(?:hello|hi|hey|hiya|ok|okay|so|and|um|well|kaguya|please|now|right now|currently|just|"
        r"also|actually|good morning|good afternoon|good evening) )*"
        r"(?:(?:(?:can|could|would|will) you )?(?:please )?(?:tell|show|remind) me |i(?: want|'d like| "
        r"would like| need) to know |do you know |list )?")
_END = (r"(?: (?:right now|now|currently|at the moment|at present|presently|today|these days|so far|"
        r"already|exactly|yet|at all|for me|please|kaguya|then|by the way|on (?:this|my) "
        r"(?:computer|mac|machine|laptop)))*")

_FAMILIES: List[Tuple[str, str]] = [
    ("projects", rf"(?:what|which|whose|how many) {_MY}projects {_ABLE}"
                 rf"|(?:what|which) (?:are )?(?:the |my )?projects (?:are )?{_THAT}"
                 rf"|(?:the )?projects {_THAT}"
                 rf"|(?:what|which|how many) {_MY}projects (?:are |is |have |has )?(?:{_ADV})(?:mapped|"
                 r"linked|connected|tied|attached|available|accessible|readable|eligible|"
                 r"approved sources?|a source|sources)(?: (?:to|with|for) (?:(?:an?|any|the|my|your) )?"
                 r"(?:approved )?(?:sources?|folders?|you|kaguya))?"
                 rf"|(?:are|is) (?:any|there any|my|the) projects? (?:{_ADV})(?:mapped|linked|"
                 r"connected|available)(?: to (?:(?:an?|any|the|my|your) )?(?:approved )?"
                 r"(?:sources?|folders?|you))?"
                 rf"|{_ABLE} {_MY}projects"
                 rf"|(?:what|which) projects do {_YOU} {_ADV}(?:have|know|know about|cover)"
                 r"|(?:my |the |your )?(?:mapped|accessible) projects"
                 r"|what (?:is|are) mapped to (?:my |the |your )?(?:approved )?sources"),
    ("revoked", rf"(?:what|which|how many) {_MY}{_SOURCE} (?:are|is|were|was|have been|did i|have i) "
                rf"{_ADV}(?:{_REVOKED}|revoked?)"
                rf"|(?:are|is|were) (?:any|there any|any of my) {_MY}{_SOURCE} {_ADV}{_REVOKED}"
                r"|(?:my |the )?revoked sources|have i revoked (?:any|a) sources?"),
    ("stopped", rf"(?:what|which|how many) {_MY}{_SOURCE} (?:are|is) {_ADV}{_STOPPED}"
                rf"|(?:are|is) (?:any|there any|any of my) {_MY}{_SOURCE} {_ADV}{_STOPPED}"
                r"|(?:my |the )?(?:disabled|paused|unavailable) sources"),
    ("sources", rf"(?:what|which|how many) {_MY}{_SOURCE} {_ABLE}"
                rf"|(?:what|which) (?:are )?(?:the |my )?{_SOURCE} {_THAT}|(?:the )?{_SOURCE} {_THAT}"
                rf"|(?:what|which|how many) {_MY}{_SOURCE} (?:are|is|have been) {_ADV}{_STANDING}"
                rf"|(?:what|which) {_MY}{_SOURCE} (?:have|did) i (?:approved?|enabled?|allow(?:ed)?|"
                rf"give you|given you|add(?:ed)?)(?: access to)?"
                rf"|(?:what|which) {_MY}{_SOURCE} do {_YOU} {_ADV}(?:have|know|know about)"
                rf"|what(?:'s| is| are) (?:the |my |your )?(?:currently )?(?:approved|enabled) {_SOURCE}"
                rf"|what are (?:my|your) (?:current )?sources"
                rf"|(?:do|does) (?:{_YOU}|i) {_ADV}have (?:any )?(?:approved |enabled )?sources"
                rf"(?: approved| enabled)?"
                rf"|(?:are|is) (?:any|there any|my|the|all (?:of )?my) {_MY}{_SOURCE} {_ADV}{_STANDING}"
                rf"|(?:all |my |the |your )*(?:approved|enabled) {_SOURCE}"
                rf"|what(?:'s| is) the (?:status|state|standing) of (?:my |the |your )?(?:approved )?"
                rf"sources|what have i (?:approved|given you access to|let you (?:read|see))"
                rf"|what did i (?:approve|give you access to|let you (?:read|see))"
                rf"|{_ABLE} {_MY}{_SOURCE}"),
    ("mode", rf"(?:is|are) (?:the )?{_MODE} (?:{_ADV})(?:on|off|paused|enabled|disabled|active|running)"
             rf"|(?:what(?:'s| is) (?:the )?)?(?:status|state) of {_MODE}|what(?:'s| is) {_MODE} set to"
             rf"|(?:what|which)(?: {_SOURCE}| {_INFO})? (?:can|can't|could|are|do) {_YOU} (?:not )?"
             rf"(?:allowed to |able to |have access to )?{_SEE}?(?: )?(?:when|while|if|with|under|in) "
             rf"(?:the )?(?:current |my )?(?:{_MODE})(?: (?:is )?(?:on|off|paused|enabled|disabled))?"
             rf"|(?:can|could) {_YOU} (?:still )?read (?:\w+ ){{0,3}}(?:when|while|if|with) {_MODE} "
             r"(?:is )?(?:on|off|paused)"),
    ("reading", rf"what(?:(?: all| else|(?: {_MY})?{_INFO}| other {_INFO}))? {_ADV}{_ABLE}"
                rf"|which {_MY}{_INFO} {_ABLE}|what(?:'s| is) (?:the )?{_INFO} {_THAT}"
                rf"|what(?:'s| is) it {_THAT}|what {_THAT}"
                rf"|what (?:kind of |sort of |level of )?(?:access|permissions?) (?:do|does) {_YOU} "
                rf"{_ADV}have|what(?:'s| is| are) your (?:current )?(?:access|permissions?)(?: level)?"
                rf"|how much (?:access )?(?:do|can) {_YOU} (?:have|have access to|see|read)"
                rf"|{_ABLE} (?:anything|something|everything|{_MY}{_INFO}|to it all|my (?:whole |entire )?"
                r"(?:computer|mac|laptop|disk|drive))(?: else)?"),
]
_COMPILED = [(name, re.compile(rf"^{_PRE}(?:{pattern}){_END}$")) for name, pattern in _FAMILIES]

# About one named thing. The name must be a source or project; what else it may be is decided
# in ``parse``.
_KIND = r"(?: (?P<kind>sources?|folders?|projects?|director(?:y|ies)))?"
_NAMED = [
    ("standing", re.compile(
        rf"^{_PRE}(?:is|are|was) (?P<name>.+?){_KIND} {_ADV}(?:an? )?(?P<word>{_STANDING}|{_STOPPED}|{_REVOKED}|"
        rf"mapped|unmapped)(?: (?:source|folder)| to (?:(?:an?|any|the) )?(?:approved )?(?:source|"
        rf"folder))?{_END}$")),
    ("standing", re.compile(
        rf"^{_PRE}(?:what(?:'s| is) the )?(?:access |permission )?(?:status|state|standing) (?:of|for) "
        rf"(?P<name>.+?) (?P<kind>source|folder){_END}$")),
    ("access", re.compile(
        rf"^{_PRE}(?:(?:do|does) {_YOU} {_ADV}have {_ADV}(?:any |read )?(?:access|permission) to"
        rf"(?: {_SEE})?|(?:are|is) {_YOU} {_ADV}(?:allowed|permitted|able) to {_SEE}"
        rf"|why (?:can't|cannot|don't|can) {_YOU} (?:not )?(?:have access to|{_SEE})) "
        rf"(?P<name>.+?){_KIND}{_END}$")),
    ("read", re.compile(rf"^{_PRE}(?:can|could|may|can't) {_YOU} {_ADV}(?:read|see|access) "
                        rf"(?P<name>.+?){_KIND}{_END}$")),
]
# Said of a project these ask about the work, not about access ("is Atlas paused?").
_WORK_STATE = frozenset(("active", "on", "off", "available", "unavailable", "connected", "paused",
                         "inactive"))
_POINTER = re.compile(r"^(?:it|this|that|these|those|them|one|the|(?:this|that|the|my|a) "
                      r"(?:one|thing))?$")
# Things that are not folders at all: Kaguya has no such access in this version.
_NEVER = re.compile(r"^(?:(?:the|my|any|your) )*(?:internet|web|network|cloud|wi-?fi|e-?mails?|inbox|"
                    r"calendars?|contacts|messages|texts|photos|camera|passwords?|keychain|location|"
                    r"bank account|browser history)$")
_SCREEN = re.compile(r"\b(?:screens?|displays?)\b")
_MICROPHONE = re.compile(r"\b(?:microphone|mic)\b")
SCREEN = ("Not on my own. If screen access is on, I can take one capture at a time, which you ask for "
          "and confirm right before it happens. I never watch or record the screen.")
NEVER = ("No. I have no access to that. The only things I can ever read are folders you approve as "
         "sources.")
UNLISTED = ("No approved source or project has exactly that name, so I cannot read it. I can only ever "
            "read folders you approve as sources.")

# Mentions access without being a question above: ask, never guess or chat.
_LOOSE = re.compile(
    r"\b(?:acc?ess?(?:es|ible|ing)?|acess|permiss?ions?|(?:approved|enabled|disabled|revoked|mapped) \w+|"
    r"(?:allowed|permitted|able) to (?:read|see|access|open|view|look))\b"
    rf"|\b(?:what|which|wich|wat)(?: \w+){{0,4}} {_YOU}(?: \w+){{0,3}} (?:see|read|view)\b"
    rf"|^(?:(?:my|the|your|what about|and) )*(?:sources?|soruces?|folders?|{_MODE})$")
_ABOUT_YOU = re.compile(rf"\b(?:{_YOU}|your|i|my|we)\b")
_DO = re.compile(r"^(?:please |now |just )*(?:(?:can|could|will|would) (?:you|u) (?:please )?)?(?:give|get|"
                 r"grant|take|add|approve|enable|disable|revoke|remove|delete|change|make|let|open|start|"
                 r"stop|turn|set|request|allow|send|write|run|map|use|go|read|scan|index|refresh|"
                 r"start|complete|defer|snooze|dismiss|acknowledge)\b")


class Question(NamedTuple):
    family: str
    name: str = ""


def key(name: str) -> str:
    return re.sub(r"^(?:the|my) ", "", normalize(name).replace("_", " "))


def parse(policy, text: str) -> Optional[Question]:
    """The access question the whole request is, or None. Never a guess at a name: a named
    question counts only for an exact source or project name, or wording that can mean
    nothing else ("do you have access to ...")."""
    t = normalize(text)
    if not t or len(t) > 160:
        return None
    for family, pattern in _COMPILED:
        if pattern.match(t):
            return Question(family)
    known, folders = None, set()
    for how, pattern in _NAMED:
        m = pattern.match(t)
        if not m:
            continue
        name, kind = key(m.group("name")), m.group("kind") or ""
        if known is None:
            folders = {key(_folder(s)) for s in policy.sources()}
            known = folders | {key(p.name) for p in ProjectBook(policy).list()}
        full = key(f"{name} {kind}")
        about_source = kind.startswith(("source", "folder", "director"))
        if full in known or name in known:
            chosen = full if full in known else name
            word = m.group("word") if how == "standing" and "word" in m.groupdict() else ""
            if word in _WORK_STATE and not about_source and chosen not in folders:
                return None
            return Question("named", chosen)
        if _POINTER.match(name):
            return Question("unclear")
        if how == "access":
            if _NEVER.match(full):
                return Question("never")
            if _SCREEN.search(full):
                return Question("screen")
            if _MICROPHONE.search(full):
                return Question("microphone")
        if how == "access" or (how == "standing" and about_source):
            # "Atlas and Thesis": never "no" to something that names a real one
            partly = any(k and re.search(rf"(?<!\w){re.escape(k)}(?!\w)", full) for k in known)
            return Question("unclear" if partly else "unlisted")
    return None


def unclear(text: str) -> bool:
    """Whether a request no rule answered is still about access: then Kaguya asks which
    question is meant. It is neither chat nor sent to a model."""
    t = normalize(text)
    if not t or len(t) > 200 or _DO.match(t) or not _LOOSE.search(t):
        return False
    return len(t.split()) <= 4 or bool(_ABOUT_YOU.search(t))


# --- the records ---------------------------------------------------------------------------------

def source_names(policy) -> List[str]:
    return [_folder(s) for s in policy.sources()]


def _folder(source) -> str:
    return os.path.basename(source.path.rstrip(os.sep))


def _shown(name: str, fallback: str) -> str:
    """A stored name, safe to show and say: one short line, and never something that looks
    like a secret."""
    clean = " ".join("".join(c if c.isprintable() else " " for c in name or "").split())
    if not clean or RegexSecretsScanner().scan("name", clean.encode("utf-8", "replace")):
        return fallback
    return clean if len(clean) <= MAX_NAME else clean[:MAX_NAME - 1] + "\u2026"


def _source_name(source) -> str:
    return _shown(_folder(source), "a source whose name is not shown")


def _project_name(project) -> str:
    return _shown(project.name, "a project whose name is not shown")


def _plural(names: List[str], word: str) -> str:
    return word if len(names) == 1 else word + "s"


class _Records:
    """One read of the stored configuration and projects."""

    def __init__(self, policy):
        self.limit = MAX_NAMED
        config = policy.store.load_config()
        self.on = bool(config["secretary_mode"])
        self.sources = sorted(config["sources"], key=lambda s: (_folder(s).lower(), s.id))
        self.projects = ProjectBook(policy).list()
        self.by_id = {s.id: s for s in self.sources}
        self.enabled = [s for s in self.sources if s.enabled]
        self.disabled = [s for s in self.sources if not s.enabled]
        self.mapped = [p for p in self.projects if self.of(p)]
        self.orphans = [p for p in self.projects if p.source_ids and not self.of(p)]
        self.unmapped = [p for p in self.projects if not p.source_ids]

    def join(self, names: List[str]) -> str:
        """"A, B and C", as the sentence says it (underscores as spaces, so a voice can say it;
        the lines under the answer keep each exact name). Repeated names are counted, and a long
        list ends with how many more."""
        names = [n.replace("_", " ") for n in names]
        counts = Counter(names)
        parts = [n if counts[n] == 1 else f"{n} ({counts[n]} of them)" for n in dict.fromkeys(names)]
        if len(parts) > self.limit:
            left = sum(counts[n] for n in list(dict.fromkeys(names))[self.limit:])
            parts = parts[:self.limit] + [f"{left} more"]
        return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]

    def of(self, project) -> List[Any]:
        return [self.by_id[i] for i in project.source_ids if i in self.by_id]

    def source_line(self, s) -> str:
        twin = sum(_folder(x) == _folder(s) for x in self.sources) > 1
        name = _source_name(s) + (f" ({s.id[:8]})" if twin else "")
        if not s.enabled:
            return f"Source {name}: approved, disabled. Not eligible until you enable it."
        if not self.on:
            return f"Source {name}: approved, enabled. Not eligible while Secretary Mode is paused."
        return f"Source {name}: approved, enabled. Eligible, in a refresh you start and confirm."

    def project_line(self, p) -> str:
        name, sources = _project_name(p), self.of(p)
        if not sources:
            return (f"Project {name}: its source is no longer approved. Not eligible."
                    if p.source_ids else f"Project {name}: not mapped to a source. Not eligible.")
        gone = len(set(p.source_ids)) - len(sources)
        extra = f" {gone} more no longer approved." if gone else ""
        return (f"Project {name}: mapped to {', '.join(_source_name(s) for s in sources[:MAX_NAMED])}"
                f"{f' and {len(sources) - MAX_NAMED} more' if len(sources) > MAX_NAMED else ''}.{extra} "
                + ("Eligible, in a refresh you start and confirm."
                   if self.on and any(s.enabled for s in sources) else
                   "Not eligible while Secretary Mode is paused." if any(s.enabled for s in sources)
                   else "Not eligible until you enable its source."))


def _when(r: _Records, subject: str = "them") -> str:
    """What it takes to read an enabled source, under the current Secretary Mode."""
    if r.on:
        return (f"I can read {subject} only when Secretary Mode is on and you start a refresh. "
                "Secretary Mode is on now.")
    return (f"Secretary Mode is paused, so I cannot read {subject} now. Reading needs you to resume "
            "it and start a refresh.")


def _off(r: _Records) -> str:
    names = [_source_name(s) for s in r.disabled]
    return (f"{r.join(names)} {'is' if len(names) == 1 else 'are'} approved but disabled, so I cannot "
            f"read {'it' if len(names) == 1 else 'them'} until you enable "
            f"{'it' if len(names) == 1 else 'them'}.")


def _them(items: List[Any]) -> str:
    return "it" if len(items) == 1 else "them"


# --- the answers ---------------------------------------------------------------------------------

def _sources(r: _Records) -> str:
    if not r.sources:
        return NO_SOURCES
    if not r.enabled:
        return f"{_off(r)} {NO_OTHERS}"
    names = [_source_name(s) for s in r.enabled]
    lead = (f"I currently have access to the approved {_plural(names, 'source')} {r.join(names)}."
            if r.on else f"The approved {_plural(names, 'source')} I could read "
                         f"{'is' if len(names) == 1 else 'are'} {r.join(names)}.")
    return " ".join([lead, _when(r, _them(names))] + ([_off(r)] if r.disabled else []) + [NO_OTHERS])


def _gone(r: _Records) -> List[str]:
    if not r.orphans:
        return []
    names = [_project_name(p) for p in r.orphans]
    return [f"{r.join(names)} {'was' if len(names) == 1 else 'were'} mapped to a source that is no "
            f"longer approved, so I cannot read {_them(names)}."]


def _projects(r: _Records) -> str:
    if not r.sources:
        return " ".join([NO_SOURCES] + _gone(r))
    if not r.mapped:
        return " ".join([NO_PROJECTS] + _gone(r))
    ready = [p for p in r.mapped if any(s.enabled for s in r.of(p))]
    stopped = [p for p in r.mapped if p not in ready]
    out = []
    if ready:
        names = [_project_name(p) for p in ready]
        out += [f"The {_plural(names, 'project')} mapped to my approved sources "
                f"{'is' if len(names) == 1 else 'are'} {r.join(names)}.",
                _when(r, "their sources" if len(names) > 1 else "its source")]
    if stopped:
        names = [_project_name(p) for p in stopped]
        out.append(f"{r.join(names)} {'is' if len(names) == 1 else 'are'} mapped to a disabled source, "
                   f"so I cannot read {_them(names)} until you enable it.")
    return " ".join(out + _gone(r))


def _stopped(r: _Records) -> str:
    if not r.sources:
        return NO_SOURCES
    first = _off(r) if r.disabled else "None of your approved sources is disabled."
    return first if r.on or not r.enabled else (
        f"{first} Secretary Mode is paused, so I cannot read any source now.")


def _revoked(r: _Records) -> str:
    return " ".join(["I don't keep a list of revoked sources: once you revoke one, I forget it and "
                     "cannot read it."] + _gone(r))


def _mode(r: _Records) -> str:
    if r.on:
        first = "Secretary Mode is on."
        if not r.enabled:
            return f"{first} {_sources(r)}"
        names = [_source_name(s) for s in r.enabled]
        return (f"{first} I can read the approved {_plural(names, 'source')} {r.join(names)}, but only "
                f"when you start a refresh. While it is paused I read nothing.")
    return ("Secretary Mode is paused, so I cannot read any source now. I can still answer from what "
            "you have already approved. Reading needs you to resume it and start a refresh.")


# After another answer (``continuity``): the same records, said for a follow-up.

def _mapped(r: _Records) -> List[str]:
    if not r.mapped:
        return [f"No projects are mapped to {_them(r.sources)} yet."]
    names = [_project_name(p) for p in r.mapped]
    return [f"The {_plural(names, 'project')} mapped to {_them(r.sources)} "
            f"{'is' if len(names) == 1 else 'are'} {r.join(names)}."]


def _inventory(r: _Records) -> str:
    if not r.sources:
        return NO_SOURCES
    out = []
    if r.enabled:
        names = [_source_name(s) for s in r.enabled]
        verb = "is" if len(names) == 1 else "are"
        out.append(f"The approved {_plural(names, 'source')} currently available {verb} {r.join(names)}."
                   if r.on else f"The approved {_plural(names, 'source')} {verb} {r.join(names)}, but "
                                f"Secretary Mode is paused, so I cannot read {_them(names)} now.")
    return " ".join(out + ([_off(r)] if r.disabled else []) + _mapped(r) + _gone(r))


def _enabled(r: _Records) -> str:
    if not r.enabled:
        return _sources(r)
    names = [_source_name(s) for s in r.enabled]
    return " ".join([f"{r.join(names)} {'is' if len(names) == 1 else 'are'} enabled.",
                     _when(r, _them(names))] + ([_off(r)] if r.disabled else []))


def _why(r: _Records) -> str:
    out = ["What I can read is your decision: only folders you have approved, only while Secretary Mode is "
           "on, and only in a refresh you start."]
    if not r.sources:
        return f"{out[0]} You have approved none yet."
    if not r.on:
        out.append("Secretary Mode is paused now.")
    if r.disabled:
        out.append(_off(r))
    if not r.mapped:
        out.append("A project is mapped only when you link it to a source, and none is linked yet.")
    return " ".join(out + _gone(r))


def _meaning(r: _Records) -> str:
    def count(items, word):
        return f"{len(items) or 'no'} {word}{'' if len(items) == 1 else 's'}"
    return ("An approved source is a folder you have allowed me to read. A project is mapped when you link "
            "it to one. Approving a folder reads nothing: I read it only in a refresh you start while "
            f"Secretary Mode is on. You have {count(r.sources, 'approved source')} and "
            f"{count(r.mapped, 'mapped project')}.")


def _named(r: _Records, name: str) -> Tuple[str, List[str]]:
    sources = [s for s in r.sources if key(_folder(s)) == name]
    projects = [p for p in r.projects if key(p.name) == name]
    said = []
    if not sources and not projects:  # removed since the question was read
        return UNLISTED, []
    if len(sources) > 1:
        said.append(f"{len(sources)} approved sources are called {r.join([_source_name(sources[0])])}; "
                    f"{sum(s.enabled for s in sources)} of them "
                    f"{'is' if sum(s.enabled for s in sources) == 1 else 'are'} enabled.")
    elif sources:
        s = sources[0]
        said.append(f"{r.join([_source_name(s)])} is an approved source, and it is "
                    f"{'enabled' if s.enabled else 'disabled'}.")
    for p in projects:
        own = r.of(p)
        label = "The project " + r.join([_project_name(p)])
        if own:
            said.append(f"{label} is mapped to the approved {_plural(own, 'source')} "
                        f"{r.join([_source_name(s) for s in own])}.")
            sources += [s for s in own if s not in sources]
        else:
            said.append(f"{label} was mapped to a source that is no longer approved, so I cannot read "
                        "it." if p.source_ids else f"{label} is not mapped to a source, so I cannot "
                                                   "read it.")
    if sources:
        said.append(_when(r, _them(sources)) if any(s.enabled for s in sources) else
                    f"I cannot read {_them(sources)} until you enable {_them(sources)}.")
    lines = [r.source_line(s) for s in sources] + [r.project_line(p) for p in projects]
    return " ".join(said), lines


_PLAIN = {"never": NEVER, "unlisted": UNLISTED, "screen": SCREEN, "microphone": REPLIES["hearing"]}


def _say(r: _Records, q: Question) -> Tuple[str, List[str]]:
    if q.family == "named":
        return _named(r, q.name)
    if q.family == "projects":
        return _projects(r), [r.project_line(p) for p in r.mapped + r.orphans + r.unmapped]
    if q.family == "revoked":
        return _revoked(r), []
    if q.family == "stopped":
        return _stopped(r), [r.source_line(s) for s in r.disabled]
    if q.family == "enabled":
        return _enabled(r), [r.source_line(s) for s in r.enabled]
    if q.family == "inventory":
        return _inventory(r), ([r.source_line(s) for s in r.sources]
                               + [r.project_line(p) for p in r.mapped + r.orphans])
    say = {"mode": _mode, "why": _why, "meaning": _meaning}.get(q.family, _sources)
    return say(r), [r.source_line(s) for s in r.sources]


def answer(policy, q: Question) -> Dict[str, Any]:
    """The fixed answer to one access question. Reads stored records only."""
    from .ask import _clarify, _result
    if q.family == "unclear":
        out = _clarify("What would you like to know about my access?",
                       [{"label": o, "request": o} for o in OPTIONS])
        out["about"] = {"family": "access:unclear"}
        return out
    r = _Records(policy)
    if q.family in _PLAIN:
        said, lines = _PLAIN[q.family], [f"To see what is approved, ask: {OPTIONS[0]}"]
    else:
        said, lines = _say(r, q)
        while len(said) > MAX_SAID and r.limit > 1:  # name fewer, count the rest
            r.limit -= 1
            said, lines = _say(r, q)
    if len(lines) > MAX_LINES:
        lines = lines[:MAX_LINES] + [f"And {len(lines) - MAX_LINES} more."]
    out = _result("answer", said, context=lines, details=[PRIVACY, PROTECTED],
                  actions=[{"label": "Open sources", "target": "view:sources"}], fixed=True)
    out["about"] = {"family": f"access:{q.family}", **_about(r, q)}
    return out


def _about(r: _Records, q: Question) -> Dict[str, List[str]]:
    """The names an answer was about, for a follow-up (``continuity.Turn``)."""
    if q.family in _PLAIN or q.family == "revoked":
        return {}
    if q.family == "named":
        projects = [p for p in r.projects if key(p.name) == q.name]
        own = {s.id for p in projects for s in r.of(p)}
        sources = [s for s in r.sources if s.id in own or key(_folder(s)) == q.name]
    else:
        projects, sources = r.mapped, {"stopped": r.disabled, "enabled": r.enabled}.get(q.family, r.sources)
    return {"projects": [p.name for p in projects], "sources": [_folder(s) for s in sources]}
