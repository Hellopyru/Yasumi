import os
import logging
import numpy as np
from typing import List
from core.native_ai.memory_manager import vram_manager

logger = logging.getLogger(__name__)

class MLMEmbedder:
    """
    Embedder (MLM): Generates 8192-token context dense vectors using ModernBERT via onnxruntime.
    """
    def __init__(self, model_dir: str = None):
        self.model_dir = model_dir or os.path.expanduser("~/.yasumi/models/modernbert-embed")
        self.model_path = os.path.join(self.model_dir, "model.onnx")
        self.estimated_vram_gb = 1.5
        self.model_id = "mlm_embedder_modernbert"

    def _load_model(self):
        try:
            import onnxruntime as ort
            from transformers import AutoTokenizer
        except ImportError:
            raise ImportError("onnxruntime and transformers are required. Please install them.")

        if not os.path.exists(self.model_path):
            raise FileNotFoundError(f"MLM Embedder model not found at {self.model_path}. Please download it.")

        logger.info(f"Initializing MLM Embedder from {self.model_path}")
        
        providers = ['CPUExecutionProvider']
        if 'CUDAExecutionProvider' in ort.get_available_providers():
            providers = ['CUDAExecutionProvider'] + providers
        elif 'CoreMLExecutionProvider' in ort.get_available_providers():
            providers = ['CoreMLExecutionProvider'] + providers

        session = ort.InferenceSession(self.model_path, providers=providers)
        tokenizer = AutoTokenizer.from_pretrained(self.model_dir)
        return {"session": session, "tokenizer": tokenizer}

    def _get_pipeline(self):
        return vram_manager.request_load(
            model_id=self.model_id,
            estimated_vram_gb=self.estimated_vram_gb,
            load_func=self._load_model
        )

    def embed(self, texts: List[str]) -> np.ndarray:
        """
        Embed a list of text strings into dense vectors.
        """
        pipeline = self._get_pipeline()
        session = pipeline["session"]
        tokenizer = pipeline["tokenizer"]
        
        inputs = tokenizer(texts, padding=True, truncation=True, max_length=8192, return_tensors="np")
        
        ort_inputs = {
            session.get_inputs()[0].name: inputs["input_ids"],
            session.get_inputs()[1].name: inputs["attention_mask"]
        }
        
        ort_outs = session.run(None, ort_inputs)
        
        token_embeddings = ort_outs[0]
        attention_mask = inputs["attention_mask"]
        
        input_mask_expanded = np.broadcast_to(np.expand_dims(attention_mask, -1), token_embeddings.shape)
        sum_embeddings = np.sum(token_embeddings * input_mask_expanded, axis=1)
        sum_mask = np.clip(np.sum(input_mask_expanded, axis=1), a_min=1e-9, a_max=None)
        
        embeddings = sum_embeddings / sum_mask
        
        norms = np.linalg.norm(embeddings, axis=1, keepdims=True)
        return embeddings / norms
