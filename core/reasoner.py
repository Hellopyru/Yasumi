import json
from typing import Dict, Any, Tuple

class ContextualReasoner:
    """
    Contextual Information Analyzer and Logic Understanding Reasoner.
    Uses the LLM to perform a multi-step Chain-of-Thought process 
    to generate highly contextual and well-structured messages.
    """
    def __init__(self, llm_client):
        self.llm = llm_client

    def analyze_and_draft(self, recipient: str, prompt_body: str) -> Tuple[str, Dict[str, Any]]:
        """
        Analyzes the context, formulates logic, and drafts the message.
        Returns a tuple of (final_message, reasoning_steps).
        """
        system_prompt = (
            "You are a Contextual Information Analyzer and Logic Understanding Reasoner subagent.\n"
            "Your task is to take a raw user instruction for sending a message, analyze the context, "
            "formulate the logical constraints, and finally output the drafted message.\n\n"
            "You must respond with a strict JSON object containing the following keys:\n"
            "1. 'analysis': A string analyzing the context, tone, length, and intended sentiment.\n"
            "2. 'logic': A string outlining the logical structure of the message (e.g., Greeting -> Compliment -> Closing).\n"
            "3. 'draft': The final generated message to send to the recipient.\n\n"
            "Important: Do not include markdown formatting or backticks outside of the JSON object. Return raw JSON."
        )

        user_prompt = (
            f"Recipient: {recipient}\n"
            f"Instruction: {prompt_body}\n"
        )

        print("\n--- [Contextual Reasoner Subagent Started] ---")
        print(f"Analyzing prompt: '{prompt_body}' for recipient: @{recipient}")

        response = self.llm([
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ])

        try:
            resp_clean = response[response.find("{"):response.rfind("}")+1]
            data = json.loads(resp_clean)
            
            analysis = data.get("analysis", "No analysis provided.")
            logic = data.get("logic", "No logic provided.")
            draft = data.get("draft", "")

            print(f"\n[Step 1: Contextual Analysis]\n{analysis}")
            print(f"\n[Step 2: Logical Structure & Constraints]\n{logic}")
            print(f"\n[Step 3: Final Drafted Message]\n{draft}")
            print("--- [Contextual Reasoner Subagent Finished] ---\n")

            reasoning_steps = {
                "analysis": analysis,
                "logic": logic,
                "draft": draft
            }

            return draft, reasoning_steps

        except Exception as e:
            print(f"[Reasoner Error] Failed to parse JSON from LLM: {e}")
            print(f"Raw response: {response}")
            return self._fallback_draft(recipient, prompt_body), {}

    def _fallback_draft(self, recipient: str, prompt_body: str) -> str:
        prompt = (
            f"You are Yasumi, an assistant sending a message for the user. "
            f"The user asked to send a message based on the following extracted body: '{prompt_body}'\n"
            f"Please write the actual message content to send to {recipient}. Output nothing but the exact message text."
        )
        return self.llm([{"role": "user", "content": prompt}]).strip()
