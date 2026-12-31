import gc
import logging
from typing import Dict, Any, Optional

logger = logging.getLogger(__name__)

class VRAMManager:
    """
    Strictly monitors VRAM usage and implements an LRU cache policy to load and unload models.
    """
    def __init__(self, max_vram_gb: float = 16.0):
        self.max_vram_gb = max_vram_gb
        self.loaded_models: Dict[str, dict] = {}
        self.access_order: list[str] = []

    def _free_memory(self):
        """Forcefully flush memory banks."""
        gc.collect()
        logger.info("Forced garbage collection to flush memory banks.")

    def request_load(self, model_id: str, estimated_vram_gb: float, load_func: callable) -> Any:
        """
        Request to load a model. Unloads LRU models if necessary to free up VRAM.
        """
        if model_id in self.loaded_models:
            self._update_access(model_id)
            return self.loaded_models[model_id]['instance']

        while self._current_vram_usage() + estimated_vram_gb > self.max_vram_gb and self.access_order:
            self._evict_lru()

        if self._current_vram_usage() + estimated_vram_gb > self.max_vram_gb:
             logger.warning(f"Warning: Loading {model_id} might exceed max VRAM ({self.max_vram_gb}GB). Proceeding anyway.")

        logger.info(f"Loading model {model_id} (estimated {estimated_vram_gb}GB)...")
        instance = load_func()
        self.loaded_models[model_id] = {
            'instance': instance,
            'vram_gb': estimated_vram_gb
        }
        self.access_order.append(model_id)
        return instance

    def _update_access(self, model_id: str):
        if model_id in self.access_order:
            self.access_order.remove(model_id)
            self.access_order.append(model_id)

    def _evict_lru(self):
        if not self.access_order:
            return
        
        lru_model_id = self.access_order.pop(0)
        logger.info(f"Evicting LRU model: {lru_model_id} to free VRAM.")
        
        model_data = self.loaded_models.pop(lru_model_id)
        instance = model_data['instance']
        
        if hasattr(instance, '_ctx'):
            try:
                from llama_cpp import llama_free_model
                if instance._ctx and instance._ctx.ctx:
                    logger.info(f"Calling llama_free_model on {lru_model_id}")
                    llama_free_model(instance._ctx.ctx)
            except Exception as e:
                logger.error(f"Error freeing llama context: {e}")
        
        del instance
        del model_data
        
        self._free_memory()

    def _current_vram_usage(self) -> float:
        return sum(data['vram_gb'] for data in self.loaded_models.values())

vram_manager = VRAMManager(max_vram_gb=16.0)
