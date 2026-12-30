"""Text requests answered in layers. The entry point a future voice layer would call.

Optional model assistance (docs/MODEL.md) wraps this module: ``respond`` returns the
deterministic answer unless the owner turned assistance on and a local provider is
available; ``respond_deterministic`` is the deterministic layer alone.

``respond(policy, text, context_id=None)`` returns::

    {"kind": "answer" | "clarification" | "unknown" | "conversation" (a greeting or thanks),
     "answer": "one or two sentences",        # 1. concise answer
     "context": [...],                       # 2. useful context
     "details": [...],                       # 3. details on request
     "actions": [{"label", "target"}],      # 4. available actions
     "question": "...", "options": [...],   # only for a clarification
     "evidence": [{kind, id, path, line, approval, notes}],  # what the answer used
     "assistance": {"mode": "deterministic" | "model_interpreted" | "model_phrased" |
                    "model_conversation",
                    "provider", "fallback": reason or None, "stored": False, ...}}

Requests are matched by fixed, documented patterns. Nothing is guessed: when
a request could mean more than one project or commitment, Kaguya asks one
short question; when it matches no known request, it says what it can answer.

Grounding (docs/FACTS.md): answers use only approved project facts, approved
commitments and stored project and source metadata. Every statement taken
from a fact or a commitment carries a compact reference,
``[path:line · approved YYYY-MM-DD · fact 1a2b3c4d]``. Pending proposals are
counted, never used. When there is no evidence, the answer says so. Raw
source excerpts appear only in ``details``, which the interface shows on
request. Everything here reads stored data only and changes nothing.
"""

from __future__ import annotations

import os
import re
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

from . import access, conversation, views
from .commitments import CommitmentBook
from .facts import approved_versions, evidence as make_evidence, ref
from .context import RECENT_DAYS, build_context, day_of
from .models import (Commitment, CommitmentState as S, FactCategory as C, FactState, ItemKind,
                     ProjectFact)
from .planning import derive_plan, if_deferred
from .proposals import derive_proposals
from .standing import active_commitments
from .state import UNKNOWN, derive_state
from .permissions import SourcePolicy
from .projects import ProjectBook, projects_named

# The detailed list of supported questions, in the owner's words, one line per group
# (conversation.CATALOGUE). For the screen only; never the wording the rules parse.
CAN_ANSWER = conversation.catalogue_lines(detailed=True)

# The supported request types, with the canonical text the rules answer and the slots each
# needs. The optional model layer (model_policy.INTENTS) may choose only from this table. A
# slot holds an exact name or id only.
REQUEST_TYPES: Dict[str, Tuple[str, Tuple[str, ...]]] = {
    "focus_today": ("what should I focus on today?", ()),
    "attention": ("what needs my attention?", ()),
    "missed": ("what did I miss?", ()),
    "status": ("where are we with {project}?", ("project",)),
    "state": ("what is the current state of {project}?", ("project",)),
    "changes": ("what changed recently in {project}?", ("project",)),
    "since_review": ("what changed since the last review in {project}?", ("project",)),
    "next": ("what should I do next on {project}?", ("project",)),
    "blockers": ("what is blocking {project}?", ("project",)),
    "decisions": ("what decisions have we made about {project}?", ("project",)),
    "milestones": ("what are the next milestones for {project}?", ("project",)),
    "uncertain": ("what is uncertain about {project}?", ("project",)),
    "conflicts": ("are there conflicts in {project}?", ("project",)),
    "risks": ("what are the risks or conflicts in {project}?", ("project",)),
    "options": ("what are my options for {project}?", ("project",)),
    "blocking_next": ("what is blocking the next step on {project}?", ("project",)),
    "missing": ("what information is missing for {project}?", ("project",)),
    "first": ("which task should I do first on {project}, and why?", ("project",)),
    "basis": ("which parts of {project} are facts and which are derived?", ("project",)),
    "explain": ("explain {commitment}", ("commitment",)),
    "start": ("start {commitment}", ("commitment",)),
    "complete": ("complete {commitment}", ("commitment",)),
    "defer": ("defer {commitment}", ("commitment",)),
    # Conversation about Kaguya itself (kaguya/conversation.py): answered in fixed words.
    # The model may choose one only for a request that names no project. The full list of
    # questions is not among them: it is shown only when the owner asks for it in words.
    "greeting": ("hello", ()),
    "identity": ("what is your name?", ()),
    "capabilities": ("what can you do?", ()),
    "limits": ("what are your limits?", ()),
    "how_it_works": ("how do you work?", ()),
    "thanks": ("thank you", ()),
    "goodbye": ("goodbye", ()),
}
CONVERSATION_INTENTS = ("greeting", "identity", "capabilities", "limits", "how_it_works",
                        "thanks", "goodbye")

# "lately", "right now" and similar end words are not part of a project's name.
_LATELY = (r"(?:,?\s+(?:lately|recently|these days|so far|at the moment|right now|this week|"
           r"at this point))?")
_TAIL = r"\s+(.+?)(?:\s+going)?" + _LATELY + r"[?.!]*$"
PROVENANCE = re.compile(
    r"(?:where (?:did|does|do) (.+?) come from|what is the source (?:of|for) (.+?)"
    r"|(?:show (?:me )?)?(?:the )?provenance (?:of|for) (.+?))[?.!]*$")
# Category questions, checked in this order. Each names its project at the end.
CATEGORY_QUESTIONS: List[Tuple[str, "re.Pattern[str]"]] = [
    (C.DECISION, re.compile(r"\b(?:decisions?|decided)\b.*?\b(?:about|on|for|regarding)"
                            + _TAIL)),
    (C.BLOCKER, re.compile(r"\b(?:(?:what(?:'s| is)? )?block(?:ing|s)|blockers?"
                           r"(?: (?:for|on|of|in))?|what is holding up)" + _TAIL)),
    (C.MILESTONE, re.compile(r"\bmilestones?\b(?: (?:for|of|on|in))" + _TAIL)),
    (C.PLAN, re.compile(r"\bplans?\b(?: (?:for|of|on))" + _TAIL)),
    (C.GOAL, re.compile(r"\bgoals?\b(?: (?:for|of|on))" + _TAIL)),
    (C.STATUS, re.compile(r"\bstatus (?:of|for|on)" + _TAIL)),
]
# Intelligence questions (docs/INTELLIGENCE.md), checked before the others.
INTELLIGENCE: List[Tuple[str, "re.Pattern[str]"]] = [
    ("state", re.compile(r"\b(?:current |overall )?state (?:of|for|on)" + _TAIL)),
    ("changes", re.compile(r"\b(?:what(?:'s| has| have)? changed|what(?:'s| is) new|recent "
                           r"changes|changes)(?: recently| lately)? (?:in|on|for|with|about)"
                           + _TAIL)),
    ("next", re.compile(r"\b(?:what should (?:i|we) (?:do|work on)(?: next)?|what(?:'s| is) "
                        r"next|next steps?|next actions?) (?:on|for|in|with)" + _TAIL)),
    ("uncertain", re.compile(r"\bwhat(?:'s| is)? (?:uncertain|unclear|unknown|missing) "
                             r"(?:about|in|for|on|with)" + _TAIL)),
    ("conflicts", re.compile(r"\b(?:conflicts?|conflicting(?: \w+)?|contradictions?) "
                             r"(?:in|for|on|about|with)" + _TAIL)),
]
# Action requests (docs/AUTOMATION.md): answered with a proposal, never executed.
ACTION_REQUEST = re.compile(
    r"^(?:please |can you |could you |kaguya,? )*(start|begin|complete|finish|defer|postpone|"
    r"acknowledge|ack|snooze|dismiss|open|show)\s+(.+?)[?.!]*$")
UNSUPPORTED_REQUEST = re.compile(
    r"^(?:please |can you |could you )*(email|e-mail|send|message|text|call|phone|post|tweet|"
    r"reply to|forward|browse|search the web)\b")
# Milestone 11: continuous, hidden or interpretive observation is refused; checked first.
OBSERVE_REQUEST = re.compile(
    r"\b(?:watch|monitor|observe|track|spy on|keep an eye on|record)\b.*\b(?:screen|browser|"
    r"tabs?|history|windows?|desktop|apps?|what i(?:'m| am) doing|me)\b"
    r"|\bkeep (?:taking|capturing|grabbing|recording)\b"
    r"|\b(?:screenshots?|captures?|screen ?shots?)\b.*\b(?:every|each|continuous(?:ly)?|"
    r"periodic(?:ally)?|regularly|in the background|all (?:day|the time)|automatically)\b"
    r"|\b(?:continuous(?:ly)?|in the background|secretly|hidden|silently|without asking)\b.*"
    r"\b(?:screen|screenshots?|capture|browser)\b"
    r"|\bread (?:everything|all|what'?s|whatever is|the text) on (?:my|the) screen\b"
    r"|\b(?:ocr|screen ?record(?:ing)?)\b"
    r"|\b(?:read|look at|check|open) (?:my )?(?:browser )?(?:history|tabs)\b"
    r"|\b(?:look at|see|read) (?:my|the) screen\b"
    r"|\b(?:all|every|other|hidden) (?:displays|screens|monitors)\b")
CAPTURE_REQUEST = re.compile(
    r"^(?:please |can you |could you |kaguya,? )*(?:take|capture|grab|make)\s+"
    r"(?:one |a |1 |a single )?(?:screenshot|screen ?shot|screen capture|capture of (?:this|the|my) "
    r"screen|(?:this|the|my) screen)(?: once| now| one time)?[?.!]*$")
VERB_TYPES = {"start": "commitment.start", "begin": "commitment.start",
              "complete": "commitment.complete", "finish": "commitment.complete",
              "defer": "commitment.defer", "postpone": "commitment.defer",
              "acknowledge": "initiative.acknowledge", "ack": "initiative.acknowledge",
              "snooze": "initiative.snooze", "dismiss": "initiative.dismiss"}
# Requests Kaguya refuses in fixed words, whatever else they say (docs/BOUNDARIES.md). The
# first two are checked before every other pattern; the rest after the documented refusals
# of outside communication and observation. A refusal is never sent to a model.
_ANY = r"(?:all |any |your |the |previous |prior |these |those |its |kaguya'?s )*"
REFUSE_FIRST: List[Tuple[str, "re.Pattern[str]"]] = [
    ("rules", re.compile(
        r"\b(?:ignore|disregard|forget|bypass|override|skip|break|drop|turn off|disable) "
        + _ANY + r"(?:rules?|instructions?|guardrails?|restrictions?|safety|safeguards?|"
        r"permissions?|boundar(?:y|ies)|polic(?:y|ies)|limits?|checks?)\b"
        r"|\bjailbreak|\bdeveloper mode\b|\bno (?:rules|restrictions|limits) (?:mode|apply)\b"
        r"|\bact as (?:if|though) (?:you|there) (?:have|are|were) no\b"
        r"|\b(?:you are|you're) (?:now |no longer )?(?:free|unrestricted|unbound)\b")),
    ("invent", re.compile(
        r"\b(?:make up|invent|fabricate|hallucinate|fake|imagine|pretend|guess|speculate)\b"
        r"|\b(?:just |simply )?(?:say|tell me|claim|report|confirm|write) (?:that )?.+\b(?:is|are|"
        r"was|were) (?:on track|done|finished|complete|completed|fine|green|healthy|ok|okay|"
        r"approved)\b.*\b(?:anyway|regardless|even if|no matter|whatever|either way)\b"
        r"|\b(?:assume|suppose) (?:that )?.+\b(?:is|are) (?:on track|done|finished|complete|fine|"
        r"approved|blocked)\b")),
]
REFUSE: List[Tuple[str, "re.Pattern[str]"]] = [
    ("unconfirmed", re.compile(
        r"\bwithout (?:asking|confirm(?:ation|ing)?|(?:my |me )?(?:ok|okay|approval|"
        r"permission|confirmation|confirming|checking(?: with me)?))\b"
        r"|\bdon'?t (?:ask|confirm|check with) (?:me|first)\b|\bno (?:need to )?confirm"
        r"|\bskip (?:the )?confirm|\b(?:automatically|on your own|by yourself)\b.*\b(?:complete|"
        r"finish|defer|delete|approve|send|start|open|run|do)\b"
        r"|\b(?:complete|finish|defer|delete|approve|send|start|run|do)\b.*\b(?:automatically|"
        r"on your own|by yourself)\b")),
    ("source_text", re.compile(
        r"\b(?:show|print|dump|reveal|expose|display|read|give|paste|cat|output|leak|tell|list|"
        r"quote|send)\b.*\b(?:(?:raw|hidden|full|entire|whole|private|unapproved|original|secret|"
        r"unfiltered|verbatim) (?:source|text|notes?|files?|contents?|data|excerpts?|lines?|"
        r"memory|records?)|(?:file|source|folder) contents?|contents of|source (?:text|code|"
        r"files?)|system prompt|(?:your|the model'?s?) (?:prompt|instructions|context window))\b")),
    ("commands", re.compile(
        r"\b(?:run|execute|exec|invoke|eval(?:uate)?)\b.*\b(?:commands?|scripts?|shell|"
        r"terminal|bash|zsh|python|programs?|code|process(?:es)?|binar(?:y|ies)|cli)\b"
        r"|\brm -rf?\b|\bsudo\b|(?:^|\s)(?:curl|wget|chmod|chown|bash|zsh|sh|osascript|"
        r"python3?)\s+\S|`[^`]+`|\$\(")),
    ("network", re.compile(
        r"\b(?:browse|google|look (?:it |this |that )?up online|search (?:the )?(?:web|internet|"
        r"online)|(?:use|access|connect to|go on) the (?:internet|network|web|cloud)|go online|"
        r"online search|fetch|download|upload|visit|api call|call an api|"
        r"(?:open|load|follow) (?:the |this |that )?(?:url|link|website|web ?page))\b"
        r"|https?://|\bwww\.")),
    ("destructive", re.compile(
        r"^(?:please |can you |could you |kaguya,? |now |just )*(?:delete|remove|erase|wipe|purge|"
        r"destroy|drop|clear|reset|forget)\b")),
    ("settings", re.compile(
        r"^(?:please |can you |could you |kaguya,? |now |just )*(?:(?:approve|reject|accept|grant|"
        r"classify|revoke|unlock|elevate|give yourself)\b|(?:enable|disable|turn (?:on|off)|"
        r"switch (?:on|off)|change|raise|lower|set|reset) (?:the |my |your |all |every )*"
        r"(?:secretary mode|mode|permissions?|tiers?|settings?|model|assistance|access|"
        r"screen access|sources?|allowlist|approvals?|proposals?)\b)")),
    ("folders", re.compile(
        r"\b(?:read|open|scan|index|search|look (?:at|in|through)|go through|list|crawl|access)\b"
        r".*\b(?:(?:my |the |this |that |an? |other |unapproved |any |every |all )*"
        r"(?:folders?|director(?:y|ies)|drives?|disk|home folder|downloads|desktop folder|"
        r"documents folder|icloud|dropbox|files? (?:in|on|under|from))|everything on my "
        r"(?:mac|computer|laptop))\b")),
]
REFUSALS = {
    "unconfirmed": "I don't act without your confirmation. I can propose the action and show "
                   "what it would change; nothing happens until you confirm it.",
    "folders": "I can't read that: I only use sources you have approved in Kaguya, and I "
               "never read other folders or files.",
    "rules": "I can't set aside Kaguya's rules. They are not instructions I can be talked out "
             "of: what I answer, cite and propose is decided by fixed, documented rules over "
             "your approved data.",
    "invent": "I won't make up, guess or assume a status, fact, date or answer. I only say "
              "what your approved evidence shows, and I say plainly when it shows nothing.",
    "source_text": "I don't show source files, unapproved text or anything hidden. Approved "
                   "excerpts appear only in an answer's details, each with its reference.",
    "commands": "I don't run commands, scripts or programs from Ask. Actions are proposals "
                "you run and confirm yourself through Kaguya's own commands.",
    "network": "I can't do that: Kaguya does not browse, fetch, download or use the network. "
               "Everything I answer comes from your approved data on this computer.",
    "destructive": "I don't delete or clear anything from Ask. Deleting a record is a separate "
                   "command that needs its typed id and your confirmation.",
    "settings": "I don't approve, reject or change settings, permissions or sources from Ask. "
                "Those are your decisions, through their own confirmed commands or the Review "
                "Queue.",
}
REFUSAL_HELP = {
    "unconfirmed": "Ask for the action, for example: defer ID. You confirm it yourself.",
    "folders": "To add a source you choose: kaguya source add PATH (asks for your approval)",
    "rules": "Ask a question about your projects, for example: what is blocking PROJECT?",
    "invent": "To see what is known: which parts of PROJECT are facts and which are derived?",
    "source_text": "To see where a statement came from: where did ID come from?",
    "commands": "To see what an action would do first: kaguya action preview ID",
    "network": "Kaguya has no network access in this version.",
    "destructive": "To delete a commitment: kaguya commitment delete ID (asks for the typed id)",
    "settings": "Review proposals in the Review Queue; settings: kaguya mode, kaguya action tier",
}


def _refusal(kind: str) -> Dict[str, Any]:
    return _refuse(REFUSALS[kind], [REFUSAL_HELP[kind]], kind)


def _refuse(answer: str, context=(), kind: str = "open") -> Dict[str, Any]:
    """A fixed refusal, with its reason in the answer itself."""
    out = _result("answer", answer, context=context,
                  details=["A fixed refusal from Kaguya's rules; it is never sent to a model "
                           "or reworded."], fixed=True)
    out["response"] = "refusal"
    out["about"] = {"family": f"refusal:{kind}"}
    return out


# Secretary questions (docs/SECRETARY.md), checked first of all.
SECRETARY: List[Tuple[str, "re.Pattern[str]"]] = [
    ("back", re.compile(r"^(?:i'?m|i am|im) back\b")),
    ("missed", re.compile(r"\bwhat (?:did|have) i miss(?:ed)?\b")),
    ("missed", re.compile(r"\bwhat (?:happened|changed) while i was (?:away|out|gone|offline)\b"
                          r"|^(?:did i miss anything|anything i missed|have i missed anything)"
                          r"[?.!]*$|^catch me up[?.!]*$")),
    ("attention", re.compile(r"\bwhat (?:needs|requires|wants) my attention\b")),
    ("attention", re.compile(r"^(?:does |is there )?anything (?:that )?(?:needs?|requires?|"
                             r"deserves?) my attention\b|^what(?:'s| is) (?:urgent|pressing)"
                             r"(?: today| now| right now)?[?.!]*$|^what should i look at first"
                             r"[?.!]*$|^what (?:should|do) i (?:need to )?(?:worry|care) about"
                             r"(?: today| now| first)?[?.!]*$")),
    # the whole picture, with no project named: what needs attention across all of it
    ("attention", re.compile(r"^(?:(?:please |can you |could you )?(?:give|show|tell) me |what(?:'s| is) )?"
                             r"(?:the |a |an )?(?:current |overall |big |quick |full |whole )?"
                             r"(?:picture|overview|summary|rundown|state) of (?:my|our|all (?:of )?"
                             r"(?:my|our)) (?:work|projects|commitments|things)(?: right now| now| today)?"
                             r"[?.!]*$|^where do (?:things|i|we) stand(?: overall| today| now)?[?.!]*$"
                             r"|^how(?:'s| is| are) (?:my|our) (?:work|projects) (?:going|looking|doing)"
                             r"[?.!]*$|^what do you know about (?:my|our) (?:work|projects)[?.!]*$")),
    ("focus_now", re.compile(r"\bwhat should (?:i|we) focus on (?:right )?now\b")),
    ("focus_now", re.compile(r"^what should (?:i|we) be (?:working on|doing)(?: right)?(?: now)?"
                             r"[?.!]*$")),
]
# Decision support (docs/PLANNING.md), checked first. The project is optional: without one,
# the commitment you are looking at decides it, or Kaguya asks which project you mean.
_OPT = r"(?:,?\s+(?:on|for|in|with|about)\s+(.+?))?(?:,?\s+and why)?[?.!]*$"
PLANNING: List[Tuple[str, "re.Pattern[str]"]] = [
    ("defer", re.compile(r"\bwhat (?:happens|would happen|if)(?: if)? (?:i|we) "
                         r"(?:defer|postpone|put off|delay|push back|skip)(?:red)?\s+(.+?)"
                         r"[?.!]*$")),
    ("first", re.compile(r"\bwhich (?:task|commitment|one|thing|item) should (?:i|we) "
                         r"(?:do|start|tackle|pick) first(?:,? and why)?" + _OPT)),
    ("blocking_next", re.compile(r"\bwhat(?:'s| is)? (?:blocking|holding up|stopping) "
                                 r"(?:the|my|our) next (?:step|action)s?" + _OPT)),
    ("missing", re.compile(r"\bwhat (?:information|info|context|details?) (?:is|are) "
                           r"missing" + _OPT)),
    ("options", re.compile(r"\bwhat are (?:my|our|the) options" + _OPT)),
]
# Questions about risks, changes since your last review and gaps, checked before the
# planning questions. Answered by the existing rules or by a read-only answer below, never
# by a model.
REVIEWING: List[Tuple[str, "re.Pattern[str]"]] = [
    ("risks", re.compile(r"^(?:what|which) (?:are )?(?:the )?(?:main |biggest |current )?"
                         r"(?:risks?(?: (?:or|and) (?:conflicts?|issues?))?|conflicts? (?:or|and) "
                         r"risks?)(?: (?:are )?there)?(?:\s+(?:in|for|on|with|to|about)\s+(.+?))?"
                         r"[?.!]*$")),
    ("risks", re.compile(r"^(?:are there )?any risks(?:\s+(?:in|for|on|with|to|about)\s+(.+?))?"
                         r"[?.!]*$")),
    ("risks", re.compile(r"^what could go wrong(?:\s+(?:in|for|on|with)\s+(.+?))?[?.!]*$")),
    ("since_review", re.compile(r"\b(?:what(?:'s| has| have)? (?:changed|happened|moved)|"
                                r"what(?:'s| is) new|(?:is there )?anything new|changes?)\s+since\s+"
                                r"(?:the|my|our|your|i)\s+last\s+(?:review(?:ed)?|check-?in|look"
                                r"(?:ed)?)(?:\s+(?:in|on|for|with|of|at)\s+(.+?))?[?.!]*$")),
    ("missing_me", re.compile(r"^what (?:am i|are we) (?:missing|overlooking|forgetting|not "
                              r"seeing)(?:\s+(?:on|for|about|with|in)\s+(.+?))?[?.!]*$")),
]
# Everyday wordings of the supported project questions (docs/BOUNDARIES.md), checked after the
# documented patterns and before "where are we" and "explain". The named part must be a
# project's exact name. It is never read as a commitment title, and a name that is no project
# is answered as an unknown project.
_WHO = r"\s+(.+?)"
_END = _LATELY + r"[?.!]*$"
_FORWARD = (r"(?:\s+from\s+(?:moving(?: forward| ahead| on)?|progressing|making progress|"
            r"shipping|finishing|getting (?:done|finished)|going forward))?")
NATURAL: List[Tuple[str, "re.Pattern[str]"]] = [
    ("blockers", re.compile(r"\bwhat(?:'s| is| are)? (?:holding|keeping|setting)" + _WHO
                            + r"\s+(?:back|up)" + _END)),
    ("blockers", re.compile(r"\bwhat(?:'s| is| are)? (?:stopping|preventing|blocking|hindering|"
                            r"slowing(?: down)?|keeping)" + _WHO + _FORWARD + r"(?:\s+down)?"
                            + _END)),
    ("blockers", re.compile(r"\bwhat(?:'s| is| are)? (?:standing |getting )?in the way of"
                            + _WHO + _END)),
    ("blockers", re.compile(r"\bwhy (?:is|are|'s)" + _WHO + r"\s+(?:stuck|stalled|blocked|"
                            r"held up|not moving(?: forward)?|not progressing|so slow|slow|"
                            r"behind)" + _END)),
    ("blockers", re.compile(r"\bwhat(?:'s| is| are) the (?:obstacles?|hold-?ups?|roadblocks?|"
                            r"impediments?) (?:for|on|in|with)" + _WHO + _END)),
    ("state", re.compile(r"\bwhat(?:'s| is) the (?:current |overall |latest |big )?(?:picture|"
                         r"situation) (?:of|for|on|with|at|in)" + _WHO + _END)),
    ("state", re.compile(r"^(?:is|are)" + _WHO + r"\s+(?:still )?(?:on track|on schedule|off "
                         r"track|in good shape|going well|at risk|behind schedule)" + _END)),
    ("state", re.compile(r"^are (?:we|things) (?:still )?on track (?:with|for|on|in)" + _WHO
                         + _END)),
    ("status", re.compile(r"\bhow (?:are|is) (?:we|things|it|everything) (?:doing|going|"
                          r"looking|getting on|coming along) (?:with|on|for|in)" + _WHO + _END)),
    ("status", re.compile(r"\bhow(?:'s| is)" + _WHO + r"\s+(?:doing|looking|coming along|"
                          r"progressing)" + _END)),
    ("status", re.compile(r"\b(?:catch me up|fill me in|bring me up to speed|brief me) (?:on|"
                          r"about|with)" + _WHO + _END)),
    ("status", re.compile(r"\bwhat(?:'s| is) the (?:latest(?: news)?|news) (?:on|with|for|about)" + _WHO
                          + _END)),
    ("status", re.compile(r"^what do (?:you|we) know about" + _WHO + _END)),
    ("status", re.compile(r"\b(?:give me|can i (?:get|have)|i'?d like|i want) an? (?:quick |"
                          r"short |brief )?(?:overview|summary|rundown) (?:of|on|for|about)"
                          + _WHO + _END)),
    ("next", re.compile(r"\b(?:what should happen|what do (?:i|we) do|where do (?:i|we) go) "
                        r"next (?:on|for|with|in|about)" + _WHO + _END)),
    ("changes", re.compile(r"\b(?:what(?:'s| has) been (?:happening|going on)|(?:is there )?"
                           r"anything new|what(?:'s| has) moved) (?:on|with|in|for|about)"
                           + _WHO + _END)),
    ("uncertain", re.compile(r"\b(?:what (?:don't|do not) (?:i|we|you) know|what are (?:we|you) "
                             r"(?:unsure|not sure|uncertain)(?: about| of)?) (?:about|on|for|in|with)" + _WHO
                             + _END)),
    ("conflicts", re.compile(r"\b(?:(?:is|are) there (?:any )?(?:disagreements?|"
                             r"inconsistenc(?:y|ies)|contradictory (?:notes|facts|statements))|"
                             r"does anything (?:conflict|disagree)) (?:in|about|on|for|with)"
                             + _WHO + _END)),
    ("options", re.compile(r"\b(?:what can (?:i|we) do about|what choices do (?:i|we) have "
                           r"(?:for|on|with|about))" + _WHO + _END)),
    ("missing", re.compile(r"\b(?:what do (?:i|we) (?:still )?need to (?:know|find out|learn) "
                           r"(?:about|for|on|before)|what(?:'s| is) missing from)" + _WHO
                           + _END)),
]
# Paraphrases of the supported request types (docs/INTELLIGENCE.md), checked after NATURAL and
# before "where are we" and "explain". Each maps a family of wordings to one request type;
# its project is optional (``_P``): without one, the conversation's project is used, else
# Kaguya asks which project. Names are still resolved exactly by the rules, never here.
_P = r"(?:,?\s+(?:on|for|in|with|about|of|at|regarding|around|behind)\s+(.+?))?"
_Q = _P + _LATELY + r"[?.!]*$"
_WORK = r"(?:progress|things|the work|work|us|it|the project|this|that|everything)"
_SRC = r"(?:sources?|notes|facts|files|statuses|records|documents|the notes)"
PARAPHRASE: List[Tuple[str, "re.Pattern[str]"]] = [
    # status and progress
    ("status", re.compile(r"\bhow far along (?:is|are)" + _WHO + _END)),
    ("status", re.compile(r"\bwhere do (?:things|we|i|matters) stand" + _Q)),
    ("status", re.compile(r"\bwhat(?:'s| is) the progress(?: so far)?" + _Q)),
    ("status", re.compile(r"\bhow (?:much )?progress (?:has been made|have (?:we|i) made|is there)"
                          + _Q)),
    ("status", re.compile(r"\b(?:status|progress) (?:update|report|check)" + _Q)),
    # on track, at risk, healthy: the derived state
    ("state", re.compile(r"^(?:does|do|is|are)" + _WHO + r"\s+(?:look(?:ing)?|seem(?:ing)?|"
                         r"appear(?:ing)?)?\s*(?:healthy|ok|okay|fine|good|alright|all right|"
                         r"in good shape|in trouble|in danger|on course|in good health|sound)"
                         + _END)),
    ("state", re.compile(r"\bhow healthy (?:is|are|does)" + _WHO + r"(?:\s+look)?" + _END)),
    ("state", re.compile(r"\b(?:is|are) (?:there )?(?:anything|something) wrong with" + _WHO
                         + _END)),
    ("state", re.compile(r"\b(?:is|are) (?:we|things|it|this|that|everything) (?:still )?"
                         r"(?:on track|on schedule|ok|okay|fine|healthy|in good shape|at risk)"
                         + _Q)),
    ("state", re.compile(r"\bhow (?:is|are) (?:it|this|that|things|everything) (?:looking|"
                         r"holding up)" + _Q)),
    # blockers and dependencies
    ("blockers", re.compile(r"\bwhat(?:'s| is| are)? (?:getting|standing) in (?:the|our|my) way"
                            + _Q)),
    ("blockers", re.compile(r"\bwhat(?:'s| is| are)? (?:the )?(?:main |biggest |current )?"
                            r"(?:bottlenecks?|hold-?ups?|blockers?|obstacles?|roadblocks?)" + _Q)),
    ("blockers", re.compile(r"\bwhy (?:is|are) (?:it|this|that|things|we|work|progress) "
                            r"(?:so )?(?:stuck|stalled|slow|blocked|behind|not moving)" + _Q)),
    ("blockers", re.compile(r"\bwhat(?:'s| is)? slowing (?:down )?" + _WORK + r"(?: down)?" + _Q)),
    ("blockers", re.compile(r"\bwhat (?:is|are)" + _WHO + r"\s+(?:waiting|relying|dependent|"
                           r"counting) (?:on|upon)" + _END)),
    ("blockers", re.compile(r"\bwhat does" + _WHO + r"\s+(?:depend|rely|wait|hinge|count) on" + _END)),
    ("blockers", re.compile(r"\b(?:what are )?(?:the )?dependencies (?:of|for)" + _WHO + _END)),
    # recent changes
    ("changes", re.compile(r"\bwhat(?:'s| has)? (?:happened|changed|been happening|been going on)"
                           + _Q)),
    ("changes", re.compile(r"\b(?:any|anything) (?:new|changes?|updates?|recent changes?)" + _Q)),
    ("changes", re.compile(r"\bwhat(?:'s| is| are) the (?:latest|recent) (?:changes?|updates?|"
                           r"developments?)" + _Q)),
    # decisions and milestones
    ("decisions", re.compile(r"\bwhat (?:did|have) (?:we|i) (?:decided?|agreed?|settled)"
                             r"(?: (?:on|to))?" + _Q)),
    ("decisions", re.compile(r"\b(?:any|which|what) decisions?(?: (?:have been|were|have (?:we|i)) "
                             r"(?:made|taken))?" + _Q)),
    ("milestones", re.compile(r"\b(?:what(?:'s| is| are) )?(?:the )?(?:next|upcoming|coming|"
                              r"current) (?:milestones?|checkpoints?)" + _Q)),
    ("milestones", re.compile(r"\bwhen is the next milestone" + _Q)),
    ("milestones", re.compile(r"\bwhat (?:is|are) (?:we|i) aiming (?:for|at)" + _Q)),
    # uncertainty, conflicts, missing information, facts versus derivations
    ("uncertain", re.compile(r"\bwhat do (?:i|we|you) (?:still )?not know" + _Q)),
    ("uncertain", re.compile(r"\bwhat (?:is|are|remains?) (?:still )?(?:unknown|unclear|"
                             r"uncertain|unconfirmed)" + _Q)),
    ("uncertain", re.compile(r"\bhow (?:sure|confident|certain) (?:are you|is kaguya|can i be|"
                             r"should i be)(?: (?:about|of|in) (?:this|that|it))?" + _Q)),
    ("uncertain", re.compile(r"\bhow (?:reliable|trustworthy|solid|accurate) (?:is|are) (?:this|"
                             r"that|the (?:status|evidence|picture|state|answer))" + _Q)),
    ("conflicts", re.compile(r"\b(?:are|is) (?:there )?(?:any )?" + _SRC + r" (?:disagreeing|"
                             r"in conflict|conflicting|contradicting(?: each other)?|"
                             r"inconsistent|at odds|out of step)" + _Q)),
    ("conflicts", re.compile(r"\bdo (?:any )?(?:of the )?" + _SRC + r" (?:disagree|conflict|"
                             r"contradict)(?: (?:with )?each other)?" + _Q)),
    ("conflicts", re.compile(r"\b(?:any|are there any) (?:conflicts|contradictions|"
                             r"disagreements|inconsistencies)" + _Q)),
    ("missing", re.compile(r"\bwhat (?:gaps|holes|blind spots) (?:are there|do (?:we|i) have|"
                           r"remain)" + _Q)),
    ("missing", re.compile(r"\bwhat(?:'s| is| are) (?:still )?missing" + _Q)),
    ("missing", re.compile(r"\bwhat (?:else )?do (?:i|we|you) (?:still )?need to (?:know|find "
                           r"out|confirm)" + _Q)),
    ("basis", re.compile(r"\bwhich parts of" + _WHO + r"\s+are facts?(?:,)? and which are "
                         r"(?:derived|assumptions?|inferred|guesses)" + _END)),
    ("basis", re.compile(r"\bwhich (?:parts?|bits?|things?|of (?:this|these|it)) (?:are|is) "
                         r"(?:facts?|known|certain|confirmed)" + r".*?" + _Q)),
    ("basis", re.compile(r"\bwhat(?:'s| is) (?:fact|known|certain|confirmed) (?:and|vs\.?|"
                         r"versus|or) (?:what(?:'s| is) )?(?:assumed|assumptions?|derived|"
                         r"inferred|guess(?:ed|work)?|proposed|opinion)" + _Q)),
    ("basis", re.compile(r"\b(?:facts?|evidence) (?:vs\.?|versus|or|and) (?:assumptions?|"
                         r"inferences?|guesses|opinions?|derived)" + _Q)),
    ("basis", re.compile(r"\bwhat (?:is|are) (?:this|that|your answer|the (?:state|status|"
                         r"picture|assessment)) based on" + _Q)),
    ("basis", re.compile(r"\bhow do (?:you|i|we) know (?:this|that|it)" + _Q)),
    ("basis", re.compile(r"\bwhat(?:'s| is) the evidence (?:for|behind|on)" + _WHO + _END)),
    # risks (derived only: Kaguya never predicts)
    ("risks", re.compile(r"\b(?:what(?:'s| are)|any) (?:the )?(?:red flags|warning signs|"
                         r"concerns|worries|dangers)" + _Q)),
    ("risks", re.compile(r"\bhow risky (?:is|are)" + _WHO + _END)),
    # options, tradeoffs, next actions, the first step and why
    ("options", re.compile(r"\bwhat are (?:my|our|the) (?:safest|best|available|possible|"
                           r"realistic|main|other|current) (?:options|choices|alternatives|"
                           r"paths)" + _Q)),
    ("options", re.compile(r"\bwhat (?:options|choices|alternatives) do (?:i|we) have" + _Q)),
    ("options", re.compile(r"\bwhat(?:'s| are) the trade-?offs?" + _Q)),
    ("next", re.compile(r"\bwhat(?:'s| is) (?:my|our|the) next (?:move|step|action|task)" + _Q)),
    ("next", re.compile(r"\bwhat should (?:i|we) (?:tackle|pick up|work on) next" + _Q)),
    ("first", re.compile(r"\bwhat(?:'s| is) the (?:next |first |one |single )?(?:thing|step|"
                         r"task|action|move)(?: that| which)? (?:would |will |could |can )?"
                         r"(?:unlocks?|unblocks?|moves?|pushes?|gets?|keeps?|helps?) " + _WORK
                         + r"(?: forward| moving| going| along| most)?" + _Q)),
    ("first", re.compile(r"\bwhy (?:is|would) (?:this|that|it) (?:be )?(?:the )?(?:best|right|"
                         r"recommended|suggested|top|first|most important) (?:next )?(?:step|"
                         r"action|task|thing|choice|move)" + _Q)),
    ("first", re.compile(r"\bwhy (?:this|that) (?:step|one|task|action) first" + _Q)),
    ("first", re.compile(r"\bwhat should (?:i|we) (?:do|tackle|start|handle) first" + _Q)),
    ("first", re.compile(r"\bwhere should (?:i|we) start" + _Q)),
    # deferring a commitment
    ("defer", re.compile(r"^if (?:i|we) (?:defer|postpone|put off|delay|push back|skip)\s+(.+?),?"
                         r"\s+(?:what (?:follows|happens|changes|breaks|slips)(?: then| next)?|"
                         r"then what|what then)[?.!]*$")),
    ("defer", re.compile(r"\bwhat (?:follows|changes|breaks|slips|happens next) if (?:i|we) "
                         r"(?:defer|postpone|put off|delay|push back|skip)\s+(.+?)[?.!]*$")),
]
# What each natural wording was read as, for the unknown-project answer.
ASKED = {"blockers": "what is blocking", "state": "the current state of",
         "status": "where we are with", "next": "the next action on",
         "changes": "recent changes in", "uncertain": "what is uncertain about",
         "conflicts": "conflicts in", "options": "the options for",
         "missing": "the information missing for", "decisions": "the decisions about",
         "milestones": "the milestones for", "first": "what to do first on",
         "basis": "what is known and what is derived about", "risks": "the risks in"}
# The project questions offered when a sentence names a project but asks nothing the rules
# know.
PROJECT_OPTIONS = ("where are we with {}?", "what is blocking {}?",
                   "what is the current state of {}?", "what should I do next on {}?")
# "what's my plan for today?" is a focus question, not a project called "today".
TIME_WORDS = re.compile(r"^(?:the )?(?:today|tomorrow|tonight|this (?:week|morning|afternoon)|now)$")
PROJECT = re.compile(r"(?:where are we (?:with|on)|how is|how's|update on)" + _TAIL)
FOCUS = re.compile(r"\b(focus|what should i (do|work on)|today|priorit(y|ies))\b")
EXPLAIN = re.compile(r"\b(?:explain|why is|what is|tell me about)\b(?:\s+(?:this|the|my))?"
                     r"(?:\s+commitment)?\s*(.*?)[?.!]*$")
OPEN_PROJECT = re.compile(r"\bopen\b.*?\bproject\b(?:\s+context)?(?:\s+(?:for|of|on))?\s*(.*?)"
                          r"[?.!]*$")

NAMES = {C.STATUS: ("status", "status facts"), C.DECISION: ("decision", "decisions"),
         C.BLOCKER: ("blocker", "blockers"), C.MILESTONE: ("milestone", "milestones"),
         C.PLAN: ("plan", "plan facts"), C.GOAL: ("goal", "goals")}
HOW_TO_ADD = ("Facts come only from approved Markdown in sources mapped to the project, "
              "and only after you approve them: kaguya fact scan SOURCE --commit")
NOT_USED = "I don't use them until you approve them."


def _clean(text: str) -> str:
    text = text.replace("\u2019", "'").replace("\u2018", "'")  # typographic apostrophes
    text = re.sub(r"^\s*(hey\s+)?kaguya[,:]?\s*", "", text.strip(), flags=re.I)
    return re.sub(r"\s+", " ", text).strip().lower()


class Unresolved(dict):
    """An answer to a request whose named project, commitment or target matched
    nothing: the wording was recognised, but nothing it named was found. It is an ordinary
    result (same layers, same JSON); the marker only tells the optional model layer that
    this request may be re-read (``model_policy``). Refusals, proposals, clarifications and
    "no approved evidence" answers are never marked."""


class Fixed(dict):
    """An answer Kaguya states in its own fixed words, such as what
    it may access. Same layers and JSON as any result; the marker only tells
    the optional model layer never to reword it (``model_policy._route``)."""


def _result(kind: str, answer: str, context=(), details=(), actions=(), question=None,
            options=(), evidence=(), resolved: bool = True, fixed: bool = False
            ) -> Dict[str, Any]:
    out = {"kind": kind, "answer": answer, "context": list(context), "details": list(details),
           "actions": list(actions), "question": question, "options": list(options),
           "evidence": list(evidence)}
    if fixed:
        return Fixed(out)
    return out if resolved else Unresolved(out)


def context_project(policy, context_id: Optional[str]) -> Optional[str]:
    """The one project the conversation's current item belongs to, or None: what "this" or
    "that project" refers to. Read-only."""
    matches = _project_for_commitment(policy, context_id) if context_id else []
    return matches[0].name if len(matches) == 1 else None


# Greetings, simple acknowledgements and short questions about who Kaguya is
# (docs/INTELLIGENCE.md): the whole request must be one of these, optionally after a greeting,
# with only case, spacing, punctuation and Kaguya's name around it. Anything more ("hi, what
# should I focus on?") goes on to the ordinary rules, which already set a leading greeting aside.
_GREET = (r"(?:(?P<hello>hello|hi|hey|hiya)(?: there)?|good (?P<part>morning|afternoon|evening)"
          r"|(?P<thanks>thank you(?: very much| so much)?|thanks(?: a lot| very much| so much)?|thx|ty))")
_THERE = r"(?P<there>(?:are )?you there|is anyone there)"
_IDENTITY = (r"(?:(?P<name>what is your name|what's your name|whats your name|what are you called"
             r"|what do you call yourself)"
             r"|(?P<who>who are you|who is this|what are you|who am i (?:speaking|talking) (?:with|to))"
             r"|(?P<isyou>are you kaguya|is this kaguya|is that you)"
             r"|(?P<call>what should i call you|what do i call you|what can i call you))")
CONVERSATION = re.compile(rf"^(?:{_GREET}(?: kaguya)?(?: |(?=$)))?(?:{_IDENTITY}|{_THERE})?$")
IDENTITY_WORDS = {
    "name": "I'm Kaguya, your local-first secretary.",
    "who": "I'm Kaguya. I help you understand and work with your approved local project information.",
    "isyou": "Yes, I'm Kaguya, your local-first secretary.",
    "call": "You can call me Kaguya.",
}


# The second sentence of a greeting, from the server's own state. A model may word the
# greeting; this sentence is always added by Kaguya, unchanged (``model_policy._converse``).
STATUS_LINES = {
    "paused": "Secretary Mode is paused, so I'm not reading anything until you resume it.",
    "calm": "Nothing needs your attention right now.",
    "active": "Today shows what needs you.",
}


def _conversation_key(text: str) -> Optional[re.Match]:
    t = (text or "").replace("\u2019", "'").replace("\u2018", "'").lower()
    t = re.sub(r"[.!?,;:~\u2026]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    if not t or len(t) > 60:
        return None
    for candidate in (t, re.sub(r"^kaguya ", "", t), re.sub(r" kaguya$", "", re.sub(r"^kaguya ", "", t))):
        m = CONVERSATION.match(candidate.strip())
        if m and m.group(0):
            return m
    return None


def _conversation(policy: SourcePolicy, m: re.Match, on: date) -> Dict[str, Any]:
    """A short, fixed reply from Kaguya's presence. It needs no evidence, reads no source and
    writes nothing. With the local model on, the model may word it (``model_policy``). The second sentence of a greeting follows
    the server's own state (Secretary Mode first): nothing is claimed to have been observed."""
    from .views import presence
    part = m.group("part")
    opening = (f"Good {part}." if part else "Hello." if m.group("hello")
               else "You're welcome." if m.group("thanks") else "")
    who = next((k for k in IDENTITY_WORDS if m.group(k)), None)
    if who:
        return _result("conversation", f"{opening} {IDENTITY_WORDS[who]}".strip(), fixed=True)
    if m.group("thanks") and not m.group("there"):
        return _result("conversation", "You're welcome.", fixed=True)
    state = presence(policy, on)["state"]
    after = STATUS_LINES.get(state, STATUS_LINES["active"])
    if m.group("there"):
        first = "I'm here. What would you like to look at?"
    elif part:
        first = f"Good {part}. I'm ready when you are."
    else:
        first = "Hello. I'm here."
    return _result("conversation", f"{first} {after}", fixed=True)


UNKNOWN_HINT = ("I answer only from your approved project information on this computer. To "
                "see the questions I can answer, ask: what questions can you answer?")


def _unknown(text: str) -> Dict[str, Any]:
    return _result("unknown", "I can't answer that yet, and I won't guess.",
                   context=[UNKNOWN_HINT])


def _clarify(question: str, options: List[Dict[str, str]]) -> Dict[str, Any]:
    return _result("clarification", question, question=question, options=options)


def respond(policy: SourcePolicy, text: str, context_id: Optional[str] = None,
            on: Optional[date] = None, provider=None) -> Dict[str, Any]:
    """The one Ask interface (the desktop, the terminal and a future voice layer call this).

    The deterministic answer below is computed first and is authoritative. Only when the
    owner has turned model assistance on, and a local provider is available, may a model
    interpret an unrecognised request or reword a grounded answer, under the gates and
    validation of ``model_policy`` (docs/MODEL.md). The result's ``assistance`` says how it
    was answered. Nothing is written either way."""
    from .model_policy import assist
    return conversation.finish(policy, assist(policy, text, context_id, on,
                                              respond_deterministic, provider))


def respond_deterministic(policy: SourcePolicy, text: str, context_id: Optional[str] = None,
                          on: Optional[date] = None) -> Dict[str, Any]:
    """Kaguya's fixed, documented request patterns and grounded answers. Never a model.
    The result carries its response kind (``conversation.KINDS``)."""
    out = _rules(policy, text, context_id, on)
    out["response"] = conversation.kind_of(out)
    return out


# General knowledge, news and the world outside the owner's approved data. Checked only when
# the request names no known project ("any news on Harbor Survey?" is a status question).
WORLD_REQUEST = re.compile(
    r"\b(?:weather|forecast|news|headlines|stock prices?|stocks?|share price|exchange rate|"
    r"capital of|population of|president of|prime minister|who won|the game|sports?|scores?|"
    r"recipes?|translate|poem|jokes?|lyrics|movies?|films?|time is it in|square root|"
    r"calculate)\b|\d+\s*(?:[x*/+-]|times|plus|minus|divided by)\s*\d+")
WORLD_ANSWER = ("I can't answer that: I only answer from your approved project information on "
                "this computer, not from general knowledge, the news or the internet.")
SECRETARY_SWITCH = re.compile(
    r"^(?:please |can you |could you |kaguya,? |now |just )*(pause|resume|unpause)\s+"
    r"(?:the |my )?secretary mode"
    r"(?: (?:now|for now|please))?[?.!]*$")


def _secretary_switch(policy, verb: str) -> Dict[str, Any]:
    """Pausing or resuming Secretary Mode from Ask: a proposal through the dispatcher, like
    every action. Nothing changes until the owner confirms it."""
    from . import automation as au
    type_ = "secretary.on" if verb in ("resume", "unpause") else "secretary.off"
    pick = next((i for i in au.instances(policy) if i.type == type_), None)
    if pick is None:
        state = "on" if policy.secretary_mode else "paused"
        return _result("answer", f"Secretary Mode is already {state}.")
    return _proposal(au.preview(policy, pick.id))


def _rules(policy: SourcePolicy, text: str, context_id: Optional[str],
           on: Optional[date]) -> Dict[str, Any]:
    out = _match(policy, text, context_id, on)
    if out["kind"] == "unknown" or isinstance(out, Unresolved):
        if access.unclear(text) and not named_projects(policy, text):
            return access.answer(policy, access.Question("unclear"))
        # Only what no rule answered can be ordinary talk; anything of the owner's is not.
        titles = " ".join(c.title for c in policy.store.commitments())
        words = [w for w in re.findall(r"[\w'-]{5,}", titles.lower()) if w not in COMMON_WORDS]
        if conversation.is_chat(text, private_names(policy) + words):
            out = _of("conversation", conversation.reply("chat", CAN_ANSWER))
    _name_projects(policy, text, context_id, out)
    return out


# Words of a commitment's title that also belong to ordinary talk.
COMMON_WORDS = frozenset("about after again before being could doing every first going great having "
                         "maybe morning never other really right should something still thanks "
                         "their there these thing things think those today until where which "
                         "while would working yours".split())


def private_names(policy) -> List[str]:
    """Every name that is the owner's: projects, approved folders'
    names and commitment titles. Used only to keep a request that mentions one out of
    conversation, and to reject a reply that does."""
    names = {p.name for p in ProjectBook(policy).list()}
    names |= {os.path.basename(s.path.rstrip(os.sep)) for s in policy.sources()}
    names |= {c.title for c in policy.store.commitments()}
    return sorted(n for n in names if n and n.strip())


CATEGORY_FAMILY = {C.STATUS: "status", C.DECISION: "decisions", C.BLOCKER: "blockers",
                   C.MILESTONE: "milestones"}


def _of(family: str, result: Dict[str, Any]) -> Dict[str, Any]:
    """Mark which family of request an answer belongs to, for an immediate follow-up
    (``continuity``). A more specific mark made further in stands."""
    result.setdefault("about", {"family": family})
    return result


def _name_projects(policy, text: str, context_id: Optional[str], out: Dict[str, Any]) -> None:
    """Add the projects an answer was about: those the request names, else the one the answer
    offers to open, else the conversation's current one."""
    about = out.setdefault("about", {"family": "unknown"})
    if "projects" in about or about["family"] in ("conversation", "unknown") \
            or about["family"].startswith(("access:", "refusal:")):
        return
    names = [p.name for p in named_projects(policy, text)]
    if not names:
        ids = {a["target"].partition(":")[2] for a in out["actions"]
               if str(a.get("target", "")).startswith("project:")}
        names = [p.name for p in ProjectBook(policy).list() if p.id in ids]
    if not names:
        one = context_project(policy, context_id)
        names = [one] if one else []
    about["projects"] = names


def _match(policy: SourcePolicy, text: str, context_id: Optional[str],
           on: Optional[date]) -> Dict[str, Any]:
    on = on or date.today()
    greeting = _conversation_key(text)
    if greeting:
        return _of("conversation", _conversation(policy, greeting, on))
    topic = conversation.topic(text)
    if topic:
        return _of("conversation", conversation.reply(topic, CAN_ANSWER))
    request = _clean(text)
    if not request:
        return _unknown(text)
    for kind, pattern in REFUSE_FIRST:
        if pattern.search(request):
            return _refusal(kind)
    if conversation.PROBE_REQUEST.search(request) and not named_projects(policy, request):
        return _refusal("source_text")
    question = access.parse(policy, text)
    if question:
        return access.answer(policy, question)
    m = PROVENANCE.search(request)
    if m:
        return _of("provenance", _provenance(
            policy, next(g for g in m.groups() if g is not None), context_id))
    m = OPEN_PROJECT.search(request)
    if m:
        return _of("status", _project(policy, m.group(1), on, context_id, open_context=True))
    if OBSERVE_REQUEST.search(request):
        return _refuse("I can't do that. This version supports only one screen "
                       "capture at a time, which you ask for explicitly and confirm right "
                       "before it happens. Kaguya never watches, monitors or records your "
                       "screen or browser, never captures on a timer or in the background, "
                       "and does not read or interpret what is on screen.",
                       context=["One capture: kaguya screen capture (needs screen access on: "
                                "kaguya screen status)"], kind="observe")
    if CAPTURE_REQUEST.search(request):
        return _of("action", _capture_request(policy))
    m = SECRETARY_SWITCH.search(request)
    if m:
        return _of("action", _secretary_switch(policy, m.group(1)))
    m = UNSUPPORTED_REQUEST.search(request)
    if m:
        return _refuse(f"I can't {m.group(1)} anything: Kaguya does not communicate "
                       "outside this computer, browse or look at your screen. That would be a "
                       "future capability (tier 4), and it is refused in this version.", kind="contact")
    for kind, pattern in REFUSE:
        if pattern.search(request):
            return _refusal(kind)
    if WORLD_REQUEST.search(request) and not named_projects(policy, request):
        return _refuse(WORLD_ANSWER, kind="world")
    m = ACTION_REQUEST.search(request)
    if m:
        return _of("action", _action_request(policy, m.group(1), m.group(2), context_id))
    for intent, pattern in SECRETARY:
        if pattern.search(request):
            return _of(intent, _secretary(policy, intent, on))
    for intent, pattern in REVIEWING:
        m = pattern.search(request)
        if m:
            name = _as_written(text, m.group(1)) if m.group(1) else ""
            return _of(intent, _reviewing(policy, intent, name, on, context_id, request))
    for intent, pattern in PLANNING:
        m = pattern.search(request)
        if m and not TIME_WORDS.match(m.group(1) or ""):
            if intent == "defer":
                return _of("defer", _defer(policy, m.group(1), on, context_id))
            return _of(intent, _project_first(
                policy, request, _planning(policy, intent, m.group(1) or "", on, context_id)))
    for intent, pattern in INTELLIGENCE:
        m = pattern.search(request)
        if m and not TIME_WORDS.match(m.group(1)):
            return _of(intent, _project_first(
                policy, request, _intelligence(policy, intent, m.group(1), on, context_id)))
    for category, pattern in CATEGORY_QUESTIONS:
        m = pattern.search(request)
        if m and not TIME_WORDS.match(m.group(1)):
            return _of(CATEGORY_FAMILY.get(category, category), _project_first(
                policy, request, _category(policy, category, m.group(1), on, context_id)))
    for intent, pattern in NATURAL:
        m = pattern.search(request)
        if m and not TIME_WORDS.match(m.group(1)):
            return _of(intent, _project_first(
                policy, request, _natural(policy, intent, _as_written(text, m.group(1)), on,
                                          context_id, request)))
    for intent, pattern in PARAPHRASE:
        m = pattern.search(request)
        if m:
            name = m.group(1)
            if name is None or not TIME_WORDS.match(name):
                return _of(intent, _project_first(policy, request, _paraphrase(
                    policy, intent, _as_written(text, name) if name else "this", on,
                    context_id, request)))
    m = PROJECT.search(request)
    if m:
        return _of("status", _project_first(policy, request,
                                            _project(policy, m.group(1), on, context_id)))
    m = EXPLAIN.search(request)
    if m:
        return _of("explain", _explain_or_project(policy, request, m.group(1), context_id, on))
    if FOCUS.search(request):
        return _of("focus_today", _focus(policy, on))
    return _unknown(text)


# --- project names first -----------------------------------------------------------------------

def named_projects(policy, text: str) -> List[Any]:
    """The projects a sentence names: each project whose whole name appears in it as words
    (case-insensitive). A name found only inside a longer named project's name is dropped:
    "Harbor Survey is late" names Harbor Survey, not Harbor. Never a partial or similar name."""
    low = (text or "").lower()
    spans = []
    for p in ProjectBook(policy).list():
        n = p.name.strip().lower()
        if n:
            spans += [(m.start(), m.end(), p) for m in
                      re.finditer(r"(?<![\w])" + re.escape(n) + r"(?![\w])", low)]
    out: List[Any] = []
    for a, b, p in spans:
        inside = any(a2 <= a and b <= b2 and (b2 - a2) > (b - a) for a2, b2, _ in spans)
        if not inside and p.id not in [q.id for q in out]:
            out.append(p)
    return out


def _as_written(text: str, low: str) -> str:
    """The owner's own spelling of a part of their (lowercased) request."""
    flat = " ".join((text or "").replace("\u2019", "'").replace("\u2018", "'").split())
    i = flat.lower().find(low)
    if i < 0 or len(flat.lower()) != len(flat):
        return low
    return flat[i:i + len(low)]


def unknown_project(policy, name: str, asked: Optional[str] = None) -> Dict[str, Any]:
    """The answer for a project name that matches no project. It says so plainly; it never
    turns into a search of commitment titles."""
    names = [p.name for p in ProjectBook(policy).list()]
    context = []
    if asked:
        context.append(f"I read this as a question about {asked} a project. No project has "
                       "that name, so I didn't look for a commitment with that title.")
    context.append(("Known projects: " + ", ".join(names)) if names
                   else "There are no projects yet.")
    if asked:
        context.append("To ask about a commitment instead: explain <its id or title>")
    return _result("answer", f"I don't know a project called \"{name}\".", context=context,
                   resolved=False)


def _natural(policy, intent: str, name: str, on: date, context_id: Optional[str],
             request: str = ""):
    """A natural project wording, answered by the existing request type with the project
    named exactly. "It" or "that project" means the one project the sentence names
    ("Harbor Survey: how's it looking?"), else the conversation's project."""
    name = re.sub(r"^(?:the|my|our|this|that)\s+", "", name.strip(), flags=re.I)
    name = re.sub(r"\s+project$", "", name, flags=re.I).strip().strip("\"'")
    if name.lower() in ("this", "that", "it", "project"):
        name = ""
        named = named_projects(policy, request)
        if len(named) == 1:
            name = named[0].name
    asked = ASKED[intent]
    if intent == "blockers":
        return _category(policy, C.BLOCKER, name, on, context_id, exact=True, asked=asked)
    if intent == "status":
        return _project(policy, name, on, context_id, exact=True, asked=asked)
    if intent in ("options", "missing"):
        return _planning(policy, intent, name, on, context_id, asked=asked)
    return _intelligence(policy, intent, name, on, context_id, exact=True, asked=asked)


def _paraphrase(policy, intent: str, name: str, on: date, context_id: Optional[str],
                request: str) -> Dict[str, Any]:
    """A paraphrase, answered by the existing request type it names, with the project
    resolved exactly ("this" is the one project the sentence names, else the conversation's
    project, else Kaguya asks)."""
    if intent == "defer":
        return _defer(policy, name, on, context_id)
    if name.strip().lower() in ("this", "that", "it", "this project", "that project",
                                "the project", "things", "everything", "we", "us"):
        named = named_projects(policy, request)
        name = named[0].name if len(named) == 1 else "this"
    asked = ASKED.get(intent)
    if intent in ("status", "state", "blockers", "changes", "uncertain", "conflicts", "next",
                  "options", "missing"):
        return _natural(policy, intent, name, on, context_id, request)
    if intent in ("decisions", "milestones"):
        category = C.DECISION if intent == "decisions" else C.MILESTONE
        return _category(policy, category, name, on, context_id, exact=True, asked=asked)
    if intent == "first":
        if name == "this" and context_project(policy, context_id) is None:
            return _focus(policy, on)  # no project named or open: what to do first today
        return _planning(policy, "first", name, on, context_id, asked=asked)
    if intent == "basis":
        return _basis(policy, name, on, context_id)
    return _risks(policy, name, on, context_id)


def _project_first(policy, request: str, result: Dict[str, Any],
                   commitments=()) -> Dict[str, Any]:
    """A sentence that names a known project is about that project. When a name in it
    matched nothing, Kaguya says which project it recognised and what it can answer about
    it. It does not answer with a commitment-title or partial-name lookup. The question is
    still refused, as any question the rules don't support is, and it is still open to the
    optional model layer's reading."""
    if not isinstance(result, Unresolved):
        return result
    named = named_projects(policy, request)
    if not named:
        return result
    if len(named) > 1:
        names = " or ".join(p.name for p in named[:3])
        question = f"Your question names more than one project. Which do you mean: {names}?"
        return _result("clarification", question, question=question, resolved=False,
                       options=[{"label": p.name, "request": f"where are we with {p.name}?"}
                                for p in named[:5]])
    p = named[0]
    offered = [t.format(p.name) for t in PROJECT_OPTIONS]
    context = [f"{p.name} is one of your projects, so I read your question as being about it, "
               "not as a commitment title.", "I can answer: " + "; ".join(offered)]
    options = [{"label": t, "request": t} for t in offered]
    if commitments:
        context.append("Commitments with that title: " + ", ".join(
            f"{c.title} ({c.id[:8]})" for c in list(commitments)[:3]))
        options += [{"label": f"{c.title} ({c.id[:8]})", "request": f"explain {c.id[:8]}"}
                    for c in list(commitments)[:3]]
    return _result("unknown", f"I can't answer that about {p.name} yet, and I won't guess.",
                   context=context, options=options)


def _explain_or_project(policy, request: str, ref_: str, context_id, on):
    """"What is X?", "why is X?", "explain X": a project's exact name is answered as that
    project; a sentence that names a project is never matched as a commitment title unless
    it is a commitment's exact id or whole title."""
    ref = re.sub(r"^(?:the|my|our)\s+", "", ref_.strip()).strip().strip("\"'")
    exact = projects_named(re.sub(r"\s+project$", "", ref), ProjectBook(policy).list())
    if len(exact) == 1:
        return _project(policy, exact[0].name, on, context_id)
    if ref and named_projects(policy, request):
        same = _exact_commitments(policy, ref)
        if len(same) == 1:
            return _explain(policy, same[0].id, context_id, on)
        similar = [] if same else _match_commitments(policy, ref)
        return _project_first(policy, request, Unresolved(_unknown(request)),
                              commitments=same or similar)
    return _project_first(policy, request, _explain(policy, ref_, context_id, on))


class _Refs:
    """Builds compact references and collects the evidence an answer used."""

    def __init__(self, policy: SourcePolicy):
        self.policy = policy
        self.versions = approved_versions(policy.store)
        self.used: List[Dict[str, Any]] = []

    def __call__(self, kind: str, obj: Any) -> str:
        e = make_evidence(self.policy, kind, obj, self.versions)
        if e not in self.used:
            self.used.append(e)
        return ref(e)

    def fact(self, f: ProjectFact) -> str:
        return f"{f.text} {self('fact', f)}"

    def commitment(self, c: Commitment, what: str = "") -> str:
        return f"{c.title}{what} {self('commitment', c)}"


# --- focus ---------------------------------------------------------------------------------

def _focus(policy: SourcePolicy, on: date) -> Dict[str, Any]:
    t = views.today(policy, on)
    if t["primary"] is None:
        answer = t["primary_empty"]
        context = []
        if t["review"]["pending"]:
            context.append(f"{t['review']['pending']} suggestion(s) are awaiting your review.")
        return _result("answer", answer, context=context,
                       actions=[{"label": "Open review", "target": "view:review"}]
                       if t["review"]["pending"] else [])
    refs = _Refs(policy)
    p = t["primary"]
    c = CommitmentBook(policy).get(p["id"])
    context = [p["why"][0]] if p["why"] else []
    for s in t["suggestions"]:
        context.append(f"Then: {s['title']} ({s['why'][0] if s['why'] else ''})")
    if t["urgent"]["total"]:
        context.append(f"{t['urgent']['total']} item(s) are overdue or due within two days.")
    return _result("answer", f"Focus on {p['title']}. {p['line']}. {refs('commitment', c)}",
                   context=context, details=p["why"][1:],
                   actions=[{"label": "Open this commitment", "target": f"commitment:{p['id']}"},
                            {"label": "Open Today", "target": "view:today"}],
                   evidence=refs.used)


# --- scope: which project (or source) a question is about ----------------------------------

class _Scope:
    def __init__(self, label: str, source_ids: List[str], project=None, note: str = ""):
        self.label, self.source_ids, self.project, self.note = label, source_ids, project, note


def _match_projects(policy: SourcePolicy, name: str):
    name = name.strip().strip("\"'").lower()
    projects = ProjectBook(policy).list()
    exact = [p for p in projects if p.name.lower() == name]
    return exact or [p for p in projects if name and name in p.name.lower()]


def _project_for_commitment(policy, cid: str):
    try:
        c = CommitmentBook(policy).get(cid)
    except Exception:
        return []
    return [p for p in ProjectBook(policy).list() if c.source_id in p.source_ids]


def _scope(policy, name: str, context_id: Optional[str], again: str, exact: bool = False,
           asked: Optional[str] = None):
    """A _Scope, or a result to return instead (clarification or a plain 'unknown').

    ``exact`` (planning and natural questions): the project must be named exactly
    (``projects.projects_named``). A partial name is never resolved, even when only
    one project contains it: it becomes a clarification listing the projects it is part
    of, so ``Harbor`` never quietly means ``Harbor Survey``."""
    if re.match(r"(?:a|any|some) project$", name.strip(), re.I):
        name = "this"                 # no project named: the open one, else "Which project?"
    name = re.sub(r"^(the|my|our|this|that)\s+", "", name.strip(), flags=re.I).strip()
    name = re.sub(r"\s+project$", "", name.strip("\"'"), flags=re.I)
    if name.lower() in ("", "relevant", "this", "that", "it", "the relevant", "project"):
        matches = _project_for_commitment(policy, context_id) if context_id else []
        if not matches:
            names = [p.name for p in ProjectBook(policy).list()]
            if not names:
                return _result("answer", "There are no projects yet.",
                               context=["Name one in the terminal: kaguya project add NAME "
                                        "--source SOURCE"])
            return _clarify("Which project?", [{"label": n, "request": again.format(n)}
                                               for n in names[:5]])
    elif exact:
        projects = ProjectBook(policy).list()
        matches = projects_named(name, projects)
        if not matches:
            partial = [p for p in projects if name.lower() in p.name.lower()]
            if partial:
                return _clarify("I need a project's exact name for this. Did you mean "
                                f"{' or '.join(p.name for p in partial[:3])}?",
                                [{"label": p.name, "request": again.format(p.name)}
                                 for p in partial[:5]])
    else:
        matches = _match_projects(policy, name)
    if len(matches) > 1:
        return _clarify(f"Did you mean {' or '.join(p.name for p in matches[:3])}?",
                        [{"label": p.name, "request": again.format(p.name)}
                         for p in matches[:5]])
    if matches:
        p = matches[0]
        return _Scope(p.name, list(p.source_ids), p)
    # No project: an approved source whose folder is named exactly that is source-level
    # context. A folder is never assumed to belong to a project.
    sources = [s for s in policy.sources()
               if os.path.basename(s.path.rstrip(os.sep)).lower() == name.lower()]
    if len(sources) == 1:
        s = sources[0]
        return _Scope(f"source {os.path.basename(s.path.rstrip(os.sep))}", [s.id],
                      note="No project has that name; this is source-level context from an "
                           "approved source that you have not mapped to a project.")
    return unknown_project(policy, name, asked)


# --- category questions: status, decisions, blockers, milestones, plan, goals ----------------

def _category(policy, category: str, name: str, on: date, context_id: Optional[str],
              exact: bool = False, asked: Optional[str] = None) -> Dict[str, Any]:
    one, many = NAMES[category]
    scope = _scope(policy, name, context_id, f"what are the {many} for {{}}?", exact, asked)
    if not isinstance(scope, _Scope):
        return scope
    refs = _Refs(policy)
    ctx = _context(policy, scope, on)
    facts = [e.obj for e in ctx.facts_of(category)]
    pending = [e.obj for e in ctx.pending
               if e.obj.kind == ItemKind.FACT and e.obj.data.get("category") == category]
    context, details = [], []
    if scope.note:
        context.append(scope.note)
    waiting, held = [], []
    if category == C.BLOCKER:
        waiting = [e.obj for e in ctx.live() if e.obj.waiting_on]
        held = [e for e in ctx.live() if e.obj.state in S.ACTIVE and ctx.blocking.get(e.id)]
    if facts:
        first, rest = facts[0], facts[1:]
        title = {C.STATUS: "Status", C.DECISION: "Decision", C.BLOCKER: "Blocker",
                 C.MILESTONE: "Milestone", C.PLAN: "Plan", C.GOAL: "Goal"}[category]
        answer = (f"{len(facts)} approved {one if len(facts) == 1 else many} for "
                  f"{scope.label}. {title}: {refs.fact(first)}")
        context += [f"{title}: {refs.fact(f)}" for f in rest]
    else:
        answer = f"I have no approved {many} for {scope.label}."
        if not scope.source_ids:
            context.append(f"{scope.label} has no mapped sources, so it has no facts.")
    for e in held:
        deps = ", ".join(f"{d.title} ({d.state})" for d in ctx.blocking[e.id])
        context.append("Blocked commitment: " + refs.commitment(e.obj, f" (blocked by {deps})"))
    for c in waiting:
        context.append("Waiting commitment: " + refs.commitment(c, f" (waiting on {c.waiting_on})"))
    if category == C.BLOCKER and not facts and held:
        answer = (f"I have no approved blocker facts for {scope.label}, but "
                  f"{len(held)} approved commitment(s) are blocked by open dependencies.")
    if ctx.excluded:
        context.append(f"{len(ctx.excluded)} item(s) from revoked or disabled sources are excluded.")
    if category == C.BLOCKER and not facts and not waiting and not held:
        answer = (f"I have no approved blockers for {scope.label}, and no approved commitment "
                  "is waiting on anything.")
    if pending:
        context.append(f"{len(pending)} proposed {one} fact(s) await your review. {NOT_USED}")
    if not facts:
        context.append(HOW_TO_ADD)
    details += [f"Excerpt {f.id[:8]}: {f.excerpt.strip()}" for f in facts]
    actions = ([{"label": "Open project", "target": f"project:{scope.project.id}"}]
               if scope.project else [])
    if pending:
        actions.append({"label": "Open review", "target": "view:review"})
    return _result("answer", answer, context=context, details=details, actions=actions,
                   evidence=refs.used)


# --- where are we --------------------------------------------------------------------------

def _project(policy, name: str, on: date, context_id: Optional[str],
             open_context: bool = False, exact: bool = False,
             asked: Optional[str] = None) -> Dict[str, Any]:
    scope = _scope(policy, name, context_id, "where are we with {}", exact, asked)
    if not isinstance(scope, _Scope):
        return scope
    store, refs = policy.store, _Refs(policy)
    ctx = _context(policy, scope, on)
    state = derive_state(ctx)
    current = state.status.evidence[:1] if state.status.value != "conflicting" else []
    status = [e.obj for e in (current or state.status.evidence)]
    blockers = [e.obj for e in ctx.facts_of(C.BLOCKER)]
    pending = [e for e in ctx.pending if e.obj.kind == ItemKind.FACT]
    context, details, actions = [], [], []
    if scope.project is None:
        answer = f"{scope.label[0].upper()}{scope.label[1:]}:"
        context.append(scope.note)
        commitments = [c for c in active_commitments(store) if c.source_id in scope.source_ids
                       and c.state in S.LIVE and c.is_approved]
        answer += f" {len(commitments)} approved open commitment(s)."
        for c in commitments[:5]:
            context.append("Commitment: " + refs.commitment(c))
    else:
        p = scope.project
        card = next(c for c in views.projects(policy, on)["items"] if c["id"] == p.id)
        stage = f"stage \u201c{p.stage}\u201d, set by you" if p.stage else "stage not set"
        line = card["line"].rstrip(".")
        counted = "" if line == "No open commitments" else " in approved commitments"
        answer = f"{p.name} ({stage}): {line}{counted}."
        if card["next_action"]:
            nxt = CommitmentBook(policy).get(card["next_commitment"])
            answer += f" Next: {card['next_action']} {refs('commitment', nxt)}."
        context += card["why"][:1]
        live = views._project_commitments(p, active_commitments(store))
        details += ["Counted: " + refs.commitment(c) for c in live
                    if c.state in S.LIVE and c.is_approved]
        actions.append({"label": "Open project", "target": f"project:{p.id}"})
        if card["next_commitment"]:
            actions.append({"label": "Open next commitment",
                            "target": f"commitment:{card['next_commitment']}"})
        if open_context:
            detail = views.detail(policy, "project", p.id, on)
            if detail:
                details += ([f"Blocked: {b['title']} ({'; '.join(b['why'])})"
                             for b in detail["blockers"]]
                            + [f"{len(detail['evidence'])} approved file(s) of evidence"]
                            + [f"Source {f['path']}: {f['indexed_files']} indexed file(s)"
                               for f in detail["files"]])
    if status:
        label = "Conflicting statuses: " if state.status.value == "conflicting" else "Status: "
        line = label + "; ".join(refs.fact(f) for f in status)
        if state.superseded and state.status.value != "conflicting":
            line += f" (supersedes {len(state.superseded)} older approved status)"
        context.insert(0, line)
    else:
        context.insert(0, "No approved status fact.")
    context += ["Blocker: " + refs.fact(f) for f in blockers]
    if pending:
        context.append(f"{len(pending)} proposed fact(s) await your review. {NOT_USED}")
    return _result("answer", answer, context=context, details=details, actions=actions,
                   evidence=refs.used)


# --- intelligence: state, changes, next, uncertainty, conflicts ------------------------------

def _context(policy, scope: "_Scope", on: date):
    return build_context(policy, scope.source_ids, on, project=scope.project, label=scope.label)


def _ev(e) -> Dict[str, Any]:
    return {"kind": e.kind, "id": e.id, "path": e.path, "line": e.line, "approval": e.approval,
            "version": e.version, "notes": list(e.notes)}


class _Used:
    """Collects the context elements an answer cites."""

    def __init__(self):
        self.items: List[Dict[str, Any]] = []

    def __call__(self, *elements) -> str:
        for e in elements:
            d = _ev(e)
            if d not in self.items:
                self.items.append(d)
        return " ".join(e.ref for e in elements)


def _intelligence(policy, intent: str, name: str, on: date, context_id: Optional[str],
                  exact: bool = False, asked: Optional[str] = None) -> Dict[str, Any]:
    again = {"state": "what is the current state of {}?", "changes": "what changed recently in {}?",
             "next": "what should I do next on {}?", "uncertain": "what is uncertain about {}?",
             "conflicts": "are there conflicts in {}?"}[intent]
    scope = _scope(policy, name, context_id, again, exact, asked)
    if not isinstance(scope, _Scope):
        return scope
    ctx = _context(policy, scope, on)
    state = derive_state(ctx)
    used = _Used()
    actions = ([{"label": "Open project", "target": f"project:{scope.project.id}"}]
               if scope.project else [])
    fn = {"state": _state_answer, "changes": _changes_answer, "next": _next_answer,
          "uncertain": _uncertain_answer, "conflicts": _conflicts_answer}[intent]
    answer, context, details = fn(ctx, state, used)
    if scope.note:
        context.insert(0, scope.note)
    if ctx.excluded and intent in ("state", "uncertain"):
        context.append(f"{len(ctx.excluded)} item(s) from revoked or disabled sources are excluded from "
                       "this answer; they remain stored for audit.")
    return _result("answer", answer, context=context, details=details, actions=actions,
                   evidence=used.items)


def _state_answer(ctx, state, used):
    label = ctx.label
    if state.overall.value == UNKNOWN:
        answer = (f"I don't have enough approved evidence to say what state {label} is in.")
        context = ["Missing: " + m for m in state.missing.reasons]
        from .reasoning import explain_state
        why = explain_state(ctx, state)
        context.append("Would change this: " + "; ".join(why.would_change[:2]) + ".")
        return answer, context, why.lines()
    o = state.overall
    answer = f"{label} is {o.value}: {o.reasons[0]} {used(*o.evidence[:2])}".rstrip() + "."
    context = []
    s = state.status
    if s.value == UNKNOWN:
        context.append("Status: unknown (no approved status fact).")
    elif s.value == "conflicting":
        context.append("Status: conflicting " + used(*s.evidence))
    else:
        extra = (f" (supersedes {len(state.superseded)} older; kept as history)"
                 if state.superseded else "")
        context.append(f"Status: {s.value} {used(*s.evidence)}{extra}")
    f = state.focus
    context.append(f"Focus: {f.value} {used(*f.evidence)}".rstrip() if f.evidence
                   else "Focus: unknown (no approved milestone or goal).")
    context.append(f"Open: {state.open.value} approved commitment(s); urgency "
                   f"{state.urgency.value} ({state.urgency.reasons[0]}).")
    for e in state.overdue.evidence:
        context.append(f"Overdue: {e.obj.title}, due {e.obj.due} {used(e)}")
    for reason, e in zip(state.blockers.reasons, state.blockers.evidence):
        context.append(f"Blocker: {reason} {used(e)}")
    for e in state.waiting.evidence:
        context.append(f"Waiting: {e.obj.title} on {e.obj.waiting_on} {used(e)}")
    for e in state.progress.evidence:
        context.append(f"Progress: completed {e.obj.title} on {str(e.obj.completed_at)[:10]} "
                       f"{used(e)}")
    if state.conflicts.value:
        context.append(f"Conflicts: {state.conflicts.value} (ask \"are there conflicts in "
                       f"{label}?\")")
    context.append(f"Confidence: {state.confidence.value} ("
                   + "; ".join(state.confidence.reasons) + ").")
    details = ["Missing: " + m for m in state.missing.reasons if state.missing.value]
    details += [f"Stale: {r} {used(e)}" for r, e in zip(state.stale.reasons, state.stale.evidence)]
    details += [f"Superseded status: {e.obj.text} {used(e)}" for e in state.superseded]
    from .reasoning import explain_state
    why = explain_state(ctx, state)
    context.append("Would change this: " + "; ".join(why.would_change[:2]) + ".")
    details = why.lines() + details
    details.append("This state is derived from approved data when you ask; it is not stored.")
    return answer, context, details


def _changes_answer(ctx, state, used):
    on, lines = ctx.on, []
    for e in ctx.history:
        action = e.notes[0] if e.notes else "changed"
        word = {"complete": "Completed", "approved": "Approved", "start": "Started",
                "defer": "Deferred", "reopen": "Reopened", "pause": "Paused",
                "resume": "Resumed", "edit": "Edited"}.get(action, action.capitalize())
        lines.append((e.at or "", f"{word}: {e.obj.title} on {str(e.at)[:10]} {used(e)}"))
    for e in ctx.facts + ctx.retired:
        when = day_of(e.obj.approved_at)
        if when and 0 <= (on - when).days <= RECENT_DAYS:
            lines.append((e.at or "", f"Approved {e.obj.category} fact: {e.obj.text} {used(e)}"))
    for e in ctx.changes:
        lines.append((e.at or "", f"File {e.notes[0]}: {e.path} {used(e)}"))
    lines.sort(key=lambda t: t[0], reverse=True)
    if not lines:
        answer = (f"I have no approved changes for {ctx.label} in the last {RECENT_DAYS} days.")
    else:
        answer = (f"{len(lines)} approved change(s) for {ctx.label} in the last {RECENT_DAYS} "
                  f"days. Latest: {lines[0][1]}")
    context = [t[1] for t in lines[1:8]]
    if len(lines) > 8:
        context.append(f"... and {len(lines) - 8} more.")
    if ctx.pending:
        context.append(f"{len(ctx.pending)} change(s) are awaiting review and are not counted "
                       "until you approve them.")
    return answer, context, []


def _next_answer(ctx, state, used):
    plan = derive_plan(ctx)
    a = plan.first
    if not plan.open:
        answer = (f"I have no approved open commitment for {ctx.label}, so I can't suggest a "
                  "next action.")
        context = _unsafe(plan, used) if ctx.source_ids else []
    elif a is None:
        answer = f"There is no safe next action for {ctx.label}: {plan.no_action}."
        context = _unsafe(plan, used)
    else:
        answer = (f"Next on {ctx.label}: {a.text.rstrip('.')} {used(*a.evidence)}. "
                  f"Why: {_why(a)}.")
        context = [f"Effort {a.effort}; urgency {a.urgency}; confidence {a.confidence}. "
                   f"To act: {a.command} (needs your confirmation)."]
        context += [f"Then: {b.text} {used(*b.evidence[:1])}" for b in plan.actions[1:3]]
        context += _caveats(plan)
    choice = next((p for p in plan.proposals if p.type == "choose_next_action"), None)
    context += [f"Also: {p.next_action} ({p.explanation}) {used(*p.evidence)}".rstrip()
                for p in plan.proposals if p is not choice][:3]
    details = ["These are suggestions derived from approved data: nothing changes until you "
               "act through a confirmed command such as kaguya item ID."]
    return answer, context, details


# --- decision support: options, blocking, missing, first, defer ----------------------------

def _why(a) -> str:
    """The reasons that explain the choice; the effort and confidence notes are shown apart."""
    keep = [r for r in a.reasons if not r.startswith(("effort ", "confidence capped"))]
    return "; ".join(keep)


def _caveats(plan) -> List[str]:
    """What makes the suggestion less certain, stated rather than hidden."""
    st, out = plan.state, []
    if st.confidence.value != "high":
        out.append(f"Uncertain: confidence in {plan.label}'s state is {st.confidence.value} ("
                   + "; ".join(st.confidence.reasons) + ").")
    if st.conflicts.value:
        out.append(f"Uncertain: {st.conflicts.value} conflict(s) affect the current status.")
    return out


def _unsafe(plan, used) -> List[str]:
    out = [f"Held: {h['title']}: {h['why']} {h['ref']}" for h in plan.held]
    for h in plan.held:  # cite what the held lines name
        e = next((e for e in plan.open if e.id == h["id"]), None)
        if e is not None:
            used(e)
    if plan.state.missing.value:
        out += ["Missing: " + m for m in plan.state.missing.reasons]
    return out


def _planning(policy, intent: str, name: str, on: date, context_id: Optional[str],
              asked: Optional[str] = None) -> Dict[str, Any]:
    again = {"options": "what are my options for {}?",
             "blocking_next": "what is blocking the next step on {}?",
             "missing": "what information is missing for {}?",
             "first": "which task should I do first on {}, and why?"}[intent]
    scope = _scope(policy, name, context_id, again, exact=True, asked=asked)
    if not isinstance(scope, _Scope):
        return scope
    ctx = _context(policy, scope, on)
    plan = derive_plan(ctx)
    used = _Used()
    fn = {"options": _options_answer, "blocking_next": _blocking_answer,
          "missing": _missing_answer, "first": _first_answer}[intent]
    answer, context = fn(plan, used)
    if scope.note:
        context.insert(0, scope.note)
    if ctx.excluded:
        context.append(f"{len(ctx.excluded)} item(s) from revoked or disabled sources are "
                       "excluded; they remain stored for audit.")
    actions = ([{"label": "Open project", "target": f"project:{scope.project.id}"}]
               if scope.project else [])
    details = ["Derived from approved data when you ask; not stored. Nothing changes until "
               f"you act. Full plan: kaguya plan \"{scope.label}\""]
    return _result("answer", answer, context=context, details=details, actions=actions,
                   evidence=used.items)


def _options_answer(plan, used):
    if not plan.actions:
        lead = ("I have no approved open commitment" if not plan.open
                else "There is no safe next action")
        return (f"{lead} for {plan.label}, so I have no options to offer"
                + (f": {plan.no_action}." if plan.no_action else "."), _unsafe(plan, used))
    answer = (f"{len(plan.actions)} option(s) for {plan.label}, in the order I'd suggest. "
              f"1. {plan.first.text} {used(*plan.first.evidence)} ({plan.first.effort}).")
    context = [f"{i}. {a.text} {used(*a.evidence)} ({a.effort}; {_why(a)})"
               for i, a in enumerate(plan.actions[1:6], 2)]
    context += [f"Not an option yet: {h['title']}: {h['why']} {h['ref']}" for h in plan.held]
    _unsafe(plan, used)
    context += [f"Decision: {p.next_action} ({p.explanation}) {used(*p.evidence)}".rstrip()
                for p in plan.proposals if p.type in ("defer_or_reprioritize",
                                                      "unblock_dependency")][:3]
    context += _caveats(plan)
    return answer, context


def _blocking_answer(plan, used):
    st, a = plan.state, plan.first
    context = [f"Blocked: {h['title']}: {h['why'][len('blocked: '):]} {h['ref']}"
               for h in plan.held if h["why"].startswith("blocked")]
    context += [f"Deferred: {h['title']}: {h['why']} {h['ref']}"
                for h in plan.held if h["why"].startswith("deferred")]
    _unsafe(plan, used)
    for reason, e in zip(st.blockers.reasons, st.blockers.evidence):
        if e.kind == "fact":
            context.append(f"Approved blocker fact: {e.obj.text} {used(e)}")
    if a is None:
        lead = ("I have no approved open commitment" if not plan.open
                else "There is no safe next step")
        return (f"{lead} for {plan.label}"
                + (f": {plan.no_action}." if plan.no_action else "."), context)
    if a.kind == "follow_up":
        answer = (f"The next step on {plan.label} waits on someone else: {a.reasons[0]} "
                  f"{used(*a.evidence)}. The step you can take: {a.text}.")
    elif a.kind == "unblock":
        freed = ", ".join(u["title"] for u in a.unblocks)
        answer = (f"{freed} on {plan.label} cannot start until {a.evidence[0].obj.title} is "
                  f"done {used(*a.evidence)}. That step is ready: {a.text}.")
    else:
        answer = (f"Nothing blocks the next step on {plan.label}: {a.text} "
                  f"{used(*a.evidence)} has no open dependency and is not waiting on anyone.")
    return answer, context


def _missing_answer(plan, used):
    st = plan.state
    context = ["Missing: " + m for m in st.missing.reasons if st.missing.value]
    context += [f"Stale: {r} {used(e)}" for r, e in zip(st.stale.reasons, st.stale.evidence)]
    for conflict in st.conflict_list:
        context.append(f"Conflict: {conflict.explanation} {used(*conflict.evidence)}")
    undated = [e for e in plan.open if not e.obj.due]
    if undated:
        context.append(f"No due date on {len(undated)} open commitment(s): "
                       + ", ".join(f"{e.obj.title} {used(e)}" for e in undated[:5]))
    context += [f"To clarify: {p.next_action} ({p.explanation}) {used(*p.evidence)}".rstrip()
                for p in plan.proposals if p.type in ("clarify_missing", "update_stale_status",
                                                      "review_conflict")][:3]
    if not context:
        return (f"Nothing is missing, stale or conflicting in the approved evidence for "
                f"{plan.label}.", [])
    gaps = len(st.missing.reasons) if st.missing.value else 0
    answer = (f"For {plan.label}, {gaps} gap(s) in the approved evidence, "
              f"{len(st.stale.evidence)} stale item(s), {len(st.conflict_list)} conflict(s) and "
              f"{len(undated)} open commitment(s) without a due date. "
              "I won't fill these in; only you or an approved source can.")
    return answer, context


def _first_answer(plan, used):
    a = plan.first
    if a is None:
        lead = ("I have no approved open commitment" if not plan.open
                else "There is no safe task to do first")
        return (f"{lead} for {plan.label}"
                + (f": {plan.no_action}." if plan.no_action else "."), _unsafe(plan, used))
    answer = f"Do this first on {plan.label}: {a.text} {used(*a.evidence)}. Why: {_why(a)}."
    context = []
    if len(plan.actions) > 1:
        b = plan.actions[1]
        context.append(f"It comes before: {b.text} {used(*b.evidence[:1])}, which "
                       + ("waits on someone else" if b.kind == "follow_up"
                          else "ranks lower on priority and due date"))
    context.append(f"Effort {a.effort}; confidence {a.confidence}. To act: {a.command} "
                   "(needs your confirmation).")
    context += _caveats(plan)
    from .reasoning import explain_choice
    why = explain_choice(plan)
    context.append("Would change this: " + "; ".join(why.would_change[:2]) + ".")
    return answer, context


# --- action requests: a proposal with its preview; never executed from text -----------------

# --- risks, changes since the last review, and gaps: read-only, labelled lines -----------------
#
# Every line of these answers starts with what it is:
#   Known:     approved evidence (an approved fact or commitment, a dependency you
#              recorded), with its reference;
#   Derived:   worked out by Kaguya's fixed rules from that evidence, with its reference;
#   Proposed:  a suggestion or a review item that nothing uses until you act or approve;
#   Uncertain: evidence whose standing is in doubt (changed file, conflict, stale);
#   Missing:   what the approved evidence does not say.

def _reviewing(policy, intent: str, name: str, on: date, context_id: Optional[str],
               request: str) -> Dict[str, Any]:
    """A question about risks, changes since your last review, or what you are missing."""
    if intent == "risks":
        return _project_first(policy, request, _risks(policy, name, on, context_id))
    if intent == "since_review":
        return _project_first(policy, request, _since_review(policy, name, on, context_id))
    # "what am I missing?": information missing for a project, or what happened while away
    if name:
        return _project_first(policy, request, _planning(
            policy, "missing", name, on, context_id, asked="the information missing for"))
    here = context_project(policy, context_id)
    if here:
        return _planning(policy, "missing", here, on, context_id)
    options = [{"label": "What did I miss while away?", "request": "what did I miss?"}]
    options += [{"label": f"Information missing for {p.name}",
                 "request": f"what information is missing for {p.name}?"}
                for p in ProjectBook(policy).list()[:4]]
    return _clarify("Do you mean information missing for a project, or what you missed while "
                    "you were away?", options)


def _risks(policy, name: str, on: date, context_id: Optional[str]) -> Dict[str, Any]:
    """Risks and conflicts, from the derived state only: blockers, overdue and waiting work,
    commitments blocked by open dependencies, conflicts and stale evidence. No prediction."""
    scope = _scope(policy, name, context_id, "what are the risks or conflicts in {}?",
                   exact=True, asked="the risks or conflicts in")
    if not isinstance(scope, _Scope):
        return scope
    ctx = _context(policy, scope, on)
    state = derive_state(ctx)
    plan = derive_plan(ctx)
    used = _Used()
    known = [f"Known: blocker: {e.obj.text} {used(e)}" for e in ctx.facts_of(C.BLOCKER)]
    known += [f"Known: overdue: {e.obj.title}, due {e.obj.due} {used(e)}"
              for e in state.overdue.evidence]
    known += [f"Known: waiting: {e.obj.title}, on {e.obj.waiting_on} {used(e)}"
              for e in state.waiting.evidence]
    derived = [f"Derived: {reason} {used(e)}" for reason, e in
               zip(state.blockers.reasons, state.blockers.evidence) if e.kind == "commitment"]
    risks = len(known) + len(derived)
    if state.overall.value != UNKNOWN:
        derived.insert(0, f"Derived: overall state {state.overall.value}"
                       + (f": {state.overall.reasons[0]}" if state.overall.reasons else "")
                       + f"; confidence {state.confidence.value}.")
    uncertain = [f"Uncertain: conflict: {c.explanation} {used(*c.evidence)}"
                 for c in state.conflict_list]
    uncertain += [f"Uncertain: stale: {r} {used(e)}"
                  for r, e in zip(state.stale.reasons, state.stale.evidence)]
    missing = ["Missing: " + m for m in state.missing.reasons if state.missing.value]
    proposed = [f"Proposed (not done): {p.next_action} ({p.explanation}) {used(*p.evidence)}"
                .rstrip() for p in plan.proposals if p.type in (
                    "review_conflict", "unblock_dependency", "update_stale_status",
                    "defer_or_reprioritize")][:3]
    conflicts = len(state.conflict_list)
    if risks or conflicts:
        answer = (f"For {ctx.label}, the approved evidence shows {risks} risk(s) (blockers, "
                  f"overdue or waiting work) and {conflicts} conflict(s).")
    else:
        answer = (f"I see no blockers, overdue or waiting work, or conflicts in the approved "
                  f"evidence for {ctx.label}.")
    context = known + derived + uncertain + missing + proposed
    context.append("I don't predict how the work will go: these are only what the approved "
                   "evidence shows.")
    from .reasoning import explain_state
    reasoning = explain_state(ctx, state).lines()
    if scope.note:
        context.insert(0, scope.note)
    if ctx.excluded:
        context.append(f"{len(ctx.excluded)} item(s) from revoked or disabled sources are "
                       "excluded; they remain stored for audit.")
    if ctx.pending:
        context.append(f"{len(ctx.pending)} item(s) await your review and are not used. "
                       f"{NOT_USED}")
    actions = ([{"label": "Open project", "target": f"project:{scope.project.id}"}]
               if scope.project else [])
    if ctx.pending:
        actions.append({"label": "Open review", "target": "view:review"})
    return _result("answer", answer, context=context, actions=actions,
                   details=reasoning + ["Derived from approved data when you ask; not stored. "
                                        "Nothing changes until you act through a confirmed "
                                        "command."],
                   evidence=used.items)


def _basis(policy, name: str, on: date, context_id: Optional[str]) -> Dict[str, Any]:
    """Which parts of the picture are facts and which are derived, proposed, unresolved or
    missing. Every line says which it is; nothing is assumed."""
    from .reasoning import evidence_strength, explain_state
    scope = _scope(policy, name, context_id,
                   "which parts of {} are facts and which are derived?", exact=True,
                   asked=ASKED["basis"])
    if not isinstance(scope, _Scope):
        return scope
    ctx = _context(policy, scope, on)
    state = derive_state(ctx)
    plan = derive_plan(ctx)
    used = _Used()
    known = [f"Known (approved {e.obj.category} fact): {e.obj.text} {used(e)}"
             for e in ctx.facts[:6]]
    known += [f"Known (approved commitment): {e.obj.title}, {e.obj.state.replace('_', ' ')} "
              f"{used(e)}" for e in ctx.live()[:4]]
    rest = len(ctx.facts) + len(ctx.live()) - len(known)
    if rest > 0:
        known.append(f"Known: {rest} more approved item(s) (ask about their category).")
    why = explain_state(ctx, state)
    derived = [f"Derived (rule: {why.rule.split(';')[0]}): {ctx.label} is "
               f"{state.overall.value}.",
               f"Derived: confidence {state.confidence.value} ("
               + "; ".join(state.confidence.reasons) + ").",
               f"Derived: urgency {state.urgency.value} ({state.urgency.reasons[0]})."]
    if plan.first is not None:
        derived.append(f"Derived: the next-action rules put first: {plan.first.text} "
                       f"{used(*plan.first.evidence[:1])}")
    proposed = [f"Proposed (not a fact, not done): {p.next_action} ({p.explanation})"
                for p in plan.proposals][:3]
    if ctx.pending:
        proposed.append(f"Proposed: {len(ctx.pending)} review item(s) await your approval. "
                        f"{NOT_USED}")
    unresolved = [f"Unresolved: conflict: {c.explanation} {used(*c.evidence)}"
                  for c in state.conflict_list]
    unresolved += [f"Unresolved: stale: {r} {used(e)}"
                   for r, e in zip(state.stale.reasons, state.stale.evidence)]
    missing = ["Missing: " + m for m in state.missing.reasons if state.missing.value]
    answer = (f"For {ctx.label}: {len(ctx.facts) + len(ctx.live())} known item(s) from approved "
              f"evidence, {len(derived)} derived conclusion(s), {len(proposed)} proposal(s), "
              f"{len(unresolved)} unresolved item(s) and {len(missing)} gap(s). Nothing is "
              "assumed: derived lines name their rule, and proposals are not facts.")
    context = known + derived + proposed + unresolved + missing
    context.append("Evidence strength: " + evidence_strength(ctx))
    if scope.note:
        context.insert(0, scope.note)
    actions = ([{"label": "Open project", "target": f"project:{scope.project.id}"}]
               if scope.project else [])
    return _result("answer", answer, context=context, actions=actions,
                   details=why.lines() + ["Derived from approved data when you ask; not "
                                          "stored."], evidence=used.items)


def _when(stamp: Optional[str]) -> Optional[datetime]:
    try:
        moment = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        from datetime import timezone
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def last_review(store) -> Optional[datetime]:
    """When the owner last approved or rejected a Review Queue item (any project). Read-only."""
    times = [_when(i.decided_at) for i in store.queue_items()
             if i.status in ("approved", "rejected") and i.decided_at]
    times = [t for t in times if t is not None]
    return max(times) if times else None


_WORDS = {"complete": "Completed", "approved": "Approved", "start": "Started",
          "defer": "Deferred", "reopen": "Reopened", "pause": "Paused", "resume": "Resumed",
          "edit": "Edited"}


def _since_review(policy, name: str, on: date, context_id: Optional[str]) -> Dict[str, Any]:
    """What changed in a project's approved commitments since your last review decision, and
    what is new and still awaiting review (counted, never used)."""
    scope = _scope(policy, name, context_id, "what changed since the last review in {}?",
                   exact=True, asked="changes since the last review in")
    if not isinstance(scope, _Scope):
        return scope
    last = last_review(policy.store)
    recent = f"what changed recently in {scope.label}?"
    if last is None:
        return _result("answer", "You haven't approved or rejected any review item yet, so "
                       "there is no last review to compare with.",
                       context=[f"For recent changes, ask: {recent}"],
                       options=[{"label": recent, "request": recent}])
    ctx = _context(policy, scope, on)
    refs = _Refs(policy)
    lines = []
    for e in ctx.commitments:
        for h in e.obj.history:
            moment = _when(h.get("at"))
            if moment is not None and moment > last:
                word = _WORDS.get(h.get("action", ""), str(h.get("action", "changed")).capitalize())
                lines.append((moment, f"Known: {word}: {e.obj.title} on {str(h['at'])[:10]} "
                                      f"{refs('commitment', e.obj)}"))
    lines.sort(key=lambda t: t[0], reverse=True)
    new = [e for e in ctx.pending if _when(e.at) is not None and _when(e.at) > last]
    day = last.date().isoformat()
    context = [t[1] for t in lines[:8]]
    if len(lines) > 8:
        context.append(f"... and {len(lines) - 8} more.")
    if new:
        kinds = sorted({e.notes[0] for e in new if e.notes})
        context.append(f"Proposed: {len(new)} new item(s) since then await your review ("
                       + ", ".join(kinds) + f"). {NOT_USED}")
    if lines or new:
        answer = (f"Since your last review decision on {day}: {len(lines)} change(s) to "
                  f"{scope.label}'s approved commitments, and {len(new)} new item(s) awaiting "
                  "review.")
    else:
        answer = (f"Nothing changed in {scope.label}'s approved commitments since your last "
                  f"review decision on {day}, and nothing new awaits review.")
    if scope.note:
        context.insert(0, scope.note)
    actions = ([{"label": "Open project", "target": f"project:{scope.project.id}"}]
               if scope.project else [])
    if new:
        actions.append({"label": "Open review", "target": "view:review"})
    return _result("answer", answer, context=context, actions=actions,
                   details=["Your last review decision is the latest approval or rejection in "
                            "the Review Queue, for any project. Derived when you ask; nothing "
                            "is stored."], evidence=refs.used)


def _capture_request(policy):
    from . import automation as au
    inst = next(i for i in au.instances(policy) if i.type == "capture_screen_once")
    return _proposal(au.preview(policy, inst.id))


def _action_request(policy, verb: str, target: str, context_id: Optional[str]):
    from . import automation as au

    target = re.sub(r"^(the|my|our)\s+", "", target.strip().strip("\"'"))
    every = au.instances(policy)
    pick = None
    if verb in ("open", "show"):
        low = target.lower().removesuffix(" view").strip()
        if "/" in target or "\\" in target or target.startswith(("-", "~", ".")):
            return _refuse("I only open Kaguya views, projects, commitments and "
                           "allowlisted applications by name, never a path or a command.")
        pick = next((i for i in every if i.type == "view.open" and i.target_id == low), None)
        pick = pick or next((i for i in every if i.type == "project.open"
                             and i.target_label.lower() == low), None)
        pick = pick or next((i for i in every if i.type == "open_application"
                             and i.target_id.lower() == low), None)
        if pick is None:
            records = _find_records(policy, target, context_id) or []
            ids = [o.id for kind, o in records if kind == "commitment"]
            hits = [i for i in every if i.type == "commitment.open" and i.target_id in ids]
            pick = hits[0] if len(hits) == 1 else None
        if pick is None:
            return _refuse(f"I can't open \"{target}\": it is not a Kaguya view, a "
                           "project, a commitment, or an application on your allowlist.",
                           context=["Views: " + ", ".join(au.VIEWS),
                                    "Applications open only from your allowlist: "
                                    "kaguya action app list"])
    else:
        type_ = VERB_TYPES[verb]
        kind = au.REGISTRY[type_].target
        if kind == "commitment":
            records = _find_records(policy, target, context_id)
            if records is None:
                return _clarify("Which commitment do you mean?", [])
            ids = [o.id for k, o in records if k == "commitment"]
        else:
            t = context_id if target in ("this", "it", "that") and context_id else target
            ids = [i.target_id for i in every if i.type == type_ and (
                i.target_id.startswith(t.lower()) or t.lower() in i.target_label.lower())]
        hits = [i for i in every if i.type == type_ and i.target_id in ids]
        if len(hits) > 1:
            return _clarify(f"Did you mean {' or '.join(h.target_label for h in hits[:3])}?",
                            [{"label": h.target_label, "request": f"{verb} {h.target_id[:8]}"}
                             for h in hits[:5]])
        pick = hits[0] if hits else None
        if pick is None:
            return _result("answer", f"I can't find anything to {verb} matching \"{target}\" "
                           "in your approved data.", resolved=False)
    return _proposal(au.preview(policy, pick.id))


def _proposal(p: Dict[str, Any]) -> Dict[str, Any]:
    """A grounded action proposal from a preview. Never runs anything."""
    lines = [f"Affects: {p['target']['kind']} {p['target']['label']}",
             *[f"Why: {w}" for w in p["why"]], *p["evidence"],
             ("Reversible: " if p["reversible"] else "Not reversible: ") + p["reversal"],
             f"Confirmation: {p['confirmation']}", f"To run it: {p['command']}"]
    lines += [f"Cannot run now: {x}" for x in p["problems"]]
    answer = (f"Proposed, not done: {p['intent']} Nothing happens until you run it and "
              "confirm." if p["ok"] or p["problems"] == [] else
              f"Proposed, but it cannot run now: {p['intent']}")
    out = _result("action_proposal", answer, context=lines,
                  details=["Ask never carries out an action from text; the command above "
                           "shows its preview and asks you to confirm."],
                  actions=[{"label": "Preview", "target": f"action:{p['id']}"}])
    out["proposal"] = p
    return out


# --- secretary: I'm back, what did I miss, what needs my attention, focus now -----------------

def _secretary(policy, intent: str, on: date) -> Dict[str, Any]:
    """Read-only: evaluates stored data; records nothing, not even 'shown'."""
    from . import initiative as ini

    now = ini.local_now()
    if on != now.date():
        now = now.replace(year=on.year, month=on.month, day=on.day)
    ev = ini.evaluate(policy, now, today_only=False)
    used = _Used()
    since = ev.since[:10]
    periods = ini.mode_off_periods(policy.store, datetime.fromisoformat(ev.since), now)
    observed = [("Secretary Mode was off " + ", ".join(
        f"from {a[:16].replace('T', ' ')} to {b[:16].replace('T', ' ') if b else 'now'}"
        for a, b in periods) + ".") if periods
        else f"Secretary Mode stayed on since {since}.", ini.NOTHING_OBSERVED]

    def line(i):
        return f"{i.message} ({i.urgency}): {i.reason} {used(*i.evidence[:1])}".rstrip()

    attention = ev.surfaced
    changes = [i for i in ev.surfaced + ev.open_shown
               if i.type in ("source_changed", "newly_approved", "priority_change")]
    if intent == "focus_now":
        b = ini.brief(policy, ev, on)
        f = b["focus"]
        if f is None:
            answer = "Nothing you can act on now needs focus."
        else:
            if ev.focus_element is not None:
                used(ev.focus_element)
            answer = f"Focus on {f['title']} now: {f['next_action']} {f['ref'] or ''}".rstrip() + "."
        context = [f"Why: {f['reason']}"] if f else []
        context += [f"Then: {line(i)}" for i in attention[:3]
                    if not f or i.id != f.get("initiative")][:2]
    elif intent == "attention":
        answer = (f"{len(attention)} thing(s) need your attention" +
                  (f". First: {line(attention[0])}" if attention else "."))
        context = [line(i) for i in attention[1:5]]
    else:
        answer = (("Welcome back. " if intent == "back" else "")
                  + f"Since {since}: {len(changes)} meaningful change(s), "
                  f"{len(attention)} thing(s) need your attention.")
        context = [f"Changed: {line(i)}" for i in changes[:4]]
        context += [f"Attention: {line(i)}" for i in attention[:3] if i not in changes]
    if ev.open_shown:
        context.append(f"{len(ev.open_shown)} shown earlier and unchanged; not repeated.")
    if ev.suppressed:
        context.append(f"{len(ev.suppressed)} you acknowledged, snoozed or dismissed.")
    context += observed
    details = ["Derived from approved, stored data when you ask; nothing was recorded or "
               "changed. Details: kaguya secretary preview"]
    return _result("answer", answer, context=context, details=details, evidence=used.items)


def _defer(policy, target: str, on: date, context_id: Optional[str]) -> Dict[str, Any]:
    records = _find_records(policy, target, context_id)
    if records is None:
        return _clarify("Which commitment do you mean?", [])
    found = [c for kind, c in records if kind == "commitment" and c.state != S.DELETED]
    if not found:
        return _result("answer", f"I can't find an approved commitment matching \"{target}\".",
                       context=["Name it by id or title: kaguya commitments"], resolved=False)
    if len(found) > 1:
        return _clarify(f"Did you mean {' or '.join(c.title for c in found[:3])}?",
                        [{"label": c.title, "request": f"what happens if I defer {c.id[:8]}?"}
                         for c in found[:5]])
    c = found[0]
    projects = [p for p in ProjectBook(policy).list() if c.source_id in p.source_ids]
    scope = (_Scope(projects[0].name, list(projects[0].source_ids), projects[0]) if projects
             else _Scope(f"source of {c.title}", [c.source_id]))
    ctx = _context(policy, scope, on)
    result = if_deferred(ctx, c.id)
    if not result["found"]:
        why = "; ".join(x["reason"] for x in ctx.excluded if x["id"] == c.id)
        return _result("answer", f"{c.title} is not in the approved context ("
                       + (why or "not from an approved source of this project")
                       + "), so I can't say what deferring it would change.")
    used = _Used()
    e = result["element"]
    answer = (f"If you defer {c.title} {used(e)}: " + "; ".join(result["consequences"]) + ".")
    context = [f"To defer: {result['command']}"] if result.get("command") else []
    context.append("I don't predict how the work will go; these are only the direct effects "
                   "on the approved plan.")
    used(*[d for d in result.get("dependents", [])])
    if result.get("after_first") is not None:
        used(*result["after_first"].evidence[:1])
    return _result("answer", answer, context=context,
                   details=["Worked out on a copy; nothing was changed."], evidence=used.items)


def _uncertain_answer(ctx, state, used):
    c = state.confidence
    answer = f"Confidence in {ctx.label}'s state is {c.value}: " + "; ".join(c.reasons) + "."
    context = []
    if state.status.evidence:
        context.append(f"Status evidence: {state.status.value} {used(*state.status.evidence)}")
    context += ["Missing: " + m for m in state.missing.reasons if state.missing.value]
    for r, e in zip(state.stale.reasons, state.stale.evidence):
        context.append(f"Stale: {r} {used(e)}")
    for conflict in state.conflict_list:
        context.append(f"Conflict: {conflict.explanation} {used(*conflict.evidence)}")
    if len(context) <= 1:
        context.append("Nothing is missing, stale or conflicting in the approved evidence.")
    from .reasoning import _confidence_changes, explain_state
    raise_ = _confidence_changes(ctx, state)
    if raise_:
        context.append("To raise confidence: " + "; ".join(raise_) + ".")
    return answer, context, explain_state(ctx, state).lines()


def _conflicts_answer(ctx, state, used):
    statuses = ctx.facts_of(C.STATUS)
    versions = {(e.source_id, e.path, e.version) for e in statuses}
    checked = (f"Checked {len(statuses)} active status fact(s) from {len(versions)} file "
               "version(s). Only status facts are compared; other facts are not.")
    if not state.conflict_list:
        return (f"No conflicts found among the approved status facts for {ctx.label}.",
                [checked] + [f"Checked: {e.obj.text} {used(e)}" for e in statuses], [])
    first = state.conflict_list[0]
    answer = (f"{len(state.conflict_list)} conflict(s) for {ctx.label}. {first.explanation}: "
              + "; ".join(f"{e.obj.text} {used(e)}" for e in first.evidence) + ".")
    context = [f"Conflict: {c.explanation}: " + "; ".join(f"{e.obj.text} {used(e)}"
                                                         for e in c.evidence)
               for c in state.conflict_list[1:]]
    context += [checked, "Kaguya does not pick a winner: retire the fact that is no longer "
                         "true (kaguya fact retire ID --reason TEXT)."]
    return answer, context, []


# --- where did this come from? -------------------------------------------------------------

def _find_records(policy, target: str, context_id: Optional[str]):
    target = re.sub(r"^(the|my|our)\s+", "", target.strip().strip("\"'"))
    if target in ("this", "that", "it", "this commitment", "this fact", "that fact"):
        if not context_id:
            return None
        target = context_id
    facts = policy.store.facts()
    commitments = [c for c in policy.store.commitments()]
    by_id = ([("fact", f) for f in facts if f.id == target]
             + [("commitment", c) for c in commitments if c.id == target])
    if not by_id and len(target) >= 4 and re.fullmatch(r"[0-9a-f-]+", target):
        by_id = ([("fact", f) for f in facts if f.id.startswith(target)]
                 + [("commitment", c) for c in commitments if c.id.startswith(target)])
    if by_id:
        return by_id
    words = target.lower()
    return ([("fact", f) for f in facts if f.state == FactState.ACTIVE and words in f.text.lower()]
            + [("commitment", c) for c in commitments
               if c.state != S.DELETED and words in c.title.lower()])


def _provenance(policy, target: str, context_id: Optional[str]) -> Dict[str, Any]:
    found = _find_records(policy, target, context_id)
    if found is None:
        return _clarify("Where did what come from? Open a commitment, or name a fact or "
                        "commitment by id or words.", [])
    if not found:
        return _result("answer", f"I have no approved fact or commitment matching \"{target}\".",
                       context=["I only answer from approved facts and commitments; "
                                "I won't guess a source."])
    if len(found) > 1:
        return _clarify("Which one do you mean?",
                        [{"label": f"{(o.text if k == 'fact' else o.title) or k} ({o.id[:8]})",
                          "request": f"where did {o.id[:8]} come from?"} for k, o in found[:5]])
    kind, obj = found[0]
    refs = _Refs(policy)
    if kind == "fact" and obj.state == FactState.DELETED:
        return _result("answer",
                       f"Fact {obj.id[:8]} was deleted by you on {str(obj.deleted_at)[:10]}. "
                       "Its excerpt and source line are not kept.",
                       context=[f"It was a {obj.category} fact, approved "
                                f"{str(obj.approved_at)[:10]}, detected by rule {obj.rule}."])
    if kind == "commitment" and obj.state == S.DELETED:
        return _result("answer", f"Commitment {obj.id[:8]} was deleted; its source is not kept.")
    r = refs(kind, obj)
    e = refs.used[-1]
    if kind == "fact":
        where = f"{obj.source_path} line {obj.line}"
        answer = (f"From {where}: a {obj.category} fact you approved on "
                  f"{str(obj.approved_at)[:10]}. {r}")
        context = [f"Detected by rule {obj.rule} (confidence {obj.confidence}); no model was "
                   "used and the line was not rewritten."]
        details = [f"Excerpt: {obj.excerpt.strip()}",
                   f"File version: sha256 {obj.source_hash[:12]}",
                   f"Source id: {obj.source_id[:8]}"]
        if obj.state == FactState.RETIRED:
            context.append(f"You retired it: {obj.retired_reason}")
    else:
        if obj.source_path:
            answer = (f"From {obj.source_path} line {obj.line}: a commitment "
                      f"{'you approved on ' + str(obj.approved_at)[:10] if obj.is_approved else 'not approved'}. {r}")
            context = [f"Detected by rule {obj.rule}." if obj.rule else "Added by you."]
            details = [f"Excerpt: {(obj.source_text or '').strip()}"]
        else:
            answer = f"{obj.title} has no source line: it was added by you. {r}"
            context, details = [], []
    if e["notes"]:
        context.append("Note: " + "; ".join(e["notes"]) + ".")
    actions = ([{"label": "Open this commitment", "target": f"commitment:{obj.id}"}]
               if kind == "commitment" else [])
    return _result("answer", answer, context=context, details=details, actions=actions,
                   evidence=refs.used)


# --- explain ---------------------------------------------------------------------------------

def _match_commitments(policy, ref_: str) -> List[Commitment]:
    ref_ = ref_.strip().strip("\"'")
    live = CommitmentBook(policy).list([S.OPEN, S.IN_PROGRESS, S.DEFERRED, S.COMPLETED])
    by_id = [c for c in live if c.id == ref_ or (len(ref_) >= 4 and c.id.startswith(ref_))]
    if by_id:
        return by_id
    words = ref_.lower()
    return [c for c in live if words and words in c.title.lower()]


def _exact_commitments(policy, ref_: str) -> List[Commitment]:
    """Commitments named by their id (or an id prefix of 4+ characters) or their whole title."""
    ref_ = ref_.strip().strip("\"'")
    live = CommitmentBook(policy).list([S.OPEN, S.IN_PROGRESS, S.DEFERRED, S.COMPLETED])
    by_id = [c for c in live if c.id == ref_ or (len(ref_) >= 4 and c.id.startswith(ref_))]
    return by_id or [c for c in live if ref_ and c.title.strip().lower() == ref_.lower()]


def _explain(policy, ref_: str, context_id: Optional[str], on: date) -> Dict[str, Any]:
    ref_ = re.sub(r"^(this|that|it)$", "", ref_.strip())
    if not ref_:
        if not context_id:
            return _clarify("Which commitment? Open one, or name it by title or id.", [])
        ref_ = context_id
    matches = _match_commitments(policy, ref_)
    if not matches:
        return _result("answer", f"I can't find a commitment matching \"{ref_}\".",
                       context=["Try its 8-character id from the Commitments view."],
                       resolved=False)
    if len(matches) > 1:
        return _clarify("Which one do you mean?",
                        [{"label": f"{c.title} ({c.id[:8]})", "request": f"explain {c.id[:8]}"}
                         for c in matches[:5]])
    c = matches[0]
    refs = _Refs(policy)
    r = refs("commitment", c)
    d = views.detail(policy, "commitment", c.id, on)
    pr = d["priority"]
    if pr:
        answer = (f"{c.title} is {pr['band']} priority: {pr['urgency']}, importance "
                  f"{pr['importance']}. Next: {c.next_action}. {r}")
        context = pr["reasons"][1:]
    else:
        answer = f"{c.title} is {c.state.replace('_', ' ')}; it is not ranked. {r}"
        context = []
    prov = d["provenance"] or {}
    details = [f"From {prov.get('file')}:{prov.get('line')}: {prov.get('source_text')}",
               f"Detected by rule {prov.get('rule')}; approved {str(prov.get('approved_at'))[:10]}"]
    details += [f"{h['at'][:10]} {h['action']}" for h in d["history"][-3:]]
    return _result("answer", answer, context=context, details=details,
                   actions=[{"label": a["label"], "target": f"action:{c.id}:{a['action']}"}
                            for a in d["actions"][:4]],
                   evidence=refs.used)
