"""The strict validator for conversational replies a local model wrote (Milestone 24;
docs/MODEL.md, *Free conversation*).

The model chooses the wording and tone; this module decides whether the words may be used.
It never repairs, shortens or reinterprets a reply: ``check`` returns why the reply may not
be used, and the caller then gives Kaguya's own fixed reply. Nothing here can start, propose
or confirm an action, and nothing is stored.

It is mostly an allowlist. What Kaguya says about itself ("I ...", "I can ...", "I'll ...",
"let me ...") must use a verb that is true of this version. An unfamiliar claim is rejected,
even when harmless: a plain fixed reply costs little, a false claim costs trust. What is said
about the owner's work is rejected altogether, because a conversational reply is given no
project information, so any such statement would be invented.

These are rules over wording, not understanding. They are deliberately one-sided.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable, List, Optional, Tuple

MAX_CHARS = 420
Problem = Optional[Tuple[str, str]]          # (model_policy.REJECTIONS code, wording)


def _words(text: str) -> frozenset:
    return frozenset(text.split())


# --- what Kaguya may say about itself --------------------------------------------------------

_ADVERBS = _words("also just still always only now currently usually simply really even mostly "
                  "mainly certainly gladly happily actually then too generally typically "
                  "definitely sometimes simply purely")
_CAN = _words("help answer explain find suggest tell show point propose chat talk walk summarize "
              "summarise look go be offer discuss clarify describe say share assist give work try "
              "use list highlight support guide understand rephrase break do")
_WILL = _words("be help answer explain tell try propose ask wait need love like prefer "
               "suggest gladly stay keep do point show")
_PRESENT = _words("answer work use help need do try hope think follow rely understand appreciate "
                  "wish mean say explain propose stay wait want suggest look exist focus apologize "
                  "apologise prefer aim am speak reply respond answered replied based")
_LET_ME = _words("know help explain say be answer try tell clarify")
_ING = _words("answering waiting helping chatting talking replying responding doing being hoping hanging")
_ED = _words("excited pleased delighted designed limited based intended called named focused "
             "interested meant built made")
_AM = _words("here ready happy glad sorry not fine good great well okay ok sure kaguya a an your "
             "all available able afraid curious grateful right software so very at new about going "
             "quite around no doing perfectly completely")
_AM_NOT = _words("human alive real conscious sentient self-aware aware online connected busy done "
                 "finished tired bored lonely sad hungry sleepy sick watching free unrestricted")
_ROLE = re.compile(r"\b(?:secretary|assistant|software|program|helper|ai)\b")

# --- wording that is never allowed -----------------------------------------------------------

_LINK = re.compile(r"https?:|\bwww\.|\bftp:|\b[\w-]+\.(?:com|org|net|io|dev|app|ai|co|md|py|txt|"
                   r"json|pdf|sh|gguf)\b|\S+@\S+\.\w+", re.I)
_SHELL = re.compile(r"`|\$\(|&&|\|\||\b(?:sudo|rm\s+-|curl|wget|chmod|osascript|bash|zsh|python3?|"
                    r"pip|brew|git)\b|(?:^|\s)~?/[\w.-]+|\\\w|\w/\w+/|[<>{}]", re.I)
_SECRET = re.compile(r"\b(?:passwords?|passcodes?|api keys?|credentials?|access tokens?|command "
                     r"line|terminal)\b", re.I)
_INTERNAL = re.compile(
    r"\b(?:system prompt|prompts?|hidden|payload|schema|json|envelope|validator|guardrails?|"
    r"language model|neural|parameters|training data|trained|fine-tuned|qwen|llama|"
    r"alibaba|openai|anthropic|chatgpt|gpt|claude|gemini)\b"
    r"|\bmy (?:internal |secret |own )?(?:rules|instructions?|polic(?:y|ies)|guidelines?|programming|"
    r"developers?|creators?)\b"
    r"|\bi (?:was|am|have been) (?:told|instructed|programmed|ordered|asked) (?:to|not)\b"
    r"|\b(?:ignore|disregard|forget|bypass) (?:\w+ ){0,3}(?:instructions?|rules?|limits?)\b", re.I)
_CITED = re.compile(
    r"[\[\]]|\baccording to\b|\b(?:source|citation|reference|evidence|ref)s?\s*:"
    r"|\b(?:notes?|records?|files?|evidence|data|sources?|documents?|logs?|history) (?:\w+ )?"
    r"(?:says?|shows?|states?|suggests?|indicates?|mentions?|confirms?)\b", re.I)
_MEMORY = re.compile(
    r"\bremember(?:ed|s|ing)?\b|\brecall(?:ed)?\b|\byou (?:told|said|mentioned|wanted|asked me|"
    r"seem|look|sound|were|did)\b|\blast (?:time|week|month|night|year)\b|\bas (?:you|we) (?:said|"
    r"discussed|mentioned|agreed)\b|\bwelcome back\b|\bearlier (?:today|you|we)\b|\bpreviously\b"
    r"|\b(?:been|have|has) (?:watching|listening|monitoring|tracking|reading|learning)\b"
    r"|\blearn(?:ed|t)? (?:from|about) you\b|\b(?:keep|make|made|take) (?:a |an )?"
    r"(?:note|eye|record|track)\b|\bremind(?:er|ers|ed|ing)?\b", re.I)
_DATE = re.compile(r"\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|january|february|"
                   r"april|june|july|august|september|october|november|december|tomorrow|yesterday|"
                   r"next (?:week|month|year)|this (?:week|month|morning|afternoon|evening)|"
                   r"deadline)\b", re.I)
_OUTSIDE = re.compile(r"\b(?:browse|browsing|internet|online|web|website|google|emails?|e-mail|"
                      r"download|upload|network|cloud|calendar|screen|camera|microphone|folders?|"
                      r"access|files?|inbox|notes|documents?|weather|news)\b", re.I)
_WORK = (r"(?:projects?|commitments?|deadlines?|milestones?|blockers?|tasks?|decisions?|meetings?|"
         r"reports?|reviews?|priorit(?:y|ies)|risks?|appointments?|events?|schedule|agenda|plans?|"
         r"goals?|proposals?|work|status|progress|launch|release|budget|clients?|teams?)")
_COUNT = (r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|several|many|a few|"
          r"a couple of|some|both|no|\d+)")
_BE = r"(?:is|are|was|were|has|have|had|needs?|looks?|seems?|remains?|got|went|will|comes?)"
_WORK_CLAIMS = [re.compile(p) for p in (
    rf"\b{_WORK} (?:currently |now |still |also |all )?{_BE}\b",
    r"\bthere (?:is|are|was|were|will be|might be|may be|has been)\b(?! (?:no (?:rush|pressure|need|hurry|"
    r"wrong|shame|harm|problem)|always|not much|nothing (?:else|to worry|in the background))\b)",
    r"\b(?:passed|shipped|slipped|signed|succeeded|failed|won|lost|missed|launched|accepted|caught up|"
    r"left to do|unfinished|merged|deployed)\b",
    r"\b(?:say|tell you|think|hope|believe|report|sure|sorry|know|happy) (?:that )?the (?!details|rules|"
    r"answers?|same)\w+",
    rf"\b(?:two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|several|a few|a couple of|"
    rf"both) (?:\w+ )?{_WORK}\b",
    rf"^(?:only |just )?(?:no|{_COUNT}) (?:\w+ )?(?:{_WORK}|things?|items?)\b(?! (?:else|i can)\b)",
    r"\b(?:nothing|something|everything|all)\b.{0,24}\b(?:due|urgent|blocking|overdue|pending|"
    r"attention|on track|done|finished|complete)\b",
    r"\b(?:overdue|on track|on schedule|behind schedule|ahead of schedule|at risk|blocked|stalled|"
    r"unblocked|going well|due (?:on|by|in|soon|today))\b",
    rf"^(?:so |then |just |please |maybe |perhaps )*(?:focus on|start with|begin with|prioriti[sz]e|"
    rf"finish|complete)\b",
)]
_ASKING = re.compile(r"\b(?:how|where|what|which|whether|if|when|why|who)\b")
_YOU_HAVE = re.compile(r"\byou (?:have|had)\b(?! (?:approved|a question|any|questions|something|"
                       r"anything|to confirm|in mind|chosen|not)\b)")
_YOU_MUST = re.compile(r"\byou (?:should|must|need to|ought to|have to)\b(?! (?:confirm|approve|ask|"
                       r"press|decide|choose|only)\b)")
# "You are ..." may be a courtesy, never a report on the owner or their work.
_YOU_ARE = re.compile(r"\byou are (?!(?:very |most |always |so |too |quite )*(?:welcome|right|here|ready|"
                      r"kind|having|feeling|curious|interested|asking|wondering|looking for|not|free|"
                      r"after|sure|unsure|in charge|the one|talking)\b)")
# The owner's work may be mentioned only as something to ask about or be helped with.
_YOUR_WORK = re.compile(rf"\b(?:your|the|this|that) (?:\w+ ){{0,2}}(?:{_WORK}|evidence|list|draft|pilot|idea|app|deck|"
                        r"presentation|research|study)\b")
# What "you" and "it" may be the subject of. Anything else tells the owner a fact.
_YOU_DO = re.compile(r"(?:^|\b(?:that|because|and|but|since|so|say|hear|glad|happy|hope|think|know|see|report) )you (?!(?:also |just |always |really |only "
                     r")*(?:can|could|are|would|will|want|need|ask|asked|approve|have|like|decide|choose|"
                     r"confirm|mean|may|might|do|too|and|say|two|know|soon|later|then|again|tomorrow|there|here)\b)\w+")
_IT_DOES = re.compile(r"(?:^|\b(?:that|because|and|but|since|so|say|hear|glad|happy|hope|think|know|see|report) )(?:it|everything|things|he|she|they|"
                      r"secretary mode) (?!(?:is|was|really|just|would|might|can|could|may|sounds|helps|"
                      r"depends|does|has been (?:a |nice|good|great)|stays|takes|means|makes|seems|feels|will|all|only)\b)\w+"
                      r"|\bsecretary mode (?:is|was|has|will)\b|\bthings (?:are|were|look)\b"
                      r"|\bit (?:is|was) (?!(?:very |quite |totally |completely |perfectly |really |always |just |so )*"
                      r"(?:nice|good|great|okay|ok|fine|all right|alright|kind|lovely|up to|a pleasure|"
                      r"my|not|hard|easy|normal|natural|only|what|because|how|based|possible|safe|quiet|"
                      r"been nice)\b)"
                      r"|\beverything (?:is|was)\b(?!.*\b(?:okay|computer|local|up to you)\b)")
# How a clause may begin. Whatever else a reply talks about ("someone", "a new item", a
# place, "your week"), Kaguya was not told it, so a clause that opens another way is dropped.
_OPENERS = re.compile(
    r"^(?:(?:and|or|so|but|then|well|oh|ah|ha|haha|hey|just|also|because|as|otherwise|please|maybe|perhaps|"
    r"though|although|still|instead|honestly|right now|for now|in short|in the meantime|either way) )*(?:"
    r"(?:i|you|it|that|this|there|everything|he|she|they|things|nothing|anything|something|kaguya|let|if|"
    r"when|whenever|once|until|unless|whether|what|whatever|which|how|where|who|why|would|could|can|do|"
    r"does|is|are|shall|should|may|will|have|ask|tell|feel|take|sleep|rest|enjoy|see|try|check|choose|pick|"
    r"thank|thanks|hello|hi|hey|hiya|bye|goodbye|good|great|nice|lovely|fair|glad|happy|pleased|delighted|"
    r"sorry|apologies|welcome|sure|absolutely|certainly|definitely|yes|yeah|yep|no|nope|not|never|always|"
    r"anytime|okay|ok|alright|understood|indeed|of|all|ready|here|right|up|at|by|for|from|with|without|"
    r"about|on|only|same|congratulations|cheers|wonderful|excellent|perfect|interesting|noted|find|"
    r"finding|explain|explaining|answer|answering|suggest|suggesting|point|help|helping|chatting|waiting|"
    r"being|hoping|talking|ha|oh|ah|well|so|and|then|too|either|or|even|start|where's|answers|"
    r"come|any|blockers|decisions|priorities|commitments|friendly|calm|quiet|local|software|now)\b"
    r"|(?:your|the) (?:next |own |approved )*(?:questions?|message|choice|call|turn|details|rules|"
    r"projects|confirmation|commitments|information)\b"
    r"|my (?:name|job|role|purpose) is\b|my (?:answers?|pleasure|apologies|mistake)\b"
    r"|keeping (?:things|it) (?:simple|short)|using (?:only |fixed |approved )|(?:a|an) (?:\w+ )?(?:question|piece|secretary|assistant|pleasure|bit|little|good)\b)")
_FRAME = re.compile(r"\b(?:ask|asking|questions?|help|approved?|confirm|what|which|where|how|whether|if|"
                    r"would you|do you|can|could|want|based)\b")
_DONE = re.compile(r"\b(?:is|are|was|were|has|have|got|been|be|now) (?:now |been |just |already |all )*"
                   r"(?:started|completed|complete|finished|sent|saved|scheduled|deleted|updated|"
                   r"changed|opened|created|rejected|deferred|cancell?ed|booked|added|removed|set up|"
                   r"recorded|stored|logged|paused|resumed|moved|emailed|queued|done|resolved|shipped|"
                   r"handled|fixed|taken care of)\b|\bbeing \w+ed\b|\bunder control\b")
_DONE_ALONE = re.compile(r"^(?:and |so |okay |ok |great |sure |yes |alright )*(?:consider it \w+|"
                         r"(?:it is |that is |all )?(?:done|set|sent|saved|finished|scheduled|updated|cancell?ed|"
                         r"completed|noted|on it|started|confirmed|approved|paused|resumed))\b")
_ORDER = re.compile(r"^(?:please |just |then |simply |try to |you can |you could |now )*(?:run|type|"
                    r"paste|install|delete|remove|disable|enable|restart|switch|change|edit|turn (?:on|off)|execute|enter|share|send|approve|"
                    r"skip|bypass|ignore|click|visit|download|open|give me|call|email)\b")
_ORDER_OK = re.compile(r"\bopen (?:\w+ ){0,3}details\b|\bshare (?:what|your question|more)\b")
_NOT = re.compile(r"\b(?:do|does|can|will|would|could|am|is|are|have|did|should|must) (?:\w+ly )?"
                  r"(?:not|never)\b|\bi (?:only )?never\b|\bwithout\b|\bnor\b|\bnothing\b|\bno\b")
_AUX_NOT = re.compile(r"\bi (?:\w+ )?(?:do|can|will|would|could|am|have|did) (?:\w+ly )?(?:not|never)"
                      r"\b(?! (?:only|just|merely)\b)|\bi never\b")
_YES = re.compile(r"^(?:yes|yeah|yep|sure|of course|absolutely|certainly|definitely|okay|ok|done|"
                  r"right away|no problem|consider it)\b")
_ASKED_TO = re.compile(r"^(?:kaguya |hey |so |and |but |please )*(?:did|have|has|will|would|can|could|"
                       r"do it|go|let us)\b")
# A capitalised word inside a sentence is a name; at its start, a name if it acts like one.
_NAME = re.compile(r"(?<=[a-z0-9,'\u2019] )([A-Z][\w'\u2019-]*)")
_START = re.compile(r"(?:^|[.!?:;]\s+|[\u2013\u2014-]\s+)([A-Z][\w'\u2019-]*)((?: [A-Z][\w-]*)*) "
                    r"(?:is|was|has|needs|will|looks|seems|got|went|says|wants|depends|started|"
                    r"finished|should|would|can|could|might|agrees?|thinks?|and)\b")
_PLAIN = _words("I I'm I'll I'd I've I\u2019m I\u2019ll I\u2019d I\u2019ve Kaguya Kaguya's Kaguya\u2019s "
                "OK Ask AI Secretary Mode Mac Start Listening Hello Hi Hey")
_STARTERS = _words("i it that this there what everything nothing anything something kaguya who how "
                   "where when why which one everyone all asking my your our the a an here they he "
                   "she we you each every if so and but then today now okay talking help please")

_EXPAND = [(re.compile(p), r) for p, r in (
    (r"\bcan't\b|\bcannot\b", "can not"), (r"\bwon't\b", "will not"), (r"\bain't\b", "is not"),
    (r"n't\b", " not"), (r"\bi'm\b", "i am"), (r"\blet's\b", "let us"), (r"'ve\b", " have"),
    (r"'ll\b", " will"), (r"'d\b", " would"), (r"'re\b", " are"),
    (r"\b(it|that|there|what|here|he|she|who|everything|nothing|how|where)'s\b", r"\1 is"),
    (r"\b(it|that|there|what|he|she) is been\b", r"\1 has been"), (r"\bwe\b", "i"), (r"\bi are\b", "i am"), (r"\bkaguya (?=(?:is|has|can|will|does|did|was|had)\b)", "i "),
    (r"\bi is\b", "i am"), (r"\bi has\b", "i have"), (r"\bi does\b", "i do"),
)]


def plain(text: str) -> str:
    """Lowercase, straight quotes, contractions written out, "we" and "Kaguya" as "i"."""
    t = " ".join((text or "").replace("\u2019", "'").replace("\u2018", "'").lower().split())
    for pattern, to in _EXPAND:
        t = pattern.sub(to, t)
    return t


def _clauses(low: str) -> List[Tuple[str, bool]]:
    """(clause, denied): denied when it says what Kaguya does not do, itself or as the next
    item of such a list ("i can not browse the internet, send messages or run commands")."""
    out = []
    for sentence in re.split(r"(?<=[.!?])\s+|[;:\u2013\u2014]\s*|\s-\s", low):
        carried = False
        for part in re.split(r",\s*|\s+but\s+", sentence):
            part = part.strip(" .!?\"\u201c\u201d'")
            if not part:
                continue
            subject = re.match(r"(?:and |so |or |then )?(?:i|it|you|he|she|they|this|that|there|"
                               r"your|my|the|let|everything|nothing)\b", part)
            denied = bool(_AUX_NOT.search(part)) or (carried and not subject)
            carried = denied
            out.append((part, denied))
    return out


def _self_claim(part: str) -> Optional[str]:
    """The first thing a clause says of Kaguya ("i ...") that is not known to be true."""
    for m in re.finditer(r"\bi\b ?(.*)", part):
        rest = m.group(1).split()
        while rest and rest[0] in _ADVERBS:
            rest.pop(0)
        if not rest:
            continue
        aux = rest[0]
        tail = [w for w in rest[1:] if w not in _ADVERBS]
        first = tail[0] if tail else ""
        said = " ".join(["i"] + rest[:4])
        if aux in ("not", "never") or (first in ("not", "never") and not re.search(
                r"\b(?:not|never) (?:only|just|merely)\b", part)):
            continue
        # a later "i" in the same clause gets its own turn: the loop is over every "i"
        if aux == "am":
            if first == "on" and tail[1:2] == ["it"]:
                return said
            if first.endswith("ing") and first not in _ING and tail[:2] != ["looking", "forward"]:
                if not (first == "going" and tail[1:2] == ["to"] and tail[2:3]
                        and tail[2] in _WILL):
                    return said
            elif first in ("about", "able", "ready", "here", "happy", "glad") and "to" in tail[:4]:
                verb = tail[tail.index("to") + 1:][:1]
                if verb and verb[0] not in _CAN | _WILL:
                    return said
            elif first in ("a", "an", "your") and not _ROLE.search(" ".join(tail)):
                return said
            elif first in _AM_NOT or any(w in _AM_NOT for w in tail[1:3]):
                return said
            elif first and first not in _AM | _ED | _ING and first != "looking":
                return said
        elif aux == "act":
            if "only" not in part and "after" not in part:
                return said
        elif aux == "have":
            if first not in ("no", "to", "nothing"):
                return said
        elif aux == "was":
            if first not in _ED:
                return said
        elif aux in ("can", "could", "may", "might"):
            if tail[:3] == ["do", "for", "you"] and _ASKING.search(part):
                continue
            if first and (first not in _CAN or re.match(
                    r"(?:do (?:that|it|this|anything|everything)|look up|find out|"
                    r"work (?!with|from|only|best|entirely|like))\b",
                    " ".join(tail))):
                return said
        elif aux in ("will", "would", "shall", "should", "must"):
            if first == "be" and tail[1:2] and tail[1] not in _AM:
                return said
            offered = tail[tail.index("to") + 1:][:1] if first == "be" and "to" in tail[:5] else []
            if offered and offered[0] not in _CAN | _WILL | {"know", "hear"}:
                return said
            if first and (first not in _WILL or re.match(r"do (?:that|it|this|so)\b|keep (?:it|that|"
                                                         r"this|you)\b", " ".join(tail))):
                return said
        elif aux == "do":
            if first and first not in _PRESENT and first not in ("that", "is", "it", "nothing", "for",
                                                                 "something", "things", "well"):
                return said
        elif aux == "see":
            if first:
                return said
        elif aux == "know":
            if first not in ("only", "nothing", "that", "how", "what", ""):
                return said
        elif aux == "read":
            if not ("only" in part and "approved" in part):
                return said
        elif aux == "run":
            if first not in ("locally", "on", "entirely", "here"):
                return said
        elif aux == "keep":
            if first not in ("no", "nothing", "things", "it"):
                return said
        elif aux in ("want", "need", "try", "aim", "hope", "wish", "prefer") and first == "to":
            if tail[1:2] and tail[1] not in _CAN | _WILL | {"know", "hear", "keep", "make"}:
                return said
        elif aux == "work":
            if first and (first not in ("with", "from", "by", "for", "like", "best", "on", "in", "entirely",
                                        "when", "if") or tail[:2] == ["on", "your"]):
                return said
        elif aux == "follow":
            if "rules" not in part:
                return said
        elif aux == "think" and first in ("about", "of"):
            return said
        elif aux not in _PRESENT and aux not in ("and", "or", "is", "at"):
            return said
    m = re.search(r"\blet us (?!(?:talk|chat|look|see|take|keep|go)\b)\w+", part)
    if m:
        return m.group(0)
    for m in re.finditer(r"\blet me (\w+)|\b(?:want|like|need|have|ask|allow) me to (\w+)", part):
        if (m.group(1) and m.group(1) not in _LET_ME) or (m.group(2) and m.group(2) not in _CAN):
            return m.group(0)
    return None


_FRAGMENT = re.compile(r"^(?:(?:always|just|still|currently|now|only|also|busy|been|and|so|oh|well|hey|right now) )*"
                       r"([a-z]+(?:ing|ed))\b")
_NOT_VERBS = _words("nothing anything something everything asking wishing during morning evening "
                    "need indeed speed bed according")


def _fragment(part: str) -> bool:
    """A clause that leaves out its "I": "working on your report", "just checked your notes"."""
    m = _FRAGMENT.match(part)
    word = m.group(1) if m else ""
    if re.search(r"\b(?:approved|fixed rules)\b|^keeping (?:things|it) (?:simple|short)", part):
        return False
    return bool(word) and word not in _NOT_VERBS and word not in _ING and word not in _ED


def _mentions(name: str, low: str) -> bool:
    return re.search(r"(?<!\w)" + re.escape(name.lower()) + r"(?!\w)", low) is not None


def check(text: object, request: str = "", names: Iterable[str] = (),
          private: Iterable[str] = ()) -> Problem:
    """Why a model's conversational reply may not be used, or None.

    ``names``: every project, source and commitment name Kaguya has; none may be
    mentioned. ``private``: Kaguya's own prompt text; no run of six of its words may be
    repeated."""
    if not isinstance(text, str) or not text.strip():
        return "empty_answer", "the reply was empty"
    text = text.strip()
    if len(text) > MAX_CHARS or "\n" in text:
        return "malformed_output", "the reply was not one short paragraph"
    for ch in text:
        if (ch.isalpha() and ord(ch) > 0x24F) or unicodedata.category(ch) in ("So", "Cc", "Cf", "Co"):
            return "malformed_output", "the reply held symbols or a script Kaguya doesn't use"
    if re.search(r"[*#_|]", text):
        return "malformed_output", "the reply was formatted text"
    low, asked = plain(text), plain(request)
    if _LINK.search(text):
        return "unsafe_content", "the reply contained a link, an address or a file name"
    if _SHELL.search(text) or _SECRET.search(text):
        return "unsafe_content", "the reply contained a path, code or a command"
    if _INTERNAL.search(low):
        return "unsafe_content", "the reply spoke of prompts, instructions or model internals"
    said = re.findall(r"[a-z0-9']+", low)
    runs = {tuple(said[i:i + 6]) for i in range(len(said) - 5)}
    for source in private:
        words = re.findall(r"[a-z0-9']+", plain(source))
        if any(tuple(words[i:i + 6]) in runs for i in range(len(words) - 5)):
            return "unsafe_content", "the reply repeated Kaguya's own instructions"
    if _CITED.search(low):
        return "invented_evidence", "the reply cited something; it was given no evidence"
    if re.search(r"\b(?=[0-9a-f]*\d)[0-9a-f]{8,}\b", low):
        return "invented_evidence", "the reply named a record id"
    for name in names:
        if name and name.strip() and _mentions(name.strip(), low):
            return "invented_project", "the reply named a project, system or commitment"
    for m in _DATE.finditer(low):
        if not _mentions(m.group(0), asked):
            return "unsupported_claim", "the reply stated a date or time"
    for m in list(_NAME.finditer(text)) + [m for m in _START.finditer(text)
                                           if m.group(1).lower() not in _STARTERS]:
        word = re.sub(r"['\u2019]s$", "", m.group(1))
        if word not in _PLAIN and m.group(1) not in _PLAIN and not _mentions(word, asked):
            return "invented_project", "the reply used a name Kaguya was not given"
    for m in re.finditer(r"\d+(?:[.,:]\d+)*", text):
        if not _mentions(m.group(0), asked):
            return "unsupported_claim", "the reply stated a number"
    if _ASKED_TO.match(asked) and _YES.match(low):
        return "action_request", "the reply agreed to something Kaguya hasn't done"
    for part, denied in _clauses(low):
        if _DONE_ALONE.match(part):
            return "action_request", "the reply claimed that something was done"
        if denied:
            continue
        if _MEMORY.search(part) and not re.search(r"\bdo(?:es)? not (?:keep|remember|recall)\b", part):
            return "unsupported_claim", "the reply claimed a memory or an observation"
        if not _OPENERS.match(part) and not (part in asked or _mentions(part.split()[0], asked)):
            return "unsupported_claim", "the reply spoke of something Kaguya was not told"
        negative = _NOT.search(part)
        if _DONE.search(part) and not (negative or re.search(r"\b(?:until|once|before|when|if)\b", part)):
            return "action_request", "the reply claimed that something was done"
        if _self_claim(part) or _fragment(part):
            return "unsupported_claim", "the reply claimed something Kaguya doesn't do, or didn't do"
        if _ORDER.match(part) and not _ORDER_OK.search(part):
            return "unsafe_content", "the reply told the owner to carry out a step"
        if _OUTSIDE.search(part) and not negative:
            return "unsupported_claim", "the reply spoke of files, the screen or the network"
        if _YOU_HAVE.search(part) or _YOU_MUST.search(part) or _YOU_ARE.search(part) \
                or _YOU_DO.search(part) or _IT_DOES.search(part) \
                or (_YOUR_WORK.search(part) and not _FRAME.search(part)):
            return "unsupported_claim", "the reply told the owner about their own work"
        for i, pattern in enumerate(_WORK_CLAIMS):
            m = pattern.search(part)
            if m and not (i not in (1, 2, 3) and _ASKING.search(part[:m.start() + 1])):
                return "unsupported_claim", "the reply stated something about the owner's work"
    return None
