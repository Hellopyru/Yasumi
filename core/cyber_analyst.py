import os
import base64
import json
import requests
from typing import Dict, Any, List

def analyze_cyber_asset(target_path: str, query: str, config: Dict[str, Any]) -> str:
    """
    High-level Cyber Analyst engine.
    Handles image processing, large document analysis, and codebase review,
    integrating outside web knowledge if needed.
    """
    if not os.path.exists(target_path):
        return f"Error: Target path does not exist: {target_path}"

    base_url = config["engine"]["base_url"].rstrip("/")
    vision_model = config.get("vision_engine", {}).get("model", "llava")
    heavy_model = config["engine"]["model"]

    if target_path.lower().endswith(('.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp')):
        try:
            with open(target_path, "rb") as f:
                img_b64 = base64.b64encode(f.read()).decode('utf-8')
            
            payload = {
                "model": vision_model,
                "messages": [{
                    "role": "user",
                    "content": f"Cyber Analyst Optical Analysis. Detail the contents of this image based on the query: {query}",
                    "images": [img_b64]
                }],
                "stream": False,
                "options": {"temperature": 0.1}
            }
            resp = requests.post(f"{base_url}/api/chat", json=payload, timeout=120)
            resp.raise_for_status()
            return "Vision Analysis Result:\n" + resp.json().get("message", {}).get("content", "")
        except Exception as e:
            return f"Vision processing failed: {e}"

    if os.path.isdir(target_path):
        code_chunks = []
        for root, _, files in os.walk(target_path):
            for file in files:
                if file.endswith(('.py', '.cpp', '.h', '.js', '.ts', '.html', '.css', '.md')):
                    filepath = os.path.join(root, file)
                    try:
                        with open(filepath, 'r', encoding='utf-8', errors='ignore') as f:
                            content = f.read()[:2000]
                            code_chunks.append(f"--- {filepath} ---\n{content}\n")
                    except Exception:
                        pass
                if len(code_chunks) > 20:
                    break
        
        aggregated_code = "\n".join(code_chunks)
        payload = {
            "model": heavy_model,
            "messages": [{
                "role": "user",
                "content": f"You are a Cyber-Level Analyst. Review this codebase and answer the query: '{query}'. If it requires outside knowledge, you can state what you would web search to verify.\n\nCodebase snippet:\n{aggregated_code}"
            }],
            "stream": False,
            "options": {"temperature": 0.2, "num_ctx": 16000}
        }
        try:
            resp = requests.post(f"{base_url}/api/chat", json=payload, timeout=180)
            resp.raise_for_status()
            analysis = resp.json().get("message", {}).get("content", "")
            return "Codebase Analysis Result:\n" + analysis
        except Exception as e:
            return f"Codebase review failed: {e}"

    try:
        with open(target_path, 'r', encoding='utf-8', errors='ignore') as f:
            content = f.read()[:15000]
            
        payload = {
            "model": heavy_model,
            "messages": [{
                "role": "user",
                "content": f"You are a Cyber-Level Analyst. Analyze this large document to answer: '{query}'.\n\nDocument:\n{content}"
            }],
            "stream": False,
            "options": {"temperature": 0.2, "num_ctx": 16000}
        }
        resp = requests.post(f"{base_url}/api/chat", json=payload, timeout=120)
        resp.raise_for_status()
        return "Document Analysis Result:\n" + resp.json().get("message", {}).get("content", "")
    except Exception as e:
        return f"Document analysis failed: {e}"
