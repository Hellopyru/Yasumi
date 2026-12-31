"""Message processor — the front gate every prompt passes through.

Before Yasumi acts, this reads the request and decides FIVE things:

  1. mode        — is this an EXTERNAL action (do something in the world: play a
                   video, send a DM, open an app) or an INTERNAL query (answer/
                   look something up), or just conversational?
  2. branch      — which handler owns it (media, messaging, web_lookup, file,
                   system, app_control, math, automation, answer, …); every
                   branch has its own logic and its own idea of "done".
  3. external    — does it change something outside Yasumi? (drives the
                   verify-it-happened contract)
  4. feasible    — can Yasumi actually do this with the tools it has? If a
                   requested action maps to no capability, say so honestly
                   instead of pretending.
  5. contract    — what proves the task is COMPLETE (which tool must have run,
                   or that a grounded answer was produced).

The hard part is polysemy: the same word means different things by sentence
frame. "play a youtube video" is an imperative → EXTERNAL media action. "who
plays against Real Madrid this season" is a question → INTERNAL lookup; the
word "plays" there is not a command. The processor resolves this by reading
the grammatical frame (interrogative vs imperative), not just keywords.

Pure and deterministic. It produces a decision; core/yasumi acts on it (emits
it to the UI, injects the completion contract, and lets the reflection engine
confirm an external action actually ran).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from core import semantics

# a leading question word or a trailing "?" makes the whole request a QUERY,
# which suppresses the action sense of any command word inside it
_QUESTION_LEAD = re.compile(
    r"^\s*(?:who|whom|whose|what|what's|whats|when|where|why|how|how's|"
    r"which|is|are|was|were|am|do|does|did|can|could|should|would|will|"
    r"has|have|had|may|might|tell me (?:who|what|when|where|why|how|which))"
    r"\b", re.I)
# live / time-sensitive / specific-fact questions want the web, not stale
# model memory (reuses the same signal family as the grounding pre-route)
_NEEDS_WEB = re.compile(
    r"\b(latest|current|today|tonight|this (?:season|week|month|year)|"
    r"last (?:season|week|month|year|night|concert|game|match|episode)|"
    r"right now|recent|now|score|scores|standings?|fixtures?|results?|"
    r"who won|who plays?|who is playing|playing against|versus|vs\.?|"
    r"price|cost|worth|stock|weather|forecast|temperature|news|"
    r"release date|when (?:is|was|does|did|will)|how many|population|"
    r"championship|league|match|game|schedule|"
    # specific-attribution questions a small model won't reliably know →
    # a lookup beats a confident guess
    r"who (?:invented|founded|discovered|created|opened|built|wrote|"
    r"directed|designed|starred|owns|made|developed)|the first\b|"
    r"the (?:biggest|tallest|largest|richest|fastest|oldest|newest))\b",
    re.I)


@dataclass
class Branch:
    name: str
    external: bool
    tools: Tuple[str, ...]
    note: str


# every branch and its completion logic. `tools` are the concrete registered
# tools that PROVE the task happened (empty = a produced answer is enough).
BRANCHES: Dict[str, Branch] = {
    "media": Branch(
        "media", True, ("play_youtube", "play_spotify", "play_apple_music",
                        "apple_music_control", "play_media",
                        "media_control", "get_current_song", "open_url", "open_in_chrome"),
        "This is an EXTERNAL media action — call play_apple_music / play_spotify / apple_music_control / get_current_song / media tool. "
        "Do not just guess or search the web when a local media tool is available."),
    "messaging": Branch(
        "messaging", True, ("send_message", "compose_email", "instagram_dm"),
        "This is an EXTERNAL messaging action — call the matching send tool. "
        "Never claim a message was sent unless the tool ran."),
    "app_search": Branch(
        "app_search", True, ("app_search",),
        "This is an EXTERNAL in-app search — call app_search to actually run "
        "the search in the app."),
    "file_code": Branch(
        "file_code", True, ("write_file", "create_document", "run_cpp"),
        "This is an EXTERNAL file/code action — call write_file/create_document "
        "with the COMPLETE content. Writing code in chat does not create it."),
    "system_data": Branch(
        "system_data", True, ("run_powershell", "run_shell", "run_python", "read_file", "list_folder"),
        "This is an EXTERNAL system action — call the run tool or file reading tools (read_file, list_folder) "
        "to explore, read files, or check directories. Verify its result before reporting success."),
    "app_control": Branch(
        "app_control", True, ("open_app", "quit_app", "open_url", "open_path",
                             "set_volume", "media_control", "apple_music_control", "set_system_setting",
                             "take_screenshot", "sleep_display", "run_applescript"),
        "This is an EXTERNAL OS action — call the matching control tool, open paths, or script the app UI with AppleScript."),
    "automation": Branch(
        "automation", True, ("autonomous_agent",),
        "This is a MULTI-STEP EXTERNAL automation — use autonomous_agent (or "
        "sequence the tools yourself), and verify each step."),
    "web_lookup": Branch(
        "web_lookup", False, ("answer_online", "web_search", "read_webpage"),
        "This is an INTERNAL query for current/specific facts — look it up with "
        "answer_online and answer from the result, not from memory."),
    "math": Branch(
        "math", False, ("calculate",),
        "This is an INTERNAL calculation — use the calculate tool for exact "
        "arithmetic."),
    "answer": Branch(
        "answer", False, (),
        "This is an INTERNAL question — answer it directly and correctly."),
    "translation": Branch(
        "translation", False, (),
        "This is an INTERNAL translation request. You must output the strictly formatted JSON translation block.\n"
        "- Format exactly like this:\n"
        "  ```translation\n"
        "  {\n"
        "    \"source_lang\": \"English\",\n"
        "    \"target_lang\": \"Hindi\",\n"
        "    \"source_text\": \"Hello, how are you?\",\n"
        "    \"target_text\": \"नमस्ते, आप कैसे हैं?\"\n"
        "  }\n"
        "  ```\n"
        "- Only output the ````translation` block, no surrounding text."),
    "conversational": Branch(
        "conversational", False, (),
        "This is small talk — reply naturally; no tools needed."),
}

# imperative command-word → branch. Checked ONLY when the request is not a
# question (an interrogative frame suppresses the action sense).
_IMPERATIVE: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"\b(?:play|pause|resume|stop|skip|unpause|put on|queue|seek|jump)\b"
                r"[^?]*\b(?:song|track|music|video|playlist|album|episode|"
                r"movie|show|artist|lyrics?|on youtube|on spotify|on apple music|in music app|in apple music)\b"
                r"|\b(?:play|put on|queue)\b"
                # bare transport controls ("pause", "skip", "next track") are
                # media actions even with no object named
                r"|^\s*(?:pause|resume|unpause|skip|next|previous|prev|stop)"
                r"\s*(?:it|this|that|track|song|playback)?\s*[.!]?\s*$",
                re.I), "media"),
    (re.compile(r"\b(?:dm|message|msg|text|email|e-mail|whatsapp|imessage|"
                r"reply|compose|send)\b", re.I), "messaging"),
    (re.compile(r"\bsearch\b[^?]*\b(?:on|in)\s+(?:instagram|insta|ig|whatsapp|"
                r"gmail|e-?mail|inbox)\b|\bfind\b[^?]*\bon\s+(?:instagram|"
                r"whatsapp)\b", re.I), "app_search"),
    (re.compile(r"\b(?:automate|autonomously|do all of|handle everything|"
                r"take care of all)\b", re.I), "automation"),
    (re.compile(r"\b(?:write|create|make|build|generate|save|draft|export)\b"
                r"[^?]*"
                r"\b(?:file|document|docx|essay|report|letter|code|script|"
                r"html|css|javascript|python|webpage|website|app|game|"
                r"program|\.py|\.html|\.js"
                # a named output ("save the comparison/summary/list/notes")
                r"|comparison|summary|analysis|notes?|list|table|results?)\b"
                # …or any explicit filename with an extension
                r"|\b(?:save|write|export)\b[^?]{0,40}\b[\w-]+\.[A-Za-z0-9]{1,5}\b",
                re.I), "file_code"),
    (re.compile(r"\b(?:powershell|pwsh)\b|\b(?:organi[sz]e|rename|move|copy|"
                r"delete|sort|backup|compress|read|view|list|browse|explore|check)\b[^?]*\b(?:files?|folder|dir|directory|"
                r"downloads?|photos?|documents?)\b", re.I), "system_data"),
    (re.compile(r"\b(?:open|launch|quit|close|start|browse|navigate|explore|script|control)\b[^?]*\b(?:app|spotify|"
                r"chrome|safari|finder|notes|mail|settings|music|calculator|"
                r"terminal|whatsapp|instagram|tools?|games?)\b"
                r"|\b(?:set|change|turn (?:up|down|on|off)|mute|unmute)\b"
                r"[^?]*\b(?:volume|brightness|wifi|bluetooth|dark mode|"
                r"do not disturb)\b"
                r"|\b(?:take|grab)\b[^?]*\bscreenshot\b"
                r"|\b(?:open|launch|quit|close)\b", re.I), "app_control"),
    (re.compile(r"\b(?:calculate|compute|solve|what(?:'s| is)\s+\d)\b"
                r"|\d+\s*[-+*/x]\s*\d+", re.I), "math"),
    (re.compile(r"\b(?:search|find|look\s*up|google|research|check)\b", re.I),
     "web_lookup"),
    (re.compile(r"\b(?:translate|translation)\b", re.I),
     "translation"),
    (re.compile(r"\b(?:tell\s+(?:me\s+)?a\s+joke|joke)\b", re.I),
     "conversational"),
]

_SMALLTALK = re.compile(
    r"^\s*(?:hi|hey|hello|yo|sup|howdy|thanks?|thank you|thx|ok(?:ay)?|"
    r"cool|nice|great|good (?:morning|afternoon|evening|night)|how are you|"
    r"how's it going|what's up|whats up|lol|haha|bye|goodbye|see ya)\b",
    re.I)


@dataclass
class ProcessDecision:
    prompt: str
    mode: str
    branch: str
    external: bool
    feasible: bool
    reason: str
    command_word: str
    contract: str
    required_tools: Tuple[str, ...]
    entities: List[str] = field(default_factory=list)
    interrogative: bool = False
    steps: List["Step"] = field(default_factory=list)
    # the token-level parse computed here, exposed so callers reuse it instead
    # of re-parsing the same prompt a second time in the same turn
    understanding: Any = None

    @property
    def compound(self) -> bool:
        return len(self.steps) > 1

    def to_dict(self) -> Dict[str, Any]:
        return {"mode": self.mode, "branch": self.branch,
                "external": self.external, "feasible": self.feasible,
                "reason": self.reason, "command_word": self.command_word,
                "required_tools": list(self.required_tools),
                "entities": self.entities,
                "steps": [{"n": s.index, "task": s.text, "branch": s.branch,
                           "external": s.external, "how": s.how()}
                          for s in self.steps]}

    def plan_text(self) -> str:
        """The tasks to perform and how — one line each, in order."""
        return "\n".join("  %d. %s  →  %s" % (s.index, s.text, s.how())
                         for s in self.steps)

    def note(self) -> str:
        b = BRANCHES.get(self.branch)
        lines = [b.note] if b else []
        # A compound request must name EVERY task, or the model completes the
        # first one and stops — the "…and also X" that silently vanishes.
        if self.compound:
            lines.append("This request contains %d separate tasks. Do ALL of "
                         "them, in order:\n%s\nA reply that completes only "
                         "the first is incomplete."
                         % (len(self.steps), self.plan_text()))
        if not self.feasible:
            lines.append("FEASIBILITY: %s — if you cannot do it, tell the user "
                         "honestly and suggest the closest thing you CAN do; "
                         "do not pretend it was done." % self.reason)
        elif self.external and self.required_tools:
            lines.append("COMPLETION: the task is only DONE when these tools "
                         "have actually run and their results confirm "
                         "success: %s." % ", ".join(self.required_tools))
            
        lines.append("CODESTAR LOGIC CONSTRAINTS: Think before you speak. If the user only asked to OPEN something, ONLY open it. Do not play media, navigate, or assume other actions unless explicitly stated in the prompt.")
                         
        return "REQUEST ANALYSIS — %s / %s:\n- %s" % (
            self.mode, self.branch, "\n- ".join(lines)) if lines else ""


# Questions about the user's OWN data/device are never web lookups, even when
# they carry a time word ("who texted me last week"). The web cannot answer
# them; they belong to local history/device tools or a direct answer.
_PERSONAL = re.compile(
    r"\b(?:my|me|mine|i)\b[^.?!]{0,40}\b(?:texted|messaged|emailed|called|"
    r"sent|wrote|said|asked|told|listening|listning|playing|song|music|track|spotify)\b"
    r"|\b(?:who|what|when)\b[^.?!]{0,30}\b(?:texted|messaged|emailed|called|"
    r"dm'?d|pinged|playing|song|music|track|spotify|listening|listning)\b"
    r"|\bmy\s+(?:mac|computer|laptop|battery|disk|files?|folders?|desktop|"
    r"downloads|screen|volume|clipboard|documents|photos|music|calendar|"
    r"inbox|messages|contacts|history|settings|spotify)\b", re.I)


# Imperative in form, informational in intent. "Explain how email works" is
# not an instruction to send email — it asks ABOUT the concept. Without this,
# the imperative path matched the noun ("email") and classified a request for
# an explanation as an external messaging action.
_EXPLANATORY = re.compile(
    r"^\s*(?:please\s+)?(?:explain|describe|define|clarify|summari[sz]e|"
    r"tell\s+me\s+about|teach\s+me\s+about|walk\s+me\s+through|"
    r"help\s+me\s+understand|what'?s\s+the\s+(?:meaning|difference|point)|"
    r"give\s+me\s+(?:an?\s+)?(?:overview|summary|explanation)|"
    r"compare\s+(?!.*\b(?:and\s+(?:save|write|email|send|dm))\b))\b", re.I)


def _is_question(prompt: str) -> bool:
    p = (prompt or "").strip()
    return (bool(_QUESTION_LEAD.search(p)) or p.endswith("?")
            or bool(_EXPLANATORY.match(p)))


def _imperative_branch(prompt: str) -> str:
    for rx, branch in _IMPERATIVE:
        if rx.search(prompt):
            return branch
    return "answer"


_MEDIA_QUERY = re.compile(r"\b(song|music|track|spotify|playing|listening|listning|apple music)\b", re.I)


def _branch_of(segment: str) -> str:
    """Branch for ONE clause, using the same frame rules as a whole prompt."""
    seg = (segment or "").strip()
    if not seg:
        return "answer"
    if _SMALLTALK.match(seg) and not _is_question(seg):
        return "conversational"
    if _is_question(seg):
        if _MEDIA_QUERY.search(seg):
            return "media"
        return ("web_lookup"
                if _NEEDS_WEB.search(seg) and not _PERSONAL.search(seg)
                else "answer")
    return _imperative_branch(seg)


@dataclass
class Step:
    """One actionable task inside a request: what to do and how."""
    index: int
    text: str
    branch: str
    external: bool
    tools: Tuple[str, ...]

    def how(self) -> str:
        if self.tools:
            return "call %s" % " or ".join(self.tools[:3])
        return "answer directly (no tool)"


def plan_steps(prompt: str) -> List[Step]:
    """Split a compound request into its individual tasks and classify each.

    A single branch cannot describe "research 3 laptops, compare them, and
    save the comparison" — that is a lookup, then reasoning, then a file
    write. Classifying only the whole string picked ONE of those and scoped
    the toolset to it, which made the remaining steps physically impossible
    to perform. Each clause now gets its own branch, tools and external flag.
    """
    from core import cognition
    try:
        parts = cognition._split_clauses(prompt)
    except Exception:
        parts = []
    if len(parts) < 2:
        parts = [prompt]
    steps: List[Step] = []
    for i, seg in enumerate(parts, 1):
        b = _branch_of(seg)
        br = BRANCHES[b]
        steps.append(Step(i, seg.strip()[:120], b, br.external, br.tools))
    return steps


def process(prompt: str, tools: Optional[Set[str]] = None,
            online: bool = True) -> ProcessDecision:
    prompt = (prompt or "").strip()
    tools = tools or set()
    u = semantics.understand(prompt)
    entities = [t for t, _ in u.entities]
    interrog = _is_question(prompt)

    if _SMALLTALK.match(prompt) and not u.actions and not interrog:
        branch = "conversational"
    elif interrog:
        # a question is INTERNAL — the action sense of any word is suppressed.
        # "who plays against real madrid" → web_lookup, not media.
        # But a question about the user's OWN data ("who texted me last week")
        # is not answerable from the web no matter what time words it carries.
        if _MEDIA_QUERY.search(prompt):
            branch = "media"
        else:
            branch = ("web_lookup"
                      if _NEEDS_WEB.search(prompt) and not _PERSONAL.search(prompt)
                      else "answer")
    else:
        branch = _imperative_branch(prompt)

    # A compound request holds several tasks with different needs. The
    # whole-prompt branch above is the PRIMARY one; the steps below carry the
    # rest, and the union drives mode/tools so no task is left unexecutable.
    steps = plan_steps(prompt)
    if len(steps) > 1:
        # the governing branch is the first EXTERNAL step if there is one —
        # a request that acts on the world is an action, whatever else it does
        ext = [s for s in steps if s.external]
        if ext and not BRANCHES[branch].external:
            branch = ext[0].branch

    b = BRANCHES[branch]
    command_word = u.actions[0] if u.actions else (
        "" if branch in ("answer", "conversational", "web_lookup") else branch)
    any_external = b.external or any(s.external for s in steps)
    mode = ("conversational" if branch == "conversational" and not any_external
            else "external_action" if any_external else "internal_query")

    feasible, reason = _feasible(b, tools, online, interrog)

    contract = ("run one of: " + ", ".join(b.tools)) if (b.external and b.tools) \
        else ("produce a correct, grounded answer" if branch == "web_lookup"
              else "produce a correct answer")

    # required_tools is the UNION across every task, so tool scoping can
    # never strand a later step without the tool it needs
    all_tools = tuple(dict.fromkeys(
        list(b.tools) + [t for s in steps for t in s.tools]))

    return ProcessDecision(
        prompt=prompt, mode=mode, branch=branch, external=any_external,
        feasible=feasible, reason=reason, command_word=command_word,
        contract=contract, required_tools=all_tools, entities=entities,
        interrogative=interrog, steps=steps, understanding=u)


# Tools every branch keeps available regardless of scoping — cheap, and the
# ones a turn most often needs unexpectedly.
_CORE_TOOLS = ("calculate", "current_time", "answer_online", "web_search")


def scope_tools(decision: "ProcessDecision", all_schemas: List[Dict[str, Any]]
                ) -> List[Dict[str, Any]]:
    """Return only the tool schemas this request could plausibly need.

    The full toolset is ~4,900 tokens of prompt on EVERY turn — about 59% of
    the base prompt — and a settled-knowledge question uses none of it. Since
    the branch already says what the request is, we send just that branch's
    tools plus a small core. Prefill drops accordingly, which is pure latency.

    Safety: this only ever narrows the FIRST pass. If the reflection engine
    later finds a tool should have run, respond() retries with the complete
    toolset, so nothing is permanently unreachable.
    """
    if decision is None:
        return all_schemas
    # pure small talk genuinely needs nothing — the historical "smalltalk fast
    # path", restored and now driven by the classifier instead of a regex
    if decision.branch == "conversational":
        return []
    # a settled-knowledge question keeps only the cheap core as an escape
    # hatch (arithmetic the math router missed, a fact worth checking) —
    # still drops ~90% of the schema prompt
    if decision.branch == "answer":
        keep = set(_CORE_TOOLS)
    else:
        keep = set(decision.required_tools) | set(_CORE_TOOLS)
    scoped = [s for s in all_schemas if s["function"]["name"] in keep]
    # never hand back an empty toolset for a branch that needs one
    return scoped or all_schemas


def _feasible(b: Branch, tools: Set[str], online: bool,
              interrog: bool) -> Tuple[bool, str]:
    # internal answer / conversation: always doable
    if not b.external and not b.tools:
        return True, "answerable directly"
    # web lookup needs connectivity
    if b.name == "web_lookup":
        if online:
            return True, "online — can look it up"
        return (True, "offline — will answer from what I know, but can't fetch "
                "live data")
    # an external action is feasible only if a satisfying tool is registered
    # and (when we know the toolset) enabled
    if tools:
        if any(t in tools for t in b.tools):
            return True, "a matching tool is available"
        return (False, "no tool for this action is available on this Mac "
                "(branch %s needs one of: %s)" % (b.name, ", ".join(b.tools)))
    # toolset unknown → assume the standard tools exist
    return True, "assuming the standard tools are available"
