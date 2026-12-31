import os
import logging
from typing import Dict, Any, List, Optional
from core.native_ai.memory_manager import vram_manager

logger = logging.getLogger(__name__)

class SLMRouter:
    """
    Router (SLM): Lightweight SLM (e.g., Llama 3.2 3B) for fast-response and task-routing.
    Uses llama-cpp-python natively.
    """
    def __init__(self, model_path: str = None):
        self.model_path = model_path or os.path.expanduser("~/.yasumi/models/llama-3.2-3b-instruct.gguf")
        self.estimated_vram_gb = 2.5
        self.model_id = "slm_router_llama3.2_3b"

    def _load_model(self):
        try:
            from llama_cpp import Llama
        except ImportError:
            raise ImportError("llama-cpp-python is not installed. Please install it with Metal/CUDA support.")

        if not os.path.exists(self.model_path):
            raise FileNotFoundError(f"SLM Router model not found at {self.model_path}. Please download it.")

        logger.info(f"Initializing SLM from {self.model_path}")
        return Llama(
            model_path=self.model_path,
            n_ctx=4096,
            n_gpu_layers=-1,
            verbose=False
        )

    def _get_llm(self):
        """Request the model from the VRAM manager to ensure it's loaded and memory is managed."""
        return vram_manager.request_load(
            model_id=self.model_id,
            estimated_vram_gb=self.estimated_vram_gb,
            load_func=self._load_model
        )

    def generate(self, prompt: str, grammar: Optional[str] = None, max_tokens: int = 512, temperature: float = 0.2) -> str:
        """
        Generate a text response.
        If grammar is provided (GBNF string), it strictly adheres to it.
        """
        llm = self._get_llm()
        
        kwargs = {
            "prompt": prompt,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stop": ["<|eot_id|>", "<|end_of_text|>"]
        }
        
        if grammar:
            from llama_cpp import LlamaGrammar
            kwargs["grammar"] = LlamaGrammar.from_string(grammar)

        response = llm(**kwargs)
        return response['choices'][0]['text'].strip()

    def chat(self, messages: List[Dict[str, str]], grammar: Optional[str] = None, max_tokens: int = 1024, temperature: float = 0.3) -> str:
        """
        Generate a response using the chat format.
        """
        llm = self._get_llm()
        
        kwargs = {
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }

        if grammar:
            from llama_cpp import LlamaGrammar
            kwargs["grammar"] = LlamaGrammar.from_string(grammar)

        response = llm.create_chat_completion(**kwargs)
        return response['choices'][0]['message']['content'].strip()
