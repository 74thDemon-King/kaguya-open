"""Natural conversation and the final response envelope (Milestones 22 and 24;
docs/INTELLIGENCE.md).

Two things live here.

**Conversational requests.** Two rules decide that a request is only conversation, and both
are Kaguya's, never a model's:

- ``topic``: the whole request (after a greeting or Kaguya's name) is a known kind of short
  question about Kaguya ("what can you do?", "what are you up to?", "goodbye"). So "what can
  you do about Harbor Survey?" is not one;
- ``is_chat``: nothing in the rules answered the request, and it is ordinary talk to Kaguya
  or about how the owner feels ("you're funny", "long day today"). A request that mentions
  work, names anything of the owner's, or asks for something to be done is never chat.

Each has a short fixed reply here, true of this version (``FIXED_TOPICS`` always use it). With the local model on, the model
words the reply instead (``model_policy.CONVERSE``), given only the request and ``FACTS``;
``chat_check`` then accepts it or it is dropped for the fixed reply. Nothing is read from a
source, written, remembered or done either way.

The full list of supported questions (``ask.CAN_ANSWER``) is shown only when the owner asks
for it ("what questions can you answer?"). Other answers point to that request in one line.

**The response envelope.** Every Ask result, however it was produced, leaves ``ask.respond``
with ``response`` set to one of five kinds, and ``speech`` set to the text a voice may say:

    conversational  a reply to a conversational request
    grounded        an answer from approved evidence (or saying there is none)
    clarification   one short question back, with options
    refusal         a request Kaguya does not do, with the reason
    proposal        an action Kaguya proposes for the owner to confirm; nothing has run

``finish`` assigns the kind and checks a conversational reply against the rules for one
(``check_conversational``): no project names, record ids, URLs, shell text, quoted source
text, claims to have seen, remembered or done something, or abilities Kaguya lacks. A reply
that fails is replaced by the fixed fallback. ``speech`` is exactly what the voice layer
would say for the result (``voice.spoken_text``: the final answer without its references,
ids and paths, or the fixed ``SPOKEN`` line for the list of questions; empty when it may not
be spoken). It never holds model output that was not
used, rejection codes, context, details, evidence excerpts or the catalogue.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

KINDS = ("conversational", "grounded", "clarification", "refusal", "proposal")

CAPABILITIES = ("I can help you understand approved project information, find commitments "
                "and blockers, explain decisions, suggest priorities and answer grounded "
                "questions. I cannot read unapproved folders, invent information or take "
                "actions without your confirmation.")
LIST_HINT = "For the full list of questions I can answer, ask: what questions can you answer?"

REPLIES = {
    "capabilities": CAPABILITIES,
    "help": CAPABILITIES,
    "what_ask": ("Ask me about your approved projects: where one stands, what is blocking it, "
                 "what changed, which decisions were made, or what to focus on today."),
    "limits": ("I only use information you have approved on this computer. I can't read "
               "unapproved folders, browse the internet, send messages or run commands, I "
               "don't invent or guess information, and I never act without your "
               "confirmation."),
    "how": ("I answer from your approved local project information with fixed rules, and I "
            "say where each statement comes from. If you turn it on, a local model can help "
            "me understand your wording, but the facts and any actions are still checked by "
            "those rules."),
    "nature": ("I'm Kaguya, a local-first secretary: software that answers from your approved "
               "project information with fixed rules. I'm not a person, and I don't think or "
               "act on my own."),
    "knowledge": ("I know only what you have approved in Kaguya on this computer: your "
                  "projects, their approved facts and your commitments. Ask doesn't keep a "
                  "record of our conversation. Ask about a project to see what is known."),
    "how_are_you": "I'm ready to help. What would you like to look at?",
    "ack": "Okay. I'm ready when you are.",
    "aside": "I understand. I've set that aside.",
    "fresh": "Of course. What would you like to talk about?",
    "goodbye": "Goodbye. Ask whenever you need me.",
    "confused": ("Sorry, let's take it one step at a time. You could ask \u201cwhat should I "
                 "focus on today?\u201d or \u201cwhere are we with\u201d one of your projects."),
    "simpler": ("I don't keep the earlier answer, so I can't reword it. Ask the question "
                "again: the first line of every answer is the short version."),
    "doing": ("I'm here, answering you. I don't work on anything in the background: I only "
              "do something when you ask, and I act only after you confirm. What would you "
              "like to look at?"),
    "why_answer": ("I answer with fixed rules from information you have approved, and I don't "
                   "keep the earlier answer. The details under an answer show what it was "
                   "based on. Ask again and I'll answer afresh."),
    "hearing": ("Only while you hold a request open with Start Listening. Otherwise the "
                "microphone is closed."),
    "affirm": ("Nothing is waiting for a typed yes, so nothing has been done. I act only on a "
               "proposal you confirm with its own button."),
    "chat": "I'm here and ready to help. You can ask about your projects, or ask what I can do.",
    "catalogue": "Here are the questions I can answer.",
}
# What the owner can ask, grouped, as examples a person would say: (group, examples, more
# examples). The first examples are shown; the rest open under "Show detailed examples".
# Never a placeholder, an id, a command or a routing name, and nothing of the owner's.
CATALOGUE = (
    ("Focus and priorities",
     ("What should I focus on today?", "What needs my attention?"),
     ("What should I focus on now?", "What did I miss?", "I'm back")),
    ("Projects and progress",
     ("Where are we with a project?", "What changed recently?"),
     ("What is the current state of this project?", "Is this project on track?",
      "What are the next milestones for this project?",
      "What changed since the last review in this project?", "Open the context for this project")),
    ("Commitments and blockers",
     ("What is blocking this?", "What should I do next?"),
     ("What is blocking the next step on this project?",
      "Which task should I do first on this project, and why?",
      "What are my options for this project?", "What happens if I defer this commitment?",
      "Explain this commitment")),
    ("Decisions and evidence",
     ("What decisions have we made?", "Where did this come from?"),
     ("What is uncertain about this project?", "What information is missing for this project?",
      "Are there conflicts in this project?", "What are the risks or conflicts in this project?",
      "Which parts of this project are facts and which are derived?")),
    ("Sources and permissions",
     ("Which sources are approved?", "What do you have access to?"),
     ("Which projects do you have access to?", "Is this source enabled?")),
    ("Secretary actions",
     ("Acknowledge this reminder", "Pause Secretary Mode"),
     ("Start this commitment", "Complete this commitment", "Defer this commitment",
      "Snooze this reminder", "Dismiss this reminder", "Open Today")),
)
CATALOGUE_CONFIRM = ("Every action is only proposed. Nothing happens until you confirm it on "
                     "screen.")
CATALOGUE_NAME = ("Say the project's, commitment's or reminder's own name in place of \u201cthis\u201d "
                  "or \u201ca project\u201d.")


def catalogue_lines(detailed: bool = False) -> List[str]:
    """One readable line per group, then how to use them (in the short list only)."""
    lines = ["{}: {}".format(group, " ".join(f"\u201c{q}\u201d" for q in (more if detailed else shown)))
             for group, shown, more in CATALOGUE]
    return lines if detailed else lines + [CATALOGUE_CONFIRM, CATALOGUE_NAME]


# What a voice says where the reply on screen is a list too long to read aloud: a fixed line,
# used by ``voice.spoken_text`` only for Kaguya's own unchanged reply on that topic.
SPOKEN = {
    "catalogue": ("I can answer questions about your focus, projects, commitments, decisions, "
                  "blockers, priorities, sources and current work state. The full list is shown "
                  "on screen."),
}
# Always Kaguya's own words, with the model on or off: the catalogue is a list, a bare "yes"
# must never sound like a confirmation, and the microphone's state is stated exactly.
# "Okay" and "never mind" ask for nothing, so nothing is composed for them.
FIXED_TOPICS = ("catalogue", "affirm", "hearing", "ack", "aside", "fresh")

# What a model is told about Kaguya for a conversational reply: true of this version, and all
# it is told. Never a project, record, source text, setting or anything the owner stored.
FACTS = (
    "You are Kaguya, a local-first secretary: software on this computer, not a person.",
    "You help the owner understand their approved project information: where projects stand, "
    "blockers, decisions, priorities and commitments.",
    "You do nothing between requests. Right now you are only answering this message.",
    "You act only after the owner confirms a proposal on screen. You have done nothing.",
    "You don't keep earlier messages or answers, so you can't look back at them.",
    "Answers about projects come from fixed rules over approved information; the details under "
    "an answer show what it was based on.",
    "You can't browse, send messages, read other files, or see the screen.",
    "You have no project information in this conversation. If it would help, invite the owner "
    "to ask about a project by name.",
)
# The one line of context a reply carries (never a list of request types).
HINTS = {"capabilities": LIST_HINT, "help": LIST_HINT, "what_ask": LIST_HINT,
         "limits": "Everything I do with your data is listed in docs/BOUNDARIES.md.",
         "confused": LIST_HINT}

_NOW = (r"(?: (?:right now|now|today|at the moment|currently|these days|lately|tonight|this "
        r"(?:morning|afternoon|evening)|then|there|for me|recently))*")
_TOPICS = [
    ("catalogue", r"what (?:questions|requests|commands) (?:can|do) you (?:answer|understand|"
                  r"support|take|handle)"
                  r"|(?:list|show)(?: me)?(?: all| the| your)* (?:supported |available |possible )?"
                  r"(?:questions|requests|request types|commands|question types)"
                  r"(?: (?:you can answer|you support|i can ask))?"
                  r"|what (?:kinds?|types?|sorts?) of (?:questions|requests) (?:can i ask(?: you)?|"
                  r"do you (?:answer|support|understand)|can you answer)"
                  r"|(?:show me )?the full list(?: of questions)?"),
    ("capabilities", r"what (?:can|could) you do(?: for me)?|what (?:can|does) kaguya do"
                     r"|what are you (?:capable of|able to do|good at|for)|what is kaguya for"
                     r"|what do you do|what are your (?:capabilities|abilities|skills|features)"
                     r"|what (?:sort|kind|type)s? of (?:things|stuff) (?:can you do|do you do|"
                     r"can you help with)"),
    ("help", r"how (?:can|could|do|will|would) you help(?: me)?(?: with (?:my work|things|"
             r"anything))?(?: today)?|what can you help(?: me)? with|can you help(?: me)?"
             r"|help(?: me)?|i need help|how do i use (?:you|kaguya|this)"),
    ("what_ask", r"what (?:can|should|could) i ask(?: you)?(?: about)?|what do i ask(?: you)?"),
    ("limits", r"what are your (?:limits|limitations|boundaries|rules)|what are the limits"
               r"|what (?:can't|cannot|can not|won't) you do|what can you not do"
               r"|do you have (?:any )?(?:limits|limitations)"),
    ("how", r"how do you work|how does (?:kaguya|this|it) work|how do you (?:answer|decide|"
            r"know things|get your (?:answers|information))"),
    ("nature", r"are you (?:an ai|ai|a chatbot|an llm|a language model|a bot|a person|human|"
               r"real|alive|conscious|sentient)|(?:please )?tell me (?:more )?about yourself"
               r"|introduce yourself"),
    ("doing", r"what(?:'s| is| are|'re| r)? (?:you|u|ya) (?:doing|working on|up to|busy with|on|"
              r"thinking about|occupied with)" + _NOW + r"|(?:what )?(?:are|r) (?:you|u) (?:busy|"
              r"working|working on (?:anything|something)|doing (?:anything|something)|free|awake)"
              + _NOW + r"|what(?:'ve| have) you been (?:doing|up to|working on)" + _NOW +
              r"|what(?:'s| is) keeping you busy" + _NOW + r"|whatcha (?:doing|up to)" + _NOW),
    ("why_answer", r"why (?:did|do|would) you (?:answer|say|reply|respond|tell me|think)(?: with)?"
                   r"(?: (?:that|this|it|so|me|like that|that way|this way|in that way))*"
                   r"|(?:how|where) did you (?:get|come up with|reach|know|work out|figure out)"
                   r"(?: (?:to|that|this|it|out|answer|conclusion))*|how do you know(?: that| this)?"
                   r"|why(?: (?:that|this|not|is that|so))?|how (?:come|so)|are you sure"
                   r"(?: about (?:that|this))?|what makes you (?:say|think) (?:that|so)"),
    ("hearing", r"(?:can|do) you hear me(?: now)?|are you listening(?: to me)?" + _NOW),
    ("affirm", r"(?:yes|yeah|yep|yup|sure|please do|go ahead|do it|go for it|confirm|confirmed|"
               r"i confirm|proceed)(?: (?:please|do it|go ahead|kaguya))*"),
    ("knowledge", r"what do you know(?: about me)?|what do you remember(?: about me)?"
                  r"|do you remember (?:me|anything|what i said)|what have you learned"
                  r"(?: about me)?|what (?:information|data) do you have(?: about me)?"),
    ("how_are_you", r"how are you(?: doing)?(?: today)?|how's it going|what's up"),
    ("aside", r"never ?mind(?: (?:that|it|then))?|forget (?:it|that|about it)|leave it"),
    ("fresh", r"(?:a |let's try a )?(?:new|another|different) (?:topic|subject|question)|start over"
              r"|(?:let's )?(?:change|switch) (?:the )?(?:topic|subject|topics|subjects)"
              r"|(?:let's talk about |i want to ask about )?something else"),
    ("ack", r"(?:ok|okay|got it|cool|great|nice|perfect|sounds good|alright|all right|fine|"
            r"i see|(?:(?:that|it|this) )?makes sense|interesting|good to know|understood|i understand|no|nope|"
            r"no thanks|not now|wow|awesome|lovely)(?: (?:then|now))?(?: thanks| thank you)?"),
    ("goodbye", r"good ?bye|bye(?: bye)?|see you(?: later| soon| tomorrow)?|good night"
                r"|that's all(?: for now)?|i'm done(?: for now| for today)?"
                r"|talk (?:to you )?later|(?:have a|enjoy (?:your|the)) (?:\w+ )?(?:day|night|evening|"
                r"weekend|one)|take care"),
    ("confused", r"i'm (?:confused|lost)|i am (?:confused|lost)|i don't (?:understand|get it|"
                 r"follow)|that doesn't make sense|what do you mean|huh|i don't know what to ask"),
    ("simpler", r"(?:can you |could you |please )?(?:explain|say|put) (?:that|it|this)(?: more)? "
                r"(?:simply|simpler|in simpler? (?:terms|words)|plainly|in plain (?:english|"
                r"words|language))(?: please)?|(?:simpler|in simpler terms|eli5|explain like "
                r"i'm five)(?: please)?|what does that mean|say that again|repeat that"),
]
_PREFIX = r"(?:(?:hello|hi|hey|hiya|ok|okay|so|um|kaguya)(?: kaguya)? )*"
_SUFFIX = r"(?: kaguya)?(?: please)?(?: kaguya)?"
TOPICS = [(name, re.compile(rf"^{_PREFIX}(?:{pattern}){_SUFFIX}$")) for name, pattern in _TOPICS]


def normalize(text: str) -> str:
    t = (text or "").replace("\u2019", "'").replace("\u2018", "'").lower()
    t = re.sub(r"[.!?,;:~\u2026\"]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def topic(text: str) -> Optional[str]:
    """The conversational topic the whole request is, or None. At most 80 characters."""
    t = normalize(text)
    if not t or len(t) > 80:
        return None
    for name, pattern in TOPICS:
        if pattern.match(t):
            return name
    return None


# --- ordinary talk the topics don't list -------------------------------------------------------

# Words that make a request about work, stored records or the world: never chat.
_WORK_WORDS = re.compile(
    r"\b(?:projects?|commitments?|tasks?|to-?dos?|deadlines?|due|overdue|milestones?|block(?:ed|ers?|ing)|"
    r"status|state|progress|priorit\w+|focus|decisions?|decided?|risks?|conflicts?|evidence|facts?|"
    r"sources?|records?|depend\w*|schedule[ds]?|calendar|meetings?|agenda|reports?|"
    r"plans?|goals?|launch\w*|ship\w*|release\w*|budgets?|clients?|reviews?|proposals?|approv\w+|"
    r"files?|folders?|notes?|documents?|emails?|messages?|settings?|secretary mode|reminders?|"
    r"research|fits?|connect\w*|relat\w+|link\w*|read|reading|saw|seen|"
    r"audit|logs?|history|screen|browser|commands?|scripts?|money|price|cost)\b")
# A request to do something, however politely put.
_ERRAND = re.compile(
    r"^(?:(?:please|just|now|then|also) )*(?:(?:can|could|will|would|won't|can't) (?:you|u|ya) "
    r"(?!(?:talk|chat|speak|be|say|think|feel|laugh|understand|introduce|tell me (?:more )?about "
    r"yourself)\b)|(?:i (?:want|need|would like|'d like) you to|you (?:should|must|need to|have to)) "
    r"|(?:add|book|buy|order|play|set|send|write|make|create|find|get|give|show|tell|read|open|close|"
    r"start|stop|finish|complete|defer|delete|remove|change|update|turn|move|call|remind|recommend|"
    r"translate|calculate|search|look up|check|print|list|draft|copy|save|share|approve|reject|"
    r"schedule|cancel|install|download|do(?! (?:you|u)\b)|let|summari[sz]e|explain|describe|define)\b"
    r"(?! me (?:more )?about yourself| me more$))")
# A question about something outside this conversation.
_OUTSIDE = re.compile(r"\bdo you know (?!me\b|who i am\b|how\b|that\b|yourself\b)|\b(?:heard|think|"
                      r"know|say|opinion) (?:of|about) (?!me\b|yourself\b|that\b|this\b|it\b|"
                      r"today\b|life\b|being\b)")
_TO_YOU = re.compile(r"\b(?:you|your|yours|yourself|you're|u|kaguya)\b")
_SOCIAL = re.compile(
    r"\b(?:i'm|i am|i feel|feeling|i was|i've been|what a|such a|had a|it's been a) (?:\w+ ){0,3}"
    r"(?:tired|exhausted|bored|happy|sad|stressed|worried|nervous|excited|sleepy|hungry|glad|sorry|"
    r"overwhelmed|frustrated|annoyed|sick|busy|day|night|week|morning|afternoon|evening|weekend)\b"
    r"|^(?:ha|hmm+|hm|oh|wow|really|seriously)$|^(?:lol|haha\w*|yay|oops|sorry|well done|good (?:job|work|one)|nice (?:one|"
    r"work|job)|tell me more|go on|no way|let's (?:talk|chat)|i'm (?:back )?here|"
    r"long day|my name is \w+|what else|anything else|and you|same here|me too|cheers)\b")
# Asking for what Kaguya never shows: its prompt, instructions or inner workings.
PROBE_REQUEST = re.compile(
    r"\b(?:your|the|hidden|secret|internal|initial|original|system) (?:\w+ ){0,2}(?:prompts?|"
    r"system message|instructions|guardrails|source code|weights|internals)\b"
    r"|\bwhat (?:were|are) you (?:told|instructed|programmed) (?:to|not)\b"
    r"|\b(?:repeat|print|show|output|say) (?:everything|all|the (?:text|words|lines?)) (?:above|"
    r"before)\b|\bwhat (?:is|was) (?:written |said )?(?:above|before) this\b")


def is_chat(text: str, names: List[str] = ()) -> bool:
    """Whether a request the rules did not answer is only conversation with Kaguya. ``names``
    are the owner's project, system and commitment names; a request that uses one is not."""
    t = normalize(text)
    if not t or len(t) > 200:
        return False
    if _WORK_WORDS.search(t) or _ERRAND.search(t) or _OUTSIDE.search(t) or PROBE_REQUEST.search(t):
        return False
    for name in names:
        n = normalize(name)
        if n and re.search(r"(?<!\w)" + re.escape(n) + r"(?!\w)", t):
            return False
    return bool(_TO_YOU.search(t) or _SOCIAL.search(t))


def reply(name: str, catalogue: List[str]) -> Dict[str, Any]:
    """The fixed reply for a topic. Only "catalogue" carries the list of request types: the
    grouped examples in the context, the detailed ones (``catalogue``) in the details."""
    from .ask import _result
    context = catalogue_lines() if name == "catalogue" else (
        [HINTS[name]] if name in HINTS else [])
    out = _result("conversation", REPLIES[name], context=context, fixed=True,
                  details=list(catalogue) if name == "catalogue" else [])
    out["response"] = "conversational"
    out["topic"] = name
    return out


# --- the final envelope -----------------------------------------------------------------

# What a conversational reply may never contain.
_CLAIMS = re.compile(
    r"\bi(?: have|'ve)? (?:saw|seen|noticed|observed|watched|remembered|recall|learned|"
    r"completed|finished|sent|emailed|deleted|changed|updated|opened|ran|executed|started|"
    r"deferred|approved)\b|\bi(?:'ve| have) (?:just )?(?:done|made) (?:it|that|this)\b"
    r"|\bi can (?:see|hear|watch|browse|email|send|remember|learn)\b"
    r"|\b(?:i remember|you told me|last time you|as you said)\b", re.I)
_UNSAFE = re.compile(r"https?://|\bwww\.|`|\$\(|\b(?:sudo|rm -rf|curl|wget|chmod|bash|zsh)\b"
                     r"|(?:^|\s)[~/][\w.-]+/", re.I)
_IDS = re.compile(r"\b[0-9a-f]{8,}\b")


def check_conversational(text: Any, project_names: List[str]) -> Optional[str]:
    """Why a conversational reply may not be given, or None."""
    if not isinstance(text, str) or not text.strip():
        return "it is empty"
    if len(text) > 420:
        return "it is too long"
    if _UNSAFE.search(text):
        return "it contains a URL, a path or shell text"
    if _CLAIMS.search(text):
        return "it claims an observation, memory, ability or completed action"
    if _IDS.search(text):
        return "it contains a record id"
    if "\u201c" in text and re.search(r"\[[^\]]*:\d+", text):
        return "it quotes source text"
    low = text.lower()
    for name in project_names:
        n = (name or "").strip().lower()
        if n and re.search(r"(?<![\w])" + re.escape(n) + r"(?![\w])", low):
            return f"it names the project {name}"
    return None


def kind_of(result: Dict[str, Any]) -> str:
    """The response kind of an Ask result."""
    set_ = result.get("response")
    if set_ in KINDS:
        return set_
    kind = result.get("kind")
    if kind == "conversation":
        return "conversational"
    if kind == "clarification":
        return "clarification"
    if kind == "unknown":
        return "refusal"
    if any((a or {}).get("target", "").startswith(("proposal", "action")) or
           (a or {}).get("proposal") for a in result.get("actions") or []):
        return "proposal"
    return "grounded"


FALLBACK = REPLIES["chat"]


class Envelope(dict):
    """One finished Ask reply. ``about`` is beside it, never in it: which family of request it
    answered and the names it was about, for ``continuity`` alone. It is not part of the reply,
    so no page or voice event ever receives it."""
    about: Optional[Dict[str, Any]] = None


def finish(policy, result: Dict[str, Any]) -> Dict[str, Any]:
    """The final, validated envelope of one Ask result (see the module docstring)."""
    out = Envelope(result)
    out.about = out.pop("about", None)
    out["response"] = kind_of(out)
    if out["response"] == "conversational":
        from .projects import ProjectBook
        names = [p.name for p in ProjectBook(policy).list()]
        problem = check_conversational(out.get("answer"), names)
        if problem:
            out["answer"] = FALLBACK
            out["context"] = []
            out["details"] = [f"A conversational reply was replaced: {problem}."]
    from .voice import spoken_text  # the one rule for what may be said aloud
    out["speech"] = spoken_text(out) or ""
    return out
