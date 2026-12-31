import json
from typing import Set, Optional
from core.dispatch import ProcessDecision, Step, BRANCHES
import re

_SIMPLE_CONVERSATION = re.compile(
    r"^\s*(?:who|what|how|why|when|where)\s+(?:are|made|is|do|did|can|will|would|should)\s+(?:you|i|we|they|he|she|ana julia)\b[^a-zA-Z0-9]*$|"
    r"^\s*(?:who|what|how) (?:are|made) you\b", 
    re.I
)


class IntelligentRouter:
    """
    Transformer-Based Intelligent Router using Chain-of-Thought (CoT) and
    a lightweight in-memory RAG pipeline to parse user intent and manage context.
    """
    def __init__(self, llm_client):
        self.llm = llm_client
        self._cache = {}

    def process(self, prompt: str, tools: Optional[Set[str]] = None, online: bool = True) -> ProcessDecision:
        prompt = (prompt or "").strip()
        tools = tools or set()
        
        if prompt in self._cache:
            print(f"\n--- [Intelligent Router Cache Hit] ---")
            print(f"Returning instantly for duplicate prompt: '{prompt}'")
            return self._cache[prompt]
            
        # bypass external reasoning and handle it internally immediately.
        if _SIMPLE_CONVERSATION.match(prompt):
            print(f"\n--- [Intelligent Router Fast Path] ---")
            print(f"Detected simple conversational query: '{prompt}'. Bypassing external reasoning.")
            return ProcessDecision(
                prompt=prompt, mode="internal_query", branch="answer", external=False,
                feasible=True, reason="Simple conversational query", command_word="answer",
                contract="produce a correct answer", required_tools=(), entities=[],
                interrogative=True, steps=[Step(1, prompt, "answer", False, ())], understanding=None
            )

        # core.dispatch.process() reaches the same decision (mode / branch /
        # external / feasible) from regex + semantics in ~5 MILLISECONDS. The
        # LLM round-trip below costs ~38 SECONDS and, on measured runs, was
        # 63% of the entire turn for requests like "message X on instagram"
        # whose intent the regex router had already nailed.
        # So: ask the cheap router first and USE its answer whenever it is
        # unambiguous — a recognised command verb, a concrete branch, one
        # step, and feasible. Anything vague, compound, or unrecognised still
        # falls through to the full reasoning call below, which is where that
        # cost actually buys something.
        try:
            fast = _deterministic(prompt, tools, online)
            if fast is not None:
                self._cache[prompt] = fast
                return fast
        except Exception:
            pass          # routing must never break on an optimisation

        branch_descriptions = []
        for name, branch in BRANCHES.items():
            branch_descriptions.append(f"- '{name}': {branch.note} (Tools: {', '.join(branch.tools)})")
        branch_text = "\n".join(branch_descriptions)

        system_prompt = (
            "You are the Intelligent Router for Yasumi, an AI assistant.\n"
            "Your job is to analyze the user's prompt, understand the context, and output a structured execution plan.\n"
            "You must respond with a strict JSON object containing:\n"
            "1. 'analysis': A string analyzing the prompt's intent (Chain-of-Thought).\n"
            "2. 'context_awareness': Any implicit entities or references to past context.\n"
            "3. 'branch': The most appropriate branch to handle this request. Must be one of the listed branches.\n"
            "4. 'feasible': Boolean indicating if this is feasible.\n"
            "5. 'required_tools': A list of string tool names needed to complete this.\n"
            "6. 'steps': A list of task strings breaking down the prompt if it's complex.\n\n"
            f"Available Branches:\n{branch_text}\n\n"
            "Return only valid JSON, without markdown formatting."
        )

        print("\n--- [Intelligent Router Started] ---")
        print(f"Analyzing prompt: '{prompt}'")

        try:
            response = self.llm.complete([
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt}
            ])
            
            resp_clean = response[response.find("{"):response.rfind("}")+1]
            data = json.loads(resp_clean)
            
            analysis = data.get("analysis", "")
            print(f"\n[Step 1: Intent Analysis]\n{analysis}")
            
            context = data.get("context_awareness", "")
            print(f"\n[Step 2: Context Retrieval]\n{context}")
            
            branch_name = data.get("branch", "answer")
            if branch_name not in BRANCHES:
                branch_name = "answer"
                
            branch_obj = BRANCHES[branch_name]
            feasible = data.get("feasible", True)
            # Ensure the branch's built-in tools are ALWAYS available, 
            # even if the LLM forgets to explicitly request them.
            llm_requested_tools = data.get("required_tools", [])
            required_tools = tuple(dict.fromkeys(list(branch_obj.tools) + llm_requested_tools))
            
            raw_steps = data.get("steps", [prompt])
            steps = []
            for i, s_text in enumerate(raw_steps, 1):
                steps.append(Step(i, s_text, branch_name, branch_obj.external, branch_obj.tools))
            
            print(f"\n[Step 3: Execution Plan]\nRouting to branch: {branch_name} | Feasible: {feasible}")
            for step in steps:
                print(f"  -> {step.text}")
            print("--- [Intelligent Router Finished] ---\n")

            any_external = branch_obj.external
            mode = "external_action" if any_external else "internal_query"
            if branch_name == "conversational" and not any_external:
                mode = "conversational"
                
            contract = ("run one of: " + ", ".join(branch_obj.tools)) if (branch_obj.external and branch_obj.tools) else "produce a correct answer"

            decision = ProcessDecision(
                prompt=prompt, mode=mode, branch=branch_name, external=any_external,
                feasible=feasible, reason="Determined by IntelligentRouter", command_word=branch_name,
                contract=contract, required_tools=required_tools, entities=[],
                interrogative=False, steps=steps, understanding=None
            )
            
            self._cache[prompt] = decision
            return decision

        except Exception as e:
            print(f"[Router Error] Falling back to heuristic dispatch. Error: {e}")
            from core import dispatch as heuristic_dispatch
            return heuristic_dispatch.process(prompt, tools=tools, online=online)


def _deterministic(prompt, tools, online):
    """core.dispatch's verdict, but ONLY when it is unambiguous.

    Returns a ProcessDecision to use as-is, or None to fall through to the
    LLM router. The bar is deliberately high: a decision here skips all
    reasoning, so it must be one the regex layer is genuinely sure of.
    """
    from core import dispatch
    d = dispatch.process(prompt, tools=tools, online=online)

    # a recognised imperative ("message", "play", "open", "send"...) is the
    # strongest signal that this is a plain command, not a nuanced request
    if not getattr(d, "command_word", ""):
        return None
    # vague or multi-part requests deserve the reasoning pass
    if len(getattr(d, "steps", []) or []) != 1:
        return None
    # 'answer' means "I could not place this" — exactly when the LLM helps
    if getattr(d, "branch", "") in ("", "answer", "conversational"):
        return None
    if not getattr(d, "feasible", False):
        return None
    # a question is rarely a pure command; let the LLM read the nuance
    if getattr(d, "interrogative", False):
        return None
    return d
