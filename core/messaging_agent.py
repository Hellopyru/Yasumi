import os
import json
from typing import Dict, Any
import core.tools

def run_messaging_agent(goal: str, config: Dict[str, Any], llm_func) -> str:
    """
    High-level Messaging Agent.
    It takes a goal (e.g. 'message ana on instagram saying hi') and uses the LLM 
    to extract the platform, recipient, and message, and then uses Yasumi's tools to send it.
    """
    system_prompt = (
        "You are a Messaging Agent. Extract the platform, recipient, and message from the user's goal.\n"
        "Return exactly a JSON object with keys: 'platform' (e.g. 'instagram', 'whatsapp', 'imessage'), "
        "'recipient' (the person's name or keyword), and 'message' (what to say). "
        "If they don't specify a message, use an empty string."
    )
    
    resp = llm_func([
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": goal}
    ])
    
    try:
        resp_clean = resp[resp.find("{"):resp.rfind("}")+1]
        data = json.loads(resp_clean)
        platform = data.get("platform", "imessage")
        recipient = data.get("recipient", "")
        message = data.get("message", "")
        
        args = {
            "service": platform,
            "to": recipient,
            "message": message,
            "send": True
        }
        
        return core.tools._tool_send_message(args)
    except Exception as e:
        return f"Messaging Agent failed to parse request: {e}\nRaw LLM output: {resp}"

def test_messaging_agent():
    goal = "message anabananatatiana on instagram saying hi"
    print(f"Goal: {goal}")
    
    def mock_llm(messages):
        return '{"platform": "instagram", "recipient": "anabananatatiana", "message": "hi"}'
    
    config = {}
    
    import core.tools
    original_send = core.tools._tool_send_message
    
    try:
        result = run_messaging_agent(goal, config, mock_llm)
        print("Result:")
        print(result)
    finally:
        core.tools._tool_send_message = original_send

if __name__ == "__main__":
    test_messaging_agent()
