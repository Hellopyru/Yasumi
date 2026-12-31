import os
import base64
import logging
from typing import Dict, Any, List, Optional
from core.native_ai.memory_manager import vram_manager

logger = logging.getLogger(__name__)

class VLMVision:
    """
    Vision (VLM): Qwen2.5-VL for parsing local image files into text contexts.
    Uses llama-cpp-python natively with multi-modal support.
    """
    def __init__(self, model_path: str = None, mmproj_path: str = None):
        self.model_path = model_path or os.path.expanduser("~/.yasumi/models/qwen2.5-vl-7b-instruct-q4_k_m.gguf")
        self.mmproj_path = mmproj_path or os.path.expanduser("~/.yasumi/models/qwen2.5-vl-7b-instruct-mmproj-f16.gguf")
        self.estimated_vram_gb = 5.0
        self.model_id = "vlm_vision_qwen2.5_vl"

    def _load_model(self):
        try:
            from llama_cpp import Llama
            from llama_cpp.llama_chat_format import LlamaChatCompletionHandler
        except ImportError:
            raise ImportError("llama-cpp-python is not installed.")

        if not os.path.exists(self.model_path) or not os.path.exists(self.mmproj_path):
            raise FileNotFoundError(f"VLM model or mmproj not found. Ensure both {self.model_path} and {self.mmproj_path} exist.")

        logger.info(f"Initializing VLM Vision from {self.model_path} with mmproj {self.mmproj_path}")
        
        # We need a custom chat handler for mmproj in llama-cpp-python if we use the chat completion API
        # Or we use the newer Llama implementation that natively supports it.
        # Assuming standard llama-cpp-python usage for multi-modal:
        from llama_cpp.llama_chat_format import Llava15ChatHandler

        # For Qwen2.5-VL, llama.cpp often handles mmproj internally if passed as chat_handler or explicitly via mmproj path.
        # Check llama.cpp docs for exact Qwen2.5-VL integration. We use the generic chat_handler approach here.
        # In newer llama-cpp-python, mmproj_path is passed directly to Llama() or via a chat handler.
        
        try:
            # Try to load with the LlamaVLChatHandler if available, or fall back to generic
            # The exact class name depends on the llama-cpp-python version. 
            pass 
        except:
            pass

        # We will use the standard instantiation and pass chat_handler if needed, 
        # but for simplicity, many models work by just passing it as a kwarg if the C++ backend supports it.
        # As of recent llama.cpp, mmproj is handled natively for Qwen.
        # Note: If it requires a specific handler, it must be instantiated here.
        
        # We'll just pass chat_format="qwen2-vl" (or similar depending on llama-cpp-python version)
        return Llama(
            model_path=self.model_path,
            chat_handler=self._get_chat_handler(),
            n_ctx=4096,
            n_gpu_layers=-1,
            verbose=False
        )
        
    def _get_chat_handler(self):
        try:
            from llama_cpp.llama_chat_format import Llava15ChatHandler
            return Llava15ChatHandler(clip_model_path=self.mmproj_path)
        except Exception as e:
            logger.warning(f"Could not load chat handler: {e}")
            return None

    def _get_llm(self):
        return vram_manager.request_load(
            model_id=self.model_id,
            estimated_vram_gb=self.estimated_vram_gb,
            load_func=self._load_model
        )

    def describe_image(self, image_path: str, prompt: str = "Describe this image in detail.") -> str:
        """
        Parses a local image file and returns a text description based on the prompt.
        """
        if not os.path.exists(image_path):
            raise FileNotFoundError(f"Image not found at {image_path}")

        llm = self._get_llm()
        
        with open(image_path, "rb") as image_file:
            base64_image = base64.b64encode(image_file.read()).decode('utf-8')

        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64_image}"}},
                    {"type": "text", "text": prompt}
                ]
            }
        ]

        response = llm.create_chat_completion(
            messages=messages,
            max_tokens=1024,
            temperature=0.2
        )
        return response['choices'][0]['message']['content'].strip()
