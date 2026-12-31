import os
import logging
from typing import Dict, Any, List, Optional
from core.native_ai.memory_manager import vram_manager

logger = logging.getLogger(__name__)

class MoEReasoner:
    """
    Reasoner (MoE): Highly quantized Mixture of Experts (e.g., Mixtral 8x7B) for complex deduction.
    Uses llama-cpp-python natively.
    """
    def __init__(self, model_path: str = None):
        self.model_path = model_path or os.path.expanduser("~/.yasumi/models/mixtral-8x7b-instruct-v0.1.q3_k_m.gguf")
        # Mixtral 8x7B Q3_K_M takes roughly 18-20GB. 
        # If VRAM is 16GB, llama.cpp will offload partially to CPU/RAM. 
        # We estimate VRAM usage as the max allowed so the manager clears everything else.
        self.estimated_vram_gb = 14.0 
        self.model_id = "moe_reasoner_mixtral_8x7b"

    def _load_model(self):
        try:
            from llama_cpp import Llama
        except ImportError:
            raise ImportError("llama-cpp-python is not installed.")

        if not os.path.exists(self.model_path):
            raise FileNotFoundError(f"MoE Reasoner model not found at {self.model_path}. Please download it.")

        logger.info(f"Initializing MoE Reasoner from {self.model_path}")
        return Llama(
            model_path=self.model_path,
            n_ctx=8192,
            n_gpu_layers=-1,
            verbose=False
        )

    def _get_llm(self):
        return vram_manager.request_load(
            model_id=self.model_id,
            estimated_vram_gb=self.estimated_vram_gb,
            load_func=self._load_model
        )

    def reason(self, prompt: str, grammar: Optional[str] = None, max_tokens: int = 2048, temperature: float = 0.4) -> str:
        """
        Perform complex reasoning, optionally constrained by GBNF grammar.
        """
        llm = self._get_llm()
        
        kwargs = {
            "prompt": prompt,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stop": ["</s>", "[INST]"]
        }
        
        if grammar:
            from llama_cpp import LlamaGrammar
            kwargs["grammar"] = LlamaGrammar.from_string(grammar)

        response = llm(**kwargs)
        return response['choices'][0]['text'].strip()

    def chat(self, messages: List[Dict[str, str]], grammar: Optional[str] = None, max_tokens: int = 2048, temperature: float = 0.4) -> str:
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
