import os
import logging
import numpy as np
from PIL import Image
from typing import Tuple, List, Optional
from core.native_ai.memory_manager import vram_manager

logger = logging.getLogger(__name__)

class SAMSegmentation:
    """
    Segmentation (SAM): MobileSAM using onnxruntime for fast interactive image segmentation.
    Requires an image encoder model and a mask decoder model.
    """
    def __init__(self, encoder_path: str = None, decoder_path: str = None):
        self.encoder_path = encoder_path or os.path.expanduser("~/.yasumi/models/mobile_sam_encoder.onnx")
        self.decoder_path = decoder_path or os.path.expanduser("~/.yasumi/models/mobile_sam_decoder.onnx")
        self.estimated_vram_gb = 1.0
        self.model_id = "sam_segmentation_mobilesam"

    def _load_model(self):
        try:
            import onnxruntime as ort
        except ImportError:
            raise ImportError("onnxruntime is required. Please install it.")

        if not os.path.exists(self.encoder_path) or not os.path.exists(self.decoder_path):
            raise FileNotFoundError(f"MobileSAM models not found. Ensure both {self.encoder_path} and {self.decoder_path} exist.")

        logger.info(f"Initializing MobileSAM from {self.encoder_path} and {self.decoder_path}")
        
        providers = ['CPUExecutionProvider']
        if 'CUDAExecutionProvider' in ort.get_available_providers():
            providers = ['CUDAExecutionProvider'] + providers
        elif 'CoreMLExecutionProvider' in ort.get_available_providers():
            providers = ['CoreMLExecutionProvider'] + providers

        encoder_session = ort.InferenceSession(self.encoder_path, providers=providers)
        decoder_session = ort.InferenceSession(self.decoder_path, providers=providers)
        
        return {"encoder": encoder_session, "decoder": decoder_session}

    def _get_pipeline(self):
        return vram_manager.request_load(
            model_id=self.model_id,
            estimated_vram_gb=self.estimated_vram_gb,
            load_func=self._load_model
        )

    def preprocess_image(self, image_path: str) -> np.ndarray:
        """Loads and pre-processes the image for the encoder."""
        image = Image.open(image_path).convert("RGB")
        image = image.resize((1024, 1024))
        img_arr = np.array(image).astype(np.float32)
        
        # Normalize (assuming standard ImageNet mean/std or SAM specific ones)
        pixel_mean = np.array([123.675, 116.28, 103.53])
        pixel_std = np.array([58.395, 57.12, 57.375])
        img_arr = (img_arr - pixel_mean) / pixel_std
        
        img_arr = np.transpose(img_arr, (2, 0, 1))
        img_arr = np.expand_dims(img_arr, axis=0)
        return img_arr

    def get_image_embeddings(self, image_path: str) -> np.ndarray:
        """Run the encoder to get image embeddings."""
        pipeline = self._get_pipeline()
        encoder = pipeline["encoder"]
        
        img_tensor = self.preprocess_image(image_path)
        ort_inputs = {encoder.get_inputs()[0].name: img_tensor}
        image_embeddings = encoder.run(None, ort_inputs)[0]
        return image_embeddings

    def predict_masks(self, image_embeddings: np.ndarray, point_coords: List[List[float]], point_labels: List[int]) -> np.ndarray:
        """
        Run the decoder with image embeddings and prompts.
        point_coords: list of [x, y] coordinates
        point_labels: list of labels (1 for foreground, 0 for background)
        """
        pipeline = self._get_pipeline()
        decoder = pipeline["decoder"]
        
        coords_np = np.array([point_coords], dtype=np.float32)
        labels_np = np.array([point_labels], dtype=np.float32)
        
        mask_input = np.zeros((1, 1, 256, 256), dtype=np.float32)
        has_mask_input = np.zeros(1, dtype=np.float32)
        
        ort_inputs = {
            "image_embeddings": image_embeddings,
            "point_coords": coords_np,
            "point_labels": labels_np,
            "mask_input": mask_input,
            "has_mask_input": has_mask_input,
            # original_image_size and provided_image_size can be passed if decoder expects them,
            # this depends on the exact ONNX export of MobileSAM.
            "orig_im_size": np.array([1024, 1024], dtype=np.float32)
        }
        
        try:
            masks = decoder.run(None, ort_inputs)[0]
            return masks
        except Exception as e:
            logger.error(f"Error running MobileSAM decoder: {e}")
            return None
