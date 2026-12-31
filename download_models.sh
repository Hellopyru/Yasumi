#!/bin/bash
set -euo pipefail

MODELS_DIR=~/.yasumi/models
mkdir -p "$MODELS_DIR"

echo "Downloading Native AI Orchestrator Models to $MODELS_DIR..."

if ! command -v huggingface-cli &> /dev/null; then
    echo "huggingface-cli not found. Installing via pip..."
    pip install -U "huggingface_hub[cli]"
fi

echo "Downloading Llama 3.2 3B Instruct (SLM Router)..."
huggingface-cli download bartowski/Llama-3.2-3B-Instruct-GGUF Llama-3.2-3B-Instruct-Q4_K_M.gguf --local-dir "$MODELS_DIR" --local-dir-use-symlinks False
mv "$MODELS_DIR/Llama-3.2-3B-Instruct-Q4_K_M.gguf" "$MODELS_DIR/llama-3.2-3b-instruct.gguf" || true

echo "Downloading Mixtral 8x7B Instruct (MoE Reasoner)..."
huggingface-cli download TheBloke/Mixtral-8x7B-Instruct-v0.1-GGUF mixtral-8x7b-instruct-v0.1.q3_k_m.gguf --local-dir "$MODELS_DIR" --local-dir-use-symlinks False

echo "Downloading Qwen2.5-VL 7B (VLM Vision)..."
huggingface-cli download Qwen/Qwen2.5-VL-7B-Instruct-GGUF qwen2.5-vl-7b-instruct-q4_k_m.gguf --local-dir "$MODELS_DIR" --local-dir-use-symlinks False
huggingface-cli download Qwen/Qwen2.5-VL-7B-Instruct-GGUF mmproj-qwen2.5-vl-7b-instruct-f16.gguf --local-dir "$MODELS_DIR" --local-dir-use-symlinks False
mv "$MODELS_DIR/mmproj-qwen2.5-vl-7b-instruct-f16.gguf" "$MODELS_DIR/qwen2.5-vl-7b-instruct-mmproj-f16.gguf" || true

echo "Downloading ModernBERT Embedder..."
huggingface-cli download answerdotai/ModernBERT-base --local-dir "$MODELS_DIR/modernbert-embed" --local-dir-use-symlinks False

echo "Downloading MobileSAM (Segmentation)..."
curl -fsSL -o "$MODELS_DIR/mobile_sam_encoder.onnx" "https://github.com/ChaoningZhang/MobileSAM/raw/master/weights/mobile_sam_encoder.onnx" || echo "Please download mobile_sam_encoder.onnx manually"
curl -fsSL -o "$MODELS_DIR/mobile_sam_decoder.onnx" "https://github.com/ChaoningZhang/MobileSAM/raw/master/weights/mobile_sam_decoder.onnx" || echo "Please download mobile_sam_decoder.onnx manually"

echo "Download complete! Note: Some models might require manual ONNX conversion if not available pre-compiled."
